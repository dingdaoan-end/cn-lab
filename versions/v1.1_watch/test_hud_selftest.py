import subprocess
import sys
from pathlib import Path
import tempfile
import time
import unittest

from PIL import Image


class HudSelfTest(unittest.TestCase):
    def test_selftest_writes_requested_preview_with_gtp_data(self):
        script = Path(__file__).with_name("hr_hud_full.py")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "stage2_hud.png"
            started = time.perf_counter()
            completed = subprocess.run(
                [sys.executable, str(script),
                 "--source", "none", "--hr-source", "sim",
                 "--seed", "20260923", "--selftest",
                 "--selftest-output", str(output)],
                capture_output=True, text=True, timeout=30,
            )
            elapsed = time.perf_counter() - started

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(output.exists())
            self.assertGreater(output.stat().st_size, 0)
            with Image.open(output) as image:
                self.assertEqual(image.size, (640, 480))
            self.assertRegex(completed.stdout, r"GTP frames:\s*[1-9]\d*")
            self.assertLess(elapsed, 5.0)


if __name__ == "__main__":
    unittest.main()
