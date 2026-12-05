"""Per-handle run history, run-to-run diffs and webhook alerts."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Optional

import httpx

from . import config
from .graph import jaccard
from .models import SEVERITY_ORDER, severity_at_least

NEW_CLUSTER_MAX_JACCARD = 0.5


def _safe(handle: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", handle.lower())


NAMESPACES = ("adhoc", "watch")


def _handle_dir(handle: str, root: Optional[str] = None, namespace: str = "adhoc") -> str:
    if namespace not in NAMESPACES:
        raise ValueError(f"unknown history namespace {namespace!r}")
    return os.path.join(root or config.index_root(), "runs", namespace, _safe(handle))


def _cluster_sets(findings: dict, handle: str) -> dict:
    v = findings["per_handle"][handle]
    ids = {c["cluster_id"] for c in v.get("clusters") or []}
    ids |= set(v.get("direction_cluster_ids") or [])
    ids |= set(v.get("sync_cluster_ids") or [])
    out = {}
    pools = list(findings.get("all_clusters") or [])
    vectors = findings.get("vectors") or {}
    pools += (vectors.get("direction_lockstep") or {}).get("direction_clusters") or []
    pools += (vectors.get("synchronized_corating") or {}).get("clusters") or []
    for c in pools:
        if c["cluster_id"] in ids:
            out[c["cluster_id"]] = sorted(c["member_participant_ids"])
    return out


def summarize(findings: dict, handle: str, run_meta: dict) -> dict:
    v = findings["per_handle"][handle]
    return {
        "handle": handle,
        "run_id": run_meta.get("run_id"),
        "recorded_at": run_meta.get("recorded_at") or datetime.now(timezone.utc).isoformat(),
        "snapshot_key": run_meta.get("snapshot_key"),
        "severity": v.get("severity"),
        "coordination_score": v.get("coordination_score"),
        "notes": v.get("notes_on_their_posts", 0),
        "note_ids": v.get("note_ids") or [],
        "metrics": v.get("metrics") or {},
        "clusters": _cluster_sets(findings, handle),
    }


def _load(path: str) -> Optional[dict]:
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load_latest(handle: str, root: Optional[str] = None, namespace: str = "adhoc") -> Optional[dict]:
    return _load(os.path.join(_handle_dir(handle, root, namespace), "latest.json"))


def baseline(handle: str, run_id: Optional[str], root: Optional[str] = None, namespace: str = "adhoc") -> Optional[dict]:
    """The run to diff against: the latest committed run, or the one before it when the latest is
    this same run (an activity or workflow retry after a commit)."""
    d = _handle_dir(handle, root, namespace)
    latest = _load(os.path.join(d, "latest.json"))
    if latest is not None and run_id and latest.get("run_id") == run_id:
        return _load(os.path.join(d, "previous.json"))
    return latest


def diff(prev: Optional[dict], cur: dict) -> dict:
    if prev is None:
        return {"first_run": True, "severity_change": None, "score_delta": None,
                "new_clusters": sorted(cur["clusters"]), "new_notes": len(cur["note_ids"])}
    prev_sets = [set(m) for m in (prev.get("clusters") or {}).values()]
    new_clusters = []
    for cid, members in cur["clusters"].items():
        s = set(members)
        if all(jaccard(s, p) < NEW_CLUSTER_MAX_JACCARD for p in prev_sets):
            new_clusters.append(cid)
    sev_prev, sev_cur = prev.get("severity"), cur.get("severity")
    score_prev, score_cur = prev.get("coordination_score"), cur.get("coordination_score")
    return {
        "first_run": False,
        "previous_run_id": prev.get("run_id"),
        "previous_recorded_at": prev.get("recorded_at"),
        "severity_change": None if sev_prev == sev_cur else {"from": sev_prev, "to": sev_cur},
        "severity_increased": (sev_prev in SEVERITY_ORDER and sev_cur in SEVERITY_ORDER
                               and SEVERITY_ORDER.index(sev_cur) > SEVERITY_ORDER.index(sev_prev)),
        "score_delta": round(score_cur - score_prev, 1) if score_prev is not None and score_cur is not None else None,
        "new_clusters": sorted(new_clusters),
        "new_notes": len(set(cur["note_ids"]) - set(prev.get("note_ids") or [])),
    }


def changes(findings: dict, run_meta: dict, root: Optional[str] = None, namespace: str = "adhoc") -> tuple[dict, dict]:
    """Read-only: per handle, the summary of this run and its diff against the baseline."""
    summaries, diffs = {}, {}
    for handle in findings.get("per_handle") or {}:
        cur = summarize(findings, handle, run_meta)
        summaries[handle] = cur
        diffs[handle] = diff(baseline(handle, run_meta.get("run_id"), root, namespace), cur)
    return summaries, diffs


def _write(path: str, obj: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def commit(summaries: dict, root: Optional[str] = None, namespace: str = "adhoc") -> int:
    """Store each handle's summary as its latest run. Idempotent per run_id: committing the same run
    again leaves the history unchanged. Returns the number of handles written."""
    written = 0
    for handle, cur in summaries.items():
        d = _handle_dir(handle, root, namespace)
        os.makedirs(d, exist_ok=True)
        latest_path = os.path.join(d, "latest.json")
        latest = _load(latest_path)
        if latest is not None and latest.get("run_id") == cur.get("run_id"):
            continue
        stamp = (cur.get("recorded_at") or datetime.now(timezone.utc).isoformat()).replace(":", "-")
        _write(os.path.join(d, f"{stamp}.json"), cur)
        if latest is not None:
            _write(os.path.join(d, "previous.json"), latest)
        _write(latest_path, cur)
        written += 1
    return written


def record(findings: dict, run_meta: dict, root: Optional[str] = None, namespace: str = "adhoc") -> dict:
    """Diff and commit in one step; returns {handle: diff vs the previous run}."""
    summaries, diffs = changes(findings, run_meta, root, namespace)
    commit(summaries, root, namespace)
    return diffs


def alerts_for(findings: dict, changes: dict, min_severity: str, on_new_clusters: bool) -> list[str]:
    """One line per handle that is at/above min_severity and either got worse or gained a cluster.
    Cluster IDs are pseudonymous hashes; no participant IDs are included."""
    lines = []
    for handle, ch in changes.items():
        v = findings["per_handle"][handle]
        sev = v.get("severity")
        if not severity_at_least(sev, min_severity):
            continue
        reasons = []
        if ch.get("first_run"):
            reasons.append("first audit")
        if ch.get("severity_increased"):
            reasons.append(f"severity {ch['severity_change']['from']} -> {ch['severity_change']['to']}")
        if on_new_clusters and ch.get("new_clusters") and not ch.get("first_run"):
            reasons.append(f"new coordination clusters: {', '.join(ch['new_clusters'][:5])}")
        if not reasons:
            continue
        lines.append(f"@{handle}: severity {sev} (score {v.get('coordination_score')}), "
                     f"{v.get('notes_on_their_posts', 0)} noted posts; " + "; ".join(reasons))
    return lines


async def send_alert(lines: list[str], url: Optional[str] = None) -> dict:
    url = url or config.alert_webhook_url()
    if not lines:
        return {"sent": False, "reason": "nothing to alert"}
    if not url:
        return {"sent": False, "reason": "CN_ALERT_WEBHOOK_URL not set", "lines": lines}
    text = "Community Notes coordination watch (hypotheses for human review, pseudonymous IDs only)\n" + "\n".join(f"- {x}" for x in lines)
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.post(url, json={"text": text})
    return {"sent": r.status_code < 300, "status_code": r.status_code, "lines": lines}
