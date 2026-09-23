import unittest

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


if __name__ == "__main__":
    unittest.main()
