"""Offline individual-source lifecycle and wire validation."""

import asyncio
import base64
import importlib
import json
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


def yahoo(oil):
    return oil_ws.yahoo_candidate(
        oil,
        {
            "id": oil_ws.OIL[oil][2],
            "currency": "USD",
            "price": 75.2,
            "time": str(MS),
            "exchange": "fixture",
        },
        NOW,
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
        self.evidence = "reviewed-provider-grant-fixture"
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


def test_separate_instruments_and_units():
    for oil, (_, primary_sid, symbol, sid) in oil_ws.OIL.items():
        p, y = primary(oil), yahoo(oil)
        assert p.series_id == primary_sid and p.quality == Quality.VALID
        assert p.key == "ws:3" and p.metadata["contiguous_trade_ledger"] is False
        assert y.series_id == sid and y.quality == Quality.UNKNOWN
        assert y.metadata["symbol"] == symbol and y.metadata["contract_month_verified"] is False
        assert catalog()[sid].unit == "USD/bbl" and catalog()[sid].currency == "USD"
        assert catalog()[primary_sid].currency == "USDT"
        assert catalog()[sid].indicator_id != catalog()[primary_sid].indicator_id
        assert catalog()[sid].ttl is None
    assert catalog()["VIX"].ttl == 10


def test_yahoo_pinned_protobuf_decode():
    cls = importlib.import_module("yfinance.pricing_pb2").PricingData
    payload = cls(id="CL=F", currency="USD", time=MS, price=75.25).SerializeToString()
    row = oil_ws.decode_yahoo(json.dumps({"message": base64.b64encode(payload).decode()}))
    assert row is not None
    item = oil_ws.yahoo_candidate("WTI", row, NOW)
    assert item.value == "75.25" and item.source_event_at < NOW
    with pytest.raises(ValueError):
        oil_ws.yahoo_candidate("BRENT", row, NOW)
    with pytest.raises(ValueError):
        oil_ws.yahoo_candidate("WTI", {**row, "currency": "USDT"}, NOW)
    with pytest.raises(ValueError):
        oil_ws.yahoo_candidate("WTI", {**row, "time": str(MS + 500)}, NOW)


@pytest.mark.asyncio
async def test_independent_failure_and_recovery(db):
    active = set()
    order = []
    fail = True

    async def p(oil, permit):
        assert oil not in active and db.slots[oil_ws.OIL[oil][1]]
        permit()
        active.add(oil)
        order.append(("primary_open", oil))
        try:
            await asyncio.sleep(0)
            if oil == "WTI" and fail:
                raise oil_ws.StreamFailure("fixture disconnect")
            yield primary(oil)
        finally:
            active.remove(oil)
            order.append(("primary_closed", oil))

    async def y(oil, permit):
        assert oil == "WTI" and oil not in active
        permit()
        order.append(("fallback_open", oil))
        try:
            yield yahoo(oil)
        finally:
            order.append(("fallback_closed", oil))

    result = await asyncio.gather(
        *[
            worker.run_oil(db, oil, primary=p, fallback=y, yahoo_evidence=db.evidence)
            for oil in oil_ws.OIL
        ]
    )
    assert result == ["fallback_received", "primary_received"]
    assert order.index(("primary_closed", "WTI")) < order.index(("fallback_open", "WTI"))
    assert {x.series_id for x in db.saved} == {
        oil_ws.OIL["WTI"][3],
        oil_ws.OIL["BRENT"][1],
    }
    assert (
        await worker.run_oil(db, "WTI", primary=p, fallback=y, yahoo_evidence=db.evidence)
        == "not_due"
    )
    db.now += timedelta(seconds=60)
    fail = False
    assert (
        await worker.run_oil(db, "WTI", primary=p, fallback=y, yahoo_evidence=db.evidence)
        == "primary_received"
    )
    assert order.count(("fallback_open", "WTI")) == 1
    assert order.index(("fallback_closed", "WTI")) < len(order) - 2
    assert db.saved[-1].series_id == oil_ws.OIL["WTI"][1]


@pytest.mark.parametrize(
    "error,expected",
    [
        (None, "quiet"),
        (ValueError("future source event"), "primary_invalid"),
        (KeyError("missing trade timestamp"), "primary_invalid"),
        (TypeError("wrong trade field type"), "primary_invalid"),
        (OverflowError("invalid trade timestamp"), "primary_invalid"),
        (SourceUnavailable("schema"), "primary_invalid"),
        (PermissionDenied("revoked"), "permission_changed"),
        (FetchError(403), "http_error"),
        (FetchError(429, "300"), "http_error"),
        (FetchError(503), "http_error"),
    ],
)
@pytest.mark.asyncio
async def test_not_genuine_individual_failure_no_fallback(db, error, expected):
    async def p(oil, permit):
        permit()
        if error:
            raise error
        if False:
            yield primary(oil)

    async def y(oil, permit):
        pytest.fail("unexpected fallback")
        yield yahoo(oil)

    assert (
        await worker.run_oil(db, "WTI", primary=p, fallback=y, yahoo_evidence=db.evidence)
        == expected
    )
    assert oil_ws.OIL["WTI"][3] not in db.slots and not db.saved


@pytest.mark.asyncio
async def test_fallback_requires_affirmative_matching_evidence_and_revocation(db):
    async def p(oil, permit):
        permit()
        raise oil_ws.StreamFailure("fixture disconnect")
        yield primary(oil)

    async def y(oil, permit):
        permit()
        db.versions["binance_futures"] += 1
        yield yahoo(oil)

    assert await worker.run_oil(db, "WTI", primary=p, fallback=y) == "fallback_unavailable"
    db.now += timedelta(seconds=60)
    assert (
        await worker.run_oil(db, "WTI", primary=p, fallback=y, yahoo_evidence="wrong")
        == "fallback_permission_required"
    )
    db.now += timedelta(seconds=60)
    assert (
        await worker.run_oil(db, "WTI", primary=p, fallback=y, yahoo_evidence=db.evidence)
        == "permission_changed"
    )
    assert not db.saved


@pytest.mark.asyncio
async def test_yahoo_network_default_blocked():
    with pytest.raises(SourceUnavailable, match="affirmative"):
        async for _ in oil_ws.yahoo_quotes("WTI", lambda: None):
            pytest.fail("unauthorized network")


@pytest.mark.asyncio
async def test_primary_stop_marks_disconnected_and_clears_selection(db):
    stop = False

    async def p(oil, permit):
        nonlocal stop
        permit()
        yield primary(oil)
        stop = True
        permit()

    assert await worker.run_oil(db, "WTI", primary=p, stopped=lambda: stop) == "stopped"
    sid = oil_ws.OIL["WTI"][1]
    assert len(db.saved) == 1
    assert db.health[-1] == (sid, "disconnected", "stopped")
    assert db.selections[sid.removesuffix("_SNAPSHOT")] == (None, "stopped")


@pytest.mark.asyncio
async def test_closed_chart_only_after_genuine_primary_failure(db):
    db.now = datetime(2026, 12, 6, tzinfo=UTC)
    contract = ApprovedHTTP(db.evidence, db.now + timedelta(days=2), "oil_test", {})
    calls = []

    async def p(oil, permit):
        permit()
        raise oil_ws.StreamFailure("synthetic disconnect")
        yield primary(oil)

    async def y(oil, permit):
        pytest.fail("closed Yahoo must not open socket")
        yield yahoo(oil)

    def h(oil, permit, approved):
        permit()
        assert approved is contract
        calls.append(oil)
        return Candidate(
            HISTORY[oil],
            "close:2026-12-04",
            "83.15",
            datetime(2026, 12, 4, 21, 59, 58, tzinfo=UTC),
            db.now,
            db.now,
            Quality.STALE,
            {
                "symbol": oil_ws.OIL[oil][2],
                "quote_currency": "USD",
                "provenance": "yahoo_oil_chart_fallback",
                "price_type": "last_close",
                "bar_session_date": "2026-12-04",
                "automated_trading_allowed": False,
                "contract_month_verified": False,
            },
        )

    kwargs = dict(
        primary=p,
        fallback=y,
        yahoo_evidence=db.evidence,
        calendar_enabled=True,
        history_contract=contract,
        history_fetch=h,
    )
    assert await worker.run_oil(db, "WTI", **kwargs) == "fallback_history_received"
    assert db.selections["WTI_BINANCE_PERP"][0] == HISTORY["WTI"]
    assert oil_ws.OIL["WTI"][3] not in db.slots
    assert await worker.run_oil(db, "WTI", **kwargs) == "not_due"
    assert db.selections["WTI_BINANCE_PERP"][0] == HISTORY["WTI"]
    db.now += timedelta(seconds=61)
    assert await worker.run_oil(db, "WTI", **kwargs) == "fallback_history_cached"
    assert calls == ["WTI"] and len(db.saved) == 1
    db.now += timedelta(seconds=61)

    async def recovered(oil, permit):
        permit()
        yield primary(oil)

    assert await worker.run_oil(db, "WTI", **{**kwargs, "primary": recovered}) == "primary_received"
    assert db.selections["WTI_BINANCE_PERP"][0] == oil_ws.OIL["WTI"][1]
    assert calls == ["WTI"]


@pytest.mark.asyncio
async def test_chart_http_denial_shared_circuit_and_no_bypass(db):
    db.now = datetime(2026, 12, 6, tzinfo=UTC)
    contract = ApprovedHTTP(db.evidence, db.now + timedelta(days=2), "oil_test", {})
    calls = []

    async def p(oil, permit):
        permit()
        raise oil_ws.StreamFailure("synthetic disconnect")
        yield primary(oil)

    async def y(oil, permit):
        pytest.fail("closed Yahoo must not open socket")
        yield yahoo(oil)

    def h(oil, permit, approved):
        permit()
        calls.append(oil)
        raise FetchError(429, "600")

    kwargs = dict(
        primary=p,
        fallback=y,
        yahoo_evidence=db.evidence,
        calendar_enabled=True,
        history_contract=contract,
        history_fetch=h,
    )
    assert await worker.run_oil(db, "WTI", **kwargs) == "fallback_http_error"
    assert await worker.run_oil(db, "BRENT", **kwargs) == "permission_changed"
    assert calls == ["WTI"] and not db.saved


@pytest.mark.parametrize("oil", ["WTI", "BRENT"])
@pytest.mark.asyncio
async def test_open_session_quiet_yahoo_ws_uses_only_approved_history_fallback(db, oil):
    # Absence of WS frames must not be relabelled as a received Yahoo quote.
    db.now = datetime(2026, 12, 7, 14, 50, tzinfo=UTC)
    contract = ApprovedHTTP(db.evidence, db.now + timedelta(days=2), "oil_test", {})
    calls = []

    async def primary_disconnected(oil, permit):
        permit()
        raise oil_ws.StreamFailure("synthetic primary disconnect")
        yield primary(oil)

    async def yahoo_quiet(oil, permit):
        permit()
        calls.append(("ws_quiet", oil))
        if False:
            yield yahoo(oil)

    def approved_history(oil, permit, approved):
        permit()
        assert approved is contract
        calls.append(("chart", oil))
        return Candidate(
            HISTORY[oil],
            "quote:2026-12-07",
            "75.25",
            db.now - timedelta(minutes=15),
            db.now,
            db.now,
            Quality.STALE,
            {
                "symbol": oil_ws.OIL[oil][2],
                "quote_currency": "USD",
                "provenance": "yahoo_oil_chart_fallback",
                "price_type": "delayed_quote",
                "bar_session_date": "2026-12-07",
                "automated_trading_allowed": False,
                "contract_month_verified": False,
            },
        )

    result = await worker.run_oil(
        db,
        oil,
        primary=primary_disconnected,
        fallback=yahoo_quiet,
        yahoo_evidence=db.evidence,
        calendar_enabled=True,
        history_contract=contract,
        history_fetch=approved_history,
    )
    assert result == "fallback_history_received"
    assert calls == [("ws_quiet", oil), ("chart", oil)]
    assert len(db.saved) == 1 and db.saved[0].series_id == HISTORY[oil]
    assert not any(x.series_id == oil_ws.OIL[oil][3] for x in db.saved)
    assert db.selections[oil_ws.OIL[oil][1].removesuffix("_SNAPSHOT")] == (
        HISTORY[oil],
        "fallback_history_received",
    )
