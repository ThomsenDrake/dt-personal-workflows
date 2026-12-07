"""Do a rater group's accounts look like real long-running raters or like new, narrow, fast accounts?

The public dataset has no account-creation time, so a rater's first rating stands in for when they
joined. Each group is compared with baselines drawn from the same accounts' raters:

- start date: when members first rated, and whether more of them started on the same day than a
  month-matched draw from the baseline pool would produce;
- standing: enrollment state (earned in, earned out, removed) and modelling population;
- breadth: lifetime ratings and the share of them on the audited accounts;
- speed: hours from a note's creation to the rating, compared with other raters on the same note.

Counts only.
"""
from __future__ import annotations

import random
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from .blocs import pct, votes

DAY = 86_400_000
HOUR = 3_600_000
YEAR = 365 * DAY


def _q(vals: list, p: float):
    if not vals:
        return None
    s = sorted(vals)
    return s[min(len(s) - 1, int(p * len(s)))]


def _month(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m")


def _batch(days: list) -> tuple[int, int]:
    c = Counter(days)
    return (max(c.values()) if c else 0), sum(1 for v in c.values() if v >= 5)


def start_dates(group: set, activity: dict, pool: set, now_ms: int, draws: int = 300, seed: int = 7) -> dict:
    """First-rating dates of a group and a same-day batching test: the largest number of members who
    started on one day, and the days with 5+ starts, against draws that keep each member's start
    month but take the day from a random rater outside the group who started that month (any day
    of the month when no outside rater did)."""
    rng = random.Random(seed)
    days_by_month: dict = defaultdict(list)
    for p in pool - group:
        a = activity.get(p)
        if a and a["first_ms"]:
            days_by_month[_month(a["first_ms"])].append(a["first_ms"] // DAY)
    firsts = [activity[p]["first_ms"] for p in group if p in activity and activity[p]["first_ms"]]
    months = [_month(f) for f in firsts]
    obs_max, obs_days5 = _batch([f // DAY for f in firsts])
    null_max, null_days5 = [], []
    for m in set(months):
        if not days_by_month.get(m):
            first = datetime.strptime(m + "-01", "%Y-%m-%d").replace(tzinfo=timezone.utc)
            nxt = datetime(first.year + (first.month == 12), first.month % 12 + 1, 1, tzinfo=timezone.utc)
            start = int(first.timestamp() * 1000) // DAY
            days_by_month[m] = list(range(start, start + (nxt - first).days))
    for _ in range(draws if firsts else 0):
        m, d5 = _batch([rng.choice(days_by_month[m]) for m in months])
        null_max.append(m)
        null_days5.append(d5)
    null_max.sort()
    null_days5.sort()
    p95 = lambda v: v[int(0.95 * len(v))] if v else None  # noqa: E731
    return {
        "members_with_ratings": len(firsts),
        "median_first_rating_month": _month(int(statistics.median(firsts))) if firsts else None,
        "started_before_2024_pct": pct(sum(1 for f in firsts if f < 1_704_067_200_000), len(firsts)),
        "started_last_12_months_pct": pct(sum(1 for f in firsts if f >= now_ms - YEAR), len(firsts)),
        "started_last_3_months_pct": pct(sum(1 for f in firsts if f >= now_ms - 91 * DAY), len(firsts)),
        "most_members_starting_same_day": obs_max,
        "same_day_null_median": null_max[len(null_max) // 2] if null_max else None,
        "same_day_null_p95": p95(null_max),
        "days_with_5plus_starts": obs_days5,
        "days_with_5plus_null_p95": p95(null_days5),
        "batch_above_chance": bool(null_max) and (obs_max > p95(null_max) or obs_days5 > p95(null_days5)),
    }


def standing(group: set, enrollment: dict) -> dict:
    n = len(group)
    states = Counter((enrollment.get(p) or {}).get("enrollmentState") or "unknown" for p in group)
    pops = Counter((enrollment.get(p) or {}).get("modelingPopulation") or "unknown" for p in group)
    return {"enrollment_state_pct": {k: pct(v, n) for k, v in states.most_common()},
            "modeling_population_pct": {k: pct(v, n) for k, v in pops.most_common()},
            "removed_pct": pct(states.get("removed", 0), n)}


def breadth(group: set, activity: dict, audited_ratings: Counter) -> dict:
    lifetime = [activity[p]["n"] for p in group if p in activity]
    shares = [audited_ratings[p] / activity[p]["n"] for p in group if p in activity and activity[p]["n"]]
    days = [activity[p]["active_days"] for p in group if p in activity]
    return {
        "median_lifetime_ratings": _q(lifetime, 0.5),
        "lifetime_ratings_p25_p75": [_q(lifetime, 0.25), _q(lifetime, 0.75)],
        "median_share_on_audited_accounts_pct": round(100 * _q(shares, 0.5), 2) if shares else None,
        "members_mostly_on_audited_accounts_pct": pct(sum(1 for s in shares if s > 0.5), len(shares)),
        "members_under_20_lifetime_ratings_pct": pct(sum(1 for x in lifetime if x < 20), len(lifetime)),
        "median_active_days": _q(days, 0.5),
    }


def speed(data: dict, handles: list, group_of: dict, baseline: str, compared: list) -> dict:
    """Hours from note creation to rating per group, and on each note the group's median minus the
    baseline group's median."""
    lat: dict = defaultdict(list)
    paired: dict = defaultdict(list)
    for h in handles:
        for nid, tid, cls, created, rows in votes(data.get(h) or {}):
            if not created:
                continue
            by_group: dict = defaultdict(list)
            for x in rows:
                g = group_of.get(x["participantId"])
                if g and x["createdAtMillis"] >= created:
                    hrs = (x["createdAtMillis"] - created) / HOUR
                    lat[g].append(hrs)
                    by_group[g].append(hrs)
            base = by_group.get(baseline)
            if base:
                bm = statistics.median(base)
                for g in compared:
                    if by_group.get(g):
                        paired[g].append(statistics.median(by_group[g]) - bm)
    out = {}
    for g in set(group_of.values()):
        v = lat[g]
        row = {"ratings": len(v), "median_hours": round(_q(v, 0.5), 1) if v else None,
               "within_1h_pct": pct(sum(1 for x in v if x <= 1), len(v)),
               "within_24h_pct": pct(sum(1 for x in v if x <= 24), len(v))}
        if paired.get(g):
            row["median_hours_vs_baseline_same_note"] = round(statistics.median(paired[g]), 1)
            row["notes_compared"] = len(paired[g])
            row["faster_than_baseline_pct_of_notes"] = pct(sum(1 for x in paired[g] if x < 0), len(paired[g]))
        out[g] = row
    return out


def assess(data: dict, handles: list, audited_handles: list, groups: dict, activity: dict, enrollment: dict,
           now_ms: int, draws: int = 300) -> dict:
    """All four checks for the against-poster group, the for-poster group, active mixed raters and
    every other rater on the group-defining accounts' notes."""
    named = {
        "anti": groups["anti"],
        "pro": groups["pro"],
        "active_mixed": groups["mixed"],
        "other_raters": groups["all"] - groups["anti"] - groups["pro"] - groups["mixed"],
    }
    pool = set().union(*named.values())
    audited: Counter = Counter()
    for h in audited_handles:
        for _, _, _, _, rows in votes(data.get(h) or {}):
            for x in rows:
                audited[x["participantId"]] += 1
    group_of = {p: name for name, g in named.items() for p in g}
    lat = speed(data, handles, group_of, "other_raters", ["anti", "pro", "active_mixed"])
    out = {}
    for name, g in named.items():
        out[name] = {"size": len(g), "start": start_dates(g, activity, pool, now_ms, draws),
                     "standing": standing(g, enrollment), "breadth": breadth(g, activity, audited),
                     "speed": lat.get(name) or {}}
    return out


def inauthentic_signals(result: dict, baseline: str = "other_raters") -> list[str]:
    """Plain-language list of the checks on which the against-poster group looks inauthentic
    compared with the baseline. Empty when none do."""
    a, b = result.get("anti") or {}, result.get(baseline) or {}
    signals = []
    s, bs = a.get("start") or {}, b.get("start") or {}
    if (s.get("started_last_12_months_pct") or 0) > max(10.0, 2 * (bs.get("started_last_12_months_pct") or 0)):
        signals.append("many members started rating in the last 12 months")
    if s.get("batch_above_chance"):
        signals.append("more members started rating on the same day than chance")
    br, bb = a.get("breadth") or {}, b.get("breadth") or {}
    if (br.get("members_mostly_on_audited_accounts_pct") or 0) > 20:
        signals.append("many members rate mostly the audited accounts")
    if br.get("median_lifetime_ratings") is not None and bb.get("median_lifetime_ratings") and \
            br["median_lifetime_ratings"] < 0.5 * bb["median_lifetime_ratings"]:
        signals.append("members have far shorter rating histories than other raters")
    st, bst = a.get("standing") or {}, b.get("standing") or {}
    if (st.get("removed_pct") or 0) > max(2.0, 2 * (bst.get("removed_pct") or 0)):
        signals.append("more members were removed by Community Notes than other raters")
    sp = a.get("speed") or {}
    if (sp.get("faster_than_baseline_pct_of_notes") or 0) > 65 and (sp.get("notes_compared") or 0) >= 20:
        signals.append("members rate faster than other raters on most notes")
    return signals
