"""
test_blind_audit.py — Independent QA & Adversarial Blind-Test Suite

Audits all integrated modules (Members 1–6), production CLI end-to-end
execution, protocol/security robustness, adaptive control invariants,
QoS scheduling invariants, cloud resilience circuit breaker, and
experimental artifact/PCAP integrity without modifying production code.
"""

from __future__ import annotations

import csv
import glob
import json
import math
import os
import random
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest

import cv2

import adaptive
import brain_api
import config
import display_main
import pacer
import protocol
import qos
import relay_server
import security

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))


def _get_free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _parse_pcap_independent(path: str) -> dict:
    """Completely independent raw binary libpcap + Ethernet + IPv4 + UDP parser."""
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) < 24:
        raise ValueError(f"PCAP too short ({len(raw)} B): {path}")

    magic_le = struct.unpack("<I", raw[:4])[0]
    magic_be = struct.unpack(">I", raw[:4])[0]
    if magic_le == 0xA1B2C3D4:
        endian = "<"
        magic = magic_le
    elif magic_be == 0xA1B2C3D4:
        endian = ">"
        magic = magic_be
    else:
        raise ValueError(f"Invalid libpcap magic: le=0x{magic_le:08x} be=0x{magic_be:08x}")

    _, ver_maj, ver_min, thiszone, sigfigs, snaplen, linktype = struct.unpack(
        endian + "IHHiIII", raw[:24]
    )

    offset = 24
    pkt_count = 0
    ipv4_count = 0
    mf_count = 0
    nonzero_frag_off_count = 0
    tos_counts: dict[int, int] = {}
    magic_counts: dict[str, int] = {}
    max_ip_tot_len = 0
    min_ip_tot_len = 10**9

    while offset + 16 <= len(raw):
        ts_sec, ts_usec, incl_len, orig_len = struct.unpack(
            endian + "IIII", raw[offset : offset + 16]
        )
        offset += 16
        if offset + incl_len > len(raw):
            raise ValueError(f"Truncated PCAP packet record at offset {offset}")
        pkt = raw[offset : offset + incl_len]
        offset += incl_len
        pkt_count += 1

        # Ethernet (LINKTYPE_ETHERNET = 1) or Linux SLL (113)
        if linktype == 1:
            if len(pkt) < 14:
                continue
            eth_type = struct.unpack("!H", pkt[12:14])[0]
            l3 = pkt[14:]
        elif linktype == 113:
            if len(pkt) < 16:
                continue
            eth_type = struct.unpack("!H", pkt[14:16])[0]
            l3 = pkt[16:]
        else:
            continue

        if eth_type != 0x0800 or len(l3) < 20:
            continue

        ver_ihl = l3[0]
        version = ver_ihl >> 4
        ihl = (ver_ihl & 0x0F) * 4
        if version != 4 or ihl < 20 or len(l3) < ihl:
            continue

        ipv4_count += 1
        tos = l3[1]
        tot_len = struct.unpack("!H", l3[2:4])[0]
        flags_frag = struct.unpack("!H", l3[6:8])[0]
        proto = l3[9]
        mf = bool(flags_frag & 0x2000)
        frag_off = (flags_frag & 0x1FFF) * 8

        tos_counts[tos] = tos_counts.get(tos, 0) + 1
        if tot_len > max_ip_tot_len:
            max_ip_tot_len = tot_len
        if tot_len < min_ip_tot_len:
            min_ip_tot_len = tot_len
        if mf:
            mf_count += 1
        if frag_off > 0:
            nonzero_frag_off_count += 1

        # Inspect UDP payload on first fragment (frag_off == 0)
        if proto == 17 and frag_off == 0 and len(l3) >= ihl + 8:
            udp_payload = l3[ihl + 8 :]
            if len(udp_payload) >= 2:
                m2 = udp_payload[:2]
                if m2 in (b"VR", b"XF", b"GT", b"FB", b"SE"):
                    key = m2.decode("ascii")
                    magic_counts[key] = magic_counts.get(key, 0) + 1

    return {
        "magic": magic,
        "version": (ver_maj, ver_min),
        "linktype": linktype,
        "pkt_count": pkt_count,
        "ipv4_count": ipv4_count,
        "mf_count": mf_count,
        "nonzero_frag_off_count": nonzero_frag_off_count,
        "tos_counts": tos_counts,
        "magic_counts": magic_counts,
        "max_ip_tot_len": max_ip_tot_len,
        "min_ip_tot_len": min_ip_tot_len if ipv4_count else 0,
    }


def _scan_json_numbers(obj, path: str = "$") -> list[tuple[str, float]]:
    """Recursively yield all (json_path, numeric_value) pairs."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.extend(_scan_json_numbers(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.extend(_scan_json_numbers(v, f"{path}[{i}]"))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.append((path, float(obj)))
    return out


class Test2aProductionCLISmoke(unittest.TestCase):
    """Check 2(a): Real OS subprocess CLI smoke tests (relay + direct)."""

    def test_relay_cli_subprocesses_clean_exit(self):
        """Spawn actual relay_server.py, display_main.py, glasses_main.py CLI processes."""
        port = _get_free_udp_port()
        relay_cmd = [
            sys.executable,
            os.path.join(REPO_ROOT, "relay_server.py"),
            "--port",
            str(port),
            "--prio-queue",
        ]
        display_cmd = [
            sys.executable,
            os.path.join(REPO_ROOT, "display_main.py"),
            "--relay",
            f"127.0.0.1:{port}",
            "--room",
            "audit-e2e",
            "--adaptive-feedback",
            "--encrypt",
            "chacha20",
            "--privacy-mask",
            "--headless",
            "--duration",
            "3.5",
        ]
        glasses_cmd = [
            sys.executable,
            os.path.join(REPO_ROOT, "glasses_main.py"),
            "--source",
            "synthetic",
            "--relay",
            f"127.0.0.1:{port}",
            "--room",
            "audit-e2e",
            "--fps",
            "20",
            "--pacer-alpha",
            "0.9",
            "--dscp",
            "--adaptive",
            "--encrypt",
            "chacha20",
            "--telemetry-hz",
            "20",
            "--max-frames",
            "45",
            "--headless",
        ]

        relay_proc = subprocess.Popen(
            relay_cmd,
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        disp_proc = None
        glass_proc = None
        try:
            time.sleep(0.4)
            self.assertIsNone(relay_proc.poll(), "relay_server.py exited prematurely")

            disp_proc = subprocess.Popen(
                display_cmd,
                cwd=REPO_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(0.4)
            self.assertIsNone(disp_proc.poll(), "display_main.py exited prematurely")

            glass_proc = subprocess.Popen(
                glasses_cmd,
                cwd=REPO_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            g_out, g_err = glass_proc.communicate(timeout=15)
            d_out, d_err = disp_proc.communicate(timeout=15)

            self.assertEqual(glass_proc.returncode, 0, f"glasses_main failed: {g_err}\n{g_out}")
            self.assertEqual(disp_proc.returncode, 0, f"display_main failed: {d_err}\n{d_out}")
            self.assertNotIn("Traceback", g_err + g_out)
            self.assertNotIn("Traceback", d_err + d_out)
            self.assertIn("注册成功", g_out)
            self.assertIn("注册成功", d_out)
        finally:
            for p in (glass_proc, disp_proc):
                if p is not None and p.poll() is None:
                    p.kill()
                    p.wait(timeout=3)
            relay_proc.send_signal(signal.SIGINT)
            try:
                r_out, r_err = relay_proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                relay_proc.kill()
                r_out, r_err = relay_proc.communicate(timeout=3)

        self.assertEqual(relay_proc.returncode, 0, f"relay_server exit={relay_proc.returncode}: {r_err}")
        self.assertNotIn("Traceback", r_err + r_out)

    def test_relay_end_to_end_data_telemetry_encryption_flow(self):
        """Verify real glasses_main.py CLI -> RelayServer -> display_main.run_relay dataflow.

        Checks that encrypted video frames, reverse FB feedback, AND GT telemetry
        actually arrive and decrypt at the viewer!
        """
        srv = relay_server.RelayServer(
            host="127.0.0.1", port=0, prio_queue=False, quiet=True
        )
        srv.start_background()
        port = srv.actual_port

        disp_stop = threading.Event()
        disp_cipher = security.PacketCipher(mode="chacha20", psk="aiglass-demo-psk")
        disp_mask = security.HudPrivacyMask(enabled=True)
        disp_result: dict = {}

        def _run_viewer():
            disp_result["stats"] = display_main.run_relay(
                ("127.0.0.1", port),
                "audit-flow",
                "viewer",
                disp_stop,
                cipher=disp_cipher,
                enable_feedback=True,
                privacy_mask=disp_mask,
                headless=True,
                duration_s=3.5,
            )

        vt = threading.Thread(target=_run_viewer, daemon=True)
        vt.start()
        time.sleep(0.35)

        glasses_cmd = [
            sys.executable,
            os.path.join(REPO_ROOT, "glasses_main.py"),
            "--source",
            "synthetic",
            "--relay",
            f"127.0.0.1:{port}",
            "--room",
            "audit-flow",
            "--fps",
            "20",
            "--pacer-alpha",
            "0.9",
            "--dscp",
            "--adaptive",
            "--encrypt",
            "chacha20",
            "--telemetry-hz",
            "20",
            "--max-frames",
            "45",
            "--headless",
        ]
        glass_proc = subprocess.Popen(
            glasses_cmd,
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            g_out, g_err = glass_proc.communicate(timeout=15)
            vt.join(timeout=8)
            snap = srv.relay.snapshot()
        finally:
            disp_stop.set()
            srv.stop()

        self.assertEqual(glass_proc.returncode, 0, f"glasses stderr={g_err}")
        self.assertNotIn("Traceback", g_err + g_out)
        stats = disp_result["stats"]

        # Verify encrypted frames decoded cleanly
        self.assertGreaterEqual(stats.n, 35, f"Too few decoded frames over relay: {stats.n}")
        self.assertGreater(disp_cipher.decrypted_pkts, 500)
        self.assertEqual(disp_cipher.auth_failures, 0)
        # Verify reverse adaptive feedback flowed viewer -> relay -> sender
        self.assertGreater(stats.feedback_sent, 0, "No FB packets emitted by display_main")
        self.assertGreater(snap["feedback_forwarded"], 0, "Relay did not forward FB packets")
        # Verify telemetry flowed sender -> relay -> viewer
        self.assertGreater(
            stats.gt_pkts,
            0,
            "DEFECT: glasses_main.py --relay --telemetry-hz 20 sends GT telemetry "
            "from an unregistered separate UDP socket (tsock in _telemetry_thread, "
            "glasses_main.py:L179), so RelayServer silently drops 100% of GT "
            f"telemetry packets (decoded_frames={stats.n}, fb_fwd={snap['feedback_forwarded']}, "
            f"gt_pkts={stats.gt_pkts}).",
        )

    def test_direct_cli_fec_g4_interleave_smoke(self):
        """Spawn real display_main.py and glasses_main.py in direct mode with --fec-g 4 --interleave."""
        display_cmd = [
            sys.executable,
            os.path.join(REPO_ROOT, "display_main.py"),
            "--headless",
            "--duration",
            "3.0",
        ]
        glasses_cmd = [
            sys.executable,
            os.path.join(REPO_ROOT, "glasses_main.py"),
            "--source",
            "synthetic",
            "--fps",
            "20",
            "--fec-g",
            "4",
            "--interleave",
            "--max-frames",
            "35",
            "--headless",
        ]
        disp_proc = subprocess.Popen(
            display_cmd,
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        glass_proc = None
        try:
            time.sleep(0.4)
            self.assertIsNone(disp_proc.poll(), "direct display_main.py exited prematurely")
            glass_proc = subprocess.Popen(
                glasses_cmd,
                cwd=REPO_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            g_out, g_err = glass_proc.communicate(timeout=15)
            d_out, d_err = disp_proc.communicate(timeout=15)
        finally:
            for p in (glass_proc, disp_proc):
                if p is not None and p.poll() is None:
                    p.kill()
                    p.wait(timeout=3)

        self.assertEqual(glass_proc.returncode, 0, f"direct glasses failed: {g_err}\n{g_out}")
        self.assertEqual(disp_proc.returncode, 0, f"direct display failed: {d_err}\n{d_out}")
        self.assertNotIn("Traceback", g_err + g_out)
        self.assertNotIn("Traceback", d_err + d_out)
        self.assertIn("FEC-G=4 | Interleave=开", g_out)

    def test_direct_mode_real_sender_decodes_frames_and_telemetry(self):
        """Verify direct mode with real glasses_main.py --fec-g 4 --interleave --telemetry-hz 20 decodes."""
        stop_ev = threading.Event()
        res: dict = {}

        def _viewer():
            res["stats"] = display_main.run_direct(
                stop_ev, headless=True, duration_s=2.5
            )

        vt = threading.Thread(target=_viewer, daemon=True)
        vt.start()
        time.sleep(0.35)

        glasses_cmd = [
            sys.executable,
            os.path.join(REPO_ROOT, "glasses_main.py"),
            "--source",
            "synthetic",
            "--fps",
            "20",
            "--fec-g",
            "4",
            "--interleave",
            "--telemetry-hz",
            "20",
            "--max-frames",
            "30",
            "--headless",
        ]
        glass_proc = subprocess.Popen(
            glasses_cmd,
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        g_out, g_err = glass_proc.communicate(timeout=15)
        vt.join(timeout=8)
        stop_ev.set()

        self.assertEqual(glass_proc.returncode, 0, f"stderr={g_err}")
        self.assertGreaterEqual(res["stats"].n, 20)
        self.assertGreater(res["stats"].gt_pkts, 10)


class Test2bAdversarialSecurityAndProtocolFuzz(unittest.TestCase):
    """Check 2(b): Adversarial security tampering & malformed protocol fuzzing."""

    def test_chacha20_aad_header_bitflip_every_byte(self):
        """Flipping any single bit in any byte of the 16 B SE header MUST fail AEAD."""
        tx = security.PacketCipher(mode="chacha20", psk="audit-secret-key", key_id=7)
        rx = security.PacketCipher(mode="chacha20", psk="audit-secret-key", key_id=7)
        pt = protocol.make_gt_packet(seq=42, bpm=95)
        ct = tx.encrypt(pt)
        self.assertEqual(len(ct), len(pt) + 32)
        self.assertEqual(rx.decrypt(ct), pt)

        # Flip each byte in the 16-byte SE header (magic, alg, key_id, 12B nonce)
        for pos in range(security.SE_HEADER_SIZE):
            tampered = bytearray(ct)
            tampered[pos] ^= 0x01
            self.assertIsNone(
                rx.decrypt(bytes(tampered)),
                f"AAD/header tamper at byte {pos} was NOT rejected!",
            )

        # Flip ciphertext body and Poly1305 tag bytes
        for pos in (security.SE_HEADER_SIZE, len(ct) // 2, len(ct) - 16, len(ct) - 1):
            tampered = bytearray(ct)
            tampered[pos] ^= 0x80
            self.assertIsNone(
                rx.decrypt(bytes(tampered)),
                f"Body/tag tamper at byte {pos} was NOT rejected!",
            )

    def test_chacha20_truncation_wrong_psk_plaintext_injection(self):
        tx = security.PacketCipher(mode="chacha20", psk="psk-alpha", key_id=1)
        rx = security.PacketCipher(mode="chacha20", psk="psk-alpha", key_id=1)
        wrong_psk = security.PacketCipher(mode="chacha20", psk="psk-beta", key_id=1)
        wrong_kid = security.PacketCipher(mode="chacha20", psk="psk-alpha", key_id=2)

        pt = b"VR" + b"\x00" * 100
        ct = tx.encrypt(pt)

        # Truncations at various cut points
        for cut in (0, 1, 2, 15, 16, 17, 31, len(ct) - 1):
            self.assertIsNone(rx.decrypt(ct[:cut]), f"Truncated len={cut} accepted!")

        # Wrong PSK & wrong key_id
        self.assertIsNone(wrong_psk.decrypt(ct))
        self.assertIsNone(wrong_kid.decrypt(ct))

        # Plaintext injection when cipher is active (chacha20 & xor)
        rx_xor = security.PacketCipher(mode="xor", psk="psk-alpha", key_id=1)
        injected_samples = [
            b"",
            b"VR" + b"\x00" * 40,
            b"XF" + b"\x00" * 40,
            protocol.make_gt_packet(seq=1, bpm=80),
            adaptive.pack_feedback(1, 10, 0, 0.0, 0.0),
            os.urandom(64),
        ]
        for raw in injected_samples:
            if raw[:2] == b"SE":
                continue
            self.assertIsNone(rx.decrypt(raw), "Plaintext injected into ChaCha20!")
            self.assertIsNone(rx_xor.decrypt(raw), "Plaintext injected into XOR-CTR!")

    def test_chacha20_replay_protection_audit(self):
        """Audit whether PacketCipher enforces anti-replay as documented in security.py:L8."""
        tx = security.PacketCipher(mode="chacha20", psk="replay-psk")
        rx = security.PacketCipher(mode="chacha20", psk="replay-psk")
        ct = tx.encrypt(b"VR" + b"payload123456789012")
        first = rx.decrypt(ct)
        second = rx.decrypt(ct)  # exact replay of same nonce + ciphertext
        self.assertIsNotNone(first)
        # Note: security.py docstring line 8 claims "防重放（单调计数器 nonce）",
        # so we explicitly assert whether duplicate nonce replay is rejected.
        self.assertIsNone(
            second,
            "DEFECT: security.py docstring (L8) claims anti-replay ('防重放'), "
            "but PacketCipher.decrypt() has no nonce/replay window check and "
            "accepts replayed ciphertexts identically.",
        )

    def test_malformed_vr_xf_gt_fb_packets(self):
        """Fuzz parsers & FrameAssembler with truncated and semantically invalid packets."""
        asm = protocol.FrameAssembler(timeout=0.5)

        # Truncated packets for all protocols
        for n in range(0, 20):
            for magic in (b"VR", b"XF", b"GT", b"FB"):
                blob = (magic + b"\x00" * 20)[:n]
                self.assertIsNone(protocol.parse_header(blob))
                self.assertIsNone(protocol.parse_xf_header(blob))
                self.assertIsNone(protocol.parse_gt_packet(blob))
                self.assertIsNone(adaptive.unpack_feedback(blob))
                self.assertIsNone(asm.push(blob))

        # Invalid VR headers
        bad_vrs = [
            protocol.make_header(1, 0, 0, 10, 100) + b"x" * 10,   # total == 0
            protocol.make_header(1, 3, 3, 10, 100) + b"x" * 10,   # seq == total
            protocol.make_header(1, 3, 9, 10, 100) + b"x" * 10,   # seq > total
            protocol.make_header(1, 3, 0, 50, 100) + b"x" * 10,   # payload_len > remaining
        ]
        for pkt in bad_vrs:
            self.assertIsNone(protocol.parse_header(pkt))
            self.assertIsNone(asm.push(pkt))

        # Invalid XF headers
        bad_xfs = [
            protocol.make_xf_header(1, 0, 0, 4, 10, 40, 4) + b"x" * 10,   # total == 0
            protocol.make_xf_header(1, 4, 0, 4, 10, 0, 4) + b"x" * 10,    # frame_bytes == 0
            protocol.make_xf_header(1, 4, 0, 3, 10, 40, 3) + b"x" * 10,   # invalid group_size=3
            protocol.make_xf_header(1, 4, 0, 0, 10, 40, 4) + b"x" * 10,   # group_len == 0
            protocol.make_xf_header(1, 4, 0, 5, 10, 40, 4) + b"x" * 10,   # group_len > group_size
            protocol.make_xf_header(1, 4, 4, 4, 10, 40, 4) + b"x" * 10,   # group_first >= total
            protocol.make_xf_header(1, 8, 2, 4, 10, 80, 4) + b"x" * 10,   # group_first % G != 0
            protocol.make_xf_header(1, 6, 4, 4, 10, 60, 4) + b"x" * 10,   # group_len != min(G, total-first)
            protocol.make_xf_header(1, 4, 0, 4, 0, 40, 4) + b"x" * 10,    # payload_len == 0
            protocol.make_xf_header(1, 4, 0, 4, 50, 40, 4) + b"x" * 10,   # payload_len > remaining
        ]
        for pkt in bad_xfs:
            self.assertIsNone(protocol.parse_xf_header(pkt))
            self.assertIsNone(asm.push(pkt))

        # Invalid GT header (payload_len > remaining, wrong magic)
        bad_gt = protocol.GT_HEADER.pack(b"GT", 1, 0, 200, 12345, 80) + b"\x00" * 10
        self.assertIsNone(protocol.parse_gt_packet(bad_gt))
        self.assertIsNone(protocol.parse_gt_packet(b"XX" + bad_gt[2:]))

        # Invalid FB header (wrong magic; out-of-range values clamped cleanly)
        bad_fb = adaptive.FB_HEADER.pack(b"XX", 1, 10, 1, 0.1, 0.1, 0)
        self.assertIsNone(adaptive.unpack_feedback(bad_fb))
        clamped_fb = adaptive.unpack_feedback(
            adaptive.FB_HEADER.pack(b"FB", 7, 10, 2, -5.0, 99.0, 0)
        )
        self.assertEqual(clamped_fb["inst_loss"], 0.0)
        self.assertEqual(clamped_fb["ewma_loss"], 1.0)

    def test_adversarial_oversized_last_vr_shard_with_xf_recovery(self):
        """Fuzz FrameAssembler with an adversarial oversized last VR shard arriving first + XF parity.

        protocol.py FrameAssembler.push() (L283) only validates payload_len for seq < total - 1,
        so an oversized last shard (seq == total - 1, len > L) arriving before payload_len is set
        triggers an uncaught ValueError("XOR block longer than L") inside xor_blocks() (L188).
        """
        asm = protocol.FrameAssembler(timeout=0.5)
        fid = 777
        s3_malicious = protocol.make_header(fid, 4, 3, 500, 1000) + b"D" * 500
        xf = protocol.make_xf_header(fid, 4, 0, 4, 100, 350, 4) + b"P" * 100
        s0 = protocol.make_header(fid, 4, 0, 100, 1000) + b"A" * 100
        s1 = protocol.make_header(fid, 4, 1, 100, 1000) + b"B" * 100

        try:
            asm.push(s3_malicious, now=1.0)
            asm.push(xf, now=1.0)
            asm.push(s0, now=1.0)
            asm.push(s1, now=1.0)
        except ValueError as exc:
            self.fail(
                f"DEFECT: FrameAssembler.push() crashed with uncaught ValueError on "
                f"oversized last VR shard (seq == total - 1): {exc}"
            )

    def test_out_of_order_delivery_and_timeout_memory_cleanup(self):
        """Out-of-order + 1 erasure/group recovery and strict timeout eviction."""
        rng = random.Random(2026)
        payload = os.urandom(35_123)  # 26 source shards -> 7 groups of G=4 (0..25)
        dgrams = protocol.encode_frame(
            frame_id=55, frame_bytes=payload, ts_ms=99999, group_size=4, interleave=True
        )
        # Drop exactly 1 source shard from EVERY one of the 7 groups (so every XF is needed)
        dropped_seqs = {0, 5, 10, 15, 16, 21, 25}
        kept = []
        for d in dgrams:
            if protocol.header_kind(d) == "vr":
                _, _, seq, _, _ = protocol.parse_header(d)
                if seq in dropped_seqs:
                    continue
            kept.append(d)
        rng.shuffle(kept)

        asm = protocol.FrameAssembler(timeout=0.5)
        result = None
        for d in kept:
            res = asm.push(d, now=10.0)
            if res is not None:
                result = res
        self.assertIsNotNone(result)
        fid, recovered, ts_ms = result
        self.assertEqual(fid, 55)
        self.assertEqual(ts_ms, 99999)
        self.assertEqual(recovered, payload)
        self.assertEqual(len(asm.frames), 0)

        # Timeout memory cleanup across 100 incomplete frames
        for i in range(100):
            pkt = protocol.make_header(1000 + i, 5, 0, 50, 100) + b"Z" * 50
            self.assertIsNone(asm.push(pkt, now=20.0))
        self.assertEqual(len(asm.frames), 100)
        reports = asm.expire(now=20.6)
        self.assertEqual(len(reports), 100)
        self.assertEqual(len(asm.frames), 0)
        self.assertEqual(asm.timed_out, 100)

    def test_late_surplus_xf_after_frame_completion_creates_phantom_timeout(self):
        """Audit FrameAssembler behavior when a surplus XF parity arrives after frame completion."""
        payload = os.urandom(5000)
        dgrams = protocol.encode_frame(frame_id=88, frame_bytes=payload, ts_ms=100, group_size=4)
        vrs = [d for d in dgrams if protocol.header_kind(d) == "vr"]
        xfs = [d for d in dgrams if protocol.header_kind(d) == "xf"]

        asm = protocol.FrameAssembler(timeout=0.5)
        res = None
        for d in vrs:
            r = asm.push(d, now=1.0)
            if r is not None:
                res = r
        self.assertIsNotNone(res)
        self.assertEqual(len(asm.frames), 0)

        # Now the trailing XF parity packet for already-completed frame 88 arrives (normal wire order!)
        self.assertIsNone(asm.push(xfs[0], now=1.001))
        # After timeout, expire() runs; if FrameAssembler forgot frame 88 was completed,
        # it creates a phantom incomplete frame and falsely increments timed_out!
        asm.expire(now=2.0)
        self.assertEqual(
            asm.timed_out,
            0,
            f"DEFECT: Trailing XF parity packet arriving after frame completion "
            f"(normal non-interleaved wire order!) re-creates a phantom frame entry "
            f"and falsely increments timed_out={asm.timed_out} (protocol.py:L301,L386).",
        )


class Test2cAdaptiveBudgetAndAntiOscillation(unittest.TestCase):
    """Check 2(c): Budget invariant N(Q)+K <= 37 & anti-oscillation hysteresis."""

    def test_budget_invariant_sweep_50_points(self):
        ctrl_hyst = adaptive.JointSourceChannelController(
            max_budget=37, enable_hysteresis=True
        )
        ctrl_raw = adaptive.JointSourceChannelController(
            max_budget=37, enable_hysteresis=False
        )
        p_grid = [0.30 * i / 49.0 for i in range(50)]
        # Sweep up then down + extreme edge values
        full_sweep = p_grid + list(reversed(p_grid)) + [0.0, 0.5, 0.99, 1.0]
        t = 0.0
        for p in full_sweep:
            t += 0.5
            op_best = ctrl_hyst.solve_best(p)
            op_h = ctrl_hyst.on_feedback(p, now=t)
            op_r = ctrl_raw.on_feedback(p, now=t)
            for label, op in (("solve_best", op_best), ("hyst", op_h), ("raw", op_r)):
                self.assertLessEqual(
                    op.n_shards + op.k_parity,
                    37,
                    f"Budget violated ({label}) at p={p}: {op}",
                )
                self.assertEqual(op.total_pkts, op.n_shards + op.k_parity)

    def test_noisy_alternating_hysteresis_reduces_switches(self):
        ctrl_hyst = adaptive.JointSourceChannelController(
            max_budget=37, enable_hysteresis=True
        )
        ctrl_raw = adaptive.JointSourceChannelController(
            max_budget=37, enable_hysteresis=False
        )
        pattern = [0.015, 0.002, 0.018, 0.001, 0.016, 0.002, 0.019, 0.001] * 6
        t = 0.0
        for p in pattern:
            t += 0.5
            op_h = ctrl_hyst.on_feedback(p, now=t)
            op_r = ctrl_raw.on_feedback(p, now=t)
            self.assertLessEqual(op_h.total_pkts, 37)
            self.assertLessEqual(op_r.total_pkts, 37)

        hyst_sw = len(ctrl_hyst.switch_events)
        raw_sw = len(ctrl_raw.switch_events)
        self.assertGreater(raw_sw, 10, f"Expected frequent switches without hysteresis, got {raw_sw}")
        self.assertLess(
            hyst_sw,
            raw_sw,
            f"Hysteresis did not strictly reduce switch count: hyst={hyst_sw} vs raw={raw_sw}",
        )
        self.assertLessEqual(hyst_sw, 2, f"Hysteresis oscillated unexpectedly: {hyst_sw}")


class Test2dQoSNonPreemptiveWorkConserving(unittest.TestCase):
    """Check 2(d): LinkQueueScheduler FIFO vs Strict Priority audit."""

    def _run_burst_experiment(self, mode: str, high_reserve: int = 0) -> tuple[dict, list[tuple[str, float, int]]]:
        departures: list[tuple[str, float, int]] = []

        def _on_send(data, dest, pkt):
            departures.append((pkt.tag, time.perf_counter(), pkt.priority))

        sched = qos.LinkQueueScheduler(
            rate_bps=10_000_000.0,
            limit=12,
            mode=mode,
            high_reserve=high_reserve,
            send_fn=_on_send,
        )
        sched.start()
        try:
            # Enqueue 18 low-priority 1400B video packets in a burst (triggers tail drop at limit=12)
            # and interleave 3 high-priority 64B control packets after packet #2, #5, #8
            low_payload = b"VR" + b"\x00" * 1398
            high_payload = protocol.make_gt_packet(seq=1, bpm=110)
            # Enqueue L0 first and wait briefly until worker pops L0 into active wire service
            # (1428 B @ 10 Mbps takes 1.1424 ms to serialize on the wire).
            sched.enqueue(low_payload, ("127.0.0.1", 9999), priority=1, tag="L0")
            deadline = time.perf_counter() + 0.05
            while sched.forwarded_low < 1 and time.perf_counter() < deadline:
                time.sleep(0.0001)
            for i in range(1, 18):
                sched.enqueue(low_payload, ("127.0.0.1", 9999), priority=1, tag=f"L{i}")
                if i in (2, 5, 8):
                    sched.enqueue(high_payload, ("127.0.0.1", 9999), priority=0, tag=f"H{i}")
            sched.stop(drain_timeout=1.5)
        finally:
            sched.stop(drain_timeout=0.5)
        return sched.stats(), departures

    def test_fifo_vs_strict_priority_ordering_bounds_and_work_conserving(self):
        fifo_st, fifo_dep = self._run_burst_experiment("fifo")
        prio_st, prio_dep = self._run_burst_experiment("strict_priority", high_reserve=3)

        for st in (fifo_st, prio_st):
            self.assertGreaterEqual(st["tail_drop_rate"], 0.0)
            self.assertLessEqual(st["tail_drop_rate"], 1.0)
            enq = st["enqueued_high"] + st["enqueued_low"]
            drp = st["dropped_high"] + st["dropped_low"]
            self.assertEqual(st["offered_pkts"], enq + drp)
            self.assertAlmostEqual(
                st["tail_drop_rate"], drp / st["offered_pkts"], places=9
            )
            self.assertEqual(st["forwarded_high"], st["enqueued_high"])
            self.assertEqual(st["forwarded_low"], st["enqueued_low"])
            self.assertGreater(st["dropped_low"], 0, "Expected tail drop under burst exceeding limit=12")

        # Strict priority with high_reserve=3 must protect all 3 HIGH packets from tail drop
        self.assertEqual(prio_st["dropped_high"], 0)
        self.assertEqual(prio_st["forwarded_high"], 3)

        # Strict priority ordering: HIGH packets must overtake waiting LOW packets
        prio_tags = [tag for tag, _, _ in prio_dep]
        fifo_tags = [tag for tag, _, _ in fifo_dep]

        # FIFO preserves exact arrival order: L0, L1, L2, H2, L3, ...
        self.assertEqual(fifo_tags[:4], ["L0", "L1", "L2", "H2"], f"Unexpected FIFO order: {fifo_tags}")

        # In strict_priority, L0 is already in non-preemptive service so it departs first,
        # and H2/H5/H8 immediately overtake waiting LOW packets L1..L8
        self.assertEqual(prio_tags[0], "L0", "L0 should not be preempted once in service")
        self.assertEqual(
            prio_tags[1:4],
            ["H2", "H5", "H8"],
            f"Strict priority did not immediately serve HIGH queue after active L0: {prio_tags}",
        )

        # Strict priority HIGH queuing delay must be dramatically lower than FIFO
        self.assertLess(
            prio_st["high_delay"]["max_ms"],
            fifo_st["high_delay"]["max_ms"],
            f"SP high max delay ({prio_st['high_delay']['max_ms']:.2f} ms) not < FIFO ({fifo_st['high_delay']['max_ms']:.2f} ms)",
        )
        # Non-preemptive bound: first HIGH packet waits for at most 1 active 1428B packet (~1.1424 ms)
        # plus small scheduling slack
        self.assertLess(prio_st["high_delay"]["mean_ms"], 3.0)

        # Work-conserving check: total drain duration for all forwarded packets should closely
        # match sum(wire_bytes * 8 / rate_bps), no spurious idle gaps
        expected_tx_s = (
            prio_st["forwarded_low"] * (1400 + 28) * 8.0
            + prio_st["forwarded_high"] * (64 + 28) * 8.0
        ) / 10_000_000.0
        actual_span_s = prio_dep[-1][1] - prio_dep[0][1]
        # Span excludes first packet's service time (~1.14 ms)
        first_tx_s = (1400 + 28) * 8.0 / 10_000_000.0
        self.assertAlmostEqual(actual_span_s, expected_tx_s - first_tx_s, delta=0.015)


class Test2eBrainApiCircuitBreakerAndBackoff(unittest.TestCase):
    """Check 2(e): Brain API 429 fallback, outage OPEN short-circuit, recovery, 400 non-retryable."""

    def test_429_triggers_fallback_immediately(self):
        breaker = brain_api.CircuitBreaker(failure_threshold=3, recovery_timeout_s=0.1)
        slept = []

        def primary():
            raise brain_api.CloudRateLimitError("HTTP 429")

        def fallback():
            return "fallback-ok"

        out = brain_api.call_with_resilience(
            primary,
            fallback_fn=fallback,
            breaker=breaker,
            max_retries=3,
            sleep_fn=slept.append,
        )
        self.assertTrue(out["ok"])
        self.assertTrue(out["used_fallback"])
        self.assertFalse(out["degraded"])
        self.assertEqual(out["result"], "fallback-ok")
        self.assertEqual(out["attempts"], 1)
        self.assertEqual(len(slept), 0)
        self.assertEqual(breaker.state, brain_api.CircuitBreaker.CLOSED)

    def test_total_outage_open_short_circuit_and_recovery_half_open_closed(self):
        breaker = brain_api.CircuitBreaker(failure_threshold=2, recovery_timeout_s=0.08)
        slept = []
        rng = random.Random(7)

        def fail_429():
            raise brain_api.CloudRateLimitError("HTTP 429")

        # 2 full failures trip CLOSED -> OPEN
        for idx in range(2):
            out = brain_api.call_with_resilience(
                fail_429,
                fallback_fn=fail_429,
                breaker=breaker,
                max_retries=2,
                base_delay_s=0.1,
                max_delay_s=0.5,
                rng=rng,
                sleep_fn=slept.append,
            )
            self.assertFalse(out["ok"])
            self.assertTrue(out["degraded"])
            self.assertEqual(out["attempts"], 3)  # 1 initial + 2 retries

        self.assertEqual(breaker.state, brain_api.CircuitBreaker.OPEN)
        self.assertEqual(len(slept), 4)  # 2 retries * 2 failed calls
        # Verify backoff jitter bounds: attempt 0 cap=0.1 -> [0.05, 0.1], attempt 1 cap=0.2 -> [0.1, 0.2]
        self.assertTrue(0.05 <= slept[0] <= 0.1)
        self.assertTrue(0.10 <= slept[1] <= 0.2)

        # While OPEN, calls must short-circuit with 0 attempts and 0 sleeps
        called = {"n": 0}

        def should_not_run():
            called["n"] += 1
            return "nope"

        out_sc = brain_api.call_with_resilience(
            should_not_run, breaker=breaker, sleep_fn=slept.append
        )
        self.assertFalse(out_sc["ok"])
        self.assertTrue(out_sc["degraded"])
        self.assertEqual(out_sc["attempts"], 0)
        self.assertEqual(out_sc["error"], "circuit_open")
        self.assertEqual(out_sc["breaker_state"], brain_api.CircuitBreaker.OPEN)
        self.assertEqual(called["n"], 0)
        self.assertEqual(breaker.short_circuited, 1)

        # Wait for recovery_timeout_s -> HALF_OPEN probe fails -> re-opens to OPEN
        time.sleep(0.1)
        out_probe_fail = brain_api.call_with_resilience(
            fail_429, breaker=breaker, max_retries=0, sleep_fn=slept.append
        )
        self.assertFalse(out_probe_fail["ok"])
        self.assertEqual(breaker.state, brain_api.CircuitBreaker.OPEN)
        self.assertEqual(breaker.total_trips, 2)

        # Wait again -> HALF_OPEN probe succeeds -> CLOSED
        time.sleep(0.1)
        out_rec = brain_api.call_with_resilience(
            lambda: "recovered", breaker=breaker, sleep_fn=slept.append
        )
        self.assertTrue(out_rec["ok"])
        self.assertEqual(out_rec["result"], "recovered")
        self.assertEqual(breaker.state, brain_api.CircuitBreaker.CLOSED)
        self.assertEqual(breaker.consecutive_failures, 0)
        states = [(tr["from"], tr["to"]) for tr in breaker.transitions]
        self.assertIn(("CLOSED", "OPEN"), states)
        self.assertIn(("OPEN", "HALF_OPEN"), states)
        self.assertIn(("HALF_OPEN", "CLOSED"), states)

    def test_non_retryable_400_immediate_fail(self):
        breaker = brain_api.CircuitBreaker(failure_threshold=5, recovery_timeout_s=1.0)
        slept = []
        calls = {"n": 0}

        def bad_request():
            calls["n"] += 1
            raise RuntimeError("HTTP 400 Bad Request: invalid parameter")

        out = brain_api.call_with_resilience(
            bad_request,
            fallback_fn=lambda: "should-not-use",
            breaker=breaker,
            max_retries=4,
            sleep_fn=slept.append,
        )
        self.assertFalse(out["ok"])
        self.assertTrue(out["degraded"])
        self.assertEqual(out["attempts"], 1)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(out["backoff_s"], 0.0)
        self.assertEqual(len(slept), 0)
        self.assertIn("400", out["error"])


class Test3ExperimentalArtifactsAndPcapAudit(unittest.TestCase):
    """Check 3: Independent experimental data, image, JSON sanity, and raw PCAP audit."""

    EXP_DIRS = [
        "member1",
        "member2",
        "member3",
        "member4",
        "member5",
        "member6",
        "e2e_integration",
        "pcaps",
    ]

    def test_all_artifact_files_exist_nonempty_and_parse(self):
        exp_root = os.path.join(REPO_ROOT, "experiments")
        for sub in self.EXP_DIRS:
            dpath = os.path.join(exp_root, sub)
            self.assertTrue(os.path.isdir(dpath), f"Missing directory: {dpath}")
            files = [
                os.path.join(dpath, f)
                for f in sorted(os.listdir(dpath))
                if os.path.isfile(os.path.join(dpath, f))
            ]
            self.assertGreater(len(files), 0, f"Empty artifact directory: {dpath}")

            for fpath in files:
                self.assertGreater(os.path.getsize(fpath), 0, f"Zero-byte file: {fpath}")
                ext = os.path.splitext(fpath)[1].lower()
                if ext == ".json":
                    with open(fpath, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    self.assertIsInstance(data, (dict, list))
                elif ext == ".csv":
                    with open(fpath, "r", encoding="utf-8") as f:
                        rows = list(csv.reader(f))
                    self.assertGreaterEqual(len(rows), 2, f"CSV missing data rows: {fpath}")
                elif ext == ".png":
                    img = cv2.imread(fpath, cv2.IMREAD_UNCHANGED)
                    self.assertIsNotNone(img, f"cv2.imread failed on {fpath}")
                    self.assertGreater(img.shape[0], 50)
                    self.assertGreater(img.shape[1], 50)
                elif ext == ".pcap":
                    info = _parse_pcap_independent(fpath)
                    self.assertEqual(info["magic"], 0xA1B2C3D4)
                    self.assertGreater(info["pkt_count"], 0)

    def test_independent_pcap_binary_verification(self):
        pcap_dir = os.path.join(REPO_ROOT, "experiments", "pcaps")

        p_60k = _parse_pcap_independent(os.path.join(pcap_dir, "m1_60kB_ipv4_frag.pcap"))
        self.assertEqual(p_60k["magic"], 0xA1B2C3D4)
        self.assertGreater(p_60k["mf_count"], 100, "m1_60kB_ipv4_frag.pcap lacks IPv4 MF=1 fragments")
        self.assertGreater(p_60k["nonzero_frag_off_count"], 100)

        p_1400 = _parse_pcap_independent(os.path.join(pcap_dir, "m1_1400B_app_frag.pcap"))
        self.assertEqual(p_1400["magic"], 0xA1B2C3D4)
        self.assertEqual(p_1400["mf_count"], 0, "m1_1400B_app_frag.pcap unexpectedly has MF=1 fragments")
        self.assertEqual(p_1400["nonzero_frag_off_count"], 0)
        self.assertLessEqual(p_1400["max_ip_tot_len"], 1500)
        self.assertGreater(p_1400["magic_counts"].get("VR", 0), 0)

        p_dscp = _parse_pcap_independent(os.path.join(pcap_dir, "m3_dscp_qos.pcap"))
        self.assertEqual(p_dscp["magic"], 0xA1B2C3D4)
        self.assertGreater(p_dscp["tos_counts"].get(0xB8, 0), 0, "m3_dscp_qos.pcap missing TOS=0xb8")
        self.assertGreater(p_dscp["tos_counts"].get(0x00, 0), 0, "m3_dscp_qos.pcap missing TOS=0x00")

        p_e2e = _parse_pcap_independent(os.path.join(pcap_dir, "e2e_integrated.pcap"))
        self.assertEqual(p_e2e["magic"], 0xA1B2C3D4)
        self.assertEqual(p_e2e["mf_count"], 0, "e2e_integrated.pcap has IPv4 fragmentation!")
        self.assertGreater(p_e2e["tos_counts"].get(0xB8, 0), 0, "e2e_integrated.pcap missing DSCP 0xb8")
        self.assertGreater(p_e2e["magic_counts"].get("SE", 0), 0, "e2e_integrated.pcap missing SE packets")
        self.assertGreater(p_e2e["magic_counts"].get("FB", 0), 0, "e2e_integrated.pcap missing FB packets")

    def test_json_summaries_numerical_sanity(self):
        exp_root = os.path.join(REPO_ROOT, "experiments")
        summary_paths = [
            os.path.join(exp_root, sub, "summary.json")
            for sub in ("member1", "member2", "member3", "member4", "member5", "member6", "e2e_integration")
        ]
        for sp in summary_paths:
            with open(sp, "r", encoding="utf-8") as f:
                data = json.load(f)
            nums = _scan_json_numbers(data)
            self.assertGreater(len(nums), 0, f"No numeric values in {sp}")
            for jpath, val in nums:
                self.assertFalse(math.isnan(val), f"NaN found at {sp}:{jpath}")
                self.assertFalse(math.isinf(val), f"Inf found at {sp}:{jpath}")
                lower = jpath.lower()
                if any(tok in lower for tok in ("delay", "latency", "p50", "p95", "p99", "jitter")):
                    self.assertGreaterEqual(val, 0.0, f"Negative delay at {sp}:{jpath}={val}")
                if lower.endswith("fps") or ".decode_fps" in lower or ".fps" in lower:
                    if "fps_send" not in lower:
                        self.assertGreaterEqual(val, 0.0, f"Negative FPS at {sp}:{jpath}={val}")
                        self.assertLessEqual(val, 20.5, f"FPS > 20.5 at {sp}:{jpath}={val}")

        # Member 5: budget_violations == 0
        with open(os.path.join(exp_root, "member5", "summary.json"), "r", encoding="utf-8") as f:
            m5 = json.load(f)
        for name, res in m5["results"].items():
            self.assertEqual(
                res["budget_violations"],
                0,
                f"Member 5 budget_violations != 0 in {name}: {res['budget_violations']}",
            )

        # Member 6: tamper_reject_rate == 1.0 for chacha20
        with open(os.path.join(exp_root, "member6", "summary.json"), "r", encoding="utf-8") as f:
            m6 = json.load(f)
        enc_rows = m6["encryption_privacy"]
        chacha_rows = [r for r in enc_rows if r.get("cipher") == "chacha20"]
        self.assertGreater(len(chacha_rows), 0, "Missing chacha20 row in member6/summary.json")
        for r in chacha_rows:
            self.assertEqual(
                r["tamper_reject_rate"],
                1.0,
                f"Member 6 chacha20 tamper_reject_rate != 1.0: {r}",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
