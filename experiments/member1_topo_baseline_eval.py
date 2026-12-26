"""
experiments/member1_topo_baseline_eval.py — 成员 1：五节点 netns 拓扑、分片抓包审计与平台对比实测

在真实五节点 Linux Network Namespace 拓扑（H1–R1–S1–H2/S2, MTU=1500）上完成：
  1. 真实内核 IPv4 分片 Wireshark .pcap 抓包审计：
     - max_datagram=60000 B（在 MTU=1500 下由 Linux 内核强制切分为 34 片 IPv4 分片，MF=1）
     - 显式 max_datagram=1400 B（N=37 应用层分片，内核零 IP 分片，MF=0）
  2. 分片脆弱性梯度实测（p in {0%, 1%, 2%, 5%}）：
     - 在真实 5 节点链路上对比 60000 B 内核 IPv4 分片（逐 IP 分片丢失）与 1400 B 应用层分片
       的真实 OpenCV 解码帧率与坏帧率，与理论公式 1-(1-p)^N 及 Round 1 DES 仿真横向对标；
  3. 仿真与实网平台特性及保真度定量对比表（Python DES vs Linux netns/veth vs Mininet vs ns-3）。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path
import random
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

import cv2
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import protocol
import netns_topo

HERE = Path(__file__).resolve().parent
OUT = HERE / "member1"
PCAP_DIR = HERE / "pcaps"
JPEG_PATH = HERE / "round1_sample_50000B.jpg"
LOSS_POINTS = (0.0, 0.01, 0.02, 0.05)


def run_worker_send(dst_ip: str, dst_port: int, max_datagram: int, frames: int, interval_s: float) -> None:
    jpeg = JPEG_PATH.read_bytes()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    # Clear DF (IP_MTU_DISCOVER = IP_PMTUDISC_DONT = 0) so Linux kernel fragments 60 kB UDP datagrams at MTU=1500
    IP_MTU_DISCOVER = getattr(socket, "IP_MTU_DISCOVER", 10)
    IP_PMTUDISC_DONT = 0
    try:
        sock.setsockopt(socket.IPPROTO_IP, IP_MTU_DISCOVER, IP_PMTUDISC_DONT)
    except OSError:
        pass
    for fid in range(frames):
        dgrams = list(protocol.fragment(fid, jpeg, int(time.time() * 1000), max_datagram=max_datagram))
        for d in dgrams:
            sock.sendto(d, (dst_ip, dst_port))
        if interval_s > 0:
            time.sleep(interval_s)
    sock.close()


def run_worker_recv(port: int, expected_frames: int, timeout_s: float, out_json: str) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    sock.bind(("0.0.0.0", port))
    sock.settimeout(0.05)

    assembler = protocol.FrameAssembler(timeout=0.4)
    decoded = 0
    recv_dgrams = 0
    t_end = time.perf_counter() + timeout_s
    while time.perf_counter() < t_end and decoded < expected_frames:
        try:
            data, _ = sock.recvfrom(65535)
        except socket.timeout:
            assembler.expire()
            continue
        recv_dgrams += 1
        done = assembler.push(data)
        if done is not None:
            _, jpeg_bytes, _ = done
            img = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                decoded += 1
    assembler.expire(now=time.time() + 10.0)
    sock.close()
    Path(out_json).write_text(
        json.dumps(
            {
                "expected_frames": expected_frames,
                "decoded_frames": decoded,
                "recv_dgrams": recv_dgrams,
                "flr": 1.0 - decoded / max(1, expected_frames),
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def run_worker_ipfrag_dropper(in_iface: str, out_iface: str, loss_p: float, seed: int, duration_s: float, out_json: str) -> None:
    """Raw AF_PACKET L2/L3 bridge on R1 that drops individual IPv4 fragments at rate loss_p.

    This tests genuine kernel IPv4 reassembly fragility: losing even 1 of the 34 kernel
    IPv4 fragments causes H2's Linux kernel to silently discard the entire 50,020 B UDP datagram!
    """
    # Capture incoming IPv4 packets from H1 on veth-r1a and count/drop fragments
    rx = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0800))
    rx.bind((in_iface, 0))
    rx.settimeout(0.05)
    tx = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_RAW)
    tx.setsockopt(socket.IPPROTO_IP, socket.IP_HDRINCL, 1)

    rng = random.Random(seed)
    seen_ip = 0
    dropped_ip = 0
    forwarded_ip = 0
    mf_count = 0
    t_end = time.perf_counter() + duration_s

    while time.perf_counter() < t_end:
        try:
            eth_frame, addr = rx.recvfrom(65535)
        except socket.timeout:
            continue
        # Only incoming packets (pkttype == 0 PACKET_HOST / forwarded)
        if len(addr) >= 3 and addr[2] == socket.PACKET_OUTGOING:
            continue
        if len(eth_frame) < 34:
            continue
        ip_pkt = eth_frame[14:]
        if (ip_pkt[0] >> 4) != 4 or ip_pkt[9] != 17:
            continue
        dst_ip = socket.inet_ntoa(ip_pkt[16:20])
        if dst_ip != "10.10.3.2":
            continue
        flags_frag = struct.unpack_from("!H", ip_pkt, 6)[0]
        if flags_frag & 0x2000:
            mf_count += 1
        seen_ip += 1
        if loss_p > 0.0 and rng.random() < loss_p:
            dropped_ip += 1
            continue
        try:
            tx.sendto(ip_pkt, (dst_ip, 0))
            forwarded_ip += 1
        except OSError:
            pass

    rx.close()
    tx.close()
    Path(out_json).write_text(
        json.dumps(
            {
                "seen_ip_pkts": seen_ip,
                "dropped_ip_pkts": dropped_ip,
                "forwarded_ip_pkts": forwarded_ip,
                "mf_set_pkts": mf_count,
                "measured_loss": (dropped_ip / seen_ip) if seen_ip else 0.0,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def run_all(frames: int = 120) -> dict:
    netns_topo.ensure_userns_root()
    OUT.mkdir(parents=True, exist_ok=True)
    PCAP_DIR.mkdir(parents=True, exist_ok=True)

    caps = netns_topo.detect_kernel_capabilities()
    script = str(Path(__file__).resolve())
    topo_script = str((HERE / "netns_topo.py").resolve())
    gw_script = str((HERE / "r1_gateway.py").resolve())

    with netns_topo.FiveNodeTopology(mtu=1500) as topo:
        connectivity = topo.verify_connectivity()

        # ------------------------------------------------------------------
        # Part A: Genuine Wireshark .pcap captures on R1 (60000 B vs 1400 B)
        # ------------------------------------------------------------------
        pcap_60k = PCAP_DIR / "m1_60kB_ipv4_frag.pcap"
        pcap_1400 = PCAP_DIR / "m1_1400B_app_frag.pcap"

        with tempfile.TemporaryDirectory() as tmp:
            # 1) 60000 B capture (5 frames -> 5 x 34 = 170 IPv4 fragments!)
            stop1 = Path(tmp) / "stop1"
            rx1_out = Path(tmp) / "rx1.json"
            p_rx = topo.popen_node("h2", [sys.executable, script, "_recv", "--port", "9510", "--frames", "5", "--timeout", "3.0", "--out", str(rx1_out)])
            p_cap = topo.popen_node("r1", [sys.executable, topo_script, "sniff", "--iface", "veth-r1a", "--out", str(pcap_60k), "--duration", "2.5", "--stop-file", str(stop1)])
            time.sleep(0.25)
            topo.exec_node("h1", [sys.executable, script, "_send", "--dst-ip", "10.10.3.2", "--dst-port", "9510", "--max-datagram", "60000", "--frames", "5", "--interval", "0.06"])
            time.sleep(0.3)
            stop1.write_text("1")
            p_cap.wait(timeout=5)
            p_rx.wait(timeout=5)

            # 2) 1400 B capture (5 frames -> 5 x 37 = 185 UDP packets, 0 IPv4 fragments!)
            stop2 = Path(tmp) / "stop2"
            rx2_out = Path(tmp) / "rx2.json"
            p_rx2 = topo.popen_node("h2", [sys.executable, script, "_recv", "--port", "9511", "--frames", "5", "--timeout", "3.0", "--out", str(rx2_out)])
            p_cap2 = topo.popen_node("r1", [sys.executable, topo_script, "sniff", "--iface", "veth-r1a", "--out", str(pcap_1400), "--duration", "2.5", "--stop-file", str(stop2)])
            time.sleep(0.25)
            topo.exec_node("h1", [sys.executable, script, "_send", "--dst-ip", "10.10.3.2", "--dst-port", "9511", "--max-datagram", "1400", "--frames", "5", "--interval", "0.06"])
            time.sleep(0.3)
            stop2.write_text("1")
            p_cap2.wait(timeout=5)
            p_rx2.wait(timeout=5)

        pcap_60k_stats = netns_topo.analyze_pcap(pcap_60k)
        pcap_1400_stats = netns_topo.analyze_pcap(pcap_1400)

        # ------------------------------------------------------------------
        # Part B: Reassembly fragility gradient p in {0%, 1%, 2%, 5%}
        # ------------------------------------------------------------------
        rows = []
        # Disable kernel forwarding on R1 during raw-fragment-drop test for 60000 B
        # so packets only traverse our per-fragment dropper without duplicating!
        for idx, p_val in enumerate(LOSS_POINTS):
            # B1: 60000 B kernel IPv4 fragmentation (34 IPv4 fragments/frame)
            topo.exec_node("r1", ["sysctl", "-w", "net.ipv4.ip_forward=0"])
            with tempfile.TemporaryDirectory() as tmp:
                rx_out = Path(tmp) / "rx60k.json"
                gw_out = Path(tmp) / "gw60k.json"
                dur = frames * 0.012 + 1.2
                p_rx = topo.popen_node("h2", [sys.executable, script, "_recv", "--port", "9520", "--frames", str(frames), "--timeout", f"{dur + 0.8:.2f}", "--out", str(rx_out)])
                p_drop = topo.popen_node("r1", [sys.executable, script, "_ipfrag_drop", "--in-iface", "veth-r1a", "--out-iface", "veth-r1b", "--loss-p", str(p_val), "--seed", str(20261111 + idx * 10), "--duration", f"{dur:.2f}", "--out", str(gw_out)])
                time.sleep(0.2)
                topo.exec_node("h1", [sys.executable, script, "_send", "--dst-ip", "10.10.3.2", "--dst-port", "9520", "--max-datagram", "60000", "--frames", str(frames), "--interval", "0.010"])
                p_drop.wait(timeout=dur + 5)
                p_rx.wait(timeout=dur + 5)
                rx_res = json.loads(rx_out.read_text())
                gw_res = json.loads(gw_out.read_text())
            n_ip = pcap_60k_stats["frags_per_datagram_max"] or 34
            th_flr_60k = 1.0 - (1.0 - p_val) ** n_ip
            rows.append({
                "mode": "ipv4_frag_60000B",
                "n_units": n_ip,
                "target_loss": p_val,
                "measured_loss": round(gw_res["measured_loss"], 5),
                "frames": frames,
                "decoded_frames": rx_res["decoded_frames"],
                "measured_flr": round(rx_res["flr"], 5),
                "theory_flr": round(th_flr_60k, 5),
                "effective_fps_at_20": round(20.0 * (1.0 - rx_res["flr"]), 3),
                "mf_fragments_seen": gw_res["mf_set_pkts"],
            })

            # B2: 1400 B explicit app fragmentation (N=37 shards, 0 IPv4 fragments)
            topo.exec_node("r1", ["sysctl", "-w", "net.ipv4.ip_forward=1"])
            with tempfile.TemporaryDirectory() as tmp:
                rx_out = Path(tmp) / "rx1400.json"
                gw_out = Path(tmp) / "gw1400.json"
                ready = Path(tmp) / "ready"
                dur = frames * 0.014 + 1.5
                p_rx = topo.popen_node("h2", [sys.executable, script, "_recv", "--port", "9521", "--frames", str(frames), "--timeout", f"{dur + 0.8:.2f}", "--out", str(rx_out)])
                p_gw = topo.popen_node("r1", [
                    sys.executable, gw_script,
                    "--listen-host", "10.10.1.1", "--listen-port", "9521",
                    "--upstream-host", "10.10.3.2", "--upstream-port", "9521",
                    "--disable-rate-limit",
                    "--loss-mode", "bernoulli" if p_val > 0 else "none",
                    "--loss-p", str(p_val),
                    "--seed", str(20261111 + idx * 10 + 1),
                    "--ready-file", str(ready),
                    "--stats-out", str(gw_out),
                ])
                while not ready.exists():
                    time.sleep(0.05)
                topo.exec_node("h1", [sys.executable, script, "_send", "--dst-ip", "10.10.1.1", "--dst-port", "9521", "--max-datagram", "1400", "--frames", str(frames), "--interval", "0.012"])
                time.sleep(0.5)
                p_gw.terminate()
                p_gw.wait(timeout=5)
                p_rx.wait(timeout=dur + 5)
                rx_res = json.loads(rx_out.read_text())
                gw_res = json.loads(gw_out.read_text())
            th_flr_1400 = 1.0 - (1.0 - p_val) ** 37
            rows.append({
                "mode": "app_frag_1400B",
                "n_units": 37,
                "target_loss": p_val,
                "measured_loss": round(gw_res["channel_loss"]["measured_loss"], 5),
                "frames": frames,
                "decoded_frames": rx_res["decoded_frames"],
                "measured_flr": round(rx_res["flr"], 5),
                "theory_flr": round(th_flr_1400, 5),
                "effective_fps_at_20": round(20.0 * (1.0 - rx_res["flr"]), 3),
                "mf_fragments_seen": 0,
            })

    # Load Round 1 DES baseline for platform comparison
    r1_des = {}
    r1_path = HERE / "round1_summary.json"
    if r1_path.exists():
        r1_des = json.loads(r1_path.read_text(encoding="utf-8"))

    platform_table = [
        {
            "platform": "Python DES (Round 1-3)",
            "kernel_stack": "None (discrete-event model)",
            "real_ipv4_frag_pcap": "No (modeled N=34/37)",
            "runtime_cost": "~1-3 s / 1000 frames",
            "fidelity_limit": "Infinite buffer & idealized IID/clock assumptions",
            "p2_flr_1400B": 0.5450,
        },
        {
            "platform": "Linux netns + veth (This 5-Node Testbed)",
            "kernel_stack": f"Real Linux {caps['kernel_release']} IPv4/UDP/veth/iptables",
            "real_ipv4_frag_pcap": "Yes (AF_PACKET Wireshark .pcap; MF=1 verified)",
            "runtime_cost": "Real-time / accelerated wall-clock",
            "fidelity_limit": "No sch_netem/sch_prio in container kernel -> R1 gateway engine",
            "p2_flr_1400B": next(r["measured_flr"] for r in rows if r["mode"] == "app_frag_1400B" and r["target_loss"] == 0.02),
        },
        {
            "platform": "Mininet (netns + OVS + tc)",
            "kernel_stack": "Real Linux kernel + Open vSwitch + tc netem/prio",
            "real_ipv4_frag_pcap": "Yes (tcpdump/Wireshark on OVS/veth)",
            "runtime_cost": "Real-time (requires root + sch_netem kernel)",
            "fidelity_limit": "Shares host CPU; high-rate timing jitter under load",
            "p2_flr_1400B": None,
        },
        {
            "platform": "ns-3 (Discrete Packet Simulator)",
            "kernel_stack": "Simulated L1/L2 (802.11 MAC/PHY, Rayleigh fading)",
            "real_ipv4_frag_pcap": "Yes (synthetic PCAP export)",
            "runtime_cost": "High (C++ compilation + event-level PHY overhead)",
            "fidelity_limit": "Does not run production Python OpenCV/socket code directly",
            "p2_flr_1400B": None,
        },
    ]

    # Save CSV & JSON
    csv_path = OUT / "fragmentation_baseline.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    summary = {
        "capabilities": caps,
        "connectivity": connectivity,
        "pcap_60kB": pcap_60k_stats,
        "pcap_1400B": pcap_1400_stats,
        "fragmentation_rows": rows,
        "platform_comparison": platform_table,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Plot figure
    fig, axes = plt.subplots(1, 2, figsize=(11.5, 4.6), dpi=160)
    ps = [p * 100 for p in LOSS_POINTS]
    r60 = [r for r in rows if r["mode"] == "ipv4_frag_60000B"]
    r14 = [r for r in rows if r["mode"] == "app_frag_1400B"]

    ax = axes[0]
    ax.plot(ps, [r["measured_flr"] * 100 for r in r60], "o-", color="#d62728", lw=2, label="60 kB Kernel IPv4 Frag (N=34, netns)")
    ax.plot(ps, [r["theory_flr"] * 100 for r in r60], "--", color="#d62728", alpha=0.5, label="Theory 1-(1-p)^34")
    ax.plot(ps, [r["measured_flr"] * 100 for r in r14], "s-", color="#1f77b4", lw=2, label="1400 B App Frag (N=37, netns)")
    ax.plot(ps, [r["theory_flr"] * 100 for r in r14], "--", color="#1f77b4", alpha=0.5, label="Theory 1-(1-p)^37")
    ax.set_xlabel("Packet / IP Fragment Loss Rate p (%)")
    ax.set_ylabel("Frame Loss Rate (%)")
    ax.set_title("Member 1: Kernel IPv4 Frag vs App Frag (5-Node netns)")
    ax.grid(True, ls=":", alpha=0.6)
    ax.legend(fontsize=8)

    ax2 = axes[1]
    labels = ["60 kB\n(Kernel IPv4)", "1400 B\n(App MTU-Safe)"]
    x = np.arange(len(labels))
    w_bar = 0.34
    ip_frags_per_frame = [
        pcap_60k_stats["ip_fragments_total"] / 5.0,
        pcap_1400_stats["ip_fragments_total"] / 5.0,
    ]
    wire_pkts_per_frame = [
        pcap_60k_stats["udp_or_frag_pkts"] / 5.0,
        pcap_1400_stats["udp_or_frag_pkts"] / 5.0,
    ]
    b1 = ax2.bar(x - w_bar / 2, wire_pkts_per_frame, w_bar, color="#4c78a8", label="Wire IPv4 Packets / Frame")
    b2 = ax2.bar(x + w_bar / 2, ip_frags_per_frame, w_bar, color="#e45756", label="Kernel IPv4 Fragments (MF/Off>0)")
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax2.text(bar.get_x() + bar.get_width() / 2, h + 0.6, f"{h:.0f}", ha="center", va="bottom", fontsize=9)
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels)
    ax2.set_ylabel("Packets per 50,000 B JPEG Frame")
    ax2.set_title("PCAP Wire Audit on R1 veth-r1a (MTU=1500)")
    ax2.set_ylim(0, 44)
    ax2.grid(True, axis="y", ls=":", alpha=0.6)
    ax2.legend(fontsize=8)

    plt.tight_layout()
    fig.savefig(OUT / "fig_member1_frag_baseline.png")
    plt.close(fig)
    print(json.dumps({"pcap_60k_frags_per_frame": ip_frags_per_frame[0], "pcap_1400_frags_per_frame": ip_frags_per_frame[1], "rows": rows}, indent=2))
    return summary


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "_send":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--dst-ip", required=True)
        ap.add_argument("--dst-port", type=int, required=True)
        ap.add_argument("--max-datagram", type=int, required=True)
        ap.add_argument("--frames", type=int, required=True)
        ap.add_argument("--interval", type=float, default=0.05)
        a = ap.parse_args()
        run_worker_send(a.dst_ip, a.dst_port, a.max_datagram, a.frames, a.interval)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_recv":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--port", type=int, required=True)
        ap.add_argument("--frames", type=int, required=True)
        ap.add_argument("--timeout", type=float, required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        run_worker_recv(a.port, a.frames, a.timeout, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_ipfrag_drop":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--in-iface", required=True)
        ap.add_argument("--out-iface", required=True)
        ap.add_argument("--loss-p", type=float, required=True)
        ap.add_argument("--seed", type=int, default=20261111)
        ap.add_argument("--duration", type=float, required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        run_worker_ipfrag_dropper(a.in_iface, a.out_iface, a.loss_p, a.seed, a.duration, a.out)
        return

    ap = argparse.ArgumentParser(description="Member 1 5-node netns baseline & PCAP evaluation")
    ap.add_argument("--frames", type=int, default=120)
    args = ap.parse_args()
    run_all(frames=args.frames)


if __name__ == "__main__":
    main()
