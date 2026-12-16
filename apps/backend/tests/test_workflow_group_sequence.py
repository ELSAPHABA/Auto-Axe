"""Committed group conditions replay only verified, immutable price references."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.errors import DivisionByZero, InsufficientPrivilege
from psycopg.types.json import Jsonb
from test_workflow_core import edge, graph_data, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OTHER, OWNER, ROOT, SCOPES
from test_workflow_intraday_market import NOW, REFERENCE, group, price
from test_workflow_mixed_children import tree as mixed_tree
from test_workflow_mixed_preview import definitions as mixed_definitions
from test_workflow_mixed_preview import mixed_graph
from testcontainers.postgres import PostgresContainer

from autoaxe.domain import workflow_group_clock as group_clock
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.domain.stock_groups import GroupPolicy
from autoaxe.domain.workflow_calendar import XNYS_VERSION, new_cycle
from autoaxe.domain.workflow_core import Graph, Memory, RunState, supports_committed_group
from autoaxe.entrypoints import workflow_mixed_clock_cli as mixed_cli
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import workflow_group_sequence as sequence
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_sequence as mixed_sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.jobs import enqueue
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput


def pinned_graph(definition, policy):
    pin = dict(
        group_id=definition.group_id,
        group_version=definition.version,
        group_checksum=definition.checksum(),
        policy_checksum=policy.checksum(),
    )
    return Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "committed-group",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "cross",
                    "group_condition",
                    **pin,
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                    trigger="cross_up",
                ),
                node(
                    "reverse",
                    "group_condition",
                    **pin,
                    metric="GROUP_AVG_RETURN",
                    threshold="2",
                    trigger="reverse_down",
                    reversal="1",
                ),
                node("members", "group_member_condition", **pin, threshold="1", aggregation="ALL"),
                node("latch", "latch", hits=2, expires_seconds=60),
                node("out", "condition_result"),
            ],
            "edges": [edge("cross", "latch"), edge("latch", "out")],
        }
    )


def test_group_clock_expiry_and_session_reset_do_not_promote_conditions():
    definition = group()
    policy = GroupPolicy(
        as_of=NOW,
        reference_at=REFERENCE,
        session_id="2026-11-25",
        max_age_seconds=10,
        max_skew_seconds=5,
    )
    graph = pinned_graph(definition, policy)
    state = RunState(
        run_id="clock-unit",
        evaluation_seq=5,
        evaluation_at=NOW,
        cycle=new_cycle(NOW, 1, XNYS_VERSION),
        memory={
            "cross": Memory(last_value="2", last_ref="a" * 64),
            "latch": Memory(hits=2, armed=False, expires=NOW + timedelta(seconds=3)),
        },
    )
    assert not group_clock.needed(graph, state, NOW + timedelta(seconds=2), invalidate=False)
    expired = group_clock.transition(graph, state, NOW + timedelta(seconds=3), invalidate=False)
    assert expired.state.memory["cross"] == state.memory["cross"]
    assert expired.state.memory["latch"] == Memory(armed=False)
    assert expired.nodes["latch"].reason == "group_clock_latch_expired"
    assert (
        not expired.source_quality_ok and not expired.new_intents and not expired.refresh_requests
    )
    assert all(n.effective != "TRUE" and not n.input_refs for n in expired.nodes.values())
    lost = group_clock.transition(graph, expired.state, NOW + timedelta(seconds=4), invalidate=True)
    assert not lost.state.memory
    assert not group_clock.needed(graph, lost.state, NOW + timedelta(seconds=5), invalidate=True)
    assert state.cycle is not None
    reset = group_clock.transition(graph, lost.state, state.cycle.last_close, invalidate=True)
    assert reset.state.reset_epoch == 1
    assert not reset.state.memory and not reset.state.watermarks
    assert all(n.reason == "clock_reset" for n in reset.nodes.values())


@pytest.mark.integration
def test_manual_group_version_gap_after_checkpoint_pg17(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    monkeypatch.setattr(sequence, "CHECKPOINT_INTERVAL", 2)
    simulated = NOW
    original_snapshot = sequence.market_snapshot

    def snapshot(conn):
        original_snapshot(conn)
        return simulated

    monkeypatch.setattr(sequence, "market_snapshot", snapshot)
    definition = group()
    policy = GroupPolicy(
        as_of=NOW,
        reference_at=REFERENCE,
        session_id="2026-11-25",
        max_age_seconds=10,
        max_skew_seconds=5,
    )
    graph = pinned_graph(definition, policy)
    run_id = "manual-group-gap"
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, definition, 0)
            store.save_definition(c, OWNER, graph, 0)
            sid, csrf = create_session(c, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        owner = TestClient(create_app(), base_url=ORIGIN)
        owner.cookies.set("__Host-autoaxe-sid", sid)
        owner.cookies.set("__Host-autoaxe-csrf", csrf)
        owner.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
        response = owner.post(
            ROOT + "/dry-runs",
            json={
                "run_id": run_id,
                "workflow_id": graph.workflow_id,
                "workflow_version": 1,
                "approval_hash": graph.approval_hash(),
            },
        )
        assert response.status_code == 200, response.text
        path = ROOT + f"/dry-runs/{run_id}/group-sequence/"
        body = policy.model_dump(mode="json")
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c, SOURCE, approved=True, evidence="manual-gap-fixture", fetch=True, storage=True
            )

        def write_pair(nvda, qld, at):
            with (
                psycopg.connect(writer) as w,
                psycopg.connect(admin, dbname="autoaxe_market") as a,
            ):
                for symbol, value in (("NVDA", nvda), ("QLD", qld)):
                    candidate = price(symbol, value, at)
                    ingest(w, candidate)
                    w.execute(
                        "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                        "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                        "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                        (candidate.series_id, simulated),
                    )
                w.commit()
                for symbol in ("NVDA", "QLD"):
                    a.execute(
                        "UPDATE market.observations SET ingested_at=%s "
                        "WHERE series_id=%s AND source_event_at=%s",
                        (at + timedelta(milliseconds=1), f"{symbol}_REGULAR_PRICE", at),
                    )

        def quote(nvda, qld):
            nonlocal simulated
            simulated += timedelta(seconds=1)
            write_pair(nvda, qld, simulated - timedelta(milliseconds=100))

        def append(key, ordinal):
            response = owner.post(path + key, json=body)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["ordinal"] == ordinal and result["execution_allowed"] is False
            assert owner.get(path + key).json() == result
            return result

        def history():
            with psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT frame,frame_hash,result_hash FROM workflow.committed_group_history "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (run_id,),
                ).fetchall()

        write_pair("100", "50", REFERENCE - timedelta(seconds=2))
        quote("100", "50")
        first = append("first", 1)
        quote("100", "50")
        second = append("second", 2)
        with psycopg.connect(dry) as c:
            assert sequence.read_anchor(c, run_id, 2) is not None
        before = history()
        quote("102", "51")  # committed but not evaluated by this Run
        quote("103", "51.5")
        discontinuous = append("gap", 3)
        assert discontinuous["nodes"]["cross"]["effective"] == "UNKNOWN"
        assert discontinuous["nodes"]["latch"]["hits"] == 0
        after = history()
        assert after[:2] == before
        assert after[2][0]["discontinuity"] is True
        assert owner.post(path + "gap", json=body).json() == discontinuous
        assert history() == after
        quote("100", "50")
        assert append("recover-low", 4)["nodes"]["cross"]["effective"] == "FALSE"
        quote("102", "51")
        resumed = append("recover-cross", 5)
        assert resumed["nodes"]["cross"]["effective"] == "TRUE"
        assert resumed["nodes"]["latch"]["hits"] == 1
        assert owner.get(path + "first").json() == first
        assert owner.get(path + "second").json() == second


@pytest.mark.integration
def test_reference_only_group_sequence_pg17(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    simulated = NOW
    original_snapshot = sequence.market_snapshot

    def snapshot(conn):
        original_snapshot(conn)
        return simulated

    monkeypatch.setattr(sequence, "market_snapshot", snapshot)
    definition = group()
    policy = GroupPolicy(
        as_of=NOW,
        reference_at=REFERENCE,
        session_id="2026-11-25",
        max_age_seconds=10,
        max_skew_seconds=5,
    )
    graph = pinned_graph(definition, policy)
    assert supports_committed_group(graph)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = db + "_" + role
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, dry = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", dry)
        monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            for who in (OWNER, OTHER):
                c.execute(
                    "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                    "VALUES (%s,'strategy_editor',%s::jsonb)",
                    (who, SCOPES.replace("]", ',"indicators:read"]')),
                )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, definition, 0)
            store.save_definition(c, OWNER, graph, 0)
            sessions = {
                who: create_session(c, who, ISSUER, datetime.now(UTC) + timedelta(hours=1))
                for who in (OWNER, OTHER)
            }

        def client(who):
            c = TestClient(create_app(), base_url=ORIGIN)
            sid, csrf = sessions[who]
            c.cookies.set("__Host-autoaxe-sid", sid)
            c.cookies.set("__Host-autoaxe-csrf", csrf)
            c.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
            return c

        owner, other = client(OWNER), client(OTHER)
        run_id = "group-sequence"
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": run_id,
                    "workflow_id": graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": graph.approval_hash(),
                },
            ).status_code
            == 200
        )
        path = ROOT + f"/dry-runs/{run_id}/group-sequence/"
        body = policy.model_dump(mode="json")
        assert owner.post(path + "denied", json=body).status_code == 403
        assert other.post(path + "denied", json=body).status_code == 403
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c, SOURCE, approved=True, evidence="disposable-sequence", fetch=True, storage=True
            )

        def write(candidate):
            with psycopg.connect(writer) as c:
                oid, _, _ = ingest(c, candidate)
                c.execute(
                    "INSERT INTO ops.collector_health(series_id,status,reason,checked_at) "
                    "VALUES (%s,'healthy','fixture',%s) ON CONFLICT(series_id) "
                    "DO UPDATE SET status='healthy',checked_at=excluded.checked_at",
                    (candidate.series_id, simulated),
                )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE market.observations SET ingested_at=%s WHERE observation_id=%s",
                    (candidate.available_at + timedelta(milliseconds=1), oid),
                )

        write(price("NVDA", "100", REFERENCE - timedelta(seconds=2)))
        write(price("QLD", "50", REFERENCE - timedelta(seconds=2)))

        speed_graph = Graph.model_validate(
            {
                **graph_data(),
                "workflow_id": "committed-speed",
                "reset_policy": {"calendar_version": XNYS_VERSION},
                "nodes": [
                    node(
                        "speed",
                        "group_condition",
                        group_id=definition.group_id,
                        group_version=definition.version,
                        group_checksum=definition.checksum(),
                        policy_checksum=policy.checksum(),
                        metric="GROUP_RETURN_SPEED",
                        threshold="100",
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("speed", "out")],
            }
        )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, speed_graph, 0)
        for speed_run in ("speed-group", "speed-mixed"):
            response = owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": speed_run,
                    "workflow_id": speed_graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": speed_graph.approval_hash(),
                },
            )
            assert response.status_code == 200, response.text
        speed_path = ROOT + "/dry-runs/speed-group/group-sequence/"
        mixed_speed_path = ROOT + "/dry-runs/speed-mixed/mixed-sequence/"
        mixed_speed_body = {
            "policies": [
                {"group_id": definition.group_id, "version": definition.version, "policy": body}
            ]
        }
        speed_results = []

        def append(i):
            response = owner.post(path + f"r{i}", json=body)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["execution_allowed"] is False
            assert result["ordinal"] == i
            assert all(n["value"] is None for n in result["nodes"].values())
            assert owner.get(path + f"r{i}").json() == result
            return result

        recorded = []
        for i, (nvda, qld) in enumerate(
            [("100", "50"), ("102", "51"), ("100", "50"), ("103", "51.5"), ("101", "50.5")], 1
        ):
            simulated += timedelta(seconds=1)
            write(price("NVDA", nvda, simulated - timedelta(milliseconds=100)))
            write(price("QLD", qld, simulated - timedelta(milliseconds=100)))
            recorded.append(append(i))
            # Same actual committed price stream, two independent speed lanes.
            with monkeypatch.context() as speed_patch:
                speed_patch.setattr(sequence, "CHECKPOINT_INTERVAL", 2)
                speed_patch.setattr(mixed_sequence, "CHECKPOINT_INTERVAL", 2)
                speed_patch.setattr(ingress, "market_snapshot", snapshot)
                single = owner.post(speed_path + f"r{i}", json=body)
                combined = owner.post(mixed_speed_path + f"r{i}", json=mixed_speed_body)
                assert single.status_code == 200, single.text
                assert combined.status_code == 200, combined.text
                result = single.json()
                assert (
                    result["nodes"]["speed"]["effective"]
                    == combined.json()["nodes"]["speed"]["effective"]
                )
                if i > 1:
                    assert result["nodes"]["speed"] == combined.json()["nodes"]["speed"]
                assert result["nodes"]["speed"]["value"] is None
                assert owner.get(speed_path + f"r{i}").json() == result
                assert owner.get(mixed_speed_path + f"r{i}").json() == combined.json()
                speed_results.append(result)
        assert [r["nodes"]["speed"]["effective"] for r in speed_results] == [
            "UNKNOWN",
            "TRUE",
            "FALSE",
            "TRUE",
            "FALSE",
        ]
        assert len(speed_results[1]["nodes"]["speed"]["input_refs"]) == 8
        with psycopg.connect(dry) as c:
            raw = c.execute(
                "SELECT frame FROM workflow.committed_group_history "
                "WHERE run_id='speed-group' AND ordinal=2"
            ).fetchone()[0]
            assert raw["speed_prior"]["pairs"]
            for table, run in (
                ("committed_group_anchors", "speed-group"),
                ("committed_mixed_anchors", "speed-mixed"),
            ):
                anchor = c.execute(
                    "SELECT anchor FROM workflow." + table + " WHERE run_id=%s AND ordinal=4",
                    (run,),
                ).fetchone()[0]
                assert anchor["state"]["links"]
                assert anchor["state"]["control"]["memory"]["speed"]["last_value"] is None
        assert recorded[0]["nodes"]["cross"]["effective"] == "UNKNOWN"
        assert recorded[1]["nodes"]["cross"]["effective"] == "TRUE"
        assert recorded[1]["nodes"]["latch"]["hits"] == 1
        assert recorded[2]["nodes"]["reverse"]["effective"] == "TRUE"
        assert recorded[3]["nodes"]["latch"]["hits"] == 2
        assert recorded[3]["nodes"]["out"]["effective"] == "TRUE"
        assert recorded[4]["nodes"]["members"]["effective"] == "TRUE"
        live_path = ROOT + f"/dry-runs/{run_id}/live-view"

        def monitor():
            response = owner.get(live_path)
            assert response.status_code == 200, response.text
            view = response.json()
            assert view["committed_enrolled"] and view["evaluation_seq"] == 0
            assert view["committed"] is None
            return view["committed_group"]

        manual = monitor()
        assert manual["status"] == "manual" and manual["ordinal"] == 5
        assert manual["request_id"] == "r5" and manual["frame_hash"] == recorded[4]["frame_hash"]
        assert "nodes" not in manual and "pairs" not in manual
        assert owner.get(ROOT + f"/dry-runs/{run_id}/detail").json()["committed_enrolled"]
        overview = owner.get(ROOT + "/dry-runs").json()
        assert next(r for r in overview["data"] if r["run_id"] == run_id)["status"] == "COMMITTED"
        assert overview["active_runs"] == 0
        assert other.get(live_path).status_code in (401, 403, 404)
        # Duplicate and gap checks must use the original unchanged price
        # vector, before the separate stateful Interrupt scenario advances it.
        simulated += timedelta(milliseconds=50)
        assert owner.post(path + "duplicate", json=body).status_code == 409
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.collector_health SET status='failed' "
                "WHERE series_id='NVDA_REGULAR_PRICE'"
            )
        simulated += timedelta(seconds=1)
        gap = append(6)
        assert gap["reason"] == "unknown"
        assert not gap["source_quality_ok"]
        assert gap["nodes"]["out"]["effective"] == "UNKNOWN"
        simulated += timedelta(seconds=1)
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE ops.collector_health SET status='healthy',checked_at=%s", (simulated,)
            )
        assert append(7)["reason"] == "unknown"
        # A separate condition-only run uses the same market snapshot for
        # a scalar and two pinned groups, without changing either ledger.
        mixed_groups = mixed_definitions()
        mixed = mixed_graph(mixed_groups, policy)
        with psycopg.connect(app) as c:
            for g in mixed_groups:
                store.save_definition(c, OWNER, g, 0)
            store.save_definition(c, OWNER, mixed, 0)
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": "mixed-run",
                    "workflow_id": mixed.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": mixed.approval_hash(),
                },
            ).status_code
            == 200
        )
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="disposable-mixed",
                fetch=True,
                storage=True,
                trading=True,
            )
        stamp = simulated - timedelta(milliseconds=500)
        write(Candidate("UST_10Y", "mixed-scalar", "4.2", stamp, stamp, stamp))
        # The market outbox commit clock must remain <= the controlled
        # snapshot; change only disposable evidence timestamps.
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                """UPDATE ops.outbox
                   SET envelope=jsonb_set(envelope,'{committed_at}',to_jsonb(%s::text))
                   WHERE aggregate_id='UST_10Y'""",
                (simulated.isoformat(),),
            )
        mixed_path = ROOT + "/dry-runs/mixed-run/mixed-market-preview"
        mixed_body = {
            "policies": [
                {"group_id": g.group_id, "version": g.version, "policy": body} for g in mixed_groups
            ]
        }
        with monkeypatch.context() as patch:
            original_market_snapshot = ingress.market_snapshot

            def mixed_snapshot(c):
                original_market_snapshot(c)
                return simulated

            patch.setattr(ingress, "market_snapshot", mixed_snapshot)
            response = owner.post(mixed_path, json=mixed_body)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["execution_allowed"] is False and result["source_quality_ok"]
            assert result["nodes"]["scalar"]["effective"] == "TRUE"
            assert result["nodes"]["members"]["effective"] == "TRUE"
            assert result["nodes"]["relative"]["effective"] == "FALSE"
            assert all(n["value"] is None for n in result["nodes"].values())
            reversed_body = {"policies": list(reversed(mixed_body["policies"]))}
            assert owner.post(mixed_path, json=reversed_body).json() == result
            assert other.post(mixed_path, json=mixed_body).status_code == 403
            assert (
                owner.post(mixed_path, json={"policies": mixed_body["policies"][:1]}).status_code
                == 409
            )
            sequence_path = ROOT + "/dry-runs/mixed-run/mixed-sequence/"
            first_response = owner.post(sequence_path + "r1", json=mixed_body)
            assert first_response.status_code == 200, first_response.text
            first = first_response.json()
            assert first["ordinal"] == 1 and first["source_quality_ok"]
            assert first["execution_allowed"] is False
            assert owner.get(sequence_path + "r1").json() == first
            assert owner.post(sequence_path + "r1", json=reversed_body).json() == first
            assert owner.get(ROOT + "/dry-runs/mixed-run/detail").json()["committed_enrolled"]
            assert owner.get(ROOT + "/dry-runs/mixed-run/live-view").json()["committed_enrolled"]
            mixed_live = ROOT + "/dry-runs/mixed-run/live-view"

            def mixed_monitor():
                response = owner.get(mixed_live)
                assert response.status_code == 200, response.text
                v = response.json()
                assert v["committed_enrolled"] and v["committed_group"] is None
                assert v["committed"] is None and v["evaluation_seq"] == 0
                return v["committed_mixed"]

            metadata = mixed_monitor()
            assert metadata["status"] == "manual" and metadata["ordinal"] == 1
            assert metadata["frame_hash"] == first["frame_hash"]
            assert (
                "nodes" not in metadata and "scalars" not in metadata and "groups" not in metadata
            )
            assert other.get(mixed_live).status_code in (401, 403, 404)
            assert other.get(sequence_path + "r1").status_code in (401, 403, 404)
            simulated += timedelta(milliseconds=10)
            assert owner.post(sequence_path + "duplicate", json=mixed_body).status_code == 409
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                scalar_hash = c.execute(
                    "SELECT payload_hash FROM market.source_events WHERE series_id='UST_10Y'"
                ).fetchone()[0]
                c.execute(
                    "UPDATE market.source_events SET payload_hash=%s WHERE series_id='UST_10Y'",
                    ("f" * 64,),
                )
            assert owner.post(mixed_path, json=mixed_body).status_code == 409
            assert owner.get(sequence_path + "r1").status_code == 409
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE market.source_events SET payload_hash=%s WHERE series_id='UST_10Y'",
                    (scalar_hash,),
                )
                c.execute(
                    "UPDATE ops.collector_health SET status='failed' WHERE series_id='UST_10Y'"
                )
            unknown = owner.post(mixed_path, json=mixed_body).json()
            assert not unknown["source_quality_ok"]
            assert all(n["effective"] == "UNKNOWN" for n in unknown["nodes"].values())
            gap_response = owner.post(sequence_path + "r2", json=mixed_body)
            assert gap_response.status_code == 200, gap_response.text
            assert gap_response.json()["reason"] == "unknown"
            assert not gap_response.json()["source_quality_ok"]
            assert owner.get(sequence_path + "r1").json() == first
            assert owner.get(sequence_path + "r2").json() == gap_response.json()
            with psycopg.connect(dry) as c:
                stored = c.execute(
                    "SELECT frame FROM workflow.committed_mixed_history "
                    "WHERE run_id='mixed-run' ORDER BY ordinal"
                ).fetchall()
                assert len(stored) == 2
                assert stored[1][0]["scalars"] == {} and stored[1][0]["groups"] == []
                assert "value" not in stored[0][0]["scalars"]["UST_10Y"]
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute("UPDATE workflow.committed_mixed_history SET frame=frame WHERE false")
                with pytest.raises(store.Conflict):
                    store.require_fixture_lane(c, "mixed-run")
            # Extend the actual mixed ledger beyond its former 32-frame cap.
            # Only scalar observations advance; keep the original group prices
            # within their TTL so that the neighboring group test is unaffected.
            with psycopg.connect(app) as c:
                mixed_digest = store.check_import(c, OWNER, "mixed-run")
                mixed_auth = c.execute(
                    "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s",
                    (OWNER,),
                ).fetchone()[0]
            mixed_input = MixedPreviewInput.model_validate(mixed_body)

            def mixed_append(i):
                with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                    return mixed_sequence.replay(
                        c,
                        market,
                        OWNER,
                        "mixed-run",
                        mixed_digest,
                        mixed_auth,
                        f"r{i}",
                        body=mixed_input,
                    )

            for i in range(3, 35):
                simulated += timedelta(milliseconds=20)
                stamp = simulated - timedelta(milliseconds=5)
                write(Candidate("UST_10Y", f"mixed-scalar-{i}", f"4.{i:02}", stamp, stamp, stamp))
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    c.execute(
                        """UPDATE ops.outbox
                           SET envelope=jsonb_set(envelope,'{committed_at}',to_jsonb(%s::text))
                           WHERE aggregate_id='UST_10Y' AND aggregate_version=%s""",
                        (simulated.isoformat(), i - 1),
                    )
                if i == 32:
                    with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                        rolled = mixed_sequence.replay(
                            c,
                            market,
                            OWNER,
                            "mixed-run",
                            mixed_digest,
                            mixed_auth,
                            "r32",
                            body=mixed_input,
                        )
                        c.rollback()
                    with psycopg.connect(dry) as c:
                        assert c.execute(
                            "SELECT count(*) FROM workflow.committed_mixed_anchors "
                            "WHERE run_id='mixed-run'"
                        ).fetchone() == (0,)
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        both = list(pool.map(mixed_append, [32, 32]))
                    assert both[0] == both[1] == rolled
                else:
                    latest_mixed = mixed_append(i)
                    assert latest_mixed.ordinal == i and latest_mixed.source_quality_ok
            assert owner.get(sequence_path + "r32").status_code == 200
            assert owner.get(sequence_path + "r34").json() == latest_mixed.model_dump(mode="json")
            assert owner.get(sequence_path + "r1").json() == first
            with psycopg.connect(dry) as c:
                anchor = c.execute(
                    "SELECT anchor FROM workflow.committed_mixed_anchors WHERE run_id='mixed-run'"
                ).fetchone()[0]
                assert anchor["ordinal"] == 32
                assert anchor["state"]["control"]["evaluation_seq"] == 32
                assert anchor["state"]["control"]["reset_epoch"] == 0
                assert {link["node_id"] for link in anchor["state"]["links"]} == {
                    "scalar",
                    "relative",
                    "members",
                }
                assert any(link["member_id"] is not None for link in anchor["state"]["links"])
                for memory in anchor["state"]["control"]["memory"].values():
                    for item in (memory, *memory["members"].values()):
                        assert all(item[k] is None for k in ("last_value", "baseline", "extreme"))
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute(
                        "UPDATE workflow.committed_mixed_anchors SET anchor=anchor WHERE false"
                    )
                used = {link["ordinal"] for link in anchor["state"]["links"]}
                obsolete = next(i for i in range(3, 32) if i not in used)
                old_ref = c.execute(
                    "SELECT frame FROM workflow.committed_mixed_history "
                    "WHERE run_id='mixed-run' AND ordinal=%s",
                    (obsolete,),
                ).fetchone()[0]["scalars"]["UST_10Y"]
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE market.source_events SET payload_hash=%s WHERE observation_id=%s",
                    ("f" * 64, old_ref["observation_id"]),
                )
            assert owner.get(sequence_path + "r34").status_code == 200
            assert owner.get(sequence_path + "r32").status_code == 409
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE market.source_events SET payload_hash=%s WHERE observation_id=%s",
                    (old_ref["payload_hash"], old_ref["observation_id"]),
                )
            assert owner.get(sequence_path + "r32").status_code == 200
            # Clock reads the live snapshot but writes only a reference-free
            # time transition, preserving the existing checkpoint and frames.
            mixed_clock_once = mixed_cli.run_once

            args = (app, dry, reader, OWNER, "mixed-run")
            saved_time = simulated
            from autoaxe.infrastructure import workflow_mixed_readiness as mixed_readiness

            with pytest.raises(store.Conflict, match="not enrolled"):
                mixed_clock_once(*args, evaluate=True)
            assert mixed_clock_once(*args, enroll=True) == "active"
            assert mixed_clock_once(*args, enroll=True) == "active"
            assert mixed_clock_once(*args, evaluate=True) == "waiting_clock_poll"
            assert mixed_monitor()["status"] == "waiting_clock_poll"
            assert mixed_monitor()["checkpoint_ordinal"] == 32
            assert mixed_clock_once(*args) == "waiting_clock_recovery"
            assert owner.post(sequence_path + "manual-managed", json=mixed_body).status_code == 409
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*args) == "clocked"
            assert mixed_clock_once(*args, evaluate=True) == "idle"
            managed_view = mixed_monitor()
            assert managed_view["status"] == "managed" and managed_view["frame_kind"] == "clock"
            assert all(p["recent"] for p in managed_view["polls"])

            def mixed_latest():
                with psycopg.connect(dry) as c:
                    req, raw = c.execute(
                        "SELECT request_id,frame FROM workflow.committed_mixed_history "
                        "WHERE run_id='mixed-run' ORDER BY ordinal DESC LIMIT 1"
                    ).fetchone()
                response = owner.get(sequence_path + req)
                assert response.status_code == 200, response.text
                return raw, response.json()

            def next_scalar(key, value):
                nonlocal simulated
                simulated += timedelta(milliseconds=20)
                stamp = simulated - timedelta(milliseconds=5)
                write(Candidate("UST_10Y", key, value, stamp, stamp, stamp))
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    c.execute(
                        """UPDATE ops.outbox
                           SET envelope=jsonb_set(envelope,'{committed_at}',to_jsonb(%s::text))
                           WHERE aggregate_id='UST_10Y' AND aggregate_version=(
                             SELECT version FROM market.series_versions WHERE series_id='UST_10Y'
                           )""",
                        (simulated.isoformat(),),
                    )

            next_scalar("managed-36", "4.36")
            assert mixed_clock_once(*args, evaluate=True) == "evaluated"
            assert mixed_latest()[1]["ordinal"] == 36
            next_scalar("managed-37", "4.37")
            assert mixed_clock_once(*args) == "idle"
            assert mixed_clock_once(*args, evaluate=True) == "evaluated"
            raw, result = mixed_latest()
            assert result["ordinal"] == 37 and result["source_quality_ok"]
            assert not raw["discontinuity"]
            next_scalar("managed-skipped", "3.90")
            next_scalar("managed-38", "4.38")
            assert mixed_clock_once(*args, evaluate=True) == "evaluated"
            raw, result = mixed_latest()
            assert result["ordinal"] == 38 and raw["discontinuity"]
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.committed_mixed_polls SET "
                    "checked_at=clock_timestamp()-interval '121 seconds', "
                    "continuity_since=clock_timestamp()-interval '122 seconds' "
                    "WHERE run_id='mixed-run' AND kind='clock'"
                )
            next_scalar("managed-40", "4.40")
            assert mixed_clock_once(*args, evaluate=True) == "waiting_clock_poll"
            assert mixed_latest()[1]["ordinal"] == 38
            assert mixed_monitor()["status"] == "waiting_clock_poll"
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                recovered = mixed_sequence.replay(
                    c,
                    market,
                    OWNER,
                    "mixed-run",
                    mixed_digest,
                    mixed_auth,
                    "rollback-managed-clock",
                    clock_only=True,
                )
                assert recovered and recovered.ordinal == 39
                mixed_readiness.record(c, "mixed-run", "clock", "clocked", store.db_now(c))
                c.rollback()
            assert mixed_clock_once(*args, evaluate=True) == "waiting_clock_poll"
            assert mixed_latest()[1]["ordinal"] == 38
            assert mixed_clock_once(*args) == "clocked"
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*args, evaluate=True) == "evaluated"
            assert mixed_latest()[1]["ordinal"] == 40
            assert mixed_clock_once(*args, evaluate=True) == "idle"
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*args) == "idle"
            # Explicit mixed refresh scope: real DB admission, one followup,
            # and no dispatch of the disconnected group or its prices.
            from autoaxe.infrastructure import workflow_mixed_refresh as mixed_refresh

            refresh_graph = Graph.model_validate(
                {
                    **graph_data(),
                    "workflow_id": "mixed-refresh",
                    "reset_policy": {"calendar_version": XNYS_VERSION},
                    "risk": {"refresh_timeout_seconds": 60},
                    "nodes": [
                        node(
                            "c", "indicator", series_id="UST_10Y", unit="percent", threshold="4.5"
                        ),
                        node(
                            "target", "indicator", series_id="UST_5Y", unit="percent", threshold="4"
                        ),
                        node(
                            "group",
                            "group_condition",
                            group_id=definition.group_id,
                            group_version=definition.version,
                            group_checksum=definition.checksum(),
                            policy_checksum=policy.checksum(),
                            metric="GROUP_AVG_RETURN",
                            threshold="99",
                        ),
                        node("and", "logic", operator="AND"),
                        node("out", "condition_result"),
                        node(
                            "independent",
                            "indicator",
                            series_id="UST_3M",
                            unit="percent",
                            threshold="3",
                        ),
                        node(
                            "independent-target",
                            "indicator",
                            series_id="UST_5Y",
                            unit="percent",
                            threshold="4",
                        ),
                        node("independent-and", "logic", operator="AND"),
                    ],
                    "edges": [
                        edge("c", "and"),
                        edge("target", "and"),
                        edge("and", "out"),
                        edge("independent", "independent-and"),
                        edge("independent-target", "independent-and"),
                    ],
                }
            )
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, refresh_graph, 0)
            target_stamp = simulated - timedelta(milliseconds=5)
            write(
                Candidate(
                    "UST_5Y", "refresh-target", "3.1", target_stamp, target_stamp, target_stamp
                )
            )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE ops.outbox SET envelope=jsonb_set(envelope,'{committed_at}',"
                    "to_jsonb(%s::text)) WHERE aggregate_id='UST_5Y'",
                    (simulated.isoformat(),),
                )

            def independent(value, key):
                nonlocal simulated
                simulated += timedelta(milliseconds=10)
                stamp = simulated - timedelta(milliseconds=5)
                write(Candidate("UST_3M", key, value, stamp, stamp, stamp))
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    c.execute(
                        "UPDATE ops.outbox SET envelope=jsonb_set(envelope,'{committed_at}',"
                        "to_jsonb(%s::text)) WHERE aggregate_id='UST_3M' AND aggregate_version=("
                        "SELECT version FROM market.series_versions WHERE series_id='UST_3M')",
                        (simulated.isoformat(),),
                    )

            independent("2.9", "independent-seed")
            refresh_body = {
                "policies": [
                    {"group_id": definition.group_id, "version": definition.version, "policy": body}
                ]
            }

            def seed_refresh(run):
                response = owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": run,
                        "workflow_id": refresh_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": refresh_graph.approval_hash(),
                    },
                )
                assert response.status_code == 200, response.text
                response = owner.post(
                    ROOT + f"/dry-runs/{run}/mixed-sequence/seed", json=refresh_body
                )
                assert response.status_code == 200, response.text
                assert response.json()["source_quality_ok"]
                run_args = (app, dry, reader, OWNER, run)
                assert (
                    mixed_clock_once(*run_args, enroll=True, poll_scope="yahoo-treasury")
                    == "active"
                )
                return run_args

            refresh_checkpoint_interval = mixed_sequence.CHECKPOINT_INTERVAL
            monkeypatch.setattr(mixed_sequence, "CHECKPOINT_INTERVAL", 2)
            refresh_args = seed_refresh("mixed-refresh-run")
            opts = dict(evaluate=True, poll_scope="yahoo-treasury", dispatch_dsn=writer)
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*refresh_args) == "clocked"
            next_scalar("refresh-low", "4.41")
            assert mixed_clock_once(*refresh_args, **opts) == "evaluated"
            next_scalar("refresh-high", "4.6")
            assert mixed_clock_once(*refresh_args, **opts) == "evaluated"
            with psycopg.connect(dry) as c:
                generation = mixed_refresh.pending(c, "mixed-refresh-run")
                assert generation and generation.targets == ("UST_5Y",)
                assert generation.parent_ordinal == 4
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*refresh_args, **opts) == "waiting_refresh"
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*refresh_args, **opts) == "waiting_refresh"
            with psycopg.connect(writer) as c:
                jobs = c.execute(
                    "SELECT id FROM ops.jobs WHERE input_ref->>'series_id'='UST_5Y' "
                    "AND kind='collect'"
                ).fetchall()
                assert len(jobs) == 1
                assert c.execute(
                    "SELECT count(*) FROM ops.workflow_refresh_admissions"
                ).fetchone() == (1,)
            # No transport: complete the disposable job using test-owned SQL
            # and retain the same original observation and source timestamp.
            independent("3.1", "independent-hit")
            assert mixed_clock_once(*refresh_args, **opts) == "waiting_refresh"
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*refresh_args, **opts) == "waiting_refresh"
            independent("2.9", "independent-rearm")
            # Both group members also advance to new original quotes while
            # retaining their values; replay must preserve the actual pair IDs.
            write(price("NVDA", "101", simulated - timedelta(milliseconds=2)))
            write(price("QLD", "50.5", simulated - timedelta(milliseconds=2)))
            assert mixed_clock_once(*refresh_args) == "idle"
            assert mixed_clock_once(*refresh_args, **opts) == "waiting_refresh"
            independent("3.2", "independent-second-hit")
            assert mixed_clock_once(*refresh_args, **opts) == "waiting_refresh"
            independent("2.8", "independent-final-low")
            assert mixed_clock_once(*refresh_args, **opts) == "waiting_refresh"
            with psycopg.connect(dry) as c:
                originals = c.execute(
                    "SELECT ordinal,frame,frame_hash "
                    "FROM workflow.committed_mixed_refresh_witnesses "
                    "WHERE run_id='mixed-refresh-run' ORDER BY ordinal"
                ).fetchall()
                assert [r[0] for r in originals] == [1, 2, 3, 4]
                assert all(r[1]["reason"] == "ready" and r[1]["groups"] for r in originals)
                assert (
                    originals[0][1]["groups"][0]["pairs"] != originals[1][1]["groups"][0]["pairs"]
                )
                assert (
                    originals[1][1]["groups"][0]["pairs"] == originals[2][1]["groups"][0]["pairs"]
                )
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_history "
                    "WHERE run_id='mixed-refresh-run'"
                ).fetchone() == (4,)
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute(
                        "UPDATE workflow.committed_mixed_refresh_witnesses "
                        "SET frame=frame WHERE false"
                    )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE ops.jobs SET status='succeeded',finished_at=%s WHERE id=%s",
                    (simulated, jobs[0][0]),
                )
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*refresh_args, **opts) == "evaluated"
            with psycopg.connect(dry) as c:
                next_generation = mixed_refresh.pending(c, "mixed-refresh-run")
                assert next_generation and next_generation.generation != generation.generation
                assert next_generation.parent_ordinal == 9 and next_generation.targets == (
                    "UST_5Y",
                )
                assert c.execute(
                    "SELECT status,reason,ordinal FROM workflow.committed_mixed_refresh_outcomes "
                    "WHERE run_id='mixed-refresh-run'"
                ).fetchone() == ("applied", "one_followup_evaluation", 9)
                merged_rows = c.execute(
                    "SELECT request_id,frame FROM workflow.committed_mixed_history "
                    "WHERE run_id='mixed-refresh-run' AND ordinal>4 ORDER BY ordinal"
                ).fetchall()
                assert [f["witness_hash"] for _, f in merged_rows[:-1]] == [r[2] for r in originals]
                assert all(
                    f["pending_refresh"] == generation.generation for _, f in merged_rows[:-1]
                )
                tail = merged_rows[-1][1]
                assert tail["witness_count"] == 4 and len(tail["deferred_hits"]) == 2
                assert tail["deferred_targets"] == ["UST_5Y"]
                proofs = [f["witness_selection"] for _, f in merged_rows]
                assert [len(p["hits"]) for p in proofs] == [1, 0, 1, 0, 0]
                for proof, (_, raw) in zip(proofs, merged_rows, strict=True):
                    for hit in proof["hits"]:
                        assert hit["path"] == ["independent"]
                        assert hit["kind"] == "source"
                        assert hit["input_refs"] == [raw["scalars"]["UST_3M"]["observation_id"]]
                        assert hit["key"] == canonical_sha256(
                            [
                                "mixed-refresh-hit-v1",
                                "mixed-refresh-run",
                                generation.epoch,
                                hit["path"],
                                hit["input_refs"],
                            ]
                        )
                    assert proof["targets"] == (["UST_5Y"] if proof["hits"] else [])
                assert sorted(h["key"] for p in proofs for h in p["hits"]) == tail["deferred_hits"]
                assert c.execute(
                    "SELECT ordinal FROM workflow.committed_mixed_anchors "
                    "WHERE run_id='mixed-refresh-run' ORDER BY ordinal"
                ).fetchall() == [(2,), (4,), (6,), (8,)]
            audit_path = ROOT + "/dry-runs/mixed-refresh-run/mixed-sequence/"
            for (req, _), expected in zip(
                merged_rows, ["TRUE", "FALSE", "TRUE", "FALSE", "FALSE"], strict=True
            ):
                audited = owner.get(audit_path + req)
                assert audited.status_code == 200, audited.text
                assert audited.json()["nodes"]["independent"]["raw"] == expected
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.committed_mixed_refresh_witnesses SET frame_hash=%s "
                    "WHERE run_id='mixed-refresh-run' AND generation=%s AND ordinal=1",
                    ("0" * 64, generation.generation),
                )
            try:
                assert owner.get(audit_path + merged_rows[-1][0]).status_code == 409
            finally:
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    c.execute(
                        "UPDATE workflow.committed_mixed_refresh_witnesses SET frame_hash=%s "
                        "WHERE run_id='mixed-refresh-run' AND generation=%s AND ordinal=1",
                        (originals[0][2], generation.generation),
                    )
            assert owner.get(audit_path + merged_rows[-1][0]).status_code == 200
            # The frame hash alone cannot authorize removing or relocating
            # a hit. The complete origin union must match the next generation.
            original_frame = merged_rows[0][1]
            altered = {**original_frame, "witness_selection": {"hits": [], "targets": []}}
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.committed_mixed_history SET frame=%s,frame_hash=%s "
                    "WHERE run_id='mixed-refresh-run' AND ordinal=5",
                    (Jsonb(altered), canonical_sha256(altered)),
                )
            try:
                assert owner.get(audit_path + merged_rows[-1][0]).status_code == 409
            finally:
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    c.execute(
                        "UPDATE workflow.committed_mixed_history SET frame=%s,frame_hash=%s "
                        "WHERE run_id='mixed-refresh-run' AND ordinal=5",
                        (Jsonb(original_frame), canonical_sha256(original_frame)),
                    )
            assert owner.get(audit_path + merged_rows[-1][0]).status_code == 200
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*refresh_args, **opts) == "evaluated"
            with psycopg.connect(dry) as c:
                assert mixed_refresh.pending(c, "mixed-refresh-run") is None
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*refresh_args, **opts) == "idle"
            next_scalar("refresh-low2", "4.4")
            assert mixed_clock_once(*refresh_args, **opts) == "evaluated"
            next_scalar("refresh-high2", "4.7")
            assert mixed_clock_once(*refresh_args, **opts) == "evaluated"
            with psycopg.connect(dry) as c:
                assert mixed_refresh.pending(c, "mixed-refresh-run") is not None
            assert owner.post(ROOT + "/dry-runs/mixed-refresh-run/stop").status_code == 200
            with psycopg.connect(dry) as c:
                assert mixed_refresh.pending(c, "mixed-refresh-run") is None
                assert c.execute(
                    "SELECT status FROM workflow.committed_mixed_refresh_outcomes "
                    "WHERE run_id='mixed-refresh-run' ORDER BY ordinal NULLS LAST"
                ).fetchall() == [("applied",), ("applied",), ("canceled",)]
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute("UPDATE workflow.committed_mixed_refresh SET epoch=epoch WHERE false")
            assert mixed_clock_once(*refresh_args, **opts) == "stopped"
            monkeypatch.setattr(mixed_sequence, "CHECKPOINT_INTERVAL", refresh_checkpoint_interval)
            # Explicit action-bearing run. A fresh committed price is still
            # preview-only under the real source policy; admission must deny.
            raw_graph = refresh_graph.model_dump(mode="json")
            raw_graph["nodes"] = [
                n for n in raw_graph["nodes"] if not n["node_id"].startswith("independent")
            ]
            raw_graph["edges"] = [
                e for e in raw_graph["edges"] if not e["source_node_id"].startswith("independent")
            ]
            raw_graph.update(
                workflow_id="mixed-action",
                execution_policy="repeat_per_activation",
                risk={
                    "instrument_ids": ["XNAS:NVDA:equity"],
                    "max_quantity": "2",
                    "max_notional_usd": "1000",
                    "max_intents": 2,
                    "refresh_timeout_seconds": 60,
                },
            )
            for n in raw_graph["nodes"]:
                if n["node_id"] == "target":
                    n["config"].update(series_id="UST_3M", threshold="3")
            raw_graph["nodes"].extend(
                [
                    node(
                        "order",
                        "intent",
                        instrument_id="XNAS:NVDA:equity",
                        price_series_id="NVDA_REGULAR_PRICE",
                        side="BUY",
                        quantity="1",
                    ),
                    node("halt", "indicator", series_id="UST_10Y", unit="percent", threshold="5"),
                    node("interrupt", "stop"),
                ]
            )
            raw_graph["edges"].extend([edge("and", "order"), edge("halt", "interrupt")])
            # Stop references a pinned condition-only child with both scalar
            # and group inputs. Its result is evaluated independently even
            # while the normal action refresh generation is pending.
            halt_group = next(n for n in raw_graph["nodes"] if n["node_id"] == "group")
            halt_child = Graph.model_validate(
                {
                    **graph_data(),
                    "workflow_id": "mixed-interrupt-child",
                    "reset_policy": {"calendar_version": XNYS_VERSION},
                    "nodes": [
                        node(
                            "scalar-stop",
                            "indicator",
                            series_id="UST_10Y",
                            unit="percent",
                            threshold="5",
                        ),
                        {
                            **halt_group,
                            "node_id": "group-stop",
                            "config": {
                                **halt_group["config"],
                                "threshold": "-99",
                                "trigger": "reverse_down",
                                "reversal": "1",
                            },
                        },
                        node("both", "logic", operator="AND"),
                        node("out", "condition_result"),
                    ],
                    "edges": [
                        edge("scalar-stop", "both"),
                        edge("group-stop", "both"),
                        edge("both", "out"),
                    ],
                }
            )
            raw_graph["nodes"] = [
                node(
                    "halt",
                    "workflow_condition",
                    workflow_id=halt_child.workflow_id,
                    workflow_version=1,
                    approval_hash=halt_child.approval_hash(),
                )
                if n["node_id"] == "halt"
                else n
                for n in raw_graph["nodes"]
            ]
            action_graph = Graph.model_validate(raw_graph)
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, halt_child, 0)
                store.save_definition(c, OWNER, action_graph, 0)
            next_scalar("action-seed-low", "4.4")
            target_stamp = simulated - timedelta(milliseconds=5)
            write(
                Candidate(
                    "UST_3M", "action-target", "3.1", target_stamp, target_stamp, target_stamp
                )
            )
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                c.execute(
                    "UPDATE ops.outbox SET envelope=jsonb_set(envelope,'{committed_at}',"
                    "to_jsonb(%s::text)) WHERE aggregate_id='UST_3M' AND aggregate_version=("
                    "SELECT version FROM market.series_versions WHERE series_id='UST_3M')",
                    (simulated.isoformat(),),
                )
            response = owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": "mixed-action-run",
                    "workflow_id": action_graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": action_graph.approval_hash(),
                },
            )
            assert response.status_code == 200, response.text
            action_path = ROOT + "/dry-runs/mixed-action-run/mixed-sequence/"
            seed = owner.post(action_path + "seed", json=refresh_body)
            assert seed.status_code == 200, seed.text
            assert seed.json()["execution_allowed"] is False
            action_args = (app, dry, reader, OWNER, "mixed-action-run")
            with pytest.raises(store.Conflict, match="explicit action enrollment"):
                mixed_clock_once(*action_args, enroll=True, poll_scope="yahoo-treasury")
            assert (
                mixed_clock_once(
                    *action_args, enroll=True, poll_scope="yahoo-treasury", intent_enabled=True
                )
                == "active"
            )
            action_opts = {**opts, "intent_enabled": True}
            missing_db = "autoaxe_missing_dispatch_database"
            unavailable = {
                **action_opts,
                "dispatch_dsn": psycopg.conninfo.make_conninfo(writer, dbname=missing_db),
            }

            def unavailable_poll(run_args, *, stops=False):
                observed = []
                real_dispatch = mixed_cli.dispatch_connection
                real_ordinary = mixed_sequence.replay_ordinary

                @contextmanager
                def open_writer(dsn):
                    configured_db = psycopg.conninfo.conninfo_to_dict(dsn)["dbname"]
                    assert configured_db == missing_db
                    observed.append("writer_requested")
                    with real_dispatch(dsn) as connection:
                        observed.append("writer_opened")
                        yield connection

                def ordinary(*args, **kwargs):
                    observed.append("ordinary_entered")
                    return real_ordinary(*args, **kwargs)

                with monkeypatch.context() as failure:
                    failure.setattr(mixed_cli, "dispatch_connection", open_writer)
                    failure.setattr(mixed_sequence, "replay_ordinary", ordinary)
                    if stops:
                        assert mixed_clock_once(*run_args, **unavailable) == "stopped"
                    else:
                        with pytest.raises(psycopg.OperationalError, match=missing_db):
                            mixed_clock_once(*run_args, **unavailable)
                assert observed == ([] if stops else ["writer_requested"])
                run = run_args[-1]
                with psycopg.connect(dry) as c:
                    durable_stop = c.execute(
                        "SELECT r.stopped,"
                        "(SELECT count(*) FROM workflow.stop_audit WHERE run_id=r.run_id),"
                        "(SELECT count(*) FROM workflow.committed_mixed_interrupts "
                        "WHERE run_id=r.run_id) FROM workflow.runs r WHERE r.run_id=%s",
                        (run,),
                    ).fetchone()
                assert durable_stop == (stops, int(stops), int(stops))

            def ordinary_state(run):
                # Independent Stop evidence and worker poll metadata are separate.
                tables = (
                    "committed_mixed_history",
                    "committed_mixed_anchors",
                    "committed_mixed_refresh",
                    "committed_mixed_refresh_hits",
                    "committed_mixed_refresh_outcomes",
                    "committed_mixed_action_attempts",
                    "committed_mixed_action_outcomes",
                    "committed_mixed_action_rearms",
                    "intents",
                )
                with psycopg.connect(dry) as c:
                    return [
                        c.execute(
                            sql.SQL(
                                "SELECT to_jsonb(t) FROM workflow.{} t "
                                "WHERE run_id=%s ORDER BY to_jsonb(t)"
                            ).format(sql.Identifier(table)),
                            (run,),
                        ).fetchall()
                        for table in tables
                    ]

            def poll_state(run):
                with psycopg.connect(dry) as c:
                    return c.execute(
                        "SELECT kind,checked_at,result,continuity_since "
                        "FROM workflow.committed_mixed_polls WHERE run_id=%s ORDER BY kind",
                        (run,),
                    ).fetchall()

            def dispatch_state():
                with psycopg.connect(reader) as c:
                    return (
                        c.execute(
                            "SELECT request_hash,receipt,created_at "
                            "FROM ops.workflow_refresh_admissions ORDER BY request_hash"
                        ).fetchall(),
                        c.execute(
                            "SELECT id::text,owner_ref,kind,input_ref->>'series_id',"
                            "status,finished_at FROM ops.jobs ORDER BY id"
                        ).fetchall(),
                        c.execute(
                            "SELECT series_id,last_slot,last_enqueued_at "
                            "FROM ops.poll_slots ORDER BY series_id"
                        ).fetchall(),
                        c.execute(
                            "SELECT count(*) FROM market.workflow_collection_results"
                        ).fetchone(),
                    )

            def interrupt_observations(run):
                with psycopg.connect(dry) as c:
                    return c.execute(
                        "SELECT stop_id,ordinal,frame,frame_hash,result_hash "
                        "FROM workflow.committed_scalar_interrupt_history "
                        "WHERE run_id=%s ORDER BY stop_id,ordinal",
                        (run,),
                    ).fetchall()

            from autoaxe.infrastructure import workflow_scalar_interrupt

            interrupt_interval = workflow_scalar_interrupt.CHECKPOINT_INTERVAL
            monkeypatch.setattr(workflow_scalar_interrupt, "CHECKPOINT_INTERVAL", 2)
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*action_args) == "clocked"
            next_scalar("action-low", "4.41")
            assert mixed_clock_once(*action_args, **action_opts) == "evaluated"
            next_scalar("action-high", "4.6")
            assert mixed_clock_once(*action_args, **action_opts) == "evaluated"
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT node_id,action_ordinal FROM workflow.committed_mixed_action_attempts "
                    "WHERE run_id='mixed-action-run'"
                ).fetchall() == [("order", 0)]
                action_generation = mixed_refresh.pending(c, "mixed-action-run")
                assert action_generation and action_generation.targets == ("UST_3M",)
                assert store.db_now(c) < action_generation.deadline_at
            action_run = action_args[-1]
            stop_before_admission = interrupt_observations(action_run)
            # A fresh safe Stop original may be retained even when the
            # separate configured writer cannot connect for this pending barrier.
            next_scalar("action-writer-safe", "4.61")
            action_before_waiting = ordinary_state(action_run)
            action_polls_before = poll_state(action_run)
            market_before_waiting = dispatch_state()
            waiting_id = UUID("00000000-0000-0000-0000-000000000118")
            with monkeypatch.context() as same_request:
                same_request.setattr(mixed_cli, "uuid4", lambda: waiting_id)
                unavailable_poll(action_args)
                assert ordinary_state(action_run) == action_before_waiting
                assert poll_state(action_run) == action_polls_before
                assert dispatch_state() == market_before_waiting
                observed_without_writer = interrupt_observations(action_run)
                assert observed_without_writer[:-1] == stop_before_admission
                stop_id, _, clear_frame, clear_hash, _ = observed_without_writer[-1]
                assert stop_id == "interrupt" and canonical_sha256(clear_frame) == clear_hash
                assert clear_frame["reason"] == "ready" and clear_frame["coverage"] == "observed"
                before_ref = stop_before_admission[-1][2]["refs"]["UST_10Y"]
                after_ref = clear_frame["refs"]["UST_10Y"]
                assert after_ref["series_version"] == before_ref["series_version"] + 1
                assert after_ref["observation_id"] != before_ref["observation_id"]

                # Waiting keeps the actual scheduled admission, but no
                # ordinary frame, outcome, or Action is consumed.
                assert mixed_clock_once(*action_args, **action_opts) == "waiting_refresh"
                waiting_state = dispatch_state()
                request_hash = canonical_sha256(
                    ["mixed-refresh-admission-v1", action_generation.generation, "UST_3M"]
                )
                (scheduled,) = [r[1] for r in waiting_state[0] if r[0] == request_hash]
                assert scheduled["decision"] == "scheduled" and scheduled["series_id"] == "UST_3M"
                scheduled_job = scheduled["job_id"]
                assert scheduled_job is not None
                assert [
                    r for r in waiting_state[0] if r[0] != request_hash
                ] == market_before_waiting[0]
                assert [
                    r for r in waiting_state[1] if r[0] != scheduled_job
                ] == market_before_waiting[1]
                assert [r for r in waiting_state[1] if r[0] == scheduled_job] == [
                    (scheduled_job, "poll:yfinance", "collect", "UST_3M", "queued", None)
                ]
                assert [r for r in waiting_state[2] if r[0] != "UST_3M"] == [
                    r for r in market_before_waiting[2] if r[0] != "UST_3M"
                ]
                (target_slot,) = [r for r in waiting_state[2] if r[0] == "UST_3M"]
                assert target_slot not in market_before_waiting[2]
                assert waiting_state[3] == market_before_waiting[3]
                assert ("event", "waiting_refresh") in [
                    (k, state) for k, _, state, _ in poll_state(action_run)
                ]
                assert mixed_clock_once(*action_args, **action_opts) == "waiting_refresh"
            assert dispatch_state() == waiting_state
            assert ordinary_state(action_run) == action_before_waiting
            assert interrupt_observations(action_run) == observed_without_writer
            with psycopg.connect(admin, dbname="autoaxe_market") as c:
                assert (
                    c.execute(
                        "UPDATE ops.jobs SET status='succeeded',finished_at=%s "
                        "WHERE input_ref->>'series_id'='UST_3M' AND kind='collect'",
                        (simulated,),
                    ).rowcount
                    == 1
                )
            simulated += timedelta(milliseconds=10)
            # Exercise the hypothetical approved-price branch in a rollback-only
            # disposable transaction. The actual provider policy remains denied.
            from autoaxe.infrastructure import workflow_mixed_actions as mixed_actions
            from autoaxe.infrastructure.market_store import PermissionDenied

            real_gate = mixed_actions.gate
            real_complete = mixed_actions.complete

            def hypothetical_gate(conn, sid, operation="storage"):
                if operation == "trading" and sid in {"NVDA_REGULAR_PRICE", "QLD_REGULAR_PRICE"}:
                    with pytest.raises(PermissionDenied):
                        real_gate(conn, sid, operation)
                    return real_gate(conn, sid, "storage")
                return real_gate(conn, sid, operation)

            def controlled_admission(*args, **kwargs):
                return real_complete(*args, **(kwargs | {"now": simulated}))

            with psycopg.connect(app) as c:
                action_digest = store.check_import(c, OWNER, "mixed-action-run")
                action_auth = c.execute(
                    "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s",
                    (OWNER,),
                ).fetchone()[0]
            with monkeypatch.context() as hypothetical:
                hypothetical.setattr(mixed_actions, "gate", hypothetical_gate)
                hypothetical.setattr(mixed_actions, "complete", controlled_admission)
                with (
                    psycopg.connect(dry) as c,
                    psycopg.connect(reader) as market,
                    psycopg.connect(writer) as dispatch_writer,
                ):
                    trial = mixed_sequence.replay(
                        c,
                        market,
                        OWNER,
                        "mixed-action-run",
                        action_digest,
                        action_auth,
                        "rollback-hypothetical-intent",
                        automatic=True,
                        dispatch_writer=dispatch_writer,
                        poll_scope="yahoo-treasury",
                        refresh_series=frozenset({"UST_3M"}),
                        intent_enabled=True,
                    )
                    assert trial and trial.action_decisions[0].status == "intent"
                    assert trial.action_decisions[0].external_order_allowed is False
                    saved = c.execute(
                        "SELECT intent_id,intent_hash,price_ref "
                        "FROM workflow.committed_mixed_action_outcomes "
                        "WHERE run_id='mixed-action-run'"
                    ).fetchone()
                    assert saved[0] == trial.action_decisions[0].intent_id
                    assert (
                        len(saved[1]) == 64 and "value" not in saved[2] and "price" not in saved[2]
                    )
                    payload, _ = store._run(c, OWNER, "mixed-action-run", action_digest)
                    count, total = mixed_actions.exposure(c, market, payload, "mixed-action-run")
                    assert count == 1 and total > 0
                    with psycopg.connect(reader) as historical:
                        replayed = mixed_sequence.replay(
                            c,
                            historical,
                            OWNER,
                            "mixed-action-run",
                            action_digest,
                            action_auth,
                            "rollback-hypothetical-intent",
                        )
                        assert replayed == trial
                    c.rollback()
                    dispatch_writer.rollback()
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_action_outcomes "
                    "WHERE run_id='mixed-action-run'"
                ).fetchone() == (0,)
            assert mixed_clock_once(*action_args, **action_opts) == "evaluated"
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT status,reason,intent_id,intent_hash,price_ref "
                    "FROM workflow.committed_mixed_action_outcomes WHERE run_id='mixed-action-run'"
                ).fetchall() == [("rejected", "source_trading_denied", None, None, None)]
                request = c.execute(
                    "SELECT request_id FROM workflow.committed_mixed_history "
                    "WHERE run_id='mixed-action-run' ORDER BY ordinal DESC LIMIT 1"
                ).fetchone()[0]
            audit = owner.get(action_path + request)
            assert audit.status_code == 200, audit.text
            decision = audit.json()["action_decisions"][0]
            assert decision["status"] == "rejected"
            assert decision["reason"] == "source_trading_denied"
            assert decision["external_order_allowed"] is False
            assert decision["intent_id"] is None
            next_scalar("action-low2", "4.4")
            assert mixed_clock_once(*action_args, **action_opts) == "evaluated"
            next_scalar("action-high2", "4.7")
            assert mixed_clock_once(*action_args, **action_opts) == "evaluated"
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(DISTINCT activation_id) "
                    "FROM workflow.committed_mixed_action_attempts WHERE run_id='mixed-action-run'"
                ).fetchone() == (2,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_action_rearms "
                    "WHERE run_id='mixed-action-run'"
                ).fetchone() == (1,)
            # Independent Clock checks a fresh interrupt even while refresh is pending.
            next_scalar("action-stop", "5.1")
            write(price("NVDA", "98", simulated - timedelta(milliseconds=5)))
            write(price("QLD", "49", simulated - timedelta(milliseconds=5)))
            assert mixed_clock_once(*action_args) == "stopped"
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT reason FROM workflow.stop_audit WHERE run_id='mixed-action-run'"
                ).fetchone() == ("interrupt",)
                assert c.execute(
                    "SELECT status FROM workflow.committed_mixed_action_outcomes "
                    "WHERE run_id='mixed-action-run' ORDER BY ordinal NULLS LAST"
                ).fetchall() == [("rejected",), ("canceled",)]
                proof = c.execute(
                    "SELECT evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                    "WHERE run_id='mixed-action-run'"
                ).fetchone()
                assert proof[1] == canonical_sha256(proof[0])
                assert proof[0]["stops"]["interrupt"]["effective"] == "TRUE"
                assert len(proof[0]["stops"]["interrupt"]["input_refs"]) >= 3
                history = c.execute(
                    "SELECT ordinal,frame,frame_hash,result_hash "
                    "FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id='mixed-action-run' ORDER BY ordinal"
                ).fetchall()
                assert len(history) >= 5
                assert all(len(row[1]["groups"]) == 1 for row in history)
                assert all(
                    "value" not in p["current"] and "price" not in p["baseline"]
                    for row in history
                    for g in row[1]["groups"]
                    for p in g["pairs"].values()
                )
                assert proof[0]["scalar_history"]["interrupt"] == {
                    "ordinal": history[-1][0],
                    "frame_hash": history[-1][2],
                    "result_hash": history[-1][3],
                }
                anchors = c.execute(
                    "SELECT anchor FROM workflow.committed_scalar_interrupt_anchors "
                    "WHERE run_id='mixed-action-run' ORDER BY ordinal"
                ).fetchall()
                assert len(anchors) >= 2
                assert any(
                    link["node_id"] == "group-stop" and link["path"] == ["halt"]
                    for (a,) in anchors
                    for link in a["state"]["links"]
                )
                assert mixed_refresh.pending(c, "mixed-action-run") is None
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute(
                        "UPDATE workflow.committed_mixed_action_attempts "
                        "SET epoch=epoch WHERE false"
                    )
            assert mixed_clock_once(*action_args, **action_opts) == "stopped"
            monkeypatch.setattr(
                workflow_scalar_interrupt, "CHECKPOINT_INTERVAL", interrupt_interval
            )
            # A single related source requires no collection target, but
            # still must pass a separate fresh snapshot and independent risk.
            single_raw = action_graph.model_dump(mode="json")
            single_raw["workflow_id"] = "mixed-single-action"
            single_raw["nodes"] = [
                n for n in single_raw["nodes"] if n["node_id"] not in {"and", "target", "out"}
            ]
            single_raw["edges"] = [edge("c", "order"), edge("halt", "interrupt")]
            scalar_child = Graph.model_validate(
                {
                    **graph_data(),
                    "workflow_id": "mixed-scalar-stateful-stop",
                    "reset_policy": {"calendar_version": XNYS_VERSION},
                    "nodes": [
                        node(
                            "cross",
                            "indicator",
                            series_id="UST_10Y",
                            unit="percent",
                            threshold="5",
                            trigger="cross_up",
                        ),
                        node("out", "condition_result"),
                    ],
                    "edges": [edge("cross", "out")],
                }
            )
            single_raw["nodes"] = [
                node(
                    "halt",
                    "workflow_condition",
                    workflow_id=scalar_child.workflow_id,
                    workflow_version=1,
                    approval_hash=scalar_child.approval_hash(),
                )
                if n["node_id"] == "halt"
                else n
                for n in single_raw["nodes"]
            ]
            single_graph = Graph.model_validate(single_raw)
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, scalar_child, 0)
                store.save_definition(c, OWNER, single_graph, 0)
            next_scalar("single-seed-low", "4.4")
            single_run = "mixed-single-action-run"
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": single_run,
                        "workflow_id": single_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": single_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            single_path = ROOT + f"/dry-runs/{single_run}/mixed-sequence/"
            seed = owner.post(single_path + "seed", json=refresh_body)
            assert seed.status_code == 200, seed.text
            assert seed.json()["source_quality_ok"]
            single_args = (app, dry, reader, OWNER, single_run)
            assert (
                mixed_clock_once(
                    *single_args, enroll=True, poll_scope="yahoo-treasury", intent_enabled=True
                )
                == "active"
            )
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*single_args) == "clocked"
            next_scalar("single-low", "4.41")
            assert mixed_clock_once(*single_args, **action_opts) == "evaluated"
            next_scalar("single-high", "4.6")
            assert mixed_clock_once(*single_args, **action_opts) == "evaluated"
            with psycopg.connect(dry) as c:
                single_generation = mixed_refresh.pending(c, single_run)
                assert single_generation and single_generation.targets == ()
            with psycopg.connect(writer) as c:
                jobs_before = c.execute(
                    "SELECT count(*) FROM ops.workflow_refresh_admissions"
                ).fetchone()
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*single_args, **action_opts) == "evaluated"
            with psycopg.connect(dry) as c:
                assert mixed_refresh.pending(c, single_run) is None
                assert c.execute(
                    "SELECT status,reason FROM workflow.committed_mixed_action_outcomes "
                    "WHERE run_id=%s",
                    (single_run,),
                ).fetchall() == [("rejected", "source_trading_denied")]
            with psycopg.connect(writer) as c:
                assert (
                    c.execute("SELECT count(*) FROM ops.workflow_refresh_admissions").fetchone()
                    == jobs_before
                )
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*single_args, **action_opts) == "idle"

            def stop_history():
                with psycopg.connect(dry) as c:
                    return c.execute(
                        "SELECT ordinal,frame,frame_hash,result_hash "
                        "FROM workflow.committed_scalar_interrupt_history "
                        "WHERE run_id=%s ORDER BY ordinal",
                        (single_run,),
                    ).fetchall()

            def stop_anchors():
                with psycopg.connect(dry) as c:
                    return c.execute(
                        "SELECT ordinal,anchor,anchor_hash "
                        "FROM workflow.committed_scalar_interrupt_anchors "
                        "WHERE run_id=%s ORDER BY ordinal",
                        (single_run,),
                    ).fetchall()

            interrupt_recorded = stop_history()
            assert len(interrupt_recorded) == 3  # seed / distinct low / distinct high
            assert all(
                "value" not in ref
                for _, frame, _, _ in interrupt_recorded
                for ref in frame["refs"].values()
            )
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*single_args) == "idle"
            assert stop_history() == interrupt_recorded
            from autoaxe.infrastructure import workflow_scalar_interrupt

            # Existing short 0057 prefix remains valid; construct and verify
            # reference-only checkpoints using a short interval in this test.
            with monkeypatch.context() as interval:
                interval.setattr(workflow_scalar_interrupt, "CHECKPOINT_INTERVAL", 2)
                assert mixed_clock_once(*single_args, **action_opts) == "idle"
                assert stop_history() == interrupt_recorded
                assert [a[0] for a in stop_anchors()] == [2]
                next_scalar("single-low2", "4.4")
                assert mixed_clock_once(*single_args, **action_opts) == "evaluated"
                next_scalar("single-high2", "4.6")
                assert mixed_clock_once(*single_args, **action_opts) == "evaluated"
                with psycopg.connect(dry) as c:
                    assert mixed_refresh.pending(c, single_run) is not None
                next_scalar("single-cross-stop", "5.1")
                prefix = stop_history()
                anchors_before = stop_anchors()
                assert [a[0] for a in anchors_before] == [2, 4]
                with monkeypatch.context() as limited:
                    limited.setattr(workflow_scalar_interrupt, "MAX_FRAMES", len(prefix))
                    with pytest.raises(store.Conflict, match="history capacity"):
                        mixed_clock_once(*single_args)
                assert stop_history() == prefix
                assert stop_anchors() == anchors_before
                # A self-consistently rehashed but false cached node result
                # must still fail independent latest segment replay.
                read_anchor = workflow_scalar_interrupt.Ledger.read_anchor

                def corrupt_latest(ledger, through):
                    found = read_anchor(ledger, through)
                    if found and found[0].ordinal == 4:
                        altered = found[0].model_copy(
                            update={"node": found[0].node.model_copy(update={"reason": "tampered"})}
                        )
                        return altered, canonical_sha256(altered.model_dump(mode="json"))
                    return found

                with monkeypatch.context() as tamper:
                    tamper.setattr(workflow_scalar_interrupt.Ledger, "read_anchor", corrupt_latest)
                    with pytest.raises(store.Conflict, match="checkpoint replay mismatch"):
                        mixed_clock_once(*single_args)
                assert stop_history() == prefix and stop_anchors() == anchors_before
                assert mixed_clock_once(*single_args) == "stopped"
                anchors = stop_anchors()
                assert [a[0] for a in anchors] == [2, 4]
                for ordinal, anchor, digest in anchors:
                    assert canonical_sha256(anchor) == digest
                    assert anchor["frame_hash"] == prefix[ordinal - 1][2]
                    assert anchor["state"]["links"]
                    assert anchor["node"]["value"] is None
                    for child_state in anchor["state"]["control"]["children"].values():
                        for memory in child_state["memory"].values():
                            assert all(
                                memory[k] is None for k in ("last_value", "baseline", "extreme")
                            )

            history = stop_history()
            assert history[:-1] == prefix
            assert history[-1][1]["previous_hash"] == prefix[-1][2]
            assert history[-1][2] == canonical_sha256(history[-1][1])
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT reason FROM workflow.stop_audit WHERE run_id=%s", (single_run,)
                ).fetchone() == ("interrupt",)
                assert c.execute(
                    "SELECT status FROM workflow.committed_mixed_action_outcomes "
                    "WHERE run_id=%s ORDER BY ordinal NULLS LAST",
                    (single_run,),
                ).fetchall() == [("rejected",), ("canceled",)]
                assert mixed_refresh.pending(c, single_run) is None
                proof = c.execute(
                    "SELECT evidence FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                    (single_run,),
                ).fetchone()[0]
                assert proof["stops"]["interrupt"]["effective"] == "TRUE"
                assert proof["scalar_history"]["interrupt"] == {
                    "ordinal": history[-1][0],
                    "frame_hash": history[-1][2],
                    "result_hash": history[-1][3],
                }
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute(
                        "UPDATE workflow.committed_scalar_interrupt_history "
                        "SET ordinal=ordinal WHERE false"
                    )
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute(
                        "UPDATE workflow.committed_scalar_interrupt_anchors "
                        "SET ordinal=ordinal WHERE false"
                    )
            assert mixed_clock_once(*single_args, **action_opts) == "stopped"
            # A crossing may have occurred in a skipped source version and
            # disappeared by the next poll. Do not let a rebuilt FALSE
            # authorize a pending or subsequent action in the same run.
            gap_run = "mixed-interrupt-coverage-gap"
            next_scalar("coverage-seed", "4.4")
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": gap_run,
                        "workflow_id": single_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": single_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{gap_run}/mixed-sequence/seed", json=refresh_body
            )
            assert response.status_code == 200, response.text
            gap_args = (app, dry, reader, OWNER, gap_run)
            assert (
                mixed_clock_once(
                    *gap_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )
            with monkeypatch.context() as interval:
                interval.setattr(workflow_scalar_interrupt, "CHECKPOINT_INTERVAL", 2)
                simulated += timedelta(milliseconds=10)
                assert mixed_clock_once(*gap_args) == "clocked"
                next_scalar("coverage-low", "4.41")
                assert mixed_clock_once(*gap_args, **action_opts) == "evaluated"
                next_scalar("coverage-high", "4.6")
                assert mixed_clock_once(*gap_args, **action_opts) == "evaluated"
                with psycopg.connect(dry) as c:
                    assert mixed_refresh.pending(c, gap_run) is not None
                # Two source commits, no observation of the first head.
                next_scalar("coverage-unobserved-stop", "5.1")
                next_scalar("coverage-latest-low", "4.7")
                assert mixed_clock_once(*gap_args, **action_opts) == "evaluated"
                with psycopg.connect(dry) as c:
                    assert mixed_refresh.pending(c, gap_run) is None
                    assert c.execute(
                        "SELECT status,reason FROM workflow.committed_mixed_refresh_outcomes "
                        "WHERE run_id=%s",
                        (gap_run,),
                    ).fetchall() == [("rejected", "stop_uncertain")]
                    assert c.execute(
                        "SELECT status,intent_id FROM workflow.committed_mixed_action_outcomes "
                        "WHERE run_id=%s",
                        (gap_run,),
                    ).fetchall() == [("rejected", None)]
                    last = c.execute(
                        "SELECT frame FROM workflow.committed_scalar_interrupt_history "
                        "WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
                        (gap_run,),
                    ).fetchone()[0]
                    assert last["coverage"] == "uncertain"
                # More valid originals and cold anchor restoration cannot
                # erase the unresolved historical Stop coverage gap.
                next_scalar("coverage-rearm", "4.4")
                assert mixed_clock_once(*gap_args, **action_opts) == "evaluated"
                next_scalar("coverage-new-action-hit", "4.6")
                assert mixed_clock_once(*gap_args, **action_opts) == "evaluated"
                with psycopg.connect(dry) as c:
                    assert mixed_refresh.pending(c, gap_run) is None
                    assert c.execute(
                        "SELECT count(*) FROM workflow.committed_mixed_action_attempts "
                        "WHERE run_id=%s",
                        (gap_run,),
                    ).fetchone() == (1,)
                    frames = c.execute(
                        "SELECT frame FROM workflow.committed_scalar_interrupt_history "
                        "WHERE run_id=%s ORDER BY ordinal",
                        (gap_run,),
                    ).fetchall()
                    assert [f["coverage"] for (f,) in frames] == [
                        "observed",
                        "observed",
                        "observed",
                        "uncertain",
                        "uncertain",
                        "uncertain",
                    ]
                    anchor = c.execute(
                        "SELECT anchor FROM workflow.committed_scalar_interrupt_anchors "
                        "WHERE run_id=%s AND ordinal=6",
                        (gap_run,),
                    ).fetchone()[0]
                    assert anchor["node"]["reason"] == "interrupt_coverage_uncertain"
                    assert anchor["node"]["effective"] == "UNKNOWN"
                    assert c.execute(
                        "SELECT count(*) FROM workflow.stop_audit WHERE run_id=%s",
                        (gap_run,),
                    ).fetchone() == (0,)
                simulated += timedelta(milliseconds=10)
                assert mixed_clock_once(*gap_args) == "idle"
                # A subsequently proven new crossing still stops the run;
                # uncertainty is not mislabeled as a terminal achievement.
                next_scalar("coverage-proven-stop", "5.2")
                assert mixed_clock_once(*gap_args, **action_opts) == "stopped"
                with psycopg.connect(dry) as c:
                    proof = c.execute(
                        "SELECT evidence FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                        (gap_run,),
                    ).fetchone()[0]
                    assert proof["stops"]["interrupt"]["effective"] == "TRUE"
                    assert proof["scalar_history"]["interrupt"]["ordinal"] == 7
                assert mixed_clock_once(*gap_args, **action_opts) == "stopped"
            # Isolate a broken stateful Stop lane from another independently
            # proven terminal crossing. Both lanes share a pinned child but
            # have separate journals and invocation identities.
            isolated_raw = single_graph.model_dump(mode="json")
            isolated_raw["workflow_id"] = "mixed-isolated-interrupts"
            isolated_raw["nodes"] += [
                node(
                    "halt-backup",
                    "workflow_condition",
                    workflow_id=scalar_child.workflow_id,
                    workflow_version=1,
                    approval_hash=scalar_child.approval_hash(),
                ),
                node("interrupt-backup", "stop"),
            ]
            isolated_raw["edges"].append(edge("halt-backup", "interrupt-backup"))
            isolated_graph = Graph.model_validate(isolated_raw)
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, isolated_graph, 0)
            isolated_run = "mixed-isolated-interrupt-run"
            next_scalar("isolated-seed", "4.4")
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": isolated_run,
                        "workflow_id": isolated_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": isolated_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{isolated_run}/mixed-sequence/seed",
                json=refresh_body,
            )
            assert response.status_code == 200, response.text
            isolated_args = (app, dry, reader, OWNER, isolated_run)
            assert (
                mixed_clock_once(
                    *isolated_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )

            def isolated_history():
                return interrupt_observations(isolated_run)

            with monkeypatch.context() as interval:
                interval.setattr(workflow_scalar_interrupt, "CHECKPOINT_INTERVAL", 2)
                simulated += timedelta(milliseconds=10)
                assert mixed_clock_once(*isolated_args) == "clocked"
                original = isolated_history()
                assert [(r[0], r[1]) for r in original] == [
                    ("interrupt", 1),
                    ("interrupt-backup", 1),
                ]
                next_scalar("isolated-low", "4.41")
                real_seal = workflow_scalar_interrupt.Ledger.seal

                def fail_after_write(ledger, digest):
                    real_seal(ledger, digest)
                    if ledger.stop_id == "interrupt-backup":
                        raise store.Conflict("isolated test after frame and anchor write")

                with monkeypatch.context() as failure:
                    failure.setattr(workflow_scalar_interrupt.Ledger, "seal", fail_after_write)
                    with pytest.raises(store.Conflict, match="isolated test after frame"):
                        mixed_clock_once(*isolated_args, **action_opts)
                assert isolated_history() == original
                with psycopg.connect(dry) as c:
                    assert c.execute(
                        "SELECT count(*) FROM workflow.committed_scalar_interrupt_anchors "
                        "WHERE run_id=%s",
                        (isolated_run,),
                    ).fetchone() == (0,)
                # Unlike a failed independent path, a failed ordinary
                # replay must not erase the independently verified original.
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    old_hash = c.execute(
                        "SELECT frame_hash FROM workflow.committed_mixed_history "
                        "WHERE run_id=%s AND ordinal=2",
                        (isolated_run,),
                    ).fetchone()[0]
                    c.execute(
                        "UPDATE workflow.committed_mixed_history SET frame_hash=%s "
                        "WHERE run_id=%s AND ordinal=2",
                        ("0" * 64, isolated_run),
                    )
                try:
                    with pytest.raises(store.Conflict, match="mixed frame integrity"):
                        mixed_clock_once(*isolated_args, **action_opts)
                    retained = isolated_history()
                    assert [(r[0], r[1]) for r in retained] == [
                        ("interrupt", 1),
                        ("interrupt", 2),
                        ("interrupt-backup", 1),
                        ("interrupt-backup", 2),
                    ]
                    assert all(r[2]["coverage"] == "observed" for r in retained)
                finally:
                    with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                        c.execute(
                            "UPDATE workflow.committed_mixed_history SET frame_hash=%s "
                            "WHERE run_id=%s AND ordinal=2",
                            (old_hash, isolated_run),
                        )
                # A separate observer can consume the same original without
                # ordinary clock or dispatch activity or duplicate history.
                assert mixed_clock_once(*isolated_args, interrupt_only=True) == "observed"
                assert isolated_history() == retained
                assert mixed_clock_once(*isolated_args, **action_opts) == "evaluated"
                assert isolated_history() == retained
                next_scalar("isolated-action-hit", "4.6")
                # Inject a real SQL failure after ordinary writes and an
                # uncommitted market dispatch write. Both must roll back,
                # but the independently observed original must survive.
                real_ordinary = mixed_sequence.replay_ordinary
                with psycopg.connect(dry) as c:
                    normal_before = c.execute(
                        "SELECT ordinal,frame_hash,result_hash "
                        "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal",
                        (isolated_run,),
                    ).fetchall()
                    poll_before = c.execute(
                        "SELECT kind,checked_at,result,continuity_since "
                        "FROM workflow.committed_mixed_polls WHERE run_id=%s ORDER BY kind",
                        (isolated_run,),
                    ).fetchall()
                failed_jobs = []
                no_admit_before = ordinary_state(isolated_run)
                no_admit_market = dispatch_state()
                with psycopg.connect(dry) as c:
                    assert mixed_refresh.pending(c, isolated_run) is None
                no_admit_id = UUID("00000000-0000-0000-0001-000000000118")
                with monkeypatch.context() as same_request:
                    same_request.setattr(mixed_cli, "uuid4", lambda: no_admit_id)
                    unavailable_poll(isolated_args)
                assert ordinary_state(isolated_run) == no_admit_before
                assert poll_state(isolated_run) == poll_before
                assert dispatch_state() == no_admit_market
                retained_without_writer = isolated_history()
                assert [(r[0], r[1]) for r in retained_without_writer] == [
                    ("interrupt", 1),
                    ("interrupt", 2),
                    ("interrupt", 3),
                    ("interrupt-backup", 1),
                    ("interrupt-backup", 2),
                    ("interrupt-backup", 3),
                ]
                assert all(r[2]["coverage"] == "observed" for r in retained_without_writer)

                def fail_ordinary(*args, **kwargs):
                    outcome = real_ordinary(*args, **kwargs)
                    assert outcome is not None
                    conn = args[0]
                    assert mixed_refresh.pending(conn, isolated_run) is not None
                    failed_jobs.append(
                        enqueue(
                            kwargs["dispatch_writer"],
                            "collect",
                            "poll:yfinance",
                            "independent-observation-rollback-test",
                            {"series_id": "UST_3M"},
                        )
                    )
                    conn.execute("SELECT 1/0")
                    raise AssertionError("division by zero must fail")

                with monkeypatch.context() as failure:
                    failure.setattr(mixed_sequence, "replay_ordinary", fail_ordinary)
                    with pytest.raises(DivisionByZero):
                        mixed_clock_once(*isolated_args, **action_opts)
                after_failure = isolated_history()
                assert after_failure == retained_without_writer
                assert [(r[0], r[1]) for r in after_failure] == [
                    ("interrupt", 1),
                    ("interrupt", 2),
                    ("interrupt", 3),
                    ("interrupt-backup", 1),
                    ("interrupt-backup", 2),
                    ("interrupt-backup", 3),
                ]
                assert all(r[2]["coverage"] == "observed" for r in after_failure)
                with psycopg.connect(reader) as c:
                    assert len(failed_jobs) == 1
                    assert (
                        c.execute(
                            "SELECT id FROM ops.jobs WHERE id=%s", (failed_jobs[0],)
                        ).fetchone()
                        is None
                    )
                with psycopg.connect(dry) as c:
                    assert mixed_refresh.pending(c, isolated_run) is None
                    assert (
                        c.execute(
                            "SELECT ordinal,frame_hash,result_hash "
                            "FROM workflow.committed_mixed_history WHERE run_id=%s "
                            "ORDER BY ordinal",
                            (isolated_run,),
                        ).fetchall()
                        == normal_before
                    )
                    assert (
                        c.execute(
                            "SELECT kind,checked_at,result,continuity_since "
                            "FROM workflow.committed_mixed_polls WHERE run_id=%s ORDER BY kind",
                            (isolated_run,),
                        ).fetchall()
                        == poll_before
                    )
                    assert c.execute(
                        "SELECT count(*) FROM workflow.committed_mixed_action_attempts "
                        "WHERE run_id=%s",
                        (isolated_run,),
                    ).fetchone() == (0,)
                with monkeypatch.context() as same_request:
                    same_request.setattr(mixed_cli, "uuid4", lambda: no_admit_id)
                    assert mixed_clock_once(*isolated_args, **action_opts) == "evaluated"
                assert isolated_history() == after_failure
                assert dispatch_state() == no_admit_market
                with psycopg.connect(dry) as c:
                    pending = mixed_refresh.pending(c, isolated_run)
                    assert pending and pending.targets == ()
                    count = c.execute(
                        "SELECT count(*) FROM workflow.committed_mixed_history WHERE run_id=%s",
                        (isolated_run,),
                    ).fetchone()
                    assert count == (len(normal_before) + 1,)
                # Actual privileged corruption in the first path's journal,
                # not a mocked classification of the terminal result.
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    c.execute(
                        "UPDATE workflow.committed_scalar_interrupt_history SET frame_hash=%s "
                        "WHERE run_id=%s AND stop_id='interrupt' AND ordinal=3",
                        ("0" * 64, isolated_run),
                    )
                corrupted = isolated_history()
                # The independent enrolled lane must not depend on the
                # ordinary condition ledger or a fresh normal clock poll.
                # Keep the original enrollment seed intact.
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    changed = c.execute(
                        "UPDATE workflow.committed_mixed_history SET frame_hash=%s "
                        "WHERE run_id=%s AND ordinal=(SELECT max(ordinal) "
                        "FROM workflow.committed_mixed_history WHERE run_id=%s) "
                        "AND ordinal>1",
                        ("0" * 64, isolated_run, isolated_run),
                    )
                    assert changed.rowcount == 1
                    c.execute(
                        "UPDATE workflow.committed_mixed_polls SET "
                        "checked_at=clock_timestamp()-interval '121 seconds', "
                        "continuity_since=clock_timestamp()-interval '122 seconds' "
                        "WHERE run_id=%s AND kind='clock'",
                        (isolated_run,),
                    )
                next_scalar("isolated-terminal", "5.1")
                market_before_stop = dispatch_state()
                polls_before_stop = poll_state(isolated_run)
                unavailable_poll(isolated_args, stops=True)
                assert dispatch_state() == market_before_stop
                assert poll_state(isolated_run) == polls_before_stop
                history = isolated_history()
                assert history[:-1] == corrupted
                assert history[-1][:2] == ("interrupt-backup", 4)
                with psycopg.connect(dry) as c:
                    proof, proof_hash = c.execute(
                        "SELECT evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                        "WHERE run_id=%s",
                        (isolated_run,),
                    ).fetchone()
                    assert canonical_sha256(proof) == proof_hash
                    assert proof["stops"]["interrupt"]["effective"] == "UNKNOWN"
                    assert proof["stops"]["interrupt"]["reason"] == "interrupt_path_unverified"
                    assert proof["stops"]["interrupt-backup"]["effective"] == "TRUE"
                    assert proof["scalar_history"] == {
                        "interrupt-backup": {
                            "ordinal": 4,
                            "frame_hash": history[-1][3],
                            "result_hash": history[-1][4],
                        },
                    }
                    assert (
                        c.execute(
                            "SELECT count(*) FROM workflow.committed_mixed_history WHERE run_id=%s",
                            (isolated_run,),
                        ).fetchone()
                        == count
                    )
                    assert c.execute(
                        "SELECT status,reason,intent_id "
                        "FROM workflow.committed_mixed_action_outcomes "
                        "WHERE run_id=%s",
                        (isolated_run,),
                    ).fetchall() == [("canceled", "interrupt_stop", None)]
                    assert c.execute(
                        "SELECT status,reason FROM workflow.committed_mixed_refresh_outcomes "
                        "WHERE run_id=%s",
                        (isolated_run,),
                    ).fetchall() == [("canceled", "interrupt_stop")]
                    assert c.execute(
                        "SELECT reason FROM workflow.stop_audit WHERE run_id=%s",
                        (isolated_run,),
                    ).fetchall() == [("interrupt",)]
                stopped_state = ordinary_state(isolated_run)
                unavailable_poll(isolated_args, stops=True)
                assert mixed_clock_once(*isolated_args, **action_opts) == "stopped"
                assert isolated_history() == history
                assert ordinary_state(isolated_run) == stopped_state
                assert dispatch_state() == market_before_stop
            # Level-only Stop can also have transiently fired between polls.
            # Its latest FALSE is insufficient after a skipped source version.
            level_raw = single_graph.model_dump(mode="json")
            level_raw["workflow_id"] = "mixed-level-coverage"
            level_raw["nodes"] = [
                node("halt", "indicator", series_id="UST_10Y", unit="percent", threshold="5")
                if n["node_id"] == "halt"
                else n
                for n in level_raw["nodes"]
            ]
            level_graph = Graph.model_validate(level_raw)
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, level_graph, 0)
            level_run = "mixed-level-coverage-run"
            next_scalar("level-coverage-seed", "4.4")
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": level_run,
                        "workflow_id": level_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": level_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{level_run}/mixed-sequence/seed",
                json=refresh_body,
            )
            assert response.status_code == 200, response.text
            level_args = (app, dry, reader, OWNER, level_run)
            assert (
                mixed_clock_once(
                    *level_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )

            def level_history():
                with psycopg.connect(dry) as c:
                    return c.execute(
                        "SELECT ordinal,frame FROM workflow.committed_scalar_interrupt_history "
                        "WHERE run_id=%s ORDER BY ordinal",
                        (level_run,),
                    ).fetchall()

            initial_history = level_history()
            assert len(initial_history) == 1
            assert initial_history[0][1]["as_of"] == simulated.isoformat().replace("+00:00", "Z")
            assert initial_history[0][1]["coverage"] == "observed"
            with psycopg.connect(dry) as c:
                manifest, digest = c.execute(
                    "SELECT proof,proof_hash FROM workflow.committed_interrupt_enrollments "
                    "WHERE run_id=%s",
                    (level_run,),
                ).fetchone()
                assert canonical_sha256(manifest) == digest
                assert manifest["terminal_hash"] is None
                assert manifest["seed_ordinal"] == 1
                assert manifest["paths"]["interrupt"]["frame_hash"] == canonical_sha256(
                    initial_history[0][1]
                )
                assert c.execute(
                    "SELECT interrupt_baseline_required FROM workflow.committed_mixed_workers "
                    "WHERE run_id=%s",
                    (level_run,),
                ).fetchone() == (True,)
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute(
                        "UPDATE workflow.committed_interrupt_enrollments "
                        "SET proof=proof WHERE false"
                    )
            assert (
                mixed_clock_once(
                    *level_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )
            assert level_history() == initial_history

            with monkeypatch.context() as interval:
                interval.setattr(workflow_scalar_interrupt, "CHECKPOINT_INTERVAL", 2)
                simulated += timedelta(milliseconds=10)
                assert mixed_clock_once(*level_args) == "clocked"
                next_scalar("level-coverage-low", "4.41")
                assert mixed_clock_once(*level_args, **action_opts) == "evaluated"
                next_scalar("level-coverage-action-hit", "4.6")
                assert mixed_clock_once(*level_args, **action_opts) == "evaluated"
                with psycopg.connect(dry) as c:
                    assert mixed_refresh.pending(c, level_run) is not None
                assert [f["coverage"] for _, f in level_history()] == ["observed"] * 3
                next_scalar("level-coverage-missed-stop", "5.1")
                next_scalar("level-coverage-latest-low", "4.7")
                assert mixed_clock_once(*level_args, **action_opts) == "evaluated"
                next_scalar("level-coverage-rearm", "4.4")
                assert mixed_clock_once(*level_args, **action_opts) == "evaluated"
                next_scalar("level-coverage-new-action", "4.6")
                assert mixed_clock_once(*level_args, **action_opts) == "evaluated"
                with psycopg.connect(dry) as c:
                    assert mixed_refresh.pending(c, level_run) is None
                    assert c.execute(
                        "SELECT status,reason FROM workflow.committed_mixed_refresh_outcomes "
                        "WHERE run_id=%s",
                        (level_run,),
                    ).fetchall() == [("rejected", "stop_uncertain")]
                    assert c.execute(
                        "SELECT status,intent_id FROM workflow.committed_mixed_action_outcomes "
                        "WHERE run_id=%s",
                        (level_run,),
                    ).fetchall() == [("rejected", None)]
                    anchor = c.execute(
                        "SELECT anchor FROM workflow.committed_scalar_interrupt_anchors "
                        "WHERE run_id=%s AND ordinal=6",
                        (level_run,),
                    ).fetchone()[0]
                    assert anchor["node"]["reason"] == "interrupt_coverage_uncertain"
                history = level_history()
                assert [f["coverage"] for _, f in history] == ["observed"] * 3 + ["uncertain"] * 3
                # The original frame is older than the bounded replay suffix.
                # Its independent enrollment link must still reject tampering.
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    c.execute(
                        "UPDATE workflow.committed_scalar_interrupt_history SET frame_hash=%s "
                        "WHERE run_id=%s AND ordinal=1",
                        ("0" * 64, level_run),
                    )
                simulated += timedelta(milliseconds=10)
                try:
                    with pytest.raises(store.Conflict, match="interrupt enrollment origin binding"):
                        mixed_clock_once(*level_args)
                finally:
                    with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                        c.execute(
                            "UPDATE workflow.committed_scalar_interrupt_history SET frame_hash=%s "
                            "WHERE run_id=%s AND ordinal=1",
                            (manifest["paths"]["interrupt"]["frame_hash"], level_run),
                        )
                assert level_history() == history
                # A currently proven stateless TRUE keeps its direct priority
                # even if the historical proof lane is itself corrupt.
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    c.execute(
                        "UPDATE workflow.committed_scalar_interrupt_history SET frame_hash=%s "
                        "WHERE run_id=%s AND ordinal=6",
                        ("0" * 64, level_run),
                    )
                next_scalar("level-coverage-proven-stop", "5.2")
                assert mixed_clock_once(*level_args, **action_opts) == "stopped"
                with psycopg.connect(dry) as c:
                    proof = c.execute(
                        "SELECT evidence FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                        (level_run,),
                    ).fetchone()[0]
                    assert proof["stops"]["interrupt"]["effective"] == "TRUE"
                    assert "scalar_history" not in proof
                    assert c.execute(
                        "SELECT count(*) FROM workflow.committed_mixed_action_attempts "
                        "WHERE run_id=%s",
                        (level_run,),
                    ).fetchone() == (1,)
                assert level_history() == history
                assert mixed_clock_once(*level_args, **action_opts) == "stopped"
            # First current TRUE is evaluated before enrollment becomes active.
            # The registration FK remains as audit evidence, but the run
            # commits stopped, never as an active worker.
            initial_stop_run = "mixed-initial-level-stop"
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": initial_stop_run,
                        "workflow_id": level_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": level_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{initial_stop_run}/mixed-sequence/seed",
                json=refresh_body,
            )
            assert response.status_code == 200, response.text
            initial_stop_args = (app, dry, reader, OWNER, initial_stop_run)
            assert (
                mixed_clock_once(
                    *initial_stop_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "stopped"
            )
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_workers WHERE run_id=%s",
                    (initial_stop_run,),
                ).fetchone() == (1,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_history WHERE run_id=%s",
                    (initial_stop_run,),
                ).fetchone() == (1,)
                proof = c.execute(
                    "SELECT evidence FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                    (initial_stop_run,),
                ).fetchone()[0]
                assert proof["stops"]["interrupt"]["effective"] == "TRUE"
                assert "scalar_history" not in proof
                enrollment, enrollment_hash = c.execute(
                    "SELECT proof,proof_hash FROM workflow.committed_interrupt_enrollments "
                    "WHERE run_id=%s",
                    (initial_stop_run,),
                ).fetchone()
                assert canonical_sha256(enrollment) == enrollment_hash
                assert enrollment["terminal_hash"] == canonical_sha256(proof)
                assert enrollment["paths"] == {}
            assert mixed_clock_once(*initial_stop_args) == "stopped"
            # Session68: one committed scalar outbox advance is captured
            # through the same independent receipt FIFO, not a second
            # condition-only ingress run or a reconstructed historical quote.
            next_scalar("event-bridge-seed", "4.4")
            bridge_run = "mixed-event-bridge-stop"
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": bridge_run,
                        "workflow_id": level_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": level_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{bridge_run}/mixed-sequence/seed", json=refresh_body
            )
            assert response.status_code == 200, response.text
            bridge_args = (app, dry, reader, OWNER, bridge_run)
            assert (
                mixed_clock_once(
                    *bridge_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )
            assert mixed_clock_once(*bridge_args, capture_market_event=True) == "idle"
            next_scalar("event-bridge-low", "4.41")
            assert mixed_clock_once(*bridge_args, capture_market_event=True) == "received_interrupt"
            assert mixed_clock_once(*bridge_args, capture_market_event=True) == "idle"
            with psycopg.connect(dry) as c:
                event_receipts = c.execute(
                    "SELECT receipt,receipt_hash FROM workflow.committed_interrupt_receipts "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (bridge_run,),
                ).fetchall()
                assert len(event_receipts) == 1
                assert canonical_sha256(event_receipts[0][0]) == event_receipts[0][1]
                assert (
                    event_receipts[0][0]["event_origin"]
                    == event_receipts[0][0]["scalars"]["UST_10Y"]
                )
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s",
                    (bridge_run,),
                ).fetchone() == (0,)
            next_scalar("event-bridge-high", "5.1")
            bridge_stop_at = simulated
            assert mixed_clock_once(*bridge_args, capture_market_event=True) == "received_interrupt"
            next_scalar("event-bridge-after", "4.4")
            assert mixed_clock_once(*bridge_args, capture_market_event=True) == "received_interrupt"
            assert mixed_clock_once(*bridge_args, interrupt_only=True) == "stopped"
            with psycopg.connect(dry) as c:
                stop_at, evidence = c.execute(
                    "SELECT as_of,evidence FROM workflow.committed_mixed_interrupts "
                    "WHERE run_id=%s",
                    (bridge_run,),
                ).fetchone()
                assert stop_at == bridge_stop_at
                assert evidence["stops"]["interrupt"]["effective"] == "TRUE"
                assert c.execute(
                    "SELECT ordinal,outcome->>'result' "
                    "FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (bridge_run,),
                ).fetchall() == [(1, "clear"), (2, "stopped")]
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                    (bridge_run,),
                ).fetchone() == (3,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                    (bridge_run,),
                ).fetchone() == (0,)
            # Missing the immediately following event cannot be repaired by
            # labeling a newer current quote as the old event.
            next_scalar("event-bridge-gap-seed", "4.4")
            gap_bridge_run = "mixed-event-bridge-gap"
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": gap_bridge_run,
                        "workflow_id": level_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": level_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{gap_bridge_run}/mixed-sequence/seed", json=refresh_body
            )
            assert response.status_code == 200, response.text
            gap_args = (app, dry, reader, OWNER, gap_bridge_run)
            assert (
                mixed_clock_once(
                    *gap_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )
            next_scalar("event-bridge-gap-first", "4.45")
            next_scalar("event-bridge-gap-second", "4.46")
            with pytest.raises(store.Conflict, match="skipped source event"):
                mixed_clock_once(*gap_args, capture_market_event=True)
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                    (gap_bridge_run,),
                ).fetchone() == (0,)
            # Session69: several approved scalar dependencies, but only one
            # advanced source per *witnessed* market snapshot. Order is the
            # explicit receipt observation order, not a claimed provider
            # cross-source commit order.
            multi_child = Graph.model_validate(
                {
                    **graph_data(),
                    "workflow_id": "mixed-serial-sources-child",
                    "reset_policy": {"calendar_version": XNYS_VERSION},
                    "nodes": [
                        node(
                            "ten",
                            "indicator",
                            series_id="UST_10Y",
                            unit="percent",
                            threshold="5",
                        ),
                        node(
                            "three",
                            "indicator",
                            series_id="UST_3M",
                            unit="percent",
                            threshold="3",
                        ),
                        node("both", "logic", operator="AND"),
                        node("out", "condition_result"),
                    ],
                    "edges": [edge("ten", "both"), edge("three", "both"), edge("both", "out")],
                }
            )
            multi_raw = level_graph.model_dump(mode="json")
            multi_raw["workflow_id"] = "mixed-serial-sources"
            multi_raw["nodes"] = [
                node(
                    "halt",
                    "workflow_condition",
                    workflow_id=multi_child.workflow_id,
                    workflow_version=1,
                    approval_hash=multi_child.approval_hash(),
                )
                if n["node_id"] == "halt"
                else n
                for n in multi_raw["nodes"]
            ]
            multi_graph = Graph.model_validate(multi_raw)
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, multi_child, 0)
                store.save_definition(c, OWNER, multi_graph, 0)

            def next_three_month(key, value):
                nonlocal simulated
                simulated += timedelta(milliseconds=20)
                stamp = simulated - timedelta(milliseconds=5)
                write(Candidate("UST_3M", key, value, stamp, stamp, stamp))
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    c.execute(
                        "UPDATE ops.outbox SET envelope=jsonb_set(envelope,"
                        "'{committed_at}',to_jsonb(%s::text)) "
                        "WHERE aggregate_id='UST_3M' AND aggregate_version=("
                        "SELECT version FROM market.series_versions WHERE series_id='UST_3M')",
                        (simulated.isoformat(),),
                    )

            def create_multi(run_id):
                next_scalar(run_id + "-seed-ten", "4.4")
                next_three_month(run_id + "-seed-three", "3.1")
                response = owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": run_id,
                        "workflow_id": multi_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": multi_graph.approval_hash(),
                    },
                )
                assert response.status_code == 200, response.text
                response = owner.post(
                    ROOT + f"/dry-runs/{run_id}/mixed-sequence/seed",
                    json=refresh_body,
                )
                assert response.status_code == 200, response.text
                assert response.json()["source_quality_ok"]
                arguments = (app, dry, reader, OWNER, run_id)
                assert (
                    mixed_clock_once(
                        *arguments,
                        enroll=True,
                        poll_scope="yahoo-treasury",
                        intent_enabled=True,
                    )
                    == "active"
                )
                return arguments

            serial_run = "mixed-serial-source-stop"
            serial_args = create_multi(serial_run)
            assert mixed_clock_once(*serial_args, capture_market_vector=True) == "idle"
            next_scalar("serial-10-low", "4.41")
            assert (
                mixed_clock_once(*serial_args, capture_market_vector=True) == "received_interrupt"
            )
            assert mixed_clock_once(*serial_args, capture_market_vector=True) == "idle"
            next_three_month("serial-3-advance", "3.2")
            assert (
                mixed_clock_once(*serial_args, capture_market_vector=True) == "received_interrupt"
            )
            next_scalar("serial-10-true", "5.1")
            serial_stop_at = simulated
            assert (
                mixed_clock_once(*serial_args, capture_market_vector=True) == "received_interrupt"
            )
            next_scalar("serial-10-suffix", "4.4")
            assert (
                mixed_clock_once(*serial_args, capture_market_vector=True) == "received_interrupt"
            )
            with psycopg.connect(dry) as c:
                receipt_rows = c.execute(
                    "SELECT ordinal,receipt,receipt_hash "
                    "FROM workflow.committed_interrupt_receipts "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (serial_run,),
                ).fetchall()
                assert len(receipt_rows) == 4
                assert [row[1]["event_origin"]["series_id"] for row in receipt_rows] == [
                    "UST_10Y",
                    "UST_3M",
                    "UST_10Y",
                    "UST_10Y",
                ]
                assert all(
                    set(row[1]["scalars"]) == {"UST_10Y", "UST_3M"}
                    and canonical_sha256(row[1]) == row[2]
                    for row in receipt_rows
                )
            assert mixed_clock_once(*serial_args, interrupt_only=True) == "stopped"
            with psycopg.connect(dry) as c:
                terminal_at, terminal = c.execute(
                    "SELECT as_of,evidence FROM workflow.committed_mixed_interrupts "
                    "WHERE run_id=%s",
                    (serial_run,),
                ).fetchone()
                assert terminal_at == serial_stop_at
                assert terminal["interrupt_receipt_hash"] == receipt_rows[2][2]
                assert c.execute(
                    "SELECT ordinal,outcome->>'result' "
                    "FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (serial_run,),
                ).fetchall() == [(1, "clear"), (2, "clear"), (3, "stopped")]
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                    (serial_run,),
                ).fetchone() == (0,)
            concurrent_run = "mixed-serial-source-unordered"
            concurrent_args = create_multi(concurrent_run)
            next_scalar("simultaneous-ten", "4.45")
            next_three_month("simultaneous-three", "3.15")
            with pytest.raises(store.Conflict, match="unordered simultaneous"):
                mixed_clock_once(*concurrent_args, capture_market_vector=True)
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                    (concurrent_run,),
                ).fetchone() == (0,)
            skipped_run = "mixed-serial-source-gap"
            skipped_args = create_multi(skipped_run)
            next_scalar("serial-missed-1", "4.45")
            next_scalar("serial-missed-2", "4.46")
            with pytest.raises(store.Conflict, match="skipped source event"):
                mixed_clock_once(*skipped_args, capture_market_vector=True)
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                    (skipped_run,),
                ).fetchone() == (0,)
            # Session70: each group member's committed market outbox event
            # is witnessed individually; no independent Group event or
            # inferred ordering of two changed member prices is invented.
            group_raw = level_graph.model_dump(mode="json")
            group_raw["workflow_id"] = "mixed-group-price-event"
            group_pin = dict(
                group_id=definition.group_id,
                group_version=definition.version,
                group_checksum=definition.checksum(),
                policy_checksum=policy.checksum(),
                metric="GROUP_AVG_RETURN",
            )
            group_raw["nodes"] = [
                node(
                    "c",
                    "group_condition",
                    **group_pin,
                    threshold="999",
                )
                if n["node_id"] == "c"
                else node(
                    "halt",
                    "group_condition",
                    **group_pin,
                    threshold="15",
                )
                if n["node_id"] == "halt"
                else n
                for n in group_raw["nodes"]
            ]
            group_action_graph = Graph.model_validate(group_raw)
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, group_action_graph, 0)

            def next_group_price(symbol, value):
                nonlocal simulated
                simulated += timedelta(milliseconds=20)
                stamp = simulated - timedelta(milliseconds=5)
                write(price(symbol, value, stamp))
                with psycopg.connect(admin, dbname="autoaxe_market") as c:
                    c.execute(
                        "UPDATE ops.outbox SET envelope=jsonb_set(envelope,"
                        "'{committed_at}',to_jsonb(%s::text)) "
                        "WHERE aggregate_id=%s AND aggregate_version=("
                        "SELECT version FROM market.series_versions WHERE series_id=%s)",
                        (
                            simulated.isoformat(),
                            f"{symbol}_REGULAR_PRICE",
                            f"{symbol}_REGULAR_PRICE",
                        ),
                    )

            def create_group_event_run(run_id):
                next_group_price("NVDA", "102")
                next_group_price("QLD", "51")
                response = owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": run_id,
                        "workflow_id": group_action_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": group_action_graph.approval_hash(),
                    },
                )
                assert response.status_code == 200, response.text
                response = owner.post(
                    ROOT + f"/dry-runs/{run_id}/mixed-sequence/seed",
                    json=refresh_body,
                )
                assert response.status_code == 200, response.text
                assert response.json()["source_quality_ok"]
                args = (app, dry, reader, OWNER, run_id)
                assert (
                    mixed_clock_once(
                        *args, enroll=True, poll_scope="yahoo-treasury", intent_enabled=True
                    )
                    == "active"
                )
                return args

            price_run = "mixed-group-price-witness"
            price_args = create_group_event_run(price_run)
            assert mixed_clock_once(*price_args, capture_group_event=True) == "idle"
            next_group_price("NVDA", "103")
            assert mixed_clock_once(*price_args, capture_group_event=True) == "received_interrupt"
            assert mixed_clock_once(*price_args, capture_group_event=True) == "idle"
            next_group_price("QLD", "52")
            assert mixed_clock_once(*price_args, capture_group_event=True) == "received_interrupt"
            next_group_price("NVDA", "145")
            group_terminal_at = simulated
            assert mixed_clock_once(*price_args, capture_group_event=True) == "received_interrupt"
            next_group_price("NVDA", "105")
            assert mixed_clock_once(*price_args, capture_group_event=True) == "received_interrupt"
            with psycopg.connect(dry) as c:
                group_receipts = c.execute(
                    "SELECT ordinal,receipt,receipt_hash "
                    "FROM workflow.committed_interrupt_receipts "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (price_run,),
                ).fetchall()
                assert len(group_receipts) == 4
                assert [
                    entry[1]["group_event_origin"]["current"]["series_id"]
                    for entry in group_receipts
                ] == [
                    "NVDA_REGULAR_PRICE",
                    "QLD_REGULAR_PRICE",
                    "NVDA_REGULAR_PRICE",
                    "NVDA_REGULAR_PRICE",
                ]
                assert all(
                    entry[1]["scalars"] == {}
                    and len(entry[1]["groups"]) == 1
                    and canonical_sha256(entry[1]) == entry[2]
                    for entry in group_receipts
                )
            assert mixed_clock_once(*price_args, interrupt_only=True) == "stopped"
            with psycopg.connect(dry) as c:
                stop_at, evidence = c.execute(
                    "SELECT as_of,evidence FROM workflow.committed_mixed_interrupts "
                    "WHERE run_id=%s",
                    (price_run,),
                ).fetchone()
                assert stop_at == group_terminal_at
                assert evidence["interrupt_receipt_hash"] == group_receipts[2][2]
                assert c.execute(
                    "SELECT ordinal,outcome->>'result' "
                    "FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (price_run,),
                ).fetchall() == [(1, "clear"), (2, "clear"), (3, "stopped")]
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                    (price_run,),
                ).fetchone() == (0,)
            group_collision = "mixed-group-price-collision"
            collision_args = create_group_event_run(group_collision)
            next_group_price("NVDA", "104")
            next_group_price("QLD", "52")
            with pytest.raises(store.Conflict, match="unordered simultaneous"):
                mixed_clock_once(*collision_args, capture_group_event=True)
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                    (group_collision,),
                ).fetchone() == (0,)
            group_gap = "mixed-group-price-gap"
            gap_group_args = create_group_event_run(group_gap)
            next_group_price("NVDA", "103")
            next_group_price("NVDA", "104")
            with pytest.raises(store.Conflict, match="skipped source event"):
                mixed_clock_once(*gap_group_args, capture_group_event=True)
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                    (group_gap,),
                ).fetchone() == (0,)
            # A first nonterminal independent observation is retained even
            # when the ordinary clock gate prevents evaluation. The next
            # observed TRUE stops immediately, before any normal frame.
            stale_run = "mixed-stop-before-first-clock"
            next_scalar("stale-clock-seed", "4.4")
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": stale_run,
                        "workflow_id": level_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": level_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{stale_run}/mixed-sequence/seed", json=refresh_body
            )
            assert response.status_code == 200, response.text
            stale_args = (app, dry, reader, OWNER, stale_run)
            assert (
                mixed_clock_once(
                    *stale_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )
            next_scalar("stale-clock-low", "4.41")
            assert mixed_clock_once(*stale_args, interrupt_only=True) == "observed"
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_polls WHERE run_id=%s",
                    (stale_run,),
                ).fetchone() == (0,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_history WHERE run_id=%s",
                    (stale_run,),
                ).fetchone() == (1,)
            assert mixed_clock_once(*stale_args, **action_opts) == "waiting_clock_poll"
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_history WHERE run_id=%s",
                    (stale_run,),
                ).fetchone() == (1,)
                assert c.execute(
                    "SELECT ordinal,frame->>'coverage' "
                    "FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (stale_run,),
                ).fetchall() == [(1, "observed"), (2, "observed")]
            next_scalar("stale-clock-stop", "5.1")
            first_stop_at = simulated
            assert mixed_clock_once(*stale_args, capture_interrupt=True) == "received_interrupt"
            assert mixed_clock_once(*stale_args, capture_interrupt=True) == "received_interrupt"
            next_scalar("stale-clock-transient-low", "4.4")
            assert mixed_clock_once(*stale_args, capture_interrupt=True) == "received_interrupt"
            with psycopg.connect(dry) as c:
                queued = c.execute(
                    "SELECT ordinal,as_of,receipt,receipt_hash "
                    "FROM workflow.committed_interrupt_receipts WHERE run_id=%s ORDER BY ordinal",
                    (stale_run,),
                ).fetchall()
                assert len(queued) == 2
                assert queued[0][1] == first_stop_at
                assert queued[1][2]["previous_hash"] == queued[0][3]
                assert all(canonical_sha256(r[2]) == r[3] for r in queued)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s",
                    (stale_run,),
                ).fetchone() == (0,)
                with pytest.raises(InsufficientPrivilege), c.transaction():
                    c.execute(
                        "UPDATE workflow.committed_interrupt_receipts "
                        "SET receipt=receipt WHERE false"
                    )
            # The current market is FALSE. The queued first TRUE must win
            # even before a normal clock or dispatch writer is available.
            assert mixed_clock_once(*stale_args, **action_opts) == "stopped"
            with psycopg.connect(dry) as c:
                terminal = c.execute(
                    "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                    "WHERE run_id=%s",
                    (stale_run,),
                ).fetchone()
                assert terminal[0] == first_stop_at
                assert terminal[1]["stops"]["interrupt"]["effective"] == "TRUE"
                assert canonical_sha256(terminal[1]) == terminal[2]
                assert terminal[1]["interrupt_receipt_hash"] == queued[0][3]
                outcomes = c.execute(
                    "SELECT ordinal,outcome,outcome_hash "
                    "FROM workflow.committed_interrupt_receipt_outcomes WHERE run_id=%s",
                    (stale_run,),
                ).fetchall()
                assert len(outcomes) == 1 and outcomes[0][0] == 1
                assert outcomes[0][1]["result"] == "stopped"
                assert outcomes[0][1]["terminal_hash"] == terminal[2]
                assert canonical_sha256(outcomes[0][1]) == outcomes[0][2]
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_history WHERE run_id=%s",
                    (stale_run,),
                ).fetchone() == (1,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                    (stale_run,),
                ).fetchone() == (0,)
            next_scalar("stale-clock-after-stop", "4.4")
            assert mixed_clock_once(*stale_args, interrupt_only=True) == "stopped"
            assert mixed_clock_once(*stale_args, **action_opts) == "stopped"
            with psycopg.connect(dry) as c:
                assert (
                    c.execute(
                        "SELECT as_of,evidence,evidence_hash "
                        "FROM workflow.committed_mixed_interrupts "
                        "WHERE run_id=%s",
                        (stale_run,),
                    ).fetchone()
                    == terminal
                )
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s",
                    (stale_run,),
                ).fetchone() == (1,)
            # Stateful crossing: capture consecutive originals without
            # evaluating, then consume the first terminal prefix. A bad
            # earlier hash must roll back, while a later unconsumed suffix
            # must not delay the already proven terminal.
            queued_run = "mixed-queued-stateful-interrupt"
            next_scalar("queued-stateful-seed", "4.4")
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": queued_run,
                        "workflow_id": single_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": single_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{queued_run}/mixed-sequence/seed", json=refresh_body
            )
            assert response.status_code == 200, response.text
            queued_args = (app, dry, reader, OWNER, queued_run)
            with pytest.raises(store.Conflict, match="enrolled action run"):
                mixed_clock_once(*queued_args, capture_interrupt=True)
            assert (
                mixed_clock_once(
                    *queued_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )
            next_scalar("queued-stateful-low", "4.41")
            assert mixed_clock_once(*queued_args, capture_interrupt=True) == "received_interrupt"
            next_scalar("queued-stateful-low2", "4.42")
            assert mixed_clock_once(*queued_args, capture_interrupt=True) == "received_interrupt"
            # Drain a nonterminal prefix, including a capture at the exact
            # current timestamp. A later worker must restore both origins.
            assert mixed_clock_once(*queued_args, interrupt_only=True) == "observed"
            assert mixed_clock_once(*queued_args, interrupt_only=True) == "observed"
            with psycopg.connect(dry) as c:
                applied = c.execute(
                    "SELECT ordinal,receipt_hash FROM workflow.committed_interrupt_receipts "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (queued_run,),
                ).fetchall()
                frames = c.execute(
                    "SELECT ordinal,frame->>'receipt_hash' "
                    "FROM workflow.committed_scalar_interrupt_history WHERE run_id=%s "
                    "ORDER BY ordinal",
                    (queued_run,),
                ).fetchall()
                assert frames == [(1, None), (2, applied[0][1]), (3, applied[1][1])]
            # Older consumed origin is not the current cursor. The path
            # ledger still verifies it on bounded restore.
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                    "WHERE run_id=%s AND ordinal=1",
                    ("0" * 64, queued_run),
                )
            try:
                with pytest.raises(store.Conflict, match="interrupt receipt integrity"):
                    mixed_clock_once(*queued_args, interrupt_only=True)
            finally:
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    c.execute(
                        "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                        "WHERE run_id=%s AND ordinal=1",
                        (applied[0][1], queued_run),
                    )
            next_scalar("queued-stateful-low3", "4.43")
            assert mixed_clock_once(*queued_args, capture_interrupt=True) == "received_interrupt"
            next_scalar("queued-stateful-high", "5.1")
            cross_at = simulated
            assert mixed_clock_once(*queued_args, capture_interrupt=True) == "received_interrupt"
            next_scalar("queued-stateful-after", "4.4")
            assert mixed_clock_once(*queued_args, capture_interrupt=True) == "received_interrupt"
            from autoaxe.infrastructure import workflow_interrupt_receipts

            with monkeypatch.context() as capacity:
                capacity.setattr(workflow_interrupt_receipts, "MAX_PENDING", 3)
                simulated += timedelta(milliseconds=10)
                with pytest.raises(store.Conflict, match="time or capacity"):
                    mixed_clock_once(*queued_args, capture_interrupt=True)
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                original_hashes = c.execute(
                    "SELECT receipt_hash FROM workflow.committed_interrupt_receipts "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (queued_run,),
                ).fetchall()
                c.execute(
                    "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                    "WHERE run_id=%s AND ordinal IN (3,5)",
                    ("0" * 64, queued_run),
                )
            with pytest.raises(store.Conflict, match="receipt integrity"):
                mixed_clock_once(*queued_args, interrupt_only=True)
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s",
                    (queued_run,),
                ).fetchone() == (2,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id=%s",
                    (queued_run,),
                ).fetchone() == (3,)
            with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                c.execute(
                    "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                    "WHERE run_id=%s AND ordinal=3",
                    (original_hashes[2][0], queued_run),
                )
            try:
                assert mixed_clock_once(*queued_args, interrupt_only=True) == "stopped"
            finally:
                with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
                    c.execute(
                        "UPDATE workflow.committed_interrupt_receipts SET receipt_hash=%s "
                        "WHERE run_id=%s AND ordinal=5",
                        (original_hashes[4][0], queued_run),
                    )
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT ordinal,outcome->>'result' "
                    "FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (queued_run,),
                ).fetchall() == [(1, "clear"), (2, "clear"), (3, "clear"), (4, "stopped")]
                terminal_at, evidence = c.execute(
                    "SELECT as_of,evidence FROM workflow.committed_mixed_interrupts "
                    "WHERE run_id=%s",
                    (queued_run,),
                ).fetchone()
                assert terminal_at == cross_at
                assert evidence["interrupt_receipt_hash"] == original_hashes[3][0]
                assert evidence["scalar_history"]["interrupt"]["ordinal"] == 5
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id=%s",
                    (queued_run,),
                ).fetchone() == (5,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_history WHERE run_id=%s",
                    (queued_run,),
                ).fetchone() == (1,)
            assert mixed_clock_once(*queued_args, capture_interrupt=True) == "stopped"
            # Distinct originals missed after enrollment, before the first
            # Clock poll, must be fenced from the enrolled starting vector.
            first_gap_run = "mixed-first-poll-gap"
            next_scalar("first-gap-seed", "4.4")
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": first_gap_run,
                        "workflow_id": level_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": level_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{first_gap_run}/mixed-sequence/seed",
                json=refresh_body,
            )
            assert response.status_code == 200, response.text
            first_gap_args = (app, dry, reader, OWNER, first_gap_run)
            # Failed first capture is not allowed to register a worker or
            # leave a partial initial journal, even after a frame INSERT.
            real_initial_seal = workflow_scalar_interrupt.Ledger.seal

            def failed_initial_seal(ledger, digest):
                real_initial_seal(ledger, digest)
                raise store.Conflict("initial interrupt write failure")

            with monkeypatch.context() as failure:
                failure.setattr(workflow_scalar_interrupt.Ledger, "seal", failed_initial_seal)
                with pytest.raises(store.Conflict, match="initial interrupt write failure"):
                    mixed_clock_once(
                        *first_gap_args,
                        enroll=True,
                        poll_scope="yahoo-treasury",
                        intent_enabled=True,
                    )
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_workers WHERE run_id=%s",
                    (first_gap_run,),
                ).fetchone() == (0,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id=%s",
                    (first_gap_run,),
                ).fetchone() == (0,)
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_interrupt_enrollments WHERE run_id=%s",
                    (first_gap_run,),
                ).fetchone() == (0,)
            assert (
                mixed_clock_once(
                    *first_gap_args,
                    enroll=True,
                    poll_scope="yahoo-treasury",
                    intent_enabled=True,
                )
                == "active"
            )
            next_scalar("first-gap-missed", "5.1")
            next_scalar("first-gap-latest", "4.4")
            assert mixed_clock_once(*first_gap_args) in {"clocked", "idle"}
            with psycopg.connect(dry) as c:
                frames = c.execute(
                    "SELECT frame FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (first_gap_run,),
                ).fetchall()
                assert [f["coverage"] for (f,) in frames] == ["observed", "uncertain"]
            next_scalar("first-gap-action-hit", "4.6")
            assert mixed_clock_once(*first_gap_args, **action_opts) == "evaluated"
            with psycopg.connect(dry) as c:
                assert c.execute(
                    "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                    (first_gap_run,),
                ).fetchone() == (0,)
                assert mixed_refresh.pending(c, first_gap_run) is None
            next_scalar("first-gap-actual-stop", "5.2")
            assert mixed_clock_once(*first_gap_args) == "stopped"
            # Independent temporal child: clock due does not promote the
            # same market observation to a completed wait or a new hit.
            temporal_raw = scalar_child.model_dump(mode="json")
            temporal_raw["workflow_id"] = "mixed-temporal-stop-child"
            temporal_raw["nodes"][0]["config"]["trigger"] = "level"
            temporal_raw["nodes"].append(node("hold", "wait", seconds=1))
            temporal_raw["edges"] = [edge("cross", "hold"), edge("hold", "out")]
            temporal_child = Graph.model_validate(temporal_raw)
            temporal_root = single_graph.model_dump(mode="json")
            temporal_root["workflow_id"] = "mixed-temporal-stop"
            temporal_root["nodes"] = [
                node(
                    "halt",
                    "workflow_condition",
                    workflow_id=temporal_child.workflow_id,
                    workflow_version=1,
                    approval_hash=temporal_child.approval_hash(),
                )
                if n["node_id"] == "halt"
                else n
                for n in temporal_root["nodes"]
            ]
            temporal_graph = Graph.model_validate(temporal_root)
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, temporal_child, 0)
                store.save_definition(c, OWNER, temporal_graph, 0)
            temporal_run = "mixed-temporal-stop-run"
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": temporal_run,
                        "workflow_id": temporal_graph.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": temporal_graph.approval_hash(),
                    },
                ).status_code
                == 200
            )
            response = owner.post(
                ROOT + f"/dry-runs/{temporal_run}/mixed-sequence/seed", json=refresh_body
            )
            assert response.status_code == 200, response.text
            temporal_args = (app, dry, reader, OWNER, temporal_run)
            assert (
                mixed_clock_once(
                    *temporal_args, enroll=True, poll_scope="yahoo-treasury", intent_enabled=True
                )
                == "active"
            )
            with monkeypatch.context() as interval:
                interval.setattr(workflow_scalar_interrupt, "CHECKPOINT_INTERVAL", 2)
                simulated += timedelta(milliseconds=10)
                assert mixed_clock_once(*temporal_args) == "clocked"
                simulated += timedelta(seconds=1, milliseconds=10)
                assert mixed_clock_once(*temporal_args) in {"clocked", "idle"}
                with psycopg.connect(dry) as c:
                    temporal_history = c.execute(
                        "SELECT frame,frame_hash FROM workflow.committed_scalar_interrupt_history "
                        "WHERE run_id=%s ORDER BY ordinal",
                        (temporal_run,),
                    ).fetchall()
                    assert [f["reason"] for f, _ in temporal_history] == ["ready", "clock"]
                    assert temporal_history[0][0]["refs"] == temporal_history[1][0]["refs"]
                    assert c.execute(
                        "SELECT count(*) FROM workflow.stop_audit WHERE run_id=%s", (temporal_run,)
                    ).fetchone() == (0,)
                    anchor = c.execute(
                        "SELECT anchor FROM workflow.committed_scalar_interrupt_anchors "
                        "WHERE run_id=%s AND ordinal=2",
                        (temporal_run,),
                    ).fetchone()[0]
                    assert anchor["node"]["effective"] != "TRUE"
                    assert anchor["state"]["links"]
                simulated += timedelta(milliseconds=10)
                assert mixed_clock_once(*temporal_args) == "idle"
                with psycopg.connect(dry) as c:
                    assert c.execute(
                        "SELECT count(*) FROM workflow.committed_scalar_interrupt_history "
                        "WHERE run_id=%s",
                        (temporal_run,),
                    ).fetchone() == (2,)
                next_scalar("temporal-fresh-stop", "5.2")
                assert mixed_clock_once(*temporal_args) == "stopped"
                with psycopg.connect(dry) as c:
                    terminal = c.execute(
                        "SELECT frame,frame_hash,result_hash "
                        "FROM workflow.committed_scalar_interrupt_history "
                        "WHERE run_id=%s AND ordinal=3",
                        (temporal_run,),
                    ).fetchone()
                    assert terminal[0]["reason"] == "ready"
                    assert terminal[0]["previous_hash"] == temporal_history[-1][1]
                    proof = c.execute(
                        "SELECT evidence FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                        (temporal_run,),
                    ).fetchone()[0]
                    assert proof["scalar_history"]["interrupt"]["frame_hash"] == terminal[1]
                    assert proof["stops"]["interrupt"]["effective"] == "TRUE"
            # A distinct parent imports one pinned group-only child twice.
            # Use a short checkpoint interval in this isolated test run only;
            # the 32-frame production interval is exercised above.
            parent, child = mixed_tree(mixed_groups, policy, trigger="level")
            with psycopg.connect(app) as c:
                store.save_definition(c, OWNER, child, 0)
                store.save_definition(c, OWNER, parent, 0)
            assert (
                owner.post(
                    ROOT + "/dry-runs",
                    json={
                        "run_id": "mixed-child-run",
                        "workflow_id": parent.workflow_id,
                        "workflow_version": 1,
                        "approval_hash": parent.approval_hash(),
                    },
                ).status_code
                == 200
            )
            child_path = ROOT + "/dry-runs/mixed-child-run/mixed-sequence/"
            child_args = (app, dry, reader, OWNER, "mixed-child-run")
            with monkeypatch.context() as child_patch:
                child_patch.setattr(mixed_sequence, "CHECKPOINT_INTERVAL", 2)
                child_seed = owner.post(child_path + "r1", json=mixed_body)
                assert child_seed.status_code == 200, child_seed.text
                assert child_seed.json()["source_quality_ok"]
                assert child_seed.json()["nodes"]["left"]["reason"].startswith("child:")
                paths = child_seed.json()["paths"]
                assert {tuple(p["path"]) for p in paths} == {(), ("left",), ("right",)}
                assert all(p["approval_hash"] == child.approval_hash() for p in paths if p["path"])
                assert all(n["value"] is None for p in paths for n in p["nodes"].values())
                assert all(e["status"] == "evaluated" for p in paths for e in p["edges"])
                next_scalar("child-2", "4.41")
                child_second = owner.post(child_path + "r2", json=mixed_body)
                assert child_second.status_code == 200, child_second.text
                next_scalar("child-3", "4.42")
                child_third = owner.post(child_path + "r3", json=mixed_body)
                assert child_third.status_code == 200, child_third.text
                assert owner.get(child_path + "r2").json() == child_second.json()
                assert owner.get(child_path + "r3").json() == child_third.json()
                with psycopg.connect(dry) as c:
                    anchor = c.execute(
                        "SELECT anchor FROM workflow.committed_mixed_anchors "
                        "WHERE run_id='mixed-child-run' AND ordinal=2"
                    ).fetchone()[0]
                    assert {tuple(link.get("path", [])) for link in anchor["state"]["links"]} == {
                        (),
                        ("left",),
                        ("right",),
                    }
                    assert set(anchor["state"]["control"]["children"]) == {"left", "right"}
                child_ready_time = simulated
                simulated += timedelta(seconds=11)
                assert mixed_clock_once(*child_args) == "clocked"
                with psycopg.connect(dry) as c:
                    final = c.execute(
                        "SELECT anchor FROM workflow.committed_mixed_anchors "
                        "WHERE run_id='mixed-child-run' AND ordinal=4"
                    ).fetchone()[0]
                    assert final["state"]["control"]["children"] == {}
                    assert final["state"]["links"] == []
                assert owner.post(ROOT + "/dry-runs/mixed-child-run/stop").status_code == 200
                simulated = child_ready_time
            simulated += timedelta(seconds=11)
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                tick = mixed_sequence.replay(
                    c,
                    market,
                    OWNER,
                    "mixed-run",
                    mixed_digest,
                    mixed_auth,
                    "rollback-mixed-clock",
                    clock_only=True,
                )
                assert tick is not None and tick.reason == "clock" and tick.ordinal == 41
                assert not tick.source_quality_ok
                assert all(
                    n.effective == "UNKNOWN" and not n.input_refs for n in tick.nodes.values()
                )
                c.rollback()
            assert owner.get(sequence_path + "rollback-mixed-clock").status_code == 404
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(lambda _: mixed_clock_once(*args), range(2)))
            assert sorted(outcomes) == ["clocked", "idle"]
            with psycopg.connect(dry) as c:
                clock_id, raw = c.execute(
                    "SELECT request_id,frame FROM workflow.committed_mixed_history "
                    "WHERE run_id='mixed-run' AND ordinal=41"
                ).fetchone()
                assert raw["reason"] == "clock" and raw["invalidate"] is True
                assert raw["scalars"] == {} and raw["groups"] == []
            assert (
                owner.get(sequence_path + clock_id).json()["nodes"]
                == tick.model_dump(mode="json")["nodes"]
            )
            simulated = datetime(2026, 11, 25, 21, tzinfo=UTC)
            assert mixed_clock_once(*args, evaluate=True) == "waiting_clock_poll"
            assert mixed_clock_once(*args) == "clocked"
            simulated += timedelta(seconds=1)
            assert mixed_clock_once(*args) == "idle"
            with psycopg.connect(dry) as c:
                reset_id = c.execute(
                    "SELECT request_id FROM workflow.committed_mixed_history "
                    "WHERE run_id='mixed-run' AND ordinal=42"
                ).fetchone()[0]
            reset = owner.get(sequence_path + reset_id).json()
            assert all(n["reason"] == "clock_reset" for n in reset["nodes"].values())
            assert owner.get(sequence_path + "r34").json() == latest_mixed.model_dump(mode="json")
            assert owner.post(ROOT + "/dry-runs/mixed-run/stop").status_code == 200
            stopped_view = mixed_monitor()
            assert stopped_view["status"] == "stopped" and stopped_view["ordinal"] == 42
            assert not any(p["recent"] for p in stopped_view["polls"])
            assert mixed_clock_once(*args) == "stopped"
            assert owner.post(sequence_path + "r43", json=mixed_body).status_code == 409
            assert mixed_clock_once(*args, evaluate=True) == "stopped"
            assert owner.get(sequence_path + "r1").json() == first
            simulated = saved_time
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT evaluation_seq FROM workflow.runs WHERE run_id='mixed-run'"
            ).fetchone() == (0,)
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_group_history WHERE run_id='mixed-run'"
            ).fetchone() == (0,)
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
        assert owner.post(path + "r5", json=body).json() == recorded[4]
        simulated += timedelta(seconds=1)
        write(price("NVDA", "104", simulated - timedelta(milliseconds=100)))
        write(price("QLD", "52", simulated - timedelta(milliseconds=100)))
        with psycopg.connect(app) as c:
            digest = store.check_import(c, OWNER, run_id)
            auth_version = c.execute(
                "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s", (OWNER,)
            ).fetchone()[0]
        with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
            rolled_back = sequence.replay(
                c, market, OWNER, run_id, digest, auth_version, "r8", policy=policy
            )
            assert rolled_back.ordinal == 8
            c.rollback()
        assert owner.get(path + "r8").status_code == 404

        def race(_):
            with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                return sequence.replay(
                    c, market, OWNER, run_id, digest, auth_version, "r8", policy=policy
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(race, range(2)))
        assert results[0] == results[1] == rolled_back
        recovered = append(8)
        assert recovered["nodes"]["cross"]["effective"] == "UNKNOWN"
        assert recovered["nodes"]["latch"]["hits"] == 0
        assert owner.get(path + "r2").json() == recorded[1]
        # Production checkpoint interval: preserve the same baseline and
        # continue past the old 32-frame limit without any cycle reset.
        for i in range(9, 35):
            simulated += timedelta(seconds=1)
            write(price("NVDA", "102" if i % 2 else "100", simulated - timedelta(milliseconds=100)))
            write(price("QLD", "51" if i % 2 else "50", simulated - timedelta(milliseconds=100)))
            if i == 32:
                with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                    rolled_back = sequence.replay(
                        c, market, OWNER, run_id, digest, auth_version, "r32", policy=policy
                    )
                    c.rollback()
                with psycopg.connect(dry) as c:
                    assert c.execute(
                        "SELECT count(*) FROM workflow.committed_group_anchors WHERE run_id=%s",
                        (run_id,),
                    ).fetchone() == (0,)

                def seal(_):
                    with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                        return sequence.replay(
                            c, market, OWNER, run_id, digest, auth_version, "r32", policy=policy
                        )

                with ThreadPoolExecutor(max_workers=2) as pool:
                    sealed = list(pool.map(seal, range(2)))
                assert sealed[0] == sealed[1] == rolled_back
            else:
                with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
                    result = sequence.replay(
                        c, market, OWNER, run_id, digest, auth_version, f"r{i}", policy=policy
                    )
                    assert result.ordinal == i
        assert owner.get(path + "r32").status_code == 200  # completed-segment original audit
        assert owner.get(path + "r34").status_code == 200  # checkpoint restore and suffix
        assert owner.get(path + "r2").json() == recorded[1]
        with psycopg.connect(dry) as c:
            rows = c.execute(
                "SELECT frame FROM workflow.committed_group_history "
                "WHERE run_id=%s ORDER BY ordinal",
                (run_id,),
            ).fetchall()
            assert len(rows) == 34
            assert rows[5][0]["pairs"] == {}
            assert rows[6][0]["pairs"] == {}
            for row in rows:
                for pair in row[0]["pairs"].values():
                    assert set(pair) == {"current", "baseline"}
                    assert all("value" not in ref for ref in pair.values())
            assert c.execute("SELECT count(*) FROM workflow.intents").fetchone() == (0,)
            assert c.execute("SELECT evaluation_seq FROM workflow.runs").fetchone() == (0,)
            ordinal, anchor = c.execute(
                "SELECT ordinal,anchor FROM workflow.committed_group_anchors WHERE run_id=%s",
                (run_id,),
            ).fetchone()
            assert ordinal == 32
            assert anchor["state"]["control"]["evaluation_seq"] == 32
            assert anchor["state"]["control"]["reset_epoch"] == 0
            assert anchor["state"]["links"]
            assert any(link["member_id"] is not None for link in anchor["state"]["links"])
            assert any(link["ordinal"] < 32 for link in anchor["state"]["links"])

            def no_values(memory):
                assert all(memory[k] is None for k in ("last_value", "baseline", "extreme"))
                for child in memory["members"].values():
                    no_values(child)

            for memory in anchor["state"]["control"]["memory"].values():
                no_values(memory)
            with pytest.raises(InsufficientPrivilege), c.transaction():
                c.execute("UPDATE workflow.committed_group_anchors SET anchor=anchor WHERE false")
            with pytest.raises(InsufficientPrivilege), c.transaction():
                c.execute("UPDATE workflow.committed_group_history SET frame=frame WHERE false")
            with pytest.raises(store.Conflict):
                store.require_fixture_lane(c, run_id)
        # The hot suffix verifies the anchor and all required original evidence,
        # not all superseded market data. An explicit segment audit catches a
        # corrupted, no-longer-needed historical observation.
        assert all(link["ordinal"] != 1 for link in anchor["state"]["links"])
        old_id = rows[0][0]["pairs"]["XNAS:NVDA:equity"]["current"]["observation_id"]
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            original = c.execute(
                "SELECT payload_hash FROM market.source_events WHERE observation_id=%s", (old_id,)
            ).fetchone()[0]
            c.execute(
                "UPDATE market.source_events SET payload_hash=%s WHERE observation_id=%s",
                ("f" * 64, old_id),
            )
        assert owner.get(path + "r34").status_code == 200
        assert owner.get(path + "r32").status_code == 409
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            c.execute(
                "UPDATE market.source_events SET payload_hash=%s WHERE observation_id=%s",
                (original, old_id),
            )
        assert owner.get(path + "r32").status_code == 200
        from autoaxe.entrypoints.workflow_group_clock_cli import run_once as clock_once

        # No new market inputs: expire the ready values and latch continuity
        # in a distinct clock frame. Clock workers serialize on the run lock.
        simulated += timedelta(seconds=11)
        with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
            tick = sequence.replay(
                c, market, OWNER, run_id, digest, auth_version, "rollback-clock", clock_only=True
            )
            assert tick is not None and tick.reason == "clock" and tick.ordinal == 35
            assert not tick.source_quality_ok
            assert all(n.effective == "UNKNOWN" and not n.input_refs for n in tick.nodes.values())
            c.rollback()
        assert owner.get(path + "rollback-clock").status_code == 404
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(lambda _: clock_once(app, dry, reader, OWNER, run_id), range(2))
            )
        assert sorted(outcomes) == ["clocked", "idle"]
        with psycopg.connect(dry) as c:
            clock_id, raw = c.execute(
                "SELECT request_id,frame FROM workflow.committed_group_history "
                "WHERE run_id=%s AND ordinal=35",
                (run_id,),
            ).fetchone()
            assert raw["reason"] == "clock" and raw["invalidate"] is True and raw["pairs"] == {}
        clock_result = owner.get(path + clock_id).json()
        assert clock_result["nodes"] == tick.model_dump(mode="json")["nodes"]
        simulated += timedelta(seconds=1)
        write(price("NVDA", "104", simulated - timedelta(milliseconds=100)))
        write(price("QLD", "52", simulated - timedelta(milliseconds=100)))
        after_clock = append(36)
        assert after_clock["nodes"]["cross"]["effective"] == "UNKNOWN"
        assert after_clock["nodes"]["latch"]["hits"] == 0
        # Explicitly opt the existing manual sequence into managed operation.
        args = (app, dry, reader, OWNER, run_id)
        assert clock_once(*args, enroll=True) == "active"
        assert clock_once(*args, enroll=True) == "active"
        assert clock_once(*args, evaluate=True) == "waiting_clock_poll"
        assert monitor()["status"] == "waiting_clock_poll"
        assert monitor()["checkpoint_ordinal"] == 32
        assert clock_once(*args) == "waiting_clock_recovery"
        assert owner.post(path + "manual-after-enroll", json=body).status_code == 409
        simulated += timedelta(seconds=1)
        assert clock_once(*args) == "clocked"  # initial continuity fence
        assert clock_once(*args, evaluate=True) == "idle"
        managed = monitor()
        assert managed["status"] == "managed" and managed["frame_kind"] == "clock"
        assert all(p["recent"] for p in managed["polls"])

        def latest():
            with psycopg.connect(dry) as c:
                request, raw = c.execute(
                    "SELECT request_id,frame FROM workflow.committed_group_history "
                    "WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
                    (run_id,),
                ).fetchone()
            response = owner.get(path + request)
            assert response.status_code == 200, response.text
            return raw, response.json()

        def quotes(nvda, qld):
            write(price("NVDA", nvda, simulated - timedelta(milliseconds=100)))
            write(price("QLD", qld, simulated - timedelta(milliseconds=100)))

        simulated += timedelta(seconds=1)
        quotes("100", "50")
        assert clock_once(*args, evaluate=True) == "evaluated"
        assert latest()[1]["ordinal"] == 38
        simulated += timedelta(seconds=1)
        quotes("102", "51")
        assert clock_once(*args) == "idle"  # contiguous fresh quotes aren't a gap
        assert clock_once(*args, evaluate=True) == "evaluated"
        raw, crossing = latest()
        assert crossing["ordinal"] == 39
        assert crossing["nodes"]["cross"]["effective"] == "TRUE"
        assert crossing["nodes"]["latch"]["hits"] == 1
        assert "discontinuity" not in raw
        simulated += timedelta(milliseconds=10)
        assert clock_once(*args, evaluate=True) == "idle"
        # The latest snapshot may skip observations; never count the missing
        # intermediate downward/upward crossing as a new latch achievement.
        simulated += timedelta(seconds=1)
        quotes("100", "50")
        simulated += timedelta(seconds=1)
        quotes("103", "51.5")
        assert clock_once(*args, evaluate=True) == "evaluated"
        raw, gap = latest()
        assert raw["discontinuity"] is True and gap["ordinal"] == 40
        assert gap["nodes"]["cross"]["effective"] == "UNKNOWN"
        assert gap["nodes"]["latch"]["hits"] == 0
        with psycopg.connect(admin, dbname="autoaxe_dry_run") as c:
            c.execute(
                "UPDATE workflow.committed_group_polls SET "
                "checked_at=clock_timestamp()-interval '121 seconds', "
                "continuity_since=clock_timestamp()-interval '122 seconds' "
                "WHERE run_id=%s AND kind='clock'",
                (run_id,),
            )
        simulated += timedelta(seconds=1)
        quotes("104", "52")
        assert clock_once(*args, evaluate=True) == "waiting_clock_poll"
        assert latest()[1]["ordinal"] == 40
        assert monitor()["status"] == "waiting_clock_poll"
        from autoaxe.infrastructure import workflow_group_readiness as readiness

        with psycopg.connect(dry) as c, psycopg.connect(reader) as market:
            recovery = sequence.replay(
                c,
                market,
                OWNER,
                run_id,
                digest,
                auth_version,
                "rollback-recovery",
                clock_only=True,
            )
            assert recovery and recovery.ordinal == 41
            readiness.record(c, run_id, "clock", "clocked")
            c.rollback()
        assert clock_once(*args, evaluate=True) == "waiting_clock_poll"
        assert latest()[1]["ordinal"] == 40
        assert clock_once(*args) == "clocked"
        simulated += timedelta(milliseconds=10)
        assert clock_once(*args, evaluate=True) == "evaluated"
        assert latest()[1]["ordinal"] == 42
        assert latest()[1]["nodes"]["cross"]["effective"] == "UNKNOWN"
        # Independent speed Interrupt on the real committed price stream.
        # Use its own journal and a pinned child; no trading permission change.
        speed_child_raw = speed_graph.model_dump(mode="json")
        speed_child_raw["workflow_id"] = "independent-speed-child"
        speed_child_raw["nodes"][0]["config"]["trigger"] = "cross_up"
        speed_child = Graph.model_validate(speed_child_raw)
        speed_root = Graph.model_validate(
            {
                **graph_data(),
                "workflow_id": "independent-speed-interrupt",
                "reset_policy": {"calendar_version": XNYS_VERSION},
                "nodes": [
                    node(
                        "child",
                        "workflow_condition",
                        workflow_id=speed_child.workflow_id,
                        workflow_version=1,
                        approval_hash=speed_child.approval_hash(),
                    ),
                    node("interrupt", "stop"),
                ],
                "edges": [edge("child", "interrupt")],
            }
        )
        with psycopg.connect(app) as c:
            store.save_definition(c, OWNER, speed_child, 0)
            store.save_definition(c, OWNER, speed_root, 0)
        speed_stop_run = "independent-speed-stop-run"
        assert (
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": speed_stop_run,
                    "workflow_id": speed_root.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": speed_root.approval_hash(),
                },
            ).status_code
            == 200
        )
        speed_args = (app, dry, reader, OWNER, speed_stop_run)
        from autoaxe.infrastructure import workflow_scalar_interrupt

        with monkeypatch.context() as speed_patch:
            speed_patch.setattr(ingress, "market_snapshot", snapshot)
            speed_patch.setattr(workflow_scalar_interrupt, "CHECKPOINT_INTERVAL", 2)
            seeded = owner.post(
                ROOT + f"/dry-runs/{speed_stop_run}/mixed-sequence/seed", json=mixed_speed_body
            )
            assert seeded.status_code == 200, seeded.text
            assert (
                mixed_clock_once(
                    *speed_args, enroll=True, poll_scope="yahoo-treasury", intent_enabled=True
                )
                == "active"
            )
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*speed_args) in {"clocked", "idle"}
            for _ in range(3):
                simulated += timedelta(seconds=1)
                quotes("104", "52")
                assert mixed_clock_once(*speed_args) in {"clocked", "idle"}
            with psycopg.connect(dry) as c:
                rows = c.execute(
                    "SELECT frame,frame_hash FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (speed_stop_run,),
                ).fetchall()
                assert len(rows) == 4 and "speed_prior" not in rows[0][0]["groups"][0]
                for (prior, _), (current, _) in zip(rows[:-1], rows[1:], strict=True):
                    assert current["groups"][0]["speed_prior"] == {
                        "as_of": prior["groups"][0]["policy"]["as_of"],
                        "pairs": prior["groups"][0]["pairs"],
                    }
                anchors = c.execute(
                    "SELECT ordinal,anchor FROM workflow.committed_scalar_interrupt_anchors "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (speed_stop_run,),
                ).fetchall()
                assert [i for i, _ in anchors] == [2, 4]
                assert any(
                    link["node_id"] == "speed" and link["path"] == ["child"]
                    for _, a in anchors
                    for link in a["state"]["links"]
                )
                assert all(
                    a["state"]["control"]["children"]["child"]["memory"]["speed"]["last_value"]
                    is None
                    for _, a in anchors
                )
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*speed_args) == "idle"
            simulated += timedelta(seconds=1)
            quotes("108", "54")
            assert mixed_clock_once(*speed_args) == "stopped"
            with psycopg.connect(dry) as c:
                frame, frame_hash, result_hash = c.execute(
                    "SELECT frame,frame_hash,result_hash "
                    "FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id=%s AND ordinal=5",
                    (speed_stop_run,),
                ).fetchone()
                assert (
                    frame["groups"][0]["speed_prior"]["pairs"] == rows[-1][0]["groups"][0]["pairs"]
                )
                proof = c.execute(
                    "SELECT evidence FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                    (speed_stop_run,),
                ).fetchone()[0]
                assert proof["stops"]["interrupt"]["effective"] == "TRUE"
                expected_refs = {
                    ref["observation_id"]
                    for pairs in (
                        frame["groups"][0]["pairs"],
                        frame["groups"][0]["speed_prior"]["pairs"],
                    )
                    for pair in pairs.values()
                    for ref in pair.values()
                }
                assert len(expected_refs) == 6  # the two baseline observations are shared
                assert set(proof["stops"]["interrupt"]["input_refs"]) == expected_refs
                assert proof["scalar_history"]["interrupt"] == {
                    "ordinal": 5,
                    "frame_hash": frame_hash,
                    "result_hash": result_hash,
                }
        # Session close is processed without requiring a current price pair.
        simulated = datetime(2026, 11, 25, 21, tzinfo=UTC)
        assert clock_once(app, dry, reader, OWNER, run_id) == "clocked"
        simulated += timedelta(seconds=1)
        assert clock_once(app, dry, reader, OWNER, run_id) == "idle"
        with psycopg.connect(dry) as c:
            reset_id = c.execute(
                "SELECT request_id FROM workflow.committed_group_history WHERE ordinal=43"
            ).fetchone()[0]
        reset = owner.get(path + reset_id).json()
        assert all(n["reason"] == "clock_reset" for n in reset["nodes"].values())
        assert owner.post(ROOT + f"/dry-runs/{run_id}/stop").status_code == 200
        stopped = monitor()
        assert stopped["status"] == "stopped" and stopped["ordinal"] == 43
        assert not any(p["recent"] for p in stopped["polls"])
        assert clock_once(app, dry, reader, OWNER, run_id) == "stopped"
        assert owner.post(path + "stopped", json=body).status_code == 409
        assert owner.get(path + "r2").json() == recorded[1]
        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c, SOURCE, approved=False, evidence="revoked", fetch=False, storage=False
            )
        assert owner.get(path + "r2").status_code == 403
        assert owner.get(sequence_path + "r1").status_code == 403
        assert "nodes" not in mixed_monitor()
        # The metadata-only view cannot bypass current source permission checks.
        assert "nodes" not in monitor()
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "UPDATE identity.user_grants SET auth_version=auth_version+1 WHERE subject_ref=%s",
                (OWNER,),
            )
        assert owner.get(live_path).status_code == 401
        assert owner.get(mixed_live).status_code == 401
        with psycopg.connect(app) as c:
            new_sid, _ = create_session(c, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        owner.cookies.set("__Host-autoaxe-sid", new_sid)
        redacted = monitor()
        assert redacted["status"] == "authority_changed" and redacted["ordinal"] == 0
        assert redacted["request_id"] is None and redacted["frame_hash"] is None
        assert redacted["polls"] == []
        mixed_redacted = mixed_monitor()
        assert mixed_redacted["status"] == "authority_changed" and mixed_redacted["ordinal"] == 0
        assert mixed_redacted["request_id"] is None and mixed_redacted["frame_hash"] is None
        assert mixed_redacted["polls"] == []
        with psycopg.connect(admin, dbname="autoaxe_app") as c:
            c.execute(
                "UPDATE identity.user_grants SET scopes=%s::jsonb,auth_version=auth_version+1 "
                "WHERE subject_ref=%s",
                (SCOPES, OWNER),
            )
        with psycopg.connect(app) as c:
            new_sid, _ = create_session(c, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        owner.cookies.set("__Host-autoaxe-sid", new_sid)
        assert monitor() is None
        assert mixed_monitor() is None
