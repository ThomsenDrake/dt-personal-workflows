"""Run the memory-heavy steps (index build, analysis) on a Mistral Cloud VM.

A managed worker has a fixed, small instance and no volume, so with CN_COMPUTE=mistral_cloud the
worker creates one VM per job through the Mistral Cloud API, as its own service account (the
deployment needs the cloud_user role). It uploads the worker code, the locked requirements and a
uv binary, writes the job and the CN_* settings (mode 600), and starts
`python -m worker.entrypoints.compute_job` in the background. While the job runs, the activity
heartbeats the job's progress and the VM's ID; a retried activity reattaches to that VM instead of
starting over. The VM is deleted when the job ends, fails or is cancelled, and the platform deletes
it after CN_COMPUTE_TTL_SECONDS in any case.

The VM never sees the Bitwarden token or a Mistral credential: only the CN_* settings, including
CN_BLOB_CONFIG_JSON, which it needs to read and write the index in the bucket.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shlex
import shutil
import tarfile
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

from . import config

logger = logging.getLogger(__name__)

REMOTE_DIR = "/opt/cn"
JOB_FILE = f"{REMOTE_DIR}/job.json"
ENV_FILE = f"{REMOTE_DIR}/env.json"
RESULT_FILE = f"{REMOTE_DIR}/result.json"
PROGRESS_FILE = f"{REMOTE_DIR}/progress.json"
LOG_FILE = f"{REMOTE_DIR}/job.log"
RUN_SCRIPT = f"{REMOTE_DIR}/run.sh"
BUNDLE_FILE = f"{REMOTE_DIR}/bundle.tgz"

FORWARDED_PREFIX = "CN_"
NOT_FORWARDED = ("CN_COMPUTE", "CN_INDEX_DIR", "CN_DUCKDB_MEMORY", "CN_DUCKDB_THREADS")

RUN_SH = f"""#!/bin/sh
set -eu
cd {REMOTE_DIR}
tar -xzf bundle.tgz
chmod +x bin/uv
export UV_PYTHON_INSTALL_DIR={REMOTE_DIR}/python UV_CACHE_DIR={REMOTE_DIR}/uv-cache
bin/uv venv -q -p 3.12 venv
bin/uv pip install -q -p venv/bin/python -r requirements.txt
PYTHONPATH={REMOTE_DIR}/src exec venv/bin/python -m worker.entrypoints.compute_job {JOB_FILE}
"""

LAUNCH_CMD = f"sh -c {shlex.quote(f'sh {RUN_SCRIPT} > {LOG_FILE} 2>&1')}"


class ComputeError(RuntimeError):
    pass


@dataclass
class ProcessState:
    running: bool
    exit_code: Optional[int]


class Machine(Protocol):
    state: dict

    async def write_file(self, path: str, data: bytes, mode: str) -> None: ...

    async def launch(self, cmd: str) -> str: ...

    async def process(self, process_id: str) -> Optional[ProcessState]: ...

    async def run(self, cmd: str) -> str: ...

    async def read_text(self, path: str) -> Optional[str]: ...

    async def delete(self) -> None: ...


class Provider(Protocol):
    async def create(self, name: str) -> Machine: ...

    async def attach(self, state: dict) -> Optional[Machine]: ...


class MistralCloudMachine:
    def __init__(self, sandbox, provider: "MistralCloudProvider"):
        self._sandbox = sandbox
        self._provider = provider
        self.state = {"service_id": sandbox.service_id, "app_id": sandbox.app_id, "name": sandbox.name}

    async def write_file(self, path: str, data: bytes, mode: str) -> None:
        await self._sandbox.filesystem.write_file(path, data, mode=mode)

    async def launch(self, cmd: str) -> str:
        return await self._sandbox.launch_process(cmd)

    async def process(self, process_id: str) -> Optional[ProcessState]:
        for p in await self._sandbox.list_processes():
            if p.id == process_id:
                return ProcessState(running=p.status == "running", exit_code=p.exit_code)
        return None

    async def run(self, cmd: str) -> str:
        res = await self._sandbox.exec(cmd, timeout=120)
        return res.stdout

    async def read_text(self, path: str) -> Optional[str]:
        from koyeb.sandbox.filesystem import SandboxFileNotFoundError

        try:
            info = await self._sandbox.filesystem.read_file(path)
        except SandboxFileNotFoundError:
            return None
        content = info.content
        return content.decode() if isinstance(content, bytes) else content

    async def delete(self) -> None:
        await self._provider.delete_app(self.state["app_id"])


class MistralCloudProvider:
    """Mistral Cloud VMs, reached as this worker's identity: its rotating service-account token on a
    managed deployment, else MISTRAL_API_KEY."""

    def __init__(self):
        self.host = config.compute_api_url()

    def _token(self) -> str:
        from mistralai.workflows.core.auth import get_token_provider

        provider = get_token_provider()
        if provider is None:
            raise ComputeError("CN_COMPUTE=mistral_cloud needs the worker's service-account token or MISTRAL_API_KEY")
        return provider.get_token()

    async def create(self, name: str) -> Machine:
        from koyeb.sandbox import AsyncSandbox

        try:
            sandbox = await AsyncSandbox.create(
                image=config.compute_image(), name=name, wait_ready=True, timeout=900,
                instance_type=config.compute_instance_type(), region=config.compute_region(),
                api_token=self._token(), host=self.host, idle_timeout=0,
                delete_after_delay=config.compute_ttl_seconds(),
            )
        except Exception as e:
            raise ComputeError(f"Mistral Cloud refused to create a {config.compute_instance_type()} VM in "
                               f"{config.compute_region()} ({e}); the deployment's service account needs the "
                               f"cloud_user role") from e
        return MistralCloudMachine(sandbox, self)

    async def attach(self, state: dict) -> Optional[Machine]:
        from koyeb.sandbox import AsyncSandbox

        try:
            sandbox = await AsyncSandbox.get_from_id(state["service_id"], api_token=self._token(), host=self.host)
        except Exception as e:
            logger.warning("compute VM %s is not reachable any more: %s", state.get("service_id"), e)
            return None
        return MistralCloudMachine(sandbox, self)

    async def delete_app(self, app_id: str) -> None:
        from koyeb.sandbox.clients import get_async_api_clients
        from koyeb.sandbox.control_plane import AsyncControlPlane

        await AsyncControlPlane(get_async_api_clients(self._token(), self.host)).delete_app(app_id)


def forwarded_env() -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.startswith(FORWARDED_PREFIX) and not k.startswith("CN_COMPUTE") and k not in NOT_FORWARDED}
    env.update({
        "CN_INDEX_DIR": "/data/cn-index",
        "CN_DUCKDB_MEMORY": config.compute_duckdb_memory(),
        "CN_DUCKDB_THREADS": str(config.compute_duckdb_threads()),
    })
    return env


def bundle() -> bytes:
    """The worker source, the locked requirements and a uv binary, as one tar.gz."""
    import worker

    src = os.path.dirname(os.path.dirname(os.path.abspath(worker.__file__)))
    req = config.compute_requirements()
    if not os.path.exists(req):
        raise ComputeError(f"locked requirements not found at {req} (CN_COMPUTE_REQUIREMENTS)")
    uv = shutil.which("uv")
    if not uv:
        raise ComputeError("the uv binary is not on PATH; the compute VM installs the locked requirements with it")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(os.path.join(src, "worker"), arcname="src/worker",
                filter=lambda ti: None if "__pycache__" in ti.name or ti.name.endswith(".pyc") else ti)
        tar.add(req, arcname="requirements.txt")
        tar.add(uv, arcname="bin/uv")
    return buf.getvalue()


def _previous_state(details) -> Optional[dict]:
    for d in reversed(list(details or [])):
        if isinstance(d, dict) and isinstance(d.get("compute"), dict):
            return d["compute"]
    return None


async def _start(provider: Provider, job: str, args: dict, files: Callable[[], bytes]) -> tuple[Machine, str]:
    machine = await provider.create(f"cn-{job.replace('_', '-')}-{uuid.uuid4().hex[:10]}")
    try:
        await machine.write_file(BUNDLE_FILE, files(), "0644")
        await machine.write_file(ENV_FILE, json.dumps(forwarded_env()).encode(), "0600")
        await machine.write_file(JOB_FILE, json.dumps({"job": job, "args": args}, default=str).encode(), "0600")
        await machine.write_file(RUN_SCRIPT, RUN_SH.encode(), "0755")
        process_id = await machine.launch(LAUNCH_CMD)
    except BaseException:
        await _delete_quietly(machine)
        raise
    return machine, process_id


async def _with_heartbeats(coro, heartbeat: Callable[..., None], payload: dict, every: float):
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=every)
            if done:
                return task.result()
            heartbeat(payload)
    finally:
        if not task.done():
            task.cancel()


async def _delete_quietly(machine: Machine) -> None:
    try:
        await asyncio.shield(machine.delete())
    except BaseException as e:
        logger.warning("could not delete compute VM %s: %s", machine.state.get("service_id"), e)


async def _tail(machine: Machine) -> str:
    try:
        return (await machine.run(f"tail -c 4000 {LOG_FILE}")).strip()
    except Exception as e:
        return f"(job log unavailable: {e})"


async def _progress(machine: Machine) -> Optional[dict]:
    try:
        raw = await machine.read_text(PROGRESS_FILE)
        return json.loads(raw) if raw else None
    except Exception:
        return None


async def run_job(job: str, args: dict, heartbeat: Callable[..., None], previous=None,
                  provider: Optional[Provider] = None, files: Optional[Callable[[], bytes]] = None,
                  poll_seconds: Optional[float] = None, max_poll_errors: int = 10) -> dict:
    """Run one compute job on a Mistral Cloud VM and return what it wrote to its result file.

    `previous` is the activity's last heartbeat details: when it names a VM whose job is still
    running or finished, this attempt follows that job instead of starting a new one."""
    provider = provider or MistralCloudProvider()
    poll = config.compute_poll_seconds() if poll_seconds is None else poll_seconds
    machine = None
    process_id = None
    prev = _previous_state(previous)
    if prev and prev.get("job") == job and prev.get("process_id"):
        machine = await provider.attach(prev["vm"])
        if machine is not None:
            state = await machine.process(prev["process_id"])
            if state is None or (not state.running and state.exit_code not in (0, None)):
                await _delete_quietly(machine)
                machine = None
            else:
                process_id = prev["process_id"]
    if machine is None:
        machine, process_id = await _with_heartbeats(_start(provider, job, args, files or bundle), heartbeat,
                                                     {"compute": {"job": job, "starting": True}}, max(poll, 0.01))
    compute = {"job": job, "vm": machine.state, "process_id": process_id}
    started = time.monotonic()
    try:
        errors = 0
        while True:
            try:
                state = await machine.process(process_id)
                errors = 0
            except Exception as e:
                errors += 1
                if errors >= max_poll_errors:
                    raise ComputeError(f"lost contact with compute VM {machine.state.get('service_id')}: {e}") from e
                state = ProcessState(running=True, exit_code=None)
            if state is None:
                raise ComputeError(f"the {job} job disappeared from compute VM {machine.state.get('service_id')}")
            if not state.running:
                break
            heartbeat({"compute": compute, "progress": await _progress(machine),
                       "elapsed_s": round(time.monotonic() - started)})
            await asyncio.sleep(poll)
        if state.exit_code != 0:
            raise ComputeError(f"the {job} job failed on compute VM {machine.state.get('service_id')} "
                               f"(exit {state.exit_code}):\n{await _tail(machine)}")
        raw = await machine.read_text(RESULT_FILE)
        if not raw:
            raise ComputeError(f"the {job} job exited 0 but wrote no result:\n{await _tail(machine)}")
        return json.loads(raw)
    finally:
        await _delete_quietly(machine)
