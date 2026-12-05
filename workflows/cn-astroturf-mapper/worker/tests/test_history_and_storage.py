"""Full-fidelity findings storage, run history with compare-and-swap, and watch alert delivery."""
import asyncio
import copy

import httpx
import pytest

from worker.cn import history, packing, report, store
from worker.cn.analysis import analyze
from worker.cn.evaluation import CampaignSpec, eval_params, synth_world


@pytest.fixture(scope="module")
def findings():
    bundle, _ = synth_world(4, None, CampaignSpec())
    return analyze(bundle, eval_params())


def test_pack_round_trips_real_findings_exactly_and_compresses(findings):
    original = packing.unpack(packing.pack(findings))
    assert packing.canonical(original) == packing.canonical(findings)
    blob = packing.pack(findings)
    assert len(blob) * 3 < len(packing.canonical(findings))


def test_pack_round_trips_edge_cases():
    pid = "A" * 64
    cluster = {"cluster_id": "C-1", "member_participant_ids": [pid, "B" * 64], "size": 2}
    value = {
        "a": pid, "ids": [pid, pid], "mixed": [pid, "x", 1], "empty": [], "lower": "a" * 64,
        "c1": cluster, "c2": copy.deepcopy(cluster), "nested": [{"inner": cluster}],
        "marker_like": {"$p": 3}, "marker_like2": {"$esc": {"$c": "k"}}, "n": None, "f": 1.5, "b": True,
    }
    assert packing.unpack(packing.pack(value)) == value


def test_save_and_load_findings_checks_the_hash(findings, tmp_path, monkeypatch):
    monkeypatch.setenv("CN_INDEX_DIR", str(tmp_path))
    ref = store.save_findings("run-1", findings)
    assert ref["blob"] is None and ref["stored_bytes"] < ref["json_bytes"]
    assert packing.canonical(store.load_findings(ref)) == packing.canonical(findings)
    with pytest.raises(ValueError, match="sha256"):
        store.load_findings({**ref, "sha256": "0" * 64})


def test_preview_is_trimmed_but_full_findings_are_not(findings, tmp_path, monkeypatch):
    monkeypatch.setenv("CN_INDEX_DIR", str(tmp_path))
    preview = report.trim_for_result(findings, 1, budget_bytes=20_000)
    full = store.load_findings(store.save_findings("run-2", findings))
    assert report.result_size(preview) <= 20_000
    members = lambda f: len(f["all_clusters"][0]["member_participant_ids"])  # noqa: E731
    assert members(full) == members(findings) > members(preview)
    assert full["per_handle"]["target0"]["note_ids"] == findings["per_handle"]["target0"]["note_ids"]


def _findings(sev, members, handle="h"):
    return {"per_handle": {handle: {"severity": sev, "coordination_score": 10.0, "notes_on_their_posts": 3,
                                    "note_ids": ["n1"], "clusters": [{"cluster_id": f"C-{members[0]}"}]}},
            "all_clusters": [{"cluster_id": f"C-{members[0]}", "member_participant_ids": members}], "vectors": {}}


def test_history_diff_retry_idempotency_and_namespaces(tmp_path):
    root = str(tmp_path)
    first = history.record(_findings("low", ["a", "b", "c"]), {"run_id": "1"}, root=root, namespace="watch")
    assert first["h"]["first_run"] is True
    meta = {"run_id": "2", "recorded_at": "2026-01-02T00:00:00"}
    summaries, first_try = history.changes(_findings("high", ["x", "y", "z"]), meta, root=root, namespace="watch")
    assert first_try["h"]["new_clusters"] == ["C-x"] and first_try["h"]["severity_increased"] is True
    assert history.commit(summaries, root=root, namespace="watch") == 1
    _, retry = history.changes(_findings("high", ["x", "y", "z"]), meta, root=root, namespace="watch")
    assert retry == first_try
    assert history.commit(summaries, root=root, namespace="watch") == 0
    assert history.load_latest("h", root, "adhoc") is None


def test_commit_refuses_to_overwrite_a_concurrent_run(tmp_path):
    root = str(tmp_path)
    history.record(_findings("low", ["a", "b", "c"]), {"run_id": "1"}, root=root, namespace="watch")
    slow, _ = history.changes(_findings("low", ["a", "b", "c"]), {"run_id": "2"}, root=root, namespace="watch")
    history.record(_findings("high", ["a", "b", "c"]), {"run_id": "3"}, root=root, namespace="watch")
    with pytest.raises(history.ConcurrentHistoryError):
        history.commit(slow, root=root, namespace="watch")
    assert history.load_latest("h", root, "watch")["run_id"] == "3"


def test_alerts_compare_with_the_last_delivered_alert(tmp_path):
    root = str(tmp_path)

    def run(run_id, sev, members, delivered: bool):
        s, _ = history.changes(_findings(sev, members), {"run_id": run_id}, root=root, namespace="watch")
        owed = history.pending_alerts(s, "medium", True, root=root)
        history.update_alert_state(s, [a["handle"] for a in owed] if delivered else [], root=root)
        history.commit(s, root=root, namespace="watch")
        return owed

    assert run("1", "high", ["a", "b", "c"], delivered=False)[0]["reasons"] == ["first alert"]
    owed = run("2", "high", ["a", "b", "c"], delivered=True)
    assert owed and owed[0]["reasons"] == ["first alert"], "an undelivered alert fires again"
    assert owed[0]["alert_id"] == "2:h"
    assert run("3", "high", ["a", "b", "c"], delivered=True) == []
    assert run("4", "critical", ["a", "b", "c"], delivered=True)[0]["reasons"] == ["severity high -> critical"]
    assert run("5", "critical", ["x", "y", "z"], delivered=True)[0]["new_clusters"] == ["C-x"]
    assert run("6", "low", ["x", "y", "z"], delivered=True) == []
    assert history.load_alert_state("h", root)["severity"] == "low", "dropping re-arms the alert"
    assert run("7", "high", ["x", "y", "z"], delivered=True)[0]["reasons"] == ["severity low -> high"]
    assert "x" not in owed[0]["line"].split("[")[0].replace("@h", "")


def _post(status: int):
    async def go():
        transport = httpx.MockTransport(lambda req: httpx.Response(status))
        original = httpx.AsyncClient

        class Client(original):
            def __init__(self, *a, **kw):
                kw["transport"] = transport
                super().__init__(*a, **kw)

        httpx.AsyncClient = Client
        try:
            return await history.send_alert(["@h: x"], url="https://hooks.test/x")
        finally:
            httpx.AsyncClient = original
    return asyncio.run(go())


def test_send_alert_raises_on_failure_so_it_is_retried():
    assert _post(200)["sent"] is True
    with pytest.raises(httpx.HTTPStatusError):
        _post(503)


def test_send_alert_without_a_webhook_keeps_alerts_pending(monkeypatch):
    monkeypatch.delenv("CN_ALERT_WEBHOOK_URL", raising=False)
    out = asyncio.run(history.send_alert(["@h: x"]))
    assert out["sent"] is False and "fire again" in out["reason"]
