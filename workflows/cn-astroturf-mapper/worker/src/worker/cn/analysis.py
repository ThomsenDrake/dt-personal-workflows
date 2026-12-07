"""Coordination analysis over one data bundle: every detector, the viewpoint model and the
control-calibrated per-handle scores. Pure: all data arrives in the bundle."""
from __future__ import annotations

import hashlib
import random
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

from . import detectors as d
from . import scoring
from .models import AstroturfMapperInput, vector_enabled
from .viewpoint import HCODE_VALUE, RATING_VALUE, cluster_viewpoint_metrics, fit_viewpoint_from_history


@dataclass
class ControlSet:
    notes: list
    ratings_by_note: dict
    status_by_note: dict = field(default_factory=dict)
    rater_totals: Optional[dict] = None


@dataclass
class DataBundle:
    targets: list
    notes: list
    ratings_by_note: dict
    status_by_note: dict = field(default_factory=dict)
    enrollment: dict = field(default_factory=dict)
    enrollment_has_creation_time: bool = False
    rater_totals: Optional[dict] = None
    rater_histories: dict = field(default_factory=dict)
    global_membership: Optional[dict] = None
    controls: dict = field(default_factory=dict)
    control_provider: Optional[Callable[[str, list], Iterable[ControlSet]]] = None
    ratings_available: bool = True
    status_available: bool = True
    enrollment_available: bool = True
    rater_first_rating: dict = field(default_factory=dict)


def _cap(rows: list, n: int) -> list:
    return rows[:n] if n >= 0 else rows


def _short(pid: str) -> str:
    return (pid or "")[:12]


def _assign_vector_ids(vectors: dict) -> None:
    prefixes = {
        "cross_handle_rater_map": ("rows", "X", "participantId"),
        "direction_lockstep": ("rows", "L", "participantId"),
        "enrollment_cohorts": ("rows", "E", "creation_day_utc"),
        "rater_concentration": ("rows", "K", "participantId"),
    }
    for name, (key, prefix, field_name) in prefixes.items():
        for row in (vectors.get(name) or {}).get(key) or []:
            row["finding_id"] = f"{prefix}-{_short(str(row.get(field_name)))}"
    v4 = vectors.get("note_author_coordination") or {}
    for row in v4.get("multi_handle_authors") or []:
        row["finding_id"] = f"A-{_short(row['participantId'])}"
    for row in v4.get("duplicate_summary_pairs") or []:
        row["finding_id"] = f"AD-{'-'.join(row['noteIds'])}"
    for row in (vectors.get("synchronized_bursts") or {}).get("rows") or []:
        row["finding_id"] = f"S-{row['window_start_ms']}"
    for row in (vectors.get("global_clusters") or {}).get("rows") or []:
        row["finding_id"] = row["cluster_id"]


def _viewpoint_triples(ratings_by_note: dict, histories: dict) -> tuple[list, list]:
    """(history triples outside the target notes, target triples)."""
    target = []
    for nid, rs in ratings_by_note.items():
        for r in rs:
            pid = r.get("participantId")
            if pid:
                target.append((pid, nid, RATING_VALUE[d._note_direction(r.get("helpfulness") or "")]))
    history = []
    for pid, rows in histories.items():
        for nid, code in rows:
            if code in HCODE_VALUE and nid not in ratings_by_note:
                history.append((pid, nid, HCODE_VALUE[code]))
    return history, target


def analyze(bundle: DataBundle, p: AstroturfMapperInput) -> dict:
    max_rows = p.max_vector_rows_in_result
    tweet_to_handle = {}
    for t in bundle.targets:
        for tid in t.get("tweet_ids") or []:
            tweet_to_handle[tid] = t["handle"]
    notes = bundle.notes
    note_handle = {n["noteId"]: tweet_to_handle.get(n["tweetId"], "unknown") for n in notes}
    note_class = {n["noteId"]: n.get("classification") for n in notes}
    ratings_by_note = bundle.ratings_by_note
    status_by_note = bundle.status_by_note

    rater_notes = defaultdict(set)
    for nid, rs in ratings_by_note.items():
        for r in rs:
            if r.get("participantId"):
                rater_notes[r["participantId"]].add(nid)
    rater_note_dir = d.build_rater_note_direction(ratings_by_note)

    clusters = d.find_corating_clusters(rater_notes, p.min_co_rating_overlap, p.min_cluster_size, p.min_notes_for_rater)
    window_ms = p.burst_window_minutes * 60 * 1000
    post_display_ms = int(p.post_display_hours * 3600 * 1000)
    bursts = d.detect_bursts(ratings_by_note, window_ms, p.burst_min_ratings, p.burst_one_sided_ratio,
                             max_p_value=p.burst_max_p_value, status_by_note=status_by_note,
                             note_class=note_class, post_display_ms=post_display_ms)
    flips = d.detect_status_flips(status_by_note, note_class) if p.detect_flips else []
    for c in clusters:
        c["stance"] = d.members_stance(c["member_participant_ids"], rater_note_dir, note_class)
        c["finding_id"] = c["cluster_id"]

    vectors: dict = {}
    v1_flagged_full = None
    if vector_enabled(p, "cross_handle_rater_map"):
        vectors["cross_handle_rater_map"] = d.cross_handle_rater_map(rater_note_dir, note_handle, p.cross_handle_min_handles, max_rows)
        v1_flagged_full = {r for r, ns in rater_note_dir.items()
                           if len({note_handle.get(n, "unknown") for n in ns}) >= p.cross_handle_min_handles}

    v2 = None
    v2_flagged_full = None
    direction_clusters: list = []
    if vector_enabled(p, "direction_lockstep"):
        v2 = d.direction_lockstep(rater_note_dir, note_handle, p.direction_min_ratings, p.direction_one_sided_threshold, max_rows)
        for row in v2["rows"]:
            row["stance"] = d.members_stance([row["participantId"]], rater_note_dir, note_class)["dominant"]
        v2_flagged_full = set(v2["flagged_participant_ids"])
        direction_clusters = d.find_direction_clusters(rater_note_dir, p.min_co_rating_overlap, p.min_cluster_size, p.min_notes_for_rater)
        for c in direction_clusters:
            c["stance"] = d.members_stance(c["member_participant_ids"], rater_note_dir, note_class)
            c["finding_id"] = c["cluster_id"]
        v2["summary"]["direction_clusters_flagged"] = len(direction_clusters)
        v2["flagged_participant_ids"] = v2["flagged_participant_ids"][:max_rows]
        vectors["direction_lockstep"] = v2

    enrollment_rows = []
    by_creation = bundle.enrollment_available and bundle.enrollment_has_creation_time
    for pid in rater_notes:
        if by_creation:
            ms = (bundle.enrollment.get(pid) or {}).get("createdAtMillis")
        else:
            ms = bundle.rater_first_rating.get(pid)
        if ms:
            enrollment_rows.append({"participantId": pid, "createdAtMillis": int(ms)})
    v3_usable = by_creation or bool(bundle.rater_first_rating)
    if vector_enabled(p, "enrollment_cohorts"):
        if v3_usable:
            vectors["enrollment_cohorts"] = d.find_enrollment_cohorts(
                enrollment_rows, p.enrollment_cohort_min_size, max_rows,
                cross_handle_ids=v1_flagged_full, lockstep_ids=v2_flagged_full,
                **({} if by_creation else {"day_basis": "first_rating", "max_p_value": p.enrollment_cohort_max_p_value}))
        else:
            vectors["enrollment_cohorts"] = {
                "unavailable": True,
                "reason": ("userEnrollment source unavailable" if not bundle.enrollment_available else
                           "this snapshot publishes no account-creation time and first-rating dates were not loaded"),
                "summary": {"cohorts_flagged": None, "largest_cohort_size": None},
                "rows": [],
            }

    sync_clusters: list = []
    if vector_enabled(p, "synchronized_corating"):
        sync_clusters = d.find_sync_corating_clusters(ratings_by_note, p.co_rating_window_minutes * 60000,
                                                      p.min_sync_overlap, p.min_sync_shared_notes,
                                                      p.min_cluster_size, p.min_notes_for_rater)
        sync_null = d.sync_corating_null(ratings_by_note, p.co_rating_window_minutes * 60000, p.min_sync_overlap,
                                         p.min_sync_shared_notes, p.min_notes_for_rater, p.sync_null_permutations)
        for c in sync_clusters:
            c["null_max_size"] = max(sync_null, default=0)
            c["permutation_p_value"] = d.permutation_p_value(c["size"], sync_null, len(sync_null)) if sync_null else None
            c["exceeds_timing_null"] = c["size"] > max(sync_null, default=0)
        for c in sync_clusters:
            c["stance"] = d.members_stance(c["member_participant_ids"], rater_note_dir, note_class)
            c["finding_id"] = c["cluster_id"]
            c["handles_covered"] = sorted({note_handle.get(n, "unknown") for n in c["notes_covered"]})
        vectors["synchronized_corating"] = {
            "params": {"window_minutes": p.co_rating_window_minutes, "min_overlap": p.min_sync_overlap,
                       "min_shared_notes": p.min_sync_shared_notes, "min_cluster_size": p.min_cluster_size},
            "summary": {"clusters_flagged": len(sync_clusters),
                        "clusters_exceeding_timing_null": sum(1 for c in sync_clusters if c["exceeds_timing_null"]),
                        "timing_null_max_sizes": sync_null,
                        "largest_cluster_size": max((c["size"] for c in sync_clusters), default=0)},
            "clusters": [{**c, "member_participant_ids": c["member_participant_ids"][:max_rows],
                          "notes_covered": c["notes_covered"][:max_rows]} for c in sync_clusters[:max_rows]],
        }

    if vector_enabled(p, "note_author_coordination"):
        vectors["note_author_coordination"] = d.note_author_coordination(notes, note_handle, max_rows=max_rows)

    if vector_enabled(p, "synchronized_bursts"):
        vectors["synchronized_bursts"] = d.synchronized_bursts(
            ratings_by_note, note_handle, window_ms, p.burst_min_ratings, p.burst_one_sided_ratio,
            min_shared_raters=p.sync_burst_min_shared_raters, max_rows=max_rows)

    if vector_enabled(p, "baseline_null_model"):
        baseline_sets = {pid: [nid for nid, _code in rows] for pid, rows in bundle.rater_histories.items()}
        null = d.permutation_null(rater_notes, p.min_co_rating_overlap, p.min_cluster_size, p.min_notes_for_rater,
                                  permutations=p.null_permutations)
        vectors["baseline_null_model"] = {
            "params": {**null["params"], "baseline_sample_per_rater": p.baseline_sample_per_rater, "max_rows": max_rows},
            "summary": {**null["summary"], "baseline_rows_kept": sum(len(v) for v in baseline_sets.values())},
            "rows": d.baseline_vs_target_overlap(rater_notes, baseline_sets, clusters, max_rows=max_rows),
            "null_max_cluster_size": null["null_max_cluster_size"],
        }
        subsampled = null["params"]["raters_used"] < null["params"]["raters_qualifying"]
        for c in clusters:
            c["permutation_p_value"] = None if subsampled else d.permutation_p_value(
                c["size"], null["null_max_cluster_size"], null["params"]["permutations"])
        if direction_clusters:
            dnull = d.direction_permutation_null(rater_note_dir, p.min_co_rating_overlap, p.min_cluster_size,
                                                 p.min_notes_for_rater, permutations=p.null_permutations)
            dsub = dnull["params"]["raters_used"] < dnull["params"]["raters_qualifying"]
            for c in direction_clusters:
                c["permutation_p_value"] = None if dsub else d.permutation_p_value(
                    c["size"], dnull["null_max_cluster_size"], dnull["params"]["permutations"])

    if vector_enabled(p, "rater_concentration"):
        if bundle.rater_totals is not None:
            vectors["rater_concentration"] = d.rater_concentration(
                rater_notes, bundle.rater_totals, note_handle, p.concentration_threshold, p.concentration_min_ratings, max_rows)
        else:
            vectors["rater_concentration"] = {"unavailable": True, "reason": "rater totals unavailable",
                                              "summary": {"raters_flagged": None}, "rows": []}

    if vector_enabled(p, "tag_lockstep"):
        vectors["tag_lockstep"] = d.tag_lockstep(clusters + direction_clusters + sync_clusters, rater_notes, ratings_by_note)

    viewpoint_rows: dict = {}
    if vector_enabled(p, "viewpoint_adjustment"):
        model = fit_viewpoint_from_history(*_viewpoint_triples(ratings_by_note, bundle.rater_histories))
        history_counts = {pid: len(rows) for pid, rows in bundle.rater_histories.items()}
        if bundle.rater_totals:
            history_counts = {pid: int(bundle.rater_totals.get(pid, 0)) - len(rater_notes.get(pid, ()))
                              for pid in rater_notes}
        modeling_group = {pid: (bundle.enrollment.get(pid) or {}).get("modelingGroup") for pid in rater_notes}
        vp = cluster_viewpoint_metrics(clusters + direction_clusters + sync_clusters, rater_notes, model, history_counts, modeling_group)
        vectors["viewpoint_adjustment"] = vp
        viewpoint_rows = {row["cluster_id"]: row for row in vp.get("rows") or []}
        for c in clusters + direction_clusters + sync_clusters:
            row = viewpoint_rows.get(c["cluster_id"])
            if row:
                c["explained_by_viewpoint"] = row["explained_by_viewpoint"]
                c["excess_residual_agreement"] = row["excess_residual_agreement"]

    if vector_enabled(p, "global_clusters"):
        if bundle.global_membership is not None:
            vectors["global_clusters"] = d.global_cluster_hits(rater_notes, bundle.global_membership, note_handle,
                                                               max_rows=max_rows)
        else:
            vectors["global_clusters"] = {"unavailable": True, "reason": "global cluster index not built for this snapshot",
                                          "summary": {"global_clusters_touching_targets": None}, "rows": []}

    if v2 is not None:
        v2["direction_clusters"] = [
            {**c, "member_participant_ids": c["member_participant_ids"][:max_rows], "notes_covered": c["notes_covered"][:max_rows]}
            for c in direction_clusters[:max_rows]
        ]

    enroll_day = {}
    for row in enrollment_rows:
        enroll_day[row["participantId"]] = datetime.fromtimestamp(row["createdAtMillis"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    day_sizes = defaultdict(int)
    for day in enroll_day.values():
        day_sizes[day] += 1
    if by_creation:
        flagged_days = {day for day, s in day_sizes.items() if s >= p.enrollment_cohort_min_size}
    elif v3_usable and vector_enabled(p, "enrollment_cohorts"):
        flagged_days = {r["creation_day_utc"] for r in vectors["enrollment_cohorts"]["rows"]}
    else:
        flagged_days = set()

    handle_notes = defaultdict(list)
    for n in notes:
        handle_notes[note_handle[n["noteId"]]].append(n)
    stance = d.stance_profile(rater_note_dir, note_class, note_handle)

    per_handle = {}
    for t in bundle.targets:
        h = t["handle"]
        h_notes = handle_notes.get(h, [])
        h_note_ids = {n["noteId"] for n in h_notes}
        h_clusters = [{**c, "handles_covered": sorted({note_handle[n] for n in c["notes_covered"]})}
                      for c in clusters if set(c["notes_covered"]) & h_note_ids]
        h_dclusters = [c for c in direction_clusters if set(c["notes_covered"]) & h_note_ids]
        h_sclusters = [c for c in sync_clusters if set(c["notes_covered"]) & h_note_ids]
        h_bursts = [b for b in bursts if b["noteId"] in h_note_ids]
        h_flips = [f for f in flips if f["noteId"] in h_note_ids]
        vector_hits = {
            "cross_handle_raters": sum(1 for r in (v1_flagged_full or ())
                                       if h in {note_handle.get(n, "unknown") for n in rater_note_dir[r]}),
            "lockstep_raters": (((v2 or {}).get("per_handle") or {}).get(h) or {}).get("flagged_raters", 0),
            "sync_burst_groups": ((vectors.get("synchronized_bursts") or {}).get("handle_group_counts") or {}).get(h, 0),
            "author_coordination": ((vectors.get("note_author_coordination") or {}).get("handle_author_counts") or {}).get(h, 0),
            "enrollment_cohort_raters": sum(1 for r, ns in rater_notes.items()
                                            if enroll_day.get(r) in flagged_days and any(note_handle.get(n) == h for n in ns)),
            "concentrated_raters": ((vectors.get("rater_concentration") or {}).get("per_handle") or {}).get(h, 0),
            "global_cluster_raters": ((vectors.get("global_clusters") or {}).get("per_handle") or {}).get(h, 0),
        }
        noted = sorted({n["tweetId"] for n in h_notes})
        sample = noted
        if len(noted) > p.max_calibration_posts:
            seed = int(hashlib.sha1(h.encode()).hexdigest()[:8], 16)
            sample = sorted(random.Random(seed).sample(noted, p.max_calibration_posts))
        sample_set = set(sample)
        cal_notes = [n for n in h_notes if n["tweetId"] in sample_set]
        target_metrics = scoring.core_metrics(cal_notes, ratings_by_note, status_by_note, bundle.rater_totals, p)
        if bundle.control_provider is not None and cal_notes:
            controls = bundle.control_provider(h, sample)
        else:
            controls = bundle.controls.get(h) or []
        top = [c for c in h_clusters + h_dclusters if c["size"] >= p.min_cluster_size]
        explained = bool(top) and all(c.get("explained_by_viewpoint") for c in top)
        control_metrics = []
        if bundle.ratings_available and h_notes:
            control_metrics = [scoring.core_metrics(cs.notes, cs.ratings_by_note, cs.status_by_note, cs.rater_totals, p)
                               for cs in controls]
        if not bundle.ratings_available:
            score = {"calibrated": False, "reason": "ratings source unavailable", "coordination_score": None,
                     "severity": "unknown", "low_evidence": True, "controls_used": 0, "components": {}}
        elif control_metrics:
            score = scoring.calibrate(target_metrics, control_metrics, viewpoint_explained=explained,
                                      min_notes=p.min_notes_for_calibration)
            score["calibration_posts"] = len(sample)
            score["control_metric_means"] = {
                k: round(sum((m.get(k) or 0) for m in control_metrics) / len(control_metrics), 4)
                for k in scoring.METRIC_WEIGHTS
            }
        else:
            reason = "no noted tweets" if not h_notes else "no control sets available"
            score = scoring.uncalibrated(len(h_notes), h_clusters,
                                         [b for b in h_bursts if not b.get("post_display")],
                                         [f for f in h_flips if f["kind"] == "lost_helpful"], vector_hits, reason)
        per_handle[h] = {
            "handle": h,
            "tweets_scanned": t.get("tweets_scanned", len(t.get("tweet_ids") or [])),
            "notes_on_their_posts": len(h_notes),
            "note_ids": sorted(h_note_ids),
            "noted_tweet_ids": sorted({n["tweetId"] for n in h_notes}),
            "clusters": h_clusters,
            "direction_cluster_ids": [c["cluster_id"] for c in h_dclusters],
            "sync_cluster_ids": [c["cluster_id"] for c in h_sclusters],
            "bursts": h_bursts,
            "status_flips": h_flips,
            "stance": stance.get(h, {"pro_target": 0, "anti_target": 0, "unknown": 0}),
            "vector_hits": vector_hits,
            "metrics": target_metrics,
            "score": score,
            "coordination_score": score["coordination_score"],
            "severity": score["severity"],
            "finding_id": f"H-{h}",
        }

    _assign_vector_ids(vectors)
    return {
        "per_handle": per_handle,
        "all_clusters": clusters,
        "cluster_note_ids": sorted({nid for c in clusters for nid in c["notes_covered"]}),
        "bursts": bursts,
        "flips": flips,
        "vectors": vectors,
        "notes": [
            {k: n.get(k) for k in ("noteId", "tweetId", "author_participant_id", "createdAtMillis", "classification", "summary_excerpt")}
            for n in notes
        ],
    }


def known_finding_ids(findings: dict) -> set:
    ids = set()
    for h, v in (findings.get("per_handle") or {}).items():
        ids.add(v.get("finding_id") or f"H-{h}")
        for metric in ((v.get("score") or {}).get("components") or {}):
            ids.add(f"M-{h}-{metric}")
    for c in findings.get("all_clusters") or []:
        ids.add(c["cluster_id"])
    for coll in ("bursts", "flips"):
        for row in findings.get(coll) or []:
            if row.get("finding_id"):
                ids.add(row["finding_id"])
    for vec in (findings.get("vectors") or {}).values():
        if not isinstance(vec, dict):
            continue
        for key in ("rows", "clusters", "direction_clusters", "multi_handle_authors", "duplicate_summary_pairs"):
            for row in vec.get(key) or []:
                if isinstance(row, dict):
                    if row.get("finding_id"):
                        ids.add(row["finding_id"])
                    if row.get("cluster_id"):
                        ids.add(row["cluster_id"])
    return ids
