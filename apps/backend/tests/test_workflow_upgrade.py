"""Populated 0028 mode ledger and 0031 control registry upgrade to head."""

import secrets
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg.types.json import Jsonb
from sqlalchemy import URL, create_engine
from test_workflow_core import event, graph_data
from test_workflow_db import IMAGE, OWNER, SCOPES
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import Graph, evaluate
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision


def legacy_state(state):
    raw = state.model_dump(mode="json")
    # The 0028 implementation predates cycles, per-source watermarks and
    # group-member state; its JSON shape is intentionally reconstructed here.
    raw.pop("cycle")
    raw.pop("watermarks")
    for memory in raw["memory"].values():
        for key in (
            "members",
            "group_snapshot",
            "group_refs",
            "last_sample_at",
            "baseline_refs",
            "loop_invocation",
            "loop_seen_refs",
        ):
            memory.pop(key)
    for intent in raw["emitted"]:
        intent.pop("reset_epoch")
    return raw


def legacy_result(result):
    raw = result.model_dump(mode="json")
    raw["state"] = legacy_state(result.state)
    raw.pop("source_quality_ok")
    for node in raw["nodes"].values():
        node.pop("selected_port")
    for intent in raw["new_intents"]:
        intent.pop("reset_epoch")
    return raw


@pytest.mark.integration
def test_populated_workflow_0028_upgrade(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    migration = Path(__file__).resolve().parents[1] / "alembic.ini"
    real_upgrade = command.upgrade
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )

        def older_dry_run(config, revision):
            db = (
                config.attributes["connection"]
                .exec_driver_sql("SELECT current_database()")
                .scalar_one()
            )
            old = {"autoaxe_dry_run": "0028_workflow_core", "autoaxe_app": "0031_workflow_inbox"}
            real_upgrade(config, old.get(db, revision))

        with monkeypatch.context() as m:
            m.setattr(command, "upgrade", older_dry_run)
            passwords = provision(admin, migration)

        def dsn(db):
            user = db + "_runtime"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES),
            )
        data = graph_data()
        data["reset_policy"]["business_days"] = 5
        graph = Graph.model_validate(data)
        with psycopg.connect(app) as conn:
            store.save_definition(conn, OWNER, graph, 0)
        payload = store.Imported(graph=graph, groups=())
        payload_json = payload.model_dump(mode="json")
        payload_hash = canonical_sha256(payload_json)
        old_results = {}
        for run_id, completed in (("legacy-pending", False), ("legacy-completed", True)):
            with psycopg.connect(app) as conn:
                conn.execute(
                    "INSERT INTO control.run_imports "
                    "(run_id,owner_ref,workflow_id,workflow_version,payload,payload_hash,status) "
                    "VALUES (%s,%s,%s,1,%s,%s,'reserved')",
                    (run_id, OWNER, graph.workflow_id, Jsonb(payload_json), payload_hash),
                )
            with psycopg.connect(dry) as conn:
                state = store.import_run(conn, OWNER, run_id, payload)
                first = evaluate(graph, state, event(0))
                frames = [(event(0), first)]
                if completed:
                    ack = {
                        "generation": first.refresh_requests[0].generation,
                        "status": "completed",
                    }
                    second_event = event(1, refresh=ack)
                    frames.append((second_event, evaluate(graph, first.state, second_event)))
                for e, result in frames:
                    raw = e.model_dump(mode="json")
                    saved = legacy_result(result)
                    old_results[(run_id, e.event_id)] = saved
                    conn.execute(
                        "INSERT INTO workflow.evaluations"
                        "(run_id,event_id,evaluation_seq,input_hash,input,result) "
                        "VALUES (%s,%s,%s,%s,%s,%s)",
                        (
                            run_id,
                            e.event_id,
                            result.state.evaluation_seq,
                            canonical_sha256(raw),
                            Jsonb(raw),
                            Jsonb(saved),
                        ),
                    )
                    for intent in saved["new_intents"]:
                        conn.execute(
                            "INSERT INTO workflow.intents VALUES (%s,%s,%s,%s,%s)",
                            (
                                run_id,
                                intent["intent_id"],
                                intent["node_id"],
                                result.state.evaluation_seq,
                                Jsonb(intent),
                            ),
                        )
                last = frames[-1][1].state
                conn.execute(
                    "UPDATE workflow.runs SET state=%s,evaluation_seq=%s WHERE run_id=%s",
                    (Jsonb(legacy_state(last)), last.evaluation_seq, run_id),
                )
            with psycopg.connect(app) as conn:
                conn.execute(
                    "UPDATE control.run_imports SET status='imported',"
                    "imported_at=clock_timestamp() "
                    "WHERE run_id=%s",
                    (run_id,),
                )
        with psycopg.connect(app) as conn:
            prior = conn.execute("SELECT * FROM control.run_imports ORDER BY run_id").fetchall()
            prior_defs = conn.execute("SELECT * FROM control.workflow_versions").fetchall()
        for db in ("autoaxe_app", "autoaxe_dry_run"):
            url = URL.create(
                "postgresql+psycopg",
                username=db + "_migration",
                password=passwords[db + "_migration"],
                database=db,
                host=opts["host"],
                port=int(opts["port"]),
            )
            engine = create_engine(url, connect_args={"options": "-c role=" + db + "_owner"})
            try:
                with engine.begin() as connection:
                    cfg = Config(str(migration))
                    cfg.attributes["connection"] = connection
                    real_upgrade(cfg, "head")
            finally:
                engine.dispose()
        with psycopg.connect(app) as conn:
            assert (
                conn.execute("SELECT * FROM control.run_imports ORDER BY run_id").fetchall()
                == prior
            )
            assert conn.execute("SELECT * FROM control.workflow_versions").fetchall() == prior_defs
            assert conn.execute(
                "SELECT count(*) FROM control.run_reference_releases"
            ).fetchone() == (0,)
            assert conn.execute(
                "SELECT count(*) FROM control.workflow_version_archives"
            ).fetchone() == (0,)
        with psycopg.connect(dry) as conn:
            rows = conn.execute(
                "SELECT run_id,event_id,result FROM workflow.evaluations"
            ).fetchall()
            assert {(row[0], row[1]): row[2] for row in rows} == old_results
            assert conn.execute(
                "SELECT run_id,status FROM workflow.refresh_generations ORDER BY run_id"
            ).fetchall() == [("legacy-completed", "legacy_closed"), ("legacy-pending", "pending")]
            assert conn.execute("SELECT reset_epoch FROM workflow.intents").fetchone() == (0,)
            assert conn.execute(
                "SELECT activation_id,action_ordinal,payload_hash FROM workflow.intents"
            ).fetchone() == (None, None, None)
            assert conn.execute("SELECT count(*) FROM workflow.clock_schedules").fetchone() == (0,)
        with psycopg.connect(app) as conn:
            digest = store.check_import(conn, OWNER, "legacy-pending")
        with psycopg.connect(dry) as conn:
            assert store.clock_status(conn, OWNER, "legacy-pending", digest).status == "manual"
            legacy = store.read_run(conn, OWNER, "legacy-pending", digest)
            assert legacy.pending and legacy.cycle is None
            generation = next(iter(legacy.pending.values())).generation
            store.stage_fixture_refresh(
                conn, OWNER, "legacy-pending", digest, generation, "completed", event(1)
            )
        with psycopg.connect(dry) as conn:
            consumed = store.consume_fixture_refresh(
                conn, OWNER, "legacy-pending", digest, generation
            )
            assert not consumed.new_intents and not consumed.state.pending
            assert consumed.state.cycle is not None
            assert conn.execute("SELECT count(*) FROM workflow.intents").fetchone() == (1,)
            assert conn.execute(
                "SELECT status FROM workflow.refresh_generations WHERE run_id='legacy-pending'"
            ).fetchone() == ("canceled",)
        with psycopg.connect(app) as conn:
            digest = store.check_import(conn, OWNER, "legacy-completed")
        with psycopg.connect(dry) as conn:
            saved = store.read_run(conn, OWNER, "legacy-completed", digest)
            assert len(saved.emitted) == 1
            replay = store.commit_evaluation(conn, OWNER, "legacy-completed", digest, event(0))
            assert replay.state.evaluation_seq == 1
            assert conn.execute("SELECT count(*) FROM workflow.intents").fetchone() == (1,)
