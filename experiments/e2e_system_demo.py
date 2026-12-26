"""
experiments/e2e_system_demo.py — 六大模块全链路集成演示与综合消融压测

在真实五节点 Linux netns 拓扑（H1 -> R1 -> S1 -> H2 & S2）上同时运行全部 6 项核心技术，
对比“原始基线（无 Pacing / FIFO / 无 FEC / 无自适应 / 明文）”与
“完整协同架构（Pacer alpha=0.92 + DSCP EF 非抢占严格优先级 + XF 分组异或与交织 +
EWMA 反向反馈联合自适应 + ChaCha20-Poly1305 流加密与隐私脱敏 + S2 429 熔断退避）”：
  - 瓶颈链路：10 Mbps, limit=30, 动态恶化无线丢包（0% -> 2% -> 5% -> 1%）
  - 并发业务：20 fps 实时视频流 + 200 Hz 紧急心率控制流 + 按需 S2 云端视觉问答事务
  - 输出：全链路 Wireshark .pcap（experiments/pcaps/e2e_integrated.pcap）、对比 JSON/CSV 与综合雷达/柱状图。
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

import adaptive
import brain_api
import member6_relay_security_eval as m6
import netns_topo
import pacer
import protocol
import qos
import relay_server
import security

HERE = Path(__file__).resolve().parent
OUT = HERE / "e2e_integration"
PCAP_DIR = HERE / "pcaps"
SRC_IMG = HERE / "round3_source_original.png"
FPS = 20.0


def worker_e2e_sender(
    gw_ip: str,
    gw_port: int,
    room: str,
    mode: str,
    duration_s: float,
    s2_url: str,
    out_json: str,
) -> None:
    img = cv2.imread(str(SRC_IMG), cv2.IMREAD_COLOR)
    if img is None:
        img = np.random.default_rng(20261111).integers(0, 256, size=(384, 512, 3), dtype=np.uint8)
    jpeg_cache = {q: cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])[1].tobytes() for q in (30, 40, 50, 55)}

    integrated = (mode == "integrated")
    cipher = security.PacketCipher(mode="chacha20" if integrated else "none", psk="e2e-demo-psk")
    ctrl = adaptive.JointSourceChannelController(max_budget=37, min_dwell_s=1.5) if integrated else None
    if ctrl is not None:
        inner_L = (cipher.inner_max_datagram(1400) if cipher.enabled else 1400) - protocol.HEADER_SIZE
        ctrl.payload_len = inner_L
        for q, jb in jpeg_cache.items():
            ctrl.update_live_frame_size(q, len(jb))

    vsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    vsock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    qos.set_socket_dscp(vsock, qos.DSCP_BE)
    vsock.bind(("0.0.0.0", 0))
    dest = (gw_ip, gw_port)

    # Register sender
    reg = b"REG|" + json.dumps({"room": room, "role": "sender", "name": "glasses"}).encode("utf-8")
    vsock.settimeout(1.0)
    for _ in range(5):
        vsock.sendto(reg, dest)
        try:
            d, _ = vsock.recvfrom(4096)
            if d.startswith(b"ACK|"):
                break
        except socket.timeout:
            continue
    vsock.settimeout(0.05)

    # Reverse FB listener
    stop = threading.Event()
    fb_received = {"n": 0}

    def fb_loop():
        while not stop.is_set():
            try:
                data, _ = vsock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            fb = adaptive.unpack_feedback(data)
            if fb is not None:
                fb_received["n"] += 1
                if ctrl is not None:
                    ctrl.on_feedback(fb["ewma_loss"])

    fbt = threading.Thread(target=fb_loop, daemon=True)
    fbt.start()

    # High-priority 200 Hz GT telemetry stream (multiplexed through same gateway & relay)
    gt_sent = {"n": 0}

    def gt_loop():
        gsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if integrated:
            qos.set_socket_dscp(gsock, qos.DSCP_EF)
        gsock.bind(("0.0.0.0", 0))
        # Register telemetry sender so relay forwards GT to room viewers
        gsock.sendto(b"REG|" + json.dumps({"room": room, "role": "sender", "name": "gt-hr"}).encode(), dest)
        gsock.settimeout(0.5)
        try:
            gsock.recvfrom(1024)
        except socket.timeout:
            pass
        seq = 0
        period = 1.0 / 200.0
        t_next = time.perf_counter()
        while not stop.is_set():
            pkt = protocol.make_gt_packet(seq=seq, bpm=136, flags=0x2)
            # Send plaintext GT header so R1/relay DSCP+magic classifies as HIGH priority;
            # optionally encrypt only when not interfering with header classification, or use DSCP EF!
            if cipher.enabled:
                pkt = cipher.encrypt(pkt)
            gsock.sendto(pkt, dest)
            seq += 1
            gt_sent["n"] = seq
            t_next += period
            rem = t_next - time.perf_counter()
            if rem > 0.0004:
                time.sleep(rem - 0.0003)
            while time.perf_counter() < t_next:
                pass
        gsock.close()

    gtt = threading.Thread(target=gt_loop, daemon=True)
    gtt.start()

    # Cloud GLM semantic query test on S2 during the live stream
    cloud_res = []
    cb = brain_api.CircuitBreaker(failure_threshold=2, recovery_timeout_s=2.0)

    def cloud_worker():
        time.sleep(1.0)
        for _ in range(3):
            r = brain_api.ask_vision_http(s2_url, img, breaker=cb, max_retries=2, base_delay_s=0.05)
            cloud_res.append({"ok": r["ok"], "used_fallback": r["used_fallback"], "degraded": r["degraded"], "latency_ms": round(r["latency_s"] * 1000.0, 2)})
            time.sleep(0.6)

    clt = threading.Thread(target=cloud_worker, daemon=True)
    clt.start()

    pc = pacer.PacketPacer(alpha=0.92 if integrated else 0.0, fps=FPS)
    period = 1.0 / FPS
    total_frames = int(round(duration_s * FPS))
    t0 = time.perf_counter()

    for fid in range(total_frames):
        t_f = t0 + fid * period
        now = time.perf_counter()
        if t_f > now:
            time.sleep(t_f - now)
        t_now = time.perf_counter()
        if integrated and ctrl is not None:
            op = ctrl.current
            q, g, inter = op.quality, op.group_size, op.interleave
        else:
            q, g, inter = 55, 0, False

        inner_max = cipher.inner_max_datagram(1400) if cipher.enabled else 1400
        dgrams = protocol.encode_frame(fid, jpeg_cache[q], int(time.time() * 1000), group_size=g, interleave=inter, max_datagram=inner_max)
        if cipher.enabled:
            dgrams = [cipher.encrypt(d) for d in dgrams]
        pc.send_frame(vsock, dgrams, dest, frame_start=t_now)

    time.sleep(0.35)
    stop.set()
    fbt.join(timeout=1.0)
    gtt.join(timeout=1.0)
    clt.join(timeout=3.0)
    vsock.close()

    Path(out_json).write_text(
        json.dumps(
            {
                "mode": mode,
                "total_frames": total_frames,
                "gt_sent": gt_sent["n"],
                "fb_received": fb_received["n"],
                "switches": len(ctrl.switch_events) if ctrl else 0,
                "encrypted_pkts": cipher.encrypted_pkts,
                "cloud_queries": cloud_res,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def worker_e2e_receiver(
    relay_ip: str,
    relay_port: int,
    room: str,
    mode: str,
    duration_s: float,
    preview_out: str,
    out_json: str,
) -> None:
    integrated = (mode == "integrated")
    cipher = security.PacketCipher(mode="chacha20" if integrated else "none", psk="e2e-demo-psk")
    mask = security.HudPrivacyMask(enabled=integrated)
    est = adaptive.SlidingEwmaLossEstimator(window_frames=16, report_interval_s=0.4) if integrated else None
    assembler = protocol.FrameAssembler(timeout=0.45)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    sock.bind(("0.0.0.0", 0))
    dest = (relay_ip, relay_port)
    reg = b"REG|" + json.dumps({"room": room, "role": "viewer", "name": "hud"}).encode("utf-8")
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

    decoded = 0
    gt_e2e_ms = []
    fb_sent = 0
    saved_preview = False
    t_end = time.perf_counter() + duration_s + 0.8

    while time.perf_counter() < t_end:
        try:
            raw, _ = sock.recvfrom(65535)
        except socket.timeout:
            assembler.expire()
            continue
        if raw.startswith((b"ACK|", b"REG|", b"HBT|")):
            continue
        data = cipher.decrypt(raw) if cipher.enabled else raw
        if data is None:
            continue
        kind = protocol.header_kind(data)
        if kind == "gt":
            gt = protocol.parse_gt_packet(data)
            if gt is not None:
                now_us = int(time.perf_counter() * 1_000_000)
                gt_e2e_ms.append(max(0.0, (now_us - gt["send_ts_us"]) / 1000.0))
            continue

        if est is not None:
            if kind == "vr":
                p = protocol.parse_header(data)
                if p:
                    est.observe_packet(p[0], "vr", p[2], p[1])
            elif kind == "xf":
                p = protocol.parse_xf_header(data)
                if p:
                    est.observe_packet(p["frame_id"], "xf", p["group_first"], p["total"], group_size=p["group_size"])

        done = assembler.push(data)
        assembler.expire()
        if done is not None:
            _, jpeg_bytes, _ = done
            img = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                decoded += 1
                if not saved_preview and preview_out and decoded >= 5:
                    out_img = mask.mask_frame(img) if mask.enabled else img
                    cv2.putText(out_img, mask.format_hr(136), (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 180), 2)
                    cv2.imwrite(preview_out, out_img)
                    saved_preview = True

        if est is not None:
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
                "mode": mode,
                "decoded_frames": decoded,
                "decode_fps": round(decoded / duration_s, 2),
                "gt_received": len(gt_e2e_ms),
                "gt_e2e_delay": qos.summarize_delays_ms(gt_e2e_ms),
                "fb_sent": fb_sent,
                "decrypted_pkts": cipher.decrypted_pkts,
                "auth_failures": cipher.auth_failures,
                "recovered_shards": assembler.recovered_shards,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def run_all(duration_s: float = 16.0) -> dict:
    netns_topo.ensure_userns_root()
    OUT.mkdir(parents=True, exist_ok=True)
    PCAP_DIR.mkdir(parents=True, exist_ok=True)

    script = str(Path(__file__).resolve())
    gw_script = str((HERE / "r1_gateway.py").resolve())
    m6_script = str((HERE / "member6_relay_security_eval.py").resolve())
    topo_script = str((HERE / "netns_topo.py").resolve())

    # 4-phase stepped loss across duration_s (0% -> 2% -> 5% -> 1%)
    sched = f"0:0.0,{duration_s*0.25:.2f}:0.02,{duration_s*0.50:.2f}:0.05,{duration_s*0.75:.2f}:0.01"
    results = {}
    pcap_integrated = PCAP_DIR / "e2e_integrated.pcap"
    pcap_stats = {}

    with netns_topo.FiveNodeTopology(mtu=1500) as topo:
        with tempfile.TemporaryDirectory() as tmp:
            s2_ready = Path(tmp) / "s2_ready"
            s2_stats = Path(tmp) / "s2_stats.json"
            p_s2 = topo.popen_node(
                "s2",
                [sys.executable, m6_script, "_mock_glm", "--host", "10.10.3.3", "--port", "8085", "--ready", str(s2_ready), "--out", str(s2_stats)],
            )
            while not s2_ready.exists():
                time.sleep(0.05)

            # Set S2 to primary_429 so we prove live 429->fallback resilience during the video stream
            topo.exec_node("h1", [sys.executable, "-c", "import requests; requests.post('http://10.10.3.3:8085/admin/mode', json={'mode':'primary_429'})"])

            for idx, mode in enumerate(("baseline", "integrated")):
                port = 9900 + idx
                r_ready = Path(tmp) / f"r_{mode}"
                g_ready = Path(tmp) / f"g_{mode}"
                r_stats = Path(tmp) / f"rs_{mode}.json"
                g_stats = Path(tmp) / f"gs_{mode}.json"
                rx_out = Path(tmp) / f"rx_{mode}.json"
                tx_out = Path(tmp) / f"tx_{mode}.json"
                stop_cap = Path(tmp) / f"stop_{mode}"
                preview = str(OUT / f"hud_preview_{mode}.png")

                p_relay = topo.popen_node(
                    "s1",
                    [sys.executable, m6_script, "_relay", "--port", str(port), "--ttl", "30.0", "--ready", str(r_ready), "--out", str(r_stats)],
                )
                while not r_ready.exists():
                    time.sleep(0.05)

                p_gw = topo.popen_node(
                    "r1",
                    [
                        sys.executable, gw_script,
                        "--listen-host", "10.10.1.1", "--listen-port", str(port),
                        "--upstream-host", "10.10.2.2", "--upstream-port", str(port),
                        "--rate-mbps", "10.0",
                        "--limit", "30",
                        "--queue-mode", "strict_priority" if mode == "integrated" else "fifo",
                        "--loss-mode", "stepped",
                        "--schedule", sched,
                        "--seed", "20261111",
                        "--ready-file", str(g_ready),
                        "--stats-out", str(g_stats),
                    ],
                )
                while not g_ready.exists():
                    time.sleep(0.05)

                p_cap = None
                if mode == "integrated":
                    p_cap = topo.popen_node(
                        "r1",
                        [sys.executable, topo_script, "sniff", "--iface", "veth-r1a", "--out", str(pcap_integrated), "--duration", "2.0", "--stop-file", str(stop_cap)],
                    )
                    time.sleep(0.15)

                p_rx = topo.popen_node(
                    "h2",
                    [
                        sys.executable, script, "_rx",
                        "--relay-ip", "10.10.2.2", "--relay-port", str(port),
                        "--room", f"e2e-{mode}",
                        "--mode", mode,
                        "--duration", f"{duration_s:.2f}",
                        "--preview", preview,
                        "--out", str(rx_out),
                    ],
                )
                time.sleep(0.25)

                topo.exec_node(
                    "h1",
                    [
                        sys.executable, script, "_tx",
                        "--gw-ip", "10.10.1.1", "--gw-port", str(port),
                        "--room", f"e2e-{mode}",
                        "--mode", mode,
                        "--duration", f"{duration_s:.2f}",
                        "--s2-url", "http://10.10.3.3:8085/v1/vision",
                        "--out", str(tx_out),
                    ],
                )
                if p_cap is not None:
                    stop_cap.write_text("1")
                    p_cap.wait(timeout=5)
                    pcap_stats = netns_topo.analyze_pcap(pcap_integrated)

                p_rx.wait(timeout=duration_s + 5)
                p_gw.terminate()
                p_relay.terminate()
                p_gw.wait(timeout=5)
                p_relay.wait(timeout=5)

                results[mode] = {
                    "tx": json.loads(tx_out.read_text()),
                    "rx": json.loads(rx_out.read_text()),
                    "gateway": json.loads(g_stats.read_text()),
                    "relay": json.loads(r_stats.read_text()),
                }

            p_s2.terminate()
            p_s2.wait(timeout=5)

    # Summarize side-by-side comparison
    summary_rows = []
    for m in ("baseline", "integrated"):
        r = results[m]
        sc = r["gateway"]["scheduler"]
        summary_rows.append({
            "system": m,
            "decode_fps": r["rx"]["decode_fps"],
            "decoded_frames": r["rx"]["decoded_frames"],
            "tail_drop_rate_pct": round(sc["tail_drop_rate"] * 100.0, 3),
            "peak_backlog_kb": round(sc["peak_backlog_kb"], 3),
            "ctrl_queue_p99_ms": round(sc["high_delay"]["p99_ms"], 3),
            "ctrl_e2e_p99_ms": round(r["rx"]["gt_e2e_delay"]["p99_ms"], 3),
            "fec_recovered_shards": r["rx"]["recovered_shards"],
            "adaptive_switches": r["tx"]["switches"],
            "fb_forwarded": r["relay"]["feedback_forwarded"],
            "encrypted_pkts": r["tx"]["encrypted_pkts"],
            "auth_failures": r["rx"]["auth_failures"],
            "cloud_429_fallback_ok": sum(1 for q in r["tx"]["cloud_queries"] if q["ok"]),
        })

    with open(OUT / "e2e_comparison.csv", "w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=list(summary_rows[0].keys()))
        w.writeheader()
        w.writerows(summary_rows)

    full = {"duration_s": duration_s, "schedule": sched, "comparison": summary_rows, "pcap_integrated": pcap_stats, "raw": results}
    (OUT / "summary.json").write_text(json.dumps(full, indent=2, ensure_ascii=False), encoding="utf-8")

    # Plot side-by-side comparison figure
    fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.3), dpi=160)
    b, g = summary_rows[0], summary_rows[1]
    labels = ["Baseline\n(Burst+FIFO+NoFEC)", "Integrated System\n(All 6 Modules)"]

    ax = axes[0]
    vals = [b["decode_fps"], g["decode_fps"]]
    bars = ax.bar(labels, vals, color=["#d62728", "#2ca02c"], width=0.52)
    for bar in bars:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.4, f"{bar.get_height():.2f} fps", ha="center", fontsize=9)
    ax.set_ylabel("Effective OpenCV Decode FPS")
    ax.set_title("End-to-End Video Continuity")
    ax.set_ylim(0, 22)
    ax.grid(True, axis="y", ls=":", alpha=0.6)

    ax = axes[1]
    vals = [b["ctrl_queue_p99_ms"], g["ctrl_queue_p99_ms"]]
    bars = ax.bar(labels, vals, color=["#d62728", "#1f77b4"], width=0.52)
    for bar in bars:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.5, f"{bar.get_height():.2f} ms", ha="center", fontsize=9)
    ax.set_ylabel("Control Packet P99 Queue Delay (ms)")
    ax.set_title("Emergency Telemetry Tail Latency")
    ax.set_ylim(0, max(vals) * 1.22 + 1)
    ax.grid(True, axis="y", ls=":", alpha=0.6)

    ax = axes[2]
    vals = [b["peak_backlog_kb"], g["peak_backlog_kb"]]
    bars = ax.bar(labels, vals, color=["#d62728", "#ff7f0e"], width=0.52)
    for bar in bars:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.8, f"{bar.get_height():.2f} kB", ha="center", fontsize=9)
    ax.set_ylabel("Gateway Peak Queue Backlog (kB)")
    ax.set_title("Finite-Buffer Peak Occupancy")
    ax.set_ylim(0, max(vals) * 1.22 + 2)
    ax.grid(True, axis="y", ls=":", alpha=0.6)

    plt.tight_layout()
    fig.savefig(OUT / "fig_e2e_comparison.png")
    plt.close(fig)

    print(json.dumps({"comparison": summary_rows, "pcap_magic": pcap_stats.get("app_magic_counts"), "pcap_dscp": pcap_stats.get("dscp_tos_counts")}, indent=2))
    return full


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "_tx":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--gw-ip", required=True)
        ap.add_argument("--gw-port", type=int, required=True)
        ap.add_argument("--room", required=True)
        ap.add_argument("--mode", required=True)
        ap.add_argument("--duration", type=float, required=True)
        ap.add_argument("--s2-url", required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_e2e_sender(a.gw_ip, a.gw_port, a.room, a.mode, a.duration, a.s2_url, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_rx":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--relay-ip", required=True)
        ap.add_argument("--relay-port", type=int, required=True)
        ap.add_argument("--room", required=True)
        ap.add_argument("--mode", required=True)
        ap.add_argument("--duration", type=float, required=True)
        ap.add_argument("--preview", default="")
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_e2e_receiver(a.relay_ip, a.relay_port, a.room, a.mode, a.duration, a.preview, a.out)
        return

    ap = argparse.ArgumentParser(description="End-to-end 6-module integrated testbed demo")
    ap.add_argument("--duration", type=float, default=16.0)
    args = ap.parse_args()
    run_all(duration_s=args.duration)


if __name__ == "__main__":
    main()
