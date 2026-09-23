"""运行第二阶段五组可复现遥测实验并生成汇报制品。"""

import argparse

import experiment


def main():
    parser = argparse.ArgumentParser(description="第二阶段 GTP 遥测实验")
    parser.add_argument("--output", default="docs/stage2_results")
    parser.add_argument("--seed", type=int, default=20260923)
    parser.add_argument("--samples", type=int, default=300)
    args = parser.parse_args()

    configs = experiment.default_configs(args.samples, args.seed)
    results = [experiment.run_experiment(config) for config in configs]
    paths = experiment.write_artifacts(results, args.output)

    print("scenario              sent delivered lost corrupt reduction crc")
    for result in results:
        row = result["summary"]
        print("{:<22} {:>4} {:>9} {:>4} {:>7} {:>8.2f}% {:>5.1f}%".format(
            row["scenario"], row["packets_sent"],
            row["packets_delivered"], row["packets_lost"],
            row["packets_corrupted"], row["reduction_pct"],
            row["crc_detection_pct"],
        ))
    print("artifacts:")
    for kind, path in paths.items():
        print("  %s: %s" % (kind, path))


if __name__ == "__main__":
    main()
