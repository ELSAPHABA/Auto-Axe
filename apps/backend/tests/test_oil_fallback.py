"""Oil primary WS -> Yahoo HTTP-only contingency; no Yahoo oil WS transport."""

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from autoaxe.adapters import oil_ws
from autoaxe.adapters.equity_http import ApprovedHTTP
from autoaxe.adapters.oil_http import HISTORY
from autoaxe.application import oil_fallback as worker
from autoaxe.application.collection import FetchError, SourceUnavailable
from autoaxe.domain.catalog import catalog
from autoaxe.domain.market import Candidate, Quality
from autoaxe.infrastructure.market_store import PermissionDenied

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
MS = int(NOW.timestamp() * 1000) - 100


def primary(oil):
    symbol = oil_ws.OIL[oil][0]
    return oil_ws.primary_candidate(
        oil,
        {
            "stream": symbol.lower() + "@aggTrade",
            "data": {"s": symbol, "e": "aggTrade", "a": 3, "p": "75.1", "q": "2", "T": MS},
        },
        NOW,
    )


def chart(oil, now, *, kind="last_quote"):
    return Candidate(
        HISTORY[oil],
        "http:" + str(int(now.timestamp())),
        "75.25",
        now - timedelta(minutes=15),
        now,
        now,
        Quality.STALE,
        {
            "symbol": oil_ws.OIL[oil][2],
            "quote_currency": "USD",
            "provenance": "yahoo_oil_chart_fallback",
            "price_type": kind,
            "bar_session_date": "2026-11-27",
            "contract_month_verified": False,
            "automated_trading_allowed": False,
        },
    )


class DB:
    def __init__(self):
        self.now = NOW
        self.slots = {}
        self.circuits = {}
        self.versions = {"binance_futures": 1, "yfinance": 1}
        self.denied = set()
        self.saved = []
        self.health = []
        self.depth = 0
        self.evidence = "disposable-and-offline-approval-fixture"
        self.selections = {}

    @contextmanager
    def transaction(self):
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1

    def execute(self, sql, params=None):
        row = None
        if "pg_advisory_xact_lock" in sql:
            assert self.depth
        elif "SELECT clock_timestamp()" in sql:
            row = (self.now,)
        elif "SELECT permission_version,blocked,retry_at" in sql:
            row = self.circuits.get(params[0])
        elif "SELECT last_enqueued_at" in sql:
            stamp = self.slots.get(params[0])
            row = (stamp,) if stamp else None
        elif "INSERT INTO ops.poll_slots" in sql:
            assert self.depth
            self.slots[params[0]] = params[2]
        elif "INSERT INTO ops.poll_circuits" in sql:
            assert self.depth
            self.circuits[params[0]] = params[1:4]
        elif "SELECT series_id,reason FROM market.source_selections" in sql:
            row = self.selections.get(params[0])
        elif "INSERT INTO market.source_selections" in sql:
            self.selections[params[0]] = params[1:]
        elif "FROM market.latest_observations l" in sql:
            matching = [x for x in self.saved if x.series_id == params[0]]
            if matching and params[1] == self.versions["yfinance"]:
                if len(params) == 3:
                    item = matching[-1]
                    if (
                        item.metadata.get("price_type") == "last_close"
                        and item.metadata.get("bar_session_date", "") >= params[2]
                    ):
                        row = (1,)
                elif self.now - self.slots[params[0]] <= timedelta(seconds=300):
                    row = (1,)
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda: row)

    def gate(self, conn, sid, action):
        assert conn is self and action in ("fetch", "storage")
        src = catalog()[sid].source_id
        if src in self.denied:
            raise PermissionDenied("fixture denied")
        return {
            "source_id": src,
            "mapping_version": 1,
            "permission_version": self.versions[src],
            "evidence_ref": self.evidence,
        }


@pytest.fixture
def db(monkeypatch):
    state = DB()
    monkeypatch.setattr(worker, "gate", state.gate)
    monkeypatch.setattr(worker, "ingest", lambda conn, item: state.saved.append(item))
    monkeypatch.setattr(
        worker,
        "record_health",
        lambda conn, sid, status, reason: state.health.append((sid, status, reason)),
    )
    return state


def test_instruments_separate_and_yahoo_ws_retired():
    for oil, (_, sid, yahoo_symbol, legacy_ws_sid) in oil_ws.OIL.items():
        item = primary(oil)
        assert item.series_id == sid and item.quality == Quality.VALID
        assert item.key == "ws:3" and item.metadata["contiguous_trade_ledger"] is False
        assert catalog()[sid].currency == "USDT"
        assert catalog()[legacy_ws_sid].currency == "USD"  # historical catalog only
        assert catalog()[HISTORY[oil]].currency == "USD"
        assert catalog()[HISTORY[oil]].unit == "USD/bbl"
        assert catalog()[HISTORY[oil]].indicator_id != catalog()[sid].indicator_id
        assert chart(oil, NOW).metadata["symbol"] == yahoo_symbol
    assert not hasattr(oil_ws, "yahoo_quotes")
    assert not hasattr(oil_ws, "yahoo_candidate")
    assert not hasattr(oil_ws, "decode_yahoo")
    assert catalog()["VIX"].ttl == 10


@pytest.mark.asyncio
async def test_independent_failure_recovery_and_no_chart_when_primary_healthy(db):
    active, calls = set(), []
    fail = True
    contract = ApprovedHTTP(db.evidence, NOW + timedelta(days=3), "oil_test", {})

    async def p(oil, permit):
        assert oil not in active
        permit()
        active.add(oil)
        calls.append(("primary_open", oil))
        try:
            await asyncio.sleep(0)
            if oil == "WTI" and fail:
                raise oil_ws.StreamFailure("injected WTI disconnect")
            yield primary(oil)
        finally:
            active.remove(oil)
            calls.append(("primary_closed", oil))

    def h(oil, permit, approved):
        permit()
        assert approved is contract and oil not in active
        calls.append(("http", oil))
        return chart(oil, db.now)

    kwargs = dict(
        primary=p,
        yahoo_evidence=db.evidence,
        history_contract=contract,
        history_fetch=h,
    )
    result = await asyncio.gather(*(worker.run_oil(db, oil, **kwargs) for oil in oil_ws.OIL))
    assert result == ["fallback_history_received", "primary_received"]
    assert calls.index(("primary_closed", "WTI")) < calls.index(("http", "WTI"))
    assert ("http", "BRENT") not in calls
    assert {x.series_id for x in db.saved} == {HISTORY["WTI"], oil_ws.OIL["BRENT"][1]}
    assert await worker.run_oil(db, "WTI", **kwargs) == "not_due"  # no extra Chart request
    db.now += timedelta(seconds=61)
    fail = False
    assert await worker.run_oil(db, "WTI", **kwargs) == "primary_received"
    assert calls.count(("http", "WTI")) == 1
    assert db.selections["WTI_BINANCE_PERP"] == (oil_ws.OIL["WTI"][1], "primary_received")


@pytest.mark.parametrize(
    "error,expected",
    [
        (None, "quiet"),
        (ValueError("future quote"), "primary_invalid"),
        (KeyError("bad schema"), "primary_invalid"),
        (TypeError("bad type"), "primary_invalid"),
        (OverflowError("bad timestamp"), "primary_invalid"),
        (SourceUnavailable("schema/policy/tls"), "primary_invalid"),
        (PermissionDenied("revoked"), "permission_changed"),
        (FetchError(403), "http_error"),
        (FetchError(429, "300"), "http_error"),
        (FetchError(503), "http_error"),
    ],
)
@pytest.mark.parametrize("oil", ["WTI", "BRENT"])
@pytest.mark.asyncio
async def test_non_transport_failure_cannot_fetch_yahoo(db, oil, error, expected):
    calls = []
    contract = ApprovedHTTP(db.evidence, NOW + timedelta(days=2), "oil_test", {})

    async def p(oil, permit):
        permit()
        if error:
            raise error
        if False:
            yield primary(oil)

    def forbidden(oil, permit, contract):
        calls.append(oil)
        pytest.fail("Chart request outside verified Binance transport failure")

    assert (
        await worker.run_oil(
            db,
            oil,
            primary=p,
            yahoo_evidence=db.evidence,
            history_contract=contract,
            history_fetch=forbidden,
        )
        == expected
    )
    assert not calls and not db.saved
    assert HISTORY[oil] not in db.slots


@pytest.mark.parametrize("oil", ["WTI", "BRENT"])
@pytest.mark.asyncio
async def test_failure_without_matching_approved_chart_contract_fails_closed(db, oil):
    async def p(oil, permit):
        permit()
        raise oil_ws.StreamFailure("synthetic disconnect")
        yield  # pragma: no cover

    assert await worker.run_oil(db, oil, primary=p) == "fallback_unavailable"
    db.now += timedelta(seconds=61)
    assert (
        await worker.run_oil(db, oil, primary=p, yahoo_evidence=db.evidence)
        == "fallback_history_contract_required"
    )
    db.now += timedelta(seconds=61)
    wrong = ApprovedHTTP("other-evidence", NOW + timedelta(days=2), "oil_test", {})
    assert (
        await worker.run_oil(db, oil, primary=p, yahoo_evidence=db.evidence, history_contract=wrong)
        == "fallback_history_contract_required"
    )
    assert HISTORY[oil] not in db.slots and not db.saved


@pytest.mark.asyncio
async def test_revoke_primary_during_yahoo_chart_prevents_storage(db):
    async def p(oil, permit):
        permit()
        raise oil_ws.StreamFailure("synthetic disconnect")
        yield  # pragma: no cover

    contract = ApprovedHTTP(db.evidence, NOW + timedelta(days=2), "oil_test", {})

    def revoked(oil, permit, approved):
        db.versions["binance_futures"] += 1
        permit()
        pytest.fail("revoked permission should not allow storage")

    assert (
        await worker.run_oil(
            db,
            "WTI",
            primary=p,
            yahoo_evidence=db.evidence,
            history_contract=contract,
            history_fetch=revoked,
        )
        == "permission_changed"
    )
    assert not db.saved


@pytest.mark.asyncio
async def test_chart_http_denial_shared_circuit_no_other_symbol_bypass(db):
    contract = ApprovedHTTP(db.evidence, NOW + timedelta(days=2), "oil_test", {})
    calls = []

    async def p(oil, permit):
        permit()
        raise oil_ws.StreamFailure("synthetic disconnect")
        yield  # pragma: no cover

    def limited(oil, permit, approved):
        permit()
        calls.append(oil)
        raise FetchError(429, "600")

    kwargs = dict(
        primary=p,
        yahoo_evidence=db.evidence,
        history_contract=contract,
        history_fetch=limited,
    )
    assert await worker.run_oil(db, "WTI", **kwargs) == "fallback_http_error"
    assert await worker.run_oil(db, "BRENT", **kwargs) == "permission_changed"
    assert calls == ["WTI"] and not db.saved


@pytest.mark.parametrize("oil", ["WTI", "BRENT"])
@pytest.mark.parametrize("open_session", [True, False])
@pytest.mark.asyncio
async def test_http_only_after_disconnection_in_open_or_closed_session(
    db, monkeypatch, oil, open_session
):
    monkeypatch.setattr(worker, "market_open", lambda now: open_session)
    db.now = NOW if open_session else datetime(2026, 11, 29, 12, tzinfo=UTC)
    contract = ApprovedHTTP(db.evidence, db.now + timedelta(days=2), "oil_test", {})
    calls = []

    async def p(oil, permit):
        permit()
        raise oil_ws.StreamFailure("synthetic disconnect")
        yield  # pragma: no cover

    def h(oil, permit, approved):
        permit()
        calls.append(oil)
        return chart(oil, db.now, kind="last_close" if not open_session else "last_quote")

    kwargs = dict(
        primary=p,
        yahoo_evidence=db.evidence,
        calendar_enabled=True,
        history_contract=contract,
        history_fetch=h,
    )
    assert await worker.run_oil(db, oil, **kwargs) == "fallback_history_received"
    assert calls == [oil] and len(db.saved) == 1
    assert db.saved[0].series_id == HISTORY[oil]
    assert db.saved[0].metadata["automated_trading_allowed"] is False
    assert oil_ws.OIL[oil][3] not in db.slots
    assert await worker.run_oil(db, oil, **kwargs) == "not_due"
    db.now += timedelta(seconds=61)
    assert await worker.run_oil(db, oil, **kwargs) == "fallback_history_cached"
    assert calls == [oil]


@pytest.mark.asyncio
async def test_stop_before_http_fails_closed(db):
    stopped = False
    contract = ApprovedHTTP(db.evidence, NOW + timedelta(days=2), "oil_test", {})

    async def p(oil, permit):
        nonlocal stopped
        permit()
        yield primary(oil)
        stopped = True
        permit()

    def forbidden(oil, permit, approved):
        pytest.fail("Yahoo Chart on stopped primary")

    assert (
        await worker.run_oil(
            db,
            "WTI",
            primary=p,
            yahoo_evidence=db.evidence,
            history_contract=contract,
            history_fetch=forbidden,
            stopped=lambda: stopped,
        )
        == "stopped"
    )
    assert all(x.series_id != HISTORY["WTI"] for x in db.saved)
