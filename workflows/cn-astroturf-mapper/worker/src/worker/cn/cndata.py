"""Remote access to X's public Community Notes snapshots: snapshot discovery, shard probing, downloads."""
from __future__ import annotations

import asyncio
import logging
import os
import random
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import httpx

logger = logging.getLogger(__name__)

CN_DATA_BASE = os.environ.get("CN_DATA_BASE", "https://ton.twimg.com/birdwatch-public-data")
CN_MAX_SHARDS = int(os.environ.get("CN_MAX_SHARDS", "512"))
CN_LOOKBACK_DAYS = int(os.environ.get("CN_LOOKBACK_DAYS", "10"))  # snapshots are daily best-effort with ~48h lag; walk back if today's is missing
CN_PROBE_MAX_ATTEMPTS = 6  # attempts per shard URL before giving up on it (429/5xx/timeout/network retried with backoff)
CN_PROBE_BACKOFF_BASE_S = 0.5
# table -> candidate (dir, prefix) pairs; X has used both camelCase and kebab-case dir names
CN_TABLES = {
    "notes": [("notes", "notes")],
    "ratings": [("noteRatings", "ratings"), ("ratings", "ratings")],
    "status": [("noteStatusHistory", "noteStatusHistory"), ("note-status-history", "note-status-history")],
    "enrollment": [("userEnrollment", "userEnrollment"), ("user-enrollment", "user-enrollment")],
}


def _date_dirs() -> list[str]:
    today = datetime.now(timezone.utc).date()
    return [(today - timedelta(days=i)).strftime("%Y/%m/%d") for i in range(CN_LOOKBACK_DAYS)]


async def _backoff_sleep(attempt: int) -> None:
    """Exponential backoff with jitter between probe retries (attempt is 0-based)."""
    delay = min(30.0, CN_PROBE_BACKOFF_BASE_S * (2 ** attempt)) + random.uniform(0.0, 0.5)
    await asyncio.sleep(delay)


def _fill_diag(diag: Optional[dict], info: dict) -> None:
    if diag is not None:
        diag.clear()
        diag.update(info)


async def _probe_url_ranged_get(client: httpx.AsyncClient, url: str) -> str:
    """HEAD returned 405 (method not allowed): fall back to a ranged GET to test existence."""
    for attempt in range(CN_PROBE_MAX_ATTEMPTS):
        try:
            r = await client.get(url, headers={"Range": "bytes=0-0"}, follow_redirects=True)
        except httpx.HTTPError:
            r = None
        if r is not None:
            if r.status_code in (200, 206):
                return "ok"
            if r.status_code == 404:
                return "not_found"
            if r.status_code == 416:
                return "ok"  # object exists but is empty
        await _backoff_sleep(attempt)
    return "error"


async def _probe_url(client: httpx.AsyncClient, url: str) -> str:
    """Classify one shard URL.

    Returns "ok" (exists), "not_found" (clean 404 — normal end of contiguous shard
    enumeration), or "error" (429/5xx/timeout/network, retried with exponential
    backoff + jitter up to CN_PROBE_MAX_ATTEMPTS before giving up on this URL).
    HEAD 405 falls back to a ranged GET.
    """
    for attempt in range(CN_PROBE_MAX_ATTEMPTS):
        try:
            r = await client.head(url, follow_redirects=True)
        except httpx.HTTPError:
            r = None
        if r is not None:
            if r.status_code == 200:
                return "ok"
            if r.status_code == 404:
                return "not_found"
            if r.status_code == 405:
                return await _probe_url_ranged_get(client, url)
        await _backoff_sleep(attempt)
    return "error"


async def _shard_urls(client: httpx.AsyncClient, candidates: list, diag: Optional[dict] = None,
                      date_dirs: Optional[list] = None) -> list[str]:
    """Resolve the current snapshot's shard URLs for a table.

    Layout (as of 2026): {CN_DATA_BASE}/YYYY/MM/DD/<table-dir>/<prefix>-NNNNN.zip,
    one snapshot per day. Walk back up to CN_LOOKBACK_DAYS from today until shard
    00000 exists, then enumerate contiguous shards until a clean 404 (or the
    CN_MAX_SHARDS cap). Falls back to the legacy undated layout.

    Probe outcomes are classified (see _probe_url): 404 ends enumeration, transient
    errors are retried with backoff, HEAD 405 falls back to a ranged GET. [] is
    returned ONLY after every candidate dir/layout and every date dir has been
    exhausted with retries — never silently on a single non-200.

    If `diag` is given it is filled with the resolution details: snapshot_date
    ("YYYY/MM/DD", "legacy", or None), table_dir, prefix, shard_count, shard_urls,
    complete (False when enumeration stopped on a transient error or the cap
    rather than a clean 404).
    """
    if date_dirs is None:
        date_dirs = _date_dirs() + [""]
    for table_dir, prefix in candidates:
        for dd in date_dirs:
            base = f"{CN_DATA_BASE}/{dd}" if dd else CN_DATA_BASE
            first = f"{base}/{table_dir}/{prefix}-00000.zip"
            if await _probe_url(client, first) != "ok":
                continue  # no snapshot in this dir (404) or unreachable after retries — try the next
            urls = [first]
            complete = False
            for i in range(1, CN_MAX_SHARDS):
                url = f"{base}/{table_dir}/{prefix}-{i:05d}.zip"
                outcome = await _probe_url(client, url)
                if outcome == "ok":
                    urls.append(url)
                else:
                    # "not_found" = clean end of contiguous shards; "error" = retries
                    # exhausted mid-list, keep the partial and flag it incomplete
                    complete = outcome == "not_found"
                    break
            _fill_diag(diag, {
                "snapshot_date": dd or "legacy",
                "table_dir": table_dir,
                "prefix": prefix,
                "shard_count": len(urls),
                "shard_urls": list(urls),
                "complete": complete,
            })
            return urls
        # legacy unsharded single file
        single = f"{CN_DATA_BASE}/{table_dir}/{prefix}.zip"
        if "" in date_dirs and await _probe_url(client, single) == "ok":
            _fill_diag(diag, {
                "snapshot_date": "legacy",
                "table_dir": table_dir,
                "prefix": prefix,
                "shard_count": 1,
                "shard_urls": [single],
                "complete": True,
            })
            return [single]
    _fill_diag(diag, {
        "snapshot_date": None,
        "table_dir": candidates[0][0] if candidates else None,
        "prefix": candidates[0][1] if candidates else None,
        "shard_count": 0,
        "shard_urls": [],
        "complete": False,
    })
    return []


async def _download_shard(client: httpx.AsyncClient, url: str, tmp_path: str,
                          on_progress: Optional[Callable[[int], None]] = None) -> None:
    """Download one shard zip to tmp_path, resuming + retrying transient failures.

    A dropped connection mid-shard (RemoteProtocolError) or a 429/5xx response must not
    kill the whole load: the next attempt resumes with `Range: bytes=<have>-` and appends
    (a 200 reply to a Range request means the server ignored it — restart from scratch).
    Rows are only parsed after the full zip is on disk, so a retry never yields partial data.
    on_progress, when given, is called with the bytes on disk after every chunk.
    """
    last_exc: Optional[Exception] = None
    for attempt in range(CN_PROBE_MAX_ATTEMPTS):
        downloaded = os.path.getsize(tmp_path) if os.path.exists(tmp_path) else 0
        headers = {"Range": f"bytes={downloaded}-"} if downloaded else None
        try:
            async with client.stream("GET", url, headers=headers, follow_redirects=True, timeout=600.0) as resp:
                if resp.status_code == 200:
                    mode = "wb"
                elif resp.status_code == 206 and downloaded:
                    mode = "ab"  # resumed
                else:
                    resp.raise_for_status()
                have = downloaded if mode == "ab" else 0
                with open(tmp_path, mode) as f:
                    async for chunk in resp.aiter_bytes(chunk_size=1 << 20):
                        f.write(chunk)
                        have += len(chunk)
                        if on_progress:
                            on_progress(have)
            return
        except httpx.HTTPError as e:
            last_exc = e
            logger.warning("shard download attempt %s/%s failed for %s (have %s bytes): %s", attempt + 1, CN_PROBE_MAX_ATTEMPTS, url, downloaded, e)
            if attempt < CN_PROBE_MAX_ATTEMPTS - 1:
                await _backoff_sleep(attempt)
    raise last_exc  # type: ignore[misc]




REQUIRED_TABLES = ("notes", "ratings")
OPTIONAL_TABLES = ("status", "enrollment")


async def _table_present(client: httpx.AsyncClient, table: str, date_dir: str) -> bool:
    for table_dir, prefix in CN_TABLES[table]:
        if await _probe_url(client, f"{CN_DATA_BASE}/{date_dir}/{table_dir}/{prefix}-00000.zip") == "ok":
            return True
    return False


async def latest_snapshot_date(client: httpx.AsyncClient) -> Optional[str]:
    """Newest daily snapshot dir (YYYY/MM/DD) in the lookback window where the notes and ratings
    tables both exist. None when no dated snapshot is reachable."""
    for dd in _date_dirs():
        present = await asyncio.gather(*(_table_present(client, t, dd) for t in REQUIRED_TABLES))
        if all(present):
            return dd
    return None


async def resolve_snapshot(client: httpx.AsyncClient, date_dir: Optional[str] = None) -> dict:
    """One snapshot date for every table. Picks the newest date where notes and ratings exist (or
    the given date_dir), then enumerates each table's shards in that same date dir only, so notes,
    ratings, status and enrollment never mix days. Falls back to the legacy undated layout when no
    dated snapshot is found."""
    dd = date_dir or await latest_snapshot_date(client)
    dirs = [dd] if dd else [""]
    tables = {}
    for table in REQUIRED_TABLES + OPTIONAL_TABLES:
        diag: dict = {}
        await _shard_urls(client, CN_TABLES[table], diag, date_dirs=dirs)
        tables[table] = diag
    return {
        "snapshot_date": dd or "legacy",
        "snapshot_key": (dd or "legacy").replace("/", "-"),
        "tables": tables,
        "complete": all(tables[t].get("shard_count") and tables[t].get("complete") for t in REQUIRED_TABLES),
    }
