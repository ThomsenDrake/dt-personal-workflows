"""The job a Mistral Cloud compute VM runs (see worker.cn.compute).

    python -m worker.entrypoints.compute_job /opt/cn/job.json

Reads {"job": ..., "args": ...} and the forwarded CN_* settings (env.json next to the job file),
runs the job with the same code the activities use, and writes result.json next to the job file.
Progress goes to progress.json, which the activity heartbeats.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone


def _write_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, default=str)
    os.replace(tmp, path)


def _progress_writer(path: str, min_interval: float = 5.0):
    last = {"t": 0.0}

    def beat(*details) -> None:
        now = time.monotonic()
        if now - last["t"] < min_interval:
            return
        last["t"] = now
        try:
            _write_json(path, {"at": datetime.now(timezone.utc).isoformat(), "details": list(details)})
        except OSError:
            pass
    return beat


INGEST_ORDER = ("ratings", "notes", "status", "enrollment")


async def build_index(global_clusters: bool = True) -> dict:
    """Build the newest snapshot and upload it to the bucket. The worker only starts this job when
    the bucket has no recent enough snapshot, so it always plans a fresh build."""
    from worker.cn import index as idx
    from worker.cn import store
    from worker.workflows import activities as a

    if not store.enabled():
        raise RuntimeError("CN_BLOB_CONFIG_JSON is not set: a compute VM's index would be lost with the VM")
    st = await a.cn_index_status(0, True)
    key = st["snapshot_key"]
    plan = st["plan"]
    tables = plan.get("tables") or {}
    jobs = [(t, (tables.get(t) or {}).get("shard_urls") or []) for t in INGEST_ORDER]
    results = await asyncio.gather(*(a.cn_ingest_table(key, t, urls) for t, urls in jobs if urls))
    shard_info = {r["table"]: {"shards": r["shards"], "rows": r["rows"]} for r in results}
    slim_plan = {**plan, "tables": {t: {k: v for k, v in (info or {}).items() if k != "shard_urls"}
                                    for t, info in tables.items()}}
    await a.cn_finalize_index(key, slim_plan, shard_info)
    warning = None
    if global_clusters:
        try:
            await a.cn_build_global_clusters(key)
        except Exception as e:
            warning = f"global cluster build failed: {e}"
    mirrored = await a.cn_mirror_index(key)
    if not mirrored.get("uploaded"):
        raise RuntimeError(f"uploading snapshot {key} to the bucket failed: {mirrored}")
    return {"snapshot_key": key, "manifest": a._manifest_brief(idx.read_manifest(key)), "warning": warning,
            "uploaded_files": mirrored.get("files")}


async def analyze(p: dict, snapshot_key: str, run_id: str, history_namespace: str, targets: list) -> dict:
    from worker.cn import index as idx
    from worker.cn import store
    from worker.cn.models import AstroturfMapperInput
    from worker.workflows import activities as a

    if not idx.read_manifest(snapshot_key):
        if not await store.download_snapshot(snapshot_key, heartbeat=a._heartbeat):
            raise RuntimeError(f"index snapshot {snapshot_key} is not in the bucket")
    adir = a._artifact_dir(run_id)
    _write_json(os.path.join(adir, "targets.json"), targets)
    res = await a.cn_analyze(AstroturfMapperInput(**p), snapshot_key, run_id, history_namespace)
    with open(os.path.join(adir, "history_pending.json")) as f:
        res["history_pending"] = json.load(f)
    return res


async def claim_check(p: dict, snapshot_key: str, run_id: str, targets: list) -> dict:
    from worker.cn import index as idx
    from worker.cn import store
    from worker.cn.models import ClaimCheckInput
    from worker.workflows import activities as a

    if not idx.read_manifest(snapshot_key):
        if not await store.download_snapshot(snapshot_key, heartbeat=a._heartbeat):
            raise RuntimeError(f"index snapshot {snapshot_key} is not in the bucket")
    _write_json(os.path.join(a._artifact_dir(run_id), "targets.json"), targets)
    return await asyncio.to_thread(a._claim_check_sync, ClaimCheckInput(**p), snapshot_key, run_id)


JOBS = {"build_index": build_index, "analyze": analyze, "claim_check": claim_check}


def main(job_file: str) -> int:
    base = os.path.dirname(os.path.abspath(job_file))
    env_file = os.path.join(base, "env.json")
    if os.path.exists(env_file):
        with open(env_file) as f:
            os.environ.update(json.load(f))
    with open(job_file) as f:
        spec = json.load(f)
    from worker.workflows import activities as a

    a._heartbeat = _progress_writer(os.path.join(base, "progress.json"))
    result = asyncio.run(JOBS[spec["job"]](**spec.get("args") or {}))
    _write_json(os.path.join(base, "result.json"), result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
