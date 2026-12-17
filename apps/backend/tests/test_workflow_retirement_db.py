"""Disposable PostgreSQL coverage for the complete Workflow retirement advisory."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.pq import TransactionStatus
from test_workflow_core import child_graph, event
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from testcontainers.postgres import PostgresContainer

from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure import workflow_lifecycle as lifecycle
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
def test_complete_retirement_advisory_includes_unlisted_pins(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    monkeypatch.setenv("AUTOAXE_BFF_POOL_ENABLED", "false")
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def runtime(db):
            user = db + "_runtime"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, mode = runtime("autoaxe_app"), runtime("autoaxe_dry_run")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", mode)
        limited = OTHER + "-write-only"
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            for who, scopes in [(OWNER, SCOPES), (OTHER, SCOPES), (limited, '["workflows:write"]')]:
                c.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'strategy_editor',%s::jsonb)",
                    (who, scopes),
                )
        graph = child_graph()
        path = ROOT + "/workflows/" + graph.workflow_id
        refs = path + "/references"
        run_id = "unlisted-retirement-pin"
        imported_id = "z-imported-retirement-pin"
        released_id = "b-released-retirement-pin"
        unrelated = graph.model_copy(update={"workflow_id": "unrelated-retirement-fixture"})
        foreign = graph.model_copy(update={"workflow_id": "foreign-retirement-fixture"})
        reservation_path = ROOT + "/run-reservations"
        with psycopg.connect(app) as c:
            for version in range(1, 102):
                store.save_definition(
                    c, OWNER, graph.model_copy(update={"workflow_version": version}), version - 1
                )
            for who, definition in ((OWNER, unrelated), (OTHER, foreign)):
                store.save_definition(c, who, definition, 0)
                store.reserve_run(
                    c,
                    who,
                    "a-" + definition.workflow_id,
                    definition.workflow_id,
                    1,
                    definition.approval_hash(),
                )
            expires = datetime.now(UTC) + timedelta(hours=1)
            sessions = {
                who: create_session(c, who, ISSUER, expires) for who in (OWNER, OTHER, limited)
            }

        api = create_app()

        def client(who=None):
            result = TestClient(api, base_url=ORIGIN)
            if who is not None:
                sid, csrf = sessions[who]
                result.cookies.set(SESSION_COOKIE, sid)
                result.cookies.set(CSRF_COOKIE, csrf)
                result.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
            return result

        def snapshot():
            # Exclude routine authentication timestamps; compare entire business rows.
            tables = {
                "autoaxe_app": (
                    "identity.user_grants",
                    *(
                        "control." + t
                        for t in (
                            "workflows",
                            "workflow_versions",
                            "workflow_references",
                            "workflow_drafts",
                            "workflow_draft_revisions",
                            "workflow_draft_child_refs",
                            "workflow_version_archives",
                            "run_imports",
                            "run_reference_releases",
                        )
                    ),
                ),
                "autoaxe_dry_run": (
                    "workflow.runs",
                    "workflow.evaluations",
                    "workflow.intents",
                    "workflow.stop_audit",
                ),
                "autoaxe_market": ("market.series_versions", "market.observations", "ops.jobs"),
            }
            state = {}
            for db, names in tables.items():
                with psycopg.connect(admin, dbname=db) as c:
                    for name in names:
                        state[name] = c.execute(
                            sql.SQL(
                                "SELECT to_jsonb(rec) FROM {} AS rec ORDER BY to_jsonb(rec)::text"
                            ).format(sql.Identifier(*name.split(".")))
                        ).fetchall()
            return state

        empty = {"data": [], "next_cursor": None}

        def pins(viewer, workflow_id=graph.workflow_id, **query):
            response = viewer.get(
                reservation_path, params={"blocking_workflow_id": workflow_id, **query}
            )
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
            return response.json()

        def seed_stopped_import(viewer, id_, *, record_evaluation=False):
            definition = graph.model_copy(update={"workflow_version": 2})
            response = viewer.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": id_,
                    "workflow_id": graph.workflow_id,
                    "workflow_version": 2,
                    "approval_hash": definition.approval_hash(),
                },
            )
            assert response.status_code == 200
            if record_evaluation:
                sample = event(0)
                sample = sample.model_copy(
                    update={
                        "observations": tuple(
                            o for o in sample.observations if o.series_id == "signal"
                        )
                    }
                )
                evaluated = viewer.post(
                    ROOT + f"/dry-runs/{id_}/evaluate", json=sample.model_dump(mode="json")
                )
                assert evaluated.status_code == 200
                receipt = evaluated.json()
                assert receipt["state"]["evaluation_seq"] == 1
                assert receipt["nodes"]["out"]["effective"] == "TRUE"
                assert not receipt["new_intents"] and not receipt["refresh_requests"]
            assert viewer.post(ROOT + f"/dry-runs/{id_}/stop").status_code == 200

        def release_pin(viewer, id_, status):
            response = viewer.post(reservation_path + f"/{id_}/release")
            assert response.status_code == 200 and response.json()["status"] == status

        archive_denial = "latest or referenced workflow version cannot be archived"

        def roll_back_release_with_archive_waiter(viewer, pinned_page, before):
            definition = graph.model_copy(update={"workflow_version": 2})
            with (
                psycopg.connect(app) as holder,
                psycopg.connect(app) as waiter,
                psycopg.connect(app, autocommit=True) as observer,
            ):
                reservation, payload = lifecycle.lock_reservation(holder, OWNER, imported_id)
                assert reservation.status == "imported" and payload.graph == definition
                with psycopg.connect(mode) as mode_check:
                    provisional = lifecycle.release_locked(
                        holder, mode_check, OWNER, reservation, payload
                    )
                assert holder.info.transaction_status == TransactionStatus.INTRANS
                assert provisional.status == "released" and provisional.released_at is not None
                assert holder.execute(
                    "SELECT disposition,released_at FROM control.run_reference_releases "
                    "WHERE run_id=%s",
                    (imported_id,),
                ).fetchone() == ("released", provisional.released_at)
                # Fresh owner GET does not take the registry lock and sees only the committed pin.
                assert pins(viewer) == pinned_page
                assert snapshot() == before

                holder_pid, waiter_pid = holder.info.backend_pid, waiter.info.backend_pid
                assert holder_pid != waiter_pid
                # Mirror the existing API's statement guard on this test-owned connection.
                waiter.execute("SET LOCAL statement_timeout='5s'")
                with ThreadPoolExecutor(max_workers=1) as executor:
                    competing = executor.submit(
                        store.archive_version, waiter, OWNER, graph.workflow_id, 2
                    )
                    try:
                        deadline = monotonic() + 4
                        while monotonic() < deadline:
                            pending = observer.execute(
                                "SELECT EXISTS(SELECT 1 FROM pg_locks w JOIN pg_locks h ON "
                                "(w.database,w.classid,w.objid,w.objsubid)="
                                "(h.database,h.classid,h.objid,h.objsubid) "
                                "WHERE w.pid=%s AND h.pid=%s AND w.locktype='advisory' "
                                "AND h.locktype='advisory' AND NOT w.granted AND h.granted "
                                "AND h.pid=ANY(pg_blocking_pids(w.pid)))",
                                (waiter_pid, holder_pid),
                            ).fetchone()
                            if pending == (True,):
                                break
                            assert not competing.done(), "archive completed before release rollback"
                            sleep(0.02)
                        else:
                            pytest.fail(
                                "did not observe the real archive waiting on the release lock"
                            )
                        assert not competing.done()
                    finally:
                        holder.rollback()
                    with pytest.raises(store.Conflict, match=archive_denial):
                        competing.result(timeout=5)
                    waiter.rollback()
                assert holder.info.transaction_status == TransactionStatus.IDLE

        def history_view(viewer):
            result = []
            for suffix in ("/detail", "/evaluations"):
                response = viewer.get(ROOT + "/dry-runs/" + imported_id + suffix)
                assert (
                    response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
                )
                result.append(response.json())
            return result

        with client(OWNER) as owner, client(OTHER) as other, client(limited) as write_only:
            # Earlier unrelated and already released rows must not consume a filtered page.
            seed_stopped_import(owner, released_id)
            release_pin(owner, released_id, "released")
            before = snapshot()
            assert pins(owner) == empty
            assert pins(owner, foreign.workflow_id) == pins(owner, "unknown-workflow") == empty
            assert pins(other) == pins(other, "unknown-workflow") == empty
            assert [r["run_id"] for r in pins(other, foreign.workflow_id)["data"]] == [
                "a-" + foreign.workflow_id
            ]
            for viewer in (write_only, client()):
                assert (
                    viewer.get(
                        reservation_path, params={"blocking_workflow_id": graph.workflow_id}
                    ).status_code
                    == 401
                )
            for invalid in ("", "bad/id", "x" * 129):
                assert (
                    owner.get(
                        reservation_path, params={"blocking_workflow_id": invalid}
                    ).status_code
                    == 422
                )
            clear = owner.get(refs)
            assert clear.status_code == 200 and clear.headers["Cache-Control"] == "no-store"
            assert clear.json()["retirement_blocked"] is False
            assert other.get(refs).status_code == 404 and write_only.get(refs).status_code == 401
            assert TestClient(api, base_url=ORIGIN).get(refs).status_code == 401
            assert snapshot() == before

            # A reservation for v1 was created after the successful advisory.
            with psycopg.connect(app) as c:
                store.reserve_run(c, OWNER, run_id, graph.workflow_id, 1, graph.approval_hash())
            pinned = snapshot()
            conflict = owner.delete(path, params={"expected_version": 101})
            assert conflict.status_code == 409
            assert conflict.json()["error"]["reason"] == "definition has pinned references"
            response = owner.get(refs)
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
            view = response.json()
            assert view["truncated"] is True
            assert [v["version"] for v in view["versions"]] == list(range(101, 1, -1))
            assert all(not v["blocked"] for v in view["versions"])
            assert not view["incoming"] and not view["draft_incoming"]
            assert view["retirement_blocked"] is True
            assert snapshot() == pinned

            seed_stopped_import(owner, imported_id, record_evaluation=True)
            listed = snapshot()
            default = owner.get(reservation_path)
            assert default.status_code == 200 and default.headers["Cache-Control"] == "no-store"
            rows = default.json()["data"]
            assert [(r["run_id"], r["status"]) for r in rows] == [
                ("a-" + unrelated.workflow_id, "reserved"),
                (released_id, "released"),
                (run_id, "reserved"),
                (imported_id, "imported"),
            ]
            assert pins(owner, limit=1) == {"data": rows[2:3], "next_cursor": run_id}
            assert pins(owner, limit=1, after=released_id) == {
                "data": rows[2:3],
                "next_cursor": run_id,
            }
            assert pins(owner, limit=1, after=run_id) == {"data": rows[3:], "next_cursor": None}
            assert pins(owner, after=imported_id) == pins(other) == empty
            assert [r["workflow_version"] for r in pins(owner)["data"]] == [1, 2]
            assert snapshot() == listed

            # Separately authorized fixture release; the new GET never changes a reservation.
            release_pin(owner, run_id, "abandoned")
            imported_page = {"data": rows[3:], "next_cursor": None}
            assert pins(owner) == imported_page
            assert owner.get(refs).json()["retirement_blocked"] is True
            before_rollback = snapshot()
            original_detail, original_history = history_view(owner)
            definition = graph.model_copy(update={"workflow_version": 2})
            assert original_detail["definition"] == {
                "data": definition.model_dump(mode="json"),
                "approval_hash": definition.approval_hash(),
            }
            assert original_detail["reservation_status"] == "imported"
            assert original_detail["definition_archived"] is False
            assert original_detail["state"]["stopped"] is True
            assert original_detail["state"]["run_id"] == imported_id
            assert len(original_history["data"]) == 1
            assert original_history["data"][0]["state"]["evaluation_seq"] == 1
            assert original_history["data"][0] == original_detail["latest"]

            archive = path + "/versions/2"
            roll_back_release_with_archive_waiter(owner, imported_page, before_rollback)
            assert pins(owner) == imported_page
            blocked = owner.delete(archive)
            assert (
                blocked.status_code == 409 and blocked.json()["error"]["reason"] == archive_denial
            )
            assert owner.get(path, params={"version": 2}).json() == original_detail["definition"]
            assert history_view(owner) == [original_detail, original_history]
            assert snapshot() == before_rollback

            release_pin(owner, imported_id, "released")
            released = snapshot()
            tombstones = "control.run_reference_releases"
            assert {table for table in released if released[table] != before_rollback[table]} == {
                tombstones
            }
            new_tombstones = [
                row[0] for row in released[tombstones] if row not in before_rollback[tombstones]
            ]
            assert len(released[tombstones]) == len(before_rollback[tombstones]) + 1
            assert len(new_tombstones) == 1
            assert (new_tombstones[0]["run_id"], new_tombstones[0]["disposition"]) == (
                imported_id,
                "released",
            )
            assert pins(owner) == empty
            assert owner.delete(archive).status_code == 204
            assert owner.get(path, params={"version": 2}).status_code == 404
            latest = graph.model_copy(update={"workflow_version": 101})
            latest_response = owner.get(path)
            assert latest_response.status_code == 200
            assert latest_response.json() == {
                "data": latest.model_dump(mode="json"),
                "approval_hash": latest.approval_hash(),
            }
            assert history_view(owner) == [
                {**original_detail, "reservation_status": "released", "definition_archived": True},
                original_history,
            ]
            cleared = snapshot()
            archives = "control.workflow_version_archives"
            assert {table for table in cleared if cleared[table] != released[table]} == {archives}
            assert [
                (row[0]["workflow_id"], row[0]["workflow_version"]) for row in cleared[archives]
            ] == [(graph.workflow_id, 2)]
            assert owner.get(refs).json()["retirement_blocked"] is False
            stale = owner.delete(path, params={"expected_version": 100})
            assert stale.status_code == 409
            assert stale.json()["error"]["reason"] == "concurrent definition change"
            assert snapshot() == cleared
            assert owner.delete(path, params={"expected_version": 101}).status_code == 204
            assert owner.get(path).status_code == 404
            assert pins(owner) == empty
            retired = owner.get(refs).json()
            assert retired["versions"][0]["archived"] is True
            # Retiring never overwrites immutable revisions or deletes history.
            after = snapshot()
            assert after["control.workflows"] != cleared["control.workflows"]
            for table in after.keys() - {"control.workflows"}:
                assert after[table] == cleared[table], table
