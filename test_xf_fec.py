"""Member 4: VR/XF headers, grouped XOR, crop, timeout, interleave."""

import math
import time
import unittest

import protocol


JPEG = (bytes(range(256)) * 196)[:50000]


def drop_indices(packets, dropped):
    skip = set(dropped)
    return [p for i, p in enumerate(packets) if i not in skip]


class HeaderTests(unittest.TestCase):
    def test_header_sizes_and_magic_distinguish_versions(self):
        self.assertEqual(protocol.HEADER.size, 20)
        self.assertEqual(protocol.XF_HEADER.size, 20)
        self.assertEqual(protocol.HEADER.format, "!2sIHHHQ")
        self.assertEqual(protocol.XF_HEADER.format, "!2sIHHHHIH")
        vr = next(protocol.fragment(1, b"abc", 9, max_datagram=1400))
        xf = protocol.encode_frame(1, JPEG, 9, group_size=4)[-1]
        self.assertEqual(protocol.header_kind(vr), "vr")
        self.assertEqual(protocol.header_kind(xf), "xf")
        self.assertIsNotNone(protocol.parse_header(vr))
        self.assertIsNone(protocol.parse_header(xf))
        self.assertIsNone(protocol.parse_xf_header(vr))
        parsed = protocol.parse_xf_header(xf)
        self.assertEqual(parsed["frame_bytes"], 50000)
        self.assertEqual(parsed["total"], 37)
        self.assertEqual(parsed["group_size"], 4)
        self.assertEqual(parsed["payload_len"], 1380)

    def test_legacy_fragment_roundtrip_unchanged(self):
        raw = b"hello-legacy-frame"
        packets = list(protocol.fragment(7, raw, 123))
        self.assertEqual(len(packets), 1)
        parsed = protocol.defragment(packets[0])
        self.assertEqual(parsed[0], 7)
        self.assertEqual(parsed[5], raw)
        assembler = protocol.FrameAssembler()
        done = assembler.push(packets[0])
        self.assertEqual(done[1], raw)


class CodecTests(unittest.TestCase):
    def test_short_tail_pad_and_frame_bytes_crop(self):
        packets = protocol.encode_frame(3, JPEG, 1, group_size=8)
        source = [p for p in packets if protocol.header_kind(p) == "vr"]
        parity = [p for p in packets if protocol.header_kind(p) == "xf"]
        self.assertEqual(len(source), 37)
        self.assertEqual(len(parity), 5)
        last = protocol.defragment(source[-1])
        self.assertEqual(last[3], 320)  # 50000 - 36*1380; 368 B is the IPv4 packet
        self.assertEqual(len(parity[0]) - protocol.XF_HEADER_SIZE, 1380)
        assembler = protocol.FrameAssembler()
        recovered = None
        # Drop the short tail; XF frame_bytes must crop the recovered 1380 B block.
        for packet in source[:-1] + parity:
            recovered = assembler.push(packet) or recovered
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered[1], JPEG)
        self.assertEqual(len(recovered[1]), 50000)

    def test_every_single_erasure_recovers_and_double_in_group_fails(self):
        for g in (4, 6, 8):
            packets = protocol.encode_frame(11, JPEG, 2, group_size=g)
            n = 37
            k = math.ceil(n / g)
            self.assertEqual(len(packets), n + k)
            for dropped in range(len(packets)):
                assembler = protocol.FrameAssembler()
                done = None
                for packet in drop_indices(packets, [dropped]):
                    done = assembler.push(packet) or done
                self.assertIsNotNone(done, "G=%d drop %d" % (g, dropped))
                self.assertEqual(done[1], JPEG)
            # Two losses inside the first group cannot be repaired.
            assembler = protocol.FrameAssembler()
            done = None
            for packet in drop_indices(packets, [0, 1]):
                done = assembler.push(packet) or done
            self.assertIsNone(done)
            assembler.timeout = 0
            reports = assembler.expire(now=time.time() + 1)
            self.assertEqual(len(reports), 1)
            self.assertGreaterEqual(reports[0]["multi_erasure_groups"], 1)

    def test_interleave_is_round_robin_and_receiver_ignores_order(self):
        plain = protocol.encode_frame(5, JPEG, 3, group_size=4, interleave=False)
        mixed = protocol.encode_frame(5, JPEG, 3, group_size=4, interleave=True)
        self.assertEqual(sorted(plain), sorted(mixed))
        self.assertNotEqual(plain, mixed)
        # First 10 packets of G=4 / K=10 are column 0 of each group:
        # source 0,4,8,...,36 then later columns; parity comes at slot G.
        kinds_seq = []
        for packet in mixed[:10]:
            if protocol.header_kind(packet) == "vr":
                kinds_seq.append(protocol.defragment(packet)[2])
            else:
                kinds_seq.append(("xf", protocol.parse_xf_header(packet)["group_first"]))
        self.assertEqual(kinds_seq, [0, 4, 8, 12, 16, 20, 24, 28, 32, 36])
        assembler = protocol.FrameAssembler()
        done = None
        for packet in mixed:
            done = assembler.push(packet) or done
        self.assertEqual(done[1], JPEG)

    def test_timeout_drops_incomplete_frame(self):
        packets = protocol.encode_frame(9, JPEG, 4, group_size=6)
        assembler = protocol.FrameAssembler(timeout=0.5)
        assembler.push(packets[0], now=100.0)
        self.assertIsNone(assembler.push(packets[1], now=100.1))
        reports = assembler.expire(now=100.7)
        self.assertEqual(len(reports), 1)
        self.assertEqual(assembler.frames, {})
        self.assertEqual(assembler.timed_out, 1)

    def test_last_group_uses_actual_length_not_padding_shards(self):
        packets = protocol.encode_frame(1, JPEG, 0, group_size=4)
        last_parity = protocol.parse_xf_header(
            [p for p in packets if protocol.header_kind(p) == "xf"][-1])
        self.assertEqual(last_parity["group_first"], 36)
        self.assertEqual(last_parity["group_len"], 1)


if __name__ == "__main__":
    unittest.main()
