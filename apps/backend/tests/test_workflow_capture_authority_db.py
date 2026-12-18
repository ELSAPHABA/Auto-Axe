"""Disposable PG17 proof of the Refresh writer's current source-version check."""

import secrets
from pathlib import Path

import psycopg
import pytest
from test_workflow_db import IMAGE, OWNER, ROOT, SCOPES
from test_workflow_market_ingress import market_graph
from test_workflow_mixed_clock_db import lifecycle_owner
from testcontainers.postgres import PostgresContainer

from autoaxe.application import workflow_refresh as dispatch
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.entrypoints.market_poll_cli import SCOPES as POLL_SCOPES
from autoaxe.entrypoints.workflow_capture_cli import run_once
from autoaxe.infrastructure import workflow_market as market
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import gate, set_permission


@pytest.mark.integration
def test_capture_refresh_writer_checks_current_version_after_approved_snapshot(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    sid, source, scope = "UST_10Y", "yfinance", "yahoo-treasury"
    request = "approved-refresh"
    old_run, new_run = "stale-refresh-binding", "current-refresh-binding"
    graph = market_graph()
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = f"{db}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        market_admin = psycopg.conninfo.make_conninfo(admin, dbname="autoaxe_market")
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(app) as conn:
            store.save_definition(conn, OWNER, graph, 0)

        def approve(evidence):
            with psycopg.connect(market_admin) as conn:
                set_permission(
                    conn,
                    source,
                    approved=True,
                    evidence=evidence,
                    fetch=True,
                    storage=True,
                    trading=True,
                )

        def approvals():
            with psycopg.connect(market_admin) as conn:
                row = conn.execute(
                    "SELECT to_jsonb(r) FROM catalog.source_registry r WHERE source_id=%s",
                    (source,),
                ).fetchone()[0]
                versions = dict(
                    conn.execute(
                        "SELECT permission_version,definition FROM catalog.permission_versions "
                        "WHERE source_id=%s ORDER BY permission_version",
                        (source,),
                    ).fetchall()
                )
                return row, versions

        def check_version(conn, version):
            for action in ("fetch", "storage", "trading"):
                current = gate(conn, sid, action)
                assert (current["source_id"], current["permission_version"]) == (source, version)

        def queued_work():
            # Keep the job queue and its slots separate from historical dispatch receipts.
            with psycopg.connect(writer) as conn:
                return (
                    conn.execute(
                        "SELECT id::text,kind,owner_ref,input_ref,status,attempt,lease_token,"
                        "finished_at FROM ops.jobs ORDER BY id"
                    ).fetchall(),
                    conn.execute(
                        "SELECT series_id,last_slot,last_enqueued_at FROM ops.poll_slots "
                        "ORDER BY series_id"
                    ).fetchall(),
                    conn.execute(
                        "SELECT aggregate_id,event_type,envelope->'payload' FROM ops.outbox "
                        "ORDER BY event_id"
                    ).fetchall(),
                    conn.execute(
                        "SELECT (SELECT count(*) FROM ops.poll_circuits),"
                        "(SELECT count(*) FROM ops.job_attempts),"
                        "(SELECT count(*) FROM market.observations)"
                    ).fetchone(),
                )

        def admissions():
            with psycopg.connect(writer) as conn:
                return dict(
                    conn.execute(
                        "SELECT request_hash,receipt FROM ops.workflow_refresh_admissions"
                    ).fetchall()
                )

        approve("disposable-refresh-binding-original")
        old_grant, old_versions = approvals()
        old_version = old_grant["permission_version"]
        assert old_grant["permission_status"] == "approved"
        assert all(
            old_grant[k] for k in ("enabled", "allow_fetch", "allow_storage", "allow_trading")
        )
        assert queued_work() == ([], [], [], (0, 0, 0)) and admissions() == {}
        actual_preview = market.preview
        read = []

        def preview_then_rotate(conn, payload, run_id):
            result = actual_preview(conn, payload, run_id)
            assert run_id == result.run_id == old_run and not read
            assert result.approval_hash == graph.approval_hash() and not result.complete
            [point] = result.points
            assert (point.series_id, point.status, point.reason, point.value) == (
                sid,
                "unknown",
                "no_committed_observation",
                None,
            )
            assert dispatch.eligible(point, frozenset(POLL_SCOPES[scope]))
            assert point.permission_version == old_version
            assert conn.execute(
                "SELECT current_setting('transaction_isolation'),"
                "current_setting('transaction_read_only'),current_user"
            ).fetchone() == ("repeatable read", "on", "autoaxe_market_read")
            snapshot = conn.execute(
                "SELECT pg_backend_pid(),pg_current_snapshot()::text"
            ).fetchone()
            check_version(conn, old_version)
            approve("disposable-refresh-binding-rotated")
            with psycopg.connect(reader) as fresh:
                current = actual_preview(fresh, payload, run_id)
                assert fresh.execute("SELECT pg_backend_pid()").fetchone()[0] != snapshot[0]
                assert not current.complete
                [new_point] = current.points
                assert new_point == point.model_copy(update={"permission_version": old_version + 1})
                check_version(fresh, old_version + 1)
            check_version(conn, old_version)
            assert (
                conn.execute("SELECT pg_backend_pid(),pg_current_snapshot()::text").fetchone()
                == snapshot
            )
            read.append((point, result.snapshot_hash, result.as_of))
            return result

        def pending(owner, run):
            response = owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": run,
                    "workflow_id": graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": graph.approval_hash(),
                },
            )
            assert response.status_code == 200 and response.json()["evaluation_seq"] == 0
            path = ROOT + f"/dry-runs/{run}/market-captures/{request}"
            queued = owner.post(path, params={"refresh": True})
            assert queued.status_code == 200
            assert queued.json()["status"] == "queued" and queued.json()["refresh_requested"]
            assert queued.json()["manifest"] is None and not queued.json()["dispatches"]
            with psycopg.connect(app) as conn:
                digest = store.check_import(conn, OWNER, run)
            return path, canonical_sha256(["workflow-refresh-v1", run, request, digest, sid])

        def worker():
            return run_once(
                app,
                dry,
                reader,
                "capture-authorization-fixture",
                dispatch_dsn=writer,
                poll_scope=scope,
            )

        def read_receipt(owner, path):
            response = owner.get(path)
            assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
            return response.json()

        with lifecycle_owner(monkeypatch, app=app, dry=dry, reader=reader) as owner:
            path, stale_key = pending(owner, old_run)
            with monkeypatch.context() as stale:
                stale.setattr(market, "preview", preview_then_rotate)
                assert worker() == "captured"

            [(point, snapshot_hash, as_of)] = read
            current_grant, current_versions = approvals()
            assert current_grant == {
                **old_grant,
                "permission_version": old_version + 1,
                "evidence_ref": "disposable-refresh-binding-rotated",
                "verified_at": current_grant["verified_at"],
            }
            assert current_versions == {**old_versions, old_version + 1: current_grant}
            blocked = {
                "series_id": sid,
                "source_id": source,
                "permission_version": old_version,
                "mapping_version": point.mapping_version,
                "decision": "blocked",
                "job_id": None,
            }
            first = read_receipt(owner, path)
            assert first["status"] == "captured" and first["refresh_requested"]
            assert first["dispatches"] == [blocked] and first["reason"] is None
            manifest = first["manifest"]
            assert manifest["complete"] is False and manifest["snapshot_hash"] == snapshot_hash
            assert manifest["points"] == [point.model_dump(mode="json", exclude={"value"})]
            assert first["manifest_hash"] == canonical_sha256(manifest)
            assert manifest["as_of"] == as_of.isoformat().replace("+00:00", "Z")
            assert admissions() == {stale_key: blocked}
            assert queued_work() == ([], [], [], (0, 0, 0))
            same = owner.post(path, params={"refresh": True})
            assert same.status_code == 200 and same.json() == first
            assert worker() == "idle"
            assert read_receipt(owner, path) == first and admissions() == {stale_key: blocked}
            assert queued_work() == ([], [], [], (0, 0, 0))

            # Separate Run avoids the real five-second per-Run interval. No
            # collector is started; the positive control stops at one queued job.
            current_path, new_key = pending(owner, new_run)
            assert new_key != stale_key and worker() == "waiting"
            second = read_receipt(owner, current_path)
            assert second["status"] == "queued" and second["manifest"] is None
            [scheduled] = second["dispatches"]
            job_id = scheduled["job_id"]
            assert job_id and scheduled == {
                **blocked,
                "permission_version": old_version + 1,
                "decision": "scheduled",
                "job_id": job_id,
            }
            assert admissions() == {stale_key: blocked, new_key: scheduled}
            jobs, slots, outbox, effects = queued_work()
            assert jobs == [
                (job_id, "collect", "poll:" + source, {"series_id": sid}, "queued", 0, None, None)
            ]
            assert len(slots) == 1 and slots[0][0] == sid
            assert outbox == [
                (job_id, "job.status.changed", {"job_id": job_id, "status": "queued"})
            ]
            assert effects == (0, 0, 0)
            same = owner.post(current_path, params={"refresh": True})
            assert same.status_code == 200 and same.json() == second
            assert read_receipt(owner, path) == first
            assert queued_work() == (jobs, slots, outbox, effects)
            assert admissions() == {stale_key: blocked, new_key: scheduled}
            assert approvals() == (current_grant, current_versions)

        with psycopg.connect(dry) as conn:
            assert conn.execute(
                "SELECT run_id,permission_version,decision,job_id::text "
                "FROM workflow.market_capture_dispatches ORDER BY run_id"
            ).fetchall() == [
                (new_run, old_version + 1, "scheduled", job_id),
                (old_run, old_version, "blocked", None),
            ]
            assert conn.execute(
                "SELECT run_id,manifest_hash FROM workflow.market_capture_refs"
            ).fetchall() == [(old_run, first["manifest_hash"])]
            assert conn.execute(
                "SELECT (SELECT count(*) FROM workflow.evaluations),"
                "(SELECT count(*) FROM workflow.intents),"
                "(SELECT count(*) FROM workflow.committed_condition_history)"
            ).fetchone() == (0, 0, 0)
