import unittest
import threading

import gtp
import telemetry


class GtpTelemetryBridgeTests(unittest.TestCase):
    def test_bridge_delivers_hr_only_after_gtp_roundtrip(self):
        seen = []
        bridge = telemetry.GtpTelemetryBridge(on_hr=seen.append)

        frame = bridge.emit_hr(108, now=1000.0)

        self.assertEqual(seen, [108])
        self.assertEqual(gtp.unpack(frame)["payload"], b"\x6c")
        self.assertEqual(bridge.stats.frames_received, 1)

    def test_dropped_frame_never_reaches_callback(self):
        seen = []
        bridge = telemetry.GtpTelemetryBridge(
            on_hr=seen.append, channel=lambda frame: None)

        bridge.emit_hr(90, now=1000.0)

        self.assertEqual(seen, [])
        self.assertEqual(bridge.stats.frames_dropped, 1)

    def test_corrupted_frame_is_counted_and_rejected(self):
        def corrupt(frame):
            damaged = bytearray(frame)
            damaged[gtp.HEADER.size] ^= 0x01
            return bytes(damaged)

        seen = []
        bridge = telemetry.GtpTelemetryBridge(
            on_hr=seen.append, channel=corrupt)

        bridge.emit_hr(90, now=1000.0)

        self.assertEqual(seen, [])
        self.assertEqual(bridge.stats.frames_rejected_crc, 1)

    def test_battery_uses_same_gtp_path(self):
        seen = []
        bridge = telemetry.GtpTelemetryBridge(on_batt=seen.append)

        frame = bridge.emit_batt(84, now=1000.0)

        self.assertEqual(seen, [84])
        self.assertEqual(gtp.unpack(frame)["type"], gtp.TYPE_BATT)


class TelemetrySourceTests(unittest.TestCase):
    def test_hr_trace_is_reproducible(self):
        first = telemetry.generate_hr_trace(20, seed=20260923)
        second = telemetry.generate_hr_trace(20, seed=20260923)

        self.assertEqual(first, second)
        self.assertEqual(len(first), 20)
        self.assertTrue(all(62 <= bpm <= 148 for bpm in first))

    def test_ble_measurement_uses_gtp_bridge(self):
        class RecordingBridge:
            def __init__(self):
                self.heart_rates = []

            def emit_hr(self, bpm, now=None):
                self.heart_rates.append(bpm)

        direct = []
        bridge = RecordingBridge()
        source = telemetry.BleHrSource(on_hr=direct.append, bridge=bridge)

        source._wrap_hr(source.on_hr)(None, bytearray([0, 101]))

        self.assertEqual(bridge.heart_rates, [101])
        self.assertEqual(direct, [])

    def test_ble_battery_uses_gtp_bridge(self):
        class RecordingBridge:
            def __init__(self):
                self.battery_levels = []

            def emit_batt(self, pct, now=None):
                self.battery_levels.append(pct)

        direct = []
        bridge = RecordingBridge()
        source = telemetry.BleHrSource(on_batt=direct.append, bridge=bridge)

        source._wrap_batt(source.on_batt)(None, bytearray([82]))

        self.assertEqual(bridge.battery_levels, [82])
        self.assertEqual(direct, [])

    def test_sim_source_is_seeded_and_uses_gtp_bridge(self):
        stop = threading.Event()

        class RecordingBridge:
            def __init__(self):
                self.heart_rates = []

            def emit_hr(self, bpm, now=None):
                self.heart_rates.append(bpm)
                stop.set()

            def emit_batt(self, pct, now=None):
                return None

        direct = []
        bridge = RecordingBridge()
        source = telemetry.SimSource(
            on_hr=direct.append,
            bridge=bridge,
            seed=20260923,
            sample_interval=0,
        )

        source._run(stop)

        expected = telemetry.generate_hr_trace(1, seed=20260923)[0]
        self.assertEqual(bridge.heart_rates, [expected])
        self.assertEqual(direct, [])


if __name__ == "__main__":
    unittest.main()
