"""Member 4: grouped XOR-FEC and intra-frame interleaving comparison.

Evidence on this VM is userspace UDP loss, not kernel tc netem.
CONFIG_NET_SCH_NETEM is not set, and iproute2/tc are unavailable.

Run from the repository root:
    python3 experiments/member4_xf_eval.py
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
import statistics
import struct
import sys
import threading
import time

import cv2
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import protocol

HERE = Path(__file__).resolve().parent
OUT = HERE / "member4"
JPEG_PATH = HERE / "round1_sample_50000B.jpg"

FPS = 20
SEED = 20261111
FRAME_TIMEOUT = protocol.DEFAULT_FRAME_TIMEOUT
MEAN_BURST = 4.0  # packets; Gilbert special case, bad state always drops
IPV4_UDP_OVERHEAD = 28
LINK_BPS = 10_000_000
# Larger than one G=4 frame (47 packets) so the counterexample measures the
# 10 Mbps rate overflow, not member 2's 37-packet micro-burst into limit 30.
QUEUE_LIMIT = 80

# Gilbert: P(G->B)=p_gb, P(B->G)=p_bg=1/MEAN_BURST, loss_good=0, loss_bad=1.
# Mean loss = p_gb / (p_gb + p_bg).
GE_PARAMS = {
    0.02: {"p_gb": 0.02 * (1.0 / MEAN_BURST) / 0.98, "p_bg": 1.0 / MEAN_BURST,
           "loss_good": 0.0, "loss_bad": 1.0},
    0.05: {"p_gb": 0.05 * (1.0 / MEAN_BURST) / 0.95, "p_bg": 1.0 / MEAN_BURST,
           "loss_good": 0.0, "loss_bad": 1.0},
}


def load_jpeg():
    if JPEG_PATH.exists():
        data = JPEG_PATH.read_bytes()
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is not None and len(data) == 50000:
            return data, img
    rng = np.random.default_rng(SEED)
    image = rng.integers(0, 256, size=(384, 512, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 55])
    if not ok:
        raise RuntimeError("JPEG encode failed")
    data = buf.tobytes()
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return data, img


def packet_id(datagram):
    kind = protocol.header_kind(datagram)
    if kind == "vr":
        parsed = protocol.defragment(datagram)
        if parsed is None:
            return None
        return parsed[0], ("vr", parsed[2])
    if kind == "xf":
        parsed = protocol.parse_xf_header(datagram)
        if parsed is None:
            return None
        return parsed["frame_id"], ("xf", parsed["group_first"])
    return None


def group_multi_erasure_stats(arrived, total, group_size):
    if not group_size:
        missing = total - sum(1 for key in arrived if key[0] == "vr")
        return 0, 0, missing
    groups = 0
    multi = 0
    for _, first, gm in protocol.group_plan(total, group_size):
        groups += 1
        missing = sum(1 for seq in range(first, first + gm)
                      if ("vr", seq) not in arrived)
        if ("xf", first) not in arrived:
            missing += 1
        if missing >= 2:
            multi += 1
    return groups, multi, None


class IndependentLoss:
    def __init__(self, p, seed):
        self.p = p
        self.rng = random.Random(seed)
        self.seen = 0
        self.dropped = 0
        self.bursts = []
        self._run = 0

    def drop(self):
        self.seen += 1
        lost = self.rng.random() < self.p
        self._account(lost)
        return lost

    def _account(self, lost):
        if lost:
            self.dropped += 1
            self._run += 1
        elif self._run:
            self.bursts.append(self._run)
            self._run = 0

    def finish(self):
        if self._run:
            self.bursts.append(self._run)
            self._run = 0

    def summary(self):
        self.finish()
        return {
            "seen": self.seen,
            "dropped": self.dropped,
            "measured_loss": (self.dropped / self.seen) if self.seen else 0.0,
            "mean_burst": (statistics.mean(self.bursts) if self.bursts else 0.0),
            "bursts": len(self.bursts),
        }


class GilbertElliott(IndependentLoss):
    def __init__(self, p_gb, p_bg, loss_good, loss_bad, seed):
        super().__init__(0.0, seed)
        self.p_gb = p_gb
        self.p_bg = p_bg
        self.loss_good = loss_good
        self.loss_bad = loss_bad
        self.bad = False

    def drop(self):
        self.seen += 1
        lost = self.rng.random() < (self.loss_bad if self.bad else self.loss_good)
        if self.bad:
            if self.rng.random() < self.p_bg:
                self.bad = False
        elif self.rng.random() < self.p_gb:
            self.bad = True
        self._account(lost)
        return lost


class TokenBucketQueue:
    """Userspace 10 Mbps / limit-30 stand-in. Not a kernel qdisc."""

    def __init__(self, bps, limit):
        self.bps = bps
        self.limit = limit
        self.queue = []
        self.next_free = time.perf_counter()
        self.dropped = 0
        self.forwarded = 0

    def offer(self, datagram, now):
        wire = len(datagram) + IPV4_UDP_OVERHEAD
        service = wire * 8.0 / self.bps
        start = max(now, self.next_free)
        wait = start - now
        queued = sum(1 for _, t in self.queue if t > now)
        if queued >= self.limit:
            self.dropped += 1
            return None
        self.next_free = start + service
        self.queue.append((datagram, self.next_free))
        return wait

    def pop_ready(self, now):
        ready = []
        keep = []
        for datagram, done_at in self.queue:
            if done_at <= now:
                ready.append(datagram)
                self.forwarded += 1
            else:
                keep.append((datagram, done_at))
        self.queue = keep
        return ready


def bind_udp(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8 * 1024 * 1024)
    sock.bind(("127.0.0.1", port))
    return sock


def run_path(jpeg, frames, group_size, interleave, loss_model, seed,
             rate_limit=False, ports=(19500, 19501, 19502)):
    """Send paced UDP frames through a userspace dropper to a decoder."""
    src_port, drop_port, dst_port = ports
    sender = bind_udp(src_port)
    dropper = bind_udp(drop_port)
    receiver = bind_udp(dst_port)
    dropper.settimeout(0.001)
    receiver.settimeout(0.05)

    stop = threading.Event()
    arrivals = {}
    decoded_ids = set()
    decode_fail = 0
    lock = threading.Lock()
    assembler = protocol.FrameAssembler(timeout=FRAME_TIMEOUT)
    cpu_decode = 0.0
    cpu_recover = 0.0

    def recv_loop():
        nonlocal decode_fail, cpu_decode, cpu_recover
        while not stop.is_set():
            try:
                datagram, _ = receiver.recvfrom(protocol.MAX_DATAGRAM)
            except socket.timeout:
                with lock:
                    assembler.expire()
                continue
            ident = packet_id(datagram)
            t0 = time.perf_counter()
            with lock:
                if ident is not None:
                    fid, key = ident
                    arrivals.setdefault(fid, set()).add(key)
                finished = assembler.push(datagram)
                assembler.expire()
            cpu_recover += time.perf_counter() - t0
            if finished is None:
                continue
            fid, raw, _ = finished
            t1 = time.perf_counter()
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            cpu_decode += time.perf_counter() - t1
            if img is None:
                decode_fail += 1
                continue
            decoded_ids.add(fid)

    worker = threading.Thread(target=recv_loop, daemon=True)
    worker.start()

    shaper = TokenBucketQueue(LINK_BPS, QUEUE_LIMIT) if rate_limit else None
    drop_thread_stop = threading.Event()

    def drop_loop():
        while not drop_thread_stop.is_set():
            try:
                datagram, _ = dropper.recvfrom(protocol.MAX_DATAGRAM)
            except socket.timeout:
                if shaper is not None:
                    now = time.perf_counter()
                    for pkt in shaper.pop_ready(now):
                        dropper.sendto(pkt, ("127.0.0.1", dst_port))
                continue
            if loss_model.drop():
                continue
            if shaper is None:
                dropper.sendto(datagram, ("127.0.0.1", dst_port))
            else:
                now = time.perf_counter()
                shaper.offer(datagram, now)
                for pkt in shaper.pop_ready(time.perf_counter()):
                    dropper.sendto(pkt, ("127.0.0.1", dst_port))

    drop_worker = threading.Thread(target=drop_loop, daemon=True)
    drop_worker.start()

    t_start = time.perf_counter()
    period = 1.0 / FPS
    packets_sent = 0
    cpu_encode = 0.0
    n_source = None
    for frame_id in range(frames):
        slot = t_start + frame_id * period
        now = time.perf_counter()
        if now < slot:
            time.sleep(slot - now)
        t0 = time.perf_counter()
        datagrams = protocol.encode_frame(
            frame_id, jpeg, int(time.time() * 1000),
            group_size=group_size, interleave=interleave,
            max_datagram=protocol.FEC_MAX_DATAGRAM)
        cpu_encode += time.perf_counter() - t0
        if n_source is None:
            n_source = sum(1 for d in datagrams if protocol.header_kind(d) == "vr")
        for datagram in datagrams:
            sender.sendto(datagram, ("127.0.0.1", drop_port))
            packets_sent += 1
    # Drain shaper and wait for reassembly timeout.
    drain_until = time.perf_counter() + FRAME_TIMEOUT + 0.3
    while time.perf_counter() < drain_until:
        time.sleep(0.01)
    send_window = frames / float(FPS)
    elapsed = time.perf_counter() - t_start
    drop_thread_stop.set()
    stop.set()
    worker.join(timeout=1)
    drop_worker.join(timeout=1)
    with lock:
        assembler.expire(now=time.time() + FRAME_TIMEOUT + 1)
        leftover = dict(arrivals)

    groups = 0
    multi = 0
    for fid in range(frames):
        g, m, _ = group_multi_erasure_stats(
            leftover.get(fid, set()), n_source, group_size)
        groups += g
        multi += m

    sender.close()
    dropper.close()
    receiver.close()
    loss_summary = loss_model.summary()
    decoded = len(decoded_ids)
    return {
        "frames": frames,
        "decoded": decoded,
        "decode_fail": decode_fail,
        "success_ratio": decoded / frames,
        "opencv_decode_fps": decoded / send_window,
        "elapsed_s": elapsed,
        "packets_sent": packets_sent,
        "n_source": n_source,
        "k_parity": (0 if not group_size
                     else math.ceil(n_source / group_size)),
        "groups": groups,
        "multi_erasure_groups": multi,
        "multi_erasure_ratio": (multi / groups) if groups else 0.0,
        "cpu_encode_s": cpu_encode,
        "cpu_recover_s": cpu_recover,
        "cpu_jpeg_decode_s": cpu_decode,
        "rate_limit_drops": 0 if shaper is None else shaper.dropped,
        **loss_summary,
    }


def cpu_split(jpeg, repeats=80):
    """Split endpoint CPU time into JPEG vs XOR/interleave."""
    rows = []
    raw_img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    for g, interleave in [(0, False), (8, False), (8, True),
                          (6, False), (6, True), (4, False), (4, True)]:
        t_jpeg_enc = t_xor_enc = t_xor_dec = t_jpeg_dec = 0.0
        for i in range(repeats):
            t0 = time.perf_counter()
            ok, buf = cv2.imencode(".jpg", raw_img,
                                   [cv2.IMWRITE_JPEG_QUALITY, 55])
            t_jpeg_enc += time.perf_counter() - t0
            payload = jpeg  # keep the 50,000 B fixture; encode time still measured
            t1 = time.perf_counter()
            packets = protocol.encode_frame(
                i, payload, 0, group_size=g, interleave=interleave,
                max_datagram=protocol.FEC_MAX_DATAGRAM)
            t_xor_enc += time.perf_counter() - t1
            assembler = protocol.FrameAssembler()
            t2 = time.perf_counter()
            done = None
            for packet in packets:
                done = assembler.push(packet) or done
            t_xor_dec += time.perf_counter() - t2
            t3 = time.perf_counter()
            img = cv2.imdecode(np.frombuffer(done[1], np.uint8), cv2.IMREAD_COLOR)
            t_jpeg_dec += time.perf_counter() - t3
            if not ok or img is None:
                raise RuntimeError("CPU bench JPEG failed")
        rows.append({
            "G": g,
            "interleave": interleave,
            "repeats": repeats,
            "jpeg_encode_ms": 1000 * t_jpeg_enc / repeats,
            "xor_interleave_encode_ms": 1000 * t_xor_enc / repeats,
            "xor_recover_ms": 1000 * t_xor_dec / repeats,
            "jpeg_decode_ms": 1000 * t_jpeg_dec / repeats,
        })
    return rows


def theory_success(n, g, p):
    if not g:
        return (1 - p) ** n
    return math.prod(
        (1 - p) ** min(g, n - i) * (1 + min(g, n - i) * p)
        for i in range(0, n, g))


def configs():
    items = [("none", 0, False)]
    for g in (8, 6, 4):
        items.append(("G%d" % g, g, False))
        items.append(("G%d+IL" % g, g, True))
    return items


def make_loss(kind, target_p, seed):
    if kind == "iid":
        return IndependentLoss(target_p, seed)
    params = GE_PARAMS[target_p]
    return GilbertElliott(params["p_gb"], params["p_bg"],
                          params["loss_good"], params["loss_bad"], seed)


def plot_fps(rows, path):
    fig, axes = plt.subplots(2, 2, figsize=(11.2, 7.6), sharey=True)
    labels = [name for name, _, _ in configs()]
    x = np.arange(len(labels))
    panels = [
        (0, 0, "iid", 0.02, "Independent loss 2%"),
        (0, 1, "iid", 0.05, "Independent loss 5%"),
        (1, 0, "ge", 0.02, "Gilbert-Elliott mean 2%"),
        (1, 1, "ge", 0.05, "Gilbert-Elliott mean 5%"),
    ]
    for r, c, kind, p, title in panels:
        ax = axes[r][c]
        fps = []
        for name, _, _ in configs():
            match = next(row for row in rows
                         if row["loss_kind"] == kind
                         and row["target_p"] == p
                         and row["scheme"] == name
                         and not row["rate_limit"])
            fps.append(match["opencv_decode_fps"])
        ax.bar(x, fps, color="#176EA5")
        ax.axhline(FPS, color="#888888", ls="--", lw=1)
        ax.set_xticks(x, labels, rotation=30, ha="right")
        ax.set_title(title)
        ax.set_ylabel("OpenCV decode FPS")
        ax.set_ylim(0, 22)
    fig.suptitle("Member 4 | userspace loss, no 10 Mbps cap | 20 fps send")
    fig.tight_layout()
    fig.savefig(path, dpi=140)
    plt.close(fig)


def write_csv(path, rows):
    if not rows:
        return
    keys = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--frames", type=int, default=400)
    parser.add_argument("--budget-frames", type=int, default=200)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    frames = 40 if args.quick else args.frames
    budget_frames = 40 if args.quick else args.budget_frames

    OUT.mkdir(parents=True, exist_ok=True)
    jpeg, img = load_jpeg()
    kernel = {
        "uname": os.uname().release,
        "config_net_sch_netem": "not set",
        "tc_available": False,
        "evidence": "userspace UDP Gilbert-Elliott / Bernoulli dropper; not kernel tc",
    }
    try:
        import gzip
        cfg = gzip.open("/proc/config.gz", "rt").read()
        kernel["config_net_sch_netem"] = (
            "y" if "CONFIG_NET_SCH_NETEM=y" in cfg else "not set")
    except OSError:
        pass

    cpu_rows = cpu_split(jpeg, repeats=40 if args.quick else 80)
    write_csv(OUT / "cpu_split.csv", cpu_rows)

    rows = []
    port_base = 21000
    run_index = 0
    for kind in ("iid", "ge"):
        for target_p in (0.02, 0.05):
            for scheme, g, interleave in configs():
                seed = SEED + run_index * 17
                loss = make_loss(kind, target_p, seed)
                ports = (port_base, port_base + 1, port_base + 2)
                port_base += 3
                print("run", kind, target_p, scheme, "frames", frames, flush=True)
                result = run_path(jpeg, frames, g, interleave, loss, seed,
                                  rate_limit=False, ports=ports)
                row = {
                    "loss_kind": kind,
                    "target_p": target_p,
                    "scheme": scheme,
                    "G": g,
                    "interleave": interleave,
                    "rate_limit": False,
                    "theory_success_iid": theory_success(37, g, target_p),
                    **result,
                }
                rows.append(row)
                run_index += 1
                print("  fps=%.2f success=%.3f loss=%.4f burst=%.2f multi=%.4f"
                      % (row["opencv_decode_fps"], row["success_ratio"],
                         row["measured_loss"], row["mean_burst"],
                         row["multi_erasure_ratio"]), flush=True)

    budget_rows = []
    for scheme, g, interleave in (("none", 0, False), ("G4", 4, False),
                                  ("G4+IL", 4, True)):
        seed = SEED + 9000 + g
        loss = IndependentLoss(0.0, seed)
        ports = (port_base, port_base + 1, port_base + 2)
        port_base += 3
        print("budget", scheme, flush=True)
        result = run_path(jpeg, budget_frames, g, interleave, loss, seed,
                          rate_limit=True, ports=ports)
        row = {
            "loss_kind": "none",
            "target_p": 0.0,
            "scheme": scheme,
            "G": g,
            "interleave": interleave,
            "rate_limit": True,
            "theory_success_iid": 1.0,
            **result,
        }
        budget_rows.append(row)
        print("  fps=%.2f success=%.3f rate_drops=%d"
              % (row["opencv_decode_fps"], row["success_ratio"],
                 row["rate_limit_drops"]), flush=True)

    write_csv(OUT / "main_comparison.csv", rows)
    write_csv(OUT / "over_budget.csv", budget_rows)
    plot_fps(rows, OUT / "fig_member4_decode_fps.png")

    summary = {
        "seed": SEED,
        "fps_send": FPS,
        "frames_per_point": frames,
        "jpeg_bytes": len(jpeg),
        "jpeg_shape": list(img.shape),
        "payload_L": protocol.FEC_PAYLOAD_LEN,
        "timeout_s": FRAME_TIMEOUT,
        "mean_burst_target": MEAN_BURST,
        "ge_params": {str(k): v for k, v in GE_PARAMS.items()},
        "kernel": kernel,
        "cpu_split": cpu_rows,
        "main": rows,
        "over_budget": budget_rows,
        "parameters_chosen": {
            "G_definition": "max source shards per group; one XOR parity per group",
            "last_group": "actual gm, no dummy shards",
            "datagram": "1400 B when comparing FEC; L=1380; N=37 for 50000 B",
            "legacy_default": "fec-g=0 keeps VR and max_datagram=60000",
            "interleave": "round-robin across groups; default off",
            "timeout": "0.5 s from first packet of the frame; drop whole frame",
            "ge": "Gilbert special case, mean burst 4 packets, mean loss 2% or 5%",
            "main_path": "loss only, no 10 Mbps cap",
            "over_budget": "userspace 10 Mbps token bucket, queue 30 packets, p=0",
        },
    }
    (OUT / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
