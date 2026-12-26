"""
telemetry.py — v1.1 遥测源抽象层
================================
统一接口：start(stop_event) 后台运行；on_hr(bpm) / on_batt(pct) 回调驱动 HUD。
所有心率值都经过 GTP/1.0 真实编码 → 解码（协议链路全程参与，非伪造）。

SimSource     模拟 GT5：慢跑心率随机游走 + 增量节流（当前默认）
BleHrSource   标准 BLE 心率设备（0x180D/0x2A37 订阅 + 0x180F 电量）
              —— 心率带即插即用；GT5 需处于可被第三方连接的状态
"""

import asyncio
import random
import threading
import time
from dataclasses import dataclass

import gtp


def generate_hr_trace(count, seed, base=96.0):
    """生成可复现的慢跑心率序列。"""
    rng = random.Random(seed)
    bpm = float(base)
    trace = []
    for _ in range(count):
        bpm += rng.uniform(-2, 2) + (base - bpm) * 0.05
        bpm = max(62, min(148, bpm))
        trace.append(int(round(bpm)))
    return trace


@dataclass
class TelemetryStats:
    """端到端 GTP 遥测统计。"""

    frames_generated: int = 0
    frames_sent: int = 0
    frames_received: int = 0
    frames_dropped: int = 0
    frames_corrupted: int = 0
    frames_rejected_crc: int = 0
    bytes_sent: int = 0


class GtpTelemetryBridge:
    """所有遥测源进入 HUD 前必须经过的 GTP 编解码桥。"""

    def __init__(self, on_hr=None, on_batt=None, channel=None):
        self.on_hr = on_hr
        self.on_batt = on_batt
        self.channel = channel
        self.stats = TelemetryStats()
        self._seq = 0

    def emit_hr(self, bpm, now=None):
        self._seq = (self._seq + 1) & 0xF
        frame = gtp.encode_hr(bpm, seq=self._seq, ts=now)
        return self._deliver(frame, self.on_hr)

    def emit_batt(self, pct, now=None):
        self._seq = (self._seq + 1) & 0xF
        frame = gtp.encode_batt(pct, seq=self._seq, ts=now)
        return self._deliver(frame, self.on_batt)

    def _deliver(self, frame, callback):
        self.stats.frames_generated += 1
        self.stats.frames_sent += 1
        self.stats.bytes_sent += len(frame)
        received = self.channel(frame) if self.channel else frame
        if received is None:
            self.stats.frames_dropped += 1
            return frame
        try:
            decoded = gtp.unpack(received)
        except gtp.GTPError as exc:
            if "CRC" in str(exc):
                self.stats.frames_rejected_crc += 1
            return frame
        self.stats.frames_received += 1
        if callback:
            callback(decoded["payload"][0])
        return frame


class SimSource:
    """模拟 GT5：慢跑心率随机游走 + 向基准回归，经 GTP 真实编码/解码。"""

    name = "SIM(GT5 模拟)"

    def __init__(self, on_hr=None, on_batt=None,
                 min_delta=2, max_interval=5.0, base=96.0,
                 seed=20260923, bridge=None, sample_interval=1.0):
        self.on_hr = on_hr
        self.on_batt = on_batt
        self.bridge = bridge or GtpTelemetryBridge(on_hr, on_batt)
        self.throttle = gtp.DeltaThrottle(min_delta, max_interval)
        self.batt_th = gtp.DeltaThrottle(1, 25)
        self.base = base
        self.seed = seed
        self.sample_interval = sample_interval
        self._rng = random.Random(seed)
        self.bpm = 0
        self.batt = 84
        self.frames = 0
        self.crc = 0
        self.skipped = 0

    def start(self, stop):
        t = threading.Thread(target=self._run, args=(stop,), daemon=True)
        t.start()
        return t

    def _run(self, stop):
        bpm = float(self.base)
        t = 0
        while not stop.is_set():
            t = int(t + 1)
            # 平稳随机跳动：小步游走 + 向基准回归
            bpm += self._rng.uniform(-2, 2) + (self.base - bpm) * 0.05
            bpm = max(62, min(148, bpm))
            shown = int(round(bpm))
            if self.throttle.should_send(shown):
                self.bridge.emit_hr(shown)
                self.bpm = shown
                self.frames = self.bridge.stats.frames_received \
                    if hasattr(self.bridge, "stats") else self.frames + 1
                self.crc = self.bridge.stats.frames_rejected_crc \
                    if hasattr(self.bridge, "stats") else self.crc
            else:
                self.skipped += 1
                self.bpm = shown
            if t % 20 == 0:
                self.batt = max(5, self.batt - 1)
            if self.batt_th.should_send(self.batt, time.time()):
                self.bridge.emit_batt(self.batt)
            if self.sample_interval:
                time.sleep(self.sample_interval)


class BleHrSource:
    """标准 BLE 心率源：扫描 → 连接 → 订阅 0x2A37 Notify + 0x180F 电量。"""

    name = "BLE(0x180D)"
    HR_UUID = "00002a37-0000-1000-8000-00805f9b34fb"
    BATT_UUID = "00002a19-0000-1000-8000-00805f9b34fb"

    def __init__(self, on_hr=None, on_batt=None, address=None,
                 name_keywords=("gt5", "gt 5", "huawei", "watch", "hr",
                                "polar", "magene"),
                 scan_timeout=8.0, reconnect_delay=5.0, bridge=None):
        self.on_hr = on_hr
        self.on_batt = on_batt
        self.bridge = bridge or GtpTelemetryBridge(on_hr, on_batt)
        self.address = address          # 指定地址则跳过按名匹配
        self.name_keywords = tuple(k.lower() for k in name_keywords)
        self.scan_timeout = scan_timeout
        self.reconnect_delay = reconnect_delay
        self.connected = False

    # ---- 内部：回调包装 ----
    def _wrap_hr(self, cb):
        def handler(_char, data: bytearray):
            flags = data[0]
            bpm = (int.from_bytes(data[1:3], "little")
                   if flags & 0x01 else data[1])
            self.bridge.emit_hr(bpm)
        return handler

    def _wrap_batt(self, cb):
        def handler(_char, data: bytearray):
            self.bridge.emit_batt(data[0])
        return handler

    def _match(self, name):
        n = (name or "").lower()
        return any(k in n for k in self.name_keywords)

    async def _scan_target(self):
        devices = await BleakScanner.discover(timeout=self.scan_timeout)
        # 1) 指定地址优先  2) 名称关键词匹配
        for d in devices:
            if self.address and d.address.upper() == self.address.upper():
                return d
        for d in devices:
            if self._match(d.name):
                return d
        return None

    def start(self, stop):
        t = threading.Thread(target=self._run, args=(stop,), daemon=True)
        t.start()
        return t

    def _run(self, stop):
        try:
            import asyncio
            from bleak import BleakScanner, BleakClient
        except ImportError:
            print("[BleHrSource] 未安装 bleak：pip install bleak")
            return
        asyncio.set_event_loop(asyncio.new_event_loop())
        loop = asyncio.get_event_loop()
        while not stop.is_set():
            try:
                loop.run_until_complete(
                    self._session_async(BleakScanner, BleakClient, stop))
            except Exception as e:
                print("[BleHrSource] 会话异常:", e)
            if not stop.is_set():
                print("[BleHrSource] %.0f 秒后重扫 ..." % self.reconnect_delay)
                time.sleep(self.reconnect_delay)

    async def _session_async(self, scanner_cls, client_cls, stop):
        target = None
        if self.address:
            target = self.address
        else:
            devices = await scanner_cls.discover(timeout=self.scan_timeout)
            for d in devices:
                if self._match(d.name):
                    target = d.address
                    break
        if not target:
            print("[BleHrSource] 未发现目标设备")
            await asyncio.sleep(self.reconnect_delay)
            return
        print("[BleHrSource] 连接", target)
        async with client_cls(target, timeout=15) as client:
            self.connected = True
            await client.start_notify(self.HR_UUID,
                                      self._wrap_hr(self.on_hr))
            try:
                await client.start_notify(self.BATT_UUID,
                                          self._wrap_batt(self.on_batt))
            except Exception:
                pass
            while client.is_connected and not stop.is_set():
                await asyncio.sleep(1)
            self.connected = False
