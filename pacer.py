"""
pacer.py — 成员 2：发送端帧内步进发包器（Packet Pacer）

基于单调时钟 time.perf_counter() 将单帧 N 个 UDP 分片均匀摊平在
alpha * T 窗口内发出，消除帧级微突发（Micro-burst）在浅缓冲网关触发的
Tail-Drop 与队列尖峰。

发送时刻模型（与 Round 2 理论一致）：
    t_j = t_frame_start + j * (alpha * T / N),  j = 0, 1, ..., N-1
其中 T = 1 / fps，alpha in [0.0, 0.98]：
    - alpha = 0.0：突发发送（Burst baseline）
    - alpha = 0.85：纯视频临界平滑阈值附近（理论 0.8454）
    - alpha = 0.92：混合控制流临界平滑阈值之上（理论 0.9125）
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


def _precise_sleep_until(target_s: float, spin_margin_s: float = 0.0004) -> None:
    """Hybrid sleep + short busy-wait for sub-millisecond pacing accuracy."""
    while True:
        rem = target_s - time.perf_counter()
        if rem <= 0.0:
            return
        if rem > spin_margin_s:
            time.sleep(rem - spin_margin_s)
        else:
            # Fine spin for the final ~0.4 ms so 1.1 ms packet spacing is sharp.
            while time.perf_counter() < target_s:
                pass
            return


@dataclass
class PacerStats:
    frames_sent: int = 0
    packets_sent: int = 0
    bytes_sent: int = 0
    frame_span_ms: list[float] = field(default_factory=list)
    spacing_error_ms: list[float] = field(default_factory=list)

    def summary(self) -> dict:
        spans = self.frame_span_ms
        errs = self.spacing_error_ms
        return {
            "frames_sent": self.frames_sent,
            "packets_sent": self.packets_sent,
            "bytes_sent": self.bytes_sent,
            "mean_frame_span_ms": (sum(spans) / len(spans)) if spans else 0.0,
            "max_frame_span_ms": max(spans) if spans else 0.0,
            "mean_abs_spacing_err_ms": (
                sum(abs(e) for e in errs) / len(errs) if errs else 0.0
            ),
        }


class PacketPacer:
    """Microsecond-resolution intra-frame packet pacer."""

    def __init__(
        self,
        alpha: float = 0.0,
        fps: float = 20.0,
        spin_margin_s: float = 0.0004,
        record_stats: bool = False,
    ):
        if not 0.0 <= alpha < 1.0:
            raise ValueError("alpha must be in [0.0, 1.0)")
        if fps <= 0:
            raise ValueError("fps must be > 0")
        self.alpha = float(alpha)
        self.fps = float(fps)
        self.frame_period = 1.0 / self.fps
        self.spin_margin_s = float(spin_margin_s)
        self.record_stats = record_stats
        self.stats = PacerStats()

    def set_alpha(self, alpha: float) -> None:
        if not 0.0 <= alpha < 1.0:
            raise ValueError("alpha must be in [0.0, 1.0)")
        self.alpha = float(alpha)

    def send_frame(
        self,
        sock,
        datagrams: list[bytes],
        dest: tuple[str, int],
        frame_start: float | None = None,
        alpha: float | None = None,
        on_packet=None,
    ) -> dict:
        """Send one frame's datagrams with intra-frame pacing.

        Returns per-frame timing metadata (start, end, span_ms, count).
        """
        n = len(datagrams)
        if n == 0:
            return {"count": 0, "span_ms": 0.0}

        eff_alpha = self.alpha if alpha is None else float(alpha)
        t_start = time.perf_counter() if frame_start is None else frame_start
        interval = (eff_alpha * self.frame_period / n) if eff_alpha > 0.0 else 0.0

        first_sent = None
        last_sent = t_start
        total_bytes = 0

        for idx, dgram in enumerate(datagrams):
            if interval > 0.0 and idx > 0:
                target = t_start + idx * interval
                _precise_sleep_until(target, self.spin_margin_s)
            now = time.perf_counter()
            if first_sent is None:
                first_sent = now
            if self.record_stats and interval > 0.0 and idx > 0:
                expected = t_start + idx * interval
                self.stats.spacing_error_ms.append((now - expected) * 1000.0)
            sock.sendto(dgram, dest)
            last_sent = now
            total_bytes += len(dgram)
            if on_packet is not None:
                on_packet(idx, dgram, now)

        span_ms = (last_sent - (first_sent or t_start)) * 1000.0
        self.stats.frames_sent += 1
        self.stats.packets_sent += n
        self.stats.bytes_sent += total_bytes
        if self.record_stats:
            self.stats.frame_span_ms.append(span_ms)
        return {
            "count": n,
            "bytes": total_bytes,
            "start": first_sent or t_start,
            "end": last_sent,
            "span_ms": span_ms,
            "interval_ms": interval * 1000.0,
        }


def theoretical_video_peak_kb(
    frame_wire_sizes: list[int],
    link_bps: float,
    alpha: float,
    fps: float = 20.0,
) -> float:
    """Exact discrete recursion Q_i = L_i + max(0, Q_{i-1} - C_B * Delta)."""
    n = len(frame_wire_sizes)
    if n == 0:
        return 0.0
    c_bytes = link_bps / 8.0
    delta = alpha * (1.0 / fps) / n
    q = 0.0
    peak = 0.0
    for sz in frame_wire_sizes:
        q = sz + max(0.0, q - c_bytes * delta)
        if q > peak:
            peak = q
    return peak / 1000.0
