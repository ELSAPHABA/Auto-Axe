"""Real PostgreSQL review fences; every source grant/data value is synthetic."""

import os
import secrets
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.errors import CheckViolation, ForeignKeyViolation, InsufficientPrivilege
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.adapters.authorized_seibro import read_top50
from autoaxe.application.scrape_broker import permission
from autoaxe.application.seibro_review import URL, normalize_capture, promote_capture, stage_capture
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"


def sample():
    return {
        "source_url": URL,
        "capture_mode": "manual_capture",
        "currency": "USD",
        "settlement_type": "2",
        "country_code": "US",
        "period_code": "1",
        "rank_basis": "4",
        "period_start": None,
        "period_end": None,
        "as_of_date_kst": "2026-11-20",
        "retrieved_at_utc": "2026-11-21T12:00:00Z",
        "top50_coverage": True,
        "rows": [
            {
                "rank": 1,
                "country_name": "미국",
                "isin": "US67066G1040",
                "security_name": "Synthetic",
                "buy_settlement_usd": "100.50",
                "sell_settlement_usd": "200.50",
                "gross_settlement_usd": "301.00",
                "net_buy_settlement_usd": "-100.00",
            }
        ],
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"period_start": "2026-11-15"},
        {"as_of_date_kst": "2099-01-01"},
        {"retrieved_at_utc": "2026-11-21T12:00:00"},
        {"currency": "KRW"},
        {"settlement_type": "1"},
        {"top50_coverage": False},
        {"rows": []},
        {"source_url": "http://localhost"},
        {"capture_mode": "browser"},
    ],
)
def test_bad_scope(overrides):
    with pytest.raises(ValueError):
        normalize_capture(sample() | overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        {"gross_settlement_usd": "0"},
        {"net_buy_settlement_usd": "100"},
        {"buy_settlement_usd": "NaN"},
        {"rank": 2},
        {"isin": "NVDA"},
        {"country_name": "일본"},
        {"gross_settlement_usd": "1e99"},
        {"rank": True},
    ],
)
def test_bad_row(overrides):
    capture = sample()
    capture["rows"][0].update(overrides)
    with pytest.raises(ValueError):
        normalize_capture(capture)


def test_no_zero_fill_or_cross_rank_merge():
    capture = sample()
    assert normalize_capture(capture)["rows"][0]["net_buy_settlement_usd"] == "-100"
    capture["rows"].append(capture["rows"][0] | {"rank": 2})
    with pytest.raises(ValueError, match="duplicate ISIN"):
        normalize_capture(capture)
    capture["rows"][1].update(
        isin="US0378331005",
        buy_settlement_usd="300.50",
        gross_settlement_usd="501",
        net_buy_settlement_usd="100",
    )
    with pytest.raises(ValueError, match="ranking basis"):
        normalize_capture(capture)


@pytest.mark.integration
def test_reviewed_top50_ledger(monkeypatch, tmp_path):
    browser_enabled = os.getenv("AUTOAXE_R15_SEIBRO_BROWSER") == "1"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    secret = secrets.token_urlsafe(24)
    with (
        PostgresContainer(
            IMAGE, username="fixture_admin", password=secret, dbname="postgres"
        ) as pg,
        ExitStack() as stack,
    ):
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")
        runtime = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_runtime",
            password=passwords["autoaxe_market_runtime"],
        )
        reader = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_market",
            user="autoaxe_market_read",
            password=passwords["autoaxe_market_read"],
        )

        def stage(data):
            with psycopg.connect(runtime) as conn:
                return stage_capture(conn, data)

        def promote(cid):
            with psycopg.connect(runtime) as conn:
                return promote_capture(conn, cid)

        def review(cid, digest, decision="checked"):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    """INSERT INTO ops.seibro_reviews
                    (capture_id,capture_hash,decision,reviewer_ref,evidence_ref)
                    VALUES (%s,%s,%s,'synthetic reviewer','synthetic review only')""",
                    (cid, digest, decision),
                )

        with pytest.raises(PermissionDenied):
            stage(sample())
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "seibro",
                approved=True,
                evidence="synthetic test only",
                fetch=False,
                storage=True,
            )
        with psycopg.connect(runtime) as conn:
            with pytest.raises(PermissionDenied):
                permission(conn, "seibro")
        with pytest.raises(PermissionDenied, match="fixture"):
            stage(sample() | {"capture_mode": "offline_fixture"})
        cid, digest = stage(sample())
        assert stage(sample()) == (cid, digest)
        with pytest.raises(PermissionDenied):
            promote(cid)
        with psycopg.connect(runtime) as conn:
            assert (
                conn.execute("SELECT count(*) FROM indicators.seibro_top50_snapshots").fetchone()[0]
                == 0
            )
            with pytest.raises(InsufficientPrivilege):
                conn.execute("INSERT INTO ops.seibro_reviews(capture_id) VALUES (%s)", (cid,))
        review(cid, digest)
        state, snapshot = promote(cid)
        assert state == "promoted" and snapshot
        assert promote(cid) == ("duplicate", snapshot)
        with psycopg.connect(runtime) as conn:
            row = conn.execute(
                """SELECT period_start,period_end,quality,top50_coverage,automated_trading_allowed,
                row_count,currency FROM indicators.seibro_top50_snapshots WHERE id=%s""",
                (snapshot,),
            ).fetchone()
            assert row == (None, None, "manual_checked", True, False, 1, "USD")
            amount = conn.execute(
                "SELECT net_buy_settlement_usd FROM indicators.seibro_top50_rows "
                "WHERE snapshot_id=%s",
                (snapshot,),
            ).fetchone()[0]
            assert amount == -100

        def read(*, cutoff=None, basis="4", private=True, day=None):
            with psycopg.connect(reader) as conn:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                now = conn.execute("SELECT transaction_timestamp()").fetchone()[0]
                return read_top50(
                    conn,
                    country_code="US",
                    period_code="1",
                    rank_basis=basis,
                    cutoff=cutoff or now,
                    private_use=private,
                    as_of_date_kst=day,
                )

        first = read()
        assert first is not None and first.snapshot_id == snapshot
        assert first.rows[0].net_buy_settlement_usd == "-100"
        assert read(cutoff=first.available_at - timedelta(microseconds=1)) is None
        assert read(day=date(2026, 11, 19)) is None
        assert read(day=date(2026, 11, 20)) == first
        assert read(basis="1") is None
        with pytest.raises(PermissionDenied):
            read(private=False)
        with psycopg.connect(reader) as conn:
            with pytest.raises(InsufficientPrivilege):
                conn.execute("SELECT * FROM ops.seibro_captures")
        with psycopg.connect(reader) as conn:
            with pytest.raises(InsufficientPrivilege):
                conn.execute("DELETE FROM indicators.seibro_top50_rows")
        again, digest = stage(sample() | {"retrieved_at_utc": "2026-11-21T12:01:00Z"})
        review(again, digest)
        assert promote(again) == ("duplicate", snapshot)
        correction = sample()
        correction["rows"][0].update(
            buy_settlement_usd="110.50", gross_settlement_usd="311", net_buy_settlement_usd="-90"
        )
        corrected, digest = stage(correction)
        review(corrected, digest)
        assert promote(corrected)[0] == "promoted"
        latest = read()
        assert latest is not None and latest.revision == 2
        assert latest.rows[0].net_buy_settlement_usd == "-90"
        assert read(cutoff=first.available_at) == first
        with psycopg.connect(runtime) as conn:
            assert conn.execute(
                "SELECT revision FROM indicators.seibro_top50_snapshots ORDER BY revision"
            ).fetchall() == [(1,), (2,)]
        distinct, digest = stage(sample() | {"rank_basis": "1"})
        review(distinct, digest)
        assert promote(distinct)[0] == "promoted"
        assert read() == latest
        separate = read(basis="1")
        assert separate is not None and separate.rank_basis == "1"
        rejected, digest = stage(sample() | {"period_code": "2"})
        review(rejected, digest, "rejected")
        assert promote(rejected) == ("rejected", None)
        wrong, _ = stage(sample() | {"period_code": "3"})
        review(wrong, "a" * 64)
        with pytest.raises(PermissionDenied, match="hash mismatch"):
            promote(wrong)
        revoked, digest = stage(sample() | {"period_code": "4"})
        review(revoked, digest)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "seibro",
                approved=False,
                evidence="synthetic revoke",
                fetch=False,
                storage=False,
            )
        with pytest.raises(PermissionDenied):
            promote(revoked)
        with pytest.raises(PermissionDenied):
            stage(sample())
        with pytest.raises(PermissionDenied):
            read()
        # Explicitly approved automatic capture, independent review and partial
        # row integrity; this uses synthetic data only.
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "seibro",
                approved=True,
                evidence="synthetic browser test",
                fetch=True,
                storage=True,
            )
        from autoaxe.application.seibro_review import AMOUNTS, browser_permission

        for basis, coverage, observed in (
            ("1", "buy_only", "buy_settlement_usd"),
            ("2", "sell_only", "sell_settlement_usd"),
        ):
            partial = sample() | {
                "capture_mode": "browser_capture",
                "rank_basis": basis,
                "derived_amount": None,
                "amount_coverage": coverage,
                "period_start": "2026-11-13",
                "period_end": "2026-11-20",
            }
            partial["rows"] = [
                partial["rows"][0]
                | {"rank": rank, "isin": f"US{rank:09d}0"}
                | {field: "100" if field == observed else None for field in AMOUNTS}
                for rank in range(1, 51)
            ]
            with psycopg.connect(runtime) as conn:
                cid, digest = stage_capture(
                    conn,
                    partial,
                    expected_browser_version=browser_permission(conn),
                )
            with pytest.raises(PermissionDenied):
                promote(cid)
            review(cid, digest)
            state, sid = promote(cid)
            assert state == "promoted"
            view = read(basis=basis)
            assert view is not None and view.amount_coverage == coverage
            assert view.derived_amount is None and len(view.rows) == 50
            assert getattr(view.rows[0], observed) == "100"
            assert all(getattr(view.rows[0], k) is None for k in AMOUNTS if k != observed)
            with (
                pytest.raises(CheckViolation),
                psycopg.connect(admin, dbname="autoaxe_market") as conn,
            ):
                conn.execute(
                    "UPDATE indicators.seibro_top50_rows SET gross_settlement_usd=0 "
                    "WHERE snapshot_id=%s",
                    (sid,),
                )
            with (
                pytest.raises(ForeignKeyViolation),
                psycopg.connect(admin, dbname="autoaxe_market") as conn,
            ):
                conn.execute(
                    """UPDATE indicators.seibro_top50_rows SET amount_coverage='complete',
                       buy_settlement_usd=100,sell_settlement_usd=100,
                       gross_settlement_usd=200,net_buy_settlement_usd=0 WHERE snapshot_id=%s""",
                    (sid,),
                )

        from test_seibro_browser_runner import daily_sample

        from autoaxe.application import seibro_browser_runner as runner

        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "seibro",
                approved=True,
                evidence="synthetic daily only",
                fetch=True,
                storage=True,
                trading=True,
            )
        launch_calls = []
        corrected_batch = False

        def launch(ticket):
            launch_calls.append(ticket)
            with psycopg.connect(runtime) as conn:
                result = daily_sample(conn.execute("SELECT clock_timestamp()").fetchone()[0])
            for capture in result["captures"]:
                period = int(capture["period_code"])
                # Distinct names per scope prevent cross-scope cache/row mixups.
                for item in capture["rows"]:
                    item["security_name"] = (
                        f"Fixture {period}/{capture['rank_basis']}/{item['rank']}"
                    )
                if capture["rank_basis"] == "4":
                    capture["rows"][0]["net_buy_settlement_usd"] = "900"
                    capture["rows"][1]["net_buy_settlement_usd"] = "897"
                if corrected_batch and (capture["period_code"], capture["rank_basis"]) == (
                    "1",
                    "4",
                ):
                    capture["rows"][0].update(
                        buy_settlement_usd="1009",
                        gross_settlement_usd="1109",
                        net_buy_settlement_usd="909",
                    )
            return result

        with pytest.raises(PermissionDenied, match="independent"):
            runner.capture_daily(runtime, launch=launch)
        assert not launch_calls
        with psycopg.connect(runtime) as conn:
            with pytest.raises(InsufficientPrivilege):
                conn.execute("INSERT INTO ops.seibro_adapter_grants DEFAULT VALUES")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute(
                """INSERT INTO ops.seibro_adapter_grants
                (permission_version,adapter_version,schema_version,interval_seconds,
                 reviewer_ref,evidence_ref)
                SELECT permission_version,1,1,86400,'fixture reviewer','fixture evidence'
                FROM catalog.source_registry WHERE source_id='seibro'"""
            )
        app = psycopg.conninfo.make_conninfo(
            **opts,
            dbname="autoaxe_app",
            user="autoaxe_app_runtime",
            password=passwords["autoaxe_app_runtime"],
        )
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|seibro-owner", issuer + "|seibro-other"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            sid, _ = create_session(conn, owner, issuer, now + timedelta(hours=1))
            other_sid, _ = create_session(conn, other, issuer, now + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        api = stack.enter_context(TestClient(create_app(), base_url="https://testserver"))
        path = "/api/v1/dashboard/authorized/seibro"
        assert api.get(path).status_code == 401
        api.cookies.set("__Host-autoaxe-sid", sid)
        check = (
            stack.enter_context(
                selection_browser(
                    monkeypatch,
                    tmp_path,
                    sid,
                    label="SEIBRO",
                    script="r15-seibro.mjs",
                    stage_timeout=100,
                )
            )
            if browser_enabled
            else lambda *a, **kw: None
        )
        snapshot = read_snapshot(sid, "seibro-fixture", touch=False)
        assert snapshot.seibro_state == (0, 0, True, True)

        def api_read(period="1", basis="4", country="US", **params):
            response = api.get(
                path,
                params={
                    "period_code": period,
                    "rank_basis": basis,
                    "country_code": country,
                    **params,
                },
            )
            assert response.status_code == 200, response.status_code
            assert response.headers["Cache-Control"] == "no-store"
            return response.json()["data"]

        def browser_stage(
            name, *, refresh=False, resync=None, all_scopes=False, unchanged=False, denied=False
        ):
            nonlocal snapshot
            current = read_snapshot(sid, "seibro-fixture", touch=False, previous=snapshot)
            assert current.snapshot.meta.versions == snapshot.snapshot.meta.versions
            if refresh:
                assert changes(snapshot, current)[0].startswith("event: market.refresh")
            if resync:
                assert resync in changes(snapshot, current)[0]
            if unchanged:
                assert changes(snapshot, current) == []
            snapshot = current
            scopes = (
                [("US", p, b) for p, b in runner.DAILY_SCOPES] if all_scopes else [("US", "1", "4")]
            )
            if all_scopes:
                scopes += [("US", "1", "3"), ("JP", "1", "4")]
            rows = []
            for country, period, basis in scopes:
                if denied:
                    assert (
                        api.get(
                            path,
                            params={
                                "country_code": country,
                                "period_code": period,
                                "rank_basis": basis,
                            },
                        ).status_code
                        == 403
                    )
                    data = None
                else:
                    data = api_read(period, basis, country)
                rows.append(
                    dict(country=country, period=period, basis=basis, data=data, denied=denied)
                )
            check(name, rows, refresh=refresh, resync=resync)

        assert api_read() is None
        browser_stage("EMPTY")
        with psycopg.connect(runtime) as conn:
            before_reviews = conn.execute("SELECT count(*) FROM ops.seibro_reviews").fetchone()[0]
            before_snapshots = conn.execute(
                "SELECT count(*) FROM indicators.seibro_top50_snapshots"
            ).fetchone()[0]
        assert runner.capture_daily(runtime, launch=launch).startswith("validated ")
        assert len(launch_calls) == 1 and len(launch_calls[0]["scopes"]) == 15
        assert runner.capture_daily(runtime, launch=launch) == "not_due"
        assert (
            runner.capture_once(
                runtime,
                country="US",
                period="1",
                basis="4",
                launch=launch,
            )
            == "not_due"
        )
        assert len(launch_calls) == 1
        with psycopg.connect(runtime) as conn:
            assert conn.execute("SELECT count(*) FROM ops.seibro_reviews").fetchone()[0] == (
                before_reviews
            )
            assert (
                conn.execute("SELECT count(*) FROM ops.seibro_validated_promotions").fetchone()[0]
                == 15
            )
            assert (
                conn.execute("SELECT count(*) FROM indicators.seibro_top50_snapshots").fetchone()[0]
                == before_snapshots + 15
            )
            assert conn.execute(
                """SELECT count(*),count(DISTINCT available_at),sum(row_count)
                   FROM indicators.seibro_top50_snapshots WHERE quality='adapter_validated'"""
            ).fetchone() == (15, 1, 750)
        initial_daily_view = read()
        assert initial_daily_view is not None
        assert initial_daily_view.last_validated_at == initial_daily_view.available_at
        assert initial_daily_view.rows[0].net_buy_settlement_usd == "900"
        assert initial_daily_view.rows[1].net_buy_settlement_usd == "897"
        with psycopg.connect(runtime) as conn:
            assert conn.execute(
                """SELECT net_display_rounding_usd FROM indicators.seibro_top50_rows
                   WHERE snapshot_id=%s AND rank<=2 ORDER BY rank""",
                (initial_daily_view.snapshot_id,),
            ).fetchall() == [(1,), (-1,)]
        with (
            pytest.raises(CheckViolation),
            psycopg.connect(admin, dbname="autoaxe_market") as conn,
        ):
            conn.execute(
                """UPDATE indicators.seibro_top50_rows SET net_display_rounding_usd=0
                   WHERE snapshot_id=%s AND rank=1""",
                (initial_daily_view.snapshot_id,),
            )
        for period, basis in runner.DAILY_SCOPES:
            with psycopg.connect(reader) as conn:
                view = read_top50(
                    conn,
                    country_code="US",
                    period_code=period,
                    rank_basis=basis,
                    cutoff=conn.execute("SELECT clock_timestamp()").fetchone()[0],
                    private_use=True,
                )
                assert view is not None and view.quality == "adapter_validated"
                assert view.automated_trading_allowed and len(view.rows) == 50
                assert view.rows[0].security_name == f"Fixture {period}/{basis}/1"
                expected = {"1": "buy_only", "2": "sell_only", "4": "complete"}[basis]
                assert view.amount_coverage == expected
                assert view.derived_amount == ("gross_settlement_usd" if basis == "4" else None)
                assert view.rows[0].buy_settlement_usd == (None if basis == "2" else "999")
                assert view.rows[0].sell_settlement_usd == (None if basis == "1" else "100")
                assert view.rows[0].gross_settlement_usd == ("1099" if basis == "4" else None)
                assert view.rows[0].net_buy_settlement_usd == ("900" if basis == "4" else None)
                assert (
                    api_read(
                        period,
                        basis,
                        as_of=(view.available_at - timedelta(microseconds=1)).isoformat(),
                    )
                    is None
                )
        assert api_read("1", "3") is None and api_read(country="JP") is None
        browser_stage("VALIDATED_15", refresh=True, all_scopes=True)
        assert snapshot.seibro_state == (15, 1, True, True)

        def due():
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    """UPDATE ops.official_poll_slots SET next_requested_at=clock_timestamp()
                       WHERE task_id='seibro_browser'"""
                )

        due()
        assert runner.capture_daily(runtime, launch=launch).startswith("validated ")
        refreshed_daily_view = read()
        assert refreshed_daily_view is not None
        assert refreshed_daily_view.snapshot_id == initial_daily_view.snapshot_id
        assert refreshed_daily_view.retrieved_at == initial_daily_view.retrieved_at
        assert refreshed_daily_view.available_at == initial_daily_view.available_at
        assert refreshed_daily_view.last_validated_at > initial_daily_view.last_validated_at
        assert read(cutoff=initial_daily_view.available_at) == initial_daily_view
        browser_stage("REVALIDATED", refresh=True)
        assert snapshot.seibro_state == (15, 2, True, True)
        with psycopg.connect(runtime) as conn:
            # A subsequent receipt records retrieval; unchanged content is not a new revision.
            assert conn.execute("SELECT count(*) FROM ops.seibro_daily_batches").fetchone()[0] == 2
            assert (
                conn.execute("SELECT count(*) FROM ops.seibro_validated_promotions").fetchone()[0]
                == 30
            )
            assert (
                conn.execute("SELECT count(*) FROM indicators.seibro_top50_snapshots").fetchone()[0]
                == before_snapshots + 15
            )
        due()
        with pytest.raises(ValueError, match="envelope"):
            runner.capture_daily(runtime, launch=lambda ticket: {"captures": []})
        assert runner.capture_daily(runtime, launch=launch) == "not_due"
        with psycopg.connect(runtime) as conn:
            assert conn.execute("SELECT count(*) FROM ops.seibro_daily_batches").fetchone()[0] == 2
        browser_stage("MALFORMED_RETAINED", unchanged=True)
        due()
        corrected_batch = True
        assert runner.capture_daily(runtime, launch=launch).startswith("validated ")
        revised_daily = read()
        assert (
            revised_daily is not None and revised_daily.revision == initial_daily_view.revision + 1
        )
        assert revised_daily.rows[0].net_buy_settlement_usd == "909"
        assert read(cutoff=initial_daily_view.available_at) == initial_daily_view
        browser_stage("REVISED", refresh=True)
        assert snapshot.seibro_state == (16, 3, True, True)
        api.cookies.set("__Host-autoaxe-sid", other_sid)
        assert api.get(path).status_code == 403
        assert read_snapshot(other_sid, "seibro-other", touch=False).seibro_state is None
        api.cookies.set("__Host-autoaxe-sid", sid)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            conn.execute("DELETE FROM ops.seibro_adapter_grants WHERE source_id='seibro'")
        view = read()
        assert view is not None and not view.automated_trading_allowed
        browser_stage("ADAPTER_REVOKED", refresh=True)
        assert snapshot.seibro_state == (16, 3, True, False)
        manual_new = sample() | {"period_code": "3"}
        cid, digest = stage(manual_new)
        review(cid, digest)
        assert promote(cid)[0] == "promoted"
        with psycopg.connect(reader) as conn:
            manual_view = read_top50(
                conn,
                country_code="US",
                period_code="3",
                rank_basis="4",
                cutoff=conn.execute("SELECT clock_timestamp()").fetchone()[0],
                private_use=True,
            )
        assert manual_view is not None and manual_view.quality == "manual_checked"
        assert manual_view.automated_trading_allowed and manual_view.last_validated_at is None
        browser_stage("MANUAL_RETAINED", refresh=True)
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "seibro",
                approved=False,
                evidence="synthetic revoke",
                fetch=False,
                storage=False,
            )
        assert (
            api.get(path, params={"as_of": initial_daily_view.available_at.isoformat()}).status_code
            == 403
        )
        browser_stage("SOURCE_REVOKED", resync="authorization_changed", denied=True)
        assert snapshot.seibro_state is None
