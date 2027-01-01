"""Exact reviewed original bar binding in the real Yahoo runtime path."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from test_equity_cache_http import CAL, NOW, contract, response
from test_equity_calendar_runtime_fixture import install_runtime_calendar_fixture

from autoaxe.adapters.equity_http import (
    CHART,
    SUMMARY,
    DailyTransportUnavailable,
    chart_rows,
    load_approved_http,
)
from autoaxe.adapters.equity_yahoo import fetch_daily
from autoaxe.domain.equity_cache import confirmed_cache, displayable_daily
from autoaxe.domain.equity_finality import FinalBarReview, original_bar_sha256
from autoaxe.domain.equity_samples import history_candidates

DAY = date(2026, 11, 25)


def test_legacy_date_reference_loads_but_cannot_finalize(monkeypatch, tmp_path):
    doc = {
        "version": 1,
        "evidence_ref": "fixture grant",
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "adjustment_generation": "fixture-v1",
        "chart_url": CHART,
        "summary_url": SUMMARY,
        "final_sessions": {"NVDA": {DAY.isoformat(): "date-only review"}},
    }
    path = tmp_path / "contract.json"
    raw = json.dumps(doc).encode()
    path.write_bytes(raw)
    monkeypatch.setenv("AUTOAXE_YAHOO_HTTP_CONTRACT", str(path))
    monkeypatch.setenv("AUTOAXE_YAHOO_HTTP_CONTRACT_SHA256", hashlib.sha256(raw).hexdigest())
    c = load_approved_http()
    assert c is not None and c.final_sessions and not c.exact_final_sessions
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=response())),
        trust_env=False,
    ) as client:
        rows = fetch_daily("NVDA", lambda: None, start=DAY, end=DAY, contract=c, client=client)
    assert rows[0]["provider_final"] is False
    assert history_candidates("NVDA", rows, NOW) == []


def test_exact_v2_pinned_manifest_and_rejection(monkeypatch, tmp_path):
    c = contract()
    review = c.exact_final_sessions["NVDA"][DAY.isoformat()]
    doc = {
        "version": 2,
        "evidence_ref": c.evidence_ref,
        "expires_at": c.expires_at.isoformat(),
        "adjustment_generation": c.adjustment_generation,
        "chart_url": CHART,
        "summary_url": SUMMARY,
        "final_sessions": {
            "NVDA": {
                DAY.isoformat(): {
                    "evidence_ref": review.evidence_ref,
                    "original_bar_sha256": review.original_bar_sha256,
                    "adjustment_generation": review.adjustment_generation,
                }
            }
        },
    }
    path = tmp_path / "contract.json"
    monkeypatch.setenv("AUTOAXE_YAHOO_HTTP_CONTRACT", str(path))

    def load(raw):
        path.write_bytes(raw)
        monkeypatch.setenv("AUTOAXE_YAHOO_HTTP_CONTRACT_SHA256", hashlib.sha256(raw).hexdigest())
        return load_approved_http()

    loaded = load(json.dumps(doc).encode())
    assert loaded == c
    path.write_bytes(b"{}")
    with pytest.raises(DailyTransportUnavailable):
        load_approved_http()
    for value in (
        "date-only",
        {
            "evidence_ref": "fixture",
            "original_bar_sha256": "A" * 64,
            "adjustment_generation": c.adjustment_generation,
        },
        {
            "evidence_ref": "fixture",
            "original_bar_sha256": review.original_bar_sha256,
            "adjustment_generation": "wrong-generation",
        },
    ):
        invalid = {**doc, "final_sessions": {"NVDA": {DAY.isoformat(): value}}}
        with pytest.raises(DailyTransportUnavailable):
            load(json.dumps(invalid).encode())
    with pytest.raises(DailyTransportUnavailable):
        load(json.dumps(doc).replace('"version": 2', '"version": 2, "version": 2').encode())


@pytest.mark.parametrize(
    "field", ["open", "high", "low", "close", "volume", "adjclose", "timestamp"]
)
def test_changed_original_same_generation_not_final(field):
    payload = response()
    result = payload["chart"]["result"][0]
    if field == "timestamp":
        result["timestamp"][0] += 1
    elif field == "adjclose":
        result["indicators"]["adjclose"][0]["adjclose"][0] += 1
    else:
        result["indicators"]["quote"][0][field][0] += 1
    rows = chart_rows(payload, "NVDA", DAY, DAY, contract())
    assert rows[0]["provider_final"] is False
    assert history_candidates("NVDA", rows, NOW) == []


def test_generation_change_and_numeric_spelling():
    c = contract()
    rows = chart_rows(response(), "NVDA", DAY, DAY, replace(c, adjustment_generation="other"))
    assert not rows[0]["provider_final"]
    payload = response()
    payload["chart"]["result"][0]["indicators"]["quote"][0]["open"][0] = Decimal("100.000")
    assert chart_rows(payload, "NVDA", DAY, DAY, c)[0]["provider_final"]


def test_binding_survives_normalization_and_cache_and_detects_tamper():
    c = contract()
    rows = chart_rows(response(), "NVDA", DAY, DAY, c)
    (candidate,) = history_candidates("NVDA", rows, NOW, calendar=CAL)
    m = candidate.metadata
    assert m["original_bar_sha256"] == m["reviewed_bar_sha256"]
    assert m["finality_binding_version"] == 2
    assert displayable_daily(m, candidate.value, candidate.key)
    assert confirmed_cache([candidate], "NVDA", NOW, CAL, c.adjustment_generation)
    for field, value in (
        ("high", "54"),
        ("adjustment_generation", "other"),
        ("original_bar_sha256", "0" * 64),
        ("provider_final_evidence", "other-review"),
    ):
        bad = {**m, field: value}
        assert not displayable_daily(bad, candidate.value, candidate.key)
        assert not confirmed_cache(
            [replace(candidate, metadata=bad)], "NVDA", NOW, CAL, c.adjustment_generation
        )
    with pytest.raises(ValueError, match="binding"):
        history_candidates("NVDA", [{**rows[0], "high": "54"}], NOW)
    # Old manually verified/fixture records remain readable without v2 metadata.
    from autoaxe.domain.equity_finality import BINDING_KEYS

    old = {k: v for k, v in m.items() if k not in BINDING_KEYS}
    assert displayable_daily(old, candidate.value, candidate.key)


def test_fingerprint_independent_expected_canonical_vector():
    stamp = response()["chart"]["result"][0]["timestamp"][0]
    expected = hashlib.sha256(
        json.dumps(
            {
                "version": 2,
                "symbol": "NVDA",
                "currency": "USD",
                "interval": "1d",
                "adjustment_generation": "fixture-v1",
                "timestamp": stamp,
                "open": "100",
                "high": "110",
                "low": "90",
                "close": "100",
                "volume": "500",
                "adjclose": "50",
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    assert (
        original_bar_sha256(
            "NVDA", "fixture-v1", stamp, tuple(map(Decimal, (100, 110, 90, 100, 500))), Decimal(50)
        )
        == expected
    )


@pytest.mark.integration
def test_bound_daily_runtime_disposable(monkeypatch, tmp_path):
    """One mock HTTP capture through worker and real disposable grant/PIT ledger."""
    import secrets
    from pathlib import Path

    import psycopg
    from testcontainers.postgres import PostgresContainer

    from autoaxe.adapters import equity_yahoo
    from autoaxe.application import equity_worker
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.market_store import PermissionDenied, gate, ingest, set_permission

    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    image = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
    with PostgresContainer(
        image, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")
        writer = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_runtime",
            password=passwords["autoaxe_market_runtime"],
        )
        c = contract()
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                fetch=True,
                storage=True,
                trading=False,
                redistribution=False,
                evidence=c.evidence_ref,
            )
        second = date(2026, 11, 27)
        stamp = response(second)["chart"]["result"][0]["timestamp"][0]
        c.exact_final_sessions["NVDA"][second.isoformat()] = FinalBarReview(
            "fixture second exact review",
            original_bar_sha256(
                "NVDA",
                c.adjustment_generation,
                stamp,
                tuple(map(Decimal, (100, 110, 90, 100, 500))),
                Decimal(50),
            ),
            c.adjustment_generation,
        )
        payload = response()
        result = payload["chart"]["result"][0]
        result["timestamp"].append(stamp)
        for key, values in result["indicators"]["quote"][0].items():
            values.append(values[0] + (1 if key == "volume" else 0))
        result["indicators"]["adjclose"][0]["adjclose"].append(50)
        calls = []

        def respond(req):
            calls.append(req.url.path)
            return httpx.Response(200, json=payload)

        calendar = install_runtime_calendar_fixture(tmp_path, monkeypatch)
        monkeypatch.setattr(equity_worker, "expected_sessions", lambda *args: [DAY, second])
        monkeypatch.setattr(equity_worker, "_fundamental_due", lambda *args: False)
        with (
            psycopg.connect(writer, autocommit=True) as conn,
            httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client,
        ):

            def database_clock():
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

            def clock():
                return min(datetime.now(UTC), database_clock())

            monkeypatch.setattr(equity_worker, "utc_now", clock)
            monkeypatch.setattr(
                equity_worker,
                "fetch_daily",
                lambda *a, **kw: equity_yahoo.fetch_daily(*a, **kw, client=client),
            )
            version = gate(conn, "NVDA_DAILY_OHLCV")["permission_version"]
            assert not equity_worker.daily_symbol(conn, "NVDA", version, c)
            assert len(calls) == 1
            # The worker capture must not be in the host's future, but
            # committed PIT reads use the database's actual ingestion clock.
            # Keep these two clock domains distinct on Docker/Windows.
            read_at = database_clock()
            rows = equity_worker._local_bars(conn, "NVDA_DAILY_OHLCV", read_at, version)
            assert len(rows) == 1 and rows[0].key == DAY.isoformat()
            ingested_at = conn.execute(
                """SELECT ingested_at FROM market.observations WHERE
                series_id=%s AND source_event_key=%s AND permission_version=%s""",
                ("NVDA_DAILY_OHLCV", DAY.isoformat(), version),
            ).fetchone()[0]
            assert (
                equity_worker._local_bars(
                    conn, "NVDA_DAILY_OHLCV", ingested_at - timedelta(microseconds=1), version
                )
                == []
            )
            bound = rows[0]
            assert bound.metadata["finality_binding_version"] == 2
            assert bound.metadata["capture_permission_version"] == version
            assert confirmed_cache(rows, "NVDA", read_at, calendar, c.adjustment_generation)
            with psycopg.connect(admin, dbname="autoaxe_market") as authority:
                set_permission(
                    authority,
                    "yfinance",
                    approved=True,
                    fetch=True,
                    storage=True,
                    trading=False,
                    redistribution=False,
                    evidence="rotated synthetic grant",
                )
            with conn.transaction(), pytest.raises(PermissionDenied, match="grant changed"):
                ingest(conn, bound)
            assert (
                equity_worker._local_bars(
                    conn,
                    "NVDA_DAILY_OHLCV",
                    database_clock(),
                    gate(conn, "NVDA_DAILY_OHLCV")["permission_version"],
                )
                == []
            )
