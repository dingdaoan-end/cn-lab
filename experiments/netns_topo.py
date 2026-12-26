"""
experiments/netns_topo.py — 成员 1：统一五节点端边云 Linux netns 虚拟实验拓扑 + PCAP 抓包与分析

拓扑结构（Unified 5-Node Testbed）：
    H1 (10.10.1.2/24, MTU 1500) [AR 眼镜发送端]
       │ veth-h1 <-> veth-r1a
    R1 (10.10.1.1/24 | 10.10.2.1/24, MTU 1500) [无线弱网接入网关 / 限速 / 优先级 / 丢包 / 抓包探针]
       │ veth-r1b <-> veth-s1a
    S1 (10.10.2.2/24 | 10.10.3.1/24, br-edge) [公网房间中继 relay_server + 边缘路由]
       ├── veth-s1h2 <-> veth-h2 -> H2 (10.10.3.2/24) [远程指挥 AR HUD 显示端]
       └── veth-s1s2 <-> veth-s2 -> S2 (10.10.3.3/24) [云端 GLM 推理与 429 限流节点]

特性：
  1. 支持非特权模式（通过 unshare -Ur + nsenter），普通用户无需 root 即可创建真实 Linux 内核网络协议栈；
  2. 自动探测内核 tc qdisc 能力（sch_netem / sch_prio / pfifo / fq_codel）：
     - 若宿主内核支持 sch_netem & sch_prio，可直接下发原生 tc 规则；
     - 若宿主内核未编译 sch_netem/prio，自动在 R1 命名空间内运行实时 L3/L4 网关引擎（r1_gateway.py），
       并在结果中显式标注证据边界；
  3. 内置 AF_PACKET 原生 libpcap v2.4（Wireshark 可直接打开）抓包器与 IPv4/DSCP/分片（MF=1）解析器。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

NODES = ("h1", "r1", "s1", "h2", "s2")

NODE_IPS = {
    "h1": "10.10.1.2",
    "r1_lan": "10.10.1.1",
    "r1_wan": "10.10.2.1",
    "s1_wan": "10.10.2.2",
    "s1_edge": "10.10.3.1",
    "h2": "10.10.3.2",
    "s2": "10.10.3.3",
}


def ensure_userns_root() -> None:
    """Re-exec the current Python process inside `unshare -Ur` if not UID 0."""
    if os.geteuid() == 0:
        return
    unshare_bin = shutil.which("unshare")
    if not unshare_bin:
        raise RuntimeError("unshare is unavailable and current user is not root")
    os.execv(unshare_bin, [unshare_bin, "-Ur", sys.executable] + sys.argv)


def _run(cmd: list[str], check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        check=check,
        text=True,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
    )


def detect_kernel_capabilities() -> dict:
    """Probe actual kernel capabilities for netns, veth, iptables, and tc qdiscs."""
    caps = {
        "kernel_release": platform.release(),
        "uid_in_ns": os.geteuid(),
        "ip_bin": shutil.which("ip"),
        "tc_bin": shutil.which("tc"),
        "iptables_bin": shutil.which("iptables"),
        "veth": False,
        "pfifo": False,
        "fq_codel": False,
        "sch_netem": False,
        "sch_prio": False,
        "sch_tbf": False,
        "iptables_nat": False,
    }
    probe_script = (
        "ip link add vprobe0 type veth peer name vprobe1 && echo VETH_OK; "
        "ip link set vprobe0 up; "
        "tc qdisc replace dev vprobe0 root pfifo limit 20 2>/dev/null && echo PFIFO_OK; "
        "tc qdisc replace dev vprobe0 root fq_codel 2>/dev/null && echo FQCODEL_OK; "
        "tc qdisc replace dev vprobe0 root netem loss 1% 2>/dev/null && echo NETEM_OK; "
        "tc qdisc replace dev vprobe0 root prio bands 3 2>/dev/null && echo PRIO_OK; "
        "tc qdisc replace dev vprobe0 root tbf rate 10mbit burst 32kbit latency 400ms 2>/dev/null && echo TBF_OK; "
        "iptables -t nat -L -n >/dev/null 2>&1 && echo IPTABLES_OK; "
        "ip link del vprobe0 2>/dev/null || true"
    )
    cmd = ["unshare", "-n", "bash", "-c", probe_script]
    if os.geteuid() != 0:
        cmd = ["unshare", "-Urn", "bash", "-c", probe_script]
    res = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = res.stdout
    caps["veth"] = "VETH_OK" in out
    caps["pfifo"] = "PFIFO_OK" in out
    caps["fq_codel"] = "FQCODEL_OK" in out
    caps["sch_netem"] = "NETEM_OK" in out
    caps["sch_prio"] = "PRIO_OK" in out
    caps["sch_tbf"] = "TBF_OK" in out
    caps["iptables_nat"] = "IPTABLES_OK" in out
    return caps


class FiveNodeTopology:
    """Manages the real 5-node Linux netns + veth + bridge virtual network."""

    def __init__(self, mtu: int = 1500):
        self.mtu = int(mtu)
        self.holders: dict[str, subprocess.Popen] = {}
        self.pids: dict[str, int] = {}
        self._children: list[subprocess.Popen] = []
        self._active = False

    def __enter__(self) -> "FiveNodeTopology":
        self.up()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.down()

    def ns_cmd(self, node: str, cmd: list[str]) -> list[str]:
        return ["nsenter", "-t", str(self.pids[node]), "-n"] + cmd

    def exec_node(
        self,
        node: str,
        cmd: list[str],
        check: bool = True,
        capture: bool = False,
    ) -> subprocess.CompletedProcess:
        return _run(self.ns_cmd(node, cmd), check=check, capture=capture)

    def popen_node(
        self,
        node: str,
        cmd: list[str],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) -> subprocess.Popen:
        proc = subprocess.Popen(
            self.ns_cmd(node, cmd),
            stdout=stdout,
            stderr=stderr,
            text=True,
        )
        self._children.append(proc)
        return proc

    def up(self) -> None:
        if os.geteuid() != 0:
            raise RuntimeError("Call ensure_userns_root() before FiveNodeTopology.up()")
        if self._active:
            return
        try:
            # 1. Spawn 5 isolated network namespaces held alive by `sleep`
            for name in NODES:
                p = subprocess.Popen(
                    ["unshare", "-n", "sleep", "3600"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self.holders[name] = p
                self.pids[name] = p.pid
            time.sleep(0.25)

            # Wait until /proc/<pid>/ns/net differs from parent for all holders
            parent_ns = os.readlink("/proc/self/ns/net")
            deadline = time.time() + 3.0
            while time.time() < deadline:
                if all(
                    os.path.exists(f"/proc/{pid}/ns/net")
                    and os.readlink(f"/proc/{pid}/ns/net") != parent_ns
                    for pid in self.pids.values()
                ):
                    break
                time.sleep(0.05)

            # 2. Bring up loopback in every node
            for n in NODES:
                self.exec_node(n, ["ip", "link", "set", "lo", "up"])

            # 3. Create veth links from R1 / S1 and move peer ends into target namespaces
            # Link 1: H1 <-> R1 (10.10.1.0/24)
            self.exec_node("r1", ["ip", "link", "add", "veth-h1", "type", "veth", "peer", "name", "veth-r1a"])
            self.exec_node("r1", ["ip", "link", "set", "veth-h1", "netns", str(self.pids["h1"])])

            # Link 2: R1 <-> S1 (10.10.2.0/24)
            self.exec_node("r1", ["ip", "link", "add", "veth-r1b", "type", "veth", "peer", "name", "veth-s1a"])
            self.exec_node("r1", ["ip", "link", "set", "veth-s1a", "netns", str(self.pids["s1"])])

            # Link 3 & 4: S1 (br-edge) <-> H2 and S2 (10.10.3.0/24)
            self.exec_node("s1", ["ip", "link", "add", "br-edge", "type", "bridge"])
            self.exec_node("s1", ["ip", "link", "add", "veth-s1h2", "type", "veth", "peer", "name", "veth-h2"])
            self.exec_node("s1", ["ip", "link", "set", "veth-h2", "netns", str(self.pids["h2"])])
            self.exec_node("s1", ["ip", "link", "add", "veth-s1s2", "type", "veth", "peer", "name", "veth-s2"])
            self.exec_node("s1", ["ip", "link", "set", "veth-s2", "netns", str(self.pids["s2"])])
            self.exec_node("s1", ["ip", "link", "set", "veth-s1h2", "master", "br-edge"])
            self.exec_node("s1", ["ip", "link", "set", "veth-s1s2", "master", "br-edge"])

            # 4. Configure IPs, MTU=1500, link UP
            link_cfg = [
                ("h1", "veth-h1", "10.10.1.2/24"),
                ("r1", "veth-r1a", "10.10.1.1/24"),
                ("r1", "veth-r1b", "10.10.2.1/24"),
                ("s1", "veth-s1a", "10.10.2.2/24"),
                ("s1", "br-edge", "10.10.3.1/24"),
                ("h2", "veth-h2", "10.10.3.2/24"),
                ("s2", "veth-s2", "10.10.3.3/24"),
            ]
            for node, iface, cidr in link_cfg:
                self.exec_node(node, ["ip", "link", "set", iface, "mtu", str(self.mtu)])
                self.exec_node(node, ["ip", "addr", "add", cidr, "dev", iface])
                self.exec_node(node, ["ip", "link", "set", iface, "up"])
            for iface in ("veth-s1h2", "veth-s1s2"):
                self.exec_node("s1", ["ip", "link", "set", iface, "mtu", str(self.mtu)])
                self.exec_node("s1", ["ip", "link", "set", iface, "up"])

            # 5. Enable IPv4 forwarding on R1 and S1 and add routes
            for router in ("r1", "s1"):
                self.exec_node(router, ["sysctl", "-w", "net.ipv4.ip_forward=1"])
            self.exec_node("h1", ["ip", "route", "add", "default", "via", "10.10.1.1"])
            self.exec_node("r1", ["ip", "route", "add", "10.10.3.0/24", "via", "10.10.2.2"])
            self.exec_node("s1", ["ip", "route", "add", "10.10.1.0/24", "via", "10.10.2.1"])
            self.exec_node("h2", ["ip", "route", "add", "default", "via", "10.10.3.1"])
            self.exec_node("s2", ["ip", "route", "add", "default", "via", "10.10.3.1"])

            self._active = True
        except Exception:
            self.down()
            raise

    def enable_r1_nat(self) -> bool:
        """Configure real Linux iptables MASQUERADE on R1 egress (H1 behind NAT)."""
        res = self.exec_node(
            "r1",
            ["iptables", "-t", "nat", "-A", "POSTROUTING", "-o", "veth-r1b", "-j", "MASQUERADE"],
            check=False,
            capture=True,
        )
        return res.returncode == 0

    def apply_kernel_pfifo(self, node: str, iface: str, limit: int) -> bool:
        res = self.exec_node(
            node,
            ["tc", "qdisc", "replace", "dev", iface, "root", "pfifo", "limit", str(limit)],
            check=False,
            capture=True,
        )
        return res.returncode == 0

    def try_apply_kernel_netem_prio(
        self, rate_mbit: float = 10.0, limit: int = 30, loss_pct: float = 0.0
    ) -> bool:
        """Apply native tc prio + netem on R1 egress if kernel supports them."""
        cmds = [
            ["tc", "qdisc", "del", "dev", "veth-r1b", "root"],
            ["tc", "qdisc", "add", "dev", "veth-r1b", "root", "handle", "1:", "prio", "bands", "3"],
            [
                "tc", "qdisc", "add", "dev", "veth-r1b", "parent", "1:1", "handle", "10:",
                "netem", "rate", f"{rate_mbit}mbit", "limit", str(limit),
                "loss", f"{loss_pct}%",
            ],
        ]
        self.exec_node("r1", cmds[0], check=False)
        for c in cmds[1:]:
            res = self.exec_node("r1", c, check=False, capture=True)
            if res.returncode != 0:
                return False
        return True

    def verify_connectivity(self) -> dict:
        """Ping H2 and S2 from H1 through R1 and S1 to prove full 5-node L3 routing."""
        results = {}
        for name, ip in (("r1", "10.10.1.1"), ("s1", "10.10.2.2"), ("h2", "10.10.3.2"), ("s2", "10.10.3.3")):
            res = self.exec_node("h1", ["ping", "-c", "2", "-W", "1", ip], check=False, capture=True)
            results[name] = {
                "ip": ip,
                "ok": res.returncode == 0,
                "summary": res.stdout.strip().splitlines()[-1] if res.stdout.strip() else res.stderr.strip(),
            }
        return results

    def down(self) -> None:
        for p in self._children:
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=1.0)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
        self._children.clear()
        for p in self.holders.values():
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=1.0)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
        self.holders.clear()
        self.pids.clear()
        self._active = False


# ==============================================================================
# Native libpcap v2.4 (Wireshark-compatible) AF_PACKET Sniffer & Analyzer
# ==============================================================================

PCAP_GLOBAL_HEADER = struct.Struct("<IHHiIII")  # magic, maj, min, thiszone, sigfigs, snaplen, linktype
PCAP_PKT_HEADER = struct.Struct("<IIII")        # ts_sec, ts_usec, incl_len, orig_len
PCAP_MAGIC = 0xA1B2C3D4
LINKTYPE_ETHERNET = 1


def capture_pcap_in_current_ns(
    iface: str,
    out_path: str | Path,
    duration_s: float = 5.0,
    max_packets: int = 50000,
    stop_file: str | None = None,
) -> int:
    """Capture raw Ethernet frames on `iface` via AF_PACKET into a standard .pcap file."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    sock.bind((iface, 0))
    sock.setblocking(False)

    count = 0
    end_t = time.perf_counter() + duration_s
    with open(out, "wb") as fp:
        fp.write(PCAP_GLOBAL_HEADER.pack(PCAP_MAGIC, 2, 4, 0, 0, 65535, LINKTYPE_ETHERNET))
        while count < max_packets:
            now = time.perf_counter()
            if now >= end_t:
                break
            if stop_file and os.path.exists(stop_file):
                break
            rlist, _, _ = select.select([sock], [], [], min(0.05, max(0.005, end_t - now)))
            if not rlist:
                continue
            try:
                frame = sock.recv(65535)
            except BlockingIOError:
                continue
            ts = time.time()
            sec = int(ts)
            usec = int((ts - sec) * 1_000_000)
            fp.write(PCAP_PKT_HEADER.pack(sec, usec, len(frame), len(frame)))
            fp.write(frame)
            count += 1
    sock.close()
    return count


def analyze_pcap(pcap_path: str | Path, filter_dst_port: int | None = None) -> dict:
    """Parse a standard Ethernet libpcap file and extract IPv4/UDP/fragment/DSCP/magic stats."""
    path = Path(pcap_path)
    raw = path.read_bytes()
    if len(raw) < PCAP_GLOBAL_HEADER.size:
        raise ValueError(f"Invalid pcap file: {pcap_path}")
    magic, maj, min_v, _, _, _, linktype = PCAP_GLOBAL_HEADER.unpack_from(raw, 0)
    if magic != PCAP_MAGIC:
        raise ValueError(f"Unexpected pcap magic: {hex(magic)}")

    pos = PCAP_GLOBAL_HEADER.size
    total_frames = 0
    ipv4_pkts = 0
    udp_pkts = 0
    ip_fragments = 0
    mf_set_pkts = 0
    non_zero_offset_pkts = 0
    df_set_pkts = 0
    dscp_counts: dict[str, int] = {}
    magic_counts: dict[str, int] = {}
    ip_id_frags: dict[int, int] = {}
    wire_lengths: list[int] = []
    sample_headers: list[dict] = []

    while pos + PCAP_PKT_HEADER.size <= len(raw):
        sec, usec, incl_len, orig_len = PCAP_PKT_HEADER.unpack_from(raw, pos)
        pos += PCAP_PKT_HEADER.size
        pkt = raw[pos:pos + incl_len]
        pos += incl_len
        total_frames += 1

        if len(pkt) < 14:
            continue
        ethertype = struct.unpack_from("!H", pkt, 12)[0]
        if ethertype != 0x0800 or len(pkt) < 34:
            continue
        ipv4_pkts += 1
        ip_hdr = pkt[14:]
        ver_ihl = ip_hdr[0]
        ihl = (ver_ihl & 0x0F) * 4
        tos = ip_hdr[1]
        tot_len, ip_id, flags_frag = struct.unpack_from("!HHH", ip_hdr, 2)
        proto = ip_hdr[9]
        src_ip = socket.inet_ntoa(ip_hdr[12:16])
        dst_ip = socket.inet_ntoa(ip_hdr[16:20])

        df = bool(flags_frag & 0x4000)
        mf = bool(flags_frag & 0x2000)
        frag_off = (flags_frag & 0x1FFF) * 8
        is_frag = mf or frag_off > 0

        if proto != 17:
            continue

        # For first fragment (frag_off == 0), inspect UDP header
        src_port = dst_port = udp_len = None
        app_magic = None
        if frag_off == 0 and len(ip_hdr) >= ihl + 8:
            src_port, dst_port, udp_len, _ = struct.unpack_from("!HHHH", ip_hdr, ihl)
            app_payload = ip_hdr[ihl + 8:]
            if len(app_payload) >= 2:
                m2 = app_payload[:2]
                if m2 in (b"VR", b"XF", b"GT", b"FB", b"SE"):
                    app_magic = m2.decode("ascii")
        if filter_dst_port is not None and frag_off == 0 and dst_port != filter_dst_port:
            continue

        udp_pkts += 1
        wire_lengths.append(tot_len)
        if df:
            df_set_pkts += 1
        if mf:
            mf_set_pkts += 1
        if frag_off > 0:
            non_zero_offset_pkts += 1
        if is_frag:
            ip_fragments += 1
            ip_id_frags[ip_id] = ip_id_frags.get(ip_id, 0) + 1
        tos_key = f"0x{tos:02x}"
        dscp_counts[tos_key] = dscp_counts.get(tos_key, 0) + 1
        if app_magic:
            magic_counts[app_magic] = magic_counts.get(app_magic, 0) + 1
        if len(sample_headers) < 12:
            sample_headers.append(
                {
                    "ts": round(sec + usec / 1e6, 6),
                    "src": src_ip,
                    "dst": dst_ip,
                    "ip_id": ip_id,
                    "tot_len": tot_len,
                    "tos": tos_key,
                    "df": df,
                    "mf": mf,
                    "frag_offset": frag_off,
                    "dst_port": dst_port,
                    "app_magic": app_magic,
                }
            )

    frags_per_datagram = list(ip_id_frags.values())
    return {
        "pcap_path": str(path),
        "pcap_bytes": len(raw),
        "pcap_version": f"{maj}.{min_v}",
        "linktype": linktype,
        "total_eth_frames": total_frames,
        "ipv4_pkts": ipv4_pkts,
        "udp_or_frag_pkts": udp_pkts,
        "ip_fragments_total": ip_fragments,
        "mf_set_pkts": mf_set_pkts,
        "non_zero_offset_pkts": non_zero_offset_pkts,
        "df_set_pkts": df_set_pkts,
        "fragmented_datagrams": len(ip_id_frags),
        "frags_per_datagram_min": min(frags_per_datagram) if frags_per_datagram else 0,
        "frags_per_datagram_max": max(frags_per_datagram) if frags_per_datagram else 0,
        "max_ip_tot_len": max(wire_lengths) if wire_lengths else 0,
        "min_ip_tot_len": min(wire_lengths) if wire_lengths else 0,
        "dscp_tos_counts": dscp_counts,
        "app_magic_counts": magic_counts,
        "sample_headers": sample_headers,
    }


def _cli() -> None:
    ap = argparse.ArgumentParser(description="5-node Linux netns virtual testbed helper")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("probe", help="Inspect kernel netns/tc/iptables capabilities")
    sub.add_parser("selftest", help="Bring up 5-node netns topology and verify ping routing")

    p_cap = sub.add_parser("sniff", help="Capture AF_PACKET frames to a Wireshark .pcap file")
    p_cap.add_argument("--iface", required=True)
    p_cap.add_argument("--out", required=True)
    p_cap.add_argument("--duration", type=float, default=5.0)
    p_cap.add_argument("--max-packets", type=int, default=50000)
    p_cap.add_argument("--stop-file", default="")

    p_ana = sub.add_parser("analyze", help="Analyze a captured .pcap file")
    p_ana.add_argument("pcap")

    args = ap.parse_args()
    if args.cmd == "probe":
        print(json.dumps(detect_kernel_capabilities(), indent=2))
        return
    if args.cmd == "sniff":
        n = capture_pcap_in_current_ns(
            args.iface,
            args.out,
            duration_s=args.duration,
            max_packets=args.max_packets,
            stop_file=args.stop_file or None,
        )
        print(json.dumps({"captured_frames": n, "out": args.out}))
        return
    if args.cmd == "analyze":
        print(json.dumps(analyze_pcap(args.pcap), indent=2))
        return
    if args.cmd == "selftest":
        ensure_userns_root()
        caps = detect_kernel_capabilities()
        with FiveNodeTopology() as topo:
            ping_res = topo.verify_connectivity()
            nat_ok = topo.enable_r1_nat()
            pfifo_ok = topo.apply_kernel_pfifo("r1", "veth-r1b", 20)
            print(
                json.dumps(
                    {
                        "capabilities": caps,
                        "connectivity": ping_res,
                        "r1_iptables_nat": nat_ok,
                        "r1_kernel_pfifo": pfifo_ok,
                    },
                    indent=2,
                )
            )


if __name__ == "__main__":
    _cli()
