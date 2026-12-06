"""Measure detection quality on synthetic worlds with planted campaigns.

Usage (from workflows/cn-astroturf-mapper/worker):
    uv run python ../examples/run_eval.py            # 10 seeds per scenario
    uv run python ../examples/run_eval.py 25

Prints recall (planted campaign found at medium+ severity and recovered as a cluster) and the
false-positive rate (clean world rated medium+) per scenario, plus the legacy uncalibrated score's
false-positive rate on the same clean worlds.
"""
import dataclasses
import sys

from worker.cn.analysis import analyze
from worker.cn.evaluation import DETECTED, CampaignSpec, WorldSpec, eval_params, evaluate, synth_world

SCENARIOS = [
    ("default campaign", WorldSpec(), CampaignSpec()),
    ("organic fan brigade on the target", WorldSpec(target_fans_per_account=120, target_fan_coverage=0.8), CampaignSpec()),
    ("stealthy aged accounts", WorldSpec(), CampaignSpec(size=10, note_coverage=0.6, burst_minutes=90, history_ratings=200)),
    ("small slow campaign", WorldSpec(), CampaignSpec(size=8, note_coverage=0.5, burst_minutes=25, history_ratings=10)),
]


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    seeds = list(range(1, n + 1))
    p = eval_params()
    print("| scenario | recall | false positives | legacy false positives |")
    print("|---|---|---|---|")
    for name, spec, camp in SCENARIOS:
        r = evaluate(seeds, spec, camp, p)
        legacy = sum(analyze(dataclasses.replace(synth_world(s, spec, None)[0], controls={}), p)["per_handle"]["target0"]["severity"]
                     in DETECTED for s in seeds) / len(seeds)
        print(f"| {name} | {r['recall']:.2f} | {r['false_positive_rate']:.2f} | {legacy:.2f} |")


if __name__ == "__main__":
    main()
