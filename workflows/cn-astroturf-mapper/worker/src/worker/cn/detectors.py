"""Pure coordination detectors over Community Notes rows. Pseudonymous participant IDs only."""
from __future__ import annotations

import bisect
import hashlib
import math
import random
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

import numpy as np
from scipy import sparse

from .graph import UnionFind as _UnionFind
from .graph import jaccard as _jaccard
from .graph import incidence, jaccard_pairs, overlap_pairs, similar_pairs

HELPFUL_VALUES = {"HELPFUL", "SOMEWHAT_HELPFUL"}
CRH = "CURRENTLY_RATED_HELPFUL"
CRNH = "CURRENTLY_RATED_NOT_HELPFUL"
NMR = "NEEDS_MORE_RATINGS"
MISLEADING = "MISINFORMED_OR_POTENTIALLY_MISLEADING"
NOT_MISLEADING = "NOT_MISLEADING"
BACKGROUND_SPAN_MS = 2 * 3600 * 1000
BACKGROUND_FLOOR_PER_DAY = 1.0


def _cluster_record(prefix: str, members: list, notes: set, overlaps: list, overlap_key: str) -> dict:
    digest = hashlib.sha1("|".join(sorted(members)).encode()).hexdigest()[:10]
    return {
        "cluster_id": f"{prefix}-{digest}",
        "size": len(members),
        "member_participant_ids": sorted(members),
        "notes_covered": sorted(notes),
        overlap_key: round(sum(overlaps) / len(overlaps), 4) if overlaps else 0.0,
    }


def _mean_pairwise(members: list, sim, max_pairs: int = 20000) -> list:
    out = []
    for i, a in enumerate(members):
        for b in members[i + 1:]:
            out.append(sim(a, b))
            if len(out) >= max_pairs:
                return out
    return out


def _mean_pairwise_jaccard(sets: dict, members: list, max_members: int = 400) -> float:
    """Mean pairwise Jaccard over the members (the first max_members, sorted, for large clusters)."""
    members = sorted(members)[:max_members]
    if len(members) < 2:
        return 0.0
    _, m = incidence({k: sets[k] for k in members})
    inter = (m @ m.T).toarray().astype(np.float64)
    size = np.diag(inter).copy()
    union = size[:, None] + size[None, :] - inter
    iu = np.triu_indices(len(members), k=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        jac = np.where(union[iu] > 0, inter[iu] / union[iu], 0.0)
    return round(float(jac.mean()), 4)


def find_corating_clusters(rater_notes: dict, min_overlap: float, min_cluster_size: int, min_notes: int):
    """Cluster raters whose rated-note sets overlap heavily (Jaccard >= min_overlap, union-find)."""
    sets = {r: set(notes) for r, notes in rater_notes.items() if len(notes) >= min_notes}
    if not sets:
        return []
    pairs, _ = similar_pairs(sets, min_overlap)
    uf = _UnionFind(sets)
    for a, b, _s in pairs:
        uf.union(a, b)
    clusters = []
    for members in uf.groups().values():
        if len(members) < min_cluster_size:
            continue
        members = sorted(members)
        notes = set().union(*(sets[m] for m in members))
        clusters.append(_cluster_record("C", members, notes, [_mean_pairwise_jaccard(sets, members)], "mean_pairwise_overlap"))
    clusters.sort(key=lambda c: (-c["size"], -c["mean_pairwise_overlap"], c["cluster_id"]))
    return clusters


def poisson_sf(k: int, lam: float) -> float:
    """P[X >= k] for X ~ Poisson(lam)."""
    if k <= 0:
        return 1.0
    if lam <= 0:
        return 0.0
    log_term = -lam
    log_cdf_terms = [log_term]
    for i in range(1, k):
        log_term += math.log(lam) - math.log(i)
        log_cdf_terms.append(log_term)
    m = max(log_cdf_terms)
    cdf = math.exp(m) * sum(math.exp(t - m) for t in log_cdf_terms)
    return max(0.0, min(1.0, 1.0 - cdf))


def note_stance(classification: Optional[str], direction: str) -> str:
    """Whether a rating direction on a note attached to the target's post helps or hurts the target."""
    cls = (classification or "").upper()
    if direction not in ("helpful", "not_helpful") or cls not in (MISLEADING, NOT_MISLEADING):
        return "unknown"
    hurts = (cls == MISLEADING) == (direction == "helpful")
    return "anti_target" if hurts else "pro_target"


def _first_display_ms(status_row: Optional[dict]) -> Optional[int]:
    if not isinstance(status_row, dict):
        return None
    ts = status_row.get("timestampMillisOfFirstNonNMRStatus") or 0
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return None
    return ts or None


def detect_bursts(ratings_by_note: dict, window_ms: int, min_ratings: int, one_sided_ratio: float,
                  max_p_value: float = 1.0, status_by_note: Optional[dict] = None,
                  note_class: Optional[dict] = None, post_display_ms: int = 0):
    """Sliding-window one-sided bursts per note, tested against the note's own background rate.

    The background rate is the note's ratings within +/- 2h of the window, excluding the window,
    over the part of that span after the note's first rating (floored at one rating per day). Each burst carries a Poisson tail p-value; only
    bursts with p <= max_p_value are returned. Bursts that start within post_display_ms of
    the note first leaving NEEDS_MORE_RATINGS are flagged post_display (organic display surge).
    """
    bursts = []
    status_by_note = status_by_note or {}
    note_class = note_class or {}
    for note_id, ratings in ratings_by_note.items():
        rs = sorted(ratings, key=lambda r: r["createdAtMillis"])
        times = [r["createdAtMillis"] for r in rs]
        best = None
        j = 0
        for i, r in enumerate(rs):
            while j < i and rs[j]["createdAtMillis"] < r["createdAtMillis"] - window_ms:
                j += 1
            window = rs[j:i + 1]
            if len(window) < min_ratings:
                continue
            helpful = sum(1 for x in window if x["helpfulness"] in HELPFUL_VALUES)
            not_helpful = sum(1 for x in window if x["helpfulness"] == "NOT_HELPFUL")
            dominant, direction = max((helpful, "helpful"), (not_helpful, "not_helpful"))
            ratio = dominant / len(window)
            if ratio < one_sided_ratio:
                continue
            start, end = window[0]["createdAtMillis"], r["createdAtMillis"]
            lo = bisect.bisect_left(times, start - BACKGROUND_SPAN_MS)
            hi = bisect.bisect_right(times, end + BACKGROUND_SPAN_MS)
            background = (hi - lo) - len(window)
            span_lo = max(start - BACKGROUND_SPAN_MS, times[0])
            span = max((end + BACKGROUND_SPAN_MS) - span_lo - (end - start), 60000)
            rate = max(background / span, BACKGROUND_FLOOR_PER_DAY / (24 * 3600 * 1000))
            expected = rate * max(window_ms, 1)
            p = poisson_sf(len(window), expected)
            if p > max_p_value:
                continue
            if best is None or len(window) > best["count"]:
                best = {
                    "count": len(window),
                    "one_sided_ratio": round(ratio, 3),
                    "direction": direction,
                    "window_start_ms": start,
                    "window_end_ms": end,
                    "background_ratings": background,
                    "expected_in_window": round(expected, 4),
                    "p_value": float(f"{p:.3g}"),
                }
        if best:
            shown = _first_display_ms(status_by_note.get(note_id))
            best["post_display"] = bool(shown and post_display_ms and 0 <= best["window_start_ms"] - shown <= post_display_ms)
            best["stance"] = note_stance(note_class.get(note_id), best["direction"])
            best["finding_id"] = f"B-{note_id}-{best['window_start_ms']}"
            bursts.append({"noteId": note_id, **best})
    return bursts


def _flip_from_row(note_id: str, row: dict) -> Optional[dict]:
    first = (row.get("firstNonNMRStatus") or "").upper()
    current = (row.get("currentStatus") or "").upper()
    latest = (row.get("mostRecentNonNMRStatus") or "").upper()
    ts_current = row.get("timestampMillisOfCurrentStatus") or row.get("timestampMillisOfLatestNonNMRStatus") or 0
    was_helpful = CRH in (first, latest)
    if was_helpful and current and current != CRH:
        return {"noteId": note_id, "kind": "lost_helpful", "lost_helpful_status_at_ms": int(ts_current or 0),
                "first_status": first or None, "new_status": current}
    if first == CRNH and current == CRH:
        return {"noteId": note_id, "kind": "gained_helpful", "gained_helpful_status_at_ms": int(ts_current or 0),
                "first_status": first, "new_status": current}
    return None


def detect_status_flips(status_by_note: dict, note_class: Optional[dict] = None):
    """Status changes per note.

    Current snapshots publish one noteStatusHistory row per note (first / current / most
    recent non-NMR status), so a dict row is read through those columns: a note whose first
    or most recent non-NMR status was CURRENTLY_RATED_HELPFUL and whose current status is not
    lost its helpful status. A list of timestamped status rows (legacy event log) is scanned
    in order. Each flip carries the stance it implies for the target.
    """
    flips = []
    note_class = note_class or {}
    for note_id, hist in status_by_note.items():
        if isinstance(hist, dict):
            f = _flip_from_row(note_id, hist)
            if f:
                flips.append(f)
            continue
        hs = sorted(hist, key=lambda h: h["createdAtMillis"])
        seen_helpful = False
        for h in hs:
            status = (h.get("status") or "").upper()
            if status == CRH:
                seen_helpful = True
            elif seen_helpful and status and status != CRH:
                flips.append({"noteId": note_id, "kind": "lost_helpful",
                              "lost_helpful_status_at_ms": h["createdAtMillis"], "new_status": status})
                seen_helpful = False
    for f in flips:
        direction = "not_helpful" if f["kind"] == "lost_helpful" else "helpful"
        f["stance"] = note_stance(note_class.get(f["noteId"]), direction)
        f["finding_id"] = f"F-{f['noteId']}-{f['kind']}"
    return flips


def score_handle(n_notes: int, clusters: list, bursts: list, flips: list, vector_hits: Optional[dict] = None) -> tuple:
    """Legacy uncalibrated 0-100 score, used only when no control sets are available."""
    if n_notes == 0:
        return 0.0, "none"
    max_cluster = max((c["size"] for c in clusters), default=0)
    score = (
        min(40.0, 10.0 * len(clusters))
        + min(25.0, 2.5 * max_cluster)
        + min(20.0, 4.0 * len(bursts))
        + min(15.0, 5.0 * len(flips))
    )
    # Multi-vector bonus: small weights on top of the unchanged legacy terms above,
    # capped at 10 so pre-existing runs stay comparable.
    hits = vector_hits or {}
    vec = (
        min(8.0, 2.0 * hits.get("cross_handle_raters", 0))
        + min(8.0, 2.0 * hits.get("lockstep_raters", 0))
        + min(4.0, 2.0 * hits.get("sync_burst_groups", 0))
        + min(3.0, 3.0 * hits.get("author_coordination", 0))
        + min(2.0, 0.2 * hits.get("enrollment_cohort_raters", 0))
    )
    score += min(10.0, vec)
    score = round(min(score, 100.0), 1)
    severity = (
        "critical" if score >= 75 else
        "high" if score >= 50 else
        "medium" if score >= 25 else "low"
    )
    return score, severity


def _note_direction(helpfulness: str) -> str:
    if helpfulness in HELPFUL_VALUES:
        return "helpful"
    if helpfulness == "NOT_HELPFUL":
        return "not_helpful"
    return "other"


def build_rater_note_direction(ratings_by_note: dict) -> dict:
    """rater -> {noteId: 'helpful'|'not_helpful'|'other'} from ratings_by_note.
    Rows with no participantId (unknown rater) are skipped: they must not be
    aggregated into a fake rater key."""
    rater_note_dir = defaultdict(dict)
    for nid, rs in ratings_by_note.items():
        for r in rs:
            pid = r.get("participantId")
            if not pid:
                continue
            rater_note_dir[pid][nid] = _note_direction(r.get("helpfulness") or "")
    return rater_note_dir


# ── Multi-vector campaign detectors (pure helpers; pseudonymous IDs only) ──


def cross_handle_rater_map(rater_note_dir: dict, note_handle: dict, min_handles: int = 2, max_rows: int = 200) -> dict:
    """V1: rater -> {handle: [noteIds]} from rater-note directions plus note->handle.

    Reports the distribution of handles-covered counts and one row per rater covering
    >= min_handles target handles, with per-handle note counts and the
    helpful/not-helpful split per handle. Directly answers "did any raters rate notes
    across all target accounts". Pseudonymous participant IDs only.
    """
    rater_handles = defaultdict(lambda: defaultdict(list))
    splits = defaultdict(lambda: defaultdict(lambda: {"helpful": 0, "not_helpful": 0, "other": 0}))
    for rater, notes in rater_note_dir.items():
        for nid, direction in notes.items():
            h = note_handle.get(nid, "unknown")
            rater_handles[rater][h].append(nid)
            splits[rater][h][direction] += 1
    dist = defaultdict(int)
    for hs in rater_handles.values():
        dist[len(hs)] += 1
    rows = []
    for rater, hs in rater_handles.items():
        if len(hs) >= min_handles:
            rows.append({
                "participantId": rater,  # pseudonymous ONLY — never resolve to handles
                "handles_covered": len(hs),
                "handles": sorted(hs),
                "per_handle": {
                    h: {
                        "notes": len(nids),
                        "helpful": splits[rater][h]["helpful"],
                        "not_helpful": splits[rater][h]["not_helpful"],
                    }
                    for h, nids in sorted(hs.items())
                },
            })
    rows.sort(key=lambda r: (-r["handles_covered"], r["participantId"]))
    return {
        "params": {"min_handles": min_handles, "max_rows": max_rows},
        "summary": {
            "raters_total": len(rater_handles),
            "handles_covered_distribution": {str(k): dist[k] for k in sorted(dist)},
            "raters_flagged": len(rows),
            "max_handles_covered": max((r["handles_covered"] for r in rows), default=0),
        },
        "rows": rows[:max_rows],
    }


def direction_lockstep(rater_note_dir: dict, note_handle: dict, min_ratings: int = 5,
                       one_sided_threshold: float = 0.9, max_rows: int = 200) -> dict:
    """V2: per-rater one-direction ratio on target notes (helpful vs not-helpful).

    Raters with >= min_ratings target-note ratings whose one-direction ratio is >=
    one_sided_threshold are flagged; aggregated per handle as the share of flagged
    raters plus the aggregate helpful ratio on that handle's notes.
    """
    flagged_ids = set()
    rows = []
    evaluated = 0
    for rater, notes in rater_note_dir.items():
        helpful = sum(1 for d in notes.values() if d == "helpful")
        not_helpful = sum(1 for d in notes.values() if d == "not_helpful")
        total = helpful + not_helpful
        if total < min_ratings:
            continue
        evaluated += 1
        helpful_ratio = helpful / total
        one_sided = max(helpful_ratio, 1.0 - helpful_ratio)
        if one_sided >= one_sided_threshold:
            flagged_ids.add(rater)
            rows.append({
                "participantId": rater,  # pseudonymous ONLY
                "target_ratings": total,
                "helpful": helpful,
                "not_helpful": not_helpful,
                "helpful_ratio": round(helpful_ratio, 4),
                "one_sided_ratio": round(one_sided, 4),
                "dominant_direction": "helpful" if helpful_ratio >= 0.5 else "not_helpful",
                "handles": sorted({note_handle.get(n, "unknown") for n in notes}),
            })
    rows.sort(key=lambda r: (-r["one_sided_ratio"], -r["target_ratings"], r["participantId"]))
    handle_stats = defaultdict(lambda: {"raters": set(), "helpful": 0, "not_helpful": 0})
    for rater, notes in rater_note_dir.items():
        for nid, d in notes.items():
            st = handle_stats[note_handle.get(nid, "unknown")]
            st["raters"].add(rater)
            if d == "helpful":
                st["helpful"] += 1
            elif d == "not_helpful":
                st["not_helpful"] += 1
    per_handle = {}
    for h, st in sorted(handle_stats.items()):
        tot = st["helpful"] + st["not_helpful"]
        per_handle[h] = {
            "raters": len(st["raters"]),
            "flagged_raters": len(st["raters"] & flagged_ids),
            "flagged_share": round(len(st["raters"] & flagged_ids) / len(st["raters"]), 4) if st["raters"] else 0.0,
            "helpful_ratio": round(st["helpful"] / tot, 4) if tot else None,
        }
    return {
        "params": {"min_ratings": min_ratings, "one_sided_threshold": one_sided_threshold, "max_rows": max_rows},
        "summary": {"raters_evaluated": evaluated, "flagged_raters": len(rows)},
        "per_handle": per_handle,
        "rows": rows[:max_rows],
        "flagged_participant_ids": sorted(flagged_ids),
    }


def _direction_sets(rater_note_dir: dict, raters: list) -> tuple[dict, dict]:
    helpful = {r: {n for n, d in rater_note_dir[r].items() if d == "helpful"} for r in raters}
    nh = {r: {n for n, d in rater_note_dir[r].items() if d == "not_helpful"} for r in raters}
    return helpful, nh


def _direction_union(raters: list, helpful: dict, nh: dict, min_overlap: float) -> _UnionFind:
    """Link raters whose helpful-only or not-helpful-only note sets have Jaccard >= min_overlap."""
    uf = _UnionFind(raters)
    for sets in (helpful, nh):
        for a, b, _s in jaccard_pairs({r: sets[r] for r in raters}, min_overlap):
            uf.union(a, b)
    return uf


def find_direction_clusters(rater_note_dir: dict, min_overlap: float, min_cluster_size: int, min_notes: int) -> list:
    """V2b: raters linked on the Jaccard of their same-direction rated-note sets (helpful-only or
    not-helpful-only), so opposite-direction co-raters of the same notes are never linked."""
    raters = sorted(r for r, notes in rater_note_dir.items() if len(notes) >= min_notes)
    if not raters:
        return []
    helpful, nh = _direction_sets(rater_note_dir, raters)
    uf = _direction_union(raters, helpful, nh, min_overlap)
    clusters = []
    for members in uf.groups().values():
        if len(members) < min_cluster_size:
            continue
        members = sorted(members)
        notes = set().union(*(set(rater_note_dir[m]) for m in members))
        overlaps = _mean_pairwise(members, lambda a, b: max(_jaccard(helpful[a], helpful[b]), _jaccard(nh[a], nh[b])))
        clusters.append(_cluster_record("D", members, notes, overlaps, "mean_pairwise_same_direction_overlap"))
    clusters.sort(key=lambda c: (-c["size"], -c["mean_pairwise_same_direction_overlap"], c["cluster_id"]))
    return clusters


def find_enrollment_cohorts(enrollment_rows: list, min_cohort_size: int = 10, max_rows: int = 200,
                            cross_handle_ids: Optional[set] = None, lockstep_ids: Optional[set] = None,
                            day_basis: str = "account_creation", max_p_value: Optional[float] = None) -> dict:
    """V3: group target-note raters by UTC account-creation day (createdAtMillis).

    Days with >= min_cohort_size target-note raters are flagged as sockpuppet-cohort
    candidates; rows cross-reference members against the V1/V2 flagged sets.
    Pseudonymous participant IDs only. (The public CN dataset has NO rater geo field,
    so geo-based claims are not testable from it — enrollment cohorts are the proxy.)

    day_basis="first_rating" groups raters by the day of their first rating instead, for snapshots
    that publish no creation time. With max_p_value, a day is flagged only when its size is
    improbable under a Poisson model of that month's average day (spreading the month's starts
    evenly), so steady growth does not flag every busy day.
    """
    by_day = defaultdict(list)
    for row in enrollment_rows:
        ts = row.get("createdAtMillis") or 0
        day = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if ts else "unknown"
        by_day[day].append(row.get("participantId"))
    per_month: dict = defaultdict(int)
    for day, members in by_day.items():
        if day != "unknown":
            per_month[day[:7]] += len(set(members))
    rows = []
    for day, members in sorted(by_day.items()):
        members = sorted(set(members))
        p_value = None
        if max_p_value is not None and day != "unknown":
            first = datetime.strptime(day[:7] + "-01", "%Y-%m-%d")
            nxt = datetime(first.year + (first.month == 12), first.month % 12 + 1, 1)
            p_value = poisson_sf(len(members), per_month[day[:7]] / (nxt - first).days)
        if len(members) >= min_cohort_size and (max_p_value is None or (p_value is not None and p_value <= max_p_value)):
            rows.append({
                "creation_day_utc": day,
                "cohort_size": len(members),
                **({"p_value": p_value} if p_value is not None else {}),
                "member_participant_ids": members[:max_rows],  # pseudonymous ONLY
                # None (not 0) when the V1/V2 vector is disabled: unknown, not "zero members"
                "members_in_cross_handle_map": len(set(members) & cross_handle_ids) if cross_handle_ids is not None else None,
                "members_flagged_lockstep": len(set(members) & lockstep_ids) if lockstep_ids is not None else None,
            })
    rows.sort(key=lambda r: -r["cohort_size"])
    return {
        "params": {"min_cohort_size": min_cohort_size, "max_rows": max_rows, "day_basis": day_basis,
                   "max_p_value": max_p_value},
        "summary": {
            "raters_with_enrollment": sum(len(v) for v in by_day.values()),
            "creation_days_seen": len(by_day),
            "cohorts_flagged": len(rows),
            "largest_cohort_size": max((r["cohort_size"] for r in rows), default=0),
        },
        "rows": rows[:max_rows],
    }


def _shingles(text: str, size: int = 5) -> set:
    words = (text or "").lower().split()
    if not words:
        return set()
    if len(words) < size:
        return {tuple(words)}
    return {tuple(words[i:i + size]) for i in range(len(words) - size + 1)}


def note_author_coordination(notes: list, note_handle: dict, min_handles: int = 2,
                             shingle_size: int = 5, dup_jaccard: float = 0.8, max_rows: int = 200) -> dict:
    """V4: note-author coordination across target handles.

    Reports authors (author_participant_id, pseudonymous) whose notes span >= min_handles
    target handles, and near-duplicate note summaries (shingle Jaccard >= dup_jaccard on
    summary_excerpt) written by the same author across targets.
    """
    author_handles = defaultdict(set)
    author_notes = defaultdict(list)
    for n in notes:
        a = n.get("author_participant_id")
        if not a:
            continue
        author_handles[a].add(note_handle.get(n["noteId"], "unknown"))
        author_notes[a].append(n)
    multi = [
        {
            "participantId": a,  # pseudonymous ONLY
            "handles_spanned": len(hs),
            "handles": sorted(hs),
            "notes_written": len(author_notes[a]),
        }
        for a, hs in author_handles.items()
        if len(hs) >= min_handles
    ]
    multi.sort(key=lambda r: (-r["handles_spanned"], -r["notes_written"], r["participantId"]))
    # per-handle counts over ALL multi-handle authors (before the row cap)
    handle_author_counts = defaultdict(int)
    for m in multi:
        for h in m["handles"]:
            handle_author_counts[h] += 1
    dups = []
    for a, ns in author_notes.items():
        sh = {n["noteId"]: _shingles(n.get("summary_excerpt") or "", shingle_size) for n in ns}
        for i in range(len(ns)):
            for j in range(i + 1, len(ns)):
                na, nb = ns[i], ns[j]
                sa, sb = sh[na["noteId"]], sh[nb["noteId"]]
                if not sa or not sb:
                    continue
                jac = _jaccard(sa, sb)
                if jac >= dup_jaccard:
                    dups.append({
                        "participantId": a,  # pseudonymous ONLY
                        "noteIds": sorted([na["noteId"], nb["noteId"]]),
                        "handles": sorted({note_handle.get(na["noteId"], "unknown"), note_handle.get(nb["noteId"], "unknown")}),
                        "shingle_jaccard": round(jac, 4),
                    })
    dups.sort(key=lambda r: (-r["shingle_jaccard"], r["participantId"]))
    return {
        "params": {"min_handles": min_handles, "shingle_size": shingle_size, "dup_jaccard": dup_jaccard, "max_rows": max_rows},
        "summary": {
            "authors_total": len(author_handles),
            "authors_spanning_handles": len(multi),
            "near_duplicate_summary_pairs": len(dups),
        },
        "multi_handle_authors": multi[:max_rows],
        "duplicate_summary_pairs": dups[:max_rows],
        "handle_author_counts": dict(handle_author_counts),
    }


def synchronized_bursts(ratings_by_note: dict, note_handle: dict, window_ms: int, min_ratings: int,
                        one_sided_ratio: float, min_shared_raters: int = 5, max_rows: int = 200,
                        max_windows_per_note: int = 3) -> dict:
    """V5: synchronized cross-note bursts.

    Collects one-sided burst windows per note, then groups windows on DIFFERENT notes whose start
    times fall within window_ms of the group's first window (so a group never spans more than
    window_ms, however busy the timeline); groups where >= min_shared_raters
    raters appear in >= 2 of the group's windows are flagged with the note/handle pairs.
    """
    windows = []
    for note_id, ratings in ratings_by_note.items():
        rs = sorted(ratings, key=lambda r: r["createdAtMillis"])
        cands = []
        j = 0
        for i, r in enumerate(rs):
            while j < i and rs[j]["createdAtMillis"] < r["createdAtMillis"] - window_ms:
                j += 1
            window = rs[j:i + 1]
            if len(window) < min_ratings:
                continue
            helpful = sum(1 for x in window if x["helpfulness"] in HELPFUL_VALUES)
            not_helpful = sum(1 for x in window if x["helpfulness"] == "NOT_HELPFUL")
            dominant, direction = max((helpful, "helpful"), (not_helpful, "not_helpful"))
            ratio = dominant / len(window)
            if ratio >= one_sided_ratio:
                cands.append({
                    "start": window[0]["createdAtMillis"],
                    "end": r["createdAtMillis"],
                    "count": len(window),
                    "ratio": ratio,
                    "direction": direction,
                    # unknown-rater rows (participantId None) still count toward the window
                    # size/ratio, but are never attributed: excluding them here also keeps
                    # sorted() below from crashing on None vs str
                    "raters": {x["participantId"] for x in window if x.get("participantId")},
                })
        cands.sort(key=lambda c: -c["count"])
        for c in cands[:max_windows_per_note]:
            windows.append({"noteId": note_id, "handle": note_handle.get(note_id, "unknown"), **c})
    windows.sort(key=lambda w: w["start"])
    groups = []
    used = [False] * len(windows)
    for i in range(len(windows)):
        if used[i]:
            continue
        grp = [windows[i]]
        used[i] = True
        anchor = windows[i]["start"]
        for k in range(i + 1, len(windows)):
            if windows[k]["start"] - anchor > window_ms:
                break
            if not used[k]:
                grp.append(windows[k])
                used[k] = True
        groups.append(grp)
    rows = []
    for grp in groups:
        note_ids = {w["noteId"] for w in grp}
        if len(note_ids) < 2:
            continue
        # count each rater once per DISTINCT note in the group: windows of the SAME note
        # (up to max_windows_per_note per note) must not inflate the shared-rater count
        note_raters = defaultdict(set)
        for w in grp:
            note_raters[w["noteId"]] |= w["raters"]
        counts = defaultdict(int)
        for pids in note_raters.values():
            for pid in pids:
                counts[pid] += 1
        shared = sorted(pid for pid, c in counts.items() if c >= 2)
        if len(shared) >= min_shared_raters:
            rows.append({
                "window_start_ms": min(w["start"] for w in grp),
                "window_end_ms": max(w["end"] for w in grp),
                "notes": sorted(note_ids),
                "handles": sorted({w["handle"] for w in grp}),
                "windows": len(grp),
                "shared_rater_count": len(shared),
                "shared_raters": shared[:max_rows],  # pseudonymous ONLY
            })
    rows.sort(key=lambda r: (-r["shared_rater_count"], r["window_start_ms"]))
    # per-handle group counts over ALL flagged groups (before the row cap), so downstream
    # per-handle vector_hits never undercount
    handle_group_counts = defaultdict(int)
    for r in rows:
        for h in r["handles"]:
            handle_group_counts[h] += 1
    return {
        "params": {"window_ms": window_ms, "min_ratings": min_ratings, "one_sided_ratio": one_sided_ratio,
                   "min_shared_raters": min_shared_raters, "max_rows": max_rows},
        "summary": {"burst_windows": len(windows), "sync_groups_flagged": len(rows)},
        "handle_group_counts": dict(handle_group_counts),
        "rows": rows[:max_rows],
    }


def baseline_vs_target_overlap(rater_notes: dict, baseline_by_rater: dict, clusters: list, max_rows: int = 200) -> list:
    """V6: per flagged cluster, mean pairwise Jaccard on target notes vs. the same
    members' overlap on their (non-target) baseline note sample.

    A member with NO baseline sample is "missing", not zero: only pairs where BOTH
    members have baseline data contribute to mean_baseline_overlap, and when no member
    has baseline data the row reports None (null) for mean_baseline_overlap/overlap_lift
    — never a fabricated 0.0 baseline or a lift equal to the target overlap.
    """
    rows = []
    for c in clusters[:max_rows]:
        members = c["member_participant_ids"]
        tgt = [
            _jaccard(rater_notes[a], rater_notes[b])
            for i, a in enumerate(members)
            for b in members[i + 1:]
        ]
        base_sets = {m: set(baseline_by_rater.get(m) or []) for m in members}
        base_members = [m for m in members if base_sets[m]]
        base = [
            _jaccard(base_sets[a], base_sets[b])
            for i, a in enumerate(base_members)
            for b in base_members[i + 1:]
        ]
        mean_tgt = round(sum(tgt) / len(tgt), 4) if tgt else 0.0
        mean_base = round(sum(base) / len(base), 4) if base else None
        rows.append({
            "cluster_id": c["cluster_id"],
            "size": c["size"],
            "mean_target_overlap": mean_tgt,
            "mean_baseline_overlap": mean_base,
            "overlap_lift": round(mean_tgt - mean_base, 4) if mean_base is not None else None,
        })
    return rows


def permutation_p_value(observed: float, null_values: list, permutations: int) -> float:
    """Approximate permutation p-value: (1 + #{null >= observed}) / (permutations + 1), always in [0, 1]."""
    if permutations <= 0:
        return 1.0
    exceed = sum(1 for x in null_values if x >= observed)
    return round((1 + exceed) / (permutations + 1), 4)


def _permute_note_labels(sub: dict, note_pool: list, rng) -> dict:
    """One permutation-null draw: every rater keeps its EXACT rated-note-set size, drawing
    k DISTINCT labels without replacement. When the pool carries popularity weights (a
    note may appear several times), labels are drawn by weighted sampling WITHOUT
    replacement (Efraimidis–Spirakis keys) — duplicates in the pool must never shrink a
    null set below its observed size (that would bias p-values anti-conservatively)."""
    labels = sorted(set(note_pool))
    cum = None
    total_w = 0.0
    if len(labels) < len(note_pool):
        # popularity-weighted pool: precompute cumulative weights ONCE per pool, then each
        # draw is O(log L) via bisect — never a per-rater O(L log L) sort of the whole pool
        counts = defaultdict(int)
        for n in note_pool:
            counts[n] += 1
        cum = []
        for l in labels:
            total_w += counts[l]
            cum.append(total_w)
    n_labels = len(labels)
    perm = {}
    for r, notes in sub.items():
        k = len(notes)
        if k == 0:
            perm[r] = set()
        elif k >= n_labels:
            perm[r] = set(labels)
        elif cum is None:
            perm[r] = set(rng.sample(labels, k))
        else:
            # weighted draw of k DISTINCT labels: bisect + rejection on duplicates, with a
            # bounded guard and an exact fill from the remaining labels if it stalls
            drawn = set()
            guard = 0
            while len(drawn) < k and guard < 10 * k + 100:
                i = bisect.bisect_right(cum, rng.random() * total_w)
                drawn.add(labels[i])
                guard += 1
            if len(drawn) < k:
                rest = [l for l in labels if l not in drawn]
                drawn.update(rng.sample(rest, k - len(drawn)))
            perm[r] = drawn
    return perm


# Cap on how many times one note may enter the permutation null's label pool — reflects
# per-note rating popularity in the null without letting one mega-note dominate it.
NOTE_POOL_POPULARITY_CAP = 10


def direction_permutation_null(rater_note_dir: dict, min_overlap: float, min_cluster_size: int, min_notes: int,
                               permutations: int = 200, seed: int = 12345, max_raters: int = 1500) -> dict:
    """V2b null for direction clusters: per permutation, shuffle helpful-only note labels
    among the SAME raters (preserving each rater's helpful count) and not-helpful-only
    labels separately, then apply the EXACT linkage rule of find_direction_clusters
    (max of the two directional Jaccards >= min_overlap) — a valid null must apply the same
    statistic to permuted data. Rater qualification matches find_direction_clusters
    (total notes >= min_notes, including 'other'-direction notes)."""
    rng = random.Random(seed)
    qualifying = [r for r, ns in rater_note_dir.items() if len(ns) >= min_notes]
    raters = qualifying if len(qualifying) <= max_raters else rng.sample(qualifying, max_raters)
    helpful = {r: {n for n, d in rater_note_dir[r].items() if d == "helpful"} for r in raters}
    nh = {r: {n for n, d in rater_note_dir[r].items() if d == "not_helpful"} for r in raters}
    h_pool = _note_label_pool([(r, n) for r in raters for n in helpful[r]])
    n_pool = _note_label_pool([(r, n) for r in raters for n in nh[r]])
    perms = max(0, permutations)
    null_max = []
    for _ in range(perms):
        h_perm = _permute_note_labels(helpful, h_pool, rng)
        n_perm = _permute_note_labels(nh, n_pool, rng)
        uf = _direction_union(raters, h_perm, n_perm, min_overlap)
        sizes = defaultdict(int)
        for r in raters:
            sizes[uf.find(r)] += 1
        null_max.append(max(sizes.values(), default=0))
    return {
        "params": {"permutations": perms, "min_overlap": min_overlap, "min_cluster_size": min_cluster_size,
                   "min_notes": min_notes, "raters_used": len(raters), "raters_qualifying": len(qualifying), "seed": seed},
        "null_max_cluster_size": null_max,
    }


def _note_label_pool(ratings: list, cap: int = NOTE_POOL_POPULARITY_CAP) -> list:
    """Label pool for the permutation null: each distinct note appears min(rating count, cap)
    times, so null draws reflect per-note popularity (capped) instead of uniform-over-notes."""
    counts = defaultdict(int)
    for _, n in ratings:
        counts[n] += 1
    return sorted(n for n, c in counts.items() for _ in range(min(c, cap)))


def permutation_null(rater_notes: dict, min_overlap: float, min_cluster_size: int, min_notes: int,
                     permutations: int = 200, seed: int = 12345, max_raters: int = 1500) -> dict:
    """V6: permutation null — shuffle note labels among raters `permutations` times (each
    rater keeps its set size; notes sampled without replacement from the shared pool) and
    rebuild clusters, giving a null distribution for max cluster size and mean overlap.
    Rater count is capped (random sample, seeded) to bound runtime on large inputs; when
    that subsampling happens, params report raters_qualifying > raters_used so callers can
    refuse to compare uncapped observed sizes against the subsampled null."""
    rng = random.Random(seed)
    qualifying = [r for r, notes in rater_notes.items() if len(notes) >= min_notes]
    raters = qualifying
    if len(raters) > max_raters:
        raters = rng.sample(raters, max_raters)
    sub = {r: set(rater_notes[r]) for r in raters}
    observed = find_corating_clusters(sub, min_overlap=min_overlap, min_cluster_size=min_cluster_size, min_notes=min_notes)
    obs_max_size = max((c["size"] for c in observed), default=0)
    obs_mean_overlap = max((c["mean_pairwise_overlap"] for c in observed), default=0.0)
    ratings = [(r, n) for r in raters for n in sub[r]]
    note_pool = _note_label_pool(ratings)
    null_max_size = []
    null_mean_overlap = []
    perms = max(0, permutations)
    for _ in range(perms):
        perm = _permute_note_labels(sub, note_pool, rng)
        null_clusters = find_corating_clusters(perm, min_overlap=min_overlap, min_cluster_size=min_cluster_size, min_notes=min_notes)
        if null_clusters:
            null_max_size.append(max(c["size"] for c in null_clusters))
            null_mean_overlap.append(max(c["mean_pairwise_overlap"] for c in null_clusters))
        else:
            null_max_size.append(0)
            null_mean_overlap.append(0.0)
    return {
        "params": {"permutations": perms, "min_overlap": min_overlap, "min_cluster_size": min_cluster_size,
                   "min_notes": min_notes, "raters_used": len(raters), "raters_qualifying": len(qualifying), "seed": seed},
        "summary": {
            "observed_max_cluster_size": obs_max_size,
            "observed_mean_overlap": round(obs_mean_overlap, 4),
            "null_max_cluster_size_mean": round(sum(null_max_size) / len(null_max_size), 4) if null_max_size else 0.0,
            "null_mean_overlap_mean": round(sum(null_mean_overlap) / len(null_mean_overlap), 4) if null_mean_overlap else 0.0,
            "p_value_max_cluster_size": permutation_p_value(obs_max_size, null_max_size, perms),
            "p_value_mean_overlap": permutation_p_value(obs_mean_overlap, null_mean_overlap, perms),
        },
        "null_max_cluster_size": null_max_size,
        "null_mean_overlap": null_mean_overlap,
    }


def rater_concentration(rater_notes: dict, rater_totals: dict, note_handle: dict, threshold: float = 0.5,
                        min_ratings: int = 3, max_rows: int = 200) -> dict:
    """V7: raters whose rating history is mostly target notes.

    Organic raters, partisan or not, rate notes across many topics; accounts that exist to
    rate one set of targets show a high share of target-note ratings among all their
    ratings in the snapshot. Raters without a known total are reported as unknown."""
    rows = []
    evaluated = 0
    unknown = 0
    for r, notes in rater_notes.items():
        n_target = len(notes)
        if n_target < min_ratings:
            continue
        total = rater_totals.get(r)
        if not total:
            unknown += 1
            continue
        evaluated += 1
        share = n_target / max(total, n_target)
        if share >= threshold:
            rows.append({
                "participantId": r,
                "target_ratings": n_target,
                "total_ratings": int(total),
                "target_share": round(share, 4),
                "handles": sorted({note_handle.get(n, "unknown") for n in notes}),
            })
    rows.sort(key=lambda x: (-x["target_share"], -x["target_ratings"], x["participantId"]))
    per_handle = defaultdict(int)
    for row in rows:
        for h in row["handles"]:
            per_handle[h] += 1
    return {
        "params": {"threshold": threshold, "min_ratings": min_ratings, "max_rows": max_rows},
        "summary": {"raters_evaluated": evaluated, "raters_without_totals": unknown, "raters_flagged": len(rows)},
        "per_handle": dict(per_handle),
        "flagged_participant_ids": [row["participantId"] for row in rows],
        "rows": rows[:max_rows],
    }


def _tag_map(ratings_by_note: dict) -> dict:
    out = {}
    for nid, rs in ratings_by_note.items():
        for r in rs:
            pid = r.get("participantId")
            if pid:
                out[(pid, nid)] = int(r.get("tags") or 0)
    return out


def _identical_tag_rate(members: list, rater_notes: dict, tags: dict, max_pairs: int = 5000) -> tuple:
    same = total = 0
    pairs = 0
    for i, a in enumerate(members):
        for b in members[i + 1:]:
            for n in rater_notes.get(a, set()) & rater_notes.get(b, set()):
                ta, tb = tags.get((a, n), 0), tags.get((b, n), 0)
                if ta and tb:
                    total += 1
                    same += int(ta == tb)
            pairs += 1
            if pairs >= max_pairs:
                return same, total
    return same, total


def tag_lockstep(clusters: list, rater_notes: dict, ratings_by_note: dict, seed: int = 12345,
                 baseline_pairs: int = 5000) -> dict:
    """V8: identical rating-reason tag sets among cluster members on the notes they share,
    against the same rate for random pairs of target-note raters."""
    tags = _tag_map(ratings_by_note)
    raters = sorted(r for r, ns in rater_notes.items() if ns)
    rng = random.Random(seed)
    base_same = base_total = 0
    if len(raters) >= 2:
        for _ in range(baseline_pairs):
            a, b = rng.sample(raters, 2)
            for n in rater_notes[a] & rater_notes[b]:
                ta, tb = tags.get((a, n), 0), tags.get((b, n), 0)
                if ta and tb:
                    base_total += 1
                    base_same += int(ta == tb)
    base_rate = base_same / base_total if base_total else None
    rows = []
    for c in clusters:
        same, total = _identical_tag_rate(c["member_participant_ids"], rater_notes, tags)
        rate = same / total if total else None
        rows.append({
            "cluster_id": c["cluster_id"],
            "tagged_shared_ratings": total,
            "identical_tag_rate": round(rate, 4) if rate is not None else None,
            "baseline_identical_tag_rate": round(base_rate, 4) if base_rate is not None else None,
            "lift": round(rate / base_rate, 3) if rate is not None and base_rate else None,
        })
    return {
        "params": {"baseline_pairs": baseline_pairs, "seed": seed},
        "summary": {"baseline_identical_tag_rate": round(base_rate, 4) if base_rate is not None else None,
                    "baseline_tagged_shared_ratings": base_total,
                    "clusters_scored": sum(1 for r in rows if r["identical_tag_rate"] is not None)},
        "rows": rows,
    }


def global_cluster_hits(rater_notes: dict, membership: dict, note_handle: dict, min_members: int = 2,
                        max_rows: int = 200) -> dict:
    """V10: snapshot-wide co-rating clusters (built over every rater at index time) that reach
    the target notes, with how much of each cluster showed up on them."""
    by_cluster = defaultdict(list)
    for r, notes in rater_notes.items():
        info = membership.get(r)
        if info and notes:
            by_cluster[info["cluster_id"]].append(r)
    rows = []
    for cid, members in by_cluster.items():
        if len(members) < min_members:
            continue
        size = int(membership[members[0]].get("cluster_size") or len(members))
        handles = sorted({note_handle.get(n, "unknown") for m in members for n in rater_notes[m]})
        rows.append({
            "cluster_id": cid,
            "global_size": size,
            "members_on_targets": len(members),
            "share_of_cluster_on_targets": round(len(members) / size, 4) if size else None,
            "mean_estimated_jaccard": membership[members[0]].get("mean_estimated_jaccard"),
            "handles": handles,
            "member_participant_ids": sorted(members)[:max_rows],
        })
    rows.sort(key=lambda x: (-x["members_on_targets"], x["cluster_id"]))
    per_handle = defaultdict(int)
    for row in rows:
        for h in row["handles"]:
            per_handle[h] += row["members_on_targets"]
    return {
        "params": {"min_members": min_members, "max_rows": max_rows},
        "summary": {"global_clusters_touching_targets": len(rows),
                    "target_raters_in_global_clusters": sum(r["members_on_targets"] for r in rows)},
        "per_handle": dict(per_handle),
        "rows": rows[:max_rows],
    }


def stance_profile(rater_note_dir: dict, note_class: dict, note_handle: dict) -> dict:
    """Per handle: how many ratings on its notes help vs hurt the target."""
    out = defaultdict(lambda: {"pro_target": 0, "anti_target": 0, "unknown": 0})
    for r, notes in rater_note_dir.items():
        for n, d in notes.items():
            out[note_handle.get(n, "unknown")][note_stance(note_class.get(n), d)] += 1
    return {h: dict(v) for h, v in out.items()}


def members_stance(members: list, rater_note_dir: dict, note_class: dict) -> dict:
    counts = {"pro_target": 0, "anti_target": 0, "unknown": 0}
    for m in members:
        for n, d in (rater_note_dir.get(m) or {}).items():
            counts[note_stance(note_class.get(n), d)] += 1
    known = counts["pro_target"] + counts["anti_target"]
    dominant = None
    if known:
        dominant = "pro_target" if counts["pro_target"] >= counts["anti_target"] else "anti_target"
    return {**counts, "dominant": dominant,
            "dominant_share": round(max(counts["pro_target"], counts["anti_target"]) / known, 4) if known else None}


def _first_times(ratings_by_note: dict) -> dict:
    times: dict = defaultdict(dict)
    for nid, rs in ratings_by_note.items():
        for r in rs:
            pid = r.get("participantId")
            if pid:
                t = int(r["createdAtMillis"])
                prev = times[pid].get(nid)
                times[pid][nid] = t if prev is None else min(prev, t)
    return times


def _sync_edges(times: dict, window_ms: int, min_overlap: float, min_shared: int, min_notes: int) -> list:
    """Pairs whose synchronized share (notes both rated within window_ms of each other, over the
    union of their notes) is >= min_overlap with >= min_shared such notes. Candidates come from a
    sparse product over (note, time bucket) tokens, which over-counts by allowing up to two windows;
    every candidate is then checked exactly."""
    keys = sorted(r for r, nt in times.items() if len(nt) >= max(min_notes, min_shared))
    if len(keys) < 2:
        return []
    note_ids: dict = {}
    rows, notes, ts = [], [], []
    for i, r in enumerate(keys):
        for n, t in times[r].items():
            rows.append(i)
            notes.append(note_ids.setdefault(n, len(note_ids)))
            ts.append(t)
    rows_a = np.asarray(rows, dtype=np.int64)
    notes_a = np.asarray(notes, dtype=np.int64)
    bucket = np.asarray(ts, dtype=np.int64) // window_ms
    bucket -= bucket.min() - 1
    span = int(bucket.max()) + 2
    exact = notes_a * span + bucket
    spread = np.concatenate([exact - 1, exact, exact + 1])
    vocab, inv = np.unique(np.concatenate([exact, spread]), return_inverse=True)
    n = len(rows_a)
    shape = (len(keys), len(vocab))
    a = sparse.csr_matrix((np.ones(n, dtype=np.float32), (rows_a, inv[:n])), shape=shape)
    b = sparse.csr_matrix((np.ones(3 * n, dtype=np.float32), (np.tile(rows_a, 3), inv[n:])), shape=shape)
    n_notes = np.bincount(rows_a, minlength=len(keys)).astype(np.float64)
    out = []
    for i, j, cnt in overlap_pairs(a, b):
        upper = cnt / np.maximum(n_notes[i], n_notes[j])
        sel = (cnt >= min_shared) & (upper >= min_overlap - 1e-12)
        for x, y in zip(i[sel], j[sel]):
            ra, rb = keys[x], keys[y]
            ta, tb = times[ra], times[rb]
            synced = sum(1 for nn in ta.keys() & tb.keys() if abs(ta[nn] - tb[nn]) <= window_ms)
            if synced < min_shared:
                continue
            sim = synced / len(ta.keys() | tb.keys())
            if sim >= min_overlap:
                out.append((ra, rb, sim))
    return out


def find_sync_corating_clusters(ratings_by_note: dict, window_ms: int, min_overlap: float = 0.3,
                                min_shared: int = 3, min_cluster_size: int = 2, min_notes: int = 3) -> list:
    """V11: raters who repeatedly rate the same notes within window_ms of each other.

    Pair similarity is the number of shared notes rated within the window of each other over the
    union of the two raters' notes; pairs also need at least min_shared such notes. Like-minded
    raters who rate the same notes hours apart do not link; accounts acting together do."""
    times = _first_times(ratings_by_note)
    window_ms = max(int(window_ms), 1)
    edges = _sync_edges(times, window_ms, min_overlap, min_shared, min_notes)
    weights = {(a, b): s for a, b, s in edges}
    uf = _UnionFind()
    for a, b, _s in edges:
        uf.union(a, b)
    clusters = []
    for members in uf.groups().values():
        if len(members) < min_cluster_size:
            continue
        members = sorted(members)
        notes = set().union(*(set(times[m]) for m in members))
        overlaps = [weights.get((a, b), 0.0) for i, a in enumerate(members) for b in members[i + 1:]][:20000]
        rec = _cluster_record("Y", members, notes, overlaps, "mean_pairwise_sync_overlap")
        starts = sorted(min(t for t in times[m].values()) for m in members)
        rec["window_minutes"] = round(window_ms / 60000, 2)
        rec["first_rating_span_ms"] = starts[-1] - starts[0]
        clusters.append(rec)
    clusters.sort(key=lambda c: (-c["size"], -c["mean_pairwise_sync_overlap"], c["cluster_id"]))
    return clusters


def _shuffle_rater_delays(times: dict, rng) -> dict:
    """Each rater keeps its notes and the multiset of its delays (rating time minus the note's first
    rating time), with the delays permuted across that rater's notes."""
    first: dict = {}
    for nt in times.values():
        for n, t in nt.items():
            if n not in first or t < first[n]:
                first[n] = t
    out = {}
    for pid in sorted(times):
        notes = sorted(times[pid])
        delays = [times[pid][n] - first[n] for n in notes]
        rng.shuffle(delays)
        out[pid] = {n: first[n] + dl for n, dl in zip(notes, delays)}
    return out


def sync_corating_null(ratings_by_note: dict, window_ms: int, min_overlap: float, min_shared: int,
                       min_notes: int, permutations: int = 10, seed: int = 12345) -> list:
    """Largest synchronized-co-rating cluster after permuting each rater's rating delays across
    their own notes: same raters, same notes, same per-rater earliness, cross-rater synchrony broken.

    Raters who always rate at the same delay after a note appears (very early followers, or bots
    firing on note creation) keep their synchrony under this null, so timing alone cannot separate
    them; concentration, tag lockstep and global clusters cover that case."""
    rng = random.Random(seed)
    times = _first_times(ratings_by_note)
    window_ms = max(int(window_ms), 1)
    out = []
    for _ in range(max(0, permutations)):
        edges = _sync_edges(_shuffle_rater_delays(times, rng), window_ms, min_overlap, min_shared, min_notes)
        uf = _UnionFind()
        for x, y, _s in edges:
            uf.union(x, y)
        out.append(max((len(g) for g in uf.groups().values()), default=0))
    return out
