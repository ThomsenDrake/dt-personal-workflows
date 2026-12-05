"""
cn-astroturf-mapper — Mistral Workflows (Studio, Temporal-backed)

Maps POTENTIAL Community Notes astroturfing campaigns against a given list of X handles (the
potential *targets*), using only X's public Community Notes dataset.

PRIVACY GUARDRAIL (do not remove)
---------------------------------
The public dataset exposes raters and note authors only as hashed pseudonymous `participantId`s.
These workflows MUST NOT map participantIds back to X handles or accounts. They report
coordination clusters of pseudonymous IDs, never identities. Findings are hypotheses for human
review, not proof of a campaign.

Workflows
---------
cn-astroturf-mapper  one audit of the given handles
cn-index-ingest      builds the daily Parquet index of the public dataset (schedule it daily)
cn-astroturf-watch   re-audits a watchlist, diffs against the previous run, posts alerts

All three run their file-dependent steps in one sticky worker session: the index, the resolution
cache, run artifacts and the Grok CLI login live on that worker's disk (CN_INDEX_DIR), optionally
mirrored to blob storage (CN_BLOB_CONFIG_JSON) so other workers can reuse a build.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Optional

import mistralai.workflows as workflows
from temporalio import workflow as temporal_workflow

with temporal_workflow.unsafe.imports_passed_through():
    from worker.cn import history, report
    from worker.cn.grok_login import public_grok_auth
    from worker.cn.models import AstroturfMapperInput, GrokDeviceLoginInput, IndexIngestInput, WatchInput
    from worker.workflows.activities import (
        cn_analyze,
        cn_build_global_clusters,
        cn_commit_history,
        cn_finalize_index,
        cn_index_status,
        cn_ingest_table,
        cn_llm_assessment,
        cn_mirror_index,
        cn_resolve_targets,
        cn_send_alert,
        grok_device_login_start,
        grok_device_login_wait,
    )

INGEST_ORDER = ("ratings", "notes", "status", "enrollment")


async def ensure_index(wf, max_age_days: int, force: bool = False, global_clusters: bool = True) -> dict:
    wf.steps["index"] = "checking"
    st = await cn_index_status(max_age_days, force)
    if st.get("ready"):
        wf.steps["index"] = f"ready ({st.get('source')})"
        return st
    key = st["snapshot_key"]
    plan = st["plan"]
    wf.steps["index"] = f"building {key}"
    tables = plan.get("tables") or {}
    jobs = [(t, (tables.get(t) or {}).get("shard_urls") or []) for t in INGEST_ORDER]
    results = await asyncio.gather(*(cn_ingest_table(key, t, urls) for t, urls in jobs if urls))
    shard_info = {r["table"]: {"shards": r["shards"], "rows": r["rows"]} for r in results}
    slim_plan = {**plan, "tables": {t: {k: v for k, v in (info or {}).items() if k != "shard_urls"} for t, info in tables.items()}}
    manifest = await cn_finalize_index(key, slim_plan, shard_info)
    warning = None
    if global_clusters:
        wf.steps["index"] = f"global clusters {key}"
        try:
            manifest["global_clusters"] = await cn_build_global_clusters(key)
        except Exception as e:
            warning = f"global cluster build failed: {e}"
    try:
        await cn_mirror_index(key)
    except Exception as e:
        warning = (warning + "; " if warning else "") + f"blob mirror failed: {e}"
    wf.steps["index"] = f"ready (built {key})"
    return {"ready": True, "snapshot_key": key, "source": "built", "manifest": manifest, "warning": warning}


async def grok_login_if_needed(wf, p: AstroturfMapperInput) -> Optional[dict]:
    if p.handle_source not in ("grok_cli", "auto"):
        return None
    wf.steps["grok_login"] = "running"
    start = await grok_device_login_start()
    if start.get("status") == "pending":
        label = f"grok device login: open {start['verification_url']} and enter code {start['user_code']}"
        try:
            await wf.wait_for_input(GrokDeviceLoginInput, label=label, timeout=timedelta(minutes=10))
            wait = await grok_device_login_wait(start["pid"])
            auth = public_grok_auth({**start, "status": wait["status"]})
        except asyncio.TimeoutError:
            auth = public_grok_auth({**start, "status": "input_timeout"})
    else:
        auth = public_grok_auth(start)
    wf.grok_auth = auth
    wf.steps["grok_login"] = auth.get("status") if auth else "skipped"
    return auth


async def run_audit(wf, p: AstroturfMapperInput, history_namespace: str = "adhoc") -> dict:
    run_id = workflows.get_execution_id() or "local"
    session = await workflows.get_sticky_worker_session()
    async with workflows.run_sticky_worker_session(session):
        grok_auth = await grok_login_if_needed(wf, p)
        snap = await ensure_index(wf, p.index_max_age_days)
        wf.steps["resolve_targets"] = "running"
        await cn_resolve_targets(p, run_id)
        wf.steps["resolve_targets"] = "done"
        wf.steps["analyze"] = "running"
        res = await cn_analyze(p, snap["snapshot_key"], run_id, history_namespace)
        wf.steps["analyze"] = "done"
        wf.steps["assess"] = "running"
        assessment = None
        if res["findings"]["per_handle"]:
            assessment = await cn_llm_assessment(res["llm_input"], res["valid_ids"], res["scores"], p.model)
        wf.steps["assess"] = "done"
        await cn_commit_history(run_id)
    warnings = [w for w in [snap.get("warning")] if w] + res["warnings"]
    report_md = report.render_markdown(res["targets"], res["findings"], assessment, p, res["data_sources"],
                                       res["changes"], warnings)
    return {
        "workflow": "cn-astroturf-mapper",
        "params": p.model_dump(),
        "run_id": run_id,
        "grok_auth": grok_auth,
        "targets": res["targets"],
        "index": {k: snap.get(k) for k in ("snapshot_key", "source", "age_days")},
        "total_ratings_kept": res["total_ratings_kept"],
        "data_sources": res["data_sources"],
        "warnings": warnings,
        "severity_by_handle": {h: v["severity"] for h, v in res["findings"]["per_handle"].items()},
        "changes_since_last_run": res["changes"],
        "findings": res["findings"],
        "llm_assessment": assessment,
        "report_markdown": report_md,
        "disclaimer": report.DISCLAIMER,
    }


@workflows.workflow.define(
    name="cn-astroturf-mapper",
    workflow_display_name="CN Astroturf Mapper",
    workflow_description=(
        "Maps potential X Community Notes astroturfing / coordinated-rating campaigns against given target "
        "handles, using X's public Community Notes dataset (indexed daily) and calibrating every handle "
        "against matched control sets of other noted posts. Reports clusters of pseudonymous participant IDs "
        "only - never resolved to accounts. Findings are hypotheses for human review, not proof of a campaign."
    ),
    execution_timeout=timedelta(hours=12),
)
class CnAstroturfMapper(workflows.InteractiveWorkflow):
    def __init__(self):
        super().__init__()
        self.steps = {k: "pending" for k in ("grok_login", "index", "resolve_targets", "analyze", "assess")}
        self.grok_auth: Optional[dict] = None

    @workflows.workflow.query(name="get_steps")
    def get_steps(self) -> dict:
        return self.steps

    @workflows.workflow.query(name="get_grok_auth")
    def get_grok_auth(self) -> Optional[dict]:
        return self.grok_auth

    @workflows.workflow.entrypoint
    async def run(self, payload: AstroturfMapperInput) -> dict:
        return await run_audit(self, payload)


@workflows.workflow.define(
    name="cn-index-ingest",
    workflow_display_name="CN Index Ingest",
    workflow_description=(
        "Builds the daily Parquet index of X's public Community Notes snapshot (one snapshot date for every "
        "table, resumable per-shard ingest, bucketed ratings, snapshot-wide co-rating clusters) that "
        "cn-astroturf-mapper queries. Schedule it daily on the same deployment."
    ),
    execution_timeout=timedelta(hours=12),
)
class CnIndexIngest:
    def __init__(self):
        self.steps = {"index": "pending"}

    @workflows.workflow.query(name="get_steps")
    def get_steps(self) -> dict:
        return self.steps

    @workflows.workflow.entrypoint
    async def run(self, payload: IndexIngestInput) -> dict:
        session = await workflows.get_sticky_worker_session()
        async with workflows.run_sticky_worker_session(session):
            snap = await ensure_index(self, payload.max_age_days, payload.force, payload.global_clusters)
        return {"workflow": "cn-index-ingest", **{k: snap.get(k) for k in ("snapshot_key", "source", "manifest", "warning")}}


@workflows.workflow.define(
    name="cn-astroturf-watch",
    workflow_display_name="CN Astroturf Watch",
    workflow_description=(
        "Re-audits a watchlist of X handles with cn-astroturf-mapper's pipeline, compares each handle with its "
        "previous run (severity change, new coordination clusters, new noted posts) and posts an alert to "
        "CN_ALERT_WEBHOOK_URL. Schedule it daily after cn-index-ingest. Pseudonymous IDs only."
    ),
    execution_timeout=timedelta(hours=12),
)
class CnAstroturfWatch(workflows.InteractiveWorkflow):
    def __init__(self):
        super().__init__()
        self.steps = {k: "pending" for k in ("grok_login", "index", "resolve_targets", "analyze", "assess", "alert")}
        self.grok_auth: Optional[dict] = None

    @workflows.workflow.query(name="get_steps")
    def get_steps(self) -> dict:
        return self.steps

    @workflows.workflow.entrypoint
    async def run(self, payload: WatchInput) -> dict:
        p = AstroturfMapperInput(**{**payload.params, "target_handles": payload.watchlist})
        result = await run_audit(self, p, history_namespace="watch")
        lines = history.alerts_for(result["findings"], result["changes_since_last_run"],
                                   payload.alert_min_severity, payload.alert_on_new_clusters)
        self.steps["alert"] = "running"
        alert = await cn_send_alert(lines) if lines else {"sent": False, "reason": "nothing to alert"}
        self.steps["alert"] = "done"
        return {**result, "workflow": "cn-astroturf-watch", "alert": alert}
