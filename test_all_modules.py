"""
test_all_modules.py — 全模块单元测试（覆盖成员 1~6 核心协议、调度、自适应、加密与容错）
"""

from __future__ import annotations

import json
import socket
import threading
import time
import unittest

import numpy as np

import adaptive
import brain_api
import pacer
import protocol
import qos
import relay_server
import security


class TestProtocolExtensions(unittest.TestCase):
    def test_gt_packet_roundtrip_and_64b_wire_budget(self):
        pkt = protocol.make_gt_packet(seq=42, bpm=128, flags=0x2, gtp_payload=b"gtp11bytes!")
        self.assertEqual(len(pkt), 64)
        self.assertEqual(protocol.header_kind(pkt), "gt")
        parsed = protocol.parse_gt_packet(pkt)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["seq"], 42)
        self.assertEqual(parsed["bpm"], 128)
        self.assertEqual(parsed["flags"], 0x2)
        self.assertEqual(parsed["payload"], b"gtp11bytes!")

    def test_fb_packet_roundtrip(self):
        pkt = adaptive.pack_feedback(7, 350, 12, 0.033, 0.028, flags=1)
        self.assertEqual(len(pkt), 20)
        self.assertEqual(protocol.header_kind(pkt), "fb")
        parsed = adaptive.unpack_feedback(pkt)
        self.assertEqual(parsed["fb_seq"], 7)
        self.assertEqual(parsed["win_recv"], 350)
        self.assertEqual(parsed["win_lost"], 12)
        self.assertAlmostEqual(parsed["inst_loss"], 0.033, places=4)
        self.assertAlmostEqual(parsed["ewma_loss"], 0.028, places=4)


class TestPacer(unittest.TestCase):
    def test_pacer_spreads_packets_and_matches_theory(self):
        s_tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s_rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s_rx.bind(("127.0.0.1", 0))
        port = s_rx.getsockname()[1]

        dgrams = [b"x" * 100 for _ in range(10)]
        pc = pacer.PacketPacer(alpha=0.8, fps=20.0, record_stats=True)
        meta = pc.send_frame(s_tx, dgrams, ("127.0.0.1", port))
        # Expected span = (10-1) * (0.8 * 50 ms / 10) = 36 ms
        self.assertGreater(meta["span_ms"], 30.0)
        self.assertLess(meta["span_ms"], 48.0)

        # Verify exact discrete video backlog recursion against Round 2 numbers
        wire_sizes = [1428] * 36 + [368]
        self.assertAlmostEqual(
            pacer.theoretical_video_peak_kb(wire_sizes, 10_000_000, 0.0), 51.776, places=3
        )
        self.assertAlmostEqual(
            pacer.theoretical_video_peak_kb(wire_sizes, 10_000_000, 0.85), 1.428, places=3
        )
        s_tx.close()
        s_rx.close()


class TestQoSScheduler(unittest.TestCase):
    def test_strict_priority_preempts_queued_video_but_not_active(self):
        sent = []

        def on_send(data, dest, pkt):
            sent.append((pkt.priority, pkt.tag))

        sched = qos.LinkQueueScheduler(
            rate_bps=10_000_000.0, limit=30, mode="strict_priority", send_fn=on_send
        )
        sched.start()
        # Burst 12 video packets, then immediately inject a high-priority GT packet
        for i in range(12):
            sched.enqueue(b"VR" + b"\x00" * 1398, ("127.0.0.1", 1), priority=1, tag=f"v{i}")
        time.sleep(0.0005)
        sched.enqueue(protocol.make_gt_packet(1, 130), ("127.0.0.1", 1), priority=0, tag="hi")
        sched.stop(drain_timeout=1.0)
        st = sched.stats()
        self.assertEqual(st["forwarded_high"], 1)
        self.assertEqual(st["forwarded_low"], 12)
        # High priority packet must leave right after at most 1-2 active video shards
        hi_pos = [t for _, t in sent].index("hi")
        self.assertLessEqual(hi_pos, 2)
        self.assertLess(st["high_delay"]["max_ms"], 3.0)


class TestAdaptiveController(unittest.TestCase):
    def test_budget_constraint_and_hysteresis(self):
        ctrl = adaptive.JointSourceChannelController(max_budget=37, min_dwell_s=2.0)
        op0 = ctrl.solve_best(0.0)
        self.assertEqual((op0.quality, op0.group_size), (55, 0))
        self.assertLessEqual(op0.total_pkts, 37)

        # At p=2% and p=5%, controller drops quality to fit FEC within 37 packets
        op2 = ctrl.on_feedback(0.02, now=10.0)
        self.assertLessEqual(op2.total_pkts, 37)
        self.assertGreater(op2.group_size, 0)

        op5 = ctrl.on_feedback(0.05, now=15.0)
        self.assertLessEqual(op5.total_pkts, 37)
        self.assertEqual(op5.group_size, 4)

        # Immediate transient dip to 0% before min_dwell_s must NOT oscillate back to Q55
        op_hold = ctrl.on_feedback(0.0, now=15.5)
        self.assertEqual((op_hold.quality, op_hold.group_size), (op5.quality, op5.group_size))

        # After min_dwell_s elapses at 0% loss, recovers back to Q55 without FEC
        op_rec = ctrl.on_feedback(0.0, now=20.0)
        self.assertEqual((op_rec.quality, op_rec.group_size), (55, 0))

    def test_ewma_estimator_tracks_loss(self):
        est = adaptive.SlidingEwmaLossEstimator(window_frames=10, report_interval_s=0.0)
        # Feed 25 frames of 20 shards where 1 shard per frame is lost (~5%)
        for fid in range(25):
            for seq in range(19):
                est.observe_packet(fid, "vr", seq, 20, group_size=0, now=fid * 0.05)
        fb_pkt = est.compute_update(now=2.0, force=True)
        self.assertIsNotNone(fb_pkt)
        parsed = adaptive.unpack_feedback(fb_pkt)
        self.assertAlmostEqual(parsed["inst_loss"], 0.05, delta=0.01)


class TestSecurityAndPrivacy(unittest.TestCase):
    def test_chacha20_roundtrip_and_tamper_rejection(self):
        c_tx = security.PacketCipher(mode="chacha20", psk="secret-123")
        c_rx = security.PacketCipher(mode="chacha20", psk="secret-123")
        self.assertEqual(c_tx.overhead, 32)
        self.assertEqual(c_tx.inner_max_datagram(1400), 1368)
        pt = b"VR" + bytes(range(200))
        ct = c_tx.encrypt(pt)
        self.assertEqual(len(ct), len(pt) + 32)
        self.assertEqual(protocol.header_kind(ct), "se")
        self.assertEqual(c_rx.decrypt(ct), pt)

        # Flip 1 bit in ciphertext -> Poly1305 must reject
        bad = bytearray(ct)
        bad[-1] ^= 0x01
        self.assertIsNone(c_rx.decrypt(bytes(bad)))
        self.assertEqual(c_rx.auth_failures, 1)

        # Wrong key must reject
        c_wrong = security.PacketCipher(mode="chacha20", psk="wrong-key")
        self.assertIsNone(c_wrong.decrypt(ct))

    def test_xor_ctr_roundtrip(self):
        c_tx = security.PacketCipher(mode="xor", psk="secret-123")
        c_rx = security.PacketCipher(mode="xor", psk="secret-123")
        self.assertEqual(c_tx.overhead, 16)
        pt = b"hello-ar-glasses" * 10
        ct = c_tx.encrypt(pt)
        self.assertNotEqual(ct[16:], pt)
        self.assertEqual(c_rx.decrypt(ct), pt)

    def test_privacy_mask_hr_and_frame(self):
        mask = security.HudPrivacyMask(enabled=True)
        self.assertEqual(mask.format_hr(78), "HR: [MASKED: NORMAL]")
        self.assertEqual(mask.format_hr(115), "HR: [MASKED: ELEVATED]")
        self.assertEqual(mask.format_hr(145), "HR: [MASKED: HIGH-ALERT]")
        img = np.full((120, 160, 3), 120, dtype=np.uint8)
        img[40:70, 50:100] = 250
        masked = mask.mask_frame(img)
        self.assertEqual(masked.shape, img.shape)
        self.assertFalse(np.array_equal(img, masked))


class TestBrainResilienceAndRelayReverseFB(unittest.TestCase):
    def test_circuit_breaker_and_backoff(self):
        cb = brain_api.CircuitBreaker(failure_threshold=2, recovery_timeout_s=0.15)
        calls = {"n": 0}

        def always_429():
            calls["n"] += 1
            raise brain_api.CloudRateLimitError("HTTP 429")

        r1 = brain_api.call_with_resilience(
            always_429, breaker=cb, max_retries=2, base_delay_s=0.005, sleep_fn=lambda _: None
        )
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["attempts"], 3)
        self.assertEqual(cb.state, brain_api.CircuitBreaker.CLOSED)

        r2 = brain_api.call_with_resilience(
            always_429, breaker=cb, max_retries=1, base_delay_s=0.005, sleep_fn=lambda _: None
        )
        self.assertFalse(r2["ok"])
        self.assertEqual(cb.state, brain_api.CircuitBreaker.OPEN)

        # Next call must short-circuit with 0 attempts
        r3 = brain_api.call_with_resilience(always_429, breaker=cb)
        self.assertEqual(r3["attempts"], 0)
        self.assertEqual(r3["error"], "circuit_open")

        # After recovery timeout, HALF_OPEN probe succeeds -> CLOSED
        time.sleep(0.18)
        r4 = brain_api.call_with_resilience(lambda: "recovered", breaker=cb)
        self.assertTrue(r4["ok"])
        self.assertEqual(r4["result"], "recovered")
        self.assertEqual(cb.state, brain_api.CircuitBreaker.CLOSED)

    def test_relay_bidirectional_forwarding(self):
        srv = relay_server.RelayServer(host="127.0.0.1", port=0, quiet=True)
        srv.start_background()
        addr = ("127.0.0.1", srv.actual_port)

        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        viewer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sender.settimeout(1.0)
        viewer.settimeout(1.0)
        try:
            sender.sendto(b'REG|{"room":"r1","role":"sender","name":"g1"}', addr)
            self.assertTrue(sender.recvfrom(1024)[0].startswith(b"ACK|"))
            viewer.sendto(b'REG|{"room":"r1","role":"viewer","name":"v1"}', addr)
            self.assertTrue(viewer.recvfrom(1024)[0].startswith(b"ACK|"))

            # Forward VR data sender -> viewer
            vr = next(protocol.fragment(1, b"abcde", 123, max_datagram=1400))
            sender.sendto(vr, addr)
            got_vr, _ = viewer.recvfrom(2048)
            self.assertEqual(got_vr, vr)

            # Reverse FB feedback viewer -> sender
            fb = adaptive.pack_feedback(1, 100, 3, 0.03, 0.025)
            viewer.sendto(fb, addr)
            got_fb, _ = sender.recvfrom(2048)
            self.assertEqual(got_fb, fb)
        finally:
            sender.close()
            viewer.close()
            srv.stop()


if __name__ == "__main__":
    unittest.main()
