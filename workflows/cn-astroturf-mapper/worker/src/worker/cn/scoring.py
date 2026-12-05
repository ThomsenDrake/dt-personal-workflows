"""Per-handle metrics and their calibration against matched control sets of noted tweets."""
from __future__ import annotations

from collections import defaultdict
from typing import Optional

from . import detectors as d

METRIC_WEIGHTS = {
    "sync_cluster_excess": 0.2,
    "max_cluster_size": 0.1,
    "direction_cluster_max": 0.1,
    "lockstep_share": 0.1,
    "significant_bursts_per_note": 0.15,
    "sync_burst_groups": 0.1,
    "lost_helpful_rate": 0.1,
    "concentrated_rater_share": 0.2,
}
CLUSTER_METRICS = ("max_cluster_size", "direction_cluster_max", "lockstep_share")
FAMILY_POINTS = {"cluster": 0, "sync_corating": 2, "bursts": 1, "outcome": 1, "concentration": 1}
METRIC_FAMILIES = {
    "max_cluster_size": "cluster",
    "direction_cluster_max": "cluster",
    "lockstep_share": "cluster",
    "sync_cluster_excess": "sync_corating",
    "significant_bursts_per_note": "bursts",
    "sync_burst_groups": "bursts",
    "lost_helpful_rate": "outcome",
    "concentrated_rater_share": "concentration",
}
METRIC_FLOORS = {
    "sync_cluster_excess": 3,
    "max_cluster_size": 6,
    "direction_cluster_max": 6,
    "lockstep_share": 0.05,
    "significant_bursts_per_note": 0.1,
    "sync_burst_groups": 2,
    "lost_helpful_rate": 0.1,
    "concentrated_rater_share": 0.05,
}


def core_metrics(notes: list, ratings_by_note: dict, status_by_note: dict, rater_totals: Optional[dict], p) -> dict:
    """Scalar metrics for one set of noted tweets (a target handle or one control set). Higher is
    more suspicious. concentrated_rater_share is None when rater totals are unavailable."""
    note_ids = {n["noteId"] for n in notes}
    note_class = {n["noteId"]: n.get("classification") for n in notes}
    rbn = {nid: rs for nid, rs in ratings_by_note.items() if nid in note_ids}
    rater_notes = defaultdict(set)
    for nid, rs in rbn.items():
        for r in rs:
            if r.get("participantId"):
                rater_notes[r["participantId"]].add(nid)
    rater_note_dir = d.build_rater_note_direction(rbn)
    clusters = d.find_corating_clusters(rater_notes, p.min_co_rating_overlap, p.min_cluster_size, p.min_notes_for_rater)
    dclusters = d.find_direction_clusters(rater_note_dir, p.min_co_rating_overlap, p.min_cluster_size, p.min_notes_for_rater)
    sclusters = d.find_sync_corating_clusters(rbn, p.co_rating_window_minutes * 60000, p.min_sync_overlap,
                                              p.min_sync_shared_notes, 2, p.min_notes_for_rater)
    snull = d.sync_corating_null(rbn, p.co_rating_window_minutes * 60000, p.min_sync_overlap,
                                 p.min_sync_shared_notes, p.min_notes_for_rater, p.sync_null_permutations)
    sync_max = max((c["size"] for c in sclusters), default=0)
    sync_excess = max(0, sync_max - max(snull, default=0)) if sync_max >= p.min_cluster_size else 0
    lock = d.direction_lockstep(rater_note_dir, {}, min_ratings=p.direction_min_ratings,
                                one_sided_threshold=p.direction_one_sided_threshold, max_rows=0)
    status = {k: v for k, v in (status_by_note or {}).items() if k in note_ids}
    bursts = d.detect_bursts(rbn, p.burst_window_minutes * 60000, p.burst_min_ratings, p.burst_one_sided_ratio,
                             max_p_value=p.burst_max_p_value, status_by_note=status, note_class=note_class,
                             post_display_ms=int(p.post_display_hours * 3600000))
    sync = d.synchronized_bursts(rbn, {}, p.burst_window_minutes * 60000, p.burst_min_ratings, p.burst_one_sided_ratio,
                                 min_shared_raters=p.sync_burst_min_shared_raters, max_rows=0)
    flips = d.detect_status_flips(status, note_class)
    conc_share = None
    if rater_totals is not None:
        conc = d.rater_concentration(rater_notes, rater_totals, {}, p.concentration_threshold, p.concentration_min_ratings, 0)
        if conc["summary"]["raters_evaluated"]:
            conc_share = conc["summary"]["raters_flagged"] / conc["summary"]["raters_evaluated"]
        else:
            conc_share = 0.0
    n_notes = max(len(note_ids), 1)
    evaluated = lock["summary"]["raters_evaluated"]
    return {
        "notes": len(note_ids),
        "raters": len(rater_notes),
        "max_cluster_size": max((c["size"] for c in clusters), default=0),
        "direction_cluster_max": max((c["size"] for c in dclusters), default=0),
        "sync_cluster_excess": sync_excess,
        "lockstep_share": round(lock["summary"]["flagged_raters"] / evaluated, 4) if evaluated else 0.0,
        "significant_bursts_per_note": round(sum(1 for b in bursts if not b.get("post_display")) / n_notes, 4),
        "sync_burst_groups": sync["summary"]["sync_groups_flagged"],
        "lost_helpful_rate": round(sum(1 for f in flips if f["kind"] == "lost_helpful") / n_notes, 4),
        "concentrated_rater_share": round(conc_share, 4) if conc_share is not None else None,
    }


def tail_p_value(value: Optional[float], controls: list) -> Optional[float]:
    """Empirical upper-tail p-value (1 + #{control >= value}) / (K + 1); 1.0 for a zero value."""
    vals = [c for c in controls if c is not None]
    if value is None or not vals:
        return None
    if not value:
        return 1.0
    return (1 + sum(1 for c in vals if c >= value)) / (len(vals) + 1)


def strongly_exceeds(value: Optional[float], controls: list, min_lift: float = 1.5, floor: float = 0.0) -> bool:
    vals = [c for c in controls if c is not None]
    if not value or not vals or value < floor:
        return False
    if value <= max(vals):
        return False
    mean = sum(vals) / len(vals)
    return mean == 0 or value >= min_lift * mean


def severity_from_families(families) -> str:
    points = sum(FAMILY_POINTS[f] for f in families)
    if points >= 4:
        return "critical"
    if points == 3:
        return "high"
    if points == 2:
        return "medium"
    return "low" if points == 1 else "none"


def calibrate(target: dict, controls: list, viewpoint_explained: bool = False, min_notes: int = 5) -> dict:
    """Compare a handle's metrics with the same metrics on matched control sets of noted tweets.

    A metric strongly exceeds when it is at least its absolute floor (METRIC_FLOORS), above every
    control set, and at least 1.5x the control mean. Metrics that share inputs form one family
    (METRIC_FAMILIES), so correlated metrics count once, and each family adds FAMILY_POINTS.
    Under the null each family beats all K controls with probability about 1/(K+1), so medium
    needs two independent families (about C(4,2)/(K+1)^2, 1.4% with 20 controls) or the
    synchronized co-rating family, which is already tested against its own permutation null.
    Points: 4+ critical, 3 high, 2 medium, 1 low, 0 none. The cluster family scores no points and
    is reported as context only: control sets pool noted
    posts from unrelated accounts and have no shared audience, so any account with a fan base
    beats them on plain co-rating clusters and lockstep. Cluster metrics are also not counted
    when the target's clusters are explained by the viewpoint model. Fewer than min_notes noted tweets caps
    severity at low. The 0-100 score is a weighted mean of per-metric exceedance (1 when counted,
    otherwise half the distance of p below 0.5), so a typical account scores near 0."""
    components = {}
    strong = 0
    families = set()
    acc = total_w = 0.0
    for metric, w in METRIC_WEIGHTS.items():
        tv = target.get(metric)
        cvals = [c.get(metric) for c in controls]
        p_val = tail_p_value(tv, cvals)
        if p_val is None:
            components[metric] = {"value": tv, "p_value": None, "control_mean": None, "control_max": None,
                                  "lift": None, "strongly_exceeds": False}
            continue
        known = [v for v in cvals if v is not None]
        cmean = sum(known) / len(known)
        exceeds = strongly_exceeds(tv, known, floor=METRIC_FLOORS.get(metric, 0.0))
        counted = exceeds and not (viewpoint_explained and metric in CLUSTER_METRICS)
        strong += int(counted)
        if counted:
            families.add(METRIC_FAMILIES[metric])
        e = 1.0 if counted else max(0.0, (0.5 - p_val) / 0.5) * 0.5
        acc += w * e
        total_w += w
        components[metric] = {
            "value": tv,
            "p_value": round(p_val, 4),
            "control_mean": round(cmean, 4),
            "control_max": max(known),
            "lift": round(tv / cmean, 3) if cmean else None,
            "family": METRIC_FAMILIES[metric],
            "strongly_exceeds": exceeds,
            "counted": counted,
        }
    score = round(100.0 * acc / total_w, 1) if total_w else None
    severity = severity_from_families(families) if total_w else "unknown"
    low_evidence = target.get("notes", 0) < min_notes
    if low_evidence and severity in ("medium", "high", "critical"):
        severity = "low"
    return {
        "calibrated": True,
        "coordination_score": score,
        "severity": severity,
        "metrics_strongly_exceeding": strong,
        "families_strongly_exceeding": sorted(families),
        "low_evidence": low_evidence,
        "controls_used": len(controls),
        "viewpoint_adjusted": viewpoint_explained,
        "components": components,
    }


def uncalibrated(n_notes: int, clusters: list, bursts: list, flips: list, vector_hits: dict, reason: str) -> dict:
    score, severity = d.score_handle(n_notes, clusters, bursts, flips, vector_hits)
    return {
        "calibrated": False,
        "reason": reason,
        "coordination_score": score,
        "severity": severity if n_notes else "none",
        "low_evidence": n_notes < 5,
        "controls_used": 0,
        "components": {},
    }
