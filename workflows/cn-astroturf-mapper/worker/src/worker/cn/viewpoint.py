"""One-factor matrix factorization of ratings, after the Community Notes scorer.

rating(u, n) ~ mu + b_u + b_n + f_u * f_n, with helpful = 1, somewhat = 0.5, not helpful = 0.
The rater factor f_u places each rater on the dominant viewpoint axis, so agreement that the
factor explains is ordinary like-minded rating. Coordination shows up as agreement in the
residuals (ratings the viewpoint does not predict) or as raters with no history to place them.
"""
from __future__ import annotations

import random
from collections import defaultdict
from typing import Optional

import numpy as np

RATING_VALUE = {"helpful": 1.0, "not_helpful": 0.0, "other": 0.5}
HCODE_VALUE = {"H": 1.0, "S": 0.5, "N": 0.0}


def fit_viewpoint(triples: list, iters: int = 400, lr: float = 0.05, reg_intercept: float = 0.15,
                  reg_factor: float = 0.03, seed: int = 12345, fixed: Optional[dict] = None) -> Optional[dict]:
    """triples: [(rater, note, value)]. Full-batch Adam on squared error with L2. fixed maps raters to
    (b_u, f_u) values that are held constant (only note and global parameters are fitted for them)."""
    if len(triples) < 20:
        return None
    raters = sorted({t[0] for t in triples})
    notes = sorted({t[1] for t in triples})
    if (len(raters) < 3 and not fixed) or len(notes) < 3:
        return None
    r_idx = {r: i for i, r in enumerate(raters)}
    n_idx = {n: i for i, n in enumerate(notes)}
    u = np.fromiter((r_idx[t[0]] for t in triples), dtype=np.int64, count=len(triples))
    v = np.fromiter((n_idx[t[1]] for t in triples), dtype=np.int64, count=len(triples))
    y = np.fromiter((float(t[2]) for t in triples), dtype=np.float64, count=len(triples))
    rng = np.random.default_rng(seed)
    params = {
        "mu": np.array([y.mean()]),
        "bu": np.zeros(len(raters)),
        "bn": np.zeros(len(notes)),
        "fu": rng.normal(0, 0.1, len(raters)),
        "fn": rng.normal(0, 0.1, len(notes)),
    }
    free = np.ones(len(raters))
    if fixed:
        for r, i in r_idx.items():
            if r in fixed:
                params["bu"][i], params["fu"][i] = fixed[r]
                free[i] = 0.0
    m = {k: np.zeros_like(p) for k, p in params.items()}
    s = {k: np.zeros_like(p) for k, p in params.items()}
    b1, b2, eps = 0.9, 0.999, 1e-8
    count = len(y)
    for step in range(1, iters + 1):
        pred = params["mu"][0] + params["bu"][u] + params["bn"][v] + params["fu"][u] * params["fn"][v]
        err = pred - y
        grads = {
            "mu": np.array([err.sum()]) / count,
            "bu": np.bincount(u, weights=err, minlength=len(raters)) / count + reg_intercept * params["bu"] / count,
            "bn": np.bincount(v, weights=err, minlength=len(notes)) / count + reg_intercept * params["bn"] / count,
            "fu": np.bincount(u, weights=err * params["fn"][v], minlength=len(raters)) / count + reg_factor * params["fu"] / count,
            "fn": np.bincount(v, weights=err * params["fu"][u], minlength=len(notes)) / count + reg_factor * params["fn"] / count,
        }
        grads["bu"] = grads["bu"] * free
        grads["fu"] = grads["fu"] * free
        for k in params:
            m[k] = b1 * m[k] + (1 - b1) * grads[k]
            s[k] = b2 * s[k] + (1 - b2) * grads[k] ** 2
            mh = m[k] / (1 - b1 ** step)
            sh = s[k] / (1 - b2 ** step)
            params[k] = params[k] - lr * mh / (np.sqrt(sh) + eps)
    pred = params["mu"][0] + params["bu"][u] + params["bn"][v] + params["fu"][u] * params["fn"][v]
    resid = y - pred
    residuals = {(triples[i][0], triples[i][1]): float(resid[i]) for i in range(len(triples))}
    fu = params["fu"]
    sign = 1.0
    if not fixed and len(fu) and np.median(fu) < 0:
        sign = -1.0
    return {
        "rater_factor": {r: float(sign * fu[i]) for r, i in r_idx.items()},
        "rater_bias": {r: float(params["bu"][i]) for r, i in r_idx.items()},
        "note_factor": {n: float(sign * params["fn"][i]) for n, i in n_idx.items()},
        "residuals": residuals,
        "rmse": float(np.sqrt(np.mean(resid ** 2))),
        "n_ratings": int(count),
        "n_raters": len(raters),
        "n_notes": len(notes),
    }


def fit_viewpoint_from_history(history_triples: list, target_triples: list, min_history: int = 10,
                               seed: int = 12345) -> Optional[dict]:
    """Two-stage fit. Rater viewpoints come from each rater's ratings outside the target notes only
    (raters with at least min_history of them); the target notes are then fitted with those rater
    parameters held fixed, and raters without enough history get no factor at all. A group that
    rates the target notes the same way therefore cannot be absorbed into its own factor: only a
    viewpoint it already showed elsewhere explains its agreement."""
    counts = defaultdict(int)
    for r, _, _ in history_triples:
        counts[r] += 1
    eligible = {r for r, c in counts.items() if c >= min_history}
    hist = fit_viewpoint([t for t in history_triples if t[0] in eligible], seed=seed)
    fixed = {r: (0.0, 0.0) for r in {t[0] for t in target_triples}}
    if hist is not None:
        for r in eligible:
            if r in hist["rater_factor"]:
                fixed[r] = (hist["rater_bias"][r], hist["rater_factor"][r])
    model = fit_viewpoint(target_triples, seed=seed, fixed=fixed)
    if model is None:
        return None
    model["rater_factor"] = {r: fixed[r][1] for r in fixed if r in eligible and hist is not None and r in hist["rater_factor"]}
    model["history_raters"] = len(model["rater_factor"])
    model["min_history"] = min_history
    return model


def _pair_residual_corr(a: str, b: str, rater_notes: dict, residuals: dict, min_shared: int) -> Optional[float]:
    shared = rater_notes.get(a, set()) & rater_notes.get(b, set())
    if len(shared) < min_shared:
        return None
    ra = np.array([residuals.get((a, n), 0.0) for n in shared])
    rb = np.array([residuals.get((b, n), 0.0) for n in shared])
    denom = float(np.sqrt((ra ** 2).sum() * (rb ** 2).sum()))
    if denom <= 1e-9:
        return None
    return float((ra * rb).sum() / denom)


def residual_agreement(members: list, rater_notes: dict, residuals: dict, min_shared: int = 2,
                       max_pairs: int = 3000) -> Optional[float]:
    vals = []
    for i, a in enumerate(members):
        for b in members[i + 1:]:
            c = _pair_residual_corr(a, b, rater_notes, residuals, min_shared)
            if c is not None:
                vals.append(c)
            if len(vals) >= max_pairs:
                break
        if len(vals) >= max_pairs:
            break
    return round(float(np.mean(vals)), 4) if vals else None


def baseline_residual_agreement(raters: list, rater_notes: dict, residuals: dict, seed: int = 12345,
                                samples: int = 3000, min_shared: int = 2) -> Optional[float]:
    if len(raters) < 2:
        return None
    rng = random.Random(seed)
    vals = []
    for _ in range(samples):
        a, b = rng.sample(raters, 2)
        c = _pair_residual_corr(a, b, rater_notes, residuals, min_shared)
        if c is not None:
            vals.append(c)
    return round(float(np.mean(vals)), 4) if vals else None


def cluster_viewpoint_metrics(clusters: list, target_rater_notes: dict, model: Optional[dict],
                              history_counts: dict, modeling_group: dict, seed: int = 12345,
                              min_history: int = 10) -> dict:
    """Per cluster: viewpoint spread, residual agreement vs random target-rater pairs, history depth
    and modelingGroup mix. explained_by_viewpoint marks clusters whose agreement the factor accounts
    for (ordinary like-minded rating) rather than coordination; it needs at least half the members
    placed on the viewpoint axis by their history and a median history of min_history ratings."""
    if model is None:
        return {"available": False, "reason": "too few ratings to fit the viewpoint model", "rows": []}
    factors = model["rater_factor"]
    residuals = model["residuals"]
    raters = sorted(r for r in target_rater_notes if r in factors)
    base = baseline_residual_agreement(raters, target_rater_notes, residuals, seed=seed)
    pop = np.array([factors[r] for r in raters]) if raters else np.array([])
    rows = []
    for c in clusters:
        members = [m for m in c["member_participant_ids"] if m in factors]
        fac = np.array([factors[m] for m in members]) if members else np.array([])
        agree = residual_agreement(members, target_rater_notes, residuals)
        hist = [history_counts.get(m, 0) for m in c["member_participant_ids"]]
        groups = defaultdict(int)
        for m in c["member_participant_ids"]:
            g = modeling_group.get(m)
            groups[str(g) if g not in (None, "") else "unknown"] += 1
        median_hist = float(np.median(hist)) if hist else 0.0
        excess = (agree - base) if agree is not None and base is not None else None
        rows.append({
            "cluster_id": c["cluster_id"],
            "members_modeled": len(members),
            "factor_mean": round(float(fac.mean()), 4) if len(fac) else None,
            "factor_std": round(float(fac.std()), 4) if len(fac) else None,
            "population_factor_std": round(float(pop.std()), 4) if len(pop) else None,
            "residual_agreement": agree,
            "baseline_residual_agreement": base,
            "excess_residual_agreement": round(excess, 4) if excess is not None else None,
            "median_history_ratings": median_hist,
            "modeling_groups": dict(sorted(groups.items())),
            "explained_by_viewpoint": bool(excess is not None and excess < 0.1 and median_hist >= min_history
                                           and len(members) * 2 >= len(c["member_participant_ids"])),
        })
    return {
        "available": True,
        "model": {k: model.get(k) for k in ("rmse", "n_ratings", "n_raters", "n_notes", "history_raters", "min_history")},
        "baseline_residual_agreement": base,
        "rows": rows,
    }
