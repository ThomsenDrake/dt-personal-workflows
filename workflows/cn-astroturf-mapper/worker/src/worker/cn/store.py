"""Storage outside Temporal's event history: an optional blob-storage mirror of built index
snapshots (so any worker can reuse one build), the full findings of every run (losslessly packed,
referenced from the workflow result), and the key-value backend for run history and alert state.

Configured with CN_BLOB_CONFIG_JSON, a JSON object for the Workflows SDK BlobStorageConfig, for
example {"storage_provider": "gcs", "bucket_id": "my-bucket", "prefix": "cn-index"}. The provider's
client library must be installed in the image (see the README). Without it, every worker builds and
keeps its own local index.
"""
from __future__ import annotations

import asyncio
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


async def remote_manifest(snapshot_key: str) -> Optional[dict]:
    cfg = _blob_config()
    if cfg is None:
        return None
    from mistralai.workflows.core.storage.blob_storage import BlobNotFoundError, get_blob_storage

    async with get_blob_storage(cfg) as storage:
        try:
            return json.loads(await storage.get_blob(f"snapshots/{snapshot_key}/{idx.MANIFEST}"))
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


def _run(coro):
    return asyncio.run(coro)


class LocalBackend:
    """Key-value files under a root directory; writes are atomic (tmp + rename)."""

    def __init__(self, root: str):
        self.root = root

    def describe(self) -> str:
        return f"local:{self.root}"

    def get(self, key: str) -> Optional[bytes]:
        path = os.path.join(self.root, key)
        if not os.path.exists(path):
            return None
        with open(path, "rb") as f:
            return f.read()

    def put(self, key: str, data: bytes) -> None:
        path = os.path.join(self.root, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)


class BlobBackend:
    """The same interface over CN_BLOB_CONFIG_JSON storage, for state every worker must share.
    Synchronous: call it from a worker thread, not from the event loop."""

    def __init__(self, cfg):
        self.cfg = cfg

    def describe(self) -> str:
        return f"blob:{self.cfg.storage_provider.value}"

    def get(self, key: str) -> Optional[bytes]:
        from mistralai.workflows.core.storage.blob_storage import BlobNotFoundError, get_blob_storage

        async def go():
            async with get_blob_storage(self.cfg) as storage:
                try:
                    return await storage.get_blob(key)
                except BlobNotFoundError:
                    return None
        return _run(go())

    def put(self, key: str, data: bytes) -> None:
        from mistralai.workflows.core.storage.blob_storage import get_blob_storage

        async def go():
            async with get_blob_storage(self.cfg) as storage:
                await storage.upload_blob(key, data)
        _run(go())


def shared_backend(root: Optional[str] = None):
    """Blob storage when configured (state shared by every worker), else files under root or
    CN_INDEX_DIR."""
    if root is None:
        cfg = _blob_config()
        if cfg is not None:
            return BlobBackend(cfg)
    return LocalBackend(root or config.index_root())


def findings_key(run_id: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in run_id)
    return f"findings/{safe}.json.gz"


def save_findings(run_id: str, findings: dict, root: Optional[str] = None) -> dict:
    """Store the full findings losslessly (packing.pack) on the worker and, when blob storage is
    configured, in the bucket. Returns the reference that goes into the workflow result."""
    from . import packing

    blob = packing.pack(findings)
    key = findings_key(run_id)
    local = LocalBackend(root or config.index_root())
    local.put(key, blob)
    ref = {
        "format": packing.FORMAT,
        "key": key,
        "sha256": packing.digest(findings),
        "stored_bytes": len(blob),
        "json_bytes": len(packing.canonical(findings)),
        "local_path": os.path.join(local.root, key),
        "blob": None,
    }
    cfg = _blob_config() if root is None else None
    if cfg is not None:
        BlobBackend(cfg).put(key, blob)
        ref["blob"] = {"provider": cfg.storage_provider.value, "prefix": cfg.prefix, "key": key}
    return ref


def load_findings(ref: dict, root: Optional[str] = None) -> dict:
    """Read the full findings back from a reference, from local disk or blob storage, and verify
    the sha256."""
    from . import packing

    blob = LocalBackend(root or config.index_root()).get(ref["key"])
    if blob is None and ref.get("blob"):
        cfg = _blob_config()
        if cfg is None:
            raise RuntimeError("findings are only in blob storage and CN_BLOB_CONFIG_JSON is not set")
        blob = BlobBackend(cfg).get(ref["key"])
    if blob is None:
        raise FileNotFoundError(f"findings {ref['key']} not found")
    findings = packing.unpack(blob)
    if packing.digest(findings) != ref["sha256"]:
        raise ValueError(f"findings {ref['key']} failed the sha256 check")
    return findings
