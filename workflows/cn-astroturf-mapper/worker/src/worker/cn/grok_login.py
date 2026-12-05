"""Grok CLI device-code login (RFC 8628) for handle_source "grok_cli" / "auto".

The verification URL and user code have to reach the person completing the login, so the code is
shown in the workflow's pending-input label. That label is part of the execution's event history.
The workflow result and the get_grok_auth query never carry the code, and the CLI's token file is
never read. Login and the CLI calls that rely on it run in one sticky worker session, so the cached
login is on the same container that uses it.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Optional

from . import config

_DEVICE_URL_RE = re.compile(r"https?://[^\s\"']+")
_DEVICE_CODE_PARAM_RE = re.compile(r"user_code=([A-Za-z0-9-]+)")
_DEVICE_DASH_CODE_RE = re.compile(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b")
_GROK_AUTH_SECRET_KEYS = {"user_code"}  # ggignore


def parse_device_login_output(text: str) -> dict:
    """Verification URL and user code from `grok login --device-auth` output."""
    text = text or ""
    out = {}
    urls = _DEVICE_URL_RE.findall(text)
    url = (
        next((u for u in urls if "user_code=" in u), None)
        or next((u for u in urls if "device" in u or "oauth" in u), None)
        or (urls[0] if urls else None)
    )
    if url:
        out["verification_url"] = url
    m = _DEVICE_CODE_PARAM_RE.search(text) or _DEVICE_DASH_CODE_RE.search(text)
    if m:
        out["user_code"] = m.group(1)
    return out


def public_grok_auth(d: Optional[dict]) -> Optional[dict]:
    """Login state safe for the result and queries: no user_code key, no user_code= URL parameter."""
    if d is None:
        return None
    out = {k: v for k, v in d.items() if k not in _GROK_AUTH_SECRET_KEYS}
    url = out.get("verification_url")
    if isinstance(url, str) and "user_code=" in url:
        base, _, qs = url.partition("?")
        kept = [kv for kv in qs.split("&") if kv and not kv.startswith("user_code=")]
        out["verification_url"] = base + ("?" + "&".join(kept) if kept else "")
    return out


def _binary_available(bin_path: str) -> bool:
    return shutil.which(bin_path) is not None or os.path.exists(bin_path)


def _pid_alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[-1].split()[0] != "Z"
    except OSError:
        return False


async def start_login() -> dict:
    bin_path = config.grok_bin()
    if not _binary_available(bin_path):
        return {"status": "no_binary", "detail": f"grok CLI not found ({bin_path})"}
    if os.environ.get("XAI_API_KEY"):
        return {"status": "authenticated", "detail": "XAI_API_KEY set"}
    if os.path.exists(os.path.join(config.grok_home(), "auth.json")):
        return {"status": "authenticated", "detail": "cached login present"}
    run_dir = tempfile.mkdtemp(prefix="grok-login-")
    log_path = os.path.join(run_dir, "login.log")
    with open(log_path, "wb") as log_f:
        proc = subprocess.Popen([bin_path, "login", "--device-auth"], stdout=log_f, stderr=subprocess.STDOUT,
                                env=os.environ.copy(), cwd=run_dir)
    deadline = datetime.now(timezone.utc) + timedelta(seconds=20)
    while datetime.now(timezone.utc) < deadline:
        try:
            with open(log_path, "r", errors="replace") as f:
                parsed = parse_device_login_output(f.read())
        except OSError:
            parsed = {}
        if parsed.get("verification_url") and parsed.get("user_code"):
            return {"status": "pending", "verification_url": parsed["verification_url"],
                    "user_code": parsed["user_code"], "pid": proc.pid}
        if proc.poll() is not None:
            break
        await asyncio.sleep(1)
    return {"status": "failed", "detail": "grok login exited before printing a verification URL", "pid": proc.pid}


async def wait_login(pid: int, timeout_seconds: int = 600) -> dict:
    bin_path = config.grok_bin()
    auth_json = os.path.join(config.grok_home(), "auth.json")
    deadline = datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds)
    while datetime.now(timezone.utc) < deadline:
        if os.path.exists(auth_json) and _binary_available(bin_path):
            try:
                probe = await asyncio.to_thread(subprocess.run, [bin_path, "models"], capture_output=True,
                                                timeout=60, env=os.environ.copy())
                if probe.returncode == 0:
                    return {"status": "authenticated"}
            except (OSError, subprocess.TimeoutExpired):
                pass
        if not _pid_alive(pid) and not os.path.exists(auth_json):
            return {"status": "failed", "detail": "grok login process exited before completing"}
        await asyncio.sleep(5)
    return {"status": "timeout"}
