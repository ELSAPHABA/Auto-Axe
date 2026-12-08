"""Shared disposable PG17 across actual collectors; transport fixtures only."""

import asyncio
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.types.json import Jsonb
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.binance_qqq_rest import SERIES_ID as QQQ
from autoaxe.adapters.binance_qqq_rest import normalize as qqq_candidate
from autoaxe.adapters.mexc_rest import DETAIL_URL, TICKER_URL
from autoaxe.adapters.mexc_rest import SERIES_ID as MEXC
from autoaxe.adapters.mexc_rest import fetch_snapshot as fetch_mexc
from autoaxe.application.binance_qqq_poll import poll_once as qqq_poll
from autoaxe.application.collection import FetchError
from autoaxe.application.document_fetch import capture_once
from autoaxe.application.market_worker import run_one, submit_collection
from autoaxe.application.mexc_poll import poll_once as mexc_poll
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.application.official_poll import fetch_release
from autoaxe.application.official_poll import poll_once as official_poll
from autoaxe.application.pizzint_poll import SERIES as PIZZA
from autoaxe.application.pizzint_poll import poll_once as pizza_poll
from autoaxe.application.polling import record_failure, tick
from autoaxe.application.scrape_broker import SERIES, claim, fail, schedule_due
from autoaxe.domain.catalog import RATIOS, TREASURY, catalog
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.market_poll_cli import SCOPES, collect
from autoaxe.entrypoints.market_stream_cli import run as run_stream
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, set_permission

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


class ByteStream(httpx.AsyncByteStream):
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    async def __aiter__(self):
        yield self.payload


@pytest.mark.integration
def test_shared_collectors_circuit_fences_and_independent_schedules(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    secret = secrets.token_urlsafe(24)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secret, dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")
        dsn = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_runtime",
            password=passwords["autoaxe_market_runtime"],
        )

        def approve(source, *, adapter=False):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    evidence="disposable integrated collector fixture only",
                )
                version = conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]
                if adapter:
                    interval = {
                        "cnn": 300,
                        "dramexchange": 86400,
                        "toss": 900,
                        "cme_fedwatch": 21600,
                        "cme_fedwatch_archive": 3600,
                    }[source]
                    conn.execute(
                        """INSERT INTO ops.scrape_adapter_grants
                           (source_id,permission_version,adapter_version,schema_version,
                            mapping_versions,interval_seconds,evidence_ref)
                           VALUES (%s,%s,1,1,%s,%s,'disposable adapter fixture only')""",
                        (
                            source,
                            version,
                            Jsonb({sid: catalog()[sid].mapping_version for sid in SERIES[source]}),
                            interval,
                        ),
                    )
                return version

        for source in ("binance_futures", "treasury", "pizzint", "boj", "mexc"):
            approve(source)
        for source in SERIES:
            approve(source, adapter=source != "dramexchange")
        with psycopg.connect(dsn) as conn:
            stamp = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        now = min(stamp, datetime.now(UTC)) - timedelta(seconds=2)
        ratios = SCOPES["ratios"]
        treasury = SCOPES["treasury-official"]
        requests = []
        cycle = {}

        def mock(request):
            requests.append(request.url.host)
            if request.url.host == "fapi.binance.com":
                field = next(
                    field
                    for path, field in RATIOS.values()
                    if request.url.path.endswith("/" + path)
                )
                return httpx.Response(
                    200,
                    json=[
                        {
                            "symbol": request.url.params["symbol"],
                            "timestamp": int(now.timestamp() * 1000),
                            field: "1.25",
                            "longAccount": "0.5",
                            "shortAccount": "0.5",
                        }
                    ],
                )
            assert request.url.host == "home.treasury.gov"
            day = now.date().isoformat()
            values = "".join(f"<{field}>4.2</{field}>" for field in TREASURY.values())
            return httpx.Response(
                200,
                content=(
                    f'<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
                    f"<NEW_DATE>{day}</NEW_DATE>{values}</entry></feed>"
                ).encode(),
            )

        def collect_fixture(sid):
            return collect(
                dsn,
                sid,
                transport_options={"http_transport": httpx.MockTransport(mock)},
                treasury_cycle=cycle,
            )

        def no_fetch(*args):
            pytest.fail("blocked provider must not be contacted")

        # All 24 ratio paths and 5 Treasury series share a durable generic pass.
        assert tick(dsn, (*ratios, *treasury), collect_fixture) == {
            "scheduled": 29,
            "processed": 29,
        }
        assert requests.count("fapi.binance.com") == 24
        assert requests.count("home.treasury.gov") == 1
        assert tick(dsn, (*ratios, *treasury), no_fetch) == {"scheduled": 0, "processed": 0}
        assert tick(dsn, SCOPES["treasury-fallback"], no_fetch) == {"scheduled": 0, "processed": 0}

        async def qqq(permit):
            permit()
            return qqq_candidate(
                json.dumps(
                    {"symbol": "QQQUSDT", "price": "650.1", "time": int(now.timestamp() * 1000)}
                ).encode(),
                "0.1",
                now,
            )

        assert asyncio.run(qqq_poll(dsn, qqq, enabled=True)) == "stored"
        assert asyncio.run(qqq_poll(dsn, no_fetch, enabled=True)) == "not_due"
        mexc_requests = []

        def mexc_response(request):
            path = str(request.url.copy_with(query=None))
            mexc_requests.append(path)
            assert request.url.params["symbol"] == "NAS100_USDT"
            if path == DETAIL_URL:
                data = {
                    "symbol": "NAS100_USDT",
                    "state": 0,
                    "type": 2,
                    "futureType": 1,
                    "baseCoin": "NAS100",
                    "quoteCoin": "USDT",
                    "settleCoin": "USDT",
                    "id": 123,
                    "contractSize": "0.01",
                    "priceUnit": "0.1",
                }
            else:
                assert path == TICKER_URL
                data = {
                    "symbol": "NAS100_USDT",
                    "contractId": 123,
                    "lastPrice": "28001.1",
                    "timestamp": int(now.timestamp() * 1000),
                }
            return httpx.Response(
                200, stream=ByteStream({"success": True, "code": 0, "data": data})
            )

        async def mexc(permit):
            return await fetch_mexc(
                permit,
                network_opt_in=True,
                http_transport=httpx.MockTransport(mexc_response),
                clock=lambda: now,
            )

        assert asyncio.run(mexc_poll(dsn, mexc, enabled=True)) == "stored"
        assert asyncio.run(mexc_poll(dsn, no_fetch, enabled=True)) == "not_due"
        assert mexc_requests == [DETAIL_URL, TICKER_URL]
        assert (
            pizza_poll(
                dsn,
                lambda permit: {
                    "series_id": PIZZA,
                    "value": "3",
                    "source_event_at": now.isoformat(),
                    "quality": "manual_review_required",
                    "automated_trading_allowed": False,
                },
            )
            == "stored"
        )
        assert pizza_poll(dsn, no_fetch) == "not_due"
        with psycopg.connect(dsn) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s)",
                    ([*ratios, *treasury, QQQ, PIZZA, MEXC],),
                ).fetchone()[0]
                == 32
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM ops.poll_slots WHERE series_id=ANY(%s)",
                    ([*ratios, *treasury, QQQ, PIZZA, MEXC],),
                ).fetchone()[0]
                == 32
            )

        # A late ordinary poll error must not erase another collector's ban.
        with psycopg.connect(dsn) as conn:
            version = gate(conn, ratios[0], "fetch")["permission_version"]
            record_failure(conn, ratios[0], FetchError(418, "900"), version)
            original = conn.execute(
                "SELECT blocked,retry_at FROM ops.poll_circuits WHERE source_id='binance_futures'"
            ).fetchone()
            assert original[0] and original[1] > stamp + timedelta(days=2)
            record_failure(conn, ratios[1], FetchError(429, "30"), version)
            assert (
                conn.execute(
                    "SELECT blocked,retry_at FROM ops.poll_circuits "
                    "WHERE source_id='binance_futures'"
                ).fetchone()
                == original
            )
        approve("binance_futures")
        with psycopg.connect(dsn) as conn:
            record_failure(conn, ratios[0], FetchError(403), version)
            assert conn.execute(
                "SELECT permission_version,blocked,retry_at FROM ops.poll_circuits "
                "WHERE source_id='binance_futures'"
            ).fetchone() == (version, *original)
        assert tick(dsn, ratios, no_fetch) == {"scheduled": 0, "processed": 0}
        assert asyncio.run(qqq_poll(dsn, no_fetch, enabled=True)) == "cooldown"
        with pytest.raises(PermissionDenied, match="provider circuit open"):
            collect_fixture(ratios[0])
        monkeypatch.setattr("autoaxe.entrypoints.market_stream_cli.run_stream", no_fetch)
        with pytest.raises(PermissionDenied, match="provider circuit open"):
            asyncio.run(run_stream(dsn, spot=False))
        assert len(requests) == 25

        # A response already fetched before another source circuit opens must
        # not be written as a successful observation after the new fence.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.poll_circuits SET retry_at=clock_timestamp()-interval '1 second' "
                "WHERE source_id='binance_futures'"
            )
        with psycopg.connect(dsn) as conn:
            jid = submit_collection(conn, ratios[0], "r11-inflight", "1")

        def inflight(sid):
            with psycopg.connect(dsn) as conn:
                record_failure(
                    conn,
                    sid,
                    FetchError(429, "600"),
                    gate(conn, sid, "fetch")["permission_version"],
                )
            return [Candidate(sid, "must-not-store", "2", now, now, now)]

        assert run_one(dsn, inflight, owner="r11-inflight", series=[ratios[0]]) == "failed"
        with psycopg.connect(dsn) as conn:
            assert (
                conn.execute("SELECT status FROM ops.jobs WHERE id=%s", (jid,)).fetchone()[0]
                == "failed"
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=%s", (ratios[0],)
                ).fetchone()[0]
                == 1
            )

        # BOJ documents and effective-rate polling use different durable slots
        # but must share the same outstanding source cooldown across regrant.
        def document_limited(permit):
            permit()
            raise OfficialSourceError("fixture rate limit", status=429, retry_header="9000")

        with pytest.raises(OfficialSourceError):
            capture_once(dsn, "boj", document_limited)
        approve("boj")
        assert official_poll(dsn, "boj_effective", no_fetch) == "blocked"
        with pytest.raises(PermissionDenied):
            capture_once(dsn, "boj", no_fetch)
        # Only the disposable fixture clock is advanced for recovery, never
        # shorten a provider's real cooldown or manufacture a live observation.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                "UPDATE ops.poll_circuits SET retry_at=clock_timestamp()-interval '1 second' "
                "WHERE source_id='boj'"
            )

        def boj_response(request):
            assert request.url.host == "www.stat-search.boj.or.jp"
            return httpx.Response(
                200,
                json={
                    "STATUS": 200,
                    "NEXTPOSITION": None,
                    "PARAMETER": {"DB": "FM01"},
                    "RESULTSET": [
                        {
                            "SERIES_CODE": "STRDCLUCON",
                            "UNIT": "percent per annum",
                            "FREQUENCY": "DAILY",
                            "VALUES": {
                                "SURVEY_DATES": [
                                    int((now.date() - timedelta(days=1)).strftime("%Y%m%d"))
                                ],
                                "VALUES": [0.7],
                            },
                        }
                    ],
                },
            )

        def boj(permit):
            with httpx.Client(
                transport=httpx.MockTransport(boj_response), trust_env=False
            ) as client:
                return fetch_release("boj_effective", client, permit, clock=lambda: now)

        assert official_poll(dsn, "boj_effective", boj) == "stored"
        assert official_poll(dsn, "boj_effective", no_fetch) == "not_due"

        # Independent source schedules remain available while Binance/BOJ are
        # blocked. Missing independent adapter verification is still denied.
        def schedule(source):
            with psycopg.connect(dsn) as conn:
                return schedule_due(conn, source)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(schedule, ("cnn", "cnn", "toss", "dramexchange")))
        assert sorted(results[:2]) == ["not_due", "scheduled"]
        assert results[2:] == ["scheduled", "blocked"]
        assert schedule("cme_fedwatch") == "scheduled"
        with psycopg.connect(dsn) as conn:
            assert schedule_due(conn, "cme_fedwatch_archive") == "not_due"
        with psycopg.connect(dsn) as conn:
            with pytest.raises(PermissionDenied, match="independent adapter verification required"):
                claim(conn, source="dramexchange", scheduled_only=True)
        approve("dramexchange", adapter=True)
        assert schedule("dramexchange") == "scheduled"
        with psycopg.connect(dsn) as conn:
            for source in ("cnn", "toss", "dramexchange", "cme_fedwatch"):
                job = claim(conn, source=source, scheduled_only=True)
                assert job is not None and job.source_id == source
                assert claim(conn, source=source, scheduled_only=True) is None
                if source == "cme_fedwatch":
                    assert (
                        fail(
                            conn,
                            job.job_id,
                            source,
                            job.lease_token,
                            job.nonce,
                            reason="http",
                            http_status=429,
                            retry_header="1800",
                        )
                        == "failed"
                    )
        assert schedule("cme_fedwatch_archive") == "scheduled"
        with psycopg.connect(dsn) as conn:
            assert claim(conn, source="cme_fedwatch_archive", scheduled_only=True) is not None
            assert (
                conn.execute("SELECT count(*) FROM ops.fedwatch_capture_starts").fetchone()[0] == 1
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM ops.scrape_jobs WHERE status='leased'"
                ).fetchone()[0]
                == 4
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM market.observations WHERE series_id=ANY(%s)",
                    ([*ratios, *treasury, QQQ, PIZZA, MEXC],),
                ).fetchone()[0]
                == 32
            )
