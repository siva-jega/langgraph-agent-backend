"""TokenService must never write connector credentials to the logs."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, AsyncIterator

import pytest

from common.modules.token import repository
from common.modules.token.service import TokenService

SECRETS = {
    "access_token": "secret-access-token",
    "refresh_token": "secret-refresh-token",
    "consumer_key": "secret-consumer-key",
}
CONFIG_SECRET = "secret-config-key"
EXPIRED_MS = 1_000


class _FakeRedis:
    """In-memory cache that stores JSON text, like the real client."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get_json(self, key: str) -> Any:
        return json.loads(self.store[key]) if key in self.store else None

    async def set_json(self, key: str, value: Any, ex: int | None = None) -> bool:
        self.store[key] = json.dumps(value)
        return True

    async def delete(self, key: str) -> bool:
        return self.store.pop(key, None) is not None


class _FakeApi:
    """NestJS client whose refresh endpoint always returns the given body."""

    def __init__(self, body: Any) -> None:
        self.body = body

    async def post_json(self, url: str, data: dict[str, Any]) -> Any:
        return self.body


def _use_db_row(monkeypatch: pytest.MonkeyPatch, row: dict[str, Any] | None) -> None:
    """Make every ``Apps`` lookup return this row."""

    async def fetchrow(*_args: Any) -> dict[str, Any] | None:
        return row

    @asynccontextmanager
    async def acquire() -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(fetchrow=fetchrow)

    monkeypatch.setattr(repository, "get_pg", lambda: SimpleNamespace(acquire=acquire))


def _app_row(**credentials: Any) -> dict[str, Any]:
    """An ``Apps`` row with its JSON columns as text, the way asyncpg returns them."""
    return {
        "id": "app-1",
        "slug": "shopify",
        "credentials": json.dumps({**SECRETS, **credentials}),
        "config": json.dumps({"auth_key": CONFIG_SECRET}),
    }


def _service(api: _FakeApi | None = None) -> TokenService:
    settings = SimpleNamespace(ENCRYPTION_KEY="test-key", NESTJS_URL="http://nestjs-test")
    return TokenService(settings, _FakeRedis(), api)


def _assert_no_secrets(caplog: pytest.LogCaptureFixture) -> None:
    assert caplog.records, "expected the lookup to be logged"
    for secret in (*SECRETS.values(), CONFIG_SECRET):
        assert secret not in caplog.text


@pytest.mark.parametrize("connector_id", ["app-1", ""], ids=["by-id", "by-slug"])
async def test_loading_credentials_does_not_log_them(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, connector_id: str
) -> None:
    _use_db_row(monkeypatch, _app_row())
    service = _service()

    with caplog.at_level(logging.DEBUG):
        from_db = await service.get_user_data("user-1", "shopify", connector_id, needs_refresh=False)
        from_cache = await service.get_user_data("user-1", "shopify", connector_id, needs_refresh=False)

    assert from_db.token == from_cache.token == SECRETS["access_token"]
    _assert_no_secrets(caplog)
    assert "Credentials for user-1/shopify in cache/DB: found" in caplog.text


@pytest.mark.parametrize("wrapped", [False, True], ids=["flat", "result-envelope"])
async def test_unexpected_refresh_response_logs_field_names_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, wrapped: bool
) -> None:
    _use_db_row(monkeypatch, _app_row(expiry_date=EXPIRED_MS))
    body = {"refresh_token": SECRETS["refresh_token"], "id_token": "secret-id-token"}
    service = _service(_FakeApi({"result": body} if wrapped else body))

    with caplog.at_level(logging.DEBUG):
        response = await service.get_user_data("user-1", "shopify", "app-1")

    assert response.token == SECRETS["access_token"]
    assert response.is_refreshed is False
    _assert_no_secrets(caplog)
    assert "secret-id-token" not in caplog.text
    assert "no token in fields ['id_token', 'refresh_token']" in caplog.text


async def test_missing_credentials_are_logged_as_not_found(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _use_db_row(monkeypatch, None)

    with caplog.at_level(logging.INFO):
        response = await _service().get_user_data("user-1", "shopify", "app-1")

    assert response.token == ""
    assert "Credentials for user-1/shopify in cache/DB: not found" in caplog.text
