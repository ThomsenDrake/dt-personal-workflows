"""The Mistral Cloud compute runner (worker.cn.compute) and the remote-compute mode end to end."""
import asyncio
import io
import json
import os
import tarfile

import pytest

from worker.cn import compute, store
from worker.cn import index as idx
from worker.entrypoints import compute_job
from worker.workflows import activities

from fakes import HOOK_URL, XMD_BASE, FakeNet, world_files


class FakeMachine:
    def __init__(self, provider, name):
        self.provider = provider
        self.state = {"service_id": f"svc-{name}", "app_id": f"app-{name}", "name": name}
        self.files = {}
        self.modes = {}
        self.processes = {}
        self.deleted = False
        self.behaviour = provider.behaviour

    async def write_file(self, path, data, mode):
        self.files[path] = data
        self.modes[path] = mode

    async def launch(self, cmd):
        assert cmd == compute.LAUNCH_CMD
        pid = f"p{len(self.processes)}"
        self.processes[pid] = {"running": True, "exit_code": None}
        asyncio.get_running_loop().create_task(self._run(pid))
        return pid

    async def _run(self, pid):
        await asyncio.sleep(0)
        spec = json.loads(self.files[compute.JOB_FILE])
        try:
            result = await self.behaviour(self, spec)
        except Exception as e:
            self.files[compute.LOG_FILE] = f"Traceback\n{e}".encode()
            self.processes[pid] = {"running": False, "exit_code": 1}
            return
        self.files[compute.RESULT_FILE] = json.dumps(result, default=str).encode()
        self.processes[pid] = {"running": False, "exit_code": 0}

    async def process(self, pid):
        p = self.processes.get(pid)
        return None if p is None else compute.ProcessState(**p)

    async def run(self, cmd):
        assert cmd.startswith("tail -c 4000 ")
        return self.files.get(compute.LOG_FILE, b"").decode()[-4000:]

    async def read_text(self, path):
        data = self.files.get(path)
        return None if data is None else data.decode()

    async def delete(self):
        self.deleted = True


class FakeProvider:
    def __init__(self, behaviour=None):
        self.behaviour = behaviour or _echo
        self.machines = []

    async def create(self, name):
        m = FakeMachine(self, name)
        self.machines.append(m)
        return m

    async def attach(self, state):
        for m in self.machines:
            if m.state["service_id"] == state["service_id"] and not m.deleted:
                return m
        return None


async def _echo(machine, spec):
    machine.files[compute.PROGRESS_FILE] = json.dumps({"details": [{"step": "working"}]}).encode()
    await asyncio.sleep(0.05)
    return {"job": spec["job"], "args": spec["args"]}


def _bundle():
    return b"bundle"


def test_run_job_uploads_job_and_settings_heartbeats_and_deletes_the_vm(monkeypatch):
    monkeypatch.setenv("CN_BLOB_CONFIG_JSON", '{"storage_provider": "s3", "bucket_name": "b"}')
    monkeypatch.setenv("CN_BUCKETS", "8")
    monkeypatch.setenv("CN_COMPUTE_INSTANCE_TYPE", "3xlarge")
    monkeypatch.setenv("CN_COMPUTE_DUCKDB_MEMORY", "20GB")
    monkeypatch.setenv("X_MD_API_KEY", "xmd-secret")
    monkeypatch.setenv("BWS_ACCESS_TOKEN", "bws-secret")
    provider = FakeProvider()
    beats = []
    out = asyncio.run(compute.run_job("analyze", {"run_id": "r1"}, beats.append, provider=provider,
                                      files=_bundle, poll_seconds=0.01))
    assert out == {"job": "analyze", "args": {"run_id": "r1"}}
    [m] = provider.machines
    assert m.deleted
    assert m.files[compute.BUNDLE_FILE] == b"bundle"
    assert m.modes[compute.ENV_FILE] == "0600" and m.modes[compute.JOB_FILE] == "0600"
    assert m.modes[compute.RUN_SCRIPT] == "0755"
    env = json.loads(m.files[compute.ENV_FILE])
    assert env["CN_BLOB_CONFIG_JSON"] and env["CN_BUCKETS"] == "8"
    assert env["CN_DUCKDB_MEMORY"] == "20GB" and env["CN_INDEX_DIR"] == "/data/cn-index"
    assert not any(k.startswith("CN_COMPUTE") for k in env)
    assert "X_MD_API_KEY" not in env and "BWS_ACCESS_TOKEN" not in env
    assert beats and beats[0]["compute"]["vm"]["service_id"] == m.state["service_id"]
    assert any(b["progress"] for b in beats)


def test_failed_job_raises_with_the_log_tail_and_deletes_the_vm():
    async def boom(machine, spec):
        raise RuntimeError("duckdb ran out of memory")

    provider = FakeProvider(boom)
    with pytest.raises(compute.ComputeError, match="duckdb ran out of memory"):
        asyncio.run(compute.run_job("build_index", {}, lambda *a: None, provider=provider, files=_bundle,
                                    poll_seconds=0.01))
    assert provider.machines[0].deleted


def test_retried_attempt_follows_the_running_job_instead_of_starting_over():
    gate = {}

    async def slow(machine, spec):
        gate["started"] = True
        while not gate.get("go"):
            await asyncio.sleep(0.01)
        return {"done": True}

    provider = FakeProvider(slow)

    async def seeded():
        first = FakeMachine(provider, "first")
        first.files[compute.JOB_FILE] = json.dumps({"job": "build_index", "args": {}}).encode()
        provider.machines.append(first)
        pid = await first.launch(compute.LAUNCH_CMD)
        previous = [{"compute": {"job": "build_index", "vm": first.state, "process_id": pid}}]
        asyncio.get_running_loop().call_later(0.1, gate.__setitem__, "go", True)
        out = await compute.run_job("build_index", {}, lambda *a: None, previous=previous, provider=provider,
                                    files=_bundle, poll_seconds=0.01)
        return out, first

    out, first = asyncio.run(seeded())
    assert out == {"done": True}
    assert len(provider.machines) == 1, "no second VM was created"
    assert first.deleted


def test_retried_attempt_replaces_a_vm_whose_job_failed():
    provider = FakeProvider()

    async def flow():
        dead = FakeMachine(provider, "dead")
        provider.machines.append(dead)
        dead.processes["p0"] = {"running": False, "exit_code": 137}
        previous = [{"compute": {"job": "analyze", "vm": dead.state, "process_id": "p0"}}]
        out = await compute.run_job("analyze", {"x": 1}, lambda *a: None, previous=previous, provider=provider,
                                    files=_bundle, poll_seconds=0.01)
        return out, dead

    out, dead = asyncio.run(flow())
    assert out == {"job": "analyze", "args": {"x": 1}}
    assert dead.deleted and len(provider.machines) == 2 and provider.machines[1].deleted


def test_cancelled_activity_deletes_the_vm():
    async def forever(machine, spec):
        await asyncio.sleep(3600)

    provider = FakeProvider(forever)

    async def flow():
        task = asyncio.create_task(compute.run_job("build_index", {}, lambda *a: None, provider=provider,
                                                   files=_bundle, poll_seconds=0.01))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(flow())
    assert provider.machines[0].deleted


def test_bundle_holds_the_worker_source_the_locked_requirements_and_uv(tmp_path, monkeypatch):
    req = tmp_path / "requirements.txt"
    req.write_text("duckdb==1.5.6 --hash=sha256:00\n")
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\n")
    uv.chmod(0o755)
    monkeypatch.setenv("CN_COMPUTE_REQUIREMENTS", str(req))
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    names = tarfile.open(fileobj=io.BytesIO(compute.bundle()), mode="r:gz").getnames()
    assert "requirements.txt" in names and "bin/uv" in names
    assert "src/worker/entrypoints/compute_job.py" in names and "src/worker/cn/index.py" in names
    assert not any("__pycache__" in n for n in names)


def test_run_script_installs_python_3_12_and_the_locked_requirements_then_runs_the_job():
    assert "bin/uv venv -q -p 3.12 venv" in compute.RUN_SH
    assert "-r requirements.txt" in compute.RUN_SH
    assert f"-m worker.entrypoints.compute_job {compute.JOB_FILE}" in compute.RUN_SH
    assert compute.LOG_FILE in compute.LAUNCH_CMD


class FakeBucket:
    def __init__(self):
        self.blobs = {}

    def install(self, monkeypatch):
        from mistralai.workflows.core.storage import blob_storage
        from mistralai.workflows.core.storage.blob_storage import BlobNotFoundError

        bucket = self

        class Storage:
            def __init__(self, cfg):
                self.prefix = cfg.prefix

            def _k(self, key):
                return f"{self.prefix}/{key}" if self.prefix else key

            async def upload_blob(self, key, content):
                bucket.blobs[self._k(key)] = bytes(content)
                return key

            async def get_blob(self, key):
                if self._k(key) not in bucket.blobs:
                    raise BlobNotFoundError(key)
                return bucket.blobs[self._k(key)]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return None

        monkeypatch.setattr(blob_storage, "get_blob_storage", lambda cfg: Storage(cfg))


class InProcessVMs(FakeProvider):
    """Runs each VM job in this process, on its own disk (a separate CN_INDEX_DIR), with only the
    settings the runner forwarded, exactly as compute_job does on a real VM."""

    def __init__(self, root):
        super().__init__(self._job)
        self.root = root

    async def _job(self, machine, spec):
        disk = os.path.join(self.root, machine.state["name"])
        saved_env = dict(os.environ)
        saved_beat = activities._heartbeat
        try:
            for k in [k for k in os.environ if k.startswith("CN_")]:
                del os.environ[k]
            os.environ.update(json.loads(machine.files[compute.ENV_FILE]))
            os.environ["CN_INDEX_DIR"] = disk
            activities._heartbeat = lambda *d: machine.files.__setitem__(
                compute.PROGRESS_FILE, json.dumps({"details": list(d)}, default=str).encode())
            return await compute_job.JOBS[spec["job"]](**spec["args"])
        finally:
            os.environ.clear()
            os.environ.update(saved_env)
            activities._heartbeat = saved_beat


def test_remote_compute_mode_end_to_end(tmp_path, monkeypatch):
    from worker.cn import cndata

    from fakes import CN_BASE
    from test_workflows_e2e import ACTIVITIES, FakeLLM, _exec, _run

    worker_dir = tmp_path / "worker-index"
    monkeypatch.setenv("CN_COMPUTE", "mistral_cloud")
    monkeypatch.setenv("CN_INDEX_DIR", str(worker_dir))
    monkeypatch.setenv("CN_BLOB_CONFIG_JSON", json.dumps({"storage_provider": "s3", "bucket_name": "cn", "prefix": "cn-index"}))
    monkeypatch.setenv("CN_BUCKETS", "4")
    monkeypatch.setenv("CN_GLOBAL_MIN_RATINGS", "3")
    monkeypatch.setenv("CN_GLOBAL_WINDOW_DAYS", "100000")
    monkeypatch.setenv("CN_COMPUTE_POLL_SECONDS", "0.05")
    monkeypatch.setenv("X_MD_BASE_URL", XMD_BASE)
    monkeypatch.setenv("CN_ALERT_WEBHOOK_URL", HOOK_URL)
    monkeypatch.setattr(cndata, "CN_DATA_BASE", CN_BASE)
    monkeypatch.setattr(cndata, "CN_MAX_SHARDS", 8)
    monkeypatch.setattr(cndata, "CN_PROBE_MAX_ATTEMPTS", 1)
    files, posts, truth, _ = world_files(seed=1, campaign=True)
    FakeNet(files, posts).install(monkeypatch)
    llm = FakeLLM()
    monkeypatch.setattr(activities.workflows_mistralai, "get_mistral_client", lambda: llm)
    bucket = FakeBucket()
    bucket.install(monkeypatch)
    vms = InProcessVMs(str(tmp_path / "vms"))
    monkeypatch.setattr(compute, "MistralCloudProvider", lambda: vms)
    monkeypatch.setattr(compute, "bundle", _bundle)

    acts = ACTIVITIES + [activities.cn_remote_build_index]

    async def flow(client):
        ingest = await _exec(client, "cn-index-ingest", {})
        again = await _exec(client, "cn-index-ingest", {})
        mapper = await _exec(client, "cn-astroturf-mapper", {"target_handles": ["@target0"], "null_permutations": 20})
        claim = await _exec(client, "cn-claim-check", {"group_handles": ["target0"], "control_sets": 2,
                                                       "batch_null_draws": 5, "write_summary": False})
        return ingest, again, mapper, claim

    import test_workflows_e2e

    monkeypatch.setattr(test_workflows_e2e, "ACTIVITIES", acts)
    ingest, again, mapper, claim = asyncio.run(_run(flow))

    assert ingest["source"] == "built-remote"
    assert ingest["manifest"]["rows"]["ratings"] > 0
    assert ingest["manifest"]["global_clusters"]["clusters"] >= 1
    assert again["source"] == "blob", "a fresh snapshot in the bucket is not rebuilt"
    key = ingest["snapshot_key"]
    assert json.loads(bucket.blobs["cn-index/latest.json"])["snapshot_key"] == key
    assert f"cn-index/snapshots/{key}/manifest.json" in bucket.blobs

    assert [m.state["name"].split("-")[1] for m in vms.machines][:2] == ["build", "analyze"]
    assert len(vms.machines) == 3 and json.loads(vms.machines[2].files[compute.JOB_FILE])["job"] == "claim_check"
    assert all(m.deleted for m in vms.machines)
    os.environ["CN_INDEX_DIR"] = str(worker_dir)
    assert idx.ready_snapshots() == [], "the managed worker never holds the index"

    assert mapper["index"]["source"] == "blob"
    ph = mapper["findings"]["per_handle"]["target0"]
    assert ph["score"]["calibrated"] is True
    assert ph["severity"] in ("medium", "high", "critical")
    assert mapper["full_findings"]["local_path"] is None and mapper["full_findings"]["blob"]
    full = store.load_findings(mapper["full_findings"])
    assert "clusters" in full["per_handle"]["target0"]
    assert "Community Notes coordination map" in mapper["report_markdown"]
    assert any(k.startswith("cn-index/runs/adhoc/") for k in bucket.blobs), "run history is committed to the bucket"
    assert claim["index"]["source"] == "blob"
    assert claim["findings"]["coverage"]["target0"]["notes"] > 0
    assert claim["summary"]["source"] == "generated from the verdict table"
    analyze_job = json.loads(vms.machines[1].files[compute.JOB_FILE])
    assert analyze_job["args"]["targets"][0]["tweet_ids"], "the resolved post IDs travel to the VM"


def test_heartbeats_continue_while_the_vm_starts():
    class SlowStart(FakeProvider):
        async def create(self, name):
            await asyncio.sleep(0.2)
            return await super().create(name)

    provider = SlowStart()
    beats = []
    asyncio.run(compute.run_job("analyze", {}, beats.append, provider=provider, files=_bundle, poll_seconds=0.02))
    assert sum(1 for b in beats if b["compute"].get("starting")) >= 3
    assert provider.machines[0].deleted
