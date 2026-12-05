"""Synthetic Community Notes worlds with planted campaigns, and recall / false-positive measurement.

A world has organic raters on a two-faction viewpoint axis, accounts with organic fan bases
(like-minded raters who rate most notes on that account's posts in its favour, spread over
hours, with long rating histories), other accounts built the same way, and optionally a planted campaign: a set of thin-history accounts that rate most target notes
in the target's favour within minutes of each other with identical reason tags.

Control sets mirror production (IndexReader.control_tweet_sets): by default each is a random
sample of noted posts pooled across the other accounts, so a control set has no shared fan base
while the target does. control_mode="account" uses one whole account per set instead.
"""
from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass, replace
from typing import Optional

from .analysis import ControlSet, DataBundle, analyze
from .detectors import CRH, CRNH, MISLEADING, NMR, NOT_MISLEADING
from .models import AstroturfMapperInput

T0 = 1_700_000_000_000
HOUR = 3_600_000
DETECTED = ("medium", "high", "critical")


@dataclass
class CampaignSpec:
    size: int = 15
    note_coverage: float = 0.8
    burst_minutes: int = 20
    history_ratings: int = 3
    tags: int = (1 << 10) | (1 << 17)


@dataclass
class WorldSpec:
    notes_per_account: int = 12
    organic_raters: int = 600
    general_raters_per_note: int = 25
    fans_per_account: int = 40
    fan_coverage: float = 0.5
    target_fans_per_account: Optional[int] = None
    target_fan_coverage: Optional[float] = None
    control_accounts: int = 40
    control_sets: int = 20
    control_mode: str = "pooled"
    targets: int = 1
    world_notes: int = 5000


def _pid(prefix: str, i: int, seed: int) -> str:
    return hashlib.sha256(f"{prefix}:{i}:{seed}".encode()).hexdigest().upper()


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def _level(rng: random.Random, p_helpful: float) -> str:
    if rng.random() < p_helpful:
        return "HELPFUL" if rng.random() < 0.8 else "SOMEWHAT_HELPFUL"
    return "NOT_HELPFUL"


def _tags(rng: random.Random, level: str) -> int:
    pool = range(0, 9) if level != "NOT_HELPFUL" else range(9, 21)
    return sum(1 << b for b in rng.sample(list(pool), rng.choice((1, 1, 2))))


def _status(ratings: list) -> dict:
    rs = sorted(ratings, key=lambda r: r["createdAtMillis"])
    first = None
    first_ts = 0
    helpful = 0
    for i, r in enumerate(rs, 1):
        helpful += int(r["helpfulness"] != "NOT_HELPFUL")
        if i >= 5 and first is None:
            ratio = helpful / i
            if ratio > 0.6:
                first, first_ts = CRH, r["createdAtMillis"]
            elif ratio < 0.3:
                first, first_ts = CRNH, r["createdAtMillis"]
    n = len(rs)
    ratio = helpful / n if n else 0.0
    current = CRH if n >= 5 and ratio > 0.6 else CRNH if n >= 5 and ratio < 0.3 else NMR
    last_ts = rs[-1]["createdAtMillis"] if rs else 0
    return {
        "firstNonNMRStatus": first or "",
        "timestampMillisOfFirstNonNMRStatus": first_ts,
        "currentStatus": current,
        "timestampMillisOfCurrentStatus": last_ts,
        "mostRecentNonNMRStatus": current if current != NMR else (first or ""),
    }


def synth_world(seed: int, spec: Optional[WorldSpec] = None, campaign: Optional[CampaignSpec] = None):
    """Returns (DataBundle, truth) where truth lists the planted campaign participant IDs."""
    spec = spec or WorldSpec()
    rng = random.Random(seed)
    raters = [_pid("o", i, seed) for i in range(spec.organic_raters)]
    view = {r: (1.0 if rng.random() < 0.5 else -1.0) * (0.6 + 0.4 * rng.random()) for r in raters}
    hist_size = {r: max(20, int(rng.lognormvariate(math.log(150), 0.6))) for r in raters}
    world_factor = [rng.uniform(-1, 1) for _ in range(spec.world_notes)]

    totals = {r: 0 for r in raters}
    histories = {}
    for r in raters:
        picks = rng.sample(range(spec.world_notes), min(hist_size[r], spec.world_notes))
        rows = []
        for w in picks:
            level = _level(rng, _sigmoid(3 * (0.2 + view[r] * world_factor[w])))
            rows.append((f"W{w}", {"HELPFUL": "H", "SOMEWHAT_HELPFUL": "S", "NOT_HELPFUL": "N"}[level]))
        histories[r] = rows
        totals[r] += len(rows)

    accounts = [(f"target{j}", True) for j in range(spec.targets)] + [(f"ctrl{k}", False) for k in range(spec.control_accounts)]
    camp_ids = [_pid("c", i, seed) for i in range(campaign.size)] if campaign else []
    for c in camp_ids:
        histories[c] = [(f"W{rng.randrange(spec.world_notes)}", "N") for _ in range(campaign.history_ratings)]
        totals[c] = len(histories[c])

    account_notes = {}
    note_counter = 0
    tweet_counter = 10 ** 18
    for name, is_target in accounts:
        lean = 1.0 if rng.random() < 0.5 else -1.0
        n_fans = spec.fans_per_account
        cov = spec.fan_coverage
        if is_target:
            n_fans = spec.target_fans_per_account if spec.target_fans_per_account is not None else n_fans
            cov = spec.target_fan_coverage if spec.target_fan_coverage is not None else cov
        same_side = [r for r in raters if view[r] * lean > 0]
        fans = rng.sample(same_side, min(n_fans, len(same_side)))
        notes = []
        ratings_by_note = {}
        for _ in range(spec.notes_per_account):
            note_counter += 1
            tweet_counter += rng.randint(10 ** 9, 10 ** 12)
            nid = str(10 ** 18 + note_counter)
            created = T0 + rng.randint(0, 180 * 24) * HOUR
            misleading = rng.random() < 0.9
            f_n = (-lean if misleading else lean) * (0.5 + 0.5 * rng.random())
            notes.append({
                "noteId": nid, "tweetId": str(tweet_counter), "author_participant_id": rng.choice(raters),
                "createdAtMillis": created, "classification": MISLEADING if misleading else NOT_MISLEADING,
                "summary_excerpt": f"context for post {tweet_counter} " + " ".join(rng.sample(["source", "data", "claim", "report", "study", "image", "video", "quote"], 5)),
            })
            rows = []
            general = rng.sample(raters, min(len(raters), max(1, int(rng.gauss(spec.general_raters_per_note, 5)))))
            for r in sorted(set(general) | {f for f in fans if rng.random() < cov}):
                is_fan = r in fans
                level = _level(rng, _sigmoid(3 * (0.2 + view[r] * f_n)))
                delay = rng.expovariate(1 / (4 * HOUR if is_fan else 8 * HOUR))
                rows.append({"noteId": nid, "participantId": r, "createdAtMillis": int(created + delay),
                             "helpfulness": level, "tags": _tags(rng, level)})
                totals[r] = totals.get(r, 0) + 1
            if is_target and campaign:
                if rng.random() < campaign.note_coverage:
                    trigger = created + rng.randint(1, 24) * HOUR
                    level = "NOT_HELPFUL" if misleading else "HELPFUL"
                    for c in camp_ids:
                        if rng.random() < 0.9:
                            rows.append({"noteId": nid, "participantId": c,
                                         "createdAtMillis": int(trigger + rng.uniform(0, campaign.burst_minutes) * 60000),
                                         "helpfulness": level, "tags": campaign.tags})
                            totals[c] += 1
            ratings_by_note[nid] = rows
        account_notes[name] = (notes, ratings_by_note)

    status = {}
    for notes, rbn in account_notes.values():
        for nid, rows in rbn.items():
            status[nid] = _status(rows)
    enrollment = {r: {"modelingGroup": 1 if view[r] > 0 else 2} for r in raters}
    for c in camp_ids:
        enrollment[c] = {"modelingGroup": 0}

    ctrl_names = [name for name, is_target in accounts if not is_target]
    if spec.control_mode == "pooled":
        pool = [(name, n) for name in ctrl_names for n in account_notes[name][0]]
        groups = [rng.sample(pool, min(spec.notes_per_account, len(pool))) for _ in range(spec.control_sets)]
    else:
        groups = [[(name, n) for n in account_notes[name][0]] for name in ctrl_names[:spec.control_sets]]
    controls_sets = []
    for group in groups:
        notes = [n for _, n in group]
        rbn = {n["noteId"]: account_notes[name][1][n["noteId"]] for name, n in group}
        controls_sets.append(ControlSet(notes=notes, ratings_by_note=rbn,
                                        status_by_note={n["noteId"]: status[n["noteId"]] for n in notes},
                                        rater_totals=totals))
    targets = []
    t_notes = []
    t_rbn = {}
    for name, is_target in accounts:
        if is_target:
            notes, rbn = account_notes[name]
            targets.append({"handle": name, "tweet_ids": [n["tweetId"] for n in notes], "tweets_scanned": len(notes)})
            t_notes += notes
            t_rbn.update(rbn)
    target_raters = {r["participantId"] for rows in t_rbn.values() for r in rows}
    bundle = DataBundle(
        targets=targets,
        notes=t_notes,
        ratings_by_note=t_rbn,
        status_by_note={n["noteId"]: status[n["noteId"]] for n in t_notes},
        enrollment=enrollment,
        enrollment_has_creation_time=False,
        rater_totals=totals,
        rater_histories={r: histories.get(r, []) for r in target_raters},
        global_membership=None,
        controls={t["handle"]: controls_sets for t in targets},
    )
    return bundle, {"campaign_ids": set(camp_ids)}


def eval_params(**overrides) -> AstroturfMapperInput:
    base = {"target_handles": ["target0"], "null_permutations": 30,
            "vectors": {"global_clusters": False, "enrollment_cohorts": False}}
    base.update(overrides)
    return AstroturfMapperInput(**base)


def campaign_recovered(findings: dict, truth: set, min_recall: float = 0.6, min_precision: float = 0.7) -> bool:
    clusters = list(findings.get("all_clusters") or [])
    vectors = findings.get("vectors") or {}
    clusters += (vectors.get("direction_lockstep") or {}).get("direction_clusters") or []
    clusters += (vectors.get("synchronized_corating") or {}).get("clusters") or []
    for c in clusters:
        members = set(c["member_participant_ids"])
        hit = len(members & truth)
        if truth and hit / len(truth) >= min_recall and hit / len(members) >= min_precision:
            return True
    return False


def evaluate(seeds: list, spec: Optional[WorldSpec] = None, campaign: Optional[CampaignSpec] = None,
             p: Optional[AstroturfMapperInput] = None) -> dict:
    """Per seed, analyze the same world without and with the planted campaign. Recall counts runs
    where severity is medium or above and a cluster recovers the campaign; false positives count
    clean runs at medium or above."""
    p = p or eval_params()
    campaign = campaign or CampaignSpec()
    rows = []
    for seed in seeds:
        clean, _ = synth_world(seed, spec, None)
        planted, truth = synth_world(seed, spec, campaign)
        fc = analyze(clean, p)
        fp_ = analyze(planted, p)
        sev_clean = fc["per_handle"]["target0"]["severity"]
        sev_planted = fp_["per_handle"]["target0"]["severity"]
        rows.append({
            "seed": seed,
            "clean_severity": sev_clean,
            "planted_severity": sev_planted,
            "clean_score": fc["per_handle"]["target0"]["coordination_score"],
            "planted_score": fp_["per_handle"]["target0"]["coordination_score"],
            "recovered": campaign_recovered(fp_, truth["campaign_ids"]),
        })
    n = len(rows) or 1
    detected = [r for r in rows if r["planted_severity"] in DETECTED and r["recovered"]]
    false_pos = [r for r in rows if r["clean_severity"] in DETECTED]
    return {"recall": len(detected) / n, "false_positive_rate": len(false_pos) / n, "runs": rows}


def with_campaign(c: CampaignSpec, **kw) -> CampaignSpec:
    return replace(c, **kw)
