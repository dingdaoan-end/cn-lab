"""
experiments/member2_pacer_eval.py — 成员 2：帧内步进发包器（Packet Pacer）与有限队列抗溢出实测

在五节点 Linux netns 拓扑（H1 -> R1 -> H2）上运行：
  - R1 配置 10 Mbps 限速与真实有限队列：主实验 limit=20（项目书成员 2 指定），对照 limit=30；
  - 发送端 H1 使用 pacer.PacketPacer（time.perf_counter()）发送 20 fps 50,000 B JPEG（N=37, 1400 B）；
  - 扫描步进占空比 alpha in {0.0(突发), 0.60, 0.85, 0.92}；
  - 同时对比“纯视频流”与“视频 + 1 kHz 64 B 混合控制流”，实测：
    (1) 路由器真实 Tail-Drop 丢包率；
    (2) 队列瞬时积压峰值（kB 与包数）；
    (3) 视频帧末包完成时延（ms）与真实 OpenCV 解码帧率；
    实证混合流临界平滑阈值右移规律（0.8454 -> 0.9125）。
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import socket
import statistics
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

import netns_topo
import pacer
import protocol
import qos

HERE = Path(__file__).resolve().parent
OUT = HERE / "member2"
JPEG_PATH = HERE / "round1_sample_50000B.jpg"
ALPHAS = (0.0, 0.60, 0.85, 0.92)
FPS = 20.0


def worker_sender(dst_ip: str, dst_port: int, alpha: float, frames: int, with_control: bool, out_json: str) -> None:
    jpeg = JPEG_PATH.read_bytes()
    vsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    vsock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    qos.set_socket_dscp(vsock, qos.DSCP_BE)

    stop_ctrl = threading.Event()
    ctrl_sent = {"n": 0}

    def ctrl_loop():
        csock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        qos.set_socket_dscp(csock, qos.DSCP_EF)
        seq = 0
        period = 0.001  # 1000 Hz
        t_next = time.perf_counter()
        while not stop_ctrl.is_set():
            pkt = protocol.make_gt_packet(seq=seq, bpm=95)
            csock.sendto(pkt, (dst_ip, dst_port))
            seq += 1
            ctrl_sent["n"] = seq
            t_next += period
            rem = t_next - time.perf_counter()
            if rem > 0.0004:
                time.sleep(rem - 0.0003)
            while time.perf_counter() < t_next:
                pass
        csock.close()

    ct = None
    if with_control:
        ct = threading.Thread(target=ctrl_loop, daemon=True)
        ct.start()

    pc = pacer.PacketPacer(alpha=alpha, fps=FPS, record_stats=True)
    frame_period = 1.0 / FPS
    base_t = time.perf_counter()
    frame_starts = {}

    for fid in range(frames):
        t_frame = base_t + fid * frame_period
        now = time.perf_counter()
        if t_frame > now:
            time.sleep(t_frame - now)
        t_actual = time.perf_counter()
        frame_starts[fid] = t_actual
        # Encode timestamp in microseconds inside ts_ms field (mod 2^63) for precise completion measurement
        dgrams = protocol.encode_frame(fid, jpeg, int(t_actual * 1_000_000), group_size=0, max_datagram=1400)
        pc.send_frame(vsock, dgrams, (dst_ip, dst_port), frame_start=t_actual)

    stop_ctrl.set()
    if ct is not None:
        ct.join(timeout=1.0)
    vsock.close()

    Path(out_json).write_text(
        json.dumps(
            {
                "alpha": alpha,
                "frames": frames,
                "with_control": with_control,
                "ctrl_sent": ctrl_sent["n"],
                "pacer_stats": pc.stats.summary(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def worker_receiver(port: int, frames: int, timeout_s: float, out_json: str) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    sock.bind(("0.0.0.0", port))
    sock.settimeout(0.05)

    assembler = protocol.FrameAssembler(timeout=0.5)
    decoded = 0
    completion_ms = []
    t_end = time.perf_counter() + timeout_s
    while time.perf_counter() < t_end and decoded < frames:
        try:
            data, _ = sock.recvfrom(65535)
        except socket.timeout:
            assembler.expire()
            continue
        if protocol.header_kind(data) != "vr":
            continue
        done = assembler.push(data)
        if done is not None:
            now_us = int(time.perf_counter() * 1_000_000)
            _, jpeg_bytes, send_us = done
            img = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                decoded += 1
                completion_ms.append(max(0.0, (now_us - send_us) / 1000.0))
    assembler.expire(now=time.time() + 10.0)
    sock.close()

    Path(out_json).write_text(
        json.dumps(
            {
                "frames": frames,
                "decoded_frames": decoded,
                "decode_fps": decoded / (frames / FPS),
                "mean_completion_ms": statistics.fmean(completion_ms) if completion_ms else 0.0,
                "p95_completion_ms": qos.percentile(completion_ms, 95.0) if completion_ms else 0.0,
                "max_completion_ms": max(completion_ms) if completion_ms else 0.0,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def run_all(frames: int = 80) -> dict:
    netns_topo.ensure_userns_root()
    OUT.mkdir(parents=True, exist_ok=True)
    script = str(Path(__file__).resolve())
    gw_script = str((HERE / "r1_gateway.py").resolve())

    wire_sizes = [1428] * 36 + [368]
    rows = []

    configs = [
        # Main experiment (PDF Member 2): limit=20, video-only & mixed
        (20, False),
        (20, True),
        # Comparison (PDF Topology default): limit=30, mixed
        (30, True),
    ]

    with netns_topo.FiveNodeTopology(mtu=1500) as topo:
        port_base = 9620
        for limit_val, with_ctrl in configs:
            for alpha in ALPHAS:
                port = port_base
                port_base += 1
                with tempfile.TemporaryDirectory() as tmp:
                    rx_out = Path(tmp) / "rx.json"
                    tx_out = Path(tmp) / "tx.json"
                    gw_out = Path(tmp) / "gw.json"
                    ready = Path(tmp) / "ready"
                    dur = frames / FPS + 1.4

                    p_rx = topo.popen_node(
                        "h2",
                        [sys.executable, script, "_recv", "--port", str(port), "--frames", str(frames), "--timeout", f"{dur:.2f}", "--out", str(rx_out)],
                    )
                    p_gw = topo.popen_node(
                        "r1",
                        [
                            sys.executable, gw_script,
                            "--listen-host", "10.10.1.1", "--listen-port", str(port),
                            "--upstream-host", "10.10.3.2", "--upstream-port", str(port),
                            "--rate-mbps", "10.0",
                            "--limit", str(limit_val),
                            "--queue-mode", "fifo",
                            "--loss-mode", "none",
                            "--ready-file", str(ready),
                            "--stats-out", str(gw_out),
                        ],
                    )
                    while not ready.exists():
                        time.sleep(0.05)

                    cmd_tx = [
                        sys.executable, script, "_send",
                        "--dst-ip", "10.10.1.1", "--dst-port", str(port),
                        "--alpha", str(alpha),
                        "--frames", str(frames),
                        "--out", str(tx_out),
                    ]
                    if with_ctrl:
                        cmd_tx.append("--with-control")
                    topo.exec_node("h1", cmd_tx)
                    time.sleep(0.35)
                    p_gw.terminate()
                    p_gw.wait(timeout=5)
                    p_rx.wait(timeout=dur + 4)

                    rx_res = json.loads(rx_out.read_text())
                    tx_res = json.loads(tx_out.read_text())
                    gw_res = json.loads(gw_out.read_text())
                    sc = gw_res["scheduler"]

                th_video_peak = pacer.theoretical_video_peak_kb(wire_sizes, 10_000_000.0, alpha, FPS)
                rows.append(
                    {
                        "limit": limit_val,
                        "traffic": "mixed_video_1khz" if with_ctrl else "video_only",
                        "alpha": alpha,
                        "offered_pkts": sc["offered_pkts"],
                        "dropped_pkts": sc["dropped_low"] + sc["dropped_high"],
                        "tail_drop_rate": round(sc["tail_drop_rate"], 5),
                        "peak_queue_pkts": sc["peak_queue_pkts"],
                        "peak_backlog_kb": round(sc["peak_backlog_kb"], 3),
                        "theory_video_peak_kb": round(th_video_peak, 3),
                        "decoded_frames": rx_res["decoded_frames"],
                        "decode_fps": round(rx_res["decode_fps"], 2),
                        "mean_frame_completion_ms": round(rx_res["mean_completion_ms"], 3),
                        "p95_frame_completion_ms": round(rx_res["p95_completion_ms"], 3),
                        "mean_pacing_span_ms": round(tx_res["pacer_stats"]["mean_frame_span_ms"], 3),
                    }
                )

    csv_path = OUT / "pacer_sweep.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    summary = {"frames_per_point": frames, "fps": FPS, "rate_mbps": 10.0, "rows": rows}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Plot 3-panel figure: Tail-Drop Rate, Peak Backlog kB, Frame Completion Latency & FPS
    fig, axes = plt.subplots(1, 3, figsize=(14.5, 4.4), dpi=160)
    v20 = [r for r in rows if r["limit"] == 20 and r["traffic"] == "video_only"]
    m20 = [r for r in rows if r["limit"] == 20 and r["traffic"] == "mixed_video_1khz"]
    m30 = [r for r in rows if r["limit"] == 30 and r["traffic"] == "mixed_video_1khz"]
    xs = list(ALPHAS)

    ax = axes[0]
    ax.plot(xs, [r["tail_drop_rate"] * 100 for r in v20], "o-", color="#1f77b4", lw=2, label="limit=20, Video Only")
    ax.plot(xs, [r["tail_drop_rate"] * 100 for r in m20], "s-", color="#d62728", lw=2, label="limit=20, Video+1kHz Ctrl")
    ax.plot(xs, [r["tail_drop_rate"] * 100 for r in m30], "^--", color="#ff7f0e", lw=1.8, label="limit=30, Video+1kHz Ctrl")
    ax.set_xlabel("Pacing Factor alpha")
    ax.set_ylabel("Gateway Tail-Drop Rate (%)")
    ax.set_title("Finite-Buffer Tail-Drop vs alpha")
    ax.grid(True, ls=":", alpha=0.6)
    ax.legend(fontsize=8)

    ax = axes[1]
    ax.plot(xs, [r["peak_backlog_kb"] for r in v20], "o-", color="#1f77b4", lw=2, label="limit=20, Video Only")
    ax.plot(xs, [r["peak_backlog_kb"] for r in m20], "s-", color="#d62728", lw=2, label="limit=20, Mixed Flow")
    ax.plot(xs, [r["peak_backlog_kb"] for r in m30], "^--", color="#ff7f0e", lw=1.8, label="limit=30, Mixed Flow")
    ax.axvline(0.8454, color="#1f77b4", ls=":", alpha=0.7, label="alpha_video=0.845")
    ax.axvline(0.9125, color="#d62728", ls=":", alpha=0.7, label="alpha_mixed=0.913")
    ax.set_xlabel("Pacing Factor alpha")
    ax.set_ylabel("Peak Queue Backlog (kB)")
    ax.set_title("Peak Backlog & Threshold Shift")
    ax.grid(True, ls=":", alpha=0.6)
    ax.legend(fontsize=7.5)

    ax = axes[2]
    ax.plot(xs, [r["decode_fps"] for r in v20], "o-", color="#2ca02c", lw=2, label="Decode FPS (limit=20, Video)")
    ax.plot(xs, [r["decode_fps"] for r in m20], "s-", color="#d62728", lw=2, label="Decode FPS (limit=20, Mixed)")
    ax_r = ax.twinx()
    ax_r.plot(xs, [r["mean_frame_completion_ms"] for r in m20], "d--", color="#9467bd", lw=1.8, label="Completion Latency (ms)")
    ax.set_xlabel("Pacing Factor alpha")
    ax.set_ylabel("OpenCV Decoded FPS")
    ax_r.set_ylabel("Frame Completion Latency (ms)", color="#9467bd")
    ax.set_title("Decoded FPS vs Completion Trade-off")
    ax.set_ylim(-1, 22)
    ax.grid(True, ls=":", alpha=0.6)
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax_r.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=7.5, loc="center left")

    plt.tight_layout()
    fig.savefig(OUT / "fig_member2_pacer.png")
    plt.close(fig)
    print(json.dumps(rows, indent=2))
    return summary


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "_send":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--dst-ip", required=True)
        ap.add_argument("--dst-port", type=int, required=True)
        ap.add_argument("--alpha", type=float, required=True)
        ap.add_argument("--frames", type=int, required=True)
        ap.add_argument("--with-control", action="store_true")
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_sender(a.dst_ip, a.dst_port, a.alpha, a.frames, a.with_control, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_recv":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--port", type=int, required=True)
        ap.add_argument("--frames", type=int, required=True)
        ap.add_argument("--timeout", type=float, required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_receiver(a.port, a.frames, a.timeout, a.out)
        return

    ap = argparse.ArgumentParser(description="Member 2 Packet Pacer evaluation on 5-node netns")
    ap.add_argument("--frames", type=int, default=80)
    args = ap.parse_args()
    run_all(frames=args.frames)


if __name__ == "__main__":
    main()
