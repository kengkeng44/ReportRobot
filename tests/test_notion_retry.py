"""Notion 限流（429）自動等一下重試；其他錯誤照舊丟出。"""
import httpx
import pytest
from notion_client.errors import APIResponseError

import notion_db


def _err(status, retry_after=None):
    headers = {"retry-after": retry_after} if retry_after else {}
    resp = httpx.Response(status, headers=headers, text="{}")
    code = "rate_limited" if status == 429 else "validation_error"
    return APIResponseError(resp, "x", code)


@pytest.fixture
def client(monkeypatch):
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    c = notion_db._make_client(auth="x")
    c.waits = waits
    return c


def _feed(monkeypatch, outcomes):
    calls = []

    def fake(self, *a, **k):
        calls.append(1)
        o = outcomes[len(calls) - 1]
        if isinstance(o, Exception):
            raise o
        return o

    from notion_client import Client
    monkeypatch.setattr(Client, "request", fake)
    return calls


def test_429_then_ok(client, monkeypatch):
    calls = _feed(monkeypatch, [_err(429, "3"), _err(429), "ok"])
    assert client.request("pages", "GET") == "ok"
    assert len(calls) == 3
    assert client.waits == [3.0, 2]          # 照 Retry-After；沒給就 2**attempt


def test_gives_up_after_retries(client, monkeypatch):
    calls = _feed(monkeypatch, [_err(429)] * 10)
    with pytest.raises(APIResponseError):
        client.request("pages", "GET")
    assert len(calls) == notion_db._RATE_RETRIES + 1


def test_other_errors_not_retried(client, monkeypatch):
    calls = _feed(monkeypatch, [_err(400), "ok"])
    with pytest.raises(APIResponseError):
        client.request("pages", "POST")
    assert len(calls) == 1


def test_wait_capped(client, monkeypatch):
    _feed(monkeypatch, [_err(429, "120"), "ok"])
    client.request("pages", "GET")
    assert client.waits == [notion_db._RATE_WAIT_CAP]
