"""End-to-end: the real workflows on a local Temporal dev server, against a fake Community Notes
snapshot server, a fake x.md API, a fake webhook and a fake LLM."""
import asyncio
import json
import os
import re
import uuid

import pytest

from worker.cn import cndata, packing, store
from worker.cn.models import CampaignAssessment, ClaimSummary
from worker.workflows import activities
from worker.workflows.cn_astroturf_mapper import CnAstroturfMapper, CnAstroturfWatch, CnClaimCheck, CnIndexIngest

from fakes import CN_BASE, HOOK_URL, XMD_BASE, FakeNet, world_files

temporal_testing = pytest.importorskip("temporalio.testing")


class _Msg:
    def __init__(self, parsed):
        self.parsed = parsed


class _Choice:
    def __init__(self, parsed):
        self.message = _Msg(parsed)


class _Resp:
    def __init__(self, parsed):
        self.choices = [_Choice(parsed)]


class FakeLLM:
    def __init__(self):
        self.calls = 0
        self.chat = self

    async def parse_async(self, model, temperature, response_format, messages):
        self.calls += 1
        if response_format is ClaimSummary:
            rows = json.loads(messages[0]["content"].split("Checks:\n", 1)[1])
            return _Resp(ClaimSummary(verdicts=[{"check_id": r["check_id"], "verdict": r["verdict"]} for r in rows],
                                      summary="synthetic claim summary"))
        parsed = CampaignAssessment(
            overall_summary="synthetic",
            per_handle=[{
                "handle": "target0", "targeted": True, "summary": "s",
                "evidence": [
                    {"claim": "handle-level calibrated result", "finding_ids": ["H-target0"]},
                    {"claim": "invented", "finding_ids": ["Z-does-not-exist"]},
                ],
                "recommended_actions": ["monitor"],
            }],
            methodology_caveats=["synthetic data"],
        )
        return _Resp(parsed)


@pytest.fixture
def env_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("CN_INDEX_DIR", str(tmp_path / "index"))
    monkeypatch.setenv("CN_BUCKETS", "4")
    monkeypatch.setenv("CN_GLOBAL_MIN_RATINGS", "3")
    monkeypatch.setenv("CN_GLOBAL_WINDOW_DAYS", "100000")
    monkeypatch.setenv("X_MD_BASE_URL", XMD_BASE)
    monkeypatch.setenv("CN_ALERT_WEBHOOK_URL", HOOK_URL)
    monkeypatch.setattr(cndata, "CN_DATA_BASE", CN_BASE)
    monkeypatch.setattr(cndata, "CN_MAX_SHARDS", 8)
    monkeypatch.setattr(cndata, "CN_PROBE_MAX_ATTEMPTS", 1)
    files, posts, truth, _ = world_files(seed=1, campaign=True)
    net = FakeNet(files, posts)
    net.install(monkeypatch)
    llm = FakeLLM()
    monkeypatch.setattr(activities.workflows_mistralai, "get_mistral_client", lambda: llm)
    return net, llm, truth


ACTIVITIES = [
    activities.grok_device_login_start, activities.grok_device_login_wait, activities.cn_index_status,
    activities.cn_ingest_table, activities.cn_finalize_index, activities.cn_build_global_clusters,
    activities.cn_mirror_index, activities.cn_resolve_targets, activities.cn_analyze,
    activities.cn_llm_assessment, activities.cn_send_alert, activities.cn_commit_history,
    activities.cn_watch_alerts, activities.cn_commit_watch, activities.cn_render_report,
    activities.cn_claim_check, activities.cn_claim_report,
]


async def _run(fn):
    from mistralai.workflows.testing import create_test_worker

    from temporalio.common import SearchAttributeKey

    env = await temporal_testing.WorkflowEnvironment.start_local(
        search_attributes=[SearchAttributeKey.for_keyword("OtelTraceId"), SearchAttributeKey.for_keyword("TemporalScheduledById")])
    try:
        async with create_test_worker(env, [CnAstroturfMapper, CnIndexIngest, CnAstroturfWatch, CnClaimCheck], ACTIVITIES, task_queue="default"):
            return await fn(env.client)
    finally:
        await env.shutdown()


async def _exec(client, name, payload):
    out = await client.execute_workflow(name, payload, id=f"{name}-{uuid.uuid4().hex[:8]}", task_queue="default")
    return out.get("result", out) if isinstance(out, dict) else out


def test_ingest_then_mapper_then_watch_end_to_end(env_setup):
    net, llm, truth = env_setup

    async def flow(client):
        watch_input = {"watchlist": ["target0"], "params": {"null_permutations": 20}, "alert_min_severity": "medium"}
        ingest = await _exec(client, "cn-index-ingest", {})
        os.environ.pop("CN_ALERT_WEBHOOK_URL")
        undelivered = await _exec(client, "cn-astroturf-watch", watch_input)
        os.environ["CN_ALERT_WEBHOOK_URL"] = HOOK_URL
        mapper = await _exec(client, "cn-astroturf-mapper", {"target_handles": ["@target0"], "null_permutations": 20})
        watch = await _exec(client, "cn-astroturf-watch", watch_input)
        rewatch = await _exec(client, "cn-astroturf-watch", watch_input)
        return ingest, mapper, undelivered, watch, rewatch

    ingest, mapper, undelivered, watch, rewatch = asyncio.run(_run(flow))

    assert ingest["source"] == "built"
    assert ingest["manifest"]["rows"]["ratings"] > 0
    assert ingest["manifest"]["global_clusters"]["clusters"] >= 1

    assert mapper["index"]["source"] == "local"
    ph = mapper["findings"]["per_handle"]["target0"]
    assert ph["score"]["calibrated"] is True
    assert ph["score"]["controls_used"] >= 10
    assert ph["severity"] in ("medium", "high", "critical")
    sync = mapper["findings"]["vectors"]["synchronized_corating"]["clusters"]
    assert any(len(set(c["member_participant_ids"]) & truth["campaign_ids"]) >= 10 for c in sync)
    glob = mapper["findings"]["vectors"]["global_clusters"]
    assert glob["summary"]["global_clusters_touching_targets"] >= 1
    assessment = mapper["llm_assessment"]
    assert assessment["citation_check"]["dropped"] >= 1
    assert all(e["finding_ids"] != ["Z-does-not-exist"] for e in assessment["per_handle"][0]["evidence"])
    assert assessment["per_handle"][0]["severity"] == ph["severity"]
    assert "Community Notes coordination map" in mapper["report_markdown"]
    assert "tweet_ids" not in mapper["targets"][0]

    full = store.load_findings(mapper["full_findings"])
    assert mapper["full_findings"]["sha256"] == packing.digest(full)
    assert set(full["per_handle"]["target0"]["note_ids"]) >= set(mapper["findings"]["per_handle"]["target0"]["note_ids"])
    assert "clusters" in full["per_handle"]["target0"] and "clusters" not in mapper["findings"]["per_handle"]["target0"]

    assert undelivered["alert"]["sent"] is False and len(undelivered["alert"]["alerts"]) == 1
    assert undelivered["alert"]["delivered"] == []
    assert any("not delivered" in w for w in undelivered["warnings"])
    assert undelivered["changes_since_last_run"]["target0"]["first_run"] is True
    assert watch["changes_since_last_run"]["target0"]["first_run"] is False, "the undelivered run still moved the baseline"
    assert watch["alert"]["sent"] is True, "the undelivered alert fires again"
    assert watch["alert"]["delivered"] == ["target0"]
    assert "first alert" in watch["alert"]["alerts"][0]["reasons"]
    assert len(net.alerts) == 1 and "@target0" in net.alerts[0]["text"]
    assert mapper["changes_since_last_run"]["target0"]["first_run"] is True, "ad-hoc runs keep their own history"
    assert rewatch["changes_since_last_run"]["target0"]["new_clusters"] == []
    assert rewatch["alert"]["sent"] is False and rewatch["alert"]["alerts"] == []
    assert len(net.alerts) == 1
    ratings_gets = [u for m, u in net.requests if m == "GET" and "noteRatings" in u]
    assert len(ratings_gets) == 2, "the ratings shards are downloaded once, by the ingest run only"
    assert os.path.isdir(os.path.join(os.environ["CN_INDEX_DIR"], "artifacts"))


@pytest.fixture
def claim_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CN_INDEX_DIR", str(tmp_path / "index"))
    monkeypatch.setenv("CN_BUCKETS", "4")
    monkeypatch.setenv("CN_GLOBAL_CLUSTERS", "false")
    monkeypatch.setenv("X_MD_BASE_URL", XMD_BASE)
    monkeypatch.setattr(cndata, "CN_DATA_BASE", CN_BASE)
    monkeypatch.setattr(cndata, "CN_MAX_SHARDS", 8)
    monkeypatch.setattr(cndata, "CN_PROBE_MAX_ATTEMPTS", 1)
    files, posts, truth, _ = world_files(seed=2, campaign=False, targets=4)
    net = FakeNet(files, posts)
    net.install(monkeypatch)
    llm = FakeLLM()
    monkeypatch.setattr(activities.workflows_mistralai, "get_mistral_client", lambda: llm)
    return net, llm


def test_claim_check_end_to_end(claim_env):
    net, llm = claim_env
    payload = {
        "group_handles": ["@target0", "target1", "target2"],
        "test_handles": ["target3", "nobody"],
        "claim_text": "A bloc of about 500 accounts brigades notes on these accounts.",
        "claim": {"group_size": 500, "present_on": {"target0": 480}},
        "batch_null_draws": 20,
        "control_sets": 3,
    }

    async def flow(client):
        await _exec(client, "cn-index-ingest", {"global_clusters": False})
        return await _exec(client, "cn-claim-check", payload)

    res = asyncio.run(_run(flow))

    assert res["workflow"] == "cn-claim-check"
    ids = [r["check_id"] for r in res["verdicts"]]
    assert ids == ["C1", "C2", "C3", "C4", "C5:target0", "C6", "C7", "C8"]
    assert all(r["verdict"] in ("consistent", "not consistent", "not tested") for r in res["verdicts"])
    assert res["summary"]["text"] == "synthetic claim summary"
    f = res["findings"]
    assert f["group_handles"] == ["target0", "target1", "target2"]
    assert f["coverage"]["target3"]["notes"] > 0 and f["coverage"]["nobody"]["notes"] == 0
    assert "anti_leave_one_out" in f["per_account"]["target0"]
    assert f["authenticity"]["anti"]["size"] == f["groups"]["anti"]["size"]
    assert f["authenticity"]["other_raters"]["start"]["members_with_ratings"] > 0
    assert any("@nobody" in w for w in res["warnings"])
    assert "# Community Notes claim check" in res["report_markdown"]
    assert not re.search(r"[0-9A-F]{32,}", json.dumps(res)), "no participant ID may reach the result"
