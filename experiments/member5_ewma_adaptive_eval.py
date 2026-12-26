"""
experiments/member5_ewma_adaptive_eval.py — 成员 5：基于 EWMA 反馈的源—信道联合自适应闭环实测

在真实五节点 Linux netns 拓扑（H1 -> R1 -> S1 (relay_server) -> H2）上构造 40 s 动态阶梯恶化信道：
    0 -> 10 s : 0% 丢包
   10 -> 20 s : 2% 丢包
   20 -> 30 s : 5% 丢包
   30 -> 40 s : 1% 丢包

并实测对比 4 组策略（全部基于真实源图像 online JPEG 编码、真实 UDP 分片经 R1 10 Mbps/limit=30 瓶颈
+ S1 中继反向 FB 转发 + H2 真实 OpenCV 解码）：
  1. fixed_high_q55     : 固定高画质 Q=55，无 FEC（N=37）
  2. static_over_budget : 固定 Q=55 + 静态 G=4 FEC（N+K=47 > 37 包预算，10.57 Mbps 击穿 10 Mbps 链路）
  3. adaptive_ewma_hyst : 成员 5 完整方案（滑动窗口 + EWMA 反向反馈 + N(Q)+K<=37 联合优化 + 防振荡迟滞）
  4. adaptive_no_hyst   : 去掉迟滞的对照实验（验证防振荡迟滞减少切档抖动的效果）

输出每 1 s 瞬时有效帧率曲线、EWMA 估计值 vs 真实丢包率误差（MAE/RMSE）、档位切换轨迹与对比图。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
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

import adaptive
import netns_topo
import pacer
import protocol
import qos
import relay_server

HERE = Path(__file__).resolve().parent
OUT = HERE / "member5"
SRC_IMG_PATH = HERE / "round3_source_original.png"
FPS = 20.0

# 40 s stepped channel schedule (scaled proportionally if --duration != 40)
BASE_PHASES = [
    (0.0, 0.00),
    (0.25, 0.02),
    (0.50, 0.05),
    (0.75, 0.01),
]


def load_source_image() -> np.ndarray:
    if SRC_IMG_PATH.exists():
        img = cv2.imread(str(SRC_IMG_PATH), cv2.IMREAD_COLOR)
        if img is not None:
            return img
    rng = np.random.default_rng(20261111)
    return rng.integers(0, 256, size=(384, 512, 3), dtype=np.uint8)


def worker_relay(listen_port: int, ready_file: str, stats_out: str) -> None:
    srv = relay_server.RelayServer(host="0.0.0.0", port=listen_port, quiet=True)
    srv.start_background()
    Path(ready_file).write_text("ok", encoding="utf-8")
    stop_ev = threading.Event()
    import signal

    signal.signal(signal.SIGTERM, lambda *_: stop_ev.set())
    signal.signal(signal.SIGINT, lambda *_: stop_ev.set())
    while not stop_ev.is_set():
        stop_ev.wait(0.1)
    snap = srv.relay.snapshot()
    srv.stop()
    Path(stats_out).write_text(json.dumps(snap, indent=2), encoding="utf-8")


def worker_sender(
    gw_ip: str,
    gw_port: int,
    room: str,
    strategy: str,
    duration_s: float,
    out_json: str,
) -> None:
    img = load_source_image()
    # Pre-encode the calibrated JPEG qualities from the real source image to avoid CPU jitter
    # while keeping exact online bytes per Q (still true OpenCV JPEG bytes!).
    jpeg_cache = {}
    for q in (30, 40, 50, 55):
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
        assert ok
        jpeg_cache[q] = buf.tobytes()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2 * 1024 * 1024)
    sock.bind(("0.0.0.0", 0))
    dest = (gw_ip, gw_port)

    # Register sender with S1 relay through R1 gateway
    reg = b"REG|" + json.dumps({"room": room, "role": "sender", "name": "h1"}).encode("utf-8")
    sock.settimeout(1.0)
    for _ in range(5):
        sock.sendto(reg, dest)
        try:
            d, _ = sock.recvfrom(4096)
            if d.startswith(b"ACK|"):
                break
        except socket.timeout:
            continue
    sock.settimeout(0.05)

    ctrl = None
    if strategy in ("adaptive_ewma_hyst", "adaptive_no_hyst"):
        ctrl = adaptive.JointSourceChannelController(
            max_budget=37,
            enable_hysteresis=(strategy == "adaptive_ewma_hyst"),
            min_dwell_s=2.0,
            hysteresis_margin=0.10,
        )
        for q, jb in jpeg_cache.items():
            ctrl.update_live_frame_size(q, len(jb))

    stop = threading.Event()
    fb_trace = []
    t_start = time.perf_counter()

    def fb_loop():
        while not stop.is_set():
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            fb = adaptive.unpack_feedback(data)
            if fb is not None:
                now = time.perf_counter()
                el = now - t_start
                if ctrl is not None:
                    op = ctrl.on_feedback(fb["ewma_loss"], now=now)
                    fb_trace.append({
                        "t": round(el, 3),
                        "inst_loss": round(fb["inst_loss"], 5),
                        "ewma_loss": round(fb["ewma_loss"], 5),
                        "q": op.quality,
                        "g": op.group_size,
                        "n_plus_k": op.total_pkts,
                    })

    fbt = threading.Thread(target=fb_loop, daemon=True)
    fbt.start()

    # Use alpha=0.88 pacing so limit=30 never drops in-budget frames due to micro-burst,
    # isolating budget overflow (47 pkts > 10 Mbps) & wireless loss adaptation cleanly!
    pc = pacer.PacketPacer(alpha=0.88, fps=FPS)
    period = 1.0 / FPS
    total_frames = int(round(duration_s * FPS))
    mode_log = []
    budget_violations = 0
    last_hbt = t_start

    for fid in range(total_frames):
        t_frame = t_start + fid * period
        now = time.perf_counter()
        if t_frame > now:
            time.sleep(t_frame - now)
        t_now = time.perf_counter()
        if (t_now - last_hbt) >= 8.0:
            sock.sendto(b"HBT|", dest)
            last_hbt = t_now

        if strategy == "fixed_high_q55":
            q, g, inter = 55, 0, False
        elif strategy == "static_over_budget":
            q, g, inter = 55, 4, False
        else:
            op = ctrl.current
            q, g, inter = op.quality, op.group_size, op.interleave

        jb = jpeg_cache[q]
        dgrams = protocol.encode_frame(
            fid, jb, int(time.time() * 1000), group_size=g, interleave=inter, max_datagram=1400
        )
        if strategy.startswith("adaptive") and len(dgrams) > 37:
            budget_violations += 1
        pc.send_frame(sock, dgrams, dest, frame_start=t_now)
        if fid % 20 == 0:
            mode_log.append({
                "sec": int(fid // 20),
                "q": q,
                "g": g,
                "pkts": len(dgrams),
                "ewma_loss": round(ctrl.last_p_hat, 5) if ctrl else 0.0,
            })

    time.sleep(0.3)
    stop.set()
    fbt.join(timeout=1.0)
    sock.close()

    Path(out_json).write_text(
        json.dumps(
            {
                "strategy": strategy,
                "total_frames": total_frames,
                "budget_violations": budget_violations,
                "switch_count": len(ctrl.switch_events) if ctrl else 0,
                "switch_events": ctrl.switch_events if ctrl else [],
                "mode_log": mode_log,
                "fb_trace": fb_trace,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def worker_receiver(
    relay_ip: str,
    relay_port: int,
    room: str,
    duration_s: float,
    send_feedback: bool,
    out_json: str,
) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    sock.bind(("0.0.0.0", 0))
    dest = (relay_ip, relay_port)

    reg = b"REG|" + json.dumps({"room": room, "role": "viewer", "name": "h2"}).encode("utf-8")
    sock.settimeout(1.0)
    for _ in range(5):
        sock.sendto(reg, dest)
        try:
            d, _ = sock.recvfrom(4096)
            if d.startswith(b"ACK|"):
                break
        except socket.timeout:
            continue
    sock.settimeout(0.05)

    assembler = protocol.FrameAssembler(timeout=0.45)
    est = adaptive.SlidingEwmaLossEstimator(window_frames=16, beta_up=0.45, beta_down=0.22, report_interval_s=0.4)

    n_secs = int(math.ceil(duration_s))
    decoded_per_sec = [0] * n_secs
    total_decoded = 0
    fb_sent = 0
    t_start = time.perf_counter()
    last_hbt = t_start
    t_end = t_start + duration_s + 0.8

    while time.perf_counter() < t_end:
        now_h = time.perf_counter()
        if (now_h - last_hbt) >= 8.0:
            sock.sendto(b"HBT|", dest)
            last_hbt = now_h
        try:
            data, _ = sock.recvfrom(65535)
        except socket.timeout:
            assembler.expire()
            continue
        if data.startswith((b"ACK|", b"REG|", b"HBT|")):
            continue
        kind = protocol.header_kind(data)
        if kind == "vr":
            p = protocol.parse_header(data)
            if p is not None:
                est.observe_packet(p[0], "vr", p[2], p[1])
        elif kind == "xf":
            p = protocol.parse_xf_header(data)
            if p is not None:
                est.observe_packet(p["frame_id"], "xf", p["group_first"], p["total"], group_size=p["group_size"])

        done = assembler.push(data)
        assembler.expire()
        if done is not None:
            fid, jpeg_bytes, _ = done
            img = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                total_decoded += 1
                sec = min(n_secs - 1, max(0, int(fid // int(FPS))))
                decoded_per_sec[sec] += 1

        if send_feedback:
            fb_pkt = est.compute_update()
            if fb_pkt is not None:
                qos.set_socket_dscp(sock, qos.DSCP_EF)
                sock.sendto(fb_pkt, dest)
                fb_sent += 1

    assembler.expire(now=time.time() + 10.0)
    sock.close()
    Path(out_json).write_text(
        json.dumps(
            {
                "total_decoded": total_decoded,
                "mean_fps": total_decoded / duration_s,
                "decoded_per_sec": decoded_per_sec,
                "fb_sent": fb_sent,
                "est_history": [
                    {
                        "t": round(h["t"] - t_start, 3),
                        "inst_loss": round(h["inst_loss"], 5),
                        "ewma_loss": round(h["ewma_loss"], 5),
                    }
                    for h in est.history
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def true_loss_at(t: float, duration_s: float) -> float:
    frac = t / max(1e-6, duration_s)
    p = BASE_PHASES[0][1]
    for f, pv in BASE_PHASES:
        if frac >= f:
            p = pv
    return p


def run_all(duration_s: float = 20.0) -> dict:
    """Default 20 s (4 x 5 s phases) or 40 s (4 x 10 s phases) stepped channel evaluation."""
    netns_topo.ensure_userns_root()
    OUT.mkdir(parents=True, exist_ok=True)
    script = str(Path(__file__).resolve())
    gw_script = str((HERE / "r1_gateway.py").resolve())

    schedule_str = ",".join(f"{f * duration_s:.2f}:{p}" for f, p in BASE_PHASES)
    strategies = ("fixed_high_q55", "static_over_budget", "adaptive_ewma_hyst", "adaptive_no_hyst")
    results = {}

    with netns_topo.FiveNodeTopology(mtu=1500) as topo:
        for idx, strat in enumerate(strategies):
            relay_port = 9750 + idx
            with tempfile.TemporaryDirectory() as tmp:
                r_ready = Path(tmp) / "r_ready"
                g_ready = Path(tmp) / "g_ready"
                r_stats = Path(tmp) / "r_stats.json"
                g_stats = Path(tmp) / "g_stats.json"
                rx_out = Path(tmp) / "rx.json"
                tx_out = Path(tmp) / "tx.json"

                p_relay = topo.popen_node(
                    "s1",
                    [sys.executable, script, "_relay", "--port", str(relay_port), "--ready", str(r_ready), "--out", str(r_stats)],
                )
                while not r_ready.exists():
                    time.sleep(0.05)

                p_gw = topo.popen_node(
                    "r1",
                    [
                        sys.executable, gw_script,
                        "--listen-host", "10.10.1.1", "--listen-port", str(relay_port),
                        "--upstream-host", "10.10.2.2", "--upstream-port", str(relay_port),
                        "--rate-mbps", "10.0",
                        "--limit", "30",
                        "--queue-mode", "strict_priority",
                        "--loss-mode", "stepped",
                        "--schedule", schedule_str,
                        "--seed", str(20261111 + idx * 100),
                        "--ready-file", str(g_ready),
                        "--stats-out", str(g_stats),
                    ],
                )
                while not g_ready.exists():
                    time.sleep(0.05)

                cmd_rx = [
                    sys.executable, script, "_recv",
                    "--relay-ip", "10.10.2.2", "--relay-port", str(relay_port),
                    "--room", f"m5-{strat}",
                    "--duration", f"{duration_s:.2f}",
                    "--out", str(rx_out),
                ]
                if strat.startswith("adaptive"):
                    cmd_rx.append("--feedback")
                p_rx = topo.popen_node("h2", cmd_rx)
                time.sleep(0.25)

                topo.exec_node(
                    "h1",
                    [
                        sys.executable, script, "_send",
                        "--gw-ip", "10.10.1.1", "--gw-port", str(relay_port),
                        "--room", f"m5-{strat}",
                        "--strategy", strat,
                        "--duration", f"{duration_s:.2f}",
                        "--out", str(tx_out),
                    ],
                )
                p_rx.wait(timeout=duration_s + 6)
                p_gw.terminate()
                p_relay.terminate()
                p_gw.wait(timeout=5)
                p_relay.wait(timeout=5)

                rx_res = json.loads(rx_out.read_text())
                tx_res = json.loads(tx_out.read_text())
                gw_res = json.loads(g_stats.read_text())
                rl_res = json.loads(r_stats.read_text())

            # Compute phase-level FPS and EWMA estimation MAE/RMSE
            qlen = max(1, len(rx_res["decoded_per_sec"]) // 4)
            phase_fps = []
            for ph in range(4):
                sl = rx_res["decoded_per_sec"][ph * qlen:(ph + 1) * qlen]
                phase_fps.append(round(statistics.fmean(sl) if sl else 0.0, 2))

            est_errs = []
            for pt in rx_res["est_history"]:
                if 0.0 <= pt["t"] <= duration_s:
                    est_errs.append(pt["ewma_loss"] - true_loss_at(pt["t"], duration_s))
            mae = statistics.fmean(abs(e) for e in est_errs) if est_errs else 0.0
            rmse = math.sqrt(statistics.fmean(e * e for e in est_errs)) if est_errs else 0.0

            results[strat] = {
                "mean_fps": round(rx_res["mean_fps"], 2),
                "total_decoded": rx_res["total_decoded"],
                "total_sent_frames": tx_res["total_frames"],
                "phase_fps": {
                    "phase1_0pct": phase_fps[0],
                    "phase2_2pct": phase_fps[1],
                    "phase3_5pct": phase_fps[2],
                    "phase4_1pct": phase_fps[3],
                },
                "decoded_per_sec": rx_res["decoded_per_sec"],
                "queue_tail_drops": gw_res["scheduler"]["dropped_low"],
                "channel_loss_measured": round(gw_res["channel_loss"]["measured_loss"], 5),
                "relay_fb_forwarded": rl_res["feedback_forwarded"],
                "switch_count": tx_res["switch_count"],
                "budget_violations": tx_res["budget_violations"],
                "ewma_mae": round(mae, 5),
                "ewma_rmse": round(rmse, 5),
                "mode_log": tx_res["mode_log"],
                "est_history": rx_res["est_history"],
            }

    # Save per-second CSV
    n_secs = len(results["fixed_high_q55"]["decoded_per_sec"])
    with open(OUT / "stepped_timeseries.csv", "w", newline="", encoding="utf-8") as fp:
        w = csv.writer(fp)
        w.writerow(["sec", "true_loss_pct", "fixed_high_q55_fps", "static_over_budget_fps", "adaptive_ewma_hyst_fps", "adaptive_no_hyst_fps"])
        for s in range(n_secs):
            w.writerow([
                s,
                round(true_loss_at(s + 0.5, duration_s) * 100, 2),
                results["fixed_high_q55"]["decoded_per_sec"][s],
                results["static_over_budget"]["decoded_per_sec"][s],
                results["adaptive_ewma_hyst"]["decoded_per_sec"][s],
                results["adaptive_no_hyst"]["decoded_per_sec"][s],
            ])

    summary = {"duration_s": duration_s, "schedule": schedule_str, "results": results}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Plot 2-row figure: (1) Instantaneous FPS under stepped channel; (2) EWMA tracking vs true loss + Q/G mode
    fig, axes = plt.subplots(2, 1, figsize=(11.5, 7.2), dpi=160, sharex=True)
    xs = np.arange(n_secs) + 0.5
    phase_bounds = [f * duration_s for f, _ in BASE_PHASES] + [duration_s]
    phase_labels = ["0% Loss", "2% Loss", "5% Loss", "1% Loss"]
    phase_bg = ["#eef7ee", "#fff8e6", "#fdecec", "#edf4fc"]

    ax = axes[0]
    for i in range(4):
        ax.axvspan(phase_bounds[i], phase_bounds[i + 1], color=phase_bg[i], alpha=0.65)
        ax.text((phase_bounds[i] + phase_bounds[i + 1]) / 2, 21.0, phase_labels[i], ha="center", va="top", fontsize=9, fontweight="bold")
    ax.plot(xs, results["fixed_high_q55"]["decoded_per_sec"], "o--", color="#d62728", lw=1.8, ms=4, label=f"Fixed Q55 No-FEC (avg {results['fixed_high_q55']['mean_fps']:.1f} fps)")
    ax.plot(xs, results["static_over_budget"]["decoded_per_sec"], "s:", color="#ff7f0e", lw=1.8, ms=4, label=f"Over-Budget Static Q55+G4 (47 pkts, drops={results['static_over_budget']['queue_tail_drops']})")
    ax.plot(xs, results["adaptive_ewma_hyst"]["decoded_per_sec"], "^-", color="#1f77b4", lw=2.2, ms=5, label=f"EWMA + Hysteresis Joint Adaptive (avg {results['adaptive_ewma_hyst']['mean_fps']:.1f} fps, switches={results['adaptive_ewma_hyst']['switch_count']})")
    ax.set_ylabel("Effective OpenCV Decode FPS")
    ax.set_title("Member 5: Stepped Wireless Degradation Closed-Loop Tracking (H1 -> R1 -> S1 Relay -> H2)")
    ax.set_ylim(-0.5, 22.0)
    ax.grid(True, ls=":", alpha=0.6)
    ax.legend(fontsize=8.5, loc="lower left")

    ax2 = axes[1]
    for i in range(4):
        ax2.axvspan(phase_bounds[i], phase_bounds[i + 1], color=phase_bg[i], alpha=0.65)
    t_grid = np.linspace(0, duration_s, 200)
    ax2.plot(t_grid, [true_loss_at(t, duration_s) * 100 for t in t_grid], "k--", lw=1.8, label="True Channel Loss (%)")
    hist = results["adaptive_ewma_hyst"]["est_history"]
    if hist:
        ax2.plot([h["t"] for h in hist], [h["inst_loss"] * 100 for h in hist], ":", color="#999999", lw=1.2, label="Window Instant Loss (%)")
        ax2.plot([h["t"] for h in hist], [h["ewma_loss"] * 100 for h in hist], "-", color="#2ca02c", lw=2.2, label=f"EWMA Loss Estimate (MAE={results['adaptive_ewma_hyst']['ewma_mae']*100:.2f}%)")
    ax2.set_xlabel("Time (s)")
    ax2.set_ylabel("Packet Loss Rate (%)")
    ax2.set_title("Online Sliding-Window + EWMA Estimator Tracking Accuracy")
    ax2.set_ylim(-0.3, 8.5)
    ax2.grid(True, ls=":", alpha=0.6)
    ax2.legend(fontsize=8.5, loc="upper left")

    plt.tight_layout()
    fig.savefig(OUT / "fig_member5_adaptive.png")
    plt.close(fig)

    compact = {
        k: {kk: vv for kk, vv in v.items() if kk not in ("decoded_per_sec", "mode_log", "est_history")}
        for k, v in results.items()
    }
    print(json.dumps(compact, indent=2))
    return summary


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "_relay":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--port", type=int, required=True)
        ap.add_argument("--ready", required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_relay(a.port, a.ready, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_send":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--gw-ip", required=True)
        ap.add_argument("--gw-port", type=int, required=True)
        ap.add_argument("--room", required=True)
        ap.add_argument("--strategy", required=True)
        ap.add_argument("--duration", type=float, required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_sender(a.gw_ip, a.gw_port, a.room, a.strategy, a.duration, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_recv":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--relay-ip", required=True)
        ap.add_argument("--relay-port", type=int, required=True)
        ap.add_argument("--room", required=True)
        ap.add_argument("--duration", type=float, required=True)
        ap.add_argument("--feedback", action="store_true")
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_receiver(a.relay_ip, a.relay_port, a.room, a.duration, a.feedback, a.out)
        return

    ap = argparse.ArgumentParser(description="Member 5 EWMA feedback adaptive closed-loop evaluation")
    ap.add_argument("--duration", type=float, default=40.0)
    args = ap.parse_args()
    run_all(duration_s=args.duration)


if __name__ == "__main__":
    main()
