"""Unit tests for handle resolution and the Grok login helpers."""
import asyncio
import os

import pytest

from worker.cn.grok_login import parse_device_login_output as _parse_device_login_output
from worker.cn import sources as sources_mod
from worker.cn.models import AstroturfMapperInput
from worker.cn.sources import (
    _extract_status_ids,
    _parse_user_id,
    _post_cap,
    _resolve_handle_grok_cli,
    _resolve_handle_xmd,
)


def test_extract_status_ids_parses_dedupes_and_filters_by_handle():
    text = (
        "https://x.com/HasanTheHun/status/123 some text\n"
        "https://x.com/someoneelse/status/999\n"
        "https://x.com/hasanthehun/status/123\n"
        "https://twitter.com/hasanthehun/statuses/456\n"
    )
    assert _extract_status_ids(text, "hasanthehun") == ["123", "456"]


def test_extract_status_ids_without_handle_keeps_all_authors():
    text = "https://x.com/a/status/1 https://x.com/b/status/2"
    assert _extract_status_ids(text) == ["1", "2"]


def test_extract_status_ids_empty_when_no_urls():
    assert _extract_status_ids("NONE") == []
    assert _extract_status_ids("") == []


def test_grok_cli_missing_binary_degrades_to_warning():
    os.environ["GROK_BIN"] = "/nonexistent/grok-xyz"
    try:
        entry = asyncio.run(
            _resolve_handle_grok_cli("hasanthehun", "2026-08-18", "2026-11-17", AstroturfMapperInput(target_handles=["hasanthehun"]))
        )
    finally:
        del os.environ["GROK_BIN"]
    assert entry["source"] == "grok_cli"
    assert entry["tweet_ids"] == []
    assert "not found" in entry["warning"]


def test_parse_device_login_output_url_with_embedded_code():
    text = 'To sign in, visit https://accounts.x.ai/oauth2/device?user_code=ABCD-1234 and enter code ABCD-1234\npolling...'
    out = _parse_device_login_output(text)
    assert out["verification_url"] == "https://accounts.x.ai/oauth2/device?user_code=ABCD-1234"
    assert out["user_code"] == "ABCD-1234"


def test_parse_device_login_output_bare_code():
    out = _parse_device_login_output("Open https://x.ai/device and enter code WXYZ-9876 to continue")
    assert out["verification_url"] == "https://x.ai/device"
    assert out["user_code"] == "WXYZ-9876"


def test_parse_device_login_output_empty():
    assert _parse_device_login_output("") == {}
    assert _parse_device_login_output("login failed") == {}


def test_handle_source_defaults_to_xmd():
    assert AstroturfMapperInput(target_handles=["x"]).handle_source == "xmd"


def test_history_scope_defaults_to_full_and_caps():
    p = AstroturfMapperInput(target_handles=["x"])
    assert p.history_scope == "full"
    assert _post_cap(p) == p.max_history_posts
    p2 = AstroturfMapperInput(target_handles=["x"], history_scope="recent")
    assert _post_cap(p2) == p2.max_tweets_per_handle


def test_parse_user_id():
    assert _parse_user_id("USER_ID: 326756275\nhttps://x.com/a/status/1") == "326756275"
    assert _parse_user_id('{"userId": "1667249535519805451", "handle": "MistralAI"}') == "1667249535519805451"
    assert _parse_user_id("no id here") is None
    assert _parse_user_id("") is None


def test_workflow_init_initializes_interactive_wait_state():
    from worker.workflows.cn_astroturf_mapper import CnAstroturfMapper

    w = CnAstroturfMapper()
    assert w._pending_inputs == {}
    assert w._pending_wait_count == 0


class _FakeResp:
    def __init__(self, status_code, payload=None, headers=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []

    async def get(self, url, params=None):
        self.requests.append((url, params))
        return self._responses.pop(0)


def _xmd_input():
    return AstroturfMapperInput(target_handles=["hasanthehun"], handle_source="xmd")


def test_xmd_401_degrades_to_actionable_warning_not_raise():
    client = _FakeClient([_FakeResp(401)])
    entry = asyncio.run(_resolve_handle_xmd(client, "hasanthehun", "2026-08-19", _xmd_input()))
    assert entry["source"] == "xmd"
    assert entry["tweet_ids"] == []
    assert "401" in entry["warning"] and "X_MD_API_KEY" in entry["warning"]


def test_xmd_5xx_and_other_4xx_degrade_to_warning(monkeypatch):
    monkeypatch.setenv("CN_XMD_RETRY_ATTEMPTS", "1")
    for status in (500, 503, 400, 403, 404):
        entry = asyncio.run(_resolve_handle_xmd(_FakeClient([_FakeResp(status)]), "hasanthehun", "2026-08-19", _xmd_input()))
        assert entry["tweet_ids"] == []
        assert str(status) in entry["warning"] or status in (403, 404)


def _no_sleep(monkeypatch):
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(sources_mod.asyncio, "sleep", fake_sleep)
    return waits


def test_xmd_503_is_retried_honouring_retry_after_then_succeeds(monkeypatch):
    waits = _no_sleep(monkeypatch)
    ok = _FakeResp(200, {"posts": [{"id": "7"}], "meta": {"truncated": False}})
    client = _FakeClient([_FakeResp(503, headers={"Retry-After": "12"}), _FakeResp(502), ok])
    entry = asyncio.run(_resolve_handle_xmd(client, "hasanthehun", "2026-08-19", _xmd_input()))
    assert entry["tweet_ids"] == ["7"]
    assert "warning" not in entry
    assert waits == [12.0, 10.0]
    assert len(client.requests) == 3


def test_xmd_503_gives_up_after_the_configured_attempts(monkeypatch):
    monkeypatch.setenv("CN_XMD_RETRY_ATTEMPTS", "3")
    monkeypatch.setenv("CN_XMD_RETRY_MAX_SECONDS", "30")
    waits = _no_sleep(monkeypatch)
    client = _FakeClient([_FakeResp(503, headers={"Retry-After": "600"})] * 3)
    entry = asyncio.run(_resolve_handle_xmd(client, "hasanthehun", "2026-08-19", _xmd_input()))
    assert entry["tweet_ids"] == []
    assert "503" in entry["warning"]
    assert waits == [30.0, 30.0]
    assert len(client.requests) == 3


def test_xmd_error_body_with_http_200_is_a_warning_not_zero_posts():
    client = _FakeClient([_FakeResp(200, {"error": {"code": "import_busy", "message": "try later"}})])
    entry = asyncio.run(_resolve_handle_xmd(client, "hasanthehun", "2026-08-19", _xmd_input()))
    assert entry["tweet_ids"] == []
    assert "HTTP 200" in entry["warning"] and "import_busy" in entry["warning"]
    assert entry["complete_walk"] is False


def test_xmd_5xx_warning_includes_error_body_snippet(monkeypatch):
    monkeypatch.setenv("CN_XMD_RETRY_ATTEMPTS", "1")
    resp = _FakeResp(502, text='{\n  "title": "Bad gateway",\n  "detail": "upstream X fetch timed out"\n}')
    entry = asyncio.run(_resolve_handle_xmd(_FakeClient([resp]), "hasanthehun", "2026-08-19", _xmd_input()))
    assert "502" in entry["warning"]
    assert "upstream X fetch timed out" in entry["warning"]


def test_xmd_429_still_raises_runtime_error():
    with pytest.raises(RuntimeError, match="rate limited"):
        asyncio.run(_resolve_handle_xmd(_FakeClient([_FakeResp(429, headers={"Retry-After": "60"})]), "hasanthehun", "2026-08-19", _xmd_input()))


def test_xmd_200_collects_deduped_ids_and_walks_pages():
    page1 = _FakeResp(200, {"posts": [{"id": "1"}, {"id": "2"}], "profile": {"id": "42"},
                            "meta": {"truncated": True, "next_until": "2026-01-01"}})
    page2 = _FakeResp(200, {"posts": [{"id": "2"}, {"id": "3"}], "meta": {"truncated": False}})
    client = _FakeClient([page1, page2])
    entry = asyncio.run(_resolve_handle_xmd(client, "hasanthehun", "2026-08-19", _xmd_input()))
    assert entry["tweet_ids"] == ["1", "2", "3"]
    assert entry["user_id"] == "42"
    assert len(client.requests) == 2
    assert client.requests[1][1]["until"] == "2026-01-01"


SNOWFLAKE_2024 = str(((1_717_000_000_000 - 1288834974657) << 22) | 12345)
SNOWFLAKE_2019 = str(((1_560_000_000_000 - 1288834974657) << 22) | 7)


def test_snowflake_decodes_creation_time():
    from worker.cn.sources import snowflake_ms

    assert abs(snowflake_ms(SNOWFLAKE_2024) - 1_717_000_000_000) < 1000
    assert snowflake_ms("12345") is None
    assert snowflake_ms("abc") is None


def test_validate_ids_rejects_out_of_window_and_non_numeric():
    from worker.cn.sources import validate_ids

    kept, rejected = validate_ids([SNOWFLAKE_2024, SNOWFLAKE_2019, "notanid"], "2024-01-01", "2025-01-01")
    assert kept == [SNOWFLAKE_2024]
    assert set(rejected) == {SNOWFLAKE_2019, "notanid"}


def test_full_history_window_starts_at_x_launch():
    from worker.cn.sources import window

    since, _ = window(AstroturfMapperInput(target_handles=["x"], history_scope="full"))
    assert since == "2006-03-21"
    since, _ = window(AstroturfMapperInput(target_handles=["x"], history_scope="recent", lookback_days=30))
    assert since != "2006-03-21"


def test_grok_ids_outside_window_are_rejected_and_flagged(monkeypatch):
    from worker.cn import sources

    async def fake_grok(handle, since, until, p):
        return {"handle": handle, "user_id": None, "tweet_ids": [SNOWFLAKE_2024, SNOWFLAKE_2019],
                "tweets_scanned": 2, "source": "grok_x_search"}

    monkeypatch.setattr(sources, "_resolve_handle_grok_x_search", fake_grok)
    p = AstroturfMapperInput(target_handles=["a"], handle_source="grok_x_search", history_scope="recent", lookback_days=10000)
    entry = asyncio.run(sources._resolve_one(None, "a", "2024-01-01", "2025-01-01", p))
    assert entry["tweet_ids"] == [SNOWFLAKE_2024]
    assert entry["ids_rejected"] == 1
    assert "rejected" in entry["warning"]


def test_resolution_cache_reuses_ids_and_fetches_only_new_posts(tmp_path, monkeypatch):
    import httpx
    from worker.cn import sources

    calls = []

    def handler(request):
        calls.append(dict(request.url.params))
        since = request.url.params.get("since")
        ids = [SNOWFLAKE_2019, SNOWFLAKE_2024] if since < "2020-01-01" else [SNOWFLAKE_2024]
        return httpx.Response(200, json={"posts": [{"id": i} for i in ids], "meta": {"truncated": False}})

    original = httpx.AsyncClient

    class Client(original):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    p = AstroturfMapperInput(target_handles=["@Handle"], handle_source="xmd", history_scope="full")
    first = asyncio.run(sources.resolve_all(p, cache_root=str(tmp_path)))
    second = asyncio.run(sources.resolve_all(p, cache_root=str(tmp_path)))
    assert set(first[0]["tweet_ids"]) == {SNOWFLAKE_2019, SNOWFLAKE_2024}
    assert set(second[0]["tweet_ids"]) == {SNOWFLAKE_2019, SNOWFLAKE_2024}
    assert calls[0]["since"] == "2006-03-21"
    assert calls[1]["since"] > "2024-01-01"
    assert second[0]["cache"]["reused_ids"] == 2


def test_public_grok_auth_strips_code_from_key_and_url():
    from worker.cn.grok_login import public_grok_auth

    out = public_grok_auth({"status": "pending", "user_code": "ABCD-EFGH",
                            "verification_url": "https://accounts.x.ai/device?user_code=ABCD-EFGH&x=1"})
    assert "user_code" not in out
    assert out["verification_url"] == "https://accounts.x.ai/device?x=1"


def test_partial_xmd_walk_is_never_cached_as_complete(tmp_path, monkeypatch):
    import httpx
    from worker.cn import sources

    def handler(request):
        if request.url.params.get("until"):
            return httpx.Response(503, text="upstream down")
        return httpx.Response(200, json={"posts": [{"id": SNOWFLAKE_2024}],
                                         "meta": {"truncated": True, "next_until": "2024-01-01"}})

    original = httpx.AsyncClient

    class Client(original):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    p = AstroturfMapperInput(target_handles=["h"], handle_source="xmd", history_scope="full")
    out = asyncio.run(sources.resolve_all(p, cache_root=str(tmp_path)))
    assert out[0]["tweet_ids"] == [SNOWFLAKE_2024]
    assert "partial: 1 posts" in out[0]["warning"]
    assert "complete_walk" not in out[0]
    cache = sources.load_cache("h", False, str(tmp_path))
    assert cache is None or cache["complete"] is False
