"""PizzINT dedicated worker boundary: retain status, schema and transport semantics."""

import sys
from contextlib import nullcontext
from datetime import UTC, datetime
from types import ModuleType

import pytest

from autoaxe.application import pizzint_poll
from autoaxe.application.collection import FetchError
from autoaxe.entrypoints import pizzint_cli


class ProviderHTTPError(RuntimeError):
    def __init__(self, status: int, retry_header: str | None = None):
        self.status = status
        self.retry_header = retry_header


class SourceBlocked(RuntimeError):
    pass


def install_transport(monkeypatch, fetch):
    # Backend base image intentionally has no Scrapling. The dedicated
    # browser build installs the locked scraper runtime in a separate overlay.
    provider = ModuleType("autoaxe_scraper.transport")
    provider.ProviderHTTPError = ProviderHTTPError
    provider.SourceBlocked = SourceBlocked
    provider.fetch_pizzint_doughcon = fetch
    monkeypatch.setitem(sys.modules, provider.__name__, provider)


def test_pizzint_returns_only_validated_candidate(monkeypatch):
    candidate = {
        "series_id": "PENTAGON_PIZZA_PIZZINT",
        "value": "5",
        "source_event_at": "2026-12-04T05:37:17+00:00",
        "quality": "manual_review_required",
        "automated_trading_allowed": False,
    }
    attempts = []

    def fetch(*, permit):
        attempts.append("fetch")
        permit()
        return candidate

    install_transport(monkeypatch, fetch)
    assert pizzint_cli.fetch_doughcon(lambda: attempts.append("permit")) == candidate
    assert attempts == ["fetch", "permit"]


@pytest.mark.parametrize("status", [401, 403, 418, 429, 503])
def test_pizzint_preserves_http_status_without_retry(monkeypatch, status):
    calls = []

    def fetch(*, permit):
        calls.append(1)
        raise ProviderHTTPError(status, "900")

    install_transport(monkeypatch, fetch)
    with pytest.raises(FetchError) as caught:
        pizzint_cli.fetch_doughcon(lambda: None)
    assert (caught.value.status, caught.value.retry_header) == (status, "900")
    assert len(calls) == 1


def test_pizzint_invalid_payload_never_enters_storage(monkeypatch):
    def fetch(*, permit):
        raise SourceBlocked("invalid response")

    install_transport(monkeypatch, fetch)
    with pytest.raises(ValueError, match="response rejected"):
        pizzint_cli.fetch_doughcon(lambda: None)


def test_pizzint_transport_error_remains_retryable_at_scheduler(monkeypatch):
    def fetch(*, permit):
        raise OSError("connection failed")

    install_transport(monkeypatch, fetch)
    with pytest.raises(OSError, match="connection failed"):
        pizzint_cli.fetch_doughcon(lambda: None)


def test_pizzint_http_418_opens_persistent_circuit(monkeypatch):
    calls = []

    class FakeConnection:
        def transaction(self):
            return nullcontext()

        def execute(self, sql, params=None):
            calls.append((sql, params))

    monkeypatch.setattr(pizzint_poll, "_permit", lambda conn, version, reserved_at: None)
    monkeypatch.setattr(pizzint_poll, "_clock", lambda conn: datetime.now(UTC))
    monkeypatch.setattr(pizzint_poll, "record_health", lambda *args: None)
    result = pizzint_poll._failure(FakeConnection(), 7, datetime.now(UTC), FetchError(418))
    assert result == "http_error"
    circuit = [params for sql, params in calls if "INSERT INTO ops.poll_circuits" in sql]
    assert circuit == [(7, True, None, "http_418")]
