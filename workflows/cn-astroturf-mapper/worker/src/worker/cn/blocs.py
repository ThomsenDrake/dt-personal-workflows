"""One-sided rater groups across a set of accounts, and how they recur on each account's notes.

A handle's data is {"notes": {noteId: note}, "ratings": {noteId: [rating rows]}}, as returned by
IndexReader.notes_for_tweets / ratings_for_notes. A vote is "against the poster" when the rater
calls a misleading note helpful or a not-misleading note not helpful.

Groups are built from the accounts in `handles`: raters who rated notes on at least `min_handles`
of them, at least `min_ratings` times, and voted against the poster in at least `threshold` of
those ratings (against-poster group) or at most 1 - threshold (for-poster group). Everything here
returns counts; participant IDs never leave this module except as the group sets callers pass on
to other analyses.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Optional

MISLEADING = "MISINFORMED_OR_POTENTIALLY_MISLEADING"
EPS = 1e-9


def helpful(level: str) -> bool:
    return level in ("HELPFUL", "SOMEWHAT_HELPFUL")


def against_poster(classification: str, level: str) -> bool:
    return (classification == MISLEADING) == helpful(level)


def pct(a, b) -> Optional[float]:
    return round(100 * a / b, 1) if b else None


def votes(handle_data: dict):
    """(noteId, tweetId, classification, createdAtMillis, rated rows) per note with any rating."""
    out = []
    for nid, rows in (handle_data.get("ratings") or {}).items():
        note = handle_data["notes"][nid]
        rated = [x for x in rows if x.get("helpfulness")]
        if rated:
            out.append((nid, note["tweetId"], note["classification"], int(note.get("createdAtMillis") or 0), rated))
    out.sort(key=lambda t: (t[3], t[0]))
    return out


def rater_votes(data: dict, handles: list) -> tuple[dict, dict]:
    per_rater: dict = defaultdict(list)
    handles_of: dict = defaultdict(set)
    for h in handles:
        for nid, tid, cls, _, rows in votes(data.get(h) or {}):
            for x in rows:
                per_rater[x["participantId"]].append((nid, h, cls, x["helpfulness"]))
                handles_of[x["participantId"]].add(h)
    return per_rater, handles_of


def build_groups(data: dict, handles: list, min_handles: int = 2, min_ratings: int = 5, threshold: float = 0.9) -> dict:
    """{"anti", "pro", "mixed", "active"}: sets of participant IDs, plus every rater seen ("all")."""
    per_rater, handles_of = rater_votes(data, handles)
    need = min(min_handles, len(handles))
    active = [p for p in per_rater if len(handles_of[p]) >= need and len(per_rater[p]) >= min_ratings]
    share = {p: sum(against_poster(cls, lv) for _, _, cls, lv in per_rater[p]) / len(per_rater[p]) for p in active}
    anti = {p for p in active if share[p] >= threshold - EPS}
    pro = {p for p in active if share[p] <= 1 - threshold + EPS}
    return {"anti": anti, "pro": pro, "mixed": set(active) - anti - pro, "active": set(active), "all": set(per_rater),
            "handles_of": handles_of, "per_rater": per_rater}


def recurrence(handle_data: dict, group: set) -> dict:
    """How a group shows up on one account's notes: presence, reach, how often the same members
    recur from post to post, overlap between notes and direction."""
    rows = votes(handle_data)
    posts = {t[1] for t in rows}
    member_posts: dict = defaultdict(set)
    counts, shares, sets = [], [], []
    against = total = 0
    reached_posts = set()
    for nid, tid, cls, _, rs in rows:
        g = [x for x in rs if x["participantId"] in group]
        for x in g:
            member_posts[x["participantId"]].add(tid)
            total += 1
            against += against_poster(cls, x["helpfulness"])
        counts.append(len(g))
        shares.append(100 * len(g) / len(rs))
        if g:
            sets.append({x["participantId"] for x in g})
            reached_posts.add(tid)
    jac = [len(a & b) / len(a | b) for i, a in enumerate(sets) for b in sets[i + 1:]]
    n_posts = len(posts)
    per_member = [len(v) for v in member_posts.values()]
    return {
        "group_size": len(group),
        "members_present": len(member_posts),
        "notes_reached": len(sets),
        "notes_total": len(rows),
        "posts_reached": len(reached_posts),
        "posts_total": n_posts,
        "members_on_1_post": sum(1 for v in per_member if v == 1),
        "members_on_3plus_posts": sum(1 for v in per_member if v >= 3),
        "members_on_quarter_plus_posts": sum(1 for v in per_member if n_posts and v * 4 >= n_posts),
        "members_on_half_plus_posts": sum(1 for v in per_member if n_posts and v * 2 >= n_posts),
        "max_posts_by_one_member": max(per_member, default=0),
        "median_members_per_note": statistics.median(counts) if counts else None,
        "median_share_of_note_raters_pct": round(statistics.median(shares), 1) if shares else None,
        "mean_pairwise_note_overlap": round(statistics.mean(jac), 3) if jac else None,
        "ratings": total,
        "against_poster_pct": pct(against, total),
    }


def per_account(data: dict, group_handles: list, test_handles: list, groups: dict,
                leave_one_out: bool = True, min_handles: int = 2, min_ratings: int = 5, threshold: float = 0.9) -> dict:
    """Recurrence of the against-poster group, the for-poster group and everyone else on every
    account. With leave_one_out, each group-defining account is also measured with groups rebuilt
    from the other group-defining accounts only, so the account that defined a group does not test it."""
    out = {}
    for h in list(group_handles) + [t for t in test_handles if t not in group_handles]:
        hd = data.get(h) or {}
        raters = {x["participantId"] for _, _, _, _, rs in votes(hd) for x in rs}
        entry = {
            "role": "group-defining" if h in group_handles else "test",
            "notes": len(votes(hd)),
            "raters": len(raters),
            "anti": recurrence(hd, groups["anti"]),
            "pro": recurrence(hd, groups["pro"]),
            "others": recurrence(hd, raters - groups["anti"] - groups["pro"]),
        }
        rest = [g for g in group_handles if g != h]
        if leave_one_out and h in group_handles and len(rest) >= 2:
            loo = build_groups(data, rest, min_handles, min_ratings, threshold)
            entry["anti_leave_one_out"] = recurrence(hd, loo["anti"])
            entry["pro_leave_one_out"] = recurrence(hd, loo["pro"])
            entry["others_leave_one_out"] = recurrence(hd, raters - loo["anti"] - loo["pro"])
        out[h] = entry
    return out


def _tally(per_rater: dict, members, only_misleading: bool = True) -> dict:
    h = n = 0
    for p in members:
        for _, _, cls, lv in per_rater.get(p, ()):
            if only_misleading and cls != MISLEADING:
                continue
            if helpful(lv):
                h += 1
            else:
                n += 1
    return {"helpful_or_somewhat": h, "not_helpful": n, "helpful_to_not_ratio": round(h / n, 1) if n else None,
            "helpful_pct": pct(h, h + n)}


def group_summary(data: dict, handles: list, groups: dict) -> dict:
    """Size, presence on each defining account, agreement with the group's majority on each note,
    and helpfulness on misleading notes for each group, everyone else and all raters."""
    per_rater = groups["per_rater"]
    handles_of = groups["handles_of"]

    def agreement(members: set) -> Optional[float]:
        by_note: dict = defaultdict(list)
        for p in members:
            for nid, _, _, lv in per_rater[p]:
                by_note[nid].append(helpful(lv))
        major = {nid: sum(v) * 2 >= len(v) for nid, v in by_note.items()}
        agree = sum(1 for p in members for nid, _, _, lv in per_rater[p] if helpful(lv) == major[nid])
        total = sum(len(per_rater[p]) for p in members)
        return pct(agree, total)

    everyone = groups["all"]
    one_sided_any = groups["anti"] | groups["pro"]
    return {
        "raters": len(everyone),
        "active_multi_account_raters": len(groups["active"]),
        "one_sided_pct_of_active": pct(len(one_sided_any), len(groups["active"])),
        "anti": {"size": len(groups["anti"]), "present_on": {h: sum(1 for p in groups["anti"] if h in handles_of[p]) for h in handles},
                 "agreement_with_group_majority_pct": agreement(groups["anti"]), "on_misleading_notes": _tally(per_rater, groups["anti"])},
        "pro": {"size": len(groups["pro"]), "present_on": {h: sum(1 for p in groups["pro"] if h in handles_of[p]) for h in handles},
                "agreement_with_group_majority_pct": agreement(groups["pro"]), "on_misleading_notes": _tally(per_rater, groups["pro"])},
        "everyone_else_on_misleading_notes": _tally(per_rater, everyone - groups["anti"]),
        "unconnected_on_misleading_notes": _tally(per_rater, everyone - one_sided_any),
        "all_raters_on_misleading_notes": _tally(per_rater, everyone),
        "anti_to_pro_ratio": round(len(groups["anti"]) / len(groups["pro"]), 2) if groups["pro"] else None,
    }
