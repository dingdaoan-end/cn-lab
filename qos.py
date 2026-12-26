"""
qos.py — 成员 3：DSCP 优先级标记与非抢占严格优先级双队列调度器

包含：
1. IPv4 DSCP/TOS 标记工具（EF 0xB8 用于心率/紧急控制与反馈流，BE 0x00 / AF41 0x88 用于视频流）；
2. 非抢占严格优先级双队列（DualPriorityQueue）与单队列 FIFO（FifoQueue）实时调度器：
   - 可部署在 R1 瓶颈网关或 relay_server.py 应用层中继；
   - 支持有限队列深度（limit）、Tail-Drop 统计、单分片非抢占串行化（10 Mbps 下 1428 B = 1.1424 ms）；
   - 精确记录高优控制包排队时延（Mean / P50 / P95 / P99 / Max）与抖动（Jitter SD / IPDV）。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import socket
import statistics
import threading
import time

# IPv4 TOS byte values (DSCP << 2)
DSCP_EF = 0xB8    # Expedited Forwarding (DSCP 46): 紧急心率告警 / 遥测 / 反向反馈
DSCP_AF41 = 0x88  # Assured Forwarding 41 (DSCP 34): 实时视频分片
DSCP_BE = 0x00    # Best Effort (DSCP 0): 默认视频流

IPV4_UDP_OVERHEAD = 28  # 20 B IPv4 + 8 B UDP


def set_socket_dscp(sock: socket.socket, tos: int) -> bool:
    """Set IP_TOS (DSCP) on an IPv4 UDP socket. Returns True on success."""
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, int(tos) & 0xFF)
        return True
    except OSError:
        return False


def classify_packet_priority(payload: bytes, tos: int | None = None) -> int:
    """Classify packet into priority 0 (HIGH) or 1 (LOW).

    Priority 0 (HIGH): DSCP EF (0xB8) or protocol magic GT / FB / REG| / HBT| / ACK|.
    Priority 1 (LOW): Video shards (VR / XF) and bulk traffic.
    """
    if tos is not None and (tos & 0xFC) == (DSCP_EF & 0xFC):
        return 0
    if len(payload) >= 2:
        prefix2 = payload[:2]
        if prefix2 in (b"GT", b"FB"):
            return 0
    if payload.startswith((b"REG|", b"HBT|", b"ACK|")):
        return 0
    return 1


@dataclass
class ScheduledPacket:
    data: bytes
    dest: tuple[str, int]
    priority: int  # 0=high, 1=low
    arrival_s: float
    wire_bytes: int
    tag: str = ""


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def summarize_delays_ms(delays_ms: list[float]) -> dict:
    if not delays_ms:
        return {
            "count": 0,
            "mean_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "p99_ms": 0.0,
            "max_ms": 0.0,
            "jitter_sd_ms": 0.0,
            "jitter_mad_ms": 0.0,
        }
    mean_v = statistics.fmean(delays_ms)
    sd_v = statistics.pstdev(delays_ms) if len(delays_ms) > 1 else 0.0
    diffs = [abs(delays_ms[i] - delays_ms[i - 1]) for i in range(1, len(delays_ms))]
    mad_v = statistics.fmean(diffs) if diffs else 0.0
    return {
        "count": len(delays_ms),
        "mean_ms": mean_v,
        "p50_ms": percentile(delays_ms, 50.0),
        "p95_ms": percentile(delays_ms, 95.0),
        "p99_ms": percentile(delays_ms, 99.0),
        "max_ms": max(delays_ms),
        "jitter_sd_ms": sd_v,
        "jitter_mad_ms": mad_v,
    }


class LinkQueueScheduler:
    """Real-time non-preemptive link serializer supporting FIFO or Strict Priority.

    Models a bottleneck interface of capacity `rate_bps` with finite shared or
    per-class packet queue (`limit` packets). When `mode == "strict_priority"`,
    Q_high is always drained before Q_low, without preempting the packet
    currently in service on the wire.
    """

    def __init__(
        self,
        rate_bps: float = 10_000_000.0,
        limit: int = 30,
        mode: str = "strict_priority",  # "fifo" or "strict_priority"
        high_reserve: int = 0,
        send_fn=None,
    ):
        if mode not in ("fifo", "strict_priority"):
            raise ValueError("mode must be 'fifo' or 'strict_priority'")
        self.rate_bps = float(rate_bps)
        self.limit = int(limit)
        self.mode = mode
        self.high_reserve = int(high_reserve)
        self.send_fn = send_fn

        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._q_high: deque[ScheduledPacket] = deque()
        self._q_low: deque[ScheduledPacket] = deque()
        self._running = False
        self._thread: threading.Thread | None = None

        # Active in-service packet tracking (non-preemptive wire occupancy)
        self._active_end_s = 0.0
        self._active_bytes = 0
        self._active_start_s = 0.0

        # Metrics
        self.enqueued_high = 0
        self.enqueued_low = 0
        self.dropped_high = 0
        self.dropped_low = 0
        self.forwarded_high = 0
        self.forwarded_low = 0
        self.peak_queue_pkts = 0
        self.peak_backlog_bytes = 0.0  # waiting + remaining active bytes
        self.peak_waiting_bytes = 0
        self.high_queue_delays_ms: list[float] = []
        self.low_queue_delays_ms: list[float] = []

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()

    def stop(self, drain_timeout: float = 0.5) -> None:
        deadline = time.perf_counter() + drain_timeout
        while time.perf_counter() < deadline:
            with self._lock:
                if not self._q_high and not self._q_low and time.perf_counter() >= self._active_end_s:
                    break
            time.sleep(0.005)
        with self._lock:
            self._running = False
            self._cv.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _current_backlog_bytes_locked(self, now: float) -> tuple[int, float]:
        waiting = sum(p.wire_bytes for p in self._q_high) + sum(
            p.wire_bytes for p in self._q_low
        )
        rem_active = 0.0
        if now < self._active_end_s and self._active_end_s > self._active_start_s:
            frac = (self._active_end_s - now) / (self._active_end_s - self._active_start_s)
            rem_active = self._active_bytes * max(0.0, min(1.0, frac))
        return waiting, waiting + rem_active

    def enqueue(
        self,
        data: bytes,
        dest: tuple[str, int],
        priority: int | None = None,
        tos: int | None = None,
        now: float | None = None,
        tag: str = "",
    ) -> bool:
        """Offer a packet to the queue. Returns False on finite-buffer Tail-Drop."""
        t_now = time.perf_counter() if now is None else now
        prio = classify_packet_priority(data, tos=tos) if priority is None else int(priority)
        wire = len(data) + IPV4_UDP_OVERHEAD
        pkt = ScheduledPacket(
            data=data,
            dest=dest,
            priority=prio,
            arrival_s=t_now,
            wire_bytes=wire,
            tag=tag,
        )

        with self._lock:
            total_queued = len(self._q_high) + len(self._q_low)
            if self.mode == "fifo":
                if self.limit > 0 and total_queued >= self.limit:
                    if prio == 0:
                        self.dropped_high += 1
                    else:
                        self.dropped_low += 1
                    return False
                self._q_low.append(pkt)
                if prio == 0:
                    self.enqueued_high += 1
                else:
                    self.enqueued_low += 1
            else:
                # Strict priority: optionally reserve high_reserve slots for Q_high.
                if prio == 0:
                    if self.limit > 0 and total_queued >= self.limit:
                        self.dropped_high += 1
                        return False
                    self._q_high.append(pkt)
                    self.enqueued_high += 1
                else:
                    low_cap = max(1, self.limit - self.high_reserve) if self.limit > 0 else 0
                    if self.limit > 0 and (total_queued >= self.limit or len(self._q_low) >= low_cap):
                        self.dropped_low += 1
                        return False
                    self._q_low.append(pkt)
                    self.enqueued_low += 1

            total_after = len(self._q_high) + len(self._q_low)
            if total_after > self.peak_queue_pkts:
                self.peak_queue_pkts = total_after
            waiting_b, total_b = self._current_backlog_bytes_locked(t_now)
            if waiting_b > self.peak_waiting_bytes:
                self.peak_waiting_bytes = waiting_b
            if total_b > self.peak_backlog_bytes:
                self.peak_backlog_bytes = total_b

            self._cv.notify()
            return True

    def _pop_next_locked(self) -> ScheduledPacket | None:
        if self.mode == "strict_priority":
            if self._q_high:
                return self._q_high.popleft()
            if self._q_low:
                return self._q_low.popleft()
            return None
        if self._q_low:
            return self._q_low.popleft()
        if self._q_high:
            return self._q_high.popleft()
        return None

    def _worker(self) -> None:
        while True:
            with self._lock:
                while self._running and not self._q_high and not self._q_low:
                    self._cv.wait(timeout=0.05)
                if not self._running and not self._q_high and not self._q_low:
                    return
                pkt = self._pop_next_locked()
                if pkt is None:
                    continue
                # Strictly work-conserving departure schedule:
                # if packet arrived while link was busy, it begins immediately at _active_end_s;
                # if link was idle, it begins at pkt.arrival_s (clamped to now if first packet).
                now = time.perf_counter()
                if self._active_end_s >= pkt.arrival_s:
                    start_s = self._active_end_s
                else:
                    start_s = max(pkt.arrival_s, now - 0.0002)
                service_s = (pkt.wire_bytes * 8.0) / self.rate_bps
                finish_s = start_s + service_s
                self._active_start_s = start_s
                self._active_end_s = finish_s
                self._active_bytes = pkt.wire_bytes
                queue_delay_ms = max(0.0, (start_s - pkt.arrival_s) * 1000.0)
                if pkt.priority == 0:
                    self.high_queue_delays_ms.append(queue_delay_ms)
                    self.forwarded_high += 1
                else:
                    self.low_queue_delays_ms.append(queue_delay_ms)
                    self.forwarded_low += 1

            # Wait until serialization completes on the bottleneck wire.
            rem = finish_s - time.perf_counter()
            if rem > 0.0006:
                time.sleep(rem - 0.0004)
            while time.perf_counter() < finish_s:
                pass

            if self.send_fn is not None:
                try:
                    self.send_fn(pkt.data, pkt.dest, pkt)
                except OSError:
                    pass

    def stats(self) -> dict:
        with self._lock:
            enq_total = self.enqueued_high + self.enqueued_low
            drop_total = self.dropped_high + self.dropped_low
            offered = enq_total + drop_total
            return {
                "mode": self.mode,
                "rate_bps": self.rate_bps,
                "limit": self.limit,
                "offered_pkts": offered,
                "enqueued_high": self.enqueued_high,
                "enqueued_low": self.enqueued_low,
                "dropped_high": self.dropped_high,
                "dropped_low": self.dropped_low,
                "forwarded_high": self.forwarded_high,
                "forwarded_low": self.forwarded_low,
                "tail_drop_rate": (drop_total / offered) if offered else 0.0,
                "peak_queue_pkts": self.peak_queue_pkts,
                "peak_waiting_kb": self.peak_waiting_bytes / 1000.0,
                "peak_backlog_kb": self.peak_backlog_bytes / 1000.0,
                "high_delay": summarize_delays_ms(list(self.high_queue_delays_ms)),
                "low_delay": summarize_delays_ms(list(self.low_queue_delays_ms)),
            }
