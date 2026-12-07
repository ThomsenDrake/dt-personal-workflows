"""Resolve target handles to their post IDs: x.md (default), xAI Grok X Search, or the Grok CLI.

Grok sources return post URLs inside model output, so every ID they yield is checked: it must come
from a URL under the requested handle and its snowflake timestamp must fall in the requested window.
Resolved IDs are cached per handle so later runs only fetch new posts.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from . import config
from .models import AstroturfMapperInput

TWITTER_EPOCH_MS = 1288834974657
SNOWFLAKE_MIN_ID = 1 << 32
X_EPOCH_DAY = "2006-03-21"

_STATUS_URL_RE = re.compile(r"(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,20})/status(?:es)?/(\d+)", re.IGNORECASE)


def _extract_status_ids(text: str, handle: Optional[str] = None) -> list[str]:
    """Numeric tweet IDs from x.com status URLs in `text`, deduped in order, optionally restricted to one handle."""
    seen = set()
    out = []
    for m in _STATUS_URL_RE.finditer(text or ""):
        if handle and m.group(1).lower() != handle.lower():
            continue
        sid = m.group(2)
        if sid not in seen:
            seen.add(sid)
            out.append(sid)
    return out


_USER_ID_RE = re.compile(r"(?:USER_ID|userId|user_id)\"?\s*[:=]\s*\"?(\d{5,})\"?", re.IGNORECASE)


def _parse_user_id(text: str) -> Optional[str]:
    """Numeric X user id from a resolver's `USER_ID: <id>` line or `"userId": "<id>"` JSON (grok sources echo it on request)."""
    m = _USER_ID_RE.search(text or "")
    return m.group(1) if m else None


def _post_cap(p: AstroturfMapperInput) -> int:
    """Effective enumeration cap: full history walk when history_scope='full', else the recent-posts cap."""
    return p.max_history_posts if p.history_scope == "full" else p.max_tweets_per_handle


def window(p: AstroturfMapperInput, now: Optional[datetime] = None) -> tuple[str, str]:
    """(since, until) as YYYY-MM-DD. history_scope='full' starts at X's first day so the audit covers
    every post; 'recent' starts lookback_days ago. until is exclusive (tomorrow)."""
    now = now or datetime.now(timezone.utc)
    since = X_EPOCH_DAY if p.history_scope == "full" else (now - timedelta(days=p.lookback_days)).strftime("%Y-%m-%d")
    return since, (now + timedelta(days=1)).strftime("%Y-%m-%d")


def snowflake_ms(tweet_id: str) -> Optional[int]:
    """Creation time encoded in a snowflake tweet ID (IDs after Nov 2010), else None."""
    if not str(tweet_id).isdigit():
        return None
    v = int(tweet_id)
    if v < SNOWFLAKE_MIN_ID:
        return None
    return (v >> 22) + TWITTER_EPOCH_MS


def validate_ids(ids: list, since: str, until: str) -> tuple[list, list]:
    """Keep numeric IDs whose snowflake timestamp falls in [since, until); pre-snowflake IDs pass
    only when the window starts before snowflakes existed. Returns (kept, rejected)."""
    lo = int(datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    hi = int(datetime.strptime(until, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    kept, rejected = [], []
    for tid in ids:
        tid = str(tid)
        ts = snowflake_ms(tid)
        if not tid.isdigit():
            rejected.append(tid)
        elif ts is None:
            (kept if lo < TWITTER_EPOCH_MS else rejected).append(tid)
        elif lo <= ts < hi:
            kept.append(tid)
        else:
            rejected.append(tid)
    return kept, rejected


def _retry_delay(retry_after: Optional[str], attempt: int) -> float:
    try:
        wait = float(retry_after) if retry_after else 5.0 * 2 ** (attempt - 1)
    except ValueError:
        wait = 5.0 * 2 ** (attempt - 1)
    return max(0.0, min(wait, config.x_md_retry_max_seconds()))


async def _resolve_handle_xmd(client, handle: str, since: str, p: AstroturfMapperInput) -> dict:
    """x.md bulk-history route for one handle (see module docs). 502/503/504 are retried (honouring
    Retry-After, CN_XMD_RETRY_ATTEMPTS in total); then, like 401/403/404 and other 4xx/5xx, they
    degrade to a per-handle warning."""
    seen = set()
    tweet_ids = []
    until = None
    body = {}
    profile = {}
    warning = None
    walk_complete = False
    cap = _post_cap(p)
    retries = 0
    while len(tweet_ids) < cap:
        params = {
            "since": since,
            "max_posts": min(5000, cap - len(tweet_ids) + 1),
            "format": "json",
            "with_replies": "true" if p.with_replies else "false",
            "with_reposts": "false",  # reposts are the ORIGINAL author's post — exclude
        }
        if until:
            params["until"] = until
        r = await client.get(f"/api/v1/profiles/{handle}/posts", params=params)
        if r.status_code in (502, 503, 504) and retries + 1 < config.x_md_retry_attempts():
            retries += 1
            await asyncio.sleep(_retry_delay(r.headers.get("Retry-After"), retries))
            continue
        retries = 0
        if r.status_code == 429:
            raise RuntimeError(
                f"x.md rate limited on @{handle} (Retry-After: {r.headers.get('Retry-After', '?')}s); "
                "set X_MD_API_KEY for a higher import allowance or reduce max_tweets_per_handle"
            )
        if r.status_code == 401:
            warning = (
                f"x.md returned HTTP 401 for @{handle}: the x.md API key is missing or invalid; "
                "bind the x_md_api_key secret to this deployment (env var X_MD_API_KEY or x_md_api_key)"
            )
            break
        if r.status_code in (403, 404):
            warning = "profile not found or not publicly readable via x.md"
            break
        if r.status_code >= 400:
            # 5xx bulk-import hiccups and any other 4xx degrade per-handle; surface the error body
            detail = " ".join(r.text[:200].split())
            warning = (f"x.md returned HTTP {r.status_code} for @{handle}; "
                       + (f"partial: {len(tweet_ids)} posts resolved before the error" if tweet_ids else "no posts resolved for this handle"))
            if detail:
                warning += f" — {detail}"
            break
        try:
            body = r.json()
        except ValueError:
            warning = f"x.md returned a non-JSON response for @{handle}; no posts resolved for this handle"
            break
        if isinstance(body, dict) and body.get("error") and not body.get("posts"):
            detail = " ".join(json.dumps(body.get("error"))[:200].split())
            warning = (f"x.md returned an error with HTTP 200 for @{handle}; "
                       + (f"partial: {len(tweet_ids)} posts resolved before the error" if tweet_ids else "no posts resolved for this handle")
                       + f" — {detail}")
            break
        for post in body.get("posts", []):
            pid = str(post.get("id") or "")
            if pid and pid not in seen:
                seen.add(pid)
                tweet_ids.append(pid)
        if body.get("profile"):
            profile = body["profile"]  # first page carries the profile record
        meta = body.get("meta", {})
        if meta.get("truncated") and meta.get("next_until") and len(tweet_ids) < cap:
            until = meta["next_until"]  # continue the walk; dedupe boundary via `seen`
        else:
            walk_complete = not meta.get("truncated")
            break
    entry = {
        "handle": handle,
        "user_id": profile.get("id"),
        "tweet_ids": tweet_ids[:cap],
        "tweets_scanned": len(tweet_ids[:cap]),
        "source": "xmd",
        "complete_walk": bool(walk_complete and not warning and len(tweet_ids) < cap),
    }
    if warning:
        entry["warning"] = warning
    return entry


async def _resolve_handle_grok_x_search(handle: str, since: str, until: str, p: AstroturfMapperInput) -> dict:
    """Resolve one handle to recent post IDs via xAI's Grok X Search tool.

    Published xAI Responses API route (not a grok.com/X login): x_search scoped with
    allowed_x_handles + from_date/to_date; the model echoes the x.com post URLs and the
    numeric tweet IDs are parsed out of them. Billed per post fetched ($5/1k posts as of
    2026-09, reported in usage.server_side_tool_usage_details) plus tokens — an xAI
    meter, not X's pay-per-use API.
    """
    import httpx

    entry = {"handle": handle, "user_id": None, "tweet_ids": [], "tweets_scanned": 0, "source": "grok_x_search"}
    api_key = os.environ.get("XAI_API_KEY")
    if not api_key:
        entry["warning"] = "XAI_API_KEY not set; grok_x_search source unavailable for this handle"
        return entry
    cap = _post_cap(p)
    query = f"from:{handle} -is:retweet" + ("" if p.with_replies else " -is:reply")
    prompt = (
        f"Use X Search only (no web search). First, use X Search user search to find @{handle} and put "
        f"'USER_ID: <numeric profile id>' on the FIRST line of your reply. Then list up to {cap} original "
        f"posts by @{handle} posted from {since} through {until} (query: {query}) as full x.com post URLs "
        "(https://x.com/<handle>/status/<id>), one per line, most recent first. This is read-only: do not "
        "post, reply, like, repost, or follow anything. If no posts are found, reply exactly: NONE"
    )
    body = {
        "model": config.xai_xsearch_model(),
        "input": [{"role": "user", "content": prompt}],
        "tools": [{"type": "x_search", "allowed_x_handles": [handle], "from_date": since, "to_date": until}],
        "max_turns": 2,
        "stream": False,
    }
    async with httpx.AsyncClient(timeout=300.0) as client:
        r = await client.post(
            f"{config.xai_api_base()}/responses",
            json=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
    if r.status_code == 429:
        raise RuntimeError(
            f"xAI rate limited on grok x_search for @{handle} (Retry-After: {r.headers.get('Retry-After', '?')}s); "
            "reduce max_tweets_per_handle or check the XAI team rate limits"
        )
    if r.status_code in (401, 403):
        entry["warning"] = "XAI_API_KEY missing or invalid; grok_x_search unavailable for this handle"
        return entry
    if r.status_code >= 400:
        entry["warning"] = f"xAI returned HTTP {r.status_code} for grok x_search on @{handle}"
        return entry
    resp = r.json()
    texts = []
    for item in resp.get("output", []):
        if item.get("type") != "message":
            continue
        for c in item.get("content", []):
            if c.get("type") == "output_text":
                texts.append(c.get("text") or "")
                for a in c.get("annotations") or []:
                    if a.get("url"):
                        texts.append(a["url"])
    ids = _extract_status_ids("\n".join(texts), handle)
    usage = (resp.get("usage") or {}).get("server_side_tool_usage_details") or {}
    entry["user_id"] = _parse_user_id("\n".join(texts))
    entry["tweet_ids"] = ids[:cap]
    entry["tweets_scanned"] = len(entry["tweet_ids"])
    if usage.get("x_posts_fetched"):
        entry["x_posts_fetched"] = usage["x_posts_fetched"]
    if not ids:
        entry["warning"] = f"grok x_search found no posts for @{handle} in the requested window"
    return entry


async def _resolve_handle_grok_cli(handle: str, since: str, until: str, p: AstroturfMapperInput) -> dict:
    """Resolve one handle via the Grok Build CLI in headless mode (documented for scripts/CI).

    Runs `grok -p` with a read-only, X-Search-only prompt and parses tweet IDs from the
    echoed x.com status URLs. Auth is the CLI's own cached login (GROK_HOME /
    ~/.grok/auth.json) or XAI_API_KEY — this code never reads, prints, or passes
    credentials. Requires the grok binary (GROK_BIN, default "grok" on PATH).
    """
    import shutil

    entry = {"handle": handle, "user_id": None, "tweet_ids": [], "tweets_scanned": 0, "source": "grok_cli"}
    bin_path = config.grok_bin()
    if shutil.which(bin_path) is None and not os.path.exists(bin_path):
        entry["warning"] = f"grok CLI not found ({bin_path}); grok_cli source unavailable for this handle"
        return entry
    cap = _post_cap(p)
    query = f"from:{handle} -is:retweet" + ("" if p.with_replies else " -is:reply")
    prompt = (
        f"Use X Search (x_search) only, skip web search. First run a user search for @{handle} and put "
        f"'USER_ID: <numeric profile id>' on the FIRST line of your reply. Then list up to {cap} original "
        f"posts by @{handle} posted from {since} through {until} (query: {query}) as full x.com post URLs "
        "(https://x.com/<handle>/status/<id>), one per line, most recent first. This task is read-only: "
        "do not post, reply, like, repost, or follow anything. If no posts are found, reply exactly: NONE"
    )
    cmd = [bin_path, "--no-subagents", "--no-auto-update", "--max-turns", "6", "--reasoning-effort", "low", "-p", prompt]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=tempfile.mkdtemp(),
            env=os.environ.copy(),
        )
    except OSError as e:
        entry["warning"] = f"grok CLI failed to start for @{handle}: {e}"
        return entry
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=300)
    except asyncio.TimeoutError:
        proc.kill()
        entry["warning"] = f"grok CLI timed out after 300s on @{handle}"
        return entry
    if proc.returncode != 0:
        tail = err_b.decode(errors="replace")[-300:]
        entry["warning"] = f"grok CLI exited {proc.returncode} for @{handle} (not signed in? run `grok login --device-code`): {tail}"
        return entry
    out_text = out_b.decode(errors="replace")
    ids = _extract_status_ids(out_text, handle)
    entry["user_id"] = _parse_user_id(out_text)
    entry["tweet_ids"] = ids[:cap]
    entry["tweets_scanned"] = len(entry["tweet_ids"])
    if not ids:
        entry["warning"] = f"grok CLI found no posts for @{handle} in the requested window"
    return entry


async def _grok_fallbacks(handle: str, since: str, until: str, p: AstroturfMapperInput) -> list[dict]:
    """Candidate grok resolvers for handle_source="auto", in order: xAI API if keyed, then the CLI if installed."""
    import shutil

    out = []
    if os.environ.get("XAI_API_KEY"):
        g = await _resolve_handle_grok_x_search(handle, since, until, p)
        out.append(g)
        if g.get("tweet_ids"):
            return out
    bin_path = config.grok_bin()
    if shutil.which(bin_path) is not None or os.path.exists(bin_path):
        out.append(await _resolve_handle_grok_cli(handle, since, until, p))
    return out




def _cache_path(handle: str, with_replies: bool, root: Optional[str] = None) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]", "_", handle.lower())
    return os.path.join(root or config.index_root(), "resolution_cache", f"{safe}{'_replies' if with_replies else ''}.json")


def load_cache(handle: str, with_replies: bool, root: Optional[str] = None) -> Optional[dict]:
    path = _cache_path(handle, with_replies, root)
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_cache(handle: str, with_replies: bool, entry: dict, root: Optional[str] = None) -> None:
    path = _cache_path(handle, with_replies, root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(entry, f)
    os.replace(tmp, path)


def _newest_day(ids: list) -> Optional[str]:
    ts = [snowflake_ms(i) for i in ids]
    ts = [t for t in ts if t]
    if not ts:
        return None
    return datetime.fromtimestamp(max(ts) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _validate_entry(entry: dict, since: str, until: str) -> dict:
    kept, rejected = validate_ids(entry.get("tweet_ids") or [], since, until)
    entry["tweet_ids"] = kept
    entry["tweets_scanned"] = len(kept)
    if rejected:
        entry["ids_rejected"] = len(rejected)
        note = f"{len(rejected)} post IDs from {entry.get('source')} rejected (timestamp outside {since}..{until} or not numeric)"
        entry["warning"] = f"{entry['warning']}; {note}" if entry.get("warning") else note
    return entry


async def _resolve_one(client, handle: str, since: str, until: str, p: AstroturfMapperInput) -> dict:
    if p.handle_source in ("grok_x_search", "grok_cli"):
        resolver = _resolve_handle_grok_x_search if p.handle_source == "grok_x_search" else _resolve_handle_grok_cli
        try:
            entry = await resolver(handle, since, until, p)
        except RuntimeError:
            raise
        except httpx.HTTPError as e:
            entry = {"handle": handle, "user_id": None, "tweet_ids": [], "tweets_scanned": 0,
                     "source": p.handle_source, "warning": f"resolver request failed for @{handle}: {e}"}
        entry = _validate_entry(entry, since, until)
        if not entry.get("tweet_ids"):
            try:
                x = await _resolve_handle_xmd(client, handle, since, p)
            except RuntimeError:
                raise
            except httpx.HTTPError as e:
                x = {"tweet_ids": [], "warning": f"x.md request failed: {e}"}
            if x.get("tweet_ids"):
                entry.update({"tweet_ids": x["tweet_ids"], "tweets_scanned": x["tweets_scanned"],
                              "source": f"{p.handle_source}-warning+xmd",
                              "warning": f"{p.handle_source}: {entry.get('warning')}; recovered via x.md"})
                if x.get("user_id"):
                    entry["user_id"] = x["user_id"]
            else:
                entry["warning"] = f"{p.handle_source}: {entry.get('warning')}; x.md: {x.get('warning', 'no posts')}"
        return entry
    try:
        entry = await _resolve_handle_xmd(client, handle, since, p)
    except RuntimeError:
        raise
    except httpx.HTTPError as e:
        entry = {"handle": handle, "user_id": None, "tweet_ids": [], "tweets_scanned": 0,
                 "source": "xmd", "warning": f"x.md request failed for @{handle}: {e}"}
    if p.handle_source == "auto" and entry.get("warning"):
        note = entry["warning"]
        for g in await _grok_fallbacks(handle, since, until, p):
            g = _validate_entry(g, since, until)
            if g.get("tweet_ids"):
                entry.update({"tweet_ids": g["tweet_ids"], "tweets_scanned": g["tweets_scanned"],
                              "source": f"auto:xmd-warning+{g['source']}"})
                note = f"x.md: {note}; recovered via {g['source']}"
                if g.get("x_posts_fetched"):
                    entry["x_posts_fetched"] = g["x_posts_fetched"]
                break
            if g.get("warning"):
                note = f"{note}; {g['source']}: {g['warning']}"
        entry["warning"] = note
    return entry


async def resolve_all(p: AstroturfMapperInput, cache_root: Optional[str] = None, now: Optional[datetime] = None) -> list[dict]:
    """Resolve every target handle. With use_resolution_cache, a complete earlier fetch that covers
    the requested window is reused and only posts since its newest post (minus one day) are fetched."""
    since, until = window(p, now)
    headers = {"Accept": "application/json"}
    api_key = config.x_md_api_key()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    cap = _post_cap(p)
    out = []
    async with httpx.AsyncClient(base_url=config.x_md_base_url(), headers=headers, timeout=300.0) as client:
        for raw in p.target_handles:
            handle = raw.strip().lstrip("@")
            cache = load_cache(handle, p.with_replies, cache_root) if p.use_resolution_cache else None
            cached_ids: list = []
            fetch_since = since
            if cache and cache.get("complete") and cache.get("since", "9999") <= since and cache.get("newest_day"):
                cached_ids, _ = validate_ids(cache.get("ids") or [], since, until)
                overlap = (datetime.strptime(cache["newest_day"], "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
                fetch_since = max(since, overlap)
            entry = await _resolve_one(client, handle, fetch_since, until, p)
            fresh = list(entry.get("tweet_ids") or [])
            merged = list(dict.fromkeys(fresh + cached_ids))[:cap]
            entry["tweet_ids"] = merged
            entry["tweets_scanned"] = len(merged)
            entry["handle"] = handle
            if cache is not None and cached_ids:
                entry["cache"] = {"reused_ids": len(cached_ids), "fetched_since": fetch_since}
            if p.use_resolution_cache and (fresh or cached_ids) and not entry.get("ids_rejected"):
                prev_since = cache.get("since") if cache and cache.get("complete") else since
                fresh_complete = bool(entry.get("complete_walk")) and entry.get("source") == "xmd" and not entry.get("warning")
                complete = fresh_complete and (bool(cached_ids and cache and cache.get("complete")) or fetch_since == since)
                all_ids = list(dict.fromkeys(fresh + list((cache or {}).get("ids") or [])))
                save_cache(handle, p.with_replies, {
                    "handle": handle,
                    "since": min(prev_since, since) if complete else since,
                    "ids": all_ids,
                    "newest_day": _newest_day(all_ids),
                    "complete": complete,
                    "source": entry.get("source"),
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                }, cache_root)
            entry.pop("complete_walk", None)
            out.append(entry)
    return out
