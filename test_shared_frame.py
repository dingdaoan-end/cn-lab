"""验证抓拍复用图传线程的最新帧缓存，不会二次打开摄像头。"""

import unittest

import numpy as np

import glasses_main as g


class SharedFrameTests(unittest.TestCase):
    def test_capture_reads_a_copy_of_latest_stream_frame(self):
        source = np.full((24, 32, 3), 127, dtype=np.uint8)
        g.CAMERA_FALLBACK = False
        g._store_latest(source)

        snapshot = g.capture_one_frame("camera")

        self.assertIsNotNone(snapshot)
        self.assertTrue(np.array_equal(snapshot, source))
        snapshot[0, 0, 0] = 0
        self.assertEqual(g.get_latest_frame()[0, 0, 0], 127)


if __name__ == "__main__":
    unittest.main()
