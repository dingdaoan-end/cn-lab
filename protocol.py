"""
protocol.py — UDP 视频帧分片协议（与课程实践完全一致，独立副本便于项目自包含）

旧头部 20 字节大端: magic(2) frame_id(4) total(2) seq(2) payload_len(2) ts_ms(8)
格式 "!2sIHHHQ"，magic = b"VR"。

成员 4 扩展：分组 XOR-FEC 校验包使用另一套仍为 20 字节的 XF 头
"!2sIHHHHIH"，magic = b"XF"。源数据片继续使用 VR 头，因此旧接收端在
无丢包时仍可重组；新接收端按 magic 区分两种头。

XF 校验头字段（网络序，共 20 B）:
    magic        2s   b"XF"
    frame_id     I    与同源 VR 片相同
    total        H    本帧源片数 N
    group_first  H    本组第一片源序号
    group_len    H    本组实际数据片数 gm（末组可小于 G）
    payload_len  H    校验载荷长度，固定为编码时的 L
    frame_bytes  I    原始 JPEG 字节数，用于按长度裁剪
    group_size   H    配置的 G（每组最多数据片数，不含校验片）

G 的定义：每组最多 G 个源数据片，另加 1 个 XOR 校验片。末组按实际片数
编码，不插入空片。短尾片在 XOR 前右侧补零到 L，恢复后再按 frame_bytes
裁剪。

帧内交织（默认关闭）按组 round-robin：先依次发送各组的第 0 片，再发送
各组的第 1 片，……，最后发送各组的校验片。接收端按序号重组，不依赖发送
顺序，因此交织对接收端透明。
"""

import struct
import time

MAGIC = b"VR"
MAGIC_XF = b"XF"
MAGIC_GT = b"GT"
MAGIC_FB = b"FB"
MAGIC_SE = b"SE"

HEADER = struct.Struct("!2sIHHHQ")
HEADER_SIZE = HEADER.size  # 20
XF_HEADER = struct.Struct("!2sIHHHHIH")
XF_HEADER_SIZE = XF_HEADER.size  # 20
# 成员 3：高优遥测/控制包 20 B 头（magic, seq, flags, payload_len, send_ts_us, bpm）
# 配合 44 B 载荷（含 11 B GTP/1.0 帧）构成精确 64 B UDP 载荷（线上 92 B IPv4/UDP）
GT_HEADER = struct.Struct("!2sIHHQH")
GT_HEADER_SIZE = GT_HEADER.size  # 20
GT_DEFAULT_UDP_BYTES = 64

MAX_DATAGRAM = 60000
MAX_PAYLOAD = MAX_DATAGRAM - HEADER_SIZE

# 课程基线：UDP 载荷上限使 IPv4 报文不超过 1500 B MTU 的常用取值。
FEC_MAX_DATAGRAM = 1400
FEC_PAYLOAD_LEN = FEC_MAX_DATAGRAM - HEADER_SIZE  # 1380
ALLOWED_GROUP_SIZES = (4, 6, 8)
DEFAULT_FRAME_TIMEOUT = 0.5


def make_header(frame_id, total, seq, payload_len, ts_ms):
    return HEADER.pack(MAGIC, frame_id, total, seq, payload_len, ts_ms)


def parse_header(datagram):
    if len(datagram) < HEADER_SIZE:
        return None
    magic, frame_id, total, seq, payload_len, ts_ms = HEADER.unpack(
        datagram[:HEADER_SIZE])
    if magic != MAGIC or total == 0 or seq >= total:
        return None
    if payload_len > len(datagram) - HEADER_SIZE:
        return None
    return frame_id, total, seq, payload_len, ts_ms


def fragment(frame_id, frame_bytes, ts_ms, max_datagram=MAX_DATAGRAM):
    max_payload = max_datagram - HEADER_SIZE
    total = (len(frame_bytes) + max_payload - 1) // max_payload
    for seq in range(total):
        start = seq * max_payload
        chunk = frame_bytes[start:start + max_payload]
        yield make_header(frame_id, total, seq, len(chunk), ts_ms) + chunk


def defragment(datagram):
    parsed = parse_header(datagram)
    if parsed is None:
        return None
    frame_id, total, seq, payload_len, ts_ms = parsed
    payload = datagram[HEADER_SIZE:HEADER_SIZE + payload_len]
    return frame_id, total, seq, payload_len, ts_ms, payload


def make_gt_packet(seq, bpm=80, flags=0, gtp_payload=b"", send_ts_us=None,
                   pad_to=GT_DEFAULT_UDP_BYTES):
    """Pack a high-priority telemetry/control UDP datagram (default 64 B UDP)."""
    ts_us = int(time.perf_counter() * 1_000_000) if send_ts_us is None else int(send_ts_us)
    body = bytes(gtp_payload)
    min_body = max(len(body), max(0, pad_to - GT_HEADER_SIZE))
    padded = body.ljust(min_body, b"\x00")
    hdr = GT_HEADER.pack(
        MAGIC_GT,
        int(seq) & 0xFFFFFFFF,
        int(flags) & 0xFFFF,
        len(body),
        ts_us & 0xFFFFFFFFFFFFFFFF,
        int(bpm) & 0xFFFF,
    )
    return hdr + padded


def parse_gt_packet(datagram):
    """Parse a GT telemetry/control datagram."""
    if len(datagram) < GT_HEADER_SIZE:
        return None
    magic, seq, flags, payload_len, send_ts_us, bpm = GT_HEADER.unpack(
        datagram[:GT_HEADER_SIZE])
    if magic != MAGIC_GT or payload_len > len(datagram) - GT_HEADER_SIZE:
        return None
    return {
        "seq": seq,
        "flags": flags,
        "payload_len": payload_len,
        "send_ts_us": send_ts_us,
        "bpm": bpm,
        "payload": datagram[GT_HEADER_SIZE:GT_HEADER_SIZE + payload_len],
    }


def header_kind(datagram):
    """Return 'vr', 'xf', 'gt', 'fb', 'se', or None."""
    if len(datagram) < 16:
        return None
    magic = datagram[:2]
    if magic == MAGIC_SE:
        return "se"
    if len(datagram) < HEADER_SIZE:
        return None
    if magic == MAGIC:
        return "vr"
    if magic == MAGIC_XF:
        return "xf"
    if magic == MAGIC_GT:
        return "gt"
    if magic == MAGIC_FB:
        return "fb"
    return None


def make_xf_header(frame_id, total, group_first, group_len, payload_len,
                   frame_bytes, group_size):
    return XF_HEADER.pack(MAGIC_XF, frame_id, total, group_first, group_len,
                          payload_len, frame_bytes, group_size)


def parse_xf_header(datagram):
    if len(datagram) < XF_HEADER_SIZE:
        return None
    (magic, frame_id, total, group_first, group_len, payload_len,
     frame_bytes, group_size) = XF_HEADER.unpack(datagram[:XF_HEADER_SIZE])
    if magic != MAGIC_XF or total == 0 or frame_bytes == 0:
        return None
    if group_size not in ALLOWED_GROUP_SIZES:
        return None
    if group_len == 0 or group_len > group_size:
        return None
    if group_first >= total or group_first % group_size != 0:
        return None
    if group_len != min(group_size, total - group_first):
        return None
    if payload_len == 0 or payload_len > len(datagram) - XF_HEADER_SIZE:
        return None
    return {
        "frame_id": frame_id,
        "total": total,
        "group_first": group_first,
        "group_len": group_len,
        "payload_len": payload_len,
        "frame_bytes": frame_bytes,
        "group_size": group_size,
    }


def xor_blocks(blocks, length):
    """Bitwise XOR of equal-length blocks; shorter inputs are right-padded with zeros."""
    acc = 0
    for block in blocks:
        if len(block) > length:
            raise ValueError("XOR block longer than L")
        acc ^= int.from_bytes(block.ljust(length, b"\x00"), "big")
    return acc.to_bytes(length, "big")


def group_plan(total, group_size):
    """Yield (group_index, first_seq, gm) for each XOR group."""
    if group_size not in ALLOWED_GROUP_SIZES:
        raise ValueError("group_size must be 4, 6 or 8")
    index = 0
    for first in range(0, total, group_size):
        yield index, first, min(group_size, total - first)
        index += 1


def interleave_frame_packets(source_datagrams, parity_datagrams, group_size):
    """Intra-frame round-robin across XOR groups.

    Each group is laid out as [data_0 .. data_{gm-1}, parity]. The sender
    emits column i of every group before column i+1. Depth equals the number
    of groups, which is 5 / 7 / 10 for N=37 and G=8 / 6 / 4.
    """
    total = len(source_datagrams)
    groups = []
    for index, first, gm in group_plan(total, group_size):
        group = list(source_datagrams[first:first + gm])
        group.append(parity_datagrams[index])
        groups.append(group)
    ordered = []
    depth = max(len(group) for group in groups)
    for slot in range(depth):
        for group in groups:
            if slot < len(group):
                ordered.append(group[slot])
    return ordered


def encode_frame(frame_id, frame_bytes, ts_ms, group_size=0, interleave=False,
                 max_datagram=None):
    """Build one frame of UDP datagrams.

    group_size=0 keeps the legacy VR-only path and the historical default
    max_datagram=60000. group_size in {4,6,8} switches to the 1400 B FEC
    datagram (L=1380) unless max_datagram is given, appends XF parity
    packets, and optionally interleaves send order.
    """
    if not frame_bytes:
        raise ValueError("empty frame")
    if group_size in (0, None):
        datagram_limit = MAX_DATAGRAM if max_datagram is None else max_datagram
        return list(fragment(frame_id, frame_bytes, ts_ms, datagram_limit))
    if group_size not in ALLOWED_GROUP_SIZES:
        raise ValueError("group_size must be 0, 4, 6 or 8")
    datagram_limit = FEC_MAX_DATAGRAM if max_datagram is None else max_datagram
    payload_len = datagram_limit - HEADER_SIZE
    source = list(fragment(frame_id, frame_bytes, ts_ms, datagram_limit))
    payloads = [defragment(d)[5] for d in source]
    total = len(source)
    parity = []
    for _, first, gm in group_plan(total, group_size):
        block = xor_blocks(payloads[first:first + gm], payload_len)
        header = make_xf_header(frame_id, total, first, gm, payload_len,
                                len(frame_bytes), group_size)
        parity.append(header + block)
    if interleave:
        return interleave_frame_packets(source, parity, group_size)
    return source + parity


from collections import deque as _deque


class FrameAssembler:
    """Reassemble VR source shards and XF parity, recover one erasure per group."""

    def __init__(self, timeout=DEFAULT_FRAME_TIMEOUT, completed_history=256):
        self.timeout = timeout
        self.frames = {}
        self._recent_done = _deque(maxlen=completed_history)
        self._recent_done_set = set()
        self.completed = 0
        self.timed_out = 0
        self.groups_seen = 0
        self.groups_multi_erasure = 0
        self.recovered_shards = 0

    def _mark_done(self, frame_id):
        if frame_id in self._recent_done_set:
            return
        if len(self._recent_done) == self._recent_done.maxlen:
            old = self._recent_done.popleft()
            self._recent_done_set.discard(old)
        self._recent_done.append(frame_id)
        self._recent_done_set.add(frame_id)

    def push(self, datagram, now=None):
        """Ingest one datagram. Return (frame_id, jpeg_bytes, ts_ms) or None."""
        now = time.time() if now is None else now
        kind = header_kind(datagram)
        if kind == "vr":
            parsed = defragment(datagram)
            if parsed is None:
                return None
            frame_id, total, seq, payload_len, ts_ms, payload = parsed
            if frame_id in self._recent_done_set:
                return None
            entry = self._entry(frame_id, now)
            if entry["total"] is None:
                entry["total"] = total
            elif entry["total"] != total:
                return None
            if seq < total - 1:
                if entry["payload_len"] is None:
                    entry["payload_len"] = payload_len
                elif payload_len != entry["payload_len"]:
                    return None
            else:
                if entry["payload_len"] is not None and payload_len > entry["payload_len"]:
                    return None
            entry["ts_ms"] = ts_ms
            entry["shards"][seq] = payload
            if seq == total - 1 and entry["payload_len"] is not None:
                inferred = (total - 1) * entry["payload_len"] + payload_len
                if entry["frame_bytes"] is None:
                    entry["frame_bytes"] = inferred
            return self._try_finish(frame_id)
        if kind == "xf":
            parsed = parse_xf_header(datagram)
            if parsed is None:
                return None
            payload = datagram[XF_HEADER_SIZE:XF_HEADER_SIZE + parsed["payload_len"]]
            frame_id = parsed["frame_id"]
            if frame_id in self._recent_done_set:
                return None
            entry = self._entry(frame_id, now)
            if entry["total"] is None:
                entry["total"] = parsed["total"]
            elif entry["total"] != parsed["total"]:
                return None
            if entry["group_size"] is None:
                entry["group_size"] = parsed["group_size"]
            elif entry["group_size"] != parsed["group_size"]:
                return None
            if entry["payload_len"] is None:
                entry["payload_len"] = parsed["payload_len"]
            elif entry["payload_len"] != parsed["payload_len"]:
                return None
            if entry["frame_bytes"] is None:
                entry["frame_bytes"] = parsed["frame_bytes"]
            elif entry["frame_bytes"] != parsed["frame_bytes"]:
                return None
            key = parsed["group_first"]
            entry["parity"][key] = {
                "gm": parsed["group_len"],
                "block": payload,
            }
            return self._try_finish(frame_id)
        return None

    def expire(self, now=None):
        """Drop timed-out incomplete frames. Return a list of timeout reports."""
        now = time.time() if now is None else now
        reports = []
        expired = [fid for fid, entry in self.frames.items()
                   if now - entry["first"] > self.timeout]
        for fid in expired:
            entry = self.frames.pop(fid)
            self._recover(entry)
            report = self._group_report(entry)
            reports.append(report)
            self.timed_out += 1
            self.groups_seen += report["groups"]
            self.groups_multi_erasure += report["multi_erasure_groups"]
        return reports

    def stats(self):
        ratio = (self.groups_multi_erasure / self.groups_seen
                 if self.groups_seen else 0.0)
        return {
            "completed": self.completed,
            "timed_out": self.timed_out,
            "groups_seen": self.groups_seen,
            "groups_multi_erasure": self.groups_multi_erasure,
            "multi_erasure_ratio": ratio,
            "recovered_shards": self.recovered_shards,
        }

    def _entry(self, frame_id, now):
        entry = self.frames.get(frame_id)
        if entry is None:
            entry = {
                "total": None,
                "shards": {},
                "parity": {},
                "ts_ms": 0,
                "first": now,
                "payload_len": None,
                "frame_bytes": None,
                "group_size": None,
            }
            self.frames[frame_id] = entry
        return entry

    def _try_finish(self, frame_id):
        entry = self.frames.get(frame_id)
        if entry is None or entry["total"] is None:
            return None
        self._recover(entry)
        total = entry["total"]
        if any(seq not in entry["shards"] for seq in range(total)):
            return None
        jpeg = self._assemble_bytes(entry)
        if jpeg is None:
            return None
        report = self._group_report(entry)
        self.groups_seen += report["groups"]
        self.groups_multi_erasure += report["multi_erasure_groups"]
        self.completed += 1
        ts_ms = entry["ts_ms"]
        del self.frames[frame_id]
        self._mark_done(frame_id)
        return frame_id, jpeg, ts_ms

    def _recover(self, entry):
        total = entry["total"]
        payload_len = entry["payload_len"]
        frame_bytes = entry["frame_bytes"]
        if total is None or payload_len is None:
            return
        for first, meta in list(entry["parity"].items()):
            gm = meta["gm"]
            missing = [seq for seq in range(first, first + gm)
                       if seq not in entry["shards"]]
            if len(missing) != 1:
                continue
            present = [entry["shards"][seq]
                       for seq in range(first, first + gm)
                       if seq in entry["shards"]]
            # Guard against adversarial oversized shards before XOR
            if len(meta["block"]) > payload_len or any(len(b) > payload_len for b in present):
                continue
            recovered = xor_blocks(present + [meta["block"]], payload_len)
            seq = missing[0]
            if seq < total - 1:
                entry["shards"][seq] = recovered[:payload_len]
            else:
                if frame_bytes is None:
                    continue
                last_len = frame_bytes - (total - 1) * payload_len
                if last_len <= 0 or last_len > payload_len:
                    continue
                entry["shards"][seq] = recovered[:last_len]
            self.recovered_shards += 1

    def _assemble_bytes(self, entry):
        total = entry["total"]
        payload_len = entry["payload_len"]
        parts = []
        for seq in range(total):
            chunk = entry["shards"][seq]
            if seq < total - 1:
                if payload_len is not None and len(chunk) != payload_len:
                    return None
            parts.append(chunk)
        raw = b"".join(parts)
        frame_bytes = entry["frame_bytes"]
        if frame_bytes is None:
            return raw
        if len(raw) < frame_bytes:
            return None
        return raw[:frame_bytes]

    def _group_report(self, entry):
        total = entry["total"] or 0
        group_size = entry["group_size"]
        if not group_size or total == 0:
            missing = total - len(entry["shards"]) if total else 0
            return {
                "groups": 0,
                "multi_erasure_groups": 0,
                "missing_source": missing,
            }
        groups = 0
        multi = 0
        for _, first, gm in group_plan(total, group_size):
            groups += 1
            missing = sum(1 for seq in range(first, first + gm)
                          if seq not in entry["shards"])
            parity_missing = 0 if first in entry["parity"] else 1
            if missing + parity_missing >= 2:
                multi += 1
        return {
            "groups": groups,
            "multi_erasure_groups": multi,
            "missing_source": total - len(entry["shards"]),
        }
