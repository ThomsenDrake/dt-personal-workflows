"""New detectors, the viewpoint model, control calibration, citations, trimming and run history."""
import random

from worker.cn import detectors as d
from worker.cn import history, report, scoring
from worker.cn.analysis import analyze, known_finding_ids
from worker.cn.evaluation import CampaignSpec, eval_params, synth_world
from worker.cn.graph import similar_pairs
from worker.cn.models import AstroturfMapperInput
from worker.cn.viewpoint import fit_viewpoint

MIS = d.MISLEADING


def test_flip_read_from_single_status_row_columns():
    rows = {
        "lost": {"firstNonNMRStatus": d.CRH, "currentStatus": d.NMR, "mostRecentNonNMRStatus": d.CRH,
                 "timestampMillisOfCurrentStatus": 99},
        "kept": {"firstNonNMRStatus": d.CRH, "currentStatus": d.CRH, "mostRecentNonNMRStatus": d.CRH},
        "gained": {"firstNonNMRStatus": d.CRNH, "currentStatus": d.CRH},
        "never": {"firstNonNMRStatus": "", "currentStatus": d.NMR},
    }
    flips = {f["noteId"]: f for f in d.detect_status_flips(rows, {"lost": MIS, "gained": MIS})}
    assert set(flips) == {"lost", "gained"}
    assert flips["lost"]["kind"] == "lost_helpful" and flips["lost"]["stance"] == "pro_target"
    assert flips["gained"]["stance"] == "anti_target"
    assert flips["lost"]["finding_id"] == "F-lost-lost_helpful"


def test_note_stance_depends_on_classification():
    assert d.note_stance(MIS, "not_helpful") == "pro_target"
    assert d.note_stance(MIS, "helpful") == "anti_target"
    assert d.note_stance(d.NOT_MISLEADING, "helpful") == "pro_target"
    assert d.note_stance(None, "helpful") == "unknown"


def test_burst_inside_busy_period_is_not_significant():
    busy = [{"createdAtMillis": i * 60_000, "helpfulness": "HELPFUL" if i % 2 else "NOT_HELPFUL"} for i in range(240)]
    window = [{"createdAtMillis": 120 * 60_000 + i * 1000, "helpfulness": "HELPFUL"} for i in range(8)]
    quiet = [{"createdAtMillis": 3 * 86_400_000 + i * 1000, "helpfulness": "HELPFUL"} for i in range(8)]
    out = d.detect_bursts({"busy": busy + window, "quiet": quiet}, 30 * 60_000, 8, 0.8, max_p_value=0.001)
    assert [b["noteId"] for b in out] == ["quiet"]
    assert out[0]["p_value"] < 0.001


def test_burst_right_after_display_is_marked_post_display():
    rs = [{"createdAtMillis": 10_000 + i * 1000, "helpfulness": "HELPFUL"} for i in range(10)]
    status = {"n": {"timestampMillisOfFirstNonNMRStatus": 5_000}}
    out = d.detect_bursts({"n": rs}, 60_000, 8, 0.8, status_by_note=status, post_display_ms=3_600_000)
    assert out[0]["post_display"] is True


def test_lsh_path_matches_exact_on_dense_input():
    rng = random.Random(4)
    notes = [f"n{i}" for i in range(40)]
    sets = {f"r{i}": set(rng.sample(notes, 8)) for i in range(200)}
    planted = set(notes[:10])
    for i in range(12):
        sets[f"c{i}"] = set(planted)
    exact, m1 = similar_pairs(sets, 0.6)
    lsh, m2 = similar_pairs(sets, 0.6, pair_budget=10)
    assert (m1, m2) == ("exact", "minhash_lsh")
    planted_pairs = {(a, b) for a, b, _ in exact if a.startswith("c") and b.startswith("c")}
    assert planted_pairs <= {(a, b) for a, b, _ in lsh}


def test_sync_clusters_link_simultaneous_raters_not_hours_apart():
    rbn = {}
    rng = random.Random(7)
    for k in range(5):
        base = k * 86_400_000
        trigger = base + rng.randint(1, 20) * 3_600_000
        rows = [{"participantId": "early", "createdAtMillis": base, "helpfulness": "NOT_HELPFUL"}]
        rows += [{"participantId": f"c{i}", "createdAtMillis": trigger + i * 30_000, "helpfulness": "NOT_HELPFUL"} for i in range(6)]
        rows += [{"participantId": f"o{i}", "createdAtMillis": base + (i + 1) * 5 * 3_600_000 + k * 7_000_000,
                  "helpfulness": "NOT_HELPFUL"} for i in range(6)]
        rbn[f"n{k}"] = rows
    clusters = d.find_sync_corating_clusters(rbn, 30 * 60_000, 0.3, 3, 5, 3)
    assert len(clusters) == 1
    assert set(clusters[0]["member_participant_ids"]) == {f"c{i}" for i in range(6)}
    null = d.sync_corating_null(rbn, 30 * 60_000, 0.3, 3, 3, permutations=10)
    assert max(null) < clusters[0]["size"]


def test_rater_concentration_flags_thin_history_accounts():
    rater_notes = {"sock": {"n1", "n2", "n3"}, "organic": {"n1", "n2", "n3"}, "unknown": {"n1", "n2", "n3"}}
    out = d.rater_concentration(rater_notes, {"sock": 4, "organic": 300}, {"n1": "h", "n2": "h", "n3": "h"}, 0.5, 3)
    assert out["flagged_participant_ids"] == ["sock"]
    assert out["summary"]["raters_without_totals"] == 1
    assert out["per_handle"] == {"h": 1}


def test_tag_lockstep_lift_over_random_pairs():
    rbn = {}
    for k in range(4):
        rows = [{"participantId": f"c{i}", "createdAtMillis": 0, "helpfulness": "NOT_HELPFUL", "tags": 0b101} for i in range(5)]
        rows += [{"participantId": f"o{i}", "createdAtMillis": 0, "helpfulness": "NOT_HELPFUL", "tags": 1 << (i % 7)} for i in range(20)]
        rbn[f"n{k}"] = rows
    rater_notes = {}
    for nid, rows in rbn.items():
        for r in rows:
            rater_notes.setdefault(r["participantId"], set()).add(nid)
    out = d.tag_lockstep([{"cluster_id": "C-1", "member_participant_ids": [f"c{i}" for i in range(5)]}], rater_notes, rbn)
    row = out["rows"][0]
    assert row["identical_tag_rate"] == 1.0
    assert row["lift"] > 2


def test_viewpoint_model_recovers_two_factions():
    rng = random.Random(1)
    triples = []
    side = {f"r{i}": (1 if i % 2 else -1) for i in range(60)}
    for n in range(40):
        f_n = 1 if n % 2 else -1
        for r, v in side.items():
            if rng.random() < 0.5:
                triples.append((r, f"n{n}", 1.0 if v * f_n > 0 else 0.0))
    model = fit_viewpoint(triples)
    pos = [model["rater_factor"][r] for r, v in side.items() if v > 0]
    neg = [model["rater_factor"][r] for r, v in side.items() if v < 0]
    assert (min(pos) > max(neg)) or (max(pos) < min(neg))
    assert model["rmse"] < 0.3


def test_aged_sockpuppets_are_not_explained_by_viewpoint():
    camp = CampaignSpec(size=10, note_coverage=0.6, burst_minutes=90, history_ratings=200)
    bundle, truth = synth_world(1, None, camp)
    f = analyze(bundle, eval_params())
    rows = {r["cluster_id"]: r for r in f["vectors"]["viewpoint_adjustment"]["rows"]}
    sync = f["vectors"]["synchronized_corating"]["clusters"]
    campaign = [c for c in sync if set(c["member_participant_ids"]) <= truth["campaign_ids"]]
    assert campaign
    for c in campaign:
        assert rows[c["cluster_id"]]["explained_by_viewpoint"] is False
        assert rows[c["cluster_id"]]["excess_residual_agreement"] > 0.5


def test_calibration_typical_handle_is_none_or_low_and_outlier_is_flagged():
    controls = [{"notes": 10, **{m: random.Random(i).random() for m in scoring.METRIC_WEIGHTS}} for i in range(20)]
    typical = {"notes": 10, **{m: 0.5 for m in scoring.METRIC_WEIGHTS}}
    outlier = {"notes": 10, **{m: 10.0 for m in scoring.METRIC_WEIGHTS}}
    assert scoring.calibrate(typical, controls)["severity"] in ("none", "low")
    hot = scoring.calibrate(outlier, controls)
    assert hot["severity"] == "critical" and hot["coordination_score"] == 100.0
    small = scoring.calibrate({**outlier, "notes": 2}, controls)
    assert small["severity"] == "low" and small["low_evidence"] is True
    vp = scoring.calibrate({"notes": 10, **{m: 0.0 for m in scoring.METRIC_WEIGHTS}, "max_cluster_size": 5.0,
                            "direction_cluster_max": 5.0}, controls, viewpoint_explained=True)
    assert vp["metrics_strongly_exceeding"] == 0


def test_severity_counts_independent_families_not_correlated_metrics():
    zero = [{"notes": 10, **{m: 0.0 for m in scoring.METRIC_WEIGHTS}} for _ in range(20)]
    base = {"notes": 10, **{m: 0.0 for m in scoring.METRIC_WEIGHTS}}
    cluster_only = scoring.calibrate({**base, "max_cluster_size": 40, "direction_cluster_max": 40,
                                      "lockstep_share": 0.5}, zero)
    assert cluster_only["severity"] == "none"
    assert cluster_only["families_strongly_exceeding"] == ["cluster"]
    one_rare_event = scoring.calibrate({**base, "sync_burst_groups": 1, "lost_helpful_rate": 0.05}, zero)
    assert one_rare_event["severity"] == "none"
    bursts_only = scoring.calibrate({**base, "sync_burst_groups": 3, "significant_bursts_per_note": 0.5}, zero)
    assert bursts_only["severity"] == "low"
    assert scoring.calibrate({**base, "sync_cluster_excess": 5}, zero)["severity"] == "medium"
    assert scoring.calibrate({**base, "sync_cluster_excess": 5, "lost_helpful_rate": 0.3}, zero)["severity"] == "high"


def test_v3_cohorts_off_without_a_creation_time_column():
    bundle, _ = synth_world(3, None, None)
    bundle.enrollment = {pid: {"timestampOfLastStateChange": 1} for pid in bundle.enrollment}
    f = analyze(bundle, eval_params(vectors={"enrollment_cohorts": True, "global_clusters": False}))
    v3 = f["vectors"]["enrollment_cohorts"]
    assert v3["unavailable"] is True
    assert "creation time" in v3["reason"]


def test_planted_campaign_is_critical_and_cited_findings_are_known():
    bundle, truth = synth_world(5, None, CampaignSpec())
    f = analyze(bundle, eval_params())
    ph = f["per_handle"]["target0"]
    assert ph["severity"] in ("high", "critical")
    assert ph["score"]["calibrated"] is True
    known = known_finding_ids(report.trim_for_result(f, 200))
    assert "H-target0" in known and any(k.startswith("Y-") for k in known)
    ids = [c["finding_id"] for c in f["vectors"]["synchronized_corating"]["clusters"]]
    assessment = {"per_handle": [{"handle": "target0", "targeted": True, "summary": "",
                                  "evidence": [{"claim": "ok", "finding_ids": ids[:1]},
                                               {"claim": "bad", "finding_ids": ["Y-nope"]},
                                               {"claim": "none", "finding_ids": []}],
                                  "recommended_actions": []}], "vectors": {}}
    out, stats = report.validate_assessment(assessment, known, {"target0": {"severity": "critical", "coordination_score": 90}})
    assert stats == {"claims": 3, "dropped": 2, "dropped_examples": stats["dropped_examples"]}
    assert out["per_handle"][0]["targeted"] is True
    assert out["per_handle"][0]["severity"] == "critical"


def test_uncited_targeted_verdict_is_reverted():
    assessment = {"per_handle": [{"handle": "h", "targeted": True, "summary": "", "evidence": [
        {"claim": "x", "finding_ids": ["nope"]}], "recommended_actions": []}]}
    out, _ = report.validate_assessment(assessment, {"H-h"}, {"h": {"severity": "low", "coordination_score": 1}})
    assert out["per_handle"][0]["targeted"] is False
    assert "verdict_note" in out["per_handle"][0]


def test_trim_caps_member_lists_and_keeps_totals():
    cluster = {"cluster_id": "C-1", "size": 120, "member_participant_ids": [f"p{i}" for i in range(120)], "notes_covered": ["n"]}
    f = {"per_handle": {"h": {"clusters": [cluster], "bursts": [], "status_flips": []}}, "all_clusters": [cluster],
         "bursts": [], "flips": [], "notes": [], "vectors": {"synchronized_corating": {"clusters": [cluster]}}}
    t = report.trim_for_result(f, 10)
    assert len(t["all_clusters"][0]["member_participant_ids"]) == report.MAX_MEMBERS_IN_RESULT
    assert t["all_clusters"][0]["members_total"] == 120
    assert len(t["vectors"]["synchronized_corating"]["clusters"][0]["member_participant_ids"]) == report.MAX_MEMBERS_IN_RESULT
    assert len(f["all_clusters"][0]["member_participant_ids"]) == 120
    assert t["per_handle"]["h"]["cluster_ids"] == ["C-1"] and "clusters" not in t["per_handle"]["h"]


def test_trim_fits_a_large_result_into_the_payload_budget():
    pid = lambda i: f"{i:064X}"
    clusters = [{"cluster_id": f"C-{k}", "size": 300, "member_participant_ids": [pid(k * 1000 + i) for i in range(300)],
                 "notes_covered": [str(10 ** 18 + i) for i in range(300)]} for k in range(200)]
    f = {"per_handle": {h: {"clusters": clusters, "bursts": [], "status_flips": [],
                            "note_ids": [str(10 ** 18 + i) for i in range(20000)],
                            "noted_tweet_ids": [str(10 ** 18 + i) for i in range(20000)]} for h in ("a", "b", "c")},
         "all_clusters": clusters, "bursts": [], "flips": [], "notes": [],
         "vectors": {"synchronized_corating": {"clusters": clusters}, "direction_lockstep": {"direction_clusters": clusters}}}
    assert report.result_size(f) > 10_000_000
    t = report.trim_for_result(f, 200)
    assert report.result_size(t) <= report.RESULT_BUDGET_BYTES
    assert t["result_trim"]["within_budget"] is True
    assert t["per_handle"]["a"]["note_ids_count"] == 20000


def test_history_diff_detects_new_clusters_and_severity_increase(tmp_path):
    def findings(sev, members):
        return {"per_handle": {"h": {"severity": sev, "coordination_score": 10.0, "notes_on_their_posts": 3,
                                     "note_ids": ["n1"], "clusters": [{"cluster_id": "C-a"}]}},
                "all_clusters": [{"cluster_id": "C-a", "member_participant_ids": members}], "vectors": {}}

    first = history.record(findings("low", ["a", "b", "c"]), {"run_id": "1", "recorded_at": "2026-01-01T00:00:00"}, root=str(tmp_path))
    assert first["h"]["first_run"] is True
    same = history.record(findings("low", ["a", "b", "c"]), {"run_id": "2", "recorded_at": "2026-01-02T00:00:00"}, root=str(tmp_path))
    assert same["h"]["new_clusters"] == [] and same["h"]["severity_change"] is None
    worse = history.record(findings("high", ["x", "y", "z"]), {"run_id": "3", "recorded_at": "2026-01-03T00:00:00"}, root=str(tmp_path))
    assert worse["h"]["new_clusters"] == ["C-a"]
    assert worse["h"]["severity_increased"] is True
    lines = history.alerts_for(findings("high", ["x"]), worse, "medium", True)
    assert len(lines) == 1 and "@h" in lines[0] and "x" not in lines[0].split("clusters:")[0][:3]
    assert history.alerts_for(findings("low", ["x"]), worse, "medium", True) == []


def test_history_is_idempotent_per_run_and_namespaced(tmp_path):
    def findings(sev, members):
        return {"per_handle": {"h": {"severity": sev, "coordination_score": 10.0, "notes_on_their_posts": 3,
                                     "note_ids": ["n1"], "clusters": [{"cluster_id": "C-a"}]}},
                "all_clusters": [{"cluster_id": "C-a", "member_participant_ids": members}], "vectors": {}}

    root = str(tmp_path)
    history.record(findings("low", ["a", "b", "c"]), {"run_id": "1"}, root=root, namespace="watch")
    meta = {"run_id": "2", "recorded_at": "2026-01-02T00:00:00"}
    summaries, first_try = history.changes(findings("high", ["x", "y", "z"]), meta, root=root, namespace="watch")
    assert history.commit(summaries, root=root, namespace="watch") == 1
    _, retry = history.changes(findings("high", ["x", "y", "z"]), meta, root=root, namespace="watch")
    assert retry == first_try and retry["h"]["severity_increased"] is True
    assert history.commit(summaries, root=root, namespace="watch") == 0
    assert history.load_latest("h", root, "watch")["run_id"] == "2"
    assert history.load_latest("h", root, "adhoc") is None
    _, adhoc = history.changes(findings("high", ["x", "y", "z"]), {"run_id": "3"}, root=root, namespace="adhoc")
    assert adhoc["h"]["first_run"] is True


def test_mapper_input_defaults():
    p = AstroturfMapperInput(target_handles=["a"])
    assert p.handle_source == "xmd"
    assert p.control_sets == 20
    assert p.vectors["synchronized_corating"] is True
