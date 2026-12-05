"""Optional blob-storage mirror of built index snapshots, so any worker can reuse one build.

Configured with CN_BLOB_CONFIG_JSON, a JSON object for the Workflows SDK BlobStorageConfig, for
example {"storage_provider": "gcs", "bucket_id": "my-bucket", "prefix": "cn-index"}. The provider's
client library must be installed in the image (see the README). Without it, every worker builds and
keeps its own local index.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

from . import config
from . import index as idx

logger = logging.getLogger(__name__)


def _blob_config():
    raw = config.blob_config_json()
    if not raw:
        return None
    try:
        from mistralai.extra.workflows.encoding.config import BlobStorageConfig

        return BlobStorageConfig(**json.loads(raw))
    except Exception as e:
        logger.warning("CN_BLOB_CONFIG_JSON is set but unusable: %s", e)
        return None


def enabled() -> bool:
    return _blob_config() is not None


def _files(sdir: str) -> list[str]:
    out = []
    for base, dirs, files in os.walk(sdir):
        if "_staging" in base.split(os.sep):
            continue
        for f in files:
            if f.endswith(".tmp"):
                continue
            out.append(os.path.relpath(os.path.join(base, f), sdir))
    return sorted(out)


async def upload_snapshot(snapshot_key: str, heartbeat=None) -> dict:
    cfg = _blob_config()
    if cfg is None:
        return {"uploaded": False, "reason": "no blob storage configured"}
    sdir = idx.snapshot_dir(snapshot_key)
    current = (idx.read_manifest(snapshot_key) or {}).get("data_dir") or ""
    files = [f for f in _files(os.path.join(sdir, current)) if f != idx.MANIFEST]
    files = [os.path.join(current, f) if current else f for f in files]
    from mistralai.workflows.core.storage.blob_storage import get_blob_storage

    async with get_blob_storage(cfg) as storage:
        for i, rel in enumerate(files):
            with open(os.path.join(sdir, rel), "rb") as f:
                await storage.upload_blob(f"snapshots/{snapshot_key}/{rel}", f.read())
            if heartbeat:
                heartbeat({"uploaded": i + 1, "of": len(files)})
        manifest = idx.read_manifest(snapshot_key) or {}
        manifest["files"] = files
        await storage.upload_blob(f"snapshots/{snapshot_key}/{idx.MANIFEST}", json.dumps(manifest).encode())
        await storage.upload_blob("latest.json", json.dumps({"snapshot_key": snapshot_key}).encode())
    return {"uploaded": True, "files": len(files)}


async def latest_remote_key() -> Optional[str]:
    cfg = _blob_config()
    if cfg is None:
        return None
    from mistralai.workflows.core.storage.blob_storage import BlobNotFoundError, get_blob_storage

    async with get_blob_storage(cfg) as storage:
        try:
            return json.loads(await storage.get_blob("latest.json")).get("snapshot_key")
        except BlobNotFoundError:
            return None


async def download_snapshot(snapshot_key: str, heartbeat=None) -> bool:
    cfg = _blob_config()
    if cfg is None:
        return False
    from mistralai.workflows.core.storage.blob_storage import BlobNotFoundError, get_blob_storage

    sdir = idx.snapshot_dir(snapshot_key)
    async with get_blob_storage(cfg) as storage:
        try:
            manifest = json.loads(await storage.get_blob(f"snapshots/{snapshot_key}/{idx.MANIFEST}"))
        except BlobNotFoundError:
            return False
        for i, rel in enumerate(manifest.get("files") or []):
            path = os.path.join(sdir, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".tmp", "wb") as f:
                f.write(await storage.get_blob(f"snapshots/{snapshot_key}/{rel}"))
            os.replace(path + ".tmp", path)
            if heartbeat:
                heartbeat({"downloaded": i + 1, "of": len(manifest.get("files") or [])})
    idx.write_manifest(snapshot_key, manifest)
    return idx.read_manifest(snapshot_key) is not None
