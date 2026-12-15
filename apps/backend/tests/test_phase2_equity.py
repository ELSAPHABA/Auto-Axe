import asyncio
import json
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from autoaxe.adapters import equity_yahoo
from autoaxe.application import equity_worker
from autoaxe.application.collection import FetchError
from autoaxe.application.equity_worker import run_daily, run_volume, sample_stream
from autoaxe.domain.equity_calendar import CALENDAR_VERSION, scheduled_close
from autoaxe.domain.equity_samples import (
    EquitySampler,
    fundamentals_candidate,
    history_candidates,
    volume_candidate,
)
from autoaxe.domain.market import Quality
from autoaxe.infrastructure.market_store import PermissionDenied

NOW = datetime(2026, 11, 25, 18, tzinfo=UTC)


def tick(volume, *, stamp=NOW, hours="REGULAR", symbol="NVDA"):
    return {
        "id": symbol,
        "day_volume": str(volume),
        "time": str(int(stamp.timestamp() * 1000)),
        "market_hours": hours,
    }


def test_volume_source_and_receive_age_distinct_and_zero_is_not_missing():
    sampler = EquitySampler()
    assert volume_candidate(sampler.sample("NVDA", NOW)).quality == Quality.NO_DATA
    assert sampler.observe(tick(0, stamp=NOW - timedelta(seconds=10)), NOW)
    item = volume_candidate(sampler.sample("NVDA", NOW))
    assert item.value == "0" and item.quality == Quality.STALE
    assert item.metadata["source_age_sec"] == 10
    assert item.metadata["receive_age_sec"] == 0
    assert sampler.observe(tick(30), NOW)
    assert sampler.sample("NVDA", NOW).status == "fresh"
    assert sampler.sample("NVDA", NOW + timedelta(seconds=1)).status == "no_update"
    assert not sampler.observe(tick(10), NOW)
    assert not sampler.observe(tick(20, stamp=NOW + timedelta(seconds=2)), NOW)
    sampler.disconnect()
    assert sampler.sample("NVDA", NOW + timedelta(seconds=1)).status == "disconnected"


def test_same_source_timestamp_increasing_cumulative_volume_is_not_lost():
    sampler = EquitySampler()
    assert sampler.observe(tick(100), NOW)
    assert sampler.observe(tick(140), NOW + timedelta(milliseconds=100))
    assert not sampler.observe(tick(140), NOW + timedelta(milliseconds=200))
    assert not sampler.observe(tick(110), NOW + timedelta(milliseconds=300))
    assert not sampler.observe(tick(150, hours="PRE"), NOW + timedelta(milliseconds=400))
    assert not sampler.observe(
        tick(180, stamp=NOW - timedelta(seconds=1)),
        NOW + timedelta(milliseconds=500),
    )
    first = sampler.sample("NVDA", NOW + timedelta(seconds=1))
    assert first.status == "fresh" and first.day_volume == 140
    assert first.delta_since_new_event == 40
    assert sampler.observe(tick(180), NOW + timedelta(seconds=1))
    second = sampler.sample("NVDA", NOW + timedelta(seconds=1))
    assert second.status == "fresh" and second.day_volume == 180
    assert second.delta_since_new_event == 40


def test_numeric_market_hours_code_from_yfinance_protobuf_is_preserved():
    sampler = EquitySampler()
    assert sampler.observe(tick(100, hours=1), NOW)
    first = sampler.sample("NVDA", NOW)
    assert first.status == "fresh"
    assert first.market_hours == "1"
    assert sampler.observe(tick(150, hours=1), NOW + timedelta(milliseconds=50))
    next_sample = sampler.sample("NVDA", NOW + timedelta(milliseconds=100))
    assert next_sample.day_volume == 150
    assert next_sample.market_hours == "1"
    assert not sampler.observe(tick(170, hours=True), NOW + timedelta(milliseconds=150))
    assert not sampler.observe(tick(170, hours=-1), NOW + timedelta(milliseconds=200))


def test_market_hours_and_decrease_reset_survives_multiple_ticks():
    sampler = EquitySampler()
    assert sampler.observe(tick(10, hours="PRE"), NOW)
    sampler.sample("NVDA", NOW)
    assert sampler.observe(tick(20, stamp=NOW + timedelta(seconds=1)), NOW + timedelta(seconds=1))
    assert sampler.observe(tick(30, stamp=NOW + timedelta(seconds=2)), NOW + timedelta(seconds=2))
    row = sampler.sample("NVDA", NOW + timedelta(seconds=2))
    assert row.status == "session_reset" and row.delta_since_new_event is None
    assert sampler.observe(tick(1, stamp=NOW + timedelta(seconds=3)), NOW + timedelta(seconds=3))
    assert sampler.sample("NVDA", NOW + timedelta(seconds=3)).status == "session_reset"
    assert not sampler.observe({**tick(4), "day_volume": True}, NOW)
    assert not sampler.observe({**tick(4), "time": True}, NOW)


def test_reconnect_never_revives_stale_cache_before_each_symbol_updates():
    sampler = EquitySampler()
    for symbol in ("NVDA", "QLD"):
        assert sampler.observe(tick(100, symbol=symbol), NOW)
        sampler.sample(symbol, NOW)
    sampler.disconnect()
    sampler.reconnect()
    after = NOW + timedelta(seconds=1)
    assert sampler.sample("NVDA", after).status == "disconnected"
    assert sampler.observe(tick(150, stamp=after), after)
    nvda = sampler.sample("NVDA", after)
    assert nvda.status == "session_reset" and nvda.delta_since_new_event is None
    qld = sampler.sample("QLD", after)
    assert qld.status == "disconnected" and qld.day_volume == 100


def bar(day, close="100", **overrides):
    return {
        "session_at": datetime(2026, 11, day, 5, tzinfo=UTC),
        "open": "100",
        "high": "110",
        "low": "90",
        "close": close,
        "volume": "500",
        "provider_final": True,
        **overrides,
    }


def test_history_excludes_current_day_and_never_backdates_availability():
    rows = [bar(d) for d in (18, 19, 20, 23, 24)] + [bar(25, close="9999")]
    result = history_candidates("NVDA", rows, NOW)
    assert len(result) == 5
    assert result[-1].key == "2026-11-24"
    assert result[-1].source_event_at is None
    assert result[-1].available_at == NOW and result[-1].quality == Quality.UNKNOWN
    metadata = result[-1].metadata
    assert metadata["price_basis"] == "adjusted"
    assert metadata["historical_backfill_valid"] is False
    assert metadata["calendar_verified"] is True
    assert metadata["calendar_version"] == CALENDAR_VERSION
    assert metadata["provider_final"] is True
    assert metadata["features"]["SMA_5"]["value"] == "100"
    assert metadata["features"]["HIGH_5D"]["value"] == "110"
    assert metadata["features"]["LOW_5D"]["value"] == "90"
    assert metadata["features"]["SMA_200"]["value"] is None
    assert result[0].metadata["features"] == {}
    with pytest.raises(ValueError):
        history_candidates("NVDA", [bar(24), bar(24)], NOW)
    with pytest.raises(ValueError):
        history_candidates("NVDA", [bar(24, volume="NaN")], NOW)
    with pytest.raises(ValueError):
        history_candidates("NVDA", [bar(24, close="111")], NOW)


@pytest.mark.parametrize("symbol", ["NVDA", "QLD"])
def test_official_regular_session_calendar(symbol):
    assert scheduled_close(symbol, date(2025, 1, 9)) is None
    assert scheduled_close(symbol, date(2026, 11, 26)) is None
    assert scheduled_close(symbol, date(2026, 11, 28)) is None
    assert scheduled_close(symbol, date(2026, 11, 27)) == datetime(2026, 11, 27, 18, tzinfo=UTC)
    assert scheduled_close(symbol, date(2026, 7, 2)) == datetime(2026, 7, 2, 20, tzinfo=UTC)
    assert scheduled_close(symbol, date(2026, 7, 3)) is None
    assert scheduled_close(symbol, date(2024, 7, 3)) == datetime(2024, 7, 3, 17, tzinfo=UTC)
    if symbol == "NVDA":
        with pytest.raises(ValueError, match="unverified equity calendar"):
            scheduled_close(symbol, date(2027, 1, 4))
    else:
        assert scheduled_close(symbol, date(2027, 1, 4)) == datetime(2027, 1, 4, 21, tzinfo=UTC)


def test_daily_requires_finality_and_regular_close():
    close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    assert history_candidates("NVDA", [bar(27)], close - timedelta(seconds=1)) == []
    assert history_candidates("NVDA", [bar(27, provider_final=False)], close) == []
    assert history_candidates("NVDA", [bar(25, provider_final=1)], close) == []
    no_flag = bar(25)
    del no_flag["provider_final"]
    assert history_candidates("NVDA", [no_flag], close) == []
    rows = history_candidates("NVDA", [bar(25), bar(27)], close + timedelta(seconds=1))
    assert len(rows) == 2
    assert rows[-1].metadata["scheduled_close_utc"] == "2026-11-27T18:00:00Z"
    assert rows[-1].source_event_at is None
    assert rows[-1].available_at == close + timedelta(seconds=1)
    assert rows[-1].quality == Quality.UNKNOWN
    with pytest.raises(ValueError, match="invalid or duplicate daily session"):
        history_candidates("NVDA", [bar(26)], close)
    with pytest.raises(ValueError, match="unverified equity calendar"):
        history_candidates("NVDA", [], datetime(2027, 1, 4, 18, tzinfo=UTC))


def test_fundamentals_no_future_backfill_and_etf_no_company_ratio(monkeypatch):
    def unexpected():
        raise AssertionError("ETF corporate ratio must not fetch")

    monkeypatch.setattr(equity_yahoo, "_yahoo", unexpected)
    assert equity_yahoo.fetch_fundamentals("QLD", lambda: None) == {}
    fields = {"trailingPE": 22.5, "returnOnEquity": 0.35, "priceToBook": "NaN"}
    equity = fundamentals_candidate("NVDA", fields, NOW)
    assert equity.quality == Quality.UNKNOWN and equity.value is None
    assert equity.metadata["metrics"]["roe_ratio"] == "0.35"
    assert equity.metadata["metrics"]["pbr"] is None
    assert equity.metadata["historical_backfill_valid"] is False
    etf = fundamentals_candidate("QLD", fields, NOW)
    assert etf.quality == Quality.NO_DATA
    assert all(v is None for v in etf.metadata["metrics"].values())


def test_unverified_daily_http_never_constructs_sdk(monkeypatch):
    def unexpected():
        raise AssertionError("unverified HTTP must not construct SDK")

    monkeypatch.setattr(equity_yahoo, "_yahoo", unexpected)
    for fetch in (equity_yahoo.fetch_daily, equity_yahoo.fetch_fundamentals):
        calls = []
        with pytest.raises(equity_yahoo.DailyTransportUnavailable, match="transport not verified"):
            fetch("NVDA", lambda calls=calls: calls.append("permit"))
        assert calls == ["permit"]

        def revoked():
            raise PermissionDenied("revoked")

        with pytest.raises(PermissionDenied, match="revoked"):
            fetch("NVDA", revoked)


def test_daily_worker_local_only_without_http_contract(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("disabled daily worker must not open DB or network")

    monkeypatch.setattr("autoaxe.application.equity_worker.psycopg.connect", unexpected)
    monkeypatch.setattr(equity_yahoo, "_yahoo", unexpected)
    with pytest.raises(PermissionDenied):
        run_daily("invalid-dsn", enabled=False)


def test_late_equity_provider_error_preserves_existing_source_circuit(monkeypatch):
    calls = []

    class Conn:
        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql, params=None):
            if "pg_advisory_xact_lock" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            if "FROM ops.poll_circuits" in sql:
                return SimpleNamespace(fetchone=lambda: (7, True, False))
            raise AssertionError(sql)

    monkeypatch.setattr(equity_worker, "_version", lambda conn, ids, fetch=True: 7)
    monkeypatch.setattr(
        equity_worker,
        "record_failure",
        lambda conn, sid, exc, version: calls.append(("failure", sid, exc.status, version)),
    )
    monkeypatch.setattr(
        equity_worker,
        "record_health",
        lambda conn, sid, status, reason: calls.append(("health", sid, status, reason)),
    )

    equity_worker._provider_error(Conn(), ("NVDA_DAILY_OHLCV",), 7, FetchError(429, "60"))
    assert calls == []


def test_current_equity_provider_error_still_records_failure_and_health(monkeypatch):
    calls = []

    class Conn:
        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql, params=None):
            if "pg_advisory_xact_lock" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            if "FROM ops.poll_circuits" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            raise AssertionError(sql)

    monkeypatch.setattr(equity_worker, "_version", lambda conn, ids, fetch=True: 7)
    monkeypatch.setattr(
        equity_worker,
        "record_failure",
        lambda conn, sid, exc, version: calls.append(("failure", sid, exc.status, version)),
    )
    monkeypatch.setattr(
        equity_worker,
        "record_health",
        lambda conn, sid, status, reason: calls.append(("health", sid, status, reason)),
    )

    equity_worker._provider_error(Conn(), ("NVDA_DAILY_OHLCV",), 7, FetchError(429, "60"))
    assert calls == [
        ("failure", "NVDA_DAILY_OHLCV", 429, 7),
        ("health", "NVDA_DAILY_OHLCV", "disconnected", "http_429"),
    ]


def test_daily_stale_permission_failure_does_not_overwrite_new_grant_health(monkeypatch):
    health = []
    version_checks = []

    class Conn:
        current_version = 7

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql, params=None):
            if "pg_try_advisory_lock" in sql:
                return SimpleNamespace(fetchone=lambda: (True,))
            if "pg_advisory_xact_lock" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            if "FROM ops.poll_circuits" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            raise AssertionError(sql)

    conn = Conn()
    monkeypatch.setattr(equity_worker.psycopg, "connect", lambda *args, **kwargs: conn)
    monkeypatch.setattr(equity_worker, "verify_connection", lambda *args, **kwargs: None)
    monkeypatch.setattr(equity_worker, "load_approved_http", lambda: None)

    def current_version(current, ids, fetch=True):
        version_checks.append(fetch)
        return current.current_version

    monkeypatch.setattr(equity_worker, "_version", current_version)

    def stale(current, symbol, version, contract):
        current.current_version = version + 1
        raise PermissionDenied("rotated while collecting")

    monkeypatch.setattr(equity_worker, "daily_symbol", stale)
    monkeypatch.setattr(
        equity_worker,
        "record_health",
        lambda current, sid, status, reason: health.append((sid, status, reason)),
    )

    with pytest.raises(PermissionDenied, match="rotated while collecting"):
        equity_worker.run_daily("fixture", enabled=True)
    assert health == []
    assert version_checks == [False, False]


def test_daily_initial_storage_permission_denial_has_no_unpinned_health(monkeypatch):
    health = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            if "pg_try_advisory_lock" in sql:
                return SimpleNamespace(fetchone=lambda: (True,))
            raise AssertionError(sql)

    monkeypatch.setattr(equity_worker.psycopg, "connect", lambda *args, **kwargs: Conn())
    monkeypatch.setattr(equity_worker, "verify_connection", lambda *args, **kwargs: None)
    monkeypatch.setattr(equity_worker, "load_approved_http", lambda: None)

    def denied(conn, ids, fetch=True):
        assert fetch is False
        raise PermissionDenied("storage grant absent")

    monkeypatch.setattr(equity_worker, "_version", denied)
    monkeypatch.setattr(
        equity_worker,
        "record_health",
        lambda conn, sid, status, reason: health.append((sid, status, reason)),
    )

    with pytest.raises(PermissionDenied, match="storage grant absent"):
        equity_worker.run_daily("fixture", enabled=True)
    assert health == []


@pytest.mark.asyncio
async def test_volume_initial_and_rotated_permission_failures_do_not_overwrite_health(monkeypatch):
    health = []

    class Conn:
        current_version = 7

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql, params=None):
            if "pg_try_advisory_lock" in sql:
                return SimpleNamespace(fetchone=lambda: (True,))
            if "pg_advisory_xact_lock" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            if "FROM ops.poll_circuits" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            raise AssertionError(sql)

    conn = Conn()
    monkeypatch.setattr(equity_worker.psycopg, "connect", lambda *args, **kwargs: conn)
    monkeypatch.setattr(equity_worker, "verify_connection", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        equity_worker,
        "record_health",
        lambda current, sid, status, reason: health.append((sid, status, reason)),
    )

    def denied_fetch(current, ids, fetch=True):
        assert fetch is True
        raise PermissionDenied("fetch grant absent")

    monkeypatch.setattr(equity_worker, "_version", denied_fetch)
    with pytest.raises(PermissionDenied, match="fetch grant absent"):
        await equity_worker.run_volume("fixture", enabled=True, duration=1)
    assert health == []

    def current_version(current, ids, fetch=True):
        assert fetch is True
        return current.current_version

    monkeypatch.setattr(equity_worker, "_version", current_version)
    monkeypatch.setattr(equity_worker, "_reserve", lambda *args: True)

    async def rotated(*args, **kwargs):
        conn.current_version = 8
        raise PermissionDenied("rotated while streaming")

    monkeypatch.setattr(equity_worker, "sample_stream", rotated)
    with pytest.raises(PermissionDenied, match="rotated while streaming"):
        await equity_worker.run_volume("fixture", enabled=True, duration=1)
    assert health == []


@pytest.mark.asyncio
async def test_sampler_skips_missed_slots_and_stops_on_permission_change():
    class Clock:
        elapsed = 0

        async def sleep(self, duration):
            self.elapsed += duration
            await asyncio.sleep(0)

    clock = Clock()
    saved = []
    permitted = True
    stopped = False

    def permit():
        if not permitted:
            raise PermissionDenied("revoked")

    async def listen(permit, handle):
        nonlocal stopped
        permit()
        handle(tick(50))
        try:
            await asyncio.Future()
        finally:
            stopped = True

    def save(rows):
        nonlocal permitted
        saved.append(rows)
        if len(saved) == 1:
            clock.elapsed += 2.2
        if len(saved) == 2:
            permitted = False

    with pytest.raises(PermissionDenied):
        await sample_stream(
            listen,
            permit,
            save,
            duration=8,
            clock=lambda: NOW + timedelta(seconds=clock.elapsed),
            monotonic=lambda: clock.elapsed,
            sleep=clock.sleep,
        )
    assert [rows[0].key for rows in saved] == [
        str(int(NOW.timestamp()) + offset) for offset in (1, 4)
    ]
    assert saved[0][0].value == "50" and saved[0][1].value is None
    assert saved[1][0].quality == Quality.NO_UPDATE
    assert stopped


@pytest.mark.asyncio
async def test_clean_listener_exit_records_disconnected():
    async def listen(permit, handle):
        handle(tick(5))

    saved = []

    async def sleep(_duration):
        await asyncio.sleep(0)

    await sample_stream(
        listen,
        lambda: None,
        saved.extend,
        duration=1,
        clock=lambda: NOW,
        sleep=sleep,
    )
    assert len(saved) == 2
    assert all(row.quality == Quality.DISCONNECTED for row in saved)


@pytest.mark.asyncio
async def test_asyncwebsocket_adapter_single_receive_and_cleanup(monkeypatch):
    received = []
    actions = []

    class FakeSocket:
        async def recv(self):
            if not received:
                return json.dumps({"message": "fixture"})
            raise ConnectionError("fixture close")

    class FakeWebSocket:
        def __init__(self, *, verbose):
            assert verbose is False
            self._ws = FakeSocket()

        async def subscribe(self, symbols):
            actions.append(("subscribe", symbols))
            self._heartbeat_task = asyncio.create_task(asyncio.sleep(100))

        def _decode_message(self, encoded):
            assert encoded == "fixture"
            return tick(33)

        async def close(self):
            actions.append("closed")

    monkeypatch.setattr(
        equity_yahoo, "_yahoo", lambda: SimpleNamespace(AsyncWebSocket=FakeWebSocket)
    )
    with pytest.raises(ConnectionError):
        await equity_yahoo.listen_volume(lambda: actions.append("permit"), received.append)
    assert received == [tick(33)]
    assert ("subscribe", ["NVDA", "QLD"]) in actions
    assert actions[-1] == "closed"


@pytest.mark.asyncio
async def test_network_and_db_default_off():
    with pytest.raises(PermissionDenied):
        await run_volume("invalid-dsn")
    with pytest.raises(PermissionDenied):
        run_daily("invalid-dsn")
