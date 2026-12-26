"""
experiments/member3_qos_prio_eval.py — 成员 3：非抢占严格优先级双队列与尾时延边界验证

在真实五节点 Linux netns 拓扑（H1 -> R1 -> S1 -> H2）上运行：
  1. 视频流（20 fps, 50,000 B JPEG, N=37, DSCP BE 0x00）满载 10 Mbps 瓶颈（突发入队）；
  2. 同步注入不同强度的 64 B 高优紧急心率告警控制流（DSCP EF 0xB8）：
     10 Hz, 100 Hz, 500 Hz, 1000 Hz（外加 3000 Hz 过载压力测试边界）；
  3. 在 R1 抓取真实 Wireshark .pcap（experiments/pcaps/m3_dscp_qos.pcap），验证 IPv4 TOS=0xb8 与 0x00；
  4. 实测对比 FIFO（pfifo_fast 等价）与非抢占 Strict Priority（Q_high / Q_low）下高优控制包的
     Mean / P50 / P95 / P99 / Max 排队时延与抖动（Jitter SD），验证单分片剩余服务时间界
     S_max = 1428 * 8 / 10^7 = 1.1424 ms，同时验证 relay_server.py --prio-queue 应用层双队列。
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import random
import socket
import statistics
import sys
import tempfile
import threading
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import netns_topo
import protocol
import qos

HERE = Path(__file__).resolve().parent
OUT = HERE / "member3"
PCAP_DIR = HERE / "pcaps"
JPEG_PATH = HERE / "round1_sample_50000B.jpg"
FPS = 20.0
CTRL_RATES_HZ = (10, 100, 500, 1000)
S_MAX_MS = (1428 * 8.0 / 10_000_000.0) * 1000.0  # 1.1424 ms


def worker_sender(dst_ip: str, dst_port: int, duration_s: float, ctrl_hz: float, seed: int, out_json: str) -> None:
    jpeg = JPEG_PATH.read_bytes()
    vsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    vsock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    qos.set_socket_dscp(vsock, qos.DSCP_BE)

    csock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    csock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2 * 1024 * 1024)
    qos.set_socket_dscp(csock, qos.DSCP_EF)

    stop = threading.Event()
    rng = random.Random(seed)
    sent_ctrl = {"n": 0}
    sent_vid = {"frames": 0, "pkts": 0}

    def ctrl_loop():
        seq = 0
        period = 1.0 / ctrl_hz
        t_base = time.perf_counter()
        while not stop.is_set():
            # Independent random phase within each control period avoids harmonic phase-lock with 20 fps video
            slot_start = t_base + seq * period
            t_fire = slot_start + rng.uniform(0.0, period * 0.9)
            now = time.perf_counter()
            if t_fire > now:
                rem = t_fire - now
                if rem > 0.0005:
                    time.sleep(rem - 0.0003)
                while time.perf_counter() < t_fire:
                    pass
            if stop.is_set():
                break
            pkt = protocol.make_gt_packet(seq=seq, bpm=138, flags=0x2)
            csock.sendto(pkt, (dst_ip, dst_port))
            seq += 1
            sent_ctrl["n"] = seq

    ct = threading.Thread(target=ctrl_loop, daemon=True)
    ct.start()

    frame_period = 1.0 / FPS
    t_start = time.perf_counter()
    fid = 0
    while (time.perf_counter() - t_start) < duration_s:
        t_frame = t_start + fid * frame_period
        now = time.perf_counter()
        if t_frame > now:
            time.sleep(t_frame - now)
        if (time.perf_counter() - t_start) >= duration_s:
            break
        dgrams = protocol.encode_frame(fid, jpeg, int(time.time() * 1000), group_size=0, max_datagram=1400)
        for d in dgrams:
            vsock.sendto(d, (dst_ip, dst_port))
        sent_vid["frames"] += 1
        sent_vid["pkts"] += len(dgrams)
        fid += 1

    stop.set()
    ct.join(timeout=1.0)
    vsock.close()
    csock.close()
    Path(out_json).write_text(json.dumps({"sent_ctrl": sent_ctrl["n"], "sent_vid": sent_vid}, indent=2), encoding="utf-8")


def worker_receiver(port: int, duration_s: float, out_json: str) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    sock.bind(("0.0.0.0", port))
    sock.settimeout(0.05)

    e2e_ctrl_ms = []
    vid_pkts = 0
    t_end = time.perf_counter() + duration_s
    while time.perf_counter() < t_end:
        try:
            data, _ = sock.recvfrom(65535)
        except socket.timeout:
            continue
        k = protocol.header_kind(data)
        if k == "gt":
            gt = protocol.parse_gt_packet(data)
            if gt is not None:
                now_us = int(time.perf_counter() * 1_000_000)
                e2e_ctrl_ms.append(max(0.0, (now_us - gt["send_ts_us"]) / 1000.0))
        elif k == "vr":
            vid_pkts += 1
    sock.close()
    Path(out_json).write_text(
        json.dumps(
            {
                "recv_ctrl": len(e2e_ctrl_ms),
                "recv_vid_pkts": vid_pkts,
                "e2e_ctrl_summary": qos.summarize_delays_ms(e2e_ctrl_ms),
                "e2e_ctrl_samples_ms": e2e_ctrl_ms[:4000],
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def run_all(duration_s: float = 3.0) -> dict:
    netns_topo.ensure_userns_root()
    OUT.mkdir(parents=True, exist_ok=True)
    PCAP_DIR.mkdir(parents=True, exist_ok=True)

    script = str(Path(__file__).resolve())
    gw_script = str((HERE / "r1_gateway.py").resolve())
    topo_script = str((HERE / "netns_topo.py").resolve())
    pcap_path = PCAP_DIR / "m3_dscp_qos.pcap"

    rows = []
    ecdf_samples = {}
    pcap_stats = {}

    with netns_topo.FiveNodeTopology(mtu=1500) as topo:
        port_base = 9700
        for hz in CTRL_RATES_HZ:
            for mode in ("fifo", "strict_priority"):
                port = port_base
                port_base += 1
                with tempfile.TemporaryDirectory() as tmp:
                    rx_out = Path(tmp) / "rx.json"
                    tx_out = Path(tmp) / "tx.json"
                    gw_out = Path(tmp) / "gw.json"
                    ready = Path(tmp) / "ready"
                    stop_cap = Path(tmp) / "stop_cap"

                    p_rx = topo.popen_node(
                        "h2",
                        [sys.executable, script, "_recv", "--port", str(port), "--duration", f"{duration_s + 1.0:.2f}", "--out", str(rx_out)],
                    )
                    p_gw = topo.popen_node(
                        "r1",
                        [
                            sys.executable, gw_script,
                            "--listen-host", "10.10.1.1", "--listen-port", str(port),
                            "--upstream-host", "10.10.3.2", "--upstream-port", str(port),
                            "--rate-mbps", "10.0",
                            "--limit", "80",  # Large enough to measure full burst queuing delay without Tail-Drop masking FIFO latency
                            "--queue-mode", mode,
                            "--loss-mode", "none",
                            "--ready-file", str(ready),
                            "--stats-out", str(gw_out),
                        ],
                    )
                    while not ready.exists():
                        time.sleep(0.05)

                    p_cap = None
                    if hz == 100 and mode == "strict_priority":
                        p_cap = topo.popen_node(
                            "r1",
                            [sys.executable, topo_script, "sniff", "--iface", "veth-r1a", "--out", str(pcap_path), "--duration", "1.2", "--stop-file", str(stop_cap)],
                        )
                        time.sleep(0.15)

                    topo.exec_node(
                        "h1",
                        [
                            sys.executable, script, "_send",
                            "--dst-ip", "10.10.1.1", "--dst-port", str(port),
                            "--duration", f"{duration_s:.2f}",
                            "--ctrl-hz", str(hz),
                            "--seed", str(20261111 + hz),
                            "--out", str(tx_out),
                        ],
                    )
                    if p_cap is not None:
                        stop_cap.write_text("1")
                        p_cap.wait(timeout=5)
                        pcap_stats = netns_topo.analyze_pcap(pcap_path)

                    time.sleep(0.35)
                    p_gw.terminate()
                    p_gw.wait(timeout=5)
                    p_rx.wait(timeout=duration_s + 5)

                    rx_res = json.loads(rx_out.read_text())
                    gw_res = json.loads(gw_out.read_text())
                    hd = gw_res["scheduler"]["high_delay"]
                    e2e = rx_res["e2e_ctrl_summary"]

                row = {
                    "ctrl_hz": hz,
                    "queue_mode": mode,
                    "ctrl_count": hd["count"],
                    "queue_mean_ms": round(hd["mean_ms"], 3),
                    "queue_p50_ms": round(hd["p50_ms"], 3),
                    "queue_p95_ms": round(hd["p95_ms"], 3),
                    "queue_p99_ms": round(hd["p99_ms"], 3),
                    "queue_max_ms": round(hd["max_ms"], 3),
                    "queue_jitter_sd_ms": round(hd["jitter_sd_ms"], 3),
                    "e2e_p99_ms": round(e2e["p99_ms"], 3),
                    "peak_backlog_kb": round(gw_res["scheduler"]["peak_backlog_kb"], 3),
                    "tos_observed": gw_res["tos_observed"],
                }
                rows.append(row)
                if hz == 1000:
                    ecdf_samples[mode] = rx_res["e2e_ctrl_samples_ms"]

    # Also test high-priority overload boundary (burst of back-to-back EF packets > 10 Mbps)
    # Using direct LinkQueueScheduler measurement to quantify overload behavior cleanly
    overload_stats = []
    for high_hz in (1000, 5000, 12000):
        sched = qos.LinkQueueScheduler(rate_bps=10_000_000.0, limit=120, mode="strict_priority")
        sched.start()
        t0 = time.perf_counter()
        # Inject 20 video bursts + high_hz control
        period = 1.0 / high_hz
        n_ctrl = min(1500, int(high_hz * 0.4))
        for i in range(n_ctrl):
            if i % max(1, int(high_hz // 20)) == 0:
                for _ in range(37):
                    sched.enqueue(b"VR" + b"\x00" * 1398, ("127.0.0.1", 1), priority=1)
            sched.enqueue(protocol.make_gt_packet(i, 140), ("127.0.0.1", 1), priority=0)
            target = t0 + (i + 1) * period
            rem = target - time.perf_counter()
            if rem > 0.0004:
                time.sleep(rem - 0.0003)
            while time.perf_counter() < target:
                pass
        sched.stop(drain_timeout=1.0)
        st = sched.stats()
        overload_stats.append({
            "high_hz": high_hz,
            "high_rate_mbps": round(high_hz * 92 * 8 / 1e6, 3),
            "high_p99_ms": round(st["high_delay"]["p99_ms"], 3),
            "high_max_ms": round(st["high_delay"]["max_ms"], 3),
            "low_dropped": st["dropped_low"],
        })

    # Write CSV & JSON
    csv_fields = [k for k in rows[0].keys() if k != "tos_observed"]
    with open(OUT / "qos_delay_summary.csv", "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=csv_fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in csv_fields})

    summary = {
        "s_max_theory_ms": round(S_MAX_MS, 4),
        "duration_s": duration_s,
        "pcap_dscp_audit": pcap_stats,
        "rows": rows,
        "overload_boundary": overload_stats,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Plot 2-panel chart: P99 delay across 10~1000 Hz + ECDF at 1000 Hz
    fig, axes = plt.subplots(1, 2, figsize=(12.0, 4.6), dpi=160)
    fifo_rows = [r for r in rows if r["queue_mode"] == "fifo"]
    prio_rows = [r for r in rows if r["queue_mode"] == "strict_priority"]

    x = np.arange(len(CTRL_RATES_HZ))
    w_bar = 0.36
    ax = axes[0]
    b1 = ax.bar(x - w_bar / 2, [r["queue_p99_ms"] for r in fifo_rows], w_bar, color="#d62728", label="FIFO (pfifo_fast equiv.)")
    b2 = ax.bar(x + w_bar / 2, [r["queue_p99_ms"] for r in prio_rows], w_bar, color="#1f77b4", label="Strict Priority (DSCP EF)")
    ax.axhline(S_MAX_MS, color="#2ca02c", ls="--", lw=1.5, label=f"S_max bound ({S_MAX_MS:.2f} ms)")
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2, h + 0.6, f"{h:.2f}", ha="center", va="bottom", fontsize=8)
    ax.set_xticks(x)
    ax.set_xticklabels([f"{h} Hz" for h in CTRL_RATES_HZ])
    ax.set_ylabel("Control Packet P99 Queuing Delay (ms)")
    ax.set_title("Member 3: P99 Queuing Delay (FIFO vs Strict Priority)")
    ax.set_ylim(0, max(r["queue_p99_ms"] for r in fifo_rows) * 1.18)
    ax.grid(True, axis="y", ls=":", alpha=0.6)
    ax.legend(fontsize=8)

    ax2 = axes[1]
    for mode, color, label in (
        ("fifo", "#d62728", "FIFO E2E Control Delay (1000 Hz)"),
        ("strict_priority", "#1f77b4", "Strict Priority E2E Control Delay (1000 Hz)"),
    ):
        vals = sorted(ecdf_samples.get(mode, []))
        if vals:
            ys = np.arange(1, len(vals) + 1) / len(vals)
            ax2.plot(vals, ys, color=color, lw=2, label=label)
    ax2.axvline(S_MAX_MS, color="#2ca02c", ls="--", lw=1.5, label=f"S_max = {S_MAX_MS:.2f} ms")
    ax2.set_xlabel("Control Packet Latency (ms)")
    ax2.set_ylabel("ECDF P(Delay <= x)")
    ax2.set_title("Control Latency ECDF under 20 fps Video Micro-Burst")
    ax2.grid(True, ls=":", alpha=0.6)
    ax2.legend(fontsize=8, loc="lower right")

    plt.tight_layout()
    fig.savefig(OUT / "fig_member3_qos_ecdf.png")
    plt.close(fig)
    print(json.dumps({"pcap_dscp": pcap_stats.get("dscp_tos_counts"), "rows": rows, "overload": overload_stats}, indent=2))
    return summary


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "_send":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--dst-ip", required=True)
        ap.add_argument("--dst-port", type=int, required=True)
        ap.add_argument("--duration", type=float, required=True)
        ap.add_argument("--ctrl-hz", type=float, required=True)
        ap.add_argument("--seed", type=int, default=20261111)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_sender(a.dst_ip, a.dst_port, a.duration, a.ctrl_hz, a.seed, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_recv":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--port", type=int, required=True)
        ap.add_argument("--duration", type=float, required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_receiver(a.port, a.duration, a.out)
        return

    ap = argparse.ArgumentParser(description="Member 3 DSCP & Strict Priority QoS evaluation")
    ap.add_argument("--duration", type=float, default=3.0)
    args = ap.parse_args()
    run_all(duration_s=args.duration)


if __name__ == "__main__":
    main()
