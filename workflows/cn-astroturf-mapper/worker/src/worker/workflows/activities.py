"""Activities for the cn-astroturf-mapper workflows.

Everything that touches the local index, the resolution cache, run artifacts or the Grok CLI login is
sticky: it runs inside one sticky worker session, so files written by one step are on the disk the
next step reads. Activities pass file references and small summaries, never bulk rows.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

import mistralai.workflows as workflows
import mistralai.workflows.plugins.mistralai as workflows_mistralai

from worker.cn import claimcheck, cndata, compute, config, grok_login, history, report, sources, store
from worker.cn import index as idx
from worker.cn.analysis import ControlSet, DataBundle, analyze, known_finding_ids
from worker.cn.models import AstroturfMapperInput, CampaignAssessment, ClaimCheckInput, ClaimSummary, vector_enabled

logger = logging.getLogger(__name__)

HEARTBEAT = timedelta(minutes=10)


def _heartbeat(*details) -> None:
    try:
        workflows.activity_heartbeat(*details)
    except Exception:
        pass


async def _blocking(fn, *args, label: str = "", interval: float = 30.0):
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    while True:
        done, _ = await asyncio.wait({task}, timeout=interval)
        if done:
            return task.result()
        _heartbeat({"step": label, "at": datetime.now(timezone.utc).isoformat()})


def _heartbeat_details() -> Optional[list]:
    try:
        from temporalio import activity

        return list(activity.info().heartbeat_details or [])
    except Exception:
        return None


def _artifact_dir(run_id: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in run_id)
    d = os.path.join(config.index_root(), "artifacts", safe)
    os.makedirs(d, exist_ok=True)
    return d


def _write_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, default=str)
    os.replace(tmp, path)


def _snapshot_age_days(snapshot_key: str) -> Optional[int]:
    try:
        d = datetime.strptime(snapshot_key, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - d).days


@workflows.activity(start_to_close_timeout=timedelta(minutes=2), retry_policy_max_attempts=1, sticky_to_worker=True)
async def grok_device_login_start() -> dict:
    return await grok_login.start_login()


@workflows.activity(start_to_close_timeout=timedelta(minutes=12), retry_policy_max_attempts=1, sticky_to_worker=True)
async def grok_device_login_wait(pid: int, timeout_seconds: int = 600) -> dict:
    return await grok_login.wait_login(pid, timeout_seconds)


@workflows.activity(start_to_close_timeout=timedelta(minutes=30), retry_policy_max_attempts=3,
                    sticky_to_worker=True, heartbeat_timeout=HEARTBEAT)
async def cn_index_status(max_age_days: int = 3, force: bool = False) -> dict:
    """The snapshot to use, or the shard plan to build one.

    Order: the newest remote snapshot if already built locally, or in blob storage; else the newest
    local snapshot when it is at most max_age_days old; else a build plan for the newest remote
    snapshot; else (remote unreachable) any local snapshot, with a warning. With
    CN_COMPUTE=mistral_cloud the worker keeps no index: see _remote_index_status."""
    if config.remote_compute():
        return await _remote_index_status(max_age_days, force)
    local = idx.ready_snapshots()
    newest_local = local[0] if local else None
    remote_error = None
    dd = None
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            dd = await cndata.latest_snapshot_date(client)
            key = dd.replace("/", "-") if dd else None
            if key and not force:
                if idx.read_manifest(key):
                    return {"ready": True, "snapshot_key": key, "source": "local", "manifest": _manifest_brief(idx.read_manifest(key))}
                if await store.download_snapshot(key, heartbeat=_heartbeat):
                    return {"ready": True, "snapshot_key": key, "source": "blob", "manifest": _manifest_brief(idx.read_manifest(key))}
            if newest_local and not force:
                age = _snapshot_age_days(newest_local["snapshot_key"])
                if age is not None and age <= max_age_days:
                    return {"ready": True, "snapshot_key": newest_local["snapshot_key"], "source": "local-stale", "age_days": age,
                            "manifest": _manifest_brief(newest_local),
                            "warning": f"using index snapshot {newest_local['snapshot_key']} ({age} days old); newest available is {key}"}
            if dd:
                plan = await cndata.resolve_snapshot(client, dd)
                if not plan["complete"]:
                    broken = [t for t in cndata.REQUIRED_TABLES
                              if not ((plan["tables"].get(t) or {}).get("shard_count") and (plan["tables"].get(t) or {}).get("complete"))]
                    raise RuntimeError(f"shard listing for snapshot {plan['snapshot_key']} stopped early on a transient error "
                                       f"({', '.join(broken)}); refusing to build a partial index, will retry")
                return {"ready": False, "snapshot_key": plan["snapshot_key"], "plan": plan}
    except httpx.HTTPError as e:
        remote_error = str(e)
    if newest_local and not force:
        return {"ready": True, "snapshot_key": newest_local["snapshot_key"], "source": "local-fallback",
                "manifest": _manifest_brief(newest_local),
                "warning": f"Community Notes data unreachable ({remote_error or 'no snapshot found'}); using index snapshot {newest_local['snapshot_key']}"}
    raise RuntimeError("no Community Notes snapshot reachable and no local index: check CN_DATA_BASE / CN_LOOKBACK_DAYS"
                       + (f" ({remote_error})" if remote_error else ""))


async def _remote_index_status(max_age_days: int, force: bool) -> dict:
    """The snapshot in the bucket when it is the newest one or at most max_age_days old, else
    {"ready": False, "remote": True}: build it on a compute VM. Nothing is downloaded here."""
    if not store.enabled():
        raise RuntimeError("CN_COMPUTE=mistral_cloud needs CN_BLOB_CONFIG_JSON: compute VMs keep the index in the bucket")
    key = None
    remote_error = None
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            dd = await cndata.latest_snapshot_date(client)
            key = dd.replace("/", "-") if dd else None
    except httpx.HTTPError as e:
        remote_error = str(e)
    stored = await store.latest_remote_key()
    if stored and not force:
        age = _snapshot_age_days(stored)
        if stored == key or key is None or (age is not None and age <= max_age_days):
            manifest = await store.remote_manifest(stored)
            if manifest:
                out = {"ready": True, "snapshot_key": stored, "source": "blob", "manifest": _manifest_brief(manifest)}
                if key is None:
                    out["warning"] = (f"Community Notes data unreachable ({remote_error or 'no snapshot found'}); "
                                      f"using index snapshot {stored}")
                elif stored != key:
                    out.update(age_days=age, warning=f"using index snapshot {stored} ({age} days old); newest available is {key}")
                return out
    if key is None:
        raise RuntimeError("no Community Notes snapshot reachable and none in the bucket: check CN_DATA_BASE / CN_LOOKBACK_DAYS"
                           + (f" ({remote_error})" if remote_error else ""))
    return {"ready": False, "remote": True, "snapshot_key": key}


@workflows.activity(start_to_close_timeout=timedelta(hours=11), retry_policy_max_attempts=2, heartbeat_timeout=HEARTBEAT)
async def cn_remote_build_index(global_clusters: bool = True) -> dict:
    """Build the newest snapshot on a Mistral Cloud VM and upload it to the bucket."""
    return await compute.run_job("build_index", {"global_clusters": global_clusters}, _heartbeat, _heartbeat_details())


def _manifest_brief(m: Optional[dict]) -> dict:
    if not m:
        return {}
    return {k: m.get(k) for k in ("snapshot_key", "snapshot_date", "built_at", "rows", "status_available",
                                  "enrollment_available", "enrollment_has_creation_time", "global_clusters", "tables")}


@workflows.activity(start_to_close_timeout=timedelta(hours=6), retry_policy_max_attempts=5,
                    sticky_to_worker=True, heartbeat_timeout=HEARTBEAT)
async def cn_ingest_table(snapshot_key: str, table: str, urls: list[str]) -> dict:
    """Download and convert every shard of one table. Shards already converted are skipped and a
    partly downloaded zip is kept at a fixed path and resumed, so a retry continues where the
    previous attempt stopped. Downloads and DuckDB conversions share worker-wide limits
    (CN_DOWNLOAD_CONCURRENCY, CN_CONVERT_CONCURRENCY) across all tables ingested in parallel, and
    download progress heartbeats."""
    download_sem, convert_sem = _ingest_semaphores()
    done = {"n": 0}
    rows: dict = {}
    last_beat = {"t": 0.0}

    def progress(i: int):
        def cb(have: int):
            now = asyncio.get_running_loop().time()
            if now - last_beat["t"] >= 10.0:
                last_beat["t"] = now
                _heartbeat({"table": table, "shard": i, "bytes": have, "shards_done": done["n"], "of": len(urls)})
        return cb

    async def one(i: int, url: str, client: httpx.AsyncClient):
        out = idx.staging_path(snapshot_key, table, i)
        sidecar = out + ".json"
        if os.path.exists(out) and os.path.exists(sidecar):
            with open(sidecar) as f:
                rows[i] = json.load(f)["rows"]
            done["n"] += 1
            return
        zip_path = out + ".zip.part"
        async with download_sem:
            await cndata._download_shard(client, url, zip_path, on_progress=progress(i))
        async with convert_sem:
            info = await _blocking(idx.convert_shard, table, zip_path, out, label=f"convert {table} {i}")
        _write_json(sidecar, {"rows": info["rows"], "url": url})
        try:
            os.unlink(zip_path)
        except OSError:
            pass
        rows[i] = info["rows"]
        done["n"] += 1
        _heartbeat({"table": table, "shards_done": done["n"], "of": len(urls)})

    os.makedirs(os.path.dirname(idx.staging_path(snapshot_key, table, 0)), exist_ok=True)
    async with httpx.AsyncClient(timeout=120.0) as client:
        await asyncio.gather(*(one(i, u, client) for i, u in enumerate(urls)))
    return {"table": table, "shards": len(urls), "rows": sum(rows.values())}


_SEMAPHORES: dict = {}


def _ingest_semaphores() -> tuple[asyncio.Semaphore, asyncio.Semaphore]:
    loop = asyncio.get_running_loop()
    sems = _SEMAPHORES.get(id(loop))
    if sems is None or sems[0] is not loop:
        sems = (loop, asyncio.Semaphore(config.download_concurrency()), asyncio.Semaphore(config.convert_concurrency()))
        _SEMAPHORES.clear()
        _SEMAPHORES[id(loop)] = sems
    return sems[1], sems[2]


@workflows.activity(start_to_close_timeout=timedelta(hours=4), retry_policy_max_attempts=3,
                    sticky_to_worker=True, heartbeat_timeout=HEARTBEAT)
async def cn_finalize_index(snapshot_key: str, plan: dict, shard_info: dict) -> dict:
    manifest = await _blocking(idx.finalize, snapshot_key, plan, shard_info, label="finalize")
    return _manifest_brief(manifest)


@workflows.activity(start_to_close_timeout=timedelta(hours=4), retry_policy_max_attempts=2,
                    sticky_to_worker=True, heartbeat_timeout=HEARTBEAT)
async def cn_build_global_clusters(snapshot_key: str) -> dict:
    if not config.global_clusters_enabled():
        return {"skipped": True, "reason": "CN_GLOBAL_CLUSTERS is off"}
    return await _blocking(idx.build_global_clusters, snapshot_key, label="global clusters")


@workflows.activity(start_to_close_timeout=timedelta(hours=3), retry_policy_max_attempts=3,
                    sticky_to_worker=True, heartbeat_timeout=HEARTBEAT)
async def cn_mirror_index(snapshot_key: str) -> dict:
    return await store.upload_snapshot(snapshot_key, heartbeat=_heartbeat)


@workflows.activity(start_to_close_timeout=timedelta(minutes=45), retry_policy_max_attempts=3, sticky_to_worker=True)
async def cn_resolve_targets(p: AstroturfMapperInput, run_id: str) -> list[dict]:
    """Resolve handles to post IDs and keep the ID lists in a run artifact; return counts only."""
    targets = await sources.resolve_all(p)
    _write_json(os.path.join(_artifact_dir(run_id), "targets.json"), targets)
    return [{k: v for k, v in t.items() if k != "tweet_ids"} for t in targets]


def _build_bundle(reader: idx.IndexReader, targets: list, p: AstroturfMapperInput) -> tuple[DataBundle, list]:
    m = reader.manifest
    warnings = []
    all_tweets = sorted({tid for t in targets for tid in t.get("tweet_ids") or []})
    notes = reader.notes_for_tweets(all_tweets)
    note_ids = [n["noteId"] for n in notes]
    rbn = reader.ratings_for_notes(note_ids)
    status = reader.status_for_notes(note_ids) if p.detect_flips else {}
    raters = sorted({r["participantId"] for rows in rbn.values() for r in rows if r.get("participantId")})
    enrollment = reader.enrollment_for(raters)
    totals = reader.rater_totals(raters)
    need_hist = vector_enabled(p, "baseline_null_model") or vector_enabled(p, "viewpoint_adjustment")
    histories = {}
    if need_hist and raters:
        per_rater = _ratings_per_rater(rbn)
        chosen = sorted(raters, key=lambda r: (-per_rater.get(r, 0), r))[:p.max_raters_history]
        histories = reader.rater_histories(chosen, note_ids, p.baseline_sample_per_rater)
    first_rating = {}
    if vector_enabled(p, "enrollment_cohorts") and not m.get("enrollment_has_creation_time") and raters:
        first_rating = {pid: a["first_ms"] for pid, a in reader.rater_activity(raters).items() if a["first_ms"]}
    membership = reader.global_membership(raters) if vector_enabled(p, "global_clusters") else None
    exclude = set(all_tweets)

    def control_provider(handle: str, sample_tweets: list):
        if p.control_sets <= 0:
            return
        for tweets in reader.control_tweet_sets(sample_tweets, p.control_sets, exclude=exclude):
            cn = reader.notes_for_tweets(tweets)
            ids = [n["noteId"] for n in cn]
            crbn = reader.ratings_for_notes(ids)
            craters = sorted({r["participantId"] for rows in crbn.values() for r in rows if r.get("participantId")})
            yield ControlSet(notes=cn, ratings_by_note=crbn,
                             status_by_note=reader.status_for_notes(ids) if p.detect_flips else {},
                             rater_totals=reader.rater_totals(craters))

    for t in m.get("incomplete_tables") or []:
        warnings.append(f"the {t} table of this snapshot was only partly listed (transient errors); its signals may be undercounted")
    if not m.get("status_available") and p.detect_flips:
        warnings.append("noteStatusHistory was not in this snapshot; status flips and post-display checks saw no data")
    if not m.get("enrollment_available"):
        warnings.append("userEnrollment was not in this snapshot; enrollment cohorts and modelingGroup are unavailable")
    if vector_enabled(p, "global_clusters") and membership is None:
        warnings.append("snapshot-wide global clusters were not built for this index")
    bundle = DataBundle(
        targets=targets, notes=notes, ratings_by_note=rbn, status_by_note=status, enrollment=enrollment,
        enrollment_has_creation_time=bool(m.get("enrollment_has_creation_time")), rater_totals=totals,
        rater_histories=histories, global_membership=membership, control_provider=control_provider,
        rater_first_rating=first_rating,
        ratings_available=bool((m.get("rows") or {}).get("ratings")),
        status_available=bool(m.get("status_available")), enrollment_available=bool(m.get("enrollment_available")),
    )
    return bundle, warnings


def _ratings_per_rater(rbn: dict) -> dict:
    out: dict = {}
    for rows in rbn.values():
        for r in rows:
            pid = r.get("participantId")
            if pid:
                out[pid] = out.get(pid, 0) + 1
    return out


def _analyze_sync(p: AstroturfMapperInput, snapshot_key: str, run_id: str, history_namespace: str = "adhoc") -> dict:
    adir = _artifact_dir(run_id)
    with open(os.path.join(adir, "targets.json")) as f:
        targets = json.load(f)
    with idx.IndexReader(snapshot_key) as reader:
        bundle, warnings = _build_bundle(reader, targets, p)
        manifest = reader.manifest
        findings = analyze(bundle, p)
    for h, v in findings["per_handle"].items():
        used = (v.get("score") or {}).get("controls_used", 0)
        if v["notes_on_their_posts"] and (v.get("score") or {}).get("calibrated") and used < p.control_sets:
            warnings.append(f"@{h}: only {used} of {p.control_sets} matched control sets were available")
    full_ref = store.save_findings(run_id, findings)
    recorded_at = datetime.now(timezone.utc).isoformat()
    summaries, changes = history.changes(findings, {"run_id": run_id, "snapshot_key": snapshot_key,
                                                    "recorded_at": recorded_at}, namespace=history_namespace)
    _write_json(os.path.join(adir, "history_pending.json"), {"namespace": history_namespace, "summaries": summaries})
    compact = report.llm_input(findings, changes)
    trim = report.trim_for_result(findings, p.max_vector_rows_in_result)
    valid_ids = sorted(known_finding_ids(trim))
    for t in targets:
        if t.get("warning"):
            warnings.append(f"@{t['handle']}: {t['warning']}")
    data_sources = {
        "snapshot_key": snapshot_key,
        "snapshot_date": manifest.get("snapshot_date"),
        "built_at": manifest.get("built_at"),
        "tables": {t: {"rows": (manifest.get("rows") or {}).get(t), **{k: v for k, v in ((manifest.get("tables") or {}).get(t) or {}).items()
                                                                       if k in ("shard_count", "complete", "table_dir", "prefix")}}
                   for t in ("notes", "ratings", "status", "enrollment")},
        "enrollment_has_creation_time": manifest.get("enrollment_has_creation_time"),
        "global_clusters": manifest.get("global_clusters"),
        "artifact_dir": adir,
    }
    if p.omit_tweet_ids_from_result:
        report.omit_tweet_ids(targets, trim)
    return {
        "findings": trim,
        "full_findings": full_ref,
        "targets": [{k: v for k, v in t.items() if k != "tweet_ids"} for t in targets],
        "changes": changes,
        "llm_input": compact,
        "valid_ids": valid_ids,
        "scores": {h: {"severity": v["severity"], "coordination_score": v["coordination_score"]}
                   for h, v in findings["per_handle"].items()},
        "data_sources": data_sources,
        "warnings": warnings,
        "total_ratings_kept": sum(len(v) for v in bundle.ratings_by_note.values()),
    }


async def _analyze_remote(p: AstroturfMapperInput, snapshot_key: str, run_id: str, history_namespace: str) -> dict:
    adir = _artifact_dir(run_id)
    with open(os.path.join(adir, "targets.json")) as f:
        targets = json.load(f)
    args = {"p": p.model_dump(mode="json"), "snapshot_key": snapshot_key, "run_id": run_id,
            "history_namespace": history_namespace, "targets": targets}
    res = await compute.run_job("analyze", args, _heartbeat, _heartbeat_details())
    _write_json(os.path.join(adir, "history_pending.json"), res.pop("history_pending"))
    res["data_sources"]["artifact_dir"] = adir
    res["full_findings"]["local_path"] = None
    return res


@workflows.activity(start_to_close_timeout=timedelta(hours=4), retry_policy_max_attempts=2,
                    sticky_to_worker=True, heartbeat_timeout=HEARTBEAT)
async def cn_analyze(p: AstroturfMapperInput, snapshot_key: str, run_id: str, history_namespace: str = "adhoc") -> dict:
    if config.remote_compute():
        return await _analyze_remote(p, snapshot_key, run_id, history_namespace)
    return await _blocking(_analyze_sync, p, snapshot_key, run_id, history_namespace, label="analyze")


def _pending_history(run_id: str) -> Optional[dict]:
    path = os.path.join(_artifact_dir(run_id), "history_pending.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def _commit_history_sync(run_id: str) -> dict:
    pending = _pending_history(run_id)
    if pending is None:
        return {"written": 0, "reason": "no pending history for this run"}
    return {"written": history.commit(pending["summaries"], namespace=pending["namespace"]),
            "namespace": pending["namespace"]}


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3, sticky_to_worker=True)
async def cn_commit_history(run_id: str) -> dict:
    return await asyncio.to_thread(_commit_history_sync, run_id)


def _watch_alerts_sync(run_id: str, min_severity: str, on_new_clusters: bool) -> list[dict]:
    pending = _pending_history(run_id)
    if pending is None:
        return []
    return history.pending_alerts(pending["summaries"], min_severity, on_new_clusters, namespace=pending["namespace"])


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3, sticky_to_worker=True)
async def cn_watch_alerts(run_id: str, min_severity: str, on_new_clusters: bool) -> list[dict]:
    """The alerts this run owes, compared with what the last delivered alert covered."""
    return await asyncio.to_thread(_watch_alerts_sync, run_id, min_severity, on_new_clusters)


def _commit_watch_sync(run_id: str, delivered: list[str]) -> dict:
    pending = _pending_history(run_id)
    if pending is None:
        return {"written": 0, "reason": "no pending history for this run"}
    states = history.update_alert_state(pending["summaries"], delivered, namespace=pending["namespace"])
    written = history.commit(pending["summaries"], namespace=pending["namespace"])
    return {"written": written, "alert_states_written": states, "namespace": pending["namespace"]}


@workflows.activity(start_to_close_timeout=timedelta(minutes=5), retry_policy_max_attempts=3, sticky_to_worker=True)
async def cn_commit_watch(run_id: str, delivered: list[str]) -> dict:
    """After delivery: record what was alerted, then commit the run as the new diff baseline."""
    return await asyncio.to_thread(_commit_watch_sync, run_id, delivered)


def _render_report_sync(full_ref: dict, targets: list, assessment: Optional[dict], p: AstroturfMapperInput,
                        data_sources: dict, changes: dict, warnings: list) -> str:
    findings = store.load_findings(full_ref)
    if p.omit_tweet_ids_from_result:
        report.omit_tweet_ids([dict(t) for t in targets], findings)
    return report.render_markdown(targets, findings, assessment, p, data_sources, changes, warnings)


@workflows.activity(start_to_close_timeout=timedelta(minutes=10), retry_policy_max_attempts=3, sticky_to_worker=True)
async def cn_render_report(full_ref: dict, targets: list[dict], assessment: Optional[dict], p: AstroturfMapperInput,
                           data_sources: dict, changes: dict, warnings: list[str]) -> str:
    """Markdown report rendered from the full findings (not the trimmed preview)."""
    return await asyncio.to_thread(_render_report_sync, full_ref, targets, assessment, p, data_sources, changes, warnings)


@workflows.activity(start_to_close_timeout=timedelta(minutes=10), retry_policy_max_attempts=2)
async def cn_llm_assessment(compact: dict, valid_ids: list[str], scores: dict, model: str) -> dict:
    """Structured assessment whose evidence must cite finding IDs; uncited or unknown citations are
    dropped. When more than a third of the claims are dropped, the model gets one retry with the
    rejected IDs listed."""
    client = workflows_mistralai.get_mistral_client()
    known = set(valid_ids)
    messages = [
        {"role": "system", "content": report.SYSTEM_PROMPT},
        {"role": "user", "content": report.build_prompt(compact, valid_ids[:600])},
    ]
    best = None
    for attempt in range(2):
        resp = await client.chat.parse_async(model=model, temperature=0.2, response_format=CampaignAssessment, messages=messages)
        parsed = resp.choices[0].message.parsed
        data = parsed.model_dump() if hasattr(parsed, "model_dump") else dict(parsed)
        data, stats = report.validate_assessment(data, known, scores)
        if best is None or stats["dropped"] < best[1]["dropped"]:
            best = (data, stats)
        if not stats["claims"] or stats["dropped"] / stats["claims"] <= 1 / 3:
            break
        messages += [
            {"role": "assistant", "content": json.dumps(data)[:20000]},
            {"role": "user", "content": "These claims cited IDs that are not in the detector output or cited nothing: "
             + json.dumps(stats["dropped_examples"]) + ". Redo the assessment citing only IDs from the list."},
        ]
    return best[0]


@workflows.activity(start_to_close_timeout=timedelta(minutes=2), retry_policy_max_attempts=40,
                    retry_policy_backoff_coefficient=2.0)
async def cn_send_alert(lines: list[str]) -> dict:
    """Raises on a failed POST, so Temporal retries with backoff (capped at 100 s between attempts,
    about an hour in total). If every attempt fails the watch run fails, nothing is marked
    delivered, and the next run alerts again."""
    return await history.send_alert(lines)


def _claim_check_sync(p: ClaimCheckInput, snapshot_key: str, run_id: str) -> dict:
    with open(os.path.join(_artifact_dir(run_id), "targets.json")) as f:
        targets = json.load(f)
    with idx.IndexReader(snapshot_key) as reader:
        manifest = reader.manifest
        findings, seen = claimcheck.run(reader, targets, p)
    rows = claimcheck.verdicts(findings, p.claim)
    warnings = [f"@{t['handle']}: {t['warning']}" for t in targets if t.get("warning")]
    out = {
        "findings": findings,
        "verdicts": rows,
        "targets": [{k: v for k, v in t.items() if k != "tweet_ids"} for t in targets],
        "data_sources": {"snapshot_key": snapshot_key, "snapshot_date": manifest.get("snapshot_date"),
                         "built_at": manifest.get("built_at")},
        "warnings": warnings,
    }
    claimcheck.assert_no_participant_ids(out, seen)
    return out


@workflows.activity(start_to_close_timeout=timedelta(hours=4), retry_policy_max_attempts=2,
                    sticky_to_worker=True, heartbeat_timeout=HEARTBEAT)
async def cn_claim_check(p: ClaimCheckInput, snapshot_key: str, run_id: str) -> dict:
    """Groups, recurrence, authenticity and comparison checks for a claim; counts only."""
    if config.remote_compute():
        with open(os.path.join(_artifact_dir(run_id), "targets.json")) as f:
            targets = json.load(f)
        args = {"p": p.model_dump(mode="json"), "snapshot_key": snapshot_key, "run_id": run_id, "targets": targets}
        return await compute.run_job("claim_check", args, _heartbeat, _heartbeat_details())
    return await _blocking(_claim_check_sync, p, snapshot_key, run_id, label="claim check")


@workflows.activity(start_to_close_timeout=timedelta(minutes=10), retry_policy_max_attempts=2)
async def cn_claim_report(res: dict, p: ClaimCheckInput) -> dict:
    """Summary and markdown report. The model only writes the summary; its verdicts must copy the
    table exactly, or it gets one retry, after which the summary is generated from the table."""
    rows = res["verdicts"]
    summary = {"text": claimcheck.deterministic_summary(rows), "source": "generated from the verdict table"}
    if p.write_summary:
        problems: list = []
        try:
            client = workflows_mistralai.get_mistral_client()
            messages = [{"role": "user", "content": claimcheck.summary_prompt(p.claim_text, rows)}]
            for _ in range(2):
                resp = await client.chat.parse_async(model=p.model, temperature=0.2, response_format=ClaimSummary, messages=messages)
                parsed = resp.choices[0].message.parsed
                data = parsed.model_dump() if hasattr(parsed, "model_dump") else dict(parsed)
                ok, problems = claimcheck.validate_summary(data, rows)
                if ok:
                    summary = {"text": data["summary"], "source": f"written by {p.model}, verdicts checked against the table"}
                    break
                messages += [{"role": "assistant", "content": json.dumps(data)[:20000]},
                             {"role": "user", "content": "These do not match the table: " + json.dumps(problems) + ". Redo it."}]
            else:
                summary["note"] = "model summary rejected: " + "; ".join(problems[:5])
        except Exception as e:
            summary["note"] = f"model summary unavailable: {e}"[:500]
    md = claimcheck.render_markdown(res["findings"], rows, summary, p, res["data_sources"], res.get("warnings"))
    claimcheck.assert_no_participant_ids({"summary": summary, "report": md}, set())
    return {"summary": summary, "report_markdown": md}
