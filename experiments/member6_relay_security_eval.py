"""
experiments/member6_relay_security_eval.py — 成员 6：公网中继保活、多路拉流扩展、传输加密与云端 429 熔断退避实测

在真实五节点 Linux netns 拓扑（H1 -> R1 -> S1 -> H2 & S2）上完成三组独立对照实验：
  6A. NAT 映射老化（15 s / 30 s）与 relay_server.py 8 s 心跳保活稳定性 + 断连重连耗时 +
      1~16 路并发拉流出口带宽上限实测（含真实 iptables NAT 验证）；
  6B. 传输层加密（明文 None / 轻量 XOR-CTR 16 B / 工业级 AEAD ChaCha20-Poly1305 32 B）
      与 HUD 隐私脱敏开关的报文字节开销、对 37 包槽预算影响、端侧 CPU 与端到端时延增量；
  6C. S2 云端可控 Mock GLM HTTP 服务（10.10.3.3:8080）四阶段故障注入（正常 -> 429 限流回退 ->
      全线雪崩触发指数退避与熔断器 OPEN 快速降级 -> 冷却后 HALF_OPEN 探测自愈）。
"""

from __future__ import annotations

import argparse
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import signal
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

import brain_api
import netns_topo
import protocol
import qos
import relay_server
import security

HERE = Path(__file__).resolve().parent
OUT = HERE / "member6"
JPEG_PATH = HERE / "round1_sample_50000B.jpg"


# ----------------------------------------------------------------------
# Worker: S2 Mock GLM HTTP 429 / 503 Server
# ----------------------------------------------------------------------
def worker_mock_glm_server(host: str, port: int, ready_file: str, stats_out: str) -> None:
    state = {"mode": "normal", "requests": 0, "status_counts": {}}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b"{}"
            payload = json.loads(body.decode("utf-8"))
            if self.path == "/admin/mode":
                with lock:
                    state["mode"] = payload.get("mode", "normal")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return

            model = payload.get("model", "")
            with lock:
                state["requests"] += 1
                mode = state["mode"]
            if mode == "normal":
                code, resp = 200, {"answer": f"OK({model}): clear trail ahead"}
            elif mode == "primary_429":
                if "4v" in model or "5.3" in model:
                    code, resp = 429, {"error": {"code": "1113", "message": "Rate limit exceeded"}}
                else:
                    code, resp = 200, {"answer": f"FALLBACK_OK({model}): obstacle detected"}
            elif mode == "outage_429":
                code, resp = 429, {"error": {"code": "429", "message": "Service overloaded"}}
            else:
                code, resp = 503, {"error": "unavailable"}

            with lock:
                k = str(code)
                state["status_counts"][k] = state["status_counts"].get(k, 0) + 1
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer((host, port), Handler)
    Path(ready_file).write_text("ok", encoding="utf-8")

    def _stop(*_):
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    srv.serve_forever()
    srv.server_close()
    Path(stats_out).write_text(json.dumps(state, indent=2), encoding="utf-8")


def worker_glm_client(s2_url: str, admin_url: str, out_json: str) -> None:
    import requests

    img = cv2.imdecode(np.frombuffer(JPEG_PATH.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    cb = brain_api.CircuitBreaker(failure_threshold=3, recovery_timeout_s=1.2)
    records = []

    def set_mode(m: str):
        requests.post(admin_url, json={"mode": m}, timeout=2.0)

    # Phase 1: 3 normal requests
    set_mode("normal")
    for i in range(3):
        r = brain_api.ask_vision_http(s2_url, img, breaker=cb, max_retries=2, base_delay_s=0.04)
        records.append({"phase": "normal", "idx": i, **r})

    # Phase 2: 3 primary 429 requests -> fallback model succeeds cleanly
    set_mode("primary_429")
    for i in range(3):
        r = brain_api.ask_vision_http(s2_url, img, breaker=cb, max_retries=2, base_delay_s=0.04)
        records.append({"phase": "primary_429_fallback", "idx": i, **r})

    # Phase 3: 6 full-outage requests -> first 3 retry with backoff & trip breaker, next 3 short-circuit in <1ms!
    set_mode("outage_429")
    for i in range(6):
        r = brain_api.ask_vision_http(s2_url, img, breaker=cb, max_retries=2, base_delay_s=0.05)
        records.append({"phase": "outage_backoff_breaker", "idx": i, **r})

    # Phase 4: Wait for recovery_timeout_s -> HALF_OPEN probe succeeds -> CLOSED
    set_mode("normal")
    time.sleep(1.35)
    for i in range(2):
        r = brain_api.ask_vision_http(s2_url, img, breaker=cb, max_retries=2, base_delay_s=0.04)
        records.append({"phase": "recovery_half_open", "idx": i, **r})

    Path(out_json).write_text(
        json.dumps({"records": records, "breaker_snapshot": cb.snapshot()}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


# ----------------------------------------------------------------------
# Worker: Relay & NAT Keepalive Probe
# ----------------------------------------------------------------------
def worker_relay(port: int, client_ttl: float, ready_file: str, stats_out: str) -> None:
    srv = relay_server.RelayServer(host="0.0.0.0", port=port, client_ttl=client_ttl, quiet=True)
    srv.start_background()
    Path(ready_file).write_text("ok", encoding="utf-8")
    stop_ev = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_ev.set())
    signal.signal(signal.SIGINT, lambda *_: stop_ev.set())
    while not stop_ev.is_set():
        stop_ev.wait(0.1)
    snap = srv.relay.snapshot()
    srv.stop()
    Path(stats_out).write_text(json.dumps(snap, indent=2), encoding="utf-8")


def worker_nat_keepalive_test(
    gw_ip: str,
    gw_port: int,
    room: str,
    heartbeat_s: float,
    total_s: float,
    out_json: str,
) -> None:
    """Register as viewer behind R1 NAT, send heartbeat every heartbeat_s, and detect NAT drop + reconnect."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 0))
    dest = (gw_ip, gw_port)
    reg = b"REG|" + json.dumps({"room": room, "role": "viewer", "name": "nat-client"}).encode("utf-8")

    def register_once() -> float:
        t0 = time.perf_counter()
        sock.settimeout(1.0)
        for _ in range(5):
            sock.sendto(reg, dest)
            try:
                d, _ = sock.recvfrom(4096)
                if d.startswith(b"ACK|"):
                    return (time.perf_counter() - t0) * 1000.0
            except socket.timeout:
                continue
        return -1.0

    init_ms = register_once()
    sock.settimeout(0.2)

    t_start = time.perf_counter()
    last_hbt = t_start
    last_probe_rx = t_start
    probes_rx = 0
    hbts_sent = 0
    reconnects = 0
    reconnect_latencies_ms = []
    outage_durations_s = []
    outage_start = None

    while (time.perf_counter() - t_start) < total_s:
        now = time.perf_counter()
        if (now - last_hbt) >= heartbeat_s:
            sock.sendto(b"HBT|", dest)
            hbts_sent += 1
            last_hbt = now
        try:
            d, _ = sock.recvfrom(4096)
            if d.startswith(b"NACK|EXPIRED"):
                rec_ms = register_once()
                reconnects += 1
                reconnect_latencies_ms.append(rec_ms)
                if outage_start is not None:
                    outage_durations_s.append(time.perf_counter() - outage_start)
                    outage_start = None
                last_probe_rx = time.perf_counter()
            elif d.startswith(b"PRB|"):
                probes_rx += 1
                if outage_start is not None:
                    outage_durations_s.append(time.perf_counter() - outage_start)
                    outage_start = None
                last_probe_rx = time.perf_counter()
        except socket.timeout:
            # If no server probe received for > 1.5 s, client detects stale NAT mapping and re-registers
            if (time.perf_counter() - last_probe_rx) > 1.5:
                if outage_start is None:
                    outage_start = last_probe_rx + 0.5
                rec_ms = register_once()
                reconnects += 1
                reconnect_latencies_ms.append(rec_ms)
                last_probe_rx = time.perf_counter()

    sock.close()
    Path(out_json).write_text(
        json.dumps(
            {
                "heartbeat_s": heartbeat_s,
                "total_s": total_s,
                "init_reg_ms": round(init_ms, 3),
                "hbts_sent": hbts_sent,
                "probes_rx": probes_rx,
                "reconnects": reconnects,
                "mean_reconnect_ms": round(statistics.fmean(reconnect_latencies_ms), 3) if reconnect_latencies_ms else 0.0,
                "max_outage_s": round(max(outage_durations_s), 3) if outage_durations_s else 0.0,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def worker_probe_sender(relay_ip: str, relay_port: int, room: str, total_s: float) -> None:
    """Periodic 2 Hz probe sender on S1/H2 side to verify downlink through NAT mapping."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 0))
    dest = (relay_ip, relay_port)
    reg = b"REG|" + json.dumps({"room": room, "role": "sender", "name": "probe-tx"}).encode("utf-8")
    sock.sendto(reg, dest)
    sock.settimeout(1.0)
    try:
        sock.recvfrom(1024)
    except socket.timeout:
        pass
    t0 = time.perf_counter()
    seq = 0
    while (time.perf_counter() - t0) < total_s:
        sock.sendto(f"PRB|{seq}".encode("utf-8"), dest)
        seq += 1
        time.sleep(0.5)
    sock.close()


# ----------------------------------------------------------------------
# 6A-2: Multi-viewer concurrency benchmark on relay_server.py
# ----------------------------------------------------------------------
def run_multiviewer_benchmark(viewer_counts=(1, 2, 4, 8, 16), frames=40) -> list[dict]:
    jpeg = JPEG_PATH.read_bytes()
    dgrams = protocol.encode_frame(0, jpeg, 0, group_size=0, max_datagram=1400)
    frame_wire_bytes = sum(len(d) + qos.IPV4_UDP_OVERHEAD for d in dgrams)
    results = []

    for n_viewers in viewer_counts:
        srv = relay_server.RelayServer(host="127.0.0.1", port=0, quiet=True)
        srv.start_background()
        addr = ("127.0.0.1", srv.actual_port)

        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sender.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8 * 1024 * 1024)
        sender.sendto(b'REG|{"room":"mv","role":"sender","name":"tx"}', addr)
        sender.settimeout(1.0)
        sender.recvfrom(1024)

        viewers = []
        recv_counts = [0] * n_viewers
        stop_v = threading.Event()

        def v_loop(idx, vs):
            vs.settimeout(0.05)
            while not stop_v.is_set():
                try:
                    vs.recvfrom(2048)
                    recv_counts[idx] += 1
                except socket.timeout:
                    continue
                except OSError:
                    break

        v_threads = []
        for i in range(n_viewers):
            vs = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            vs.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
            vs.bind(("127.0.0.1", 0))
            vs.sendto(f'REG|{{"room":"mv","role":"viewer","name":"v{i}"}}'.encode(), addr)
            vs.settimeout(1.0)
            vs.recvfrom(1024)
            viewers.append(vs)
            t = threading.Thread(target=v_loop, args=(i, vs), daemon=True)
            t.start()
            v_threads.append(t)

        t0 = time.perf_counter()
        period = 1.0 / 20.0
        for fid in range(frames):
            t_f = t0 + fid * period
            now = time.perf_counter()
            if t_f > now:
                time.sleep(t_f - now)
            for d in dgrams:
                sender.sendto(d, addr)
        elapsed = time.perf_counter() - t0
        time.sleep(0.25)
        stop_v.set()
        for t in v_threads:
            t.join(timeout=1.0)
        snap = srv.relay.snapshot()
        srv.stop()
        sender.close()
        for vs in viewers:
            vs.close()

        expected_total = frames * len(dgrams) * n_viewers
        got_total = sum(recv_counts)
        egress_mbps = (snap["egress_bytes"] + snap["egress_pkts"] * qos.IPV4_UDP_OVERHEAD) * 8.0 / (elapsed * 1e6)
        results.append({
            "viewers": n_viewers,
            "frames": frames,
            "expected_pkts": expected_total,
            "received_pkts": got_total,
            "delivery_ratio": round(got_total / max(1, expected_total), 4),
            "relay_egress_mbps": round(egress_mbps, 2),
            "theoretical_egress_mbps": round(frame_wire_bytes * 8.0 * 20.0 * n_viewers / 1e6, 2),
        })
    return results


# ----------------------------------------------------------------------
# 6B: Encryption & HUD Privacy Masking Overhead Benchmark
# ----------------------------------------------------------------------
def run_encryption_privacy_benchmark(repeats: int = 100) -> list[dict]:
    jpeg = JPEG_PATH.read_bytes()
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    rows = []

    configs = [
        ("none", False),
        ("none", True),
        ("xor", False),
        ("xor", True),
        ("chacha20", False),
        ("chacha20", True),
    ]
    for enc_mode, priv_on in configs:
        c_tx = security.PacketCipher(mode=enc_mode, psk="aiglass-member6-key")
        c_rx = security.PacketCipher(mode=enc_mode, psk="aiglass-member6-key")
        mask = security.HudPrivacyMask(enabled=priv_on)

        inner_max = c_tx.inner_max_datagram(1400) if c_tx.enabled else 1400
        plain_dgrams = protocol.encode_frame(1, jpeg, 0, group_size=0, max_datagram=inner_max)
        n_shards = len(plain_dgrams)
        sample_enc = [c_tx.encrypt(d) for d in plain_dgrams]
        max_udp_bytes = max(len(d) for d in sample_enc)
        wire_bytes_per_frame = sum(len(d) + qos.IPV4_UDP_OVERHEAD for d in sample_enc)
        mbps_at_20fps = wire_bytes_per_frame * 8.0 * 20.0 / 1e6

        # Measure per-frame CPU encode+encrypt, decrypt, and privacy HUD mask
        t_enc_s = 0.0
        t_dec_s = 0.0
        t_mask_s = 0.0
        for _ in range(repeats):
            t0 = time.perf_counter()
            cts = [c_tx.encrypt(d) for d in plain_dgrams]
            t1 = time.perf_counter()
            pts = [c_rx.decrypt(c) for c in cts]
            t2 = time.perf_counter()
            _ = mask.mask_frame(img)
            t3 = time.perf_counter()
            assert all(p is not None for p in pts)
            t_enc_s += (t1 - t0)
            t_dec_s += (t2 - t1)
            t_mask_s += (t3 - t2)

        # Verify tamper detection rate on 50 tampered packets
        tamper_rejected = 0
        if c_tx.enabled:
            for k in range(50):
                b = bytearray(sample_enc[k % len(sample_enc)])
                b[-1] ^= 0x80
                res = c_rx.decrypt(bytes(b))
                if res is None:
                    tamper_rejected += 1

        rows.append({
            "cipher": enc_mode,
            "privacy_mask": priv_on,
            "per_pkt_overhead_bytes": c_tx.overhead,
            "inner_max_datagram": inner_max,
            "outer_max_udp_bytes": max_udp_bytes,
            "ipv4_frag_triggered": (max_udp_bytes + 28) > 1500,
            "shards_50kB": n_shards,
            "budget_37_delta_pkts": n_shards - 37,
            "wire_bytes_per_frame": wire_bytes_per_frame,
            "wire_mbps_20fps": round(mbps_at_20fps, 3),
            "cpu_encrypt_ms": round((t_enc_s / repeats) * 1000.0, 3),
            "cpu_decrypt_ms": round((t_dec_s / repeats) * 1000.0, 3),
            "cpu_privacy_mask_ms": round((t_mask_s / repeats) * 1000.0, 3),
            "total_added_latency_ms": round(((t_enc_s + t_dec_s + t_mask_s) / repeats) * 1000.0, 3),
            "tamper_reject_rate": round(tamper_rejected / 50.0, 2) if c_tx.enabled else 0.0,
        })
    return rows


def run_all(nat_scale: float = 1.0) -> dict:
    """Run all 3 Member 6 experiments on the 5-node Linux netns topology."""
    netns_topo.ensure_userns_root()
    OUT.mkdir(parents=True, exist_ok=True)
    script = str(Path(__file__).resolve())
    gw_script = str((HERE / "r1_gateway.py").resolve())

    # 6A-1 & 6C run inside the real 5-node netns topology
    nat_rows = []
    cloud_summary = {}
    iptables_nat_ok = False

    with netns_topo.FiveNodeTopology(mtu=1500) as topo:
        iptables_nat_ok = topo.enable_r1_nat()

        # --- 6A-1: NAT mapping aging (15 s / 30 s) vs 8 s heartbeat ---
        # Cases:
        #   (1) NAT=15s, HBT=8s  -> stable, 0 NAT drops!
        #   (2) NAT=15s, HBT=18s -> NAT ages out at 15s, measures outage & reconnect latency!
        #   (3) NAT=30s, HBT=8s  -> stable across 30s window, 0 NAT drops!
        nat_cases = [
            ("nat15s_hbt8s", 15.0 * nat_scale, 8.0 * nat_scale, 20.0 * nat_scale),
            ("nat15s_hbt18s_fail", 15.0 * nat_scale, 18.0 * nat_scale, 20.0 * nat_scale),
            ("nat30s_hbt8s", 30.0 * nat_scale, 8.0 * nat_scale, 32.0 * nat_scale),
        ]
        for idx, (label, nat_to, hbt_s, dur_s) in enumerate(nat_cases):
            port = 9800 + idx
            with tempfile.TemporaryDirectory() as tmp:
                r_ready = Path(tmp) / "r_ready"
                g_ready = Path(tmp) / "g_ready"
                r_stats = Path(tmp) / "r_stats.json"
                g_stats = Path(tmp) / "g_stats.json"
                c_out = Path(tmp) / "c_out.json"

                p_relay = topo.popen_node(
                    "s1",
                    [sys.executable, script, "_relay", "--port", str(port), "--ttl", "30.0", "--ready", str(r_ready), "--out", str(r_stats)],
                )
                while not r_ready.exists():
                    time.sleep(0.05)

                p_gw = topo.popen_node(
                    "r1",
                    [
                        sys.executable, gw_script,
                        "--listen-host", "10.10.1.1", "--listen-port", str(port),
                        "--upstream-host", "10.10.2.2", "--upstream-port", str(port),
                        "--disable-rate-limit",
                        "--nat-timeout-s", f"{nat_to:.2f}",
                        "--ready-file", str(g_ready),
                        "--stats-out", str(g_stats),
                    ],
                )
                while not g_ready.exists():
                    time.sleep(0.05)

                p_probe = topo.popen_node(
                    "h2",
                    [sys.executable, script, "_probe_tx", "--relay-ip", "10.10.2.2", "--relay-port", str(port), "--room", label, "--duration", f"{dur_s + 0.5:.2f}"],
                )
                time.sleep(0.2)
                topo.exec_node(
                    "h1",
                    [
                        sys.executable, script, "_nat_client",
                        "--gw-ip", "10.10.1.1", "--gw-port", str(port),
                        "--room", label,
                        "--heartbeat", f"{hbt_s:.2f}",
                        "--duration", f"{dur_s:.2f}",
                        "--out", str(c_out),
                    ],
                )
                p_probe.wait(timeout=5)
                p_gw.terminate()
                p_relay.terminate()
                p_gw.wait(timeout=5)
                p_relay.wait(timeout=5)

                c_res = json.loads(c_out.read_text())
                g_res = json.loads(g_stats.read_text())
                nat_rows.append({
                    "case": label,
                    "nat_aging_s": round(nat_to, 2),
                    "heartbeat_s": round(hbt_s, 2),
                    "duration_s": round(dur_s, 2),
                    "nat_expirations": g_res["nat_expirations"],
                    "reverse_dropped_nat": g_res["reverse_dropped_nat"],
                    "probes_rx": c_res["probes_rx"],
                    "reconnects": c_res["reconnects"],
                    "mean_reconnect_ms": c_res["mean_reconnect_ms"],
                    "max_outage_s": c_res["max_outage_s"],
                })

        # --- 6C: Cloud S2 Mock GLM HTTP 429 Backoff & Circuit Breaker ---
        with tempfile.TemporaryDirectory() as tmp:
            s2_ready = Path(tmp) / "s2_ready"
            s2_stats = Path(tmp) / "s2_stats.json"
            c_out = Path(tmp) / "glm_client.json"

            p_s2 = topo.popen_node(
                "s2",
                [sys.executable, script, "_mock_glm", "--host", "10.10.3.3", "--port", "8080", "--ready", str(s2_ready), "--out", str(s2_stats)],
            )
            while not s2_ready.exists():
                time.sleep(0.05)

            topo.exec_node(
                "h1",
                [
                    sys.executable, script, "_glm_client",
                    "--s2-url", "http://10.10.3.3:8080/v1/vision",
                    "--admin-url", "http://10.10.3.3:8080/admin/mode",
                    "--out", str(c_out),
                ],
            )
            p_s2.terminate()
            p_s2.wait(timeout=5)
            cloud_summary = {
                "client": json.loads(c_out.read_text()),
                "server": json.loads(s2_stats.read_text()),
            }

    # --- 6A-2: Multi-viewer egress scaling ---
    mv_rows = run_multiviewer_benchmark()

    # --- 6B: Encryption & Privacy overhead ---
    enc_rows = run_encryption_privacy_benchmark()

    # Write CSVs & JSON
    for name, data in (("nat_keepalive.csv", nat_rows), ("multiviewer_scaling.csv", mv_rows), ("encryption_privacy.csv", enc_rows)):
        with open(OUT / name, "w", newline="", encoding="utf-8") as fp:
            w = csv.DictWriter(fp, fieldnames=list(data[0].keys()))
            w.writeheader()
            w.writerows(data)

    summary = {
        "iptables_nat_verified": iptables_nat_ok,
        "nat_keepalive": nat_rows,
        "multiviewer_scaling": mv_rows,
        "encryption_privacy": enc_rows,
        "cloud_429_resilience": cloud_summary,
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Plot 3-panel summary figure
    fig, axes = plt.subplots(1, 3, figsize=(14.5, 4.5), dpi=160)

    # Panel 1: Multi-viewer relay egress scaling
    ax = axes[0]
    vs = [r["viewers"] for r in mv_rows]
    ax.plot(vs, [r["relay_egress_mbps"] for r in mv_rows], "o-", color="#1f77b4", lw=2, label="Measured Relay Egress")
    ax.plot(vs, [r["theoretical_egress_mbps"] for r in mv_rows], "--", color="#ff7f0e", lw=1.6, label="Theoretical 8.28*N Mbps")
    ax.set_xlabel("Concurrent Viewers (N)")
    ax.set_ylabel("Relay Egress Bandwidth (Mbps)")
    ax.set_title("6A: Single-Relay Fan-out Scaling")
    ax.grid(True, ls=":", alpha=0.6)
    ax.legend(fontsize=8)

    # Panel 2: Encryption & Privacy CPU + Latency Overhead
    ax = axes[1]
    labels = [f"{r['cipher']}\n{'+Mask' if r['privacy_mask'] else ''}" for r in enc_rows]
    x = np.arange(len(labels))
    enc_ms = [r["cpu_encrypt_ms"] for r in enc_rows]
    dec_ms = [r["cpu_decrypt_ms"] for r in enc_rows]
    msk_ms = [r["cpu_privacy_mask_ms"] for r in enc_rows]
    ax.bar(x, enc_ms, color="#4c78a8", label="Encrypt (ms/frame)")
    ax.bar(x, dec_ms, bottom=enc_ms, color="#72b7b2", label="Decrypt (ms/frame)")
    ax.bar(x, msk_ms, bottom=[e + d for e, d in zip(enc_ms, dec_ms)], color="#f58518", label="HUD Privacy Blur (ms)")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=7.5)
    ax.set_ylabel("Added Processing Time (ms / frame)")
    ax.set_title("6B: Encryption & Privacy Mask Overhead")
    ax.grid(True, axis="y", ls=":", alpha=0.6)
    ax.legend(fontsize=7.5)

    # Panel 3: Cloud S2 429 Backoff & Circuit Breaker latency trace
    ax = axes[2]
    recs = cloud_summary["client"]["records"]
    rx_idx = np.arange(len(recs))
    lats_ms = [r["latency_s"] * 1000.0 for r in recs]
    colors = [
        "#2ca02c" if (r["ok"] and not r["used_fallback"])
        else "#ff7f0e" if r["used_fallback"]
        else ("#d62728" if r["attempts"] > 0 else "#9467bd")
        for r in recs
    ]
    ax.bar(rx_idx, lats_ms, color=colors)
    ax.set_xlabel("Cloud Transaction Sequence #")
    ax.set_ylabel("Transaction Latency (ms)")
    ax.set_title("6C: S2 HTTP 429 Backoff & Circuit Breaker")
    ax.grid(True, axis="y", ls=":", alpha=0.6)
    from matplotlib.patches import Patch
    ax.legend(
        handles=[
            Patch(color="#2ca02c", label="200 OK"),
            Patch(color="#ff7f0e", label="429->Fallback OK"),
            Patch(color="#d62728", label="Outage Backoff"),
            Patch(color="#9467bd", label="OPEN Fast-Degrade"),
        ],
        fontsize=7,
        loc="upper right",
    )

    plt.tight_layout()
    fig.savefig(OUT / "fig_member6_security_resilience.png")
    plt.close(fig)

    print(json.dumps({
        "iptables_nat": iptables_nat_ok,
        "nat_keepalive": nat_rows,
        "multiviewer": mv_rows,
        "encryption_privacy": enc_rows,
        "breaker": cloud_summary["client"]["breaker_snapshot"],
    }, indent=2))
    return summary


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "_mock_glm":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--host", required=True)
        ap.add_argument("--port", type=int, required=True)
        ap.add_argument("--ready", required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_mock_glm_server(a.host, a.port, a.ready, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_glm_client":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--s2-url", required=True)
        ap.add_argument("--admin-url", required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_glm_client(a.s2_url, a.admin_url, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_relay":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--port", type=int, required=True)
        ap.add_argument("--ttl", type=float, default=30.0)
        ap.add_argument("--ready", required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_relay(a.port, a.ttl, a.ready, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_nat_client":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--gw-ip", required=True)
        ap.add_argument("--gw-port", type=int, required=True)
        ap.add_argument("--room", required=True)
        ap.add_argument("--heartbeat", type=float, required=True)
        ap.add_argument("--duration", type=float, required=True)
        ap.add_argument("--out", required=True)
        a = ap.parse_args()
        worker_nat_keepalive_test(a.gw_ip, a.gw_port, a.room, a.heartbeat, a.duration, a.out)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_probe_tx":
        ap = argparse.ArgumentParser()
        ap.add_argument("cmd")
        ap.add_argument("--relay-ip", required=True)
        ap.add_argument("--relay-port", type=int, required=True)
        ap.add_argument("--room", required=True)
        ap.add_argument("--duration", type=float, required=True)
        a = ap.parse_args()
        worker_probe_sender(a.relay_ip, a.relay_port, a.room, a.duration)
        return

    ap = argparse.ArgumentParser(description="Member 6 relay keepalive, encryption & cloud 429 evaluation")
    ap.add_argument("--nat-scale", type=float, default=1.0, help="Time scale for NAT aging test (1.0 = literal 15s/30s)")
    args = ap.parse_args()
    run_all(nat_scale=args.nat_scale)


if __name__ == "__main__":
    main()
