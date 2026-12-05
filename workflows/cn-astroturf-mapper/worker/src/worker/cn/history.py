"""Per-handle run history, run-to-run diffs, alert state and webhook alerts.

State lives in store.shared_backend(): blob storage when CN_BLOB_CONFIG_JSON is set (shared by
every worker), else files under CN_INDEX_DIR. Keys, per namespace ("adhoc" or "watch") and handle:
  runs/<ns>/<handle>/latest.json      the last committed run (the diff baseline)
  runs/<ns>/<handle>/previous.json    the one before it (the baseline when latest is this run)
  runs/<ns>/<handle>/<timestamp>.json every committed run
  runs/<ns>/<handle>/alert_state.json what the last DELIVERED alert covered (watch only)

Alerts compare a run with alert_state, not with the previous run, so an alert that was never
delivered fires again on the next run instead of being lost.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Optional

import httpx

from . import config
from .graph import jaccard
from .models import SEVERITY_ORDER, severity_at_least

NEW_CLUSTER_MAX_JACCARD = 0.5
NAMESPACES = ("adhoc", "watch")
MAX_ALERTED_CLUSTERS = 500


class ConcurrentHistoryError(RuntimeError):
    """Another run committed this handle's history after this run read its baseline."""


def _safe(handle: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", handle.lower())


def _backend(root: Optional[str]):
    from . import store

    return store.shared_backend(root)


def _key(handle: str, namespace: str, name: str) -> str:
    if namespace not in NAMESPACES:
        raise ValueError(f"unknown history namespace {namespace!r}")
    return f"runs/{namespace}/{_safe(handle)}/{name}"


def _get(backend, key: str) -> Optional[dict]:
    raw = backend.get(key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _put(backend, key: str, obj: dict) -> None:
    backend.put(key, json.dumps(obj, default=str).encode())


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


def load_latest(handle: str, root: Optional[str] = None, namespace: str = "adhoc") -> Optional[dict]:
    return _get(_backend(root), _key(handle, namespace, "latest.json"))


def load_alert_state(handle: str, root: Optional[str] = None, namespace: str = "watch") -> Optional[dict]:
    return _get(_backend(root), _key(handle, namespace, "alert_state.json"))


def baseline(handle: str, run_id: Optional[str], root: Optional[str] = None, namespace: str = "adhoc",
             backend=None) -> Optional[dict]:
    """The run to diff against: the latest committed run, or the one before it when the latest is
    this same run (a retry after a commit)."""
    backend = backend or _backend(root)
    latest = _get(backend, _key(handle, namespace, "latest.json"))
    if latest is not None and run_id and latest.get("run_id") == run_id:
        return _get(backend, _key(handle, namespace, "previous.json"))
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
    """Read-only: per handle, the summary of this run (with the baseline run it was diffed against)
    and the diff."""
    backend = _backend(root)
    summaries, diffs = {}, {}
    for handle in findings.get("per_handle") or {}:
        cur = summarize(findings, handle, run_meta)
        base = baseline(handle, run_meta.get("run_id"), namespace=namespace, backend=backend)
        cur["baseline_run_id"] = (base or {}).get("run_id")
        summaries[handle] = cur
        diffs[handle] = diff(base, cur)
    return summaries, diffs


def commit(summaries: dict, root: Optional[str] = None, namespace: str = "adhoc") -> int:
    """Store each handle's summary as its latest run. Idempotent per run_id. Compare-and-swap on the
    baseline: if another run committed after this one read its baseline, raise
    ConcurrentHistoryError instead of overwriting (the next run re-diffs against the newer state).
    Returns the number of handles written."""
    backend = _backend(root)
    written = 0
    for handle, cur in summaries.items():
        latest = _get(backend, _key(handle, namespace, "latest.json"))
        latest_id = (latest or {}).get("run_id")
        if latest is not None and latest_id == cur.get("run_id"):
            continue
        if latest_id != cur.get("baseline_run_id"):
            raise ConcurrentHistoryError(
                f"@{handle}: history moved to run {latest_id} after this run diffed against {cur.get('baseline_run_id')}")
        stamp = (cur.get("recorded_at") or datetime.now(timezone.utc).isoformat()).replace(":", "-")
        _put(backend, _key(handle, namespace, f"{stamp}.json"), cur)
        if latest is not None:
            _put(backend, _key(handle, namespace, "previous.json"), latest)
        _put(backend, _key(handle, namespace, "latest.json"), cur)
        written += 1
    return written


def record(findings: dict, run_meta: dict, root: Optional[str] = None, namespace: str = "adhoc") -> dict:
    """Diff and commit in one step; returns {handle: diff vs the previous run}."""
    summaries, diffs = changes(findings, run_meta, root, namespace)
    commit(summaries, root, namespace)
    return diffs


def _rank(severity: Optional[str]) -> int:
    return SEVERITY_ORDER.index(severity) if severity in SEVERITY_ORDER else -1


def pending_alerts(summaries: dict, min_severity: str, on_new_clusters: bool, root: Optional[str] = None,
                   namespace: str = "watch") -> list[dict]:
    """Alerts this run owes, compared with what the last delivered alert covered. A handle at or
    above min_severity alerts when it was never alerted, when its severity is above the alerted
    severity, or (on_new_clusters) when it has a cluster unlike every alerted cluster. Cluster IDs
    are pseudonymous hashes; no participant IDs are included."""
    backend = _backend(root)
    out = []
    for handle, cur in summaries.items():
        sev = cur.get("severity")
        if not severity_at_least(sev, min_severity):
            continue
        state = _get(backend, _key(handle, namespace, "alert_state.json"))
        reasons = []
        if state is None:
            reasons.append("first alert")
        elif _rank(sev) > _rank(state.get("severity")):
            reasons.append(f"severity {state.get('severity')} -> {sev}")
        new_clusters = []
        if on_new_clusters and state is not None:
            seen = [set(m) for m in (state.get("clusters") or {}).values()]
            new_clusters = sorted(cid for cid, members in (cur.get("clusters") or {}).items()
                                  if all(jaccard(set(members), s) < NEW_CLUSTER_MAX_JACCARD for s in seen))
            if new_clusters:
                reasons.append(f"new coordination clusters: {', '.join(new_clusters[:5])}")
        if not reasons:
            continue
        alert_id = f"{cur.get('run_id')}:{handle}"
        out.append({
            "handle": handle,
            "alert_id": alert_id,
            "severity": sev,
            "reasons": reasons,
            "new_clusters": new_clusters,
            "line": (f"@{handle}: severity {sev} (score {cur.get('coordination_score')}), {cur.get('notes', 0)} notes; "
                     + "; ".join(reasons) + f" [alert {alert_id}]"),
        })
    return out


def update_alert_state(summaries: dict, delivered: list[str], root: Optional[str] = None,
                       namespace: str = "watch") -> int:
    """After delivery: delivered handles record what was alerted. Every other handle whose severity
    fell below its alerted severity is re-armed at the lower level, so a later rise alerts again.
    Undelivered alerts leave the state alone and fire again next run. Returns states written."""
    backend = _backend(root)
    now = datetime.now(timezone.utc).isoformat()
    delivered_set = set(delivered)
    written = 0
    for handle, cur in summaries.items():
        key = _key(handle, namespace, "alert_state.json")
        state = _get(backend, key)
        if handle in delivered_set:
            clusters = dict((state or {}).get("clusters") or {})
            clusters.update(cur.get("clusters") or {})
            if len(clusters) > MAX_ALERTED_CLUSTERS:
                clusters = dict(list(clusters.items())[-MAX_ALERTED_CLUSTERS:])
            _put(backend, key, {"severity": cur.get("severity"), "clusters": clusters,
                                "alert_id": f"{cur.get('run_id')}:{handle}", "delivered_at": now})
            written += 1
        elif state is not None and _rank(cur.get("severity")) < _rank(state.get("severity")):
            _put(backend, key, {**state, "severity": cur.get("severity"), "rearmed_at": now})
            written += 1
    return written


async def send_alert(lines: list[str], url: Optional[str] = None) -> dict:
    """POST the alert. Raises on a network error or a non-2xx response so the activity retries;
    the alert stays pending (not marked delivered) until a POST succeeds."""
    url = url or config.alert_webhook_url()
    if not lines:
        return {"sent": False, "reason": "nothing to alert"}
    if not url:
        return {"sent": False, "reason": "CN_ALERT_WEBHOOK_URL not set; alerts stay pending and fire again next run",
                "lines": lines}
    text = "Community Notes coordination watch (hypotheses for human review, pseudonymous IDs only)\n" + "\n".join(f"- {x}" for x in lines)
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.post(url, json={"text": text})
    r.raise_for_status()
    return {"sent": True, "status_code": r.status_code, "lines": lines}
