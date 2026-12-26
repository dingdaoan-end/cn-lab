"""
security.py — 成员 6：传输层轻量级流加密（ChaCha20-Poly1305 / XOR-CTR）与 HUD 隐私脱敏

设计要点：
1. 默认推荐工业级 AEAD 算法 ChaCha20-Poly1305（cryptography 库实现）：
   - 报头格式 `!2sBB12s`（16 B）：magic=b"SE"、alg(1 B)、key_id(1 B)、nonce(12 B)
   - Poly1305 认证标签：16 B
   - 总开销：精确 32 B/包，防窃听、防篡改、防重放（单调计数器 nonce）
2. 提供轻量级 XOR-CTR 流加密作为对比基准：
   - 同样使用 `!2sBB12s`（16 B）随机/递增 nonce 报头，通过 SHA-256 CTR 派生密钥流
   - 无认证标签，总开销精确 16 B/包
3. 自动 MTU 预算适配：
   - 外层 UDP 载荷上限维持 1400 B（零 IPv4 分片），内层明文上限自动缩减为
     `1400 - cipher.overhead`（ChaCha20-Poly1305 为 1368 B，L=1348 B）。
4. HUD 敏感信息脱敏开关：
   - 心率脱敏：将精确 BPM 区间化为状态等级（NORMAL / ELEVATED / HIGH ALERT）
   - 画面脱敏：可选对人物/敏感区域执行高斯模糊与设备身份打码
"""

from __future__ import annotations

import hashlib
import os
import struct
import threading

from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

MAGIC_SE = b"SE"
SE_HEADER = struct.Struct("!2sBB12s")  # magic(2), alg(1), key_id(1), nonce(12) = 16 B
SE_HEADER_SIZE = SE_HEADER.size

ALG_NONE = 0
ALG_CHACHA20_POLY1305 = 1
ALG_XOR_CTR = 2

ALG_NAMES = {
    ALG_NONE: "none",
    ALG_CHACHA20_POLY1305: "chacha20",
    ALG_XOR_CTR: "xor",
}
NAME_TO_ALG = {v: k for k, v in ALG_NAMES.items()}

POLY1305_TAG_SIZE = 16


def derive_key(psk: str | bytes, salt: bytes = b"aiglass-v2-transport-key") -> bytes:
    """Derive a 32-byte symmetric key from a pre-shared key string/bytes."""
    raw = psk.encode("utf-8") if isinstance(psk, str) else bytes(psk)
    return hashlib.sha256(salt + raw).digest()


def _xor_ctr_keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    """Generate a pseudorandom keystream via SHA-256 counter mode."""
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(key + nonce + struct.pack("!I", counter)).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def _xor_bytes(a: bytes, b: bytes) -> bytes:
    n = len(a)
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(n, "big") if n else b""


class PacketCipher:
    """Transport packet cipher supporting none / ChaCha20-Poly1305 / XOR-CTR with anti-replay."""

    def __init__(
        self,
        mode: str = "none",
        psk: str | bytes = "aiglass-demo-psk",
        key_id: int = 1,
        replay_window: int = 4096,
    ):
        mode_l = (mode or "none").lower()
        if mode_l not in NAME_TO_ALG:
            raise ValueError(f"Unsupported cipher mode: {mode}")
        self.mode = mode_l
        self.alg = NAME_TO_ALG[mode_l]
        self.key_id = int(key_id) & 0xFF
        self.replay_window = int(replay_window)
        self.key = derive_key(psk)
        self._aead = ChaCha20Poly1305(self.key) if self.alg == ALG_CHACHA20_POLY1305 else None
        self._nonce_prefix = os.urandom(4)
        self._counter = 0
        self._lock = threading.Lock()
        # Anti-replay state per 4-byte sender nonce prefix: prefix -> [max_ctr, bitmap]
        self._replay_state: dict[bytes, list[int]] = {}

        # Stats
        self.encrypted_pkts = 0
        self.decrypted_pkts = 0
        self.auth_failures = 0
        self.replay_rejects = 0

    @property
    def enabled(self) -> bool:
        return self.alg != ALG_NONE

    @property
    def overhead(self) -> int:
        if self.alg == ALG_CHACHA20_POLY1305:
            return SE_HEADER_SIZE + POLY1305_TAG_SIZE  # 32 B
        if self.alg == ALG_XOR_CTR:
            return SE_HEADER_SIZE  # 16 B
        return 0

    def inner_max_datagram(self, outer_max_datagram: int = 1400) -> int:
        """Maximum plaintext datagram size so encrypted UDP payload <= outer_max_datagram."""
        return outer_max_datagram - self.overhead

    def _next_nonce(self) -> bytes:
        with self._lock:
            self._counter += 1
            ctr = self._counter
        return self._nonce_prefix + struct.pack("!Q", ctr)

    def _check_and_record_replay(self, nonce: bytes) -> bool:
        """Sliding anti-replay window (RFC 6479 style). Returns True if fresh, False on replay."""
        if self.replay_window <= 0:
            return True
        prefix = nonce[:4]
        ctr = struct.unpack("!Q", nonce[4:12])[0]
        with self._lock:
            st = self._replay_state.get(prefix)
            if st is None:
                self._replay_state[prefix] = [ctr, 1]
                return True
            max_ctr, bitmap = st
            if ctr > max_ctr:
                shift = ctr - max_ctr
                if shift >= self.replay_window:
                    bitmap = 1
                else:
                    bitmap = ((bitmap << shift) | 1) & ((1 << self.replay_window) - 1)
                st[0] = ctr
                st[1] = bitmap
                return True
            diff = max_ctr - ctr
            if diff >= self.replay_window:
                return False
            mask = 1 << diff
            if bitmap & mask:
                return False
            st[1] = bitmap | mask
            return True

    def encrypt(self, plaintext: bytes) -> bytes:
        if self.alg == ALG_NONE:
            return plaintext
        nonce = self._next_nonce()
        hdr = SE_HEADER.pack(MAGIC_SE, self.alg, self.key_id, nonce)
        if self.alg == ALG_CHACHA20_POLY1305:
            ct = self._aead.encrypt(nonce, plaintext, hdr)
        else:
            ks = _xor_ctr_keystream(self.key, nonce, len(plaintext))
            ct = _xor_bytes(plaintext, ks)
        self.encrypted_pkts += 1
        return hdr + ct

    def decrypt(self, datagram: bytes) -> bytes | None:
        if len(datagram) < SE_HEADER_SIZE or datagram[:2] != MAGIC_SE:
            # Allow plaintext passthrough only when cipher is disabled.
            return datagram if self.alg == ALG_NONE else None
        magic, alg, key_id, nonce = SE_HEADER.unpack(datagram[:SE_HEADER_SIZE])
        if magic != MAGIC_SE or alg != self.alg or key_id != self.key_id:
            self.auth_failures += 1
            return None
        hdr = datagram[:SE_HEADER_SIZE]
        body = datagram[SE_HEADER_SIZE:]
        if alg == ALG_CHACHA20_POLY1305:
            if len(body) < POLY1305_TAG_SIZE:
                self.auth_failures += 1
                return None
            try:
                pt = self._aead.decrypt(nonce, body, hdr)
            except Exception:
                self.auth_failures += 1
                return None
            if not self._check_and_record_replay(nonce):
                self.replay_rejects += 1
                self.auth_failures += 1
                return None
            self.decrypted_pkts += 1
            return pt
        if alg == ALG_XOR_CTR:
            if not self._check_and_record_replay(nonce):
                self.replay_rejects += 1
                self.auth_failures += 1
                return None
            ks = _xor_ctr_keystream(self.key, nonce, len(body))
            pt = _xor_bytes(body, ks)
            self.decrypted_pkts += 1
            return pt
        return None


class HudPrivacyMask:
    """Privacy masking for wearable physiological HUD and first-person frames."""

    def __init__(self, enabled: bool = False, blur_kernel: int = 31):
        self.enabled = bool(enabled)
        self.blur_kernel = blur_kernel if blur_kernel % 2 == 1 else blur_kernel + 1

    def format_hr(self, bpm: int | None) -> str:
        if bpm is None:
            return "HR: --"
        if not self.enabled:
            return f"HR: {bpm} bpm"
        if bpm >= 130:
            return "HR: [MASKED: HIGH-ALERT]"
        if bpm >= 100:
            return "HR: [MASKED: ELEVATED]"
        return "HR: [MASKED: NORMAL]"

    def format_room(self, room: str, name: str) -> str:
        if not self.enabled:
            return f"room={room} user={name}"
        digest = hashlib.sha256(f"{room}:{name}".encode("utf-8")).hexdigest()[:6]
        return f"room=*** user=anon-{digest}"

    def mask_frame(self, img):
        """Optionally apply ROI Gaussian blur over central privacy zone (e.g. faces/badges)."""
        if not self.enabled or img is None:
            return img
        import cv2

        out = img.copy()
        h, w = out.shape[:2]
        # Blur top-right badge strip and central face-band ROI (deterministic, no external cascade needed)
        y1, y2 = int(h * 0.25), int(h * 0.65)
        x1, x2 = int(w * 0.30), int(w * 0.70)
        roi = out[y1:y2, x1:x2]
        out[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (self.blur_kernel, self.blur_kernel), 0)
        cv2.rectangle(out, (x1, y1), (x2, y2), (0, 200, 255), 1)
        cv2.putText(
            out,
            "PRIVACY MASK ON",
            (x1 + 6, max(18, y1 - 6)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (0, 200, 255),
            1,
        )
        return out
