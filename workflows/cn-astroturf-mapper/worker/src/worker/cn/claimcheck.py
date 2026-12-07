"""Check a claim of Community Notes brigading against the public dataset.

The claim names target accounts (group_handles). The check builds the one-sided rater groups on
those accounts, measures how they recur on every account (with a leave-one-out rebuild), whether
their accounts look authentic, and how their against : for imbalance compares with other accounts,
then gives a fixed verdict per check. The verdict table is computed here; a model may only write a
summary that repeats it.

PRIVACY GUARDRAIL: pseudonymous participant IDs are used to build groups and never appear in the
output; assert_no_participant_ids enforces this on the result and the report.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Optional

from . import authenticity, blocs, comparison
from .models import ClaimCheckInput

DISCLAIMER = ("Counts from X's public Community Notes data. Groups are defined by how raters voted, not by who "
              "they are; pseudonymous participant IDs are never resolved to accounts. A consistent result does not "
              "prove coordination and an inconsistent one does not rule out real people coordinating through "
              "established accounts.")

_HEX_RUN = re.compile(r"[0-9A-Fa-f]{12,}")
_ID_LIKE = re.compile(r"[0-9A-Fa-f]{32,}")


def norm(handles) -> list[str]:
    out: list[str] = []
    for h in handles or []:
        h = h.strip().lstrip("@")
        if h and h not in out:
            out.append(h)
    return out


def load_data(reader, targets: list, handles: list) -> dict:
    by_handle = {t["handle"]: t.get("tweet_ids") or [] for t in targets}
    data = {}
    for h in handles:
        notes = {n["noteId"]: n for n in reader.notes_for_tweets(by_handle.get(h) or [])}
        data[h] = {"notes": notes, "ratings": reader.ratings_for_notes(list(notes))}
    return data


def outcomes(reader, data: dict, handles: list, control_sets: int, exclude: set) -> dict:
    """Share of misleading notes on the group-defining accounts now rated Helpful, against matched
    control sets of other noted posts."""
    crh = "CURRENTLY_RATED_HELPFUL"
    mis = [nid for h in handles for nid, n in data[h]["notes"].items() if n["classification"] == blocs.MISLEADING]
    st = reader.status_for_notes(mis)
    with_status = [n for n in mis if n in st]
    shown = sum(1 for n in with_status if (st[n].get("currentStatus") or "") == crh)
    sample = sorted({n["tweetId"] for h in handles for n in data[h]["notes"].values()})
    controls = []
    for tids in reader.control_tweet_sets(sample, control_sets, exclude=exclude) if control_sets > 0 else []:
        cn = [n["noteId"] for n in reader.notes_for_tweets(tids) if n["classification"] == blocs.MISLEADING]
        cst = reader.status_for_notes(cn)
        have = [n for n in cn if n in cst]
        controls.append(blocs.pct(sum(1 for n in have if (cst[n].get("currentStatus") or "") == crh), len(have)))
    vals = [c for c in controls if c is not None]
    return {"misleading_notes_with_status": len(with_status), "rated_helpful": shown,
            "rated_helpful_pct": blocs.pct(shown, len(with_status)), "control_sets": len(controls),
            "control_rated_helpful_pct_mean": round(sum(vals) / len(vals), 1) if vals else None}


def run(reader, targets: list, p: ClaimCheckInput, now_ms: Optional[int] = None) -> tuple[dict, set]:
    """(findings, participant IDs seen). Findings hold counts only."""
    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    group_handles = norm(p.group_handles)
    test_handles = [h for h in norm(p.test_handles) if h not in group_handles]
    sets = {k: norm(v) for k, v in p.comparison_sets.items()}
    handles = norm(group_handles + test_handles + [h for v in sets.values() for h in v])
    data = load_data(reader, targets, handles)
    kw = {"min_handles": p.min_handles, "min_ratings": p.min_ratings, "threshold": p.one_sided_threshold}
    groups = blocs.build_groups(data, group_handles, **kw)
    seen = {x["participantId"] for hd in data.values() for rows in hd["ratings"].values() for x in rows}
    everyone = groups["all"]
    activity = reader.rater_activity(sorted(everyone))
    enrollment = reader.enrollment_for(sorted(everyone))
    auth = authenticity.assess(data, group_handles, group_handles + test_handles, groups, activity, enrollment,
                               now_ms, p.batch_null_draws)
    findings = {
        "group_handles": group_handles,
        "test_handles": test_handles,
        "coverage": {h: {"posts_scanned": len(next((t.get("tweet_ids") or [] for t in targets if t["handle"] == h), [])),
                         "noted_posts": len({n["tweetId"] for n in data[h]["notes"].values()}),
                         "notes": len(data[h]["notes"]),
                         "ratings": sum(len(v) for v in data[h]["ratings"].values())} for h in handles},
        "definition": {"min_handles": p.min_handles, "min_ratings": p.min_ratings, "one_sided_threshold": p.one_sided_threshold},
        "groups": blocs.group_summary(data, group_handles, groups),
        "per_account": blocs.per_account(data, group_handles, test_handles, groups, p.leave_one_out, **kw),
        "authenticity": auth,
        "inauthentic_signals": authenticity.inauthentic_signals(auth),
        "outcomes": outcomes(reader, data, group_handles, p.control_sets,
                             {t for tt in targets for t in tt.get("tweet_ids") or []}),
        "comparison": comparison.compare(data, group_handles, sets, **kw) if sets else None,
    }
    if findings["comparison"]:
        findings["comparison"]["verdict"] = comparison.target_is_unusual(findings["comparison"])
    return findings, seen


def _within(observed, claimed, low: float, high: float) -> Optional[bool]:
    if observed is None or not claimed:
        return None
    return low <= observed / claimed <= high


def _row(check_id: str, check: str, claimed, observed, ok: Optional[bool], note: str = "") -> dict:
    return {"check_id": check_id, "check": check, "claimed": claimed, "observed": observed,
            "verdict": "not tested" if ok is None else ("consistent" if ok else "not consistent"), "note": note}


def verdicts(findings: dict, claim) -> list[dict]:
    """The fixed verdict table. Numbers stated in the claim are checked when given; the recurrence,
    authenticity and comparison checks always run."""
    g = findings["groups"]
    rows = []
    rows.append(_row("C1", "Size of the one-sided group against the targets", claim.group_size, g["anti"]["size"],
                     _within(g["anti"]["size"], claim.group_size, 0.5, 2.0), "within a factor of 2"))
    agree = g["anti"]["agreement_with_group_majority_pct"]
    rows.append(_row("C2", "How often group members vote with the group's majority (%)", claim.agreement_pct, agree,
                     None if agree is None or claim.agreement_pct is None else abs(agree - claim.agreement_pct) <= 3,
                     "within 3 points"))
    tally = g["anti"]["on_misleading_notes"]
    ratio = tally["helpful_to_not_ratio"]
    if ratio is None and tally["helpful_or_somewhat"]:
        ratio_ok, ratio_shown = True, f"{tally['helpful_or_somewhat']} : 0"
    else:
        ratio_ok, ratio_shown = (None if ratio is None else ratio >= 0.5 * (claim.helpful_ratio or 0)), ratio
    rows.append(_row("C3", "Helpful : not helpful on misleading notes on the targets, group members", claim.helpful_ratio,
                     ratio_shown, None if claim.helpful_ratio is None else ratio_ok, "at least half the claimed ratio"))
    base = g["everyone_else_on_misleading_notes"]["helpful_pct"]
    rows.append(_row("C4", "Helpful rate of raters outside the group on the same notes (%)", claim.unconnected_helpful_pct, base,
                     None if base is None or claim.unconnected_helpful_pct is None else abs(base - claim.unconnected_helpful_pct) <= 10,
                     "within 10 points"))
    for h, n in (claim.present_on or {}).items():
        h = h.lstrip("@")
        obs = g["anti"]["present_on"].get(h)
        rows.append(_row(f"C5:{h}", f"Group members who rated notes on @{h}", n, obs, _within(obs, n, 0.5, 2.0),
                         "within a factor of 2"))
    recur = []
    for h, e in findings["per_account"].items():
        r = e.get("anti_leave_one_out") or e["anti"]
        if r["members_present"]:
            recur.append((h, r["members_on_half_plus_posts"], r["members_present"]))
    fixed = sum(x[1] for x in recur)
    present = sum(x[2] for x in recur)
    rows.append(_row("C6", "The same accounts keep showing up (members on at least half of an account's noted posts)",
                     "same accounts recur", f"{fixed} of {present} member appearances",
                     None if not present else fixed >= 0.25 * present,
                     "consistent when at least a quarter of present members rated half or more of the posts"))
    signals = findings["inauthentic_signals"]
    rows.append(_row("C7", "Group accounts look inauthentic (new, narrow, removed, batch-enrolled or fast)",
                     "inauthentic accounts", "; ".join(signals) or "no signals",
                     bool(signals) if findings["authenticity"]["anti"]["size"] else None,
                     "consistent when any signal fires"))
    cmp = (findings.get("comparison") or {}).get("verdict") or {}
    rows.append(_row("C8", "The against : for imbalance is larger than on comparison accounts", "unusual imbalance",
                     None if not cmp.get("tested") else f"{cmp['target_ratio']} vs at most {cmp['highest_comparison_ratio']}",
                     cmp.get("unusual") if cmp.get("tested") else None))
    return rows


def deterministic_summary(rows: list) -> str:
    good = [r["check"] for r in rows if r["verdict"] == "consistent"]
    bad = [r["check"] for r in rows if r["verdict"] == "not consistent"]
    parts = []
    if good:
        parts.append("Consistent with the data: " + "; ".join(good) + ".")
    if bad:
        parts.append("Not consistent with the data: " + "; ".join(bad) + ".")
    return " ".join(parts) or "No check could be tested."


def summary_prompt(claim_text: str, rows: list) -> str:
    return ("A claim about Community Notes brigading was checked against X's public Community Notes data. Below are "
            "the checks with the verdict each received. Copy every verdict exactly, then write a short plain-language "
            "summary (under 150 words) of what the checks show. Use only numbers that appear in the table, do not add "
            "new conclusions, and never mention participant IDs or try to identify accounts.\n\nClaim:\n"
            + (claim_text or "(not given)") + "\n\nChecks:\n" + json.dumps(rows, indent=1, default=str))


def validate_summary(parsed: dict, rows: list) -> tuple[bool, list]:
    """The model's verdicts must match the table exactly and its summary must hold no ID-like strings."""
    want = {r["check_id"]: r["verdict"] for r in rows}
    got = {v.get("check_id"): v.get("verdict") for v in parsed.get("verdicts") or []}
    problems = [f"{k}: table says {v}, summary says {got.get(k)}" for k, v in want.items() if got.get(k) != v]
    if _HEX_RUN.search(parsed.get("summary") or ""):
        problems.append("summary contains an ID-like string")
    return not problems, problems


def assert_no_participant_ids(obj, seen: set) -> None:
    """Raise if any participant ID (or a 12+ character prefix of one), or any ID-like 32+ character
    hex string, appears in obj."""
    text = obj if isinstance(obj, str) else json.dumps(obj, default=str)
    if _ID_LIKE.search(text):
        raise RuntimeError("an ID-like string reached the claim-check output; refusing to return it")
    prefixes = {s[:12].upper() for s in seen if s}
    for m in _HEX_RUN.finditer(text):
        tok = m.group(0).upper()
        if any(tok[i:i + 12] in prefixes for i in range(len(tok) - 11)):
            raise RuntimeError("a participant ID reached the claim-check output; refusing to return it")


def _fmt(v) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def render_markdown(findings: dict, rows: list, summary: dict, p: ClaimCheckInput, data_sources: dict,
                    warnings: Optional[list] = None) -> str:
    g = findings["groups"]
    lines = ["# Community Notes claim check", "",
             f"- Group-defining accounts: {', '.join('@' + h for h in findings['group_handles'])}",
             f"- Test accounts: {', '.join('@' + h for h in findings['test_handles']) or 'none'}",
             f"- Snapshot: {data_sources.get('snapshot_date') or data_sources.get('snapshot_key') or 'n/a'}", ""]
    for w in warnings or []:
        lines += [f"> **WARNING:** {w}", ""]
    if p.claim_text:
        lines += ["## Claim", "", *("> " + ln for ln in p.claim_text.strip().splitlines()), ""]
    lines += ["## Verdicts", "", "| Check | Claimed | Observed | Verdict |", "|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['check']} | {_fmt(r['claimed'])} | {_fmt(r['observed'])} | **{r['verdict']}** |")
    lines += ["", "## Summary", "", summary.get("text") or "", f"_({summary.get('source')})_", "",
              "## Groups", "",
              f"Rule: rated notes on at least {p.min_handles} of the group-defining accounts, at least {p.min_ratings} times, "
              f"and voted against (or for) the poster at least {round(100 * p.one_sided_threshold)}% of the time.", "",
              "| | Against the poster | For the poster |", "|---|---|---|",
              f"| Size | {g['anti']['size']} | {g['pro']['size']} |",
              f"| Agreement with group majority (%) | {_fmt(g['anti']['agreement_with_group_majority_pct'])} | {_fmt(g['pro']['agreement_with_group_majority_pct'])} |",
              f"| Helpful : not helpful on misleading notes | {_fmt(g['anti']['on_misleading_notes']['helpful_to_not_ratio'])} | {_fmt(g['pro']['on_misleading_notes']['helpful_to_not_ratio'])} |",
              "", f"Raters outside the against-poster group call misleading notes helpful {_fmt(g['everyone_else_on_misleading_notes']['helpful_pct'])}% "
              f"of the time ({_fmt(g['unconnected_on_misleading_notes']['helpful_pct'])}% for raters in neither group); "
              f"{_fmt(g['one_sided_pct_of_active'])}% of active multi-account raters are one-sided.", "",
              "## Recurrence per account", "",
              "Leave-one-out rows rebuild the groups without the account they are measured on.", "",
              "| Account | Group | Members present | Posts reached | Median per note | On 3+ posts | On half+ posts | Against poster (%) |",
              "|---|---|---|---|---|---|---|---|"]
    for h, e in findings["per_account"].items():
        for key, label in (("anti_leave_one_out", "against (LOO)"), ("anti", "against"), ("pro_leave_one_out", "for (LOO)"),
                           ("pro", "for"), ("others", "everyone else")):
            r = e.get(key)
            if not r or (key in ("anti", "pro") and f"{key}_leave_one_out" in e):
                continue
            lines.append(f"| @{h} | {label} | {r['members_present']} | {r['posts_reached']}/{r['posts_total']} | "
                         f"{_fmt(r['median_members_per_note'])} | {r['members_on_3plus_posts']} | {r['members_on_half_plus_posts']} | "
                         f"{_fmt(r['against_poster_pct'])} |")
    a = findings["authenticity"]
    lines += ["", "## Do the accounts look authentic?", "",
              "| | Against | For | Active mixed | Other raters |", "|---|---|---|---|---|"]
    cols = ("anti", "pro", "active_mixed", "other_raters")
    for label, path in (("Median first rating", ("start", "median_first_rating_month")),
                        ("Started before 2024 (%)", ("start", "started_before_2024_pct")),
                        ("Started in the last 12 months (%)", ("start", "started_last_12_months_pct")),
                        ("Most starting on one day (chance p95)", None),
                        ("Removed (%)", ("standing", "removed_pct")),
                        ("Median lifetime ratings", ("breadth", "median_lifetime_ratings")),
                        ("Median share on audited accounts (%)", ("breadth", "median_share_on_audited_accounts_pct")),
                        ("Median hours to rate", ("speed", "median_hours")),
                        ("Faster than other raters (% of notes)", ("speed", "faster_than_baseline_pct_of_notes"))):
        if path is None:
            vals = [f"{a[c]['start']['most_members_starting_same_day']} ({_fmt(a[c]['start']['same_day_null_p95'])})" for c in cols]
        else:
            vals = [_fmt((a[c].get(path[0]) or {}).get(path[1])) for c in cols]
        lines.append(f"| {label} | " + " | ".join(vals) + " |")
    o = findings["outcomes"]
    lines += ["", f"Misleading notes on the group-defining accounts now rated Helpful: {_fmt(o['rated_helpful_pct'])}% "
              f"({o['rated_helpful']}/{o['misleading_notes_with_status']}), against {_fmt(o['control_rated_helpful_pct_mean'])}% "
              f"on {o['control_sets']} matched control sets.", ""]
    cmp = findings.get("comparison")
    if cmp:
        lines += ["## Comparison accounts", "", "| Set | Accounts | Active raters | Against : for | One-sided (%) |", "|---|---|---|---|---|"]
        for name, m in cmp["sets"].items():
            lines.append(f"| {name} | {', '.join('@' + h for h in m['handles'])} | {m['active_multi_account_raters']} | "
                         f"{_fmt(m['anti_to_pro_ratio'])} ({m['anti']} vs {m['pro']}) | {_fmt(m['one_sided_pct_of_active'])} |")
        for name, missing in (cmp.get("missing") or {}).items():
            lines.append(f"\nNo noted posts resolved for {', '.join('@' + h for h in missing)} in set {name}.")
        lines.append("")
    lines += ["---", DISCLAIMER]
    return "\n".join(lines)
