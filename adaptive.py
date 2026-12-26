"""
adaptive.py — 成员 5：基于滑动窗口 + EWMA 反馈的源—信道联合自适应闭环控制器

组成：
1. 20 B 反向反馈报文协议（magic=b"FB"，格式 `!2sIHHffH`）：
   由显示端 display_main.py 定期回传给眼镜端 glasses_main.py（支持直连与中继反向转发）。
2. SlidingEwmaLossEstimator（接收端在线丢包估计器）：
   按帧序号追踪预期源+校验包数与实收包数，在滑动窗口内计算瞬时丢包率 p_inst，
   再经 EWMA 平滑得到 p_ewma = beta * p_inst + (1 - beta) * p_ewma；
   同时区分快速恶化上升（高响应 beta_up）与信道恢复下降（较保守 beta_down），降低误判。
3. JointSourceChannelController（发送端联合优化与防振荡状态机）：
   在严格包槽预算约束 `N(Q) + K(N(Q), G) <= max_budget (37)` 下，在线最大化
       Utility(Q, G; p_hat) = PSNR(Q) * (1 - P_FLR,XOR(N(Q), G, p_hat))
   并引入迟滞防振荡（hysteresis margin + 最小驻留周期 dwell_s），避免在边界处频繁抖动切档。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import struct
import time

MAGIC_FB = b"FB"
FB_HEADER = struct.Struct("!2sIHHffH")  # 2+4+2+2+4+4+2 = 20 B
FB_HEADER_SIZE = FB_HEADER.size

# Calibrated R-D table aligned with Round 3 (512x384 benchmark scene, L=1380 B)
# Each entry: (Q, jpeg_bytes, N_shards, psnr_db)
DEFAULT_RD_PROFILE: list[tuple[int, int, int, float]] = [
    (30, 27904, 21, 17.51030),
    (40, 37136, 27, 17.58892),
    (50, 45816, 34, 17.66994),
    (55, 50000, 37, 17.72190),
]

ALLOWED_G_CANDIDATES = (0, 8, 6, 4)


def pack_feedback(
    fb_seq: int,
    win_recv: int,
    win_lost: int,
    inst_loss: float,
    ewma_loss: float,
    flags: int = 0,
) -> bytes:
    return FB_HEADER.pack(
        MAGIC_FB,
        int(fb_seq) & 0xFFFFFFFF,
        min(0xFFFF, max(0, int(win_recv))),
        min(0xFFFF, max(0, int(win_lost))),
        float(inst_loss),
        float(ewma_loss),
        int(flags) & 0xFFFF,
    )


def unpack_feedback(datagram: bytes) -> dict | None:
    if len(datagram) < FB_HEADER_SIZE:
        return None
    magic, fb_seq, win_recv, win_lost, inst_loss, ewma_loss, flags = FB_HEADER.unpack(
        datagram[:FB_HEADER_SIZE]
    )
    if magic != MAGIC_FB:
        return None
    return {
        "fb_seq": fb_seq,
        "win_recv": win_recv,
        "win_lost": win_lost,
        "inst_loss": max(0.0, min(1.0, inst_loss)),
        "ewma_loss": max(0.0, min(1.0, ewma_loss)),
        "flags": flags,
    }


def xor_frame_success_prob(n_shards: int, group_size: int, loss_p: float) -> float:
    """Exact IID frame success probability for grouped XOR-FEC."""
    p = max(0.0, min(1.0, float(loss_p)))
    if n_shards <= 0:
        return 0.0
    if group_size == 0:
        return (1.0 - p) ** n_shards
    prob = 1.0
    for first in range(0, n_shards, group_size):
        gm = min(group_size, n_shards - first)
        prob *= ((1.0 - p) ** gm) * (1.0 + gm * p)
    return prob


def parity_count(n_shards: int, group_size: int) -> int:
    if group_size == 0:
        return 0
    return math.ceil(n_shards / group_size)


class SlidingEwmaLossEstimator:
    """Receiver-side sliding-window + asymmetric EWMA packet loss estimator."""

    def __init__(
        self,
        window_frames: int = 20,
        beta_up: float = 0.45,
        beta_down: float = 0.20,
        report_interval_s: float = 0.5,
    ):
        self.window_frames = max(5, int(window_frames))
        self.beta_up = float(beta_up)
        self.beta_down = float(beta_down)
        self.report_interval_s = float(report_interval_s)

        # Track per-frame expected & received unique packets before finalizing
        self._active: dict[int, dict] = {}
        self._finalized: deque[tuple[int, int, int]] = deque(maxlen=self.window_frames)
        self._highest_fid = -1
        self._last_report_s = 0.0
        self._fb_seq = 0
        self.ewma_loss = 0.0
        self.inst_loss = 0.0
        self.history: list[dict] = []

    def observe_packet(
        self,
        frame_id: int,
        kind: str,
        key: int,
        total_source: int,
        group_size: int = 0,
        now: float | None = None,
    ) -> None:
        """Record one arrived VR or XF packet."""
        now = time.perf_counter() if now is None else now
        entry = self._active.get(frame_id)
        if entry is None:
            entry = {
                "total": total_source,
                "group_size": group_size,
                "seen": set(),
                "last_s": now,
            }
            self._active[frame_id] = entry
        if total_source > 0:
            entry["total"] = total_source
        if group_size > 0:
            entry["group_size"] = group_size
        entry["seen"].add((kind, key))
        entry["last_s"] = now
        if frame_id > self._highest_fid:
            self._highest_fid = frame_id
        # Finalize frames that are at least 3 frame_ids behind the frontier
        self._flush_old(now)

    def _flush_old(self, now: float) -> None:
        cutoff = self._highest_fid - 3
        ready = sorted(
            fid
            for fid, entry in self._active.items()
            if fid <= cutoff or (now - entry["last_s"]) > 0.35
        )
        for fid in ready:
            entry = self._active.pop(fid)
            total = max(1, int(entry["total"]))
            g = int(entry["group_size"])
            expected = total + parity_count(total, g)
            recv = min(expected, len(entry["seen"]))
            lost = max(0, expected - recv)
            self._finalized.append((fid, recv, lost))

    def compute_update(self, now: float | None = None, force: bool = False) -> bytes | None:
        """If report_interval elapsed (or force=True), update EWMA and return FB datagram."""
        now = time.perf_counter() if now is None else now
        self._flush_old(now)
        if not force and (now - self._last_report_s) < self.report_interval_s:
            return None
        if not self._finalized:
            return None

        win_recv = sum(r for _, r, _ in self._finalized)
        win_lost = sum(l for _, _, l in self._finalized)
        total = win_recv + win_lost
        inst = (win_lost / total) if total > 0 else 0.0
        self.inst_loss = inst

        beta = self.beta_up if inst > self.ewma_loss else self.beta_down
        self.ewma_loss = beta * inst + (1.0 - beta) * self.ewma_loss

        self._fb_seq += 1
        self._last_report_s = now
        self.history.append(
            {
                "t": now,
                "fb_seq": self._fb_seq,
                "win_recv": win_recv,
                "win_lost": win_lost,
                "inst_loss": inst,
                "ewma_loss": self.ewma_loss,
            }
        )
        return pack_feedback(
            fb_seq=self._fb_seq,
            win_recv=win_recv,
            win_lost=win_lost,
            inst_loss=inst,
            ewma_loss=self.ewma_loss,
        )


@dataclass
class OperatingPoint:
    quality: int
    group_size: int
    interleave: bool
    n_shards: int
    k_parity: int
    utility: float

    @property
    def total_pkts(self) -> int:
        return self.n_shards + self.k_parity


class JointSourceChannelController:
    """Sender-side constrained optimizer N(Q) + K <= max_budget with hysteresis."""

    def __init__(
        self,
        max_budget: int = 37,
        rd_profile: list[tuple[int, int, int, float]] | None = None,
        hysteresis_margin: float = 0.08,
        min_dwell_s: float = 1.5,
        upgrade_loss_guard: float = 0.004,
        enable_hysteresis: bool = True,
        payload_len: int = 1380,
    ):
        self.max_budget = int(max_budget)
        self.payload_len = int(payload_len)
        self.rd_profile = list(rd_profile or DEFAULT_RD_PROFILE)
        self.hysteresis_margin = float(hysteresis_margin)
        self.min_dwell_s = float(min_dwell_s)
        self.upgrade_loss_guard = float(upgrade_loss_guard)
        self.enable_hysteresis = bool(enable_hysteresis)

        # Live shard count estimates per Q (initialized from calibrated profile)
        self._live_n: dict[int, int] = {q: n for q, _, n, _ in self.rd_profile}
        self._psnr: dict[int, float] = {q: psnr for q, _, _, psnr in self.rd_profile}

        self.current = self.solve_best(0.0)
        self.last_switch_s = 0.0
        self.last_p_hat = 0.0
        self._upshift_pending_since: float | None = None
        self.switch_events: list[dict] = []

    def update_live_frame_size(self, quality: int, jpeg_bytes: int) -> None:
        """Keep shard estimate N(Q) aligned with real online JPEG encoder output."""
        n = max(1, (jpeg_bytes + self.payload_len - 1) // self.payload_len)
        self._live_n[int(quality)] = n

    def _utility(self, quality: int, group_size: int, p_hat: float) -> OperatingPoint | None:
        n = self._live_n[quality]
        k = parity_count(n, group_size)
        if n + k > self.max_budget:
            return None
        succ = xor_frame_success_prob(n, group_size, p_hat)
        util = self._psnr[quality] * succ
        return OperatingPoint(
            quality=quality,
            group_size=group_size,
            interleave=(group_size > 0 and p_hat >= 0.01),
            n_shards=n,
            k_parity=k,
            utility=util,
        )

    def solve_best(self, p_hat: float) -> OperatingPoint:
        """Exhaustively search all feasible (Q, G) satisfying N(Q) + K <= max_budget."""
        best: OperatingPoint | None = None
        for q, _, _, _ in self.rd_profile:
            for g in ALLOWED_G_CANDIDATES:
                cand = self._utility(q, g, p_hat)
                if cand is None:
                    continue
                if best is None or cand.utility > best.utility + 1e-9:
                    best = cand
        assert best is not None, "No feasible (Q, G) within budget"
        return best

    def on_feedback(self, p_hat: float, now: float | None = None) -> OperatingPoint:
        """Apply EWMA loss feedback and decide whether to switch (Q*, G*)."""
        now = time.perf_counter() if now is None else now
        p_hat = max(0.0, min(1.0, float(p_hat)))
        self.last_p_hat = p_hat

        cand = self.solve_best(p_hat)
        if (cand.quality, cand.group_size) == (self.current.quality, self.current.group_size):
            self._upshift_pending_since = None
            self.current = cand
            return self.current

        if not self.enable_hysteresis:
            self._upshift_pending_since = None
            self._commit(cand, p_hat, now, reason="immediate")
            return self.current

        cur_eval = self._utility(self.current.quality, self.current.group_size, p_hat)
        cur_util = cur_eval.utility if cur_eval is not None else -1.0

        # Downgrading protection (channel worsened -> lower Q or stronger FEC) is fast
        is_more_protective = (
            (cand.group_size > 0 and self.current.group_size == 0)
            or (cand.quality < self.current.quality)
            or (0 < cand.group_size < self.current.group_size)
        )

        if is_more_protective:
            self._upshift_pending_since = None
            if cand.utility > cur_util + 0.05:
                self._commit(cand, p_hat, now, reason="protect_downshift")
        else:
            # Upgrading quality / turning off FEC requires sustained favorable readings
            # for at least min_dwell_s AND utility gain > hysteresis_margin
            if cand.group_size == 0 and p_hat > self.upgrade_loss_guard:
                self._upshift_pending_since = None
                return self.current
            if cand.utility <= cur_util + self.hysteresis_margin:
                self._upshift_pending_since = None
                return self.current
            if self._upshift_pending_since is None:
                self._upshift_pending_since = now
                return self.current
            if (now - self._upshift_pending_since) >= self.min_dwell_s:
                self._upshift_pending_since = None
                self._commit(cand, p_hat, now, reason="recover_upshift")

        return self.current

    def _commit(self, cand: OperatingPoint, p_hat: float, now: float, reason: str) -> None:
        prev = self.current
        self.current = cand
        self.last_switch_s = now
        self.switch_events.append(
            {
                "t": now,
                "p_hat": p_hat,
                "from": (prev.quality, prev.group_size),
                "to": (cand.quality, cand.group_size),
                "n_plus_k": cand.total_pkts,
                "reason": reason,
            }
        )
