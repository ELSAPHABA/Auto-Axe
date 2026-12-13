"""Real CN browser/mTLS/review -> private PG17/BFF/Chromium; synthetic upstream only."""

import csv
import io
import os
import secrets
import subprocess
import time
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from r15_selection_browser import selection_browser
from test_scrape_broker_mtls import running_broker
from testcontainers.postgres import PostgresContainer

from autoaxe.adapters.authorized_dashboard import changes, read_snapshot
from autoaxe.application.scrape_broker import archive_needed, promote_reviewed, schedule_due
from autoaxe.domain.fedwatch import ARCHIVE_SID, ARCHIVE_SOURCE, SID, SOURCE, validate_candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.fedwatch_status import status as fedwatch_status
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import PermissionDenied, gate, set_permission
from autoaxe.infrastructure.sessions import create_session

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
EVIDENCE = "R15 FedWatch isolated synthetic only"


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_R15_FEDWATCH_BROWSER") != "1", reason="explicit fixture opt-in"
)
def test_r15_fedwatch_browser(monkeypatch, tmp_path):
    python = (
        ROOT / "apps/scraper/.venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    assert python.is_file(), "scraper fixture virtualenv required"
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "5")
    monkeypatch.syspath_prepend(str(ROOT / "apps/scraper/src"))
    archive = import_module("autoaxe_scraper.fedwatch_archive")
    worker = import_module("autoaxe_scraper.worker")
    today = datetime.now(UTC).date()
    dates = [(today + timedelta(days=10 + 42 * i)).isoformat() for i in range(8)]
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

        market, reader = dsn("autoaxe_market", "runtime"), dsn("autoaxe_market", "read")
        app = dsn("autoaxe_app", "runtime")
        issuer = "https://idp.example.test/realms/fixture"
        owner, other = issuer + "|fedwatch-owner", issuer + "|fedwatch-other"

        def grant(source, series, approved=True):
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                set_permission(
                    conn,
                    source,
                    approved=approved,
                    fetch=approved,
                    storage=approved,
                    trading=False,
                    redistribution=False,
                    evidence=EVIDENCE,
                )
                version = conn.execute(
                    "SELECT permission_version FROM catalog.source_registry WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]
                if approved:
                    conn.execute(
                        """INSERT INTO ops.scrape_adapter_grants
                        (source_id,permission_version,adapter_version,schema_version,mapping_versions,
                         interval_seconds,evidence_ref) VALUES (%s,%s,1,1,%s,%s,%s)""",
                        (
                            source,
                            version,
                            Jsonb({series: 1}),
                            900 if source == SOURCE else 3600,
                            EVIDENCE,
                        ),
                    )
                return version

        direct_version = grant(SOURCE, SID)
        grant(ARCHIVE_SOURCE, ARCHIVE_SID)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            for subject in (owner, other):
                conn.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                    (subject,),
                )
        with psycopg.connect(app) as conn:
            session, _ = create_session(conn, owner, issuer, datetime.now(UTC) + timedelta(hours=1))
            other_session, _ = create_session(
                conn, other, issuer, datetime.now(UTC) + timedelta(hours=1)
            )
        monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", owner)
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)

        def snap(previous=None):
            return read_snapshot(session, "fedwatch-fixture", touch=False, previous=previous)

        def expected(hike, cut=0):
            result = []
            for i, day in enumerate(dates):
                hold = 100 - cut - hike - i
                bands = [(375, 400, hold), (400, 425, hike + i)]
                if cut:
                    bands.insert(0, (350, 375, cut))
                result.append(
                    {
                        "meeting_date": day,
                        "cut": str(cut),
                        "hold": str(hold),
                        "hike": str(hike + i),
                        "probabilities": [
                            {"lower_bp": low, "upper_bp": high, "probability": str(p)}
                            for low, high, p in bands
                        ],
                    }
                )
            return result

        def card(meetings=None, archive_selected=False):
            return {
                "id": SID,
                "source": "FedWatch Tracker · GitHub fallback"
                if archive_selected
                else "CME FedWatch",
                "meetings": meetings,
                "archiveDay": today.isoformat() if archive_selected else None,
            }

        def schedule(source):
            with psycopg.connect(market) as conn:
                assert schedule_due(conn, source) == "scheduled", source

        def advance_due(source):
            # Change only a disposable test schedule/cooldown, not provider clock.
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                conn.execute(
                    "UPDATE ops.scrape_schedule SET next_due_at=clock_timestamp()"
                    "-interval '1 second' WHERE source_id=%s",
                    (source,),
                )
                conn.execute(
                    "UPDATE ops.poll_circuits SET retry_at=clock_timestamp()"
                    "-interval '1 second' WHERE source_id=%s",
                    (source,),
                )

        def pending(source, series, meetings):
            with psycopg.connect(market) as conn:
                job, digest, submitted, payload = conn.execute(
                    """SELECT j.id,r.result_hash,r.submitted_at,r.payload
                    FROM ops.scrape_jobs j JOIN ops.scrape_results r ON r.job_id=j.id
                    WHERE j.source_id=%s AND j.status='quarantined'""",
                    (source,),
                ).fetchone()
                with pytest.raises(PermissionDenied, match="independent review"):
                    promote_reviewed(conn, str(job))
            candidate = payload["candidates"][0]
            validate_candidate(
                candidate, submitted.date(), archive=source == ARCHIVE_SOURCE, received=submitted
            )
            assert candidate["series_id"] == series and candidate["source_event_at"] is None
            assert candidate["value"] == meetings[0]["hike"]
            assert candidate["details"]["meetings"] == [
                {"meeting_date": m["meeting_date"], "probabilities": m["probabilities"]}
                for m in meetings
            ]
            return job, digest, submitted

        def review(capture, series):
            job, digest, submitted = capture
            with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                for _ in range(100):
                    reviewed = min(
                        datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0]
                    )
                    if reviewed >= submitted:
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail("fixture review clock skew")
                conn.execute(
                    """INSERT INTO ops.scrape_reviews
                    (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                    VALUES (%s,%s,'checked','isolated-fixture-reviewer',%s,%s,%s)""",
                    (job, digest, EVIDENCE, Jsonb({series: "percent"}), reviewed),
                )
            with psycopg.connect(market) as conn:
                assert promote_reviewed(conn, str(job)) == "promoted"
                assert promote_reviewed(conn, str(job)) == "duplicate"

        broker_dir, web_dir = tmp_path / "broker", tmp_path / "web"
        broker_dir.mkdir()
        web_dir.mkdir()
        path = "/api/v1/dashboard/authorized/"
        with (
            running_broker(broker_dir, market) as (_, cert, key, _, _, port),
            TestClient(create_app(), base_url="https://testserver") as api,
            selection_browser(monkeypatch, web_dir, session, label="FEDWATCH") as check,
        ):
            client = worker.TLSBroker(
                "127.0.0.1", port, str(broker_dir / "ca.pem"), str(cert), str(key)
            )

            def direct(mode):
                subprocess.run(
                    [
                        str(python),
                        str(ROOT / "apps/scraper/tests/fedwatch_worker_fixture.py"),
                        mode,
                        str(port),
                        str(broker_dir),
                        str(direct_version),
                    ],
                    env={k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")},
                    check=True,
                    timeout=150,
                )

            def archive_capture(meetings):
                history = io.StringIO()
                writer = csv.writer(history)
                writer.writerow(archive.HEADER)
                for meeting in meetings:
                    for p in meeting["probabilities"]:
                        band = f"{p['lower_bp']}-{p['upper_bp']}" + (
                            " (Current)" if p["lower_bp"] == 375 else ""
                        )
                        writer.writerow(
                            [
                                today,
                                meeting["meeting_date"],
                                band,
                                p["probability"],
                                "",
                                "",
                                "",
                                "",
                                "",
                                "",
                                "",
                            ]
                        )
                raw = history.getvalue().encode()
                # Validate the actual synthetic wire shape before sending it
                # through the independent worker and broker.
                assert archive.parse_history(raw, today=today)["value"] == meetings[0]["hike"]
                calls = []

                def download(name, *, permit):
                    permit()
                    calls.append(name)
                    assert name == archive.HISTORY
                    return raw

                with monkeypatch.context() as patch:
                    patch.setenv("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED", "1")
                    patch.setattr(archive, "download", download)
                    assert worker.run_once(client, ARCHIVE_SOURCE) == "quarantined"
                assert calls == [archive.HISTORY]
                return pending(ARCHIVE_SOURCE, ARCHIVE_SID, meetings)

            def history(series, meetings, *, revision, cutoff=None):
                response = api.get(
                    path + "market/" + series,
                    params={"as_of": cutoff.isoformat()} if cutoff else {},
                )
                assert response.status_code == 200, series
                body = response.json()
                assert body["meta"]["source_id"] == (SOURCE if series == SID else ARCHIVE_SOURCE)
                assert body["meta"]["unit"] == "percent"
                assert len(body["data"]) == 1
                point = body["data"][0]
                assert point["revision"] == revision and point["quality"] == "manual_checked"
                assert point["source_event_at"] is None and point["value"] == meetings[0]["hike"]
                details = point["fedwatch"]
                assert details["meetings"] == meetings
                assert (details["current_lower_bp"], details["current_upper_bp"]) == (375, 400)
                if series == ARCHIVE_SID:
                    assert (
                        details["snapshot_date"] == today.isoformat()
                        and details["archive_format"] == "csv"
                    )
                    assert (
                        details["captured_at"] is None
                        and point["event_key"] == "archive:" + today.isoformat()
                    )
                else:
                    assert details["snapshot_date"] is None and details["archive_format"] is None
                    assert datetime.fromisoformat(details["captured_at"]) <= datetime.fromisoformat(
                        point["received_at"]
                    )
                    assert point["event_key"].startswith("review:")

            assert api.get(path + "snapshot").status_code == 401
            api.cookies.set("__Host-autoaxe-sid", session)
            check("EMPTY", [card()])
            empty = snap()
            with psycopg.connect(market) as conn:
                assert schedule_due(conn, ARCHIVE_SOURCE) == "not_due"
            schedule(SOURCE)
            direct("rate_limit")
            with psycopg.connect(market) as conn:
                assert archive_needed(conn)
                assert conn.execute(
                    "SELECT reason,retry_at>clock_timestamp() FROM ops.poll_circuits "
                    "WHERE source_id=%s",
                    (SOURCE,),
                ).fetchone() == ("http_429", True)
            schedule(ARCHIVE_SOURCE)
            first = expected(10, 5)
            capture = archive_capture(first)
            check("ARCHIVE_QUARANTINED", [card()])
            assert api.get(path + "market/" + ARCHIVE_SID).json()["data"] == []
            review(capture, ARCHIVE_SID)
            check("ARCHIVE_PUBLISHED", [card(first, True)], invalidations=[ARCHIVE_SID])
            archived = snap(empty)
            assert archived.replay == ((ARCHIVE_SID, 1),)
            history(ARCHIVE_SID, first, revision=1)

            advance_due(ARCHIVE_SOURCE)
            schedule(ARCHIVE_SOURCE)
            second = expected(12, 5)
            capture = archive_capture(second)
            check("REVISION_QUARANTINED", [card(first, True)])
            review(capture, ARCHIVE_SID)
            check("ARCHIVE_REVISED", [card(second, True)], invalidations=[(ARCHIVE_SID, 2)])
            revised = snap(archived)
            assert revised.replay == ((ARCHIVE_SID, 2),)
            history(ARCHIVE_SID, first, revision=1, cutoff=archived.snapshot.meta.as_of)
            history(ARCHIVE_SID, second, revision=2)

            advance_due(SOURCE)
            schedule(SOURCE)
            direct("ok")
            primary = expected(7)
            capture = pending(SOURCE, SID, primary)
            with psycopg.connect(market) as conn:
                assert archive_needed(conn)
            check("DIRECT_QUARANTINED", [card(second, True)])
            assert api.get(path + "market/" + SID).json()["data"] == []
            review(capture, SID)
            check("DIRECT_RECOVERED", [card(primary)], invalidations=[SID])
            recovered = snap(revised)
            assert recovered.replay == ((SID, 1),)
            history(SID, primary, revision=1)
            history(ARCHIVE_SID, second, revision=2)
            for series in (SID, ARCHIVE_SID):
                before = api.get(
                    path + "market/" + series,
                    params={"as_of": empty.snapshot.meta.as_of.isoformat()},
                )
                assert before.status_code == 200 and before.json()["data"] == []
            with psycopg.connect(market) as conn:
                assert not archive_needed(conn) and schedule_due(conn, ARCHIVE_SOURCE) == "not_due"
            with psycopg.connect(market) as conn:
                assert all(
                    item["latest_checked_receipt"]["integrity_verified"]
                    for item in fedwatch_status(conn)["sources"]
                )
            with psycopg.connect(market) as conn:
                for series in (SID, ARCHIVE_SID):
                    for action in ("trading", "redistribution"):
                        with pytest.raises(PermissionDenied):
                            gate(conn, series, action)
            api.cookies.set("__Host-autoaxe-sid", other_session)
            denied = api.get(path + "snapshot")
            assert denied.status_code == 200 and denied.json()["data"] == []
            for series in (SID, ARCHIVE_SID):
                assert api.get(path + "market/" + series).status_code == 403
            api.cookies.set("__Host-autoaxe-sid", session)
            grant(SOURCE, SID, False)
            check("DIRECT_REVOKED", [card(second, True)], resync="authorization_changed")
            revoked = snap(recovered)
            assert "authorization_changed" in changes(recovered, revoked)[0]
            assert api.get(path + "market/" + SID).status_code == 403
            history(ARCHIVE_SID, second, revision=2)
            grant(ARCHIVE_SOURCE, ARCHIVE_SID, False)
            check("ALL_REVOKED", [card()], resync="authorization_changed")
            assert api.get(path + "market/" + ARCHIVE_SID).status_code == 403
        print("R15_FEDWATCH_DB_API_BROWSER_PASS", flush=True)
