"""Round 1: reproducible protocol-loss and shared-FIFO discrete-event experiments.

Run from any directory: python experiments/round1_baseline_eval.py
No camera, BLE, API, network reconfiguration, or production-code modifications.
All rates are simulated; p is an independent loss probability PER NAMED LOSS UNIT.
"""
from __future__ import annotations

import argparse
import ast
import bisect
import csv
import hashlib
import importlib.util
import inspect
import json
import math
from pathlib import Path
import random
import struct
import subprocess
import sys

import cv2
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import protocol
sys.path.insert(0, str(ROOT / "versions" / "v1.1_watch"))
import gtp
import telemetry

LOSS_RATES = [0, .005, .01, .015, .02, .03, .05, .08, .10]
BLUE, TEAL, ORANGE, PURPLE = "#176EA5", "#148F87", "#D96B30", "#7952B3"


def literal_settings(path):
    """Read public literals without importing config_local or initializing apps."""
    result = {}
    for node in ast.parse(path.read_text(encoding="utf-8-sig")).body:
        if isinstance(node, ast.Assign):
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    result[target.id] = value
    return result


def source_ref(filename, name):
    path = ROOT / filename
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == name:
            return f"{filename}:{node.lineno}"
    return filename


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def make_jpeg(target, seed, quality):
    """Seeded texture at the REAL configured quality, tuned to near target size.

    A small, legal JPEG COM segment makes the fixture exactly target bytes;
    its length is reported so this is not mistaken for captured camera footage.
    """
    rng = np.random.default_rng(seed)
    h, w = 384, 512
    y, x = np.mgrid[:h, :w]
    base = np.stack([40 + 150*x/w, 40 + 150*y/h, 60 + 100*(x+y)/(w+h)], axis=-1)
    noise = rng.standard_normal((h, w, 3))
    low, high, best = 0., 128., None
    for _ in range(28):
        amplitude = (low + high)/2
        image = np.clip(base + amplitude*noise, 0, 255).astype(np.uint8)
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            raise RuntimeError("JPEG encoder failed")
        data = encoded.tobytes()
        if len(data) <= target - 4:
            best = data
            low = amplitude
        else:
            high = amplitude
    if best is None or target-len(best) > 65537:
        raise ValueError("Cannot tune requested JPEG size")
    padding = target - len(best)
    comment = b"\xff\xfe" + struct.pack("!H", padding-2) + b"R"*(padding-4)
    jpeg = best[:2] + comment + best[2:]
    decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert len(jpeg) == target and decoded is not None
    return jpeg, {"kind": "seeded synthetic JPEG, not camera capture", "bytes": len(jpeg),
                  "encoder_bytes": len(best), "jpeg_comment_bytes": padding,
                  "quality": quality, "width": w, "height": h,
                  "sha256": hashlib.sha256(jpeg).hexdigest()}


def ipv4_loss_units(datagrams, mtu):
    """Model IPv4 fragmentation, no options, DF=0; nonlast payload multiple of 8.

    Bytes below are IP PAYLOAD slices (one UDP header per datagram); no claim
    that these slices were sent by a physical NIC. RFC 791 fragmentation model.
    """
    step = ((mtu - 20)//8)*8
    if step < 8:
        raise ValueError("MTU too small")
    units = []
    for d in datagrams:
        udp = struct.pack("!HHHH", 9500, 9500, len(d)+8, 0) + d
        units.append([udp[i:i+step] for i in range(0, len(udp), step)])
    return units


def probe_parameters(jpeg, mtu, test_datagram):
    config = literal_settings(ROOT / "config.py")
    sim = telemetry.SimSource()
    hr = gtp.encode_hr(96, ts=1)
    batt = gtp.encode_batt(84, ts=1)
    native = list(protocol.fragment(0, jpeg, 0))
    comparison = list(protocol.fragment(0, jpeg, 0, max_datagram=test_datagram))
    mtu_units = ipv4_loss_units(native, mtu)
    return {
        "video_header_format": protocol.HEADER.format,
        "video_header_fields": "magic:2 frame_id:4 total:2 seq:2 payload_len:2 ts_ms:8, network byte order",
        "video_header_bytes": protocol.HEADER_SIZE,
        "native_max_datagram_bytes": protocol.MAX_DATAGRAM,
        "native_payload_L_bytes": protocol.MAX_PAYLOAD,
        "frame_bytes": len(jpeg), "native_app_fragments_N": len(native),
        "native_ipv4_fragments_at_assumed_mtu": sum(map(len, mtu_units)),
        "assumed_ipv4_mtu_bytes": mtu,
        "configured_fps": config["FPS"], "jpeg_quality": config["JPEG_QUALITY"],
        "capture_scale": config["CAPTURE_SCALE"],
        "comparison_datagram_bytes": test_datagram,
        "comparison_payload_L_bytes": test_datagram-protocol.HEADER_SIZE,
        "comparison_app_fragments_N": len(comparison),
        "size_sensitivity": [{"frame_bytes": d, "native_app_N": math.ceil(d/protocol.MAX_PAYLOAD),
                              "comparison_app_N": math.ceil(d/(test_datagram-protocol.HEADER_SIZE))}
                             for d in [40000, 45000, 50000, 51200]],
        "gtp_header_bytes": gtp.HEADER.size, "gtp_crc_bytes": gtp.CRC_SIZE,
        "gtp_crc_variant": "CRC-16/MODBUS", "hr_frame_bytes": len(hr),
        "battery_frame_bytes": len(batt), "gtp_payload_hr_bytes": 1,
        "sim_sample_interval_s": sim.sample_interval,
        "hr_min_delta_bpm": sim.throttle.min_delta,
        "hr_max_silence_s": sim.throttle.max_interval,
        "battery_min_delta_pct": sim.batt_th.min_delta,
        "battery_max_silence_s": sim.batt_th.max_interval,
        "ble_rate": "device notification driven, not a fixed software rate",
        "telemetry_network_status": "local GTP encode/channel/decode; default channel=None, no UDP send",
        "relay_heartbeat_bytes": 4, "relay_heartbeat_interval_s": 8,
        "display_frame_timeout_s": literal_settings(ROOT / "display_main.py")["FRAME_TIMEOUT"],
        "source_refs": [source_ref("protocol.py", "fragment"),
                        source_ref("glasses_main.py", "capture_thread"),
                        source_ref("display_main.py", "run_direct"),
                        source_ref("relay_server.py", "main"),
                        source_ref("versions/v1.1_watch/telemetry.py", "GtpTelemetryBridge"),
                        source_ref("versions/v1.1_watch/telemetry.py", "SimSource")]
    }


def wilson(k, n):
    z = 1.95996398454
    q = k/n
    center = (q+z*z/(2*n))/(1+z*z/n)
    radius = z*math.sqrt(q*(1-q)/n+z*z/(4*n*n))/(1+z*z/n)
    return max(0., center-radius), min(1., center+radius)


def experiment_a(jpeg, args, params):
    specs = [("native_app", protocol.MAX_DATAGRAM, False),
             ("native_ipv4_mtu", protocol.MAX_DATAGRAM, True),
             ("mtu_safe_app", args.datagram, False)]
    summaries, records = [], []
    for scenario_index, (name, datagram_size, ip_loss) in enumerate(specs):
        print(f"1A: {name}: {len(LOSS_RATES)} x {args.frames} frames", flush=True)
        for p_index, p in enumerate(LOSS_RATES):
            rng = random.Random(args.seed + scenario_index*10000 + p_index)
            good = lost_units = total_units = 0
            for frame_id in range(args.frames):
                # Invoke production fragmenter for EVERY frame, not just a binomial draw.
                datagrams = list(protocol.fragment(frame_id, jpeg, frame_id*50,
                                                  max_datagram=datagram_size))
                received = []
                frame_lost = 0
                groups = ipv4_loss_units(datagrams, args.mtu) if ip_loss else [[d] for d in datagrams]
                for datagram, group in zip(datagrams, groups):
                    missing = sum(rng.random() < p for _ in group)
                    frame_lost += missing
                    total_units += len(group)
                    if missing == 0:
                        if ip_loss:
                            assert b"".join(group)[8:] == datagram
                        parsed = protocol.defragment(datagram)
                        assert parsed is not None and parsed[0] == frame_id
                        received.append(parsed)
                lost_units += frame_lost
                complete = len(received) == len(datagrams)
                decoded_ok = False
                if complete:
                    raw = b"".join(part[5] for part in sorted(received, key=lambda part: part[2]))
                    assert raw == jpeg
                    decoded_ok = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) is not None
                good += int(decoded_ok)
                records.append({"scenario": name, "p": p, "frame_id": frame_id,
                                "app_fragments": len(datagrams), "loss_units": sum(map(len, groups)),
                                "lost_units": frame_lost, "complete": int(complete),
                                "decoded": int(decoded_ok)})
            n = sum(map(len, groups))
            bad = args.frames-good
            theoretical = 1-(1-p)**n
            measured = bad/args.frames
            lo, hi = wilson(bad, args.frames)
            summaries.append({"scenario": name, "loss_unit": "IPv4 fragment" if ip_loss else "UDP datagram",
                              "p": p, "frames": args.frames, "app_N": len(datagrams), "loss_N": n,
                              "sent_units": total_units, "lost_units": lost_units,
                              "good_decoded_frames": good, "bad_frames": bad,
                              "theory_flr": theoretical, "measured_flr": measured,
                              "ci95_low": lo, "ci95_high": hi,
                              "absolute_error_pp": abs(measured-theoretical)*100,
                              "effective_fps_20": 20*(1-measured),
                              "effective_fps_configured": params["configured_fps"]*(1-measured)})
    return summaries, records


def simulate_fifo(video_sizes, video_fps, hr_count, hr_hz, hr_bytes, capacity, propagation, seed):
    """Nonpreemptive, work-conserving, infinite FIFO. Sizes count IPv4 bytes.

    Event times are virtual seconds. B(t) includes the residual bytes in service.
    At ties an entire video burst precedes HR, reflecting one send loop.
    Random initial phase, redrawn each video period; HR remains periodic inside it.
    """
    rng = random.Random(seed)
    period = 1/video_fps
    hr_times = []
    epoch = 0
    while len(hr_times) < hr_count:
        phase = rng.uniform(0, min(1/hr_hz, period))
        offset = phase
        while offset < period and len(hr_times) < hr_count:
            hr_times.append(epoch*period+offset)
            offset += 1/hr_hz
        epoch += 1
    events = []
    for index in range(math.ceil(hr_times[-1]*video_fps)+1):
        events.extend((index*period, 0, seq, size) for seq, size in enumerate(video_sizes))
    events.extend((t, 1, i, hr_bytes+28) for i, t in enumerate(hr_times))
    events.sort()
    finish = 0.
    arrivals, starts, finishes, sizes = [], [], [], []
    records = []
    peak = 0.
    for t, kind, seq, size in events:
        backlog = max(0., finish-t)*capacity/8
        peak = max(peak, backlog+size)
        start = max(t, finish)
        finish = start+size*8/capacity
        arrivals.append(t); starts.append(start); finishes.append(finish); sizes.append(size)
        if kind:
            records.append({"hr_index": seq, "arrival_s": t, "service_start_s": start,
                            "service_finish_s": finish, "payload_bytes": hr_bytes,
                            "ip_bytes": size, "queue_delay_ms": (start-t)*1000,
                            "end_to_end_ms": (finish-t+propagation)*1000,
                            "backlog_ahead_bytes": backlog})
    delays = np.array([r["queue_delay_ms"] for r in records])
    assert len(records) == hr_count and all(b >= a for a, b in zip(finishes, finishes[1:]))
    assert np.all(delays >= 0)
    # Service completion times give a precise right-continuous workload trace.
    trace = []
    for t in np.linspace(0, .2, 2001):
        i = bisect.bisect_right(arrivals, float(t))-1
        backlog = max(0., finishes[i]-t)*capacity/8 if i >= 0 else 0.
        trace.append({"time_ms": float(t*1000), "workload_bytes_including_service": float(backlog)})
    stats = {"hr_packets": hr_count, "hr_payload_bytes": hr_bytes,
             "hr_rate_hz": hr_hz, "hr_phase_policy": "periodic within video period, random phase each period",
             "video_fps": video_fps, "video_packets_per_burst": len(video_sizes),
             "video_ip_bytes_per_burst": sum(video_sizes), "link_bps": capacity,
             "propagation_ms": propagation*1000,
             "video_load_fraction": sum(video_sizes)*8*video_fps/capacity,
             "total_load_fraction": (sum(video_sizes)*video_fps+(hr_bytes+28)*hr_hz)*8/capacity,
             "burst_drain_ms": sum(video_sizes)*8/capacity*1000,
             "peak_buffer_kB": peak/1000, "peak_buffer_KiB": peak/1024,
             "mean_ms": float(np.mean(delays)), "p50_ms": float(np.percentile(delays, 50)),
             "p95_ms": float(np.percentile(delays, 95)), "p99_ms": float(np.percentile(delays, 99)),
             "max_ms": float(np.max(delays)),
             "jitter_std_ms": float(np.std(delays)),
             "jitter_mean_abs_successive_ms": float(np.mean(np.abs(np.diff(delays)))),
             "queue_model": "shared infinite FIFO, nonpreemptive, IPv4 bytes; no MAC airtime, retransmission, or OS scheduling",
             "observation_duration_s": hr_times[-1],
             "mean_end_to_end_ms": float(np.mean([r["end_to_end_ms"] for r in records]))}
    return stats, records, trace


def validate_model():
    # A 1250 B video occupies 1 ms at 10 Mbps; HR at 0.1 ms waits exactly 0.9 ms.
    # Test service recurrence independently of the event generator.
    end = 1250*8/10_000_000
    assert math.isclose(max(0., end-.0001)*1000, .9)
    a, _, _ = simulate_fifo([1250], 20, 50, 1000, 64, 10_000_000, .005, 4)
    assert a["max_ms"] <= 1.0 and a["peak_buffer_kB"] >= 1.25
    assert wilson(0, 1000)[0] == 0 and wilson(1000, 1000)[1] == 1
    # All real fragment bytes must survive lossless round trip across a boundary.
    raw = b"abc"*30000
    parts = [protocol.defragment(d) for d in protocol.fragment(3, raw, 100)]
    assert len(parts) == math.ceil(len(raw)/protocol.MAX_PAYLOAD)
    assert b"".join(p[5] for p in parts) == raw


def figures(output, rows, params, stats, trace, hr_records):
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.grid": True, "grid.alpha": .18, "savefig.facecolor": "white"})
    fig, axes = plt.subplots(1, 2, figsize=(14, 5.4), layout="constrained")
    xs = np.linspace(0, .1, 400)
    for n, color in [(20, "#8D9EAA"), (37, BLUE), (50, PURPLE)]:
        axes[0].plot(xs*100, (1-(1-xs)**n)*100, color=color, label=f"Theory: N={n}")
    axes[0].plot(xs*100, (1-(1-xs)**params["native_ipv4_fragments_at_assumed_mtu"])*100,
                 color=ORANGE, ls="--", label=f'Native IPv4 model: N={params["native_ipv4_fragments_at_assumed_mtu"]}')
    axes[0].plot(xs*100, xs*100, color=TEAL, ls=":", label="Native UDP-level theory: N=1")
    for name, color, marker in [("mtu_safe_app", BLUE, "o"), ("native_ipv4_mtu", ORANGE, "s"), ("native_app", TEAL, "^")]:
        subset = [r for r in rows if r["scenario"] == name]
        x = np.array([r["p"]*100 for r in subset]); y = np.array([r["measured_flr"]*100 for r in subset])
        err = np.array([[r["measured_flr"]-r["ci95_low"] for r in subset],
                        [r["ci95_high"]-r["measured_flr"] for r in subset]])*100
        axes[0].errorbar(x, y, yerr=np.maximum(err, 0), fmt=marker, color=color,
                         capsize=2.5, ms=4.5, label=f"Measured simulation: {name}")
    axes[0].set(xlabel="Independent loss per named unit (%)", ylabel="Frame loss rate (%)",
                title="(a) Fragment loss amplification (1,000 frames / point)", ylim=(-2, 103))
    axes[0].legend(fontsize=8, loc="lower right")
    selected = [r for r in rows if r["scenario"] == "mtu_safe_app" and r["p"] == .02][0]
    axes[0].annotate(f'N={selected["loss_N"]}, p=2%\nFLR={selected["measured_flr"]:.1%} (simulation)',
                     (2, selected["measured_flr"]*100), xytext=(3.8, 34),
                     arrowprops={"arrowstyle": "->", "color": BLUE}, fontsize=10, color=BLUE)
    for name, color in [("mtu_safe_app", BLUE), ("native_ipv4_mtu", ORANGE), ("native_app", TEAL)]:
        subset = [r for r in rows if r["scenario"] == name]
        axes[1].plot([r["p"]*100 for r in subset], [r["effective_fps_20"] for r in subset],
                     "o-", color=color, label=f"{name} @ 20 fps")
    subset = [r for r in rows if r["scenario"] == "native_ipv4_mtu"]
    axes[1].plot([r["p"]*100 for r in subset], [r["effective_fps_configured"] for r in subset],
                 "s--", color=ORANGE, alpha=.7, label=f'Native IPv4 model @ configured {params["configured_fps"]} fps')
    axes[1].set(xlabel="Independent loss per named unit (%)", ylabel="Effective decodable FPS",
                title="(b) Useful frame rate collapses", ylim=(0, 21))
    axes[1].axvline(2, color="gray", ls=":", lw=1)
    axes[1].legend(fontsize=8)
    fig.suptitle("Baseline fragility | 50,000-byte synthetic JPEG | no FEC, no retransmission", fontsize=15)
    fig.savefig(output / "fig1_baseline_fragility.png", dpi=300)
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(14, 5.4), layout="constrained")
    t = [r["time_ms"] for r in trace]; q = [r["workload_bytes_including_service"]/1000 for r in trace]
    axes[0].fill_between(t, q, color=BLUE, alpha=.14)
    axes[0].plot(t, q, color=BLUE, lw=1.4)
    axes[0].scatter([r["arrival_s"]*1000 for r in hr_records if r["arrival_s"] < .2],
                    [r["backlog_ahead_bytes"]/1000 for r in hr_records if r["arrival_s"] < .2],
                    s=8, color=ORANGE, alpha=.65, label="64 B HR/control arrivals")
    axes[0].set(xlabel="Virtual time (ms)", ylabel="Outstanding workload (kB, 1 kB = 1,000 B)",
                title="(a) FIFO workload: residual service + queued packets", xlim=(0, 200), ylim=(0, 58))
    axes[0].annotate(f'Burst: {stats["peak_buffer_kB"]:.2f} kB\nDrain: {stats["burst_drain_ms"]:.2f} ms',
                     (50, stats["peak_buffer_kB"]), xytext=(67, 49), fontsize=10,
                     arrowprops={"arrowstyle": "->", "color": BLUE})
    axes[0].legend(fontsize=9, loc="lower right")
    values = np.array([r["queue_delay_ms"] for r in hr_records])
    axes[1].hist(values, bins=40, color=BLUE, alpha=.75, edgecolor="white")
    axes[1].set(xlabel="HR/control queueing delay (ms); propagation excluded", ylabel="Packets / bin",
                title="(b) Small control packets wait behind a video burst")
    cdf = axes[1].twinx()
    ordered = np.sort(values)
    cdf.plot(ordered, np.arange(1, len(values)+1)/len(values), color=ORANGE, label="Empirical CDF")
    cdf.set(ylabel="Cumulative probability", ylim=(0, 1.05)); cdf.grid(False)
    axes[1].axvline(stats["p95_ms"], color=PURPLE, ls="--", label=f'P95 = {stats["p95_ms"]:.2f} ms')
    axes[1].text(.05, .94, f'Mean {stats["mean_ms"]:.2f} ms\nP99 {stats["p99_ms"]:.2f} ms\nMax {stats["max_ms"]:.2f} ms\nJitter (SD) {stats["jitter_std_ms"]:.2f} ms',
                 transform=axes[1].transAxes, va="top", fontsize=10,
                 bbox={"facecolor": "white", "alpha": .9, "edgecolor": "none"})
    axes[1].legend(loc="lower right", fontsize=9); cdf.legend(loc="center right", fontsize=9)
    fig.suptitle("Shared FIFO simulation | 10 Mbps | 20 fps | 37-packet bursts | 2,000 x 64 B control", fontsize=15)
    fig.savefig(output / "fig2_baseline_microburst_queue.png", dpi=300)
    plt.close(fig)


def summary_markdown(summary):
    p = summary["parameters"]
    lines = ["# Round 1 baseline evaluation", "", "Evidence: deterministic simulation, not outdoor measurements.", "",
             "## Extracted repository parameters", "", "| Parameter | Actual value |", "|---|---|",
             f'| Video header | {p["video_header_bytes"]} B, `{p["video_header_format"]}` |',
             f'| Default payload L | {p["native_payload_L_bytes"]} B |',
             f'| 50,000 B JPEG native application N | {p["native_app_fragments_N"]} |',
             f'| Configured FPS | {p["configured_fps"]} |',
             f'| Explicit 1,400 B comparison: L / N | {p["comparison_payload_L_bytes"]} B / {p["comparison_app_fragments_N"]} |',
             f'| Assumed MTU 1,500 B: native IPv4 N | {p["native_ipv4_fragments_at_assumed_mtu"]} |',
             f'| GTP HR / BATT | {p["hr_frame_bytes"]} B / {p["battery_frame_bytes"]} B |',
             '| HR frequency | sample 1 Hz; delta >=2 bpm; max silence 5 s |',
             '| HR transport | local bridge by default; BLE device-dependent notifications |', "",
             "## 1A: empirical FLR vs theory", "",
             "All scenarios use 1,000 frames per point. Loss unit is UDP for app scenarios, IPv4 fragment for native IPv4 model.", "",
             "| p | Native app N=1 T / M | IPv4 N=34 T / M | MTU-safe app N=37 T / M | N=37 FPS @20 |",
             "|---:|---:|---:|---:|---:|"]
    for loss in LOSS_RATES:
        row = [next(r for r in summary["experiment_1a"] if r["scenario"] == s and r["p"] == loss)
               for s in ["native_app", "native_ipv4_mtu", "mtu_safe_app"]]
        cells = [f'{r["theory_flr"]:.2%} / {r["measured_flr"]:.2%}' for r in row]
        lines.append(f'| {loss:.1%} | '+" | ".join(cells)+f' | {row[-1]["effective_fps_20"]:.2f} |')
    lines += ["", "## 1B: shared FIFO discrete-event measurements", "",
              "| Scenario | Peak kB | Mean ms | P50 ms | P95 ms | P99 ms | Max ms | SD jitter ms |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, r in summary["experiment_1b"].items():
        lines.append(f'| {name} | {r["peak_buffer_kB"]:.3f} | {r["mean_ms"]:.3f} | {r["p50_ms"]:.3f} | {r["p95_ms"]:.3f} | {r["p99_ms"]:.3f} | {r["max_ms"]:.3f} | {r["jitter_std_ms"]:.3f} |')
    lines += ["", "## Interpretation and limits", "",
              "- 50 KB means 50,000 bytes here. 50 KiB = 51,200 bytes gives 38 comparison fragments, not 37.",
              "- Native application loss alone does NOT amplify N=37: native N=1. The MTU-safe N=37 setting is explicit and does not modify production defaults.",
              "- Native IPv4 fragmentation is an assumption (MTU=1500, 20 B IPv4 header, DF=0); not a measured path MTU or packet capture. DF/PMTU rejection is not simulated.",
              "- N=37 theory at p=2% is 52.65%; native modeled N=34 theory is 49.69%, not over 50%.",
              "- Production receiver waits for ALL chunks before JPEG decoding. Partial JPEG decoder tolerance does not bypass this gate.",
              "- FIFO is a constructed shared bottleneck, not an explicit queue in relay_server.py. Current HR default is local, not multiplexed on the video socket.",
              "- Stress profile is 20 fps, 64 B HR/control payload at 1000 Hz (random phase each video period); these are NOT production HR defaults.",
              "- Queue workload includes bytes in service; kB is decimal. Queue is infinite, initially empty, work-conserving and nonpreemptive. No queue overflow, Wi-Fi MAC, retries, or capture/encode CPU delays.",
              "- 5 ms propagation is applied AFTER serialization; queue delay excludes it. Jitter = population SD of queue delays; mean absolute successive difference is also in JSON.",
              "- Average load below link capacity can coexist with 30-40 ms burst-induced control delay; this is burst blocking, not demonstrated persistent overload.",
              "- Uniform-phase video-only approximation: T_b=B*8/C, E[W]=T_b^2/(2*T), P(W>w)=(T_b-w)/T for 0<=w<T_b. HR traffic changes this slightly.",
              "- Error bars are 95% Wilson intervals. 1000 trials have sampling uncertainty; do not claim exact identity with theory.",
              "- No physical wireless, camera, BLE, cloud API, or live kernel queue measurement was performed.", "",
              "References: [RFC 791](https://www.rfc-editor.org/rfc/rfc791), [RFC 8085 section 3.2](https://www.rfc-editor.org/rfc/rfc8085#section-3.2).", "",
              "## Reproduce", "", "```powershell", "python experiments/round1_baseline_eval.py", "```", "",
              "Machine-readable summary: `round1_summary.json`; per-frame and per-HR records: CSV; lossless sample: `round1_sample_50000B.jpg`."]
    return "\n".join(lines)+"\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=Path, default=ROOT/"experiments")
    ap.add_argument("--seed", type=int, default=20261111)
    ap.add_argument("--frames", type=int, default=1000)
    ap.add_argument("--datagram", type=int, default=1400)
    ap.add_argument("--mtu", type=int, default=1500)
    args = ap.parse_args()
    if args.frames <= 0 or not 20 < args.datagram <= args.mtu-28:
        ap.error("frames must be positive; comparison UDP payload must fit the assumed MTU")
    output = args.output.resolve(); output.mkdir(parents=True, exist_ok=True)
    validate_model()
    cfg = literal_settings(ROOT/"config.py")
    jpeg, fixture = make_jpeg(50000, args.seed, cfg["JPEG_QUALITY"])
    (output/"round1_sample_50000B.jpg").write_bytes(jpeg)
    params = probe_parameters(jpeg, args.mtu, args.datagram)
    print("REPOSITORY PARAMETERS\n"+json.dumps(params, indent=2, ensure_ascii=True), flush=True)
    rows_a, raw_a = experiment_a(jpeg, args, params)
    native = list(protocol.fragment(0, jpeg, 0))
    native_wire = [len(piece)+20 for group in ipv4_loss_units(native, args.mtu) for piece in group]
    safe_wire = [len(d)+28 for d in protocol.fragment(0, jpeg, 0, max_datagram=args.datagram)]
    stats_b = {}; raw_b = []; traces = []
    primary_records = primary_trace = None
    profiles = [("mtu_safe_20fps_64B_1000Hz", safe_wire, 20, 64, 1000),
                ("native_ipv4_20fps_64B_1000Hz", native_wire, 20, 64, 1000),
                ("native_ipv4_configured_fps_64B_1000Hz", native_wire, params["configured_fps"], 64, 1000)]
    for name, sizes, fps, hr_bytes, hz in profiles:
        stats, records, trace = simulate_fifo(sizes, fps, 2000, hz, hr_bytes, 10_000_000, .005, args.seed)
        stats_b[name] = stats
        raw_b.extend({"scenario": name, **r} for r in records)
        traces.extend({"scenario": name, **r} for r in trace)
        if primary_records is None:
            primary_records, primary_trace = records, trace
    source_files = ["protocol.py", "config.py", "glasses_main.py", "display_main.py", "relay_server.py",
                    "versions/v1.1_watch/gtp.py", "versions/v1.1_watch/telemetry.py"]
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        commit = "unavailable"
    summary = {"seed": args.seed, "evidence_type": "deterministic software simulation using production packet codecs",
               "repository_commit": commit, "fixture": fixture, "parameters": params,
               "runtime": {"python": sys.version.split()[0], "numpy": np.__version__,
                           "opencv": cv2.__version__, "matplotlib": matplotlib.__version__},
               "source_sha256": {f: hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in source_files},
               "experiment_1a": rows_a, "experiment_1b": stats_b}
    write_csv(output/"round1_fragility_summary.csv", rows_a)
    write_csv(output/"round1_fragility_per_frame.csv", raw_a)
    write_csv(output/"round1_hr_packets.csv", raw_b)
    write_csv(output/"round1_queue_trace.csv", traces)
    (output/"round1_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    figures(output, rows_a, params, stats_b[profiles[0][0]], primary_trace, primary_records)
    markdown = summary_markdown(summary)
    (output/"round1_results.md").write_text(markdown, encoding="utf-8")
    print("\n"+markdown, flush=True)
    compact = {"header_B": params["video_header_bytes"], "L_B": params["native_payload_L_bytes"],
               "D_frame_B": len(jpeg), "native_N": params["native_app_fragments_N"],
               "assumed_ipv4_N": params["native_ipv4_fragments_at_assumed_mtu"],
               "comparison_L_B": params["comparison_payload_L_bytes"],
               "comparison_N": params["comparison_app_fragments_N"], "configured_F": params["configured_fps"],
               "fifo_primary": {k: stats_b[profiles[0][0]][k] for k in ["peak_buffer_kB", "mean_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms", "jitter_std_ms"]}}
    print("JSON SUMMARY\n"+json.dumps(compact, indent=2), flush=True)
    print(f"Artifacts: {output}")


if __name__ == "__main__":
    main()
