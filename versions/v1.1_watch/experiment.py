"""第二阶段可复现遥测信道与实验运行器。"""

from dataclasses import dataclass
import csv
import json
import math
from pathlib import Path
import random

import gtp
import telemetry


@dataclass(frozen=True)
class TransmissionResult:
    frame: bytes | None
    dropped: bool
    corrupted: bool
    delay_ms: float


class ImpairedChannel:
    """固定种子的丢包、误码与逻辑抖动信道。"""

    def __init__(self, loss_rate=0.0, corruption_rate=0.0,
                 delay_min_ms=0.0, delay_max_ms=0.0, seed=20260923):
        self.loss_rate = loss_rate
        self.corruption_rate = corruption_rate
        self.delay_min_ms = delay_min_ms
        self.delay_max_ms = delay_max_ms
        self.rng = random.Random(seed)

    def transmit(self, frame):
        if self.loss_rate and self.rng.random() < self.loss_rate:
            return TransmissionResult(
                frame=None,
                dropped=True,
                corrupted=False,
                delay_ms=0.0,
            )
        corrupted = False
        transmitted = frame
        if (self.corruption_rate
                and self.rng.random() < self.corruption_rate):
            damaged = bytearray(frame)
            first = gtp.HEADER.size
            last = len(damaged) - gtp.CRC_SIZE - 1
            index = self.rng.randint(first, last) if last >= first else first
            damaged[index] ^= 0x01
            transmitted = bytes(damaged)
            corrupted = True
        delay_ms = (self.rng.uniform(self.delay_min_ms, self.delay_max_ms)
                    if self.delay_max_ms > self.delay_min_ms
                    else float(self.delay_min_ms))
        return TransmissionResult(
            frame=transmitted,
            dropped=False,
            corrupted=corrupted,
            delay_ms=delay_ms,
        )


@dataclass(frozen=True)
class ExperimentConfig:
    name: str
    samples: int = 300
    throttle: bool = True
    seed: int = 20260923
    sample_period_s: float = 1.0
    min_delta: int = 2
    max_interval_s: float = 5.0
    loss_rate: float = 0.0
    corruption_rate: float = 0.0
    delay_min_ms: float = 0.0
    delay_max_ms: float = 0.0


def default_configs(samples=300, seed=20260923):
    """第二阶段报告使用的五组固定对照实验。"""
    return [
        ExperimentConfig(
            name="full_stream", samples=samples, throttle=False, seed=seed),
        ExperimentConfig(
            name="delta_throttle", samples=samples, throttle=True, seed=seed),
        ExperimentConfig(
            name="packet_loss", samples=samples, throttle=True, seed=seed,
            loss_rate=0.10, delay_min_ms=5.0, delay_max_ms=30.0),
        ExperimentConfig(
            name="bit_errors", samples=samples, throttle=True, seed=seed,
            corruption_rate=0.05,
            delay_min_ms=5.0, delay_max_ms=30.0),
        ExperimentConfig(
            name="mixed_degradation", samples=samples, throttle=True,
            seed=seed, loss_rate=0.10, corruption_rate=0.05,
            delay_min_ms=5.0, delay_max_ms=50.0),
    ]


def run_experiment(config):
    """运行一个确定性遥测实验并返回逐样本记录和摘要。"""
    channel = ImpairedChannel(
        loss_rate=config.loss_rate,
        corruption_rate=config.corruption_rate,
        delay_min_ms=config.delay_min_ms,
        delay_max_ms=config.delay_max_ms,
        seed=config.seed,
    )
    transmissions = []
    delivered = []

    def transmit(frame):
        result = channel.transmit(frame)
        transmissions.append(result)
        return result.frame

    bridge = telemetry.GtpTelemetryBridge(
        on_hr=delivered.append, channel=transmit)
    trace = telemetry.generate_hr_trace(config.samples, config.seed)
    throttle = gtp.DeltaThrottle(config.min_delta, config.max_interval_s)
    records = []
    for index, bpm in enumerate(trace):
        logical_time = index * config.sample_period_s
        should_send = (not config.throttle
                       or throttle.should_send(bpm, now=logical_time))
        if not should_send:
            records.append({
                "scenario": config.name,
                "sample_index": index,
                "bpm": bpm,
                "sent": False,
                "dropped": False,
                "corrupted": False,
                "delivered": False,
                "delay_ms": None,
            })
            continue
        bridge.emit_hr(bpm, now=1700000000 + index * config.sample_period_s)
        tx = transmissions[-1]
        records.append({
            "scenario": config.name,
            "sample_index": index,
            "bpm": bpm,
            "sent": True,
            "dropped": tx.dropped,
            "corrupted": tx.corrupted,
            "delivered": not tx.dropped and not tx.corrupted,
            "delay_ms": tx.delay_ms,
        })

    sent = bridge.stats.frames_sent
    received = bridge.stats.frames_received
    lost = sum(1 for tx in transmissions if tx.dropped)
    corrupted = sum(1 for tx in transmissions if tx.corrupted)
    rejected_crc = bridge.stats.frames_rejected_crc
    latencies = sorted(
        tx.delay_ms for tx in transmissions
        if not tx.dropped and not tx.corrupted
    )
    mean_latency = sum(latencies) / len(latencies) if latencies else 0.0
    p95_index = max(0, math.ceil(0.95 * len(latencies)) - 1)
    p95_latency = latencies[p95_index] if latencies else 0.0
    summary = {
        "scenario": config.name,
        "samples_generated": config.samples,
        "packets_sent": sent,
        "packets_delivered": received,
        "packets_lost": lost,
        "packets_corrupted": corrupted,
        "packets_rejected_crc": rejected_crc,
        "bytes_sent": bridge.stats.bytes_sent,
        "mean_latency_ms": round(mean_latency, 2),
        "p95_latency_ms": round(p95_latency, 2),
        "reduction_pct": round(100.0 * (1.0 - sent / config.samples), 2),
        "crc_detection_pct": (
            round(100.0 * rejected_crc / corrupted, 2)
            if corrupted else 100.0
        ),
        "delivery_rate_pct": round(100.0 * received / sent, 2) if sent else 0.0,
    }
    return {"config": config, "summary": summary, "records": records}


def write_artifacts(results, output_dir):
    """把实验结果写成 CSV、JSON 和适合汇报使用的 PNG 图表。"""
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    csv_path = output / "stage2_experiment_records.csv"
    json_path = output / "stage2_experiment_summary.json"
    png_path = output / "stage2_experiment_results.png"

    records = [record for result in results for record in result["records"]]
    fieldnames = [
        "scenario", "sample_index", "bpm", "sent", "dropped",
        "corrupted", "delivered", "delay_ms",
    ]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)

    payload = {
        "seed": results[0]["config"].seed if results else None,
        "samples_per_scenario": (
            results[0]["config"].samples if results else 0),
        "scenarios": [result["summary"] for result in results],
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    summaries = payload["scenarios"]
    labels = [item["scenario"] for item in summaries]
    positions = list(range(len(labels)))
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.6), dpi=160)

    width = 0.36
    axes[0].bar([x - width / 2 for x in positions],
                [item["packets_sent"] for item in summaries], width,
                label="Sent", color="#1F5A7A")
    axes[0].bar([x + width / 2 for x in positions],
                [item["packets_delivered"] for item in summaries], width,
                label="Delivered", color="#22A699")
    axes[0].set_title("Telemetry packets")
    axes[0].set_ylabel("Packets")
    axes[0].set_xticks(positions, labels, rotation=18, ha="right")
    axes[0].legend(frameon=False)
    axes[0].grid(axis="y", alpha=0.2)

    axes[1].bar([x - width / 2 for x in positions],
                [item["reduction_pct"] for item in summaries], width,
                label="Traffic reduction", color="#F29E4C")
    axes[1].bar([x + width / 2 for x in positions],
                [item["crc_detection_pct"] for item in summaries], width,
                label="CRC detection", color="#8B5CF6")
    axes[1].set_title("Efficiency and integrity")
    axes[1].set_ylabel("Percent")
    axes[1].set_ylim(0, 110)
    axes[1].set_xticks(positions, labels, rotation=18, ha="right")
    axes[1].legend(frameon=False)
    axes[1].grid(axis="y", alpha=0.2)

    fig.tight_layout()
    fig.savefig(png_path, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return {"csv": str(csv_path), "json": str(json_path), "png": str(png_path)}
