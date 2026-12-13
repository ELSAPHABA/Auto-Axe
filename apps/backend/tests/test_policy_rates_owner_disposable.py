"""R05: source-bound policy rates and reviewed decisions in disposable PG17."""

import os
import secrets
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from r15_selection_browser import selection_browser
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.adapters.official_documents import capture_boj
from autoaxe.adapters.official_releases import ECB_KEY
from autoaxe.application.document_scheduler import Scan, save_scan
from autoaxe.application.official_poll import TASKS, fetch_release, poll_once
from autoaxe.domain.calendars import EventRevision, PolicyReviewEvidence
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.policy_rates import rate_identity
from autoaxe.domain.reviewed_documents import PolicyDecision
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.document_store import candidate_payload, promote_review, record_review
from autoaxe.infrastructure.event_store import persist_event, require_event_permission
from autoaxe.infrastructure.market_store import PermissionDenied, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
BOJ = "https://www.boj.or.jp/en/mopo/mpmdeci/state_2026/k261126a.htm"
EVIDENCE = "R05 synthetic isolated fixture only"


@pytest.mark.integration
def test_policy_rates_review_and_owner_pit(monkeypatch, tmp_path):
    browser_enabled = os.getenv("AUTOAXE_R15_OFFICIAL_BROWSER") == "1"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    monkeypatch.setenv("AUTOAXE_FRED_API_KEY", "fixture-only-not-a-real-credential")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(24), dbname="postgres"
    ) as pg:
        address = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **address, dbname="postgres", user=pg.username, password=pg.password
        )
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")

        def dsn(db, role):
            return psycopg.conninfo.make_conninfo(
                **address, dbname=db, user=role, password=passwords[role]
            )

        writer = dsn("autoaxe_market", "autoaxe_market_runtime")
        reader = dsn("autoaxe_market", "autoaxe_market_read")
        app = dsn("autoaxe_app", "autoaxe_app_runtime")

        def now():
            with psycopg.connect(reader) as conn:
                return conn.execute("SELECT clock_timestamp()").fetchone()[0]

        def grant(source, approved=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    redistribution=False,
                    trading=False,
                    evidence=EVIDENCE,
                )

        for source in ("fred", "boj", "boe", "ecb", "fed"):
            grant(source)
        payloads = {
            "fred_lower": {"observations": [{"date": "2026-11-26", "value": "3.5"}]},
            "fred_upper": {"observations": [{"date": "2026-11-26", "value": "3.75"}]},
            "boe_rate": b"DATE,IUDBEDR\n26 Nov 2026,4.0\n",
            "ecb_dfr": f"KEY,TIME_PERIOD,OBS_VALUE\n{ECB_KEY},2026-11-26,2.0\n".encode(),
            "boj_effective": {
                "STATUS": 200,
                "NEXTPOSITION": None,
                "PARAMETER": {"DB": "FM01"},
                "RESULTSET": [
                    {
                        "SERIES_CODE": "STRDCLUCON",
                        "UNIT": "percent per annum",
                        "FREQUENCY": "DAILY",
                        "VALUES": {"SURVEY_DATES": [20261126], "VALUES": [0.72]},
                    }
                ],
            },
        }
        for task, payload in payloads.items():

            def response(req, task=task, payload=payload):
                assert str(req.url).split("?", 1)[0] == TASKS[task].url
                if isinstance(payload, bytes):
                    return httpx.Response(
                        200, content=payload, headers={"content-type": "text/csv"}
                    )
                return httpx.Response(200, json=payload)

            with httpx.Client(transport=httpx.MockTransport(response), trust_env=False) as client:
                assert (
                    poll_once(
                        writer,
                        task,
                        lambda permit, task=task: fetch_release(task, client, permit, clock=now),
                    )
                    == "stored"
                )

        def capture(low, high):
            raw = (
                "<p>Bank of Japan adopted the guideline for market operations.</p>"
                "<p>The Bank will encourage the uncollateralized overnight call rate "
                f"to be at around {low} to {high} percent.</p>"
            ).encode()
            with (
                httpx.Client(
                    transport=httpx.MockTransport(
                        lambda _: httpx.Response(
                            200, stream=httpx.ByteStream(raw), headers={"content-type": "text/html"}
                        )
                    ),
                    trust_env=False,
                ) as client,
                psycopg.connect(writer) as conn,
            ):
                version = require_event_permission(conn, "boj")
                item = capture_boj(
                    client,
                    BOJ,
                    lambda: require_event_permission(conn, "boj"),
                    clock=now,
                )
                save_scan(conn, "boj", Scan("2026", item), version)
                assert isinstance(item.candidate, PolicyDecision)
                return item.candidate

        candidate = capture("0.5", "0.75")
        assert candidate.effective_date is None
        legacy = candidate.model_dump(mode="json")
        legacy.pop("effective_date")
        legacy.pop("capture_id")
        assert candidate_payload(candidate) == legacy
        candidate = PolicyDecision.model_validate(
            candidate.model_dump() | {"effective_date": "2026-11-27"}
        )
        with psycopg.connect(writer) as conn:
            with pytest.raises(PermissionDenied, match="independent policy review"):
                persist_event(
                    conn,
                    EventRevision(
                        "BOJ_POLICY_TARGET_LOWER:2026-11-26",
                        "boj",
                        None,
                        None,
                        candidate.first_seen_at,
                        candidate.first_seen_at,
                        "0.5",
                        None,
                        None,
                        "percent",
                        1,
                        BOJ,
                    ),
                )
        before_review = now()

        def review_and_promote(policy):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                rid = record_review(
                    conn,
                    policy,
                    expected_hash=canonical_sha256(candidate_payload(policy)),
                    reviewer_ref="fixture reviewer",
                    evidence_ref=EVIDENCE,
                )
            with psycopg.connect(writer) as conn:
                assert promote_review(conn, rid) == "promoted"
                assert promote_review(conn, rid) == "duplicate"
            return rid

        def reject_conflicting_proof(rid):
            with psycopg.connect(writer) as conn:
                proof = PolicyReviewEvidence(
                    rid,
                    canonical_sha256(candidate_payload(candidate)),
                    candidate.document_sha256,
                    candidate.effective_date,
                )
                with pytest.raises(PermissionDenied, match="policy review candidate mismatch"):
                    persist_event(
                        conn,
                        EventRevision(
                            "BOJ_POLICY_TARGET_LOWER:2026-11-26",
                            "boj",
                            None,
                            None,
                            candidate.first_seen_at,
                            now(),
                            "99",
                            None,
                            None,
                            "percent",
                            1,
                            BOJ,
                            policy_review=proof,
                        ),
                    )

        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|r05-owner"
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )
        with psycopg.connect(app) as conn:
            session, _ = create_session(conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1))
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with TestClient(create_app(), base_url="https://testserver") as api, ExitStack() as stack:
            path = "/api/v1/dashboard/official-events"
            assert api.get(path).status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)

            def read(**params):
                result = api.get(path, params={"limit": 100, **params})
                assert result.status_code == 200, result.text
                return {row["event_key"]: row for row in result.json()["data"]}

            check = (
                stack.enter_context(
                    selection_browser(
                        monkeypatch,
                        tmp_path,
                        session,
                        label="OFFICIAL_RATES",
                        script="r15-official.mjs",
                        stage_timeout=100,
                    )
                )
                if browser_enabled
                else lambda *a, **kw: None
            )
            ids = ["BOE_BANK_RATE", "BOJ_EFFECTIVE_CALL_RATE", "BOJ_POLICY_TARGET", "ECB_DFR"]

            def snapshot(previous=None):
                return read_snapshot(
                    session, "official-rates-fixture", touch=False, previous=previous
                )

            def stage(name, data, **kwargs):
                check(
                    name,
                    [
                        {
                            "expected": list(data.values()),
                            "ids": ids if name == "OBSERVATIONS" else [],
                        }
                    ],
                    **kwargs,
                )

            observations = read()
            assert len(observations) == 5
            assert not any("BOJ_POLICY_TARGET" in key for key in observations)
            before = snapshot()
            stage("OBSERVATIONS", observations)
            rid = review_and_promote(candidate)
            reject_conflicting_proof(rid)
            first_cutoff = now()
            first = read()
            assert len(first) == 7
            assert len(read(as_of=before_review.isoformat())) == 5
            target = first["BOJ_POLICY_TARGET_LOWER:2026-11-26"]
            assert target["rate_kind"] == "target_lower"
            assert target["rate_date_role"] == "decision_date"
            assert target["rate_effective_date"] == "2026-11-27"
            assert target["policy_review_id"] == rid
            assert target["policy_document_sha256"] == candidate.document_sha256
            assert target["released_at"] is None
            for key in (
                "FED_TARGET_LOWER",
                "FED_TARGET_UPPER",
                "BOE_BANK_RATE",
                "ECB_DFR",
                "BOJ_EFFECTIVE_CALL_RATE",
            ):
                event = first[key + ":2026-11-26"]
                assert event["rate_date_role"] == "observation_date"
                assert event["rate_effective_date"] is event["released_at"] is None
                assert event["policy_review_id"] is None
            assert (
                first["BOJ_EFFECTIVE_CALL_RATE:2026-11-26"]["rate_kind"] == "market_effective_rate"
            )
            assert first["BOJ_EFFECTIVE_CALL_RATE:2026-11-26"]["actual"] == "0.72"
            reviewed = snapshot(before)
            assert changes(before, reviewed)[0].startswith("event: market.refresh")
            stage("REVIEWED", first, refresh=True)
            corrected = capture("0.5", "0.8")
            correction_id = review_and_promote(corrected)
            revised = read()
            assert revised["BOJ_POLICY_TARGET_UPPER:2026-11-26"]["actual"] == "0.8"
            assert revised["BOJ_POLICY_TARGET_LOWER:2026-11-26"]["revision"] == 2
            assert (
                revised["BOJ_POLICY_TARGET_LOWER:2026-11-26"]["policy_review_id"] == correction_id
            )
            assert revised["BOJ_POLICY_TARGET_LOWER:2026-11-26"]["rate_effective_date"] is None
            assert read(as_of=first_cutoff.isoformat()) == first
            latest = snapshot(reviewed)
            assert changes(reviewed, latest)[0].startswith("event: market.refresh")
            stage("REVISED", revised, refresh=True)
            grant("boj", False)
            assert read(source_id="boj") == {}
            assert read(source_id="boj", as_of=first_cutoff.isoformat()) == {}
            assert "authorization_changed" in changes(latest, snapshot(latest))[0]
            stage("BOJ_REVOKED", read(), resync="authorization_changed")

        with psycopg.connect(reader) as conn:
            assert conn.execute("SELECT count(*) FROM indicators.event_calendar").fetchone()[0] == 9


def test_rate_identity_rejects_wrong_source_or_unit():
    now = datetime(2026, 12, 8, tzinfo=UTC)
    event = EventRevision(
        "BOJ_EFFECTIVE_CALL_RATE:2026-11-26",
        "boj",
        None,
        None,
        now,
        now,
        "0.72",
        None,
        None,
        "percent_per_annum",
        1,
        BOJ,
    )
    assert rate_identity(event).kind == "market_effective_rate"
    assert rate_identity(replace(event, source_id="fred")) is None
    assert rate_identity(replace(event, unit="percent")) is None
