"""
experiments/r1_gateway.py — R1 无线弱网接入网关实时转发与劣化引擎

运行在五节点拓扑的 R1 命名空间中（监听 10.10.1.1），当宿主内核未编译
CONFIG_NET_SCH_NETEM / CONFIG_NET_SCH_PRIO 时，作为真实 Linux netns/veth
拓扑上的精确瓶颈网关，提供：
  1. 10 Mbps（可配）非抢占串行化速率整形 + 有限队列深度（limit=20/30）Tail-Drop；
  2. FIFO 与非抢占严格优先级双队列（依据真实 IPv4 IP_TOS/DSCP 或报文魔数分类）；
  3. 无线信道丢包模型：无丢包 / Bernoulli 独立丢包 / Gilbert-Elliott 两状态突发丢包 /
     动态阶梯丢包脚本（如 0-10s:0%, 10-20s:2%, 20-30s:5%, 30-40s:1%）；
  4. 双向 NAT 映射与可配置映射老化时间（15 s / 30 s），支持反向 ACK / FB 反馈报文透传。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import select
import signal
import socket
import struct
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import qos


class LossChannel:
    """Supports none / bernoulli / gemodel / stepped packet loss models."""

    def __init__(
        self,
        mode: str = "none",
        loss_p: float = 0.0,
        p_gb: float = 0.00510204,
        p_bg: float = 0.25,
        loss_good: float = 0.0,
        loss_bad: float = 1.0,
        schedule: list[tuple[float, float]] | None = None,
        seed: int = 20261111,
    ):
        self.mode = mode
        self.loss_p = float(loss_p)
        self.p_gb = float(p_gb)
        self.p_bg = float(p_bg)
        self.loss_good = float(loss_good)
        self.loss_bad = float(loss_bad)
        self.schedule = sorted(schedule or [], key=lambda x: x[0])
        self.rng = random.Random(seed)
        self.bad = False
        self.start_t = time.perf_counter()

        self.seen = 0
        self.dropped = 0
        self._run = 0
        self.bursts: list[int] = []

    def current_target_loss(self, now: float) -> float:
        if self.mode == "bernoulli":
            return self.loss_p
        if self.mode == "stepped" and self.schedule:
            el = max(0.0, now - self.start_t)
            p = self.schedule[0][1]
            for t_mark, p_val in self.schedule:
                if el >= t_mark:
                    p = p_val
                else:
                    break
            return p
        return 0.0

    def should_drop(self, now: float) -> bool:
        self.seen += 1
        if self.mode == "none":
            lost = False
        elif self.mode == "bernoulli":
            lost = self.rng.random() < self.loss_p
        elif self.mode == "stepped":
            lost = self.rng.random() < self.current_target_loss(now)
        elif self.mode == "gemodel":
            lost = self.rng.random() < (self.loss_bad if self.bad else self.loss_good)
            if self.bad:
                if self.rng.random() < self.p_bg:
                    self.bad = False
            elif self.rng.random() < self.p_gb:
                self.bad = True
        else:
            lost = False

        if lost:
            self.dropped += 1
            self._run += 1
        elif self._run > 0:
            self.bursts.append(self._run)
            self._run = 0
        return lost

    def summary(self) -> dict:
        if self._run > 0:
            self.bursts.append(self._run)
            self._run = 0
        return {
            "mode": self.mode,
            "seen": self.seen,
            "dropped": self.dropped,
            "measured_loss": (self.dropped / self.seen) if self.seen else 0.0,
            "mean_burst": (sum(self.bursts) / len(self.bursts)) if self.bursts else 0.0,
            "burst_count": len(self.bursts),
        }


def parse_schedule(spec: str) -> list[tuple[float, float]]:
    """Parse '0:0.0,10:0.02,20:0.05,30:0.01' into [(0.0, 0.0), ...]."""
    out = []
    if not spec:
        return out
    for item in spec.split(","):
        t_s, p_s = item.split(":")
        out.append((float(t_s.strip()), float(p_s.strip())))
    return out


def recv_with_tos(sock: socket.socket, bufsize: int = 65535) -> tuple[bytes, tuple[str, int], int | None]:
    """Receive UDP packet along with IPv4 IP_TOS ancillary byte when supported."""
    data, ancdata, _, addr = sock.recvmsg(bufsize, 256)
    tos = None
    for cmsg_level, cmsg_type, cmsg_data in ancdata:
        if cmsg_level == socket.IPPROTO_IP and cmsg_type in (socket.IP_TOS, getattr(socket, "IP_RECVTOS", 13)):
            if len(cmsg_data) >= 1:
                tos = cmsg_data[0]
                break
    return data, addr, tos


class R1Gateway:
    """Bidirectional UDP bottleneck + impairment + optional NAT-aging gateway."""

    def __init__(
        self,
        listen_host: str,
        listen_port: int,
        upstream_host: str,
        upstream_port: int,
        rate_bps: float = 10_000_000.0,
        limit: int = 30,
        queue_mode: str = "strict_priority",
        loss_channel: LossChannel | None = None,
        prop_delay_ms: float = 0.0,
        nat_timeout_s: float = 0.0,
        high_reserve: int = 0,
        drop_high_loss: bool = False,
        disable_rate_limit: bool = False,
    ):
        self.listen_addr = (listen_host, int(listen_port))
        self.upstream_addr = (upstream_host, int(upstream_port))
        self.loss_channel = loss_channel or LossChannel("none")
        self.prop_delay_s = float(prop_delay_ms) / 1000.0
        self.nat_timeout_s = float(nat_timeout_s)
        self.drop_high_loss = bool(drop_high_loss)
        self.disable_rate_limit = bool(disable_rate_limit)

        self.in_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.in_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.in_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
        self.in_sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8 * 1024 * 1024)
        try:
            self.in_sock.setsockopt(socket.IPPROTO_IP, getattr(socket, "IP_RECVTOS", 13), 1)
        except OSError:
            pass
        self.in_sock.bind(self.listen_addr)
        self.actual_port = self.in_sock.getsockname()[1]

        # NAT table: client_addr -> {"wan_sock": socket, "last_seen": float, "created": float}
        self._nat_lock = threading.Lock()
        self._nat_entries: dict[tuple[str, int], dict] = {}
        self.nat_expirations = 0
        self.reverse_forwarded = 0
        self.reverse_dropped_nat = 0
        self.tos_observed: dict[str, int] = {}

        self.scheduler = qos.LinkQueueScheduler(
            rate_bps=rate_bps,
            limit=limit,
            mode=queue_mode,
            high_reserve=high_reserve,
            send_fn=self._on_dequeued,
        )
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def _get_or_create_wan_sock(self, client_addr: tuple[str, int], now: float) -> socket.socket:
        with self._nat_lock:
            entry = self._nat_entries.get(client_addr)
            if entry is not None:
                if self.nat_timeout_s > 0.0 and (now - entry["last_seen"]) > self.nat_timeout_s:
                    # NAT mapping aged out -> close old ephemeral port and open a new one!
                    try:
                        entry["wan_sock"].close()
                    except OSError:
                        pass
                    del self._nat_entries[client_addr]
                    self.nat_expirations += 1
                    entry = None
                else:
                    entry["last_seen"] = now
                    return entry["wan_sock"]

            ws = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            ws.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            ws.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
            ws.bind(("0.0.0.0", 0))
            ws.settimeout(0.1)
            self._nat_entries[client_addr] = {
                "wan_sock": ws,
                "last_seen": now,
                "created": now,
                "last_tos": None,
            }
            t = threading.Thread(
                target=self._reverse_loop, args=(client_addr, ws), daemon=True
            )
            t.start()
            self._threads.append(t)
            return ws

    def _reverse_loop(self, client_addr: tuple[str, int], wan_sock: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                data, _ = wan_sock.recvfrom(65535)
            except socket.timeout:
                # Reap expired NAT mapping proactively
                if self.nat_timeout_s > 0.0:
                    now = time.perf_counter()
                    with self._nat_lock:
                        entry = self._nat_entries.get(client_addr)
                        if entry and entry["wan_sock"] is wan_sock and (now - entry["last_seen"]) > self.nat_timeout_s:
                            del self._nat_entries[client_addr]
                            self.nat_expirations += 1
                            try:
                                wan_sock.close()
                            except OSError:
                                pass
                            return
                continue
            except OSError:
                return

            now = time.perf_counter()
            with self._nat_lock:
                entry = self._nat_entries.get(client_addr)
                if entry is None or entry["wan_sock"] is not wan_sock:
                    self.reverse_dropped_nat += 1
                    return
                if self.nat_timeout_s > 0.0 and (now - entry["last_seen"]) > self.nat_timeout_s:
                    del self._nat_entries[client_addr]
                    self.nat_expirations += 1
                    self.reverse_dropped_nat += 1
                    try:
                        wan_sock.close()
                    except OSError:
                        pass
                    return
            try:
                self.in_sock.sendto(data, client_addr)
                self.reverse_forwarded += 1
            except OSError:
                pass

    def _on_dequeued(self, data: bytes, client_addr: tuple[str, int], pkt: qos.ScheduledPacket) -> None:
        now = time.perf_counter()
        # Apply wireless channel loss after serialization (optionally protect signaling/control)
        if not data.startswith((b"REG|", b"HBT|", b"ACK|", b"FB")):
            if pkt.priority == 1 or self.drop_high_loss:
                if self.loss_channel.should_drop(now):
                    return
        if self.prop_delay_s > 0.0:
            time.sleep(self.prop_delay_s)
        wan_sock = self._get_or_create_wan_sock(client_addr, now)
        try:
            target_tos = qos.DSCP_EF if pkt.priority == 0 else qos.DSCP_BE
            entry = self._nat_entries.get(client_addr)
            if entry is not None and entry.get("last_tos") != target_tos:
                qos.set_socket_dscp(wan_sock, target_tos)
                entry["last_tos"] = target_tos
            wan_sock.sendto(data, self.upstream_addr)
        except OSError:
            pass

    def start(self) -> None:
        self.loss_channel.start_t = time.perf_counter()
        if not self.disable_rate_limit:
            self.scheduler.start()
        t = threading.Thread(target=self._ingest_loop, daemon=True)
        t.start()
        self._threads.append(t)

    def _ingest_loop(self) -> None:
        self.in_sock.settimeout(0.1)
        while not self._stop.is_set():
            try:
                data, client_addr, tos = recv_with_tos(self.in_sock, 65535)
            except socket.timeout:
                continue
            except OSError:
                break
            now = time.perf_counter()
            if tos is not None:
                k = f"0x{tos:02x}"
                self.tos_observed[k] = self.tos_observed.get(k, 0) + 1
            if self.disable_rate_limit:
                prio = qos.classify_packet_priority(data, tos=tos)
                dummy = qos.ScheduledPacket(data, client_addr, prio, now, len(data) + qos.IPV4_UDP_OVERHEAD)
                self._on_dequeued(data, client_addr, dummy)
            else:
                self.scheduler.enqueue(data, client_addr, tos=tos, now=now)

    def stop(self) -> dict:
        self._stop.set()
        if not self.disable_rate_limit:
            self.scheduler.stop()
        try:
            self.in_sock.close()
        except OSError:
            pass
        with self._nat_lock:
            for entry in self._nat_entries.values():
                try:
                    entry["wan_sock"].close()
                except OSError:
                    pass
            self._nat_entries.clear()
        return self.stats()

    def stats(self) -> dict:
        return {
            "listen": f"{self.listen_addr[0]}:{self.actual_port}",
            "upstream": f"{self.upstream_addr[0]}:{self.upstream_addr[1]}",
            "disable_rate_limit": self.disable_rate_limit,
            "scheduler": self.scheduler.stats(),
            "channel_loss": self.loss_channel.summary(),
            "nat_timeout_s": self.nat_timeout_s,
            "nat_expirations": self.nat_expirations,
            "reverse_forwarded": self.reverse_forwarded,
            "reverse_dropped_nat": self.reverse_dropped_nat,
            "tos_observed": dict(self.tos_observed),
        }


def main() -> None:
    ap = argparse.ArgumentParser(description="R1 wireless bottleneck gateway engine")
    ap.add_argument("--listen-host", default="10.10.1.1")
    ap.add_argument("--listen-port", type=int, default=9600)
    ap.add_argument("--upstream-host", default="10.10.2.2")
    ap.add_argument("--upstream-port", type=int, default=9600)
    ap.add_argument("--rate-mbps", type=float, default=10.0)
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--queue-mode", choices=["fifo", "strict_priority"], default="strict_priority")
    ap.add_argument("--high-reserve", type=int, default=0)
    ap.add_argument("--loss-mode", choices=["none", "bernoulli", "gemodel", "stepped"], default="none")
    ap.add_argument("--loss-p", type=float, default=0.0)
    ap.add_argument("--p-gb", type=float, default=0.00510204)
    ap.add_argument("--p-bg", type=float, default=0.25)
    ap.add_argument("--schedule", default="")
    ap.add_argument("--seed", type=int, default=20261111)
    ap.add_argument("--prop-delay-ms", type=float, default=0.0)
    ap.add_argument("--nat-timeout-s", type=float, default=0.0)
    ap.add_argument("--disable-rate-limit", action="store_true")
    ap.add_argument("--stats-out", default="")
    ap.add_argument("--ready-file", default="")
    args = ap.parse_args()

    ch = LossChannel(
        mode=args.loss_mode,
        loss_p=args.loss_p,
        p_gb=args.p_gb,
        p_bg=args.p_bg,
        schedule=parse_schedule(args.schedule),
        seed=args.seed,
    )
    gw = R1Gateway(
        listen_host=args.listen_host,
        listen_port=args.listen_port,
        upstream_host=args.upstream_host,
        upstream_port=args.upstream_port,
        rate_bps=args.rate_mbps * 1_000_000.0,
        limit=args.limit,
        queue_mode=args.queue_mode,
        loss_channel=ch,
        prop_delay_ms=args.prop_delay_ms,
        nat_timeout_s=args.nat_timeout_s,
        high_reserve=args.high_reserve,
        disable_rate_limit=args.disable_rate_limit,
    )
    gw.start()
    if args.ready_file:
        Path(args.ready_file).write_text(str(gw.actual_port), encoding="utf-8")

    stop_ev = threading.Event()

    def _sig(_signum, _frame):
        stop_ev.set()

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)

    while not stop_ev.is_set():
        stop_ev.wait(0.2)

    summary = gw.stop()
    if args.stats_out:
        Path(args.stats_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.stats_out).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    else:
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
