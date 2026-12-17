"""Isolated PostgreSQL17 receipt integration; never pollute Group checkpoint fixtures."""

import secrets
import sys
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.pq import TransactionStatus
from test_workflow_core import edge, graph_data, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OWNER, ROOT, SCOPES
from test_workflow_intraday_market import NOW, REFERENCE, group, price
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import SOURCE
from autoaxe.domain.market import Candidate
from autoaxe.domain.stock_groups import GroupPolicy
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints import workflow_mixed_clock_cli as cli
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_readiness as readiness
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session


@pytest.mark.integration
@pytest.mark.parametrize(
    "scenario",
    [
        "interrupt_only",
        "writer_failure",
        "mode_precommit_close",
        "mode_commit_boundary_close",
        "mode_commit_ack_missing",
    ],
)
def test_group_and_scalar_outbox_interrupt_fifo_pg17(monkeypatch, scenario):
    writer_failure = scenario != "interrupt_only"
    close_at_commit = scenario == "mode_commit_boundary_close"
    miss_completion = scenario == "mode_commit_ack_missing"
    close_mode = scenario == "mode_precommit_close" or close_at_commit
    mixed_clock_once = cli.run_once
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    simulated = NOW
    real_market_snapshot = ingress.market_snapshot

    def snapshot(conn):
        real_market_snapshot(conn)
        return simulated

    monkeypatch.setattr(ingress, "market_snapshot", snapshot)
    definition = group()
    policy = GroupPolicy(
        as_of=NOW,
        reference_at=REFERENCE,
        session_id="2026-11-25",
        max_age_seconds=10,
        max_skew_seconds=5,
    )
    pin = {
        "group_id": definition.group_id,
        "group_version": definition.version,
        "group_checksum": definition.checksum(),
        "policy_checksum": policy.checksum(),
        "metric": "GROUP_AVG_RETURN",
    }
    graph = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "isolated-group-scalar-outbox",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("c", "indicator", series_id="UST_10Y", unit="percent", threshold="6"),
                node(
                    "order",
                    "intent",
                    instrument_id="XNAS:NVDA:equity",
                    price_series_id="NVDA_REGULAR_PRICE",
                    side="BUY",
                    quantity="1",
                ),
                node("halt", "group_condition", **pin, threshold="15"),
                node("interrupt", "stop"),
            ],
            "edges": [edge("c", "order"), edge("halt", "interrupt")],
            "risk": {
                "instrument_ids": ["XNAS:NVDA:equity"],
                "max_quantity": "2",
                "max_notional_usd": "1000",
                "max_intents": 2,
                "refresh_timeout_seconds": 60,
            },
        }
    )
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = {"host": pg.get_container_host_ip(), "port": pg.get_exposed_port(5432)}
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

        with psycopg.connect(admin, dbname="autoaxe_market") as c:
            set_permission(
                c,
                SOURCE,
                approved=True,
                evidence="isolated-mixed-fixture",
                fetch=True,
                storage=True,
            )
            # Treasury signal is already governed by its catalog grants.
            # Price sources remain informational; only the existing
            # disposable instrument gate may be enabled for DRY_RUN intent.
            set_permission(
                c,
                "yfinance",
                approved=True,
                evidence="isolated-mixed-fixture",
                fetch=True,
                storage=True,
                trading=True,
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
                c.execute(
                    "UPDATE ops.outbox SET envelope=jsonb_set(envelope,"
                    "'{committed_at}',to_jsonb(%s::text)) "
                    "WHERE aggregate_id=%s AND aggregate_version=("
                    "SELECT version FROM market.series_versions WHERE series_id=%s)",
                    (simulated.isoformat(), candidate.series_id, candidate.series_id),
                )

        write(price("NVDA", "100", REFERENCE - timedelta(seconds=2)))
        write(price("QLD", "50", REFERENCE - timedelta(seconds=2)))

        def next_group_price(symbol, value):
            nonlocal simulated
            simulated += timedelta(milliseconds=20)
            write(price(symbol, value, simulated - timedelta(milliseconds=5)))

        def next_scalar(key, value):
            nonlocal simulated
            simulated += timedelta(milliseconds=20)
            stamp = simulated - timedelta(milliseconds=5)
            write(Candidate("UST_10Y", key, value, stamp, stamp, stamp))

        policies = {
            "policies": [
                {
                    "group_id": definition.group_id,
                    "version": definition.version,
                    "policy": policy.model_dump(mode="json"),
                }
            ]
        }

        def make_run(run_id):
            next_scalar(run_id + "-seed-scalar", "4.4")
            next_group_price("NVDA", "102")
            next_group_price("QLD", "51")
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
            response = owner.post(ROOT + f"/dry-runs/{run_id}/mixed-sequence/seed", json=policies)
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

        serial_id = "mixed-original-serial-stop"
        serial = make_run(serial_id)

        def fifo(mode=None):
            with nullcontext(mode) if mode is not None else psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT ordinal,receipt,receipt_hash "
                    "FROM workflow.committed_interrupt_receipts WHERE run_id=%s ORDER BY ordinal",
                    (serial_id,),
                ).fetchall()

        def outcomes(mode=None):
            with nullcontext(mode) if mode is not None else psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT ordinal,outcome,outcome_hash "
                    "FROM workflow.committed_interrupt_receipt_outcomes "
                    "WHERE run_id=%s ORDER BY ordinal",
                    (serial_id,),
                ).fetchall()

        def journal(mode=None):
            with nullcontext(mode) if mode is not None else psycopg.connect(dry) as c:
                return c.execute(
                    "SELECT ordinal,frame,frame_hash,result_hash "
                    "FROM workflow.committed_scalar_interrupt_history "
                    "WHERE run_id=%s AND stop_id='interrupt' ORDER BY ordinal",
                    (serial_id,),
                ).fetchall()

        def ordinary_state():
            tables = (
                "committed_mixed_history",
                "committed_mixed_anchors",
                "committed_mixed_polls",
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
                            "SELECT to_jsonb(t) FROM {} t WHERE run_id=%s ORDER BY to_jsonb(t)"
                        ).format(sql.Identifier("workflow", table)),
                        (serial_id,),
                    ).fetchall()
                    for table in tables
                ]

        def market_state():
            # The post-commit retry must also retain the exact captured Market cut.
            originals = (
                (
                    ("market", "source_events"),
                    ("market", "observations"),
                    ("market", "series_versions"),
                    ("market", "workflow_observation_events"),
                )
                if miss_completion
                else ()
            )
            with psycopg.connect(reader) as c:
                return [
                    c.execute(
                        sql.SQL("SELECT to_jsonb(t) FROM {} t ORDER BY to_jsonb(t)").format(
                            sql.Identifier(schema, table)
                        )
                    ).fetchall()
                    for schema, table in (
                        *originals,
                        ("ops", "workflow_refresh_admissions"),
                        ("ops", "jobs"),
                        ("ops", "poll_slots"),
                        ("market", "workflow_collection_results"),
                        ("market", "publisher_reference_acks"),
                        ("market", "publisher_reference_ack_checkpoint"),
                    )
                ]

        ordinary_opts = {
            "evaluate": True,
            "poll_scope": "yahoo-treasury",
            "intent_enabled": True,
            "dispatch_dsn": writer,
        }
        missing_db = "autoaxe_missing_fifo_dispatch"
        unavailable = {
            **ordinary_opts,
            "dispatch_dsn": psycopg.conninfo.make_conninfo(writer, dbname=missing_db),
        }

        def unavailable_poll(
            *, terminal=False, before_boundary=None, at_commit=False, after_real_commit=None
        ):
            assert after_real_commit is None or (at_commit and before_boundary is not None)
            trace, mode_handles, writer_errors, commit_attempts = [], [], [], []
            retained_markers, driver_attempts, native_commands, commit_errors = [], [], [], []
            actual_connect = psycopg.connect
            actual_dispatch = cli.dispatch_connection
            actual_resolve, actual_ack = receipts.resolve, receipts.acknowledge
            actual_current, actual_ordinary = sequence.mixed.capture, sequence.replay_ordinary
            tracing_native = False

            class ModeCompletionNotReturned(RuntimeError):
                """Only the test-owned caller boundary fails after normal driver return."""

            class OwnedMode(psycopg.Connection):
                def delegate_commit(self):
                    nonlocal tracing_native
                    driver_attempts.append(self)
                    tracing_native = True
                    try:
                        super().commit()
                    finally:
                        tracing_native = False

                def commit(self):
                    commit_attempts.append(self)
                    assert at_commit, "lost test Mode transaction requested COMMIT"
                    retained = sys.exception()
                    (writer_error,) = writer_errors
                    assert isinstance(retained, sequence.IndependentObservationRetained)
                    assert retained.error is writer_error and retained.__cause__ is writer_error
                    retained_markers.append(retained)
                    trace.append(("retention_commit_entered", None))
                    if after_real_commit is not None:
                        verify_owned(self)
                        assert self.pgconn.pgconn_ptr
                        self.delegate_commit()
                        assert not self.closed
                        assert self.info.transaction_status == TransactionStatus.IDLE
                        trace.append(("native_commit_returned", None))
                        after_real_commit(self)
                        assert self.info.transaction_status == TransactionStatus.IDLE
                        trace.append(("fresh_reader_committed", None))
                        failure = ModeCompletionNotReturned(
                            "test-only missing caller COMMIT completion"
                        )
                        commit_errors.append(failure)
                        trace.append(("caller_completion_missing", None))
                        raise failure
                    close_owned(self)
                    # Enter the real client method only after libpq's handle
                    # is gone. No native command can reach the connection.
                    assert not self.pgconn.pgconn_ptr
                    try:
                        self.delegate_commit()
                    except psycopg.OperationalError as native:
                        commit_errors.append(native)
                        trace.append(("native_commit_rejected", None))
                        raise
                    raise AssertionError("closed test Mode unexpectedly committed")

                def _exec_command(self, *args, **kwargs):
                    if tracing_native:
                        native_commands.append(args[0])
                    return super()._exec_command(*args, **kwargs)

            def verify_owned(mode):
                (owned,) = mode_handles
                assert mode is owned and before_boundary is not None
                assert mode.info.dbname == "autoaxe_dry_run"
                assert mode.info.user == "autoaxe_dry_run_runtime"
                assert mode.info.port == int(opts["port"])
                assert mode.info.transaction_status == TransactionStatus.INTRANS
                before_boundary(mode)

            def close_owned(mode):
                verify_owned(mode)
                mode.close()
                assert mode.closed and mode.info.transaction_status != TransactionStatus.INTRANS
                trace.append(("mode_closed_before_commit", None))

            def connect(dsn, **kwargs):
                if dsn != dry:
                    return actual_connect(dsn, **kwargs)
                conn = OwnedMode.connect(dsn, **kwargs)
                mode_handles.append(conn)
                return conn

            @contextmanager
            def observe_writer(dsn):
                configured_db = psycopg.conninfo.conninfo_to_dict(dsn)["dbname"]
                assert configured_db == missing_db
                trace.append(("writer_requested", None))
                try:
                    with actual_dispatch(dsn) as connection:
                        trace.append(("writer_opened", None))
                        yield connection
                except psycopg.OperationalError as original:
                    if before_boundary is not None:
                        assert trace[-1] == ("writer_requested", None)
                        writer_errors.append(original)
                        if not at_commit:
                            # This control closes inside the existing
                            # savepoint, before the retention guard.
                            close_owned(mode_handles[0])
                    raise

            def observe_resolve(market, payload, seed, receipt, now):
                trace.append(("resolve", receipt.ordinal))
                return actual_resolve(market, payload, seed, receipt, now)

            def observe_outcome(mode, receipt, clear, stopped):
                actual_ack(mode, receipt, clear, stopped)
                trace.append(("mode_outcome", receipt.ordinal))

            def observe_current(*args, **kwargs):
                trace.append(("current", None))
                return actual_current(*args, **kwargs)

            def observe_ordinary(*args, **kwargs):
                trace.append(("ordinary", None))
                return actual_ordinary(*args, **kwargs)

            with monkeypatch.context() as probe:
                if before_boundary is not None:
                    probe.setattr(cli, "psycopg", SimpleNamespace(connect=connect))
                probe.setattr(cli, "dispatch_connection", observe_writer)
                probe.setattr(receipts, "resolve", observe_resolve)
                probe.setattr(receipts, "acknowledge", observe_outcome)
                probe.setattr(sequence.mixed, "capture", observe_current)
                probe.setattr(sequence, "replay_ordinary", observe_ordinary)
                if terminal:
                    assert mixed_clock_once(*serial, **unavailable) == "stopped"
                else:
                    with pytest.raises(
                        ModeCompletionNotReturned
                        if after_real_commit is not None
                        else psycopg.OperationalError,
                        match=None if at_commit else missing_db,
                    ) as failure:
                        mixed_clock_once(*serial, **unavailable)
                    if before_boundary is not None:
                        (original,) = writer_errors
                        assert missing_db in str(original)
                        if at_commit:
                            (marker,) = retained_markers
                            (native,) = commit_errors
                            assert failure.value is native and native is not original
                            assert native.__context__ is marker
                            assert commit_attempts == driver_attempts == mode_handles
                            if after_real_commit is not None:
                                assert native_commands == [b"COMMIT"]
                            else:
                                assert not native_commands
                        else:
                            assert failure.value is original and not commit_attempts
                            assert not isinstance(
                                original.__cause__, sequence.IndependentObservationRetained
                            )
            return trace

        if writer_failure:
            simulated += timedelta(milliseconds=10)
            assert mixed_clock_once(*serial) == "clocked"
        assert mixed_clock_once(*serial, capture_mixed_event=True) == "idle"
        next_scalar("serial-scalar-one", "4.41")
        assert mixed_clock_once(*serial, capture_mixed_event=True) == "received_interrupt"
        assert mixed_clock_once(*serial, capture_mixed_event=True) == "idle"
        next_group_price("NVDA", "103")
        assert mixed_clock_once(*serial, capture_mixed_event=True) == "received_interrupt"
        if writer_failure:
            queued, prior_journal = fifo(), journal()
            assert len(queued) == 2 and outcomes() == []
            assert queued[1][1]["group_event_origin"] and len(prior_journal) == 1
            before, market_before = ordinary_state(), market_state()
            assert market_before[-2:] == [[], []]  # No Market Publisher Ack or checkpoint.
            if miss_completion:
                assert not before[-1]  # No synthetic Intent either.
            with psycopg.connect(dry) as mode:
                assert readiness.clock_recent(mode, serial_id, store.db_now(mode))
                assert mode.execute(
                    "SELECT count(*) FROM workflow.publisher_capture_anchors WHERE run_id=%s",
                    (serial_id,),
                ).fetchone() == (0,)
                enrolled, digest = mode.execute(
                    "SELECT proof,proof_hash FROM workflow.committed_interrupt_enrollments "
                    "WHERE run_id=%s",
                    (serial_id,),
                ).fetchone()
                assert canonical_sha256(enrolled) == digest
                proof = interrupt.Enrollment.model_validate(enrolled)
                assert receipts.bounds(mode, proof)[:2] == (2, 0)

            def verified_prefix(conn=None):
                saved_outcomes, saved_journal = outcomes(conn), journal(conn)
                assert [row[0] for row in saved_outcomes] == [1, 2]
                for (_, result, result_hash), (ordinal, _, receipt_hash) in zip(
                    saved_outcomes, queued, strict=True
                ):
                    assert result == {
                        "run_id": serial_id,
                        "ordinal": ordinal,
                        "receipt_hash": receipt_hash,
                        "result": "clear",
                        "terminal_hash": None,
                    }
                    assert canonical_sha256(result) == result_hash
                assert saved_journal[:-1] == prior_journal
                ordinal, frame, frame_hash, projection_hash = saved_journal[-1]
                assert ordinal == prior_journal[-1][0] + 1
                assert frame["previous_hash"] == prior_journal[-1][2]
                assert frame["coverage"] == "observed" and frame["receipt_hash"] == queued[1][2]
                assert frame["groups"][0]["pairs"] == queued[1][1]["groups"][0]["pairs"]
                assert canonical_sha256(frame) == frame_hash and len(projection_hash) == 64
                with nullcontext(conn) if conn is not None else psycopg.connect(dry) as mode:
                    assert receipts.bounds(mode, proof)[:2] == (2, 2)
                    receipts.verify_link(mode, interrupt.Frame.model_validate(frame))
                    assert mode.execute(
                        "SELECT stopped FROM workflow.runs WHERE run_id=%s", (serial_id,)
                    ).fetchone() == (False,)
                    assert mode.execute(
                        "SELECT count(*) FROM workflow.stop_audit WHERE run_id=%s", (serial_id,)
                    ).fetchone() == (0,)
                    assert mode.execute(
                        "SELECT count(*) FROM workflow.committed_mixed_interrupts WHERE run_id=%s",
                        (serial_id,),
                    ).fetchone() == (0,)

                return saved_outcomes, saved_journal

            provisional, durable_in_hook = [], []

            def not_consumed():
                assert (fifo(), outcomes(), journal()) == (queued, [], prior_journal)
                with psycopg.connect(dry) as fresh:
                    assert receipts.bounds(fresh, proof)[:2] == (2, 0)

            def verify_provisional(mode):
                assert fifo(mode) == queued
                provisional.append(verified_prefix(mode))
                not_consumed()

            def verify_after_commit(mode):
                # An independent backend can read the exact durable prefix before
                # the real driver's successful return is hidden from the caller.
                with psycopg.connect(dry) as fresh:
                    assert fresh.info.backend_pid != mode.info.backend_pid
                    assert fifo(fresh) == queued
                    durable_in_hook.append(verified_prefix(fresh))
                assert durable_in_hook == provisional
                assert ordinary_state() == before and market_state() == market_before

            session_id = {
                "mode_precommit_close": 120,
                "mode_commit_boundary_close": 121,
                "mode_commit_ack_missing": 154,
            }.get(scenario, 119)
            request = UUID(f"00000000-0000-0000-0000-{session_id:012d}")
            issued = []

            def same_request():
                issued.append(request)
                return request

            with monkeypatch.context() as fixed:
                fixed.setattr(cli, "uuid4", same_request)
                trace = unavailable_poll(
                    before_boundary=verify_provisional if close_mode or miss_completion else None,
                    at_commit=close_at_commit or miss_completion,
                    after_real_commit=verify_after_commit if miss_completion else None,
                )
                expected = [
                    ("resolve", 1),
                    ("mode_outcome", 1),
                    ("resolve", 2),
                    ("mode_outcome", 2),
                    ("current", None),
                    ("writer_requested", None),
                ]
                if close_at_commit or miss_completion:
                    expected.append(("retention_commit_entered", None))
                if close_mode:
                    expected.append(("mode_closed_before_commit", None))
                if close_at_commit:
                    expected.append(("native_commit_rejected", None))
                if miss_completion:
                    expected.extend(
                        [
                            ("native_commit_returned", None),
                            ("fresh_reader_committed", None),
                            ("caller_completion_missing", None),
                        ]
                    )
                assert trace == expected
                assert ordinary_state() == before and market_state() == market_before
                if close_mode:
                    not_consumed()
                else:
                    # A still-healthy Mode committed; this exact failed retry
                    # cannot advance the FIFO a second time.
                    assert fifo() == queued
                    saved_outcomes, saved_journal = verified_prefix()
                    if miss_completion:
                        assert durable_in_hook == provisional == [(saved_outcomes, saved_journal)]
                    assert unavailable_poll() == [("current", None), ("writer_requested", None)]
                    assert ordinary_state() == before and market_state() == market_before
                    assert (fifo(), outcomes(), journal()) == (
                        queued,
                        saved_outcomes,
                        saved_journal,
                    )
                assert mixed_clock_once(*serial, **ordinary_opts) == "evaluated"
                if miss_completion:
                    assert issued == [request, request, request]
            if close_mode:
                saved_outcomes, saved_journal = verified_prefix()
                assert provisional == [(saved_outcomes, saved_journal)]
            healthy = ordinary_state()
            assert len(healthy[0]) == len(before[0]) + 1
            assert all(row in healthy[0] for row in before[0])
            assert healthy[1] == before[1] and healthy[3:] == before[3:]
            assert (fifo(), outcomes(), journal()) == (queued, saved_outcomes, saved_journal)
            with psycopg.connect(dry) as mode:
                assert mode.execute(
                    "SELECT request_id FROM workflow.committed_mixed_history "
                    "WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
                    (serial_id,),
                ).fetchone() == (f"mixed-event-{request}",)
                assert receipts.bounds(mode, proof)[:2] == (2, 2)
                assert mode.execute(
                    "SELECT result FROM workflow.committed_mixed_polls "
                    "WHERE run_id=%s AND kind='event'",
                    (serial_id,),
                ).fetchone() == ("evaluated",)
            assert mixed_clock_once(*serial, **ordinary_opts) == "idle"
            idle = ordinary_state()
            assert idle[:2] == healthy[:2] and idle[3:] == healthy[3:]
            assert market_state() == market_before
            assert (fifo(), outcomes(), journal()) == (queued, saved_outcomes, saved_journal)
        next_scalar("serial-scalar-two", "4.5")
        assert mixed_clock_once(*serial, capture_mixed_event=True) == "received_interrupt"
        next_group_price("NVDA", "145")
        terminal_at = simulated
        assert mixed_clock_once(*serial, capture_mixed_event=True) == "received_interrupt"
        next_group_price("NVDA", "105")
        assert mixed_clock_once(*serial, capture_mixed_event=True) == "received_interrupt"
        with psycopg.connect(dry) as c:
            rows = c.execute(
                "SELECT ordinal,receipt,receipt_hash "
                "FROM workflow.committed_interrupt_receipts "
                "WHERE run_id=%s ORDER BY ordinal",
                (serial_id,),
            ).fetchall()
            assert len(rows) == 5
            assert all(
                row[1]["mixed_event_witness"]
                and set(row[1]["scalars"]) == {"UST_10Y"}
                and len(row[1]["groups"]) == 1
                and canonical_sha256(row[1]) == row[2]
                for row in rows
            )
            assert ["scalar" if row[1].get("event_origin") else "group" for row in rows] == [
                "scalar",
                "group",
                "scalar",
                "group",
                "group",
            ]
            assert all(
                bool(row[1].get("event_origin")) != bool(row[1].get("group_event_origin"))
                for row in rows
            )
        if writer_failure:
            before_stop, market_before_stop = ordinary_state(), market_state()
            assert outcomes() == saved_outcomes
            # The current snapshot is already the later safe #5. Its
            # receipt remains stored but the FIFO stops resolving at #4.
            terminal_trace = [
                ("resolve", 3),
                ("mode_outcome", 3),
                ("resolve", 4),
                ("mode_outcome", 4),
            ]
            assert unavailable_poll(terminal=True) == terminal_trace
            assert fifo() == rows and journal() == saved_journal
            assert ordinary_state() == before_stop and market_state() == market_before_stop
        else:
            assert mixed_clock_once(*serial, interrupt_only=True) == "stopped"
        with psycopg.connect(dry) as c:
            stop_at, evidence, stop_hash = c.execute(
                "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                "WHERE run_id=%s",
                (serial_id,),
            ).fetchone()
            assert stop_at == terminal_at
            assert evidence["interrupt_receipt_hash"] == rows[3][2]
            assert evidence["stops"]["interrupt"]["effective"] == "TRUE"
            assert canonical_sha256(evidence) == stop_hash
            assert c.execute(
                "SELECT ordinal,outcome->>'result' "
                "FROM workflow.committed_interrupt_receipt_outcomes "
                "WHERE run_id=%s ORDER BY ordinal",
                (serial_id,),
            ).fetchall() == [(1, "clear"), (2, "clear"), (3, "clear"), (4, "stopped")]
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_mixed_action_attempts WHERE run_id=%s",
                (serial_id,),
            ).fetchone() == (0,)
        if writer_failure:
            final_outcomes = outcomes()
            assert final_outcomes[:2] == saved_outcomes
            assert [r[0] for r in final_outcomes] == [1, 2, 3, 4]
            for (ordinal, outcome, outcome_hash), (_, _, digest) in zip(
                final_outcomes, rows[:4], strict=True
            ):
                assert canonical_sha256(outcome) == outcome_hash
                assert outcome["ordinal"] == ordinal and outcome["receipt_hash"] == digest
                assert outcome["terminal_hash"] == (stop_hash if ordinal == 4 else None)
            assert unavailable_poll(terminal=True) == []
            assert (fifo(), outcomes(), journal()) == (rows, final_outcomes, saved_journal)
            assert ordinary_state() == before_stop and market_state() == market_before_stop
            with psycopg.connect(dry) as mode:
                assert mode.execute(
                    "SELECT reason FROM workflow.stop_audit WHERE run_id=%s", (serial_id,)
                ).fetchall() == [("interrupt",)]

        collision_id = "mixed-original-unordered"
        collision = make_run(collision_id)
        next_scalar("mixed-collision-scalar", "4.45")
        next_group_price("NVDA", "103")
        with pytest.raises(store.Conflict, match="unordered simultaneous"):
            mixed_clock_once(*collision, capture_mixed_event=True)
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                (collision_id,),
            ).fetchone() == (0,)

        gap_id = "mixed-original-gap"
        gap = make_run(gap_id)
        next_scalar("mixed-gap-scalar-1", "4.45")
        next_scalar("mixed-gap-scalar-2", "4.46")
        with pytest.raises(store.Conflict, match="skipped scalar"):
            mixed_clock_once(*gap, capture_mixed_event=True)
        with psycopg.connect(dry) as c:
            assert c.execute(
                "SELECT count(*) FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
                (gap_id,),
            ).fetchone() == (0,)
