"""Five explicit manual contracts, independent review and real private browser read."""

import csv
import io
import json
import os
import secrets
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.adapters.manual import HEADERS, manual_candidates
from autoaxe.domain.calendars import FAMILIES
from autoaxe.domain.manual_typed import TYPED_MANUAL, validate_details
from autoaxe.domain.market import Quality
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import (
    PermissionDenied,
    gate,
    ingest,
    review_manual,
    set_permission,
)
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
STAMP = datetime(2026, 12, 1, 12, tzinfo=UTC)
EVIDENCE = "synthetic reviewed manual fixture only"
OCC = "https://www.optionseducation.org/referencelibrary/expiration-calendar"
CME = "https://www.cmegroup.com/tools-information/calendars/expiration-calendar.html"


def records():
    families = {}
    for i, family in enumerate(FAMILIES):
        families[family] = dict(
            state="YES" if i < 3 else "UNKNOWN",
            source_id="occ" if i < 2 else "cme",
            source_url=OCC if i < 2 else CME,
            evidence_ref="fixture proof " + family,
            contract_ref="fixture contract " + family if i < 3 else None,
            family_coverage=False,
        )
    payloads = [
        dict(
            kind="EARNINGS_CONSENSUS",
            ticker="NVDA",
            fiscal_year=2027,
            fiscal_quarter="Q1",
            forecast_eps="1.25",
            forecast_revenue="45000000000",
            currency="USD",
            analyst_count=12,
            survey_date="2026-12-01",
        ),
        dict(
            kind="EARNINGS_GUIDANCE_EXCEPTION",
            ticker="NVDA",
            fiscal_year=2027,
            fiscal_quarter="Q1",
            metric="revenue",
            accounting="GAAP",
            low="44000000000",
            high="46000000000",
            unit="USD",
            published_at=None,
            published_date="2026-12-01",
            review_reason="fixture parser exception",
        ),
        dict(kind="US_EQUITY_WITCHING_VERIFY", session_date_et="2026-12-18", families=families),
        dict(
            kind="EXPIRATION_EXCEPTION",
            product="fixture index option",
            venue="fixture venue",
            nominal_expiry_date="2026-12-18",
            last_trade_date="2026-12-17",
            last_trade_at=None,
            processing_date=None,
            processing_at=None,
            settlement_date="2026-12-18",
            settlement_at=None,
            reason="fixture special processing",
        ),
        dict(
            kind="ECONOMIC_FORECAST",
            indicator="US_CPI",
            reference_period="2026-11",
            forecast="2.5",
            unit="percent",
            survey_date="2026-12-01",
            survey_at=None,
        ),
    ]
    result = {p["kind"]: {**p, "record_key": "fixture-" + p["kind"]} for p in payloads}
    assert result.keys() == TYPED_MANUAL
    return result


def evidence_url(sid):
    return (
        OCC
        if sid in {"US_EQUITY_WITCHING_VERIFY", "EXPIRATION_EXCEPTION"}
        else "https://example.test/fixture"
    )


def csv_text(payloads, stamp=STAMP, *, operator="fixture-operator", verification="unverified"):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=HEADERS)
    writer.writeheader()
    for sid, payload in payloads.items():
        writer.writerow(
            dict(
                series_id=sid,
                instrument_type="manual_reference",
                source_url=evidence_url(sid),
                as_of_utc="",
                collected_at_utc=stamp.isoformat(),
                frequency="event",
                value=json.dumps(payload),
                unit="typed",
                operator=operator,
                verification_status=verification,
            )
        )
    return stream.getvalue()


def test_five_typed_manual_csv_contracts():
    payloads = records()
    items = manual_candidates(csv_text(payloads))
    assert len(items) == 5
    for item in items:
        assert (
            item.value is None
            and item.source_event_at is None
            and item.quality == Quality.MANUAL_UNVERIFIED
        )
        assert item.metadata["manual_details"] == payloads[item.series_id]
        assert "reported_value" not in item.metadata
        changed = manual_candidates(
            csv_text({item.series_id: payloads[item.series_id]}, STAMP + timedelta(hours=1))
        )[0]
        assert changed.key == item.key
    with pytest.raises(ValueError, match="self-approve"):
        manual_candidates(csv_text(payloads, verification="checked"))
    for sid, payload in payloads.items():
        for invalid in ({**payload, "actual": "99"}, {**payload, "kind": "unknown"}):
            with pytest.raises(ValueError):
                manual_candidates(csv_text({sid: invalid}))
    invalids = {
        "EARNINGS_CONSENSUS": {"forecast_eps": 1.25},
        "EARNINGS_GUIDANCE_EXCEPTION": {"low": "99", "high": "1"},
        "US_EQUITY_WITCHING_VERIFY": {"families": {}},
        "EXPIRATION_EXCEPTION": {"last_trade_at": "2026-12-18T15:00:00Z"},
        "ECONOMIC_FORECAST": {"survey_date": "2027-01-01"},
    }
    for sid, invalid in invalids.items():
        with pytest.raises(ValueError):
            manual_candidates(csv_text({sid: {**payloads[sid], **invalid}}))
    bad = deepcopy(payloads["US_EQUITY_WITCHING_VERIFY"])
    bad["families"]["SINGLE_STOCK_FUTURE"]["state"] = "NO"
    with pytest.raises(ValueError):
        validate_details(bad["kind"], bad, CME, STAMP)
    with pytest.raises(ValueError):
        validate_details(
            "ECONOMIC_FORECAST", payloads["ECONOMIC_FORECAST"], "https://user@example.test/a", STAMP
        )


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_R15_MANUAL_BROWSER") != "1", reason="explicit synthetic opt-in"
)
def test_manual_reference_browser(monkeypatch, tmp_path):
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, suffix):
            role = db + "_" + suffix
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        market, reader, app = (
            dsn("autoaxe_market", "runtime"),
            dsn("autoaxe_market", "read"),
            dsn("autoaxe_app", "runtime"),
        )
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|manual-owner", issuer + "|manual-other"
        payloads = records()

        def grants(approved, ids=payloads):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for sid in ids:
                    set_permission(
                        conn,
                        "manual:" + sid,
                        approved=approved,
                        fetch=approved,
                        storage=approved,
                        evidence=EVIDENCE,
                    )

        def now():
            with psycopg.connect(market) as conn:
                return min(
                    datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
                )

        grants(True)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            session, _ = create_session(conn, owner, issuer, now() + timedelta(hours=1))
            other_session, _ = create_session(conn, other, issuer, now() + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)

        def snap(previous=None):
            return read_snapshot(session, "manual-fixture", touch=False, previous=previous)

        def insert(data, revision):
            items = manual_candidates(csv_text(data, now()))
            result = {}
            with psycopg.connect(market) as conn:
                for item in items:
                    oid, rev, inserted = ingest(conn, item)
                    assert rev == revision and inserted
                    assert ingest(conn, item) == (oid, rev, False)
                    result[item.series_id] = oid
            return result

        def review(oids, status="checked"):
            with psycopg.connect(market) as conn:
                for oid in oids.values():
                    review_manual(conn, oid, "fixture-independent-reviewer", status, EVIDENCE)

        def rows(data, revision=1):
            return [{"id": sid, "details": data.get(sid), "revision": revision} for sid in payloads]

        path = "/api/v1/dashboard/authorized/"
        with (
            TestClient(create_app(), base_url="https://testserver") as api,
            selection_browser(
                monkeypatch,
                tmp_path,
                session,
                label="MANUAL",
                script="r15-manual.mjs",
                stage_timeout=100,
            ) as check,
        ):

            def read(sid, cutoff=None):
                response = api.get(
                    path + "manual/" + sid, params={"as_of": cutoff.isoformat()} if cutoff else {}
                )
                assert response.status_code == 200, (sid, response.status_code)
                return response.json()["data"]

            assert api.get(path + "manual/ECONOMIC_FORECAST").status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)
            empty = snap()
            check("EMPTY", rows({}))
            assert all(read(sid) == [] for sid in payloads)
            oids = insert(payloads, 1)
            pending = snap(empty)
            assert pending.replay == tuple((sid, 1) for sid in sorted(payloads))
            check("PENDING", rows({}), invalidations=[(sid, 1) for sid in payloads])
            assert all(read(sid) == [] for sid in payloads)
            with psycopg.connect(market) as conn:
                for sid, oid in oids.items():
                    with pytest.raises(ValueError, match="self-review"):
                        review_manual(conn, oid, " fixture-operator ", "checked", EVIDENCE)
                    for action in ("trading", "redistribution"):
                        with pytest.raises(PermissionDenied):
                            gate(conn, sid, action)
                item = manual_candidates(csv_text(payloads, now()))[0]
                with pytest.raises(ValueError):
                    ingest(conn, replace(item, value="1"))
            review(oids)
            checked = snap(pending)
            assert checked.snapshot.meta.versions == pending.snapshot.meta.versions
            assert changes(pending, checked)[0].startswith("event: market.refresh")
            check("CHECKED", rows(payloads), refresh=True)
            for sid, payload in payloads.items():
                (point,) = read(sid)
                assert point["details"] == payload and point["revision"] == 1
                assert (
                    point["available_at"] == point["reviewed_at"]
                    and point["source_event_at"] is None
                )
                assert read(sid, pending.snapshot.meta.as_of) == []
                assert api.get(path + "market/" + sid).json()["data"][0]["value"] is None
            revised = deepcopy(payloads)
            revised["EARNINGS_CONSENSUS"]["forecast_eps"] = "1.5"
            revised["EARNINGS_GUIDANCE_EXCEPTION"]["high"] = "47000000000"
            revised["US_EQUITY_WITCHING_VERIFY"]["families"]["SINGLE_STOCK_FUTURE"][
                "evidence_ref"
            ] = "fixture revised unknown"
            revised["EXPIRATION_EXCEPTION"]["processing_date"] = "2026-12-19"
            revised["ECONOMIC_FORECAST"]["forecast"] = "2.6"
            second = insert(revised, 2)
            check("REVISION_PENDING", rows({}), invalidations=[(sid, 2) for sid in payloads])
            assert all(read(sid) == [] for sid in payloads)
            review(second)
            check("REVISED", rows(revised, 2), refresh=True)
            for sid in payloads:
                assert read(sid)[0]["details"] == revised[sid]
                assert read(sid, checked.snapshot.meta.as_of)[0]["details"] == payloads[sid]
            api.cookies.set("__Host-autoaxe-sid", other_session)
            assert api.get(path + "snapshot").json()["data"] == []
            for sid in payloads:
                assert api.get(path + "manual/" + sid).status_code == 403
            api.cookies.set("__Host-autoaxe-sid", session)
            review({"ECONOMIC_FORECAST": second["ECONOMIC_FORECAST"]}, "rejected")
            remaining = {sid: value for sid, value in revised.items() if sid != "ECONOMIC_FORECAST"}
            check("REJECTED", rows(remaining, 2), refresh=True)
            assert read("ECONOMIC_FORECAST") == []
            grants(True, ["EARNINGS_CONSENSUS"])
            remaining.pop("EARNINGS_CONSENSUS")
            check("ROTATED", rows(remaining, 2), resync="authorization_changed")
            assert read("EARNINGS_CONSENSUS", checked.snapshot.meta.as_of) == []
            with psycopg.connect(market) as conn, pytest.raises(PermissionDenied):
                review_manual(
                    conn,
                    second["EARNINGS_CONSENSUS"],
                    "fixture-other-reviewer",
                    "checked",
                    EVIDENCE,
                )
            grants(False)
            check("REVOKED", rows({}), resync="authorization_changed")
            for sid in payloads:
                assert (
                    api.get(
                        path + "manual/" + sid,
                        params={"as_of": checked.snapshot.meta.as_of.isoformat()},
                    ).status_code
                    == 403
                )
                assert api.get(path + "market/" + sid).status_code == 403
        print("R15_TYPED_MANUAL_DB_API_BROWSER_PASS", flush=True)
