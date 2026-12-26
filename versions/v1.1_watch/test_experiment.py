import unittest
from pathlib import Path
import json
import subprocess
import sys
import tempfile

import experiment
import gtp


class ImpairedChannelTests(unittest.TestCase):
    def test_lossless_channel_delivers_identical_frame(self):
        channel = experiment.ImpairedChannel(seed=7)

        result = channel.transmit(b"abcdef")

        self.assertEqual(result.frame, b"abcdef")
        self.assertFalse(result.dropped)
        self.assertFalse(result.corrupted)
        self.assertEqual(result.delay_ms, 0.0)

    def test_full_loss_channel_drops_frame(self):
        channel = experiment.ImpairedChannel(loss_rate=1.0, seed=7)

        result = channel.transmit(gtp.encode_hr(90, ts=1000))

        self.assertIsNone(result.frame)
        self.assertTrue(result.dropped)
        self.assertFalse(result.corrupted)

    def test_corruption_changes_payload_and_is_detected_by_crc(self):
        channel = experiment.ImpairedChannel(corruption_rate=1.0, seed=7)
        original = gtp.encode_hr(90, ts=1000)

        result = channel.transmit(original)

        self.assertNotEqual(result.frame, original)
        self.assertTrue(result.corrupted)
        with self.assertRaises(gtp.GTPError):
            gtp.unpack(result.frame)

    def test_delay_stays_inside_configured_range(self):
        channel = experiment.ImpairedChannel(
            delay_min_ms=5.0, delay_max_ms=30.0, seed=7)

        delays = [channel.transmit(b"abcdef").delay_ms for _ in range(20)]

        self.assertTrue(all(5.0 <= delay <= 30.0 for delay in delays))
        self.assertGreater(len(set(delays)), 1)


class ExperimentRunnerTests(unittest.TestCase):
    def test_default_suite_covers_five_stage2_scenarios(self):
        configs = experiment.default_configs(samples=10, seed=7)

        self.assertEqual(
            [config.name for config in configs],
            ["full_stream", "delta_throttle", "packet_loss",
             "bit_errors", "mixed_degradation"],
        )

    def test_lossless_experiment_delivers_every_sent_packet(self):
        config = experiment.ExperimentConfig(
            name="lossless", samples=50, throttle=False, seed=7)

        summary = experiment.run_experiment(config)["summary"]

        self.assertEqual(summary["packets_sent"], 50)
        self.assertEqual(summary["packets_delivered"], 50)
        self.assertEqual(summary["delivery_rate_pct"], 100.0)
        self.assertEqual(summary["crc_detection_pct"], 0.0)

    def test_crc_detects_every_injected_corruption(self):
        config = experiment.ExperimentConfig(
            name="corrupt", samples=20, throttle=False,
            corruption_rate=1.0, seed=7)

        summary = experiment.run_experiment(config)["summary"]

        self.assertEqual(summary["packets_corrupted"], 20)
        self.assertEqual(summary["packets_rejected_crc"], 20)
        self.assertEqual(summary["crc_detection_pct"], 100.0)

    def test_throttle_sends_fewer_packets_than_full_stream(self):
        full = experiment.run_experiment(experiment.ExperimentConfig(
            name="full", samples=300, throttle=False, seed=7))["summary"]
        reduced = experiment.run_experiment(experiment.ExperimentConfig(
            name="reduced", samples=300, throttle=True, seed=7))["summary"]

        self.assertLess(reduced["packets_sent"], full["packets_sent"])
        self.assertGreater(reduced["reduction_pct"], 0.0)

    def test_degraded_experiment_reports_loss_bytes_and_latency(self):
        config = experiment.ExperimentConfig(
            name="degraded", samples=100, throttle=False,
            loss_rate=0.2, delay_min_ms=5.0, delay_max_ms=30.0, seed=7)

        summary = experiment.run_experiment(config)["summary"]

        self.assertGreater(summary["packets_lost"], 0)
        self.assertEqual(
            summary["packets_sent"],
            summary["packets_lost"] + summary["packets_delivered"],
        )
        self.assertGreater(summary["bytes_sent"], 0)
        self.assertGreaterEqual(summary["mean_latency_ms"], 5.0)
        self.assertLessEqual(summary["p95_latency_ms"], 30.0)

    def test_same_seed_produces_identical_summary(self):
        config = experiment.ExperimentConfig(
            name="repeat", samples=100, throttle=True,
            loss_rate=0.1, corruption_rate=0.05,
            delay_min_ms=5.0, delay_max_ms=30.0, seed=7)

        first = experiment.run_experiment(config)["summary"]
        second = experiment.run_experiment(config)["summary"]

        self.assertEqual(first, second)

    def test_write_artifacts_creates_csv_json_and_png(self):
        result = experiment.run_experiment(experiment.ExperimentConfig(
            name="artifact", samples=20, throttle=True, seed=7))

        with tempfile.TemporaryDirectory() as tmp:
            paths = experiment.write_artifacts([result], tmp)

            self.assertEqual(set(paths), {"csv", "json", "png"})
            self.assertTrue(all(Path(path).stat().st_size > 0
                                for path in paths.values()))
            payload = json.loads(Path(paths["json"]).read_text("utf-8"))
            self.assertEqual(payload["seed"], 7)
            self.assertEqual(payload["scenarios"][0]["scenario"], "artifact")

    def test_cli_writes_complete_default_suite(self):
        script = Path(__file__).with_name("run_stage2_experiment.py")
        with tempfile.TemporaryDirectory() as tmp:
            completed = subprocess.run(
                [sys.executable, str(script), "--output", tmp,
                 "--seed", "7", "--samples", "20"],
                capture_output=True, text=True, timeout=30,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(
                (Path(tmp) / "stage2_experiment_summary.json")
                .read_text("utf-8"))
            self.assertEqual(len(payload["scenarios"]), 5)


if __name__ == "__main__":
    unittest.main()
