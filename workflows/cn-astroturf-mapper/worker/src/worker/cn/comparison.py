"""The same group rule on comparison sets of accounts, so a target's against : for imbalance can be
read against what other accounts draw. Sets of different sizes are not directly comparable, so
every pair inside each set is measured too."""
from __future__ import annotations

import itertools

from .blocs import build_groups, pct, votes


def measure(data: dict, handles: list, min_handles: int = 2, min_ratings: int = 5, threshold: float = 0.9) -> dict:
    g = build_groups(data, handles, min_handles, min_ratings, threshold)
    active = len(g["active"])
    return {
        "handles": list(handles),
        "noted_posts": {h: len({t[1] for t in votes(data.get(h) or {})}) for h in handles},
        "raters": len(g["all"]),
        "active_multi_account_raters": active,
        "anti": len(g["anti"]),
        "pro": len(g["pro"]),
        "anti_to_pro_ratio": round(len(g["anti"]) / len(g["pro"]), 2) if g["pro"] else None,
        "one_sided_pct_of_active": pct(len(g["anti"]) + len(g["pro"]), active),
    }


def compare(data: dict, target_handles: list, sets: dict, min_handles: int = 2, min_ratings: int = 5,
            threshold: float = 0.9) -> dict:
    """{"sets": {name: whole-set measure}, "pairs": {name: [pair measures]}} for the target accounts
    (under "target") and every comparison set. Accounts with no noted posts are dropped from a set
    and listed under "missing"."""
    all_sets = {"target": list(target_handles), **{k: list(v) for k, v in sets.items()}}
    out: dict = {"sets": {}, "pairs": {}, "missing": {}}
    for name, handles in all_sets.items():
        usable = [h for h in handles if votes(data.get(h) or {})]
        missing = [h for h in handles if h not in usable]
        if missing:
            out["missing"][name] = missing
        if len(usable) < 2:
            continue
        out["sets"][name] = measure(data, usable, min_handles, min_ratings, threshold)
        out["pairs"][name] = [measure(data, list(pair), min_handles, min_ratings, threshold)
                              for pair in itertools.combinations(usable, 2)]
    return out


def target_is_unusual(result: dict) -> dict:
    """Whether the target's against : for ratio is above every comparison set's, whole-set and
    pair-by-pair."""
    target = (result.get("sets") or {}).get("target")
    others = {k: v for k, v in (result.get("sets") or {}).items() if k != "target"}
    if not target or not others or target.get("anti_to_pro_ratio") is None:
        return {"tested": False}
    other_ratios = [v["anti_to_pro_ratio"] for v in others.values() if v.get("anti_to_pro_ratio") is not None]
    target_pairs = [p["anti_to_pro_ratio"] for p in result["pairs"].get("target") or [] if p.get("anti_to_pro_ratio") is not None]
    other_pairs = [p["anti_to_pro_ratio"] for k, ps in result["pairs"].items() if k != "target"
                   for p in ps if p.get("anti_to_pro_ratio") is not None and p.get("active_multi_account_raters", 0) >= 20]
    return {
        "tested": bool(other_ratios),
        "target_ratio": target["anti_to_pro_ratio"],
        "highest_comparison_ratio": max(other_ratios) if other_ratios else None,
        "target_pair_ratio_range": [min(target_pairs), max(target_pairs)] if target_pairs else None,
        "comparison_pair_ratio_range": [min(other_pairs), max(other_pairs)] if other_pairs else None,
        "unusual": bool(other_ratios) and target["anti_to_pro_ratio"] > max(other_ratios),
    }
