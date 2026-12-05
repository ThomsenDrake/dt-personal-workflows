"""Regression gate: detection quality on synthetic worlds with planted campaigns.

Control sets are pooled random noted posts, as in production. Thresholds sit below the measured
values (see examples/run_eval.py for the full table) so that a
change that makes detection worse fails CI. Seeds are fixed; worlds are deterministic.
"""
import dataclasses

from worker.cn.analysis import analyze
from worker.cn.evaluation import DETECTED, CampaignSpec, WorldSpec, eval_params, evaluate, synth_world

SEEDS = [11, 12, 13, 14, 15]


def test_default_campaign_recall_and_false_positives():
    r = evaluate(SEEDS)
    assert r["recall"] >= 0.8, r["runs"]
    assert r["false_positive_rate"] <= 0.2, r["runs"]


def test_stealthy_aged_accounts_still_detected():
    r = evaluate(SEEDS, campaign=CampaignSpec(size=10, note_coverage=0.6, burst_minutes=90, history_ratings=200))
    assert r["recall"] >= 0.8, r["runs"]
    assert r["false_positive_rate"] <= 0.2, r["runs"]


def test_organic_fan_brigade_is_not_called_a_campaign():
    spec = WorldSpec(target_fans_per_account=120, target_fan_coverage=0.8)
    p = eval_params()
    flagged = 0
    for seed in SEEDS[:3]:
        bundle, _ = synth_world(seed, spec, None)
        if analyze(bundle, p)["per_handle"]["target0"]["severity"] in ("high", "critical"):
            flagged += 1
    assert flagged == 0


def test_calibration_beats_legacy_score_on_clean_worlds():
    p = eval_params()
    legacy_fp = calibrated_fp = 0
    for seed in SEEDS[:3]:
        bundle, _ = synth_world(seed, None, None)
        calibrated_fp += analyze(bundle, p)["per_handle"]["target0"]["severity"] in DETECTED
        legacy = dataclasses.replace(bundle, controls={})
        legacy_fp += analyze(legacy, p)["per_handle"]["target0"]["severity"] in DETECTED
    assert calibrated_fp < legacy_fp
