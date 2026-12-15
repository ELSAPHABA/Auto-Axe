"""One official ECB and BOJ response each; isolated PG17, owner API and Chromium.

Public statistical reuse conditions reviewed independently. No deployment,
provider credentials, live retries, protected raw retention or operating grants.
Corrections and next slots after actual receipt use clearly labelled fixtures.
"""

import csv
import hashlib
import io
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.official_releases import ECB_KEY
from autoaxe.application.official_poll import TASKS, fetch_release, poll_once
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission
from autoaxe.infrastructure.sessions import create_session, revoke

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
PATH = "/api/v1/dashboard/official-events"


class Wire(httpx.SyncByteStream):
    def __init__(self, inner):
        self.inner = inner
        self.raw = bytearray()
        self.complete = False

    def __iter__(self):
        for part in self.inner:
            assert len(self.raw) + len(part) <= 1_000_000
            self.raw.extend(part)
            yield part
        self.complete = True
        print(
            "R15_RATES_RAW_COMPLETE",
            len(self.raw),
            hashlib.sha256(self.raw).hexdigest(),
            flush=True,
        )

    def close(self):
        self.inner.close()


class Once(httpx.BaseTransport):
    def __init__(self, task):
        self.task = task
        self.transport = httpx.HTTPTransport(retries=0, trust_env=False)
        self.calls = 0
        self.wire = None
        self.media = None

    def handle_request(self, request):
        self.calls += 1
        assert self.calls == 1
        assert request.method == "GET" and str(request.url).split("?")[0] == TASKS[self.task].url
        assert "authorization" not in request.headers and "cookie" not in request.headers
        assert request.headers["accept-encoding"] == "identity"
        if self.task == "ecb_dfr":
            assert dict(request.url.params) == {"lastNObservations": "30", "format": "csvdata"}
        else:
            assert request.url.params["db"] == "FM01"
            assert request.url.params["code"] == "STRDCLUCON"
        response = self.transport.handle_request(request)
        self.media = response.headers.get("content-type")
        print(
            "R15_RATES_HTTP",
            self.task,
            response.status_code,
            response.headers.get("date"),
            self.media,
            response.headers.get("content-encoding", "identity"),
            flush=True,
        )
        self.wire = Wire(response.stream)
        response.stream = self.wire
        return response

    def close(self):
        self.transport.close()


def original_values(task, raw):
    if task == "ecb_dfr":
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        assert rows and all(r["KEY"] == ECB_KEY for r in rows)
        print(
            "ECB_METADATA",
            sorted({(r.get("UNIT"), r.get("UNIT_MULT"), r.get("OBS_STATUS")) for r in rows}),
            flush=True,
        )
        return {
            "ECB_DFR:" + r["TIME_PERIOD"]: (
                Decimal(r["OBS_VALUE"]) if r["OBS_VALUE"] else None,
                "percent",
            )
            for r in rows
        }
    obj = json.loads(raw, parse_float=Decimal)
    (series,) = obj["RESULTSET"]
    assert series["SERIES_CODE"] == "STRDCLUCON"
    assert series["UNIT"].lower() == "percent per annum"
    print("BOJ_METADATA", series["UNIT"], series["FREQUENCY"], flush=True)
    return {
        "BOJ_EFFECTIVE_CALL_RATE:" + f"{str(day)[:4]}-{str(day)[4:6]}-{str(day)[6:]}": (
            Decimal(value),
            "percent_per_annum",
        )
        for day, value in zip(
            series["VALUES"]["SURVEY_DATES"], series["VALUES"]["VALUES"], strict=True
        )
        if value is not None and value != "NA"
    }


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_R15_RATES_LIVE") != "1", reason="explicit statistical API opt-in"
)
def test_actual_official_rates_pipeline(monkeypatch, tmp_path):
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
        owner, other = issuer + "|rates-owner", issuer + "|rates-other"

        def now():
            with psycopg.connect(reader) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        def grant(source, approved):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    trading=False,
                    redistribution=False,
                    evidence="private statistical API fixture; not operating entitlement",
                )
                return conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]

        grants = {source: grant(source, True) for source in ("ecb", "boj")}
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            clock = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            sid, _ = create_session(conn, owner, issuer, clock + timedelta(hours=1))
            other_sid, _ = create_session(conn, other, issuer, clock + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with TestClient(create_app(), base_url="https://testserver") as api:
            assert api.get(PATH).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", sid)

            def read(source, **params):
                response = api.get(PATH, params={"source_id": source, "limit": 30, **params})
                assert response.status_code == 200
                return response.json()["data"]

            before = now()
            results = {}
            inputs = {}
            with selection_browser(
                monkeypatch,
                tmp_path,
                sid,
                label="RATES_ACTUAL",
                script="r15-official.mjs",
                stage_timeout=100,
            ) as check:
                check("EMPTY", [{"ids": ["ECB_DFR", "BOJ_EFFECTIVE_CALL_RATE"], "expected": []}])
                for task in ("ecb_dfr", "boj_effective"):
                    source = TASKS[task].source
                    observer = Once(task)
                    stamps = []

                    def clock(stamps=stamps):
                        stamp = datetime.now(UTC)
                        stamps.append(stamp)
                        return stamp

                    with httpx.Client(
                        transport=observer, trust_env=False, follow_redirects=False
                    ) as client:

                        def run(task=task, client=client, clock=clock):
                            return poll_once(
                                market,
                                task,
                                lambda permit: fetch_release(task, client, permit, clock=clock),
                            )

                        outcome = run()
                        assert outcome == "stored", f"{task} failed: {outcome}"
                        assert observer.calls == 1 and observer.wire.complete
                        assert run() == "not_due" and observer.calls == 1
                    raw = bytes(observer.wire.raw)
                    digest = hashlib.sha256(raw).hexdigest()
                    receipt = stamps[-1]
                    assert len(stamps) == 2 and before < receipt <= now()
                    expected = original_values(task, raw)
                    assert expected
                    print(
                        "R15_RATES_WIRE",
                        task,
                        len(raw),
                        digest,
                        receipt.isoformat(),
                        len(expected),
                        flush=True,
                    )
                    with psycopg.connect(reader) as conn:
                        records = conn.execute(
                            "SELECT event_uid,actual,unit,released_at,first_seen_at,available_at,"
                            "revision,provenance FROM indicators.event_calendar WHERE source_id=%s",
                            (source,),
                        ).fetchall()
                    assert len(records) == len(expected)
                    for key, actual, unit, released, first, available, revision, proof in records:
                        assert (actual, unit) == expected[key]
                        assert released is None and first == available == receipt and revision == 1
                        assert proof["response_sha256"] == digest
                        assert proof["permission_version"] == grants[source]
                    assert read(source, as_of=before.isoformat()) == []
                    rows = read(source)
                    assert [r["event_key"] for r in rows] == sorted(expected, reverse=True)[:30]
                    for row in rows:
                        value, unit = expected[row["event_key"]]
                        assert (
                            Decimal(row["actual"]) if row["actual"] is not None else None
                        ) == value
                        assert row["unit"] == unit
                        assert row["rate_date_role"] == "observation_date"
                        assert row["rate_kind"] == (
                            "market_effective_rate" if source == "boj" else "policy_rate"
                        )
                        assert row["rate_effective_date"] is row["released_at"] is None
                        assert row["response_sha256"] == digest
                        assert row["capture_permission_version"] == grants[source]
                    results[source] = rows
                    inputs[task] = (raw, observer.media)
                    check(
                        source.upper() + "_ACTUAL",
                        [{"source": source, "expected": rows}],
                        refresh=True,
                    )

                # A later source can fill the unfiltered page; both remain accessible by source.
                check("ECB_STILL_ACCESSIBLE", [{"source": "ecb", "expected": results["ecb"]}])
                first_cutoff = now()

                # Replayed original bytes only, no additional provider traffic.
                def due(task):
                    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                        conn.execute(
                            "UPDATE ops.official_poll_slots "
                            "SET next_requested_at=clock_timestamp() "
                            "WHERE task_id=%s",
                            (task,),
                        )

                def replay(task, raw, media):
                    due(task)
                    with httpx.Client(
                        transport=httpx.MockTransport(
                            lambda _: httpx.Response(
                                200, content=raw, headers={"content-type": media}
                            )
                        ),
                        trust_env=False,
                    ) as client:
                        return poll_once(
                            market,
                            task,
                            lambda permit: fetch_release(task, client, permit, clock=now),
                        )

                for task, (raw, media) in inputs.items():
                    assert replay(task, raw, media) == "stored"
                    assert read(TASKS[task].source) == results[TASKS[task].source]
                # Synthetic correction deliberately changes a value in the isolated test
                # only. Do not represent this as an observed provider revision.
                latest = results["ecb"][0]
                day = latest["rate_reference_date"]
                changed = Decimal(latest["actual"]) + Decimal("0.123")
                corrected = (
                    f"KEY,TIME_PERIOD,OBS_VALUE,UNIT,UNIT_MULT\n{ECB_KEY},{day},{changed},PCPA,0\n"
                ).encode()
                assert replay("ecb_dfr", corrected, "text/csv") == "stored"
                rows = read("ecb")
                assert rows[0]["event_key"] == latest["event_key"] and rows[0]["revision"] == 2
                assert Decimal(rows[0]["actual"]) == changed
                assert rows[0]["response_sha256"] == hashlib.sha256(corrected).hexdigest()
                assert read("ecb", as_of=first_cutoff.isoformat()) == results["ecb"]
                check(
                    "ECB_SYNTHETIC_CORRECTION", [{"source": "ecb", "expected": rows}], refresh=True
                )
                api.cookies.set("__Host-autoaxe-sid", other_sid)
                assert read("ecb") == read("boj") == []
                api.cookies.set("__Host-autoaxe-sid", sid)
                grant("ecb", False)
                assert read("ecb", as_of=first_cutoff.isoformat()) == []
                assert read("boj") == results["boj"]
                check(
                    "ECB_REVOKED",
                    [{"source": "ecb", "expected": []}],
                    resync="authorization_changed",
                )
                check("BOJ_UNAFFECTED", [{"source": "boj", "expected": results["boj"]}])
                # Historical official rows retain original capture version on a fresh
                # storage approval; no claim that they were collected under the new grant.
                fresh = grant("ecb", True)
                assert fresh != grants["ecb"]
                assert read("ecb")[0]["capture_permission_version"] == grants["ecb"]
                check(
                    "ECB_REAPPROVED",
                    [{"source": "ecb", "expected": read("ecb")}],
                    resync="authorization_changed",
                )
                grant("boj", False)
                grant("ecb", False)
                assert read("ecb") == read("boj") == []
                check(
                    "ALL_REVOKED", [{"source": "", "expected": []}], resync="authorization_changed"
                )
            with psycopg.connect(app) as conn:
                revoke(conn, sid)
            assert api.get(PATH).status_code == 401
            print(
                "R15_RATES_ACTUAL_PIPELINE_PASS; two GETs; fixture replay/correction labelled",
                flush=True,
            )
