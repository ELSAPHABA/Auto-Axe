"""Test-only client-side timing around authentic Mixed Market transactions."""

import json
from contextlib import contextmanager, nullcontext
from time import perf_counter_ns
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from autoaxe.entrypoints import workflow_mixed_clock_cli as cli
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_refresh as refresh
from autoaxe.infrastructure import workflow_mixed_sequence as sequence


class ProbeAbort(RuntimeError):
    """Fail after a real provisional ordinary result, before writer commit."""


def measure_market_poll(
    monkeypatch, reader, writer, poll, label, *, tail, anchors=(12, 8), cadence=False, abort=False
):
    """Observe actual scoped driver operations without adding SQL or timing limits."""
    events = []
    opened = {}
    starts = []
    ends = []
    receipts = []
    receipt_inserts = []
    active_restores = []
    restored_ordinals = []
    built_ordinals = []
    history_spans = []
    work = {}
    lanes = {reader: "reader", writer: "writer"}
    native_connect = psycopg.connect

    def mark(name):
        events.append((name, perf_counter_ns()))

    @contextmanager
    def phase(name):
        mark(name + ".begin")
        try:
            yield
        except BaseException:
            mark(name + ".error")
            raise
        else:
            mark(name + ".end")

    def measure_work(name, fn, *args, **kwargs):
        # The reader's execute bounds can overlap resolve/proof bounds.
        stage = "after_admit" if receipts else "before_or_without_admit"
        location = "inside_restore" if active_restores else "outside_restore"
        key = (stage, location, name)
        began = perf_counter_ns()
        try:
            return fn(*args, **kwargs)
        finally:
            calls, ns = work.get(key, (0, 0))
            work[key] = (calls + 1, ns + perf_counter_ns() - began)

    class MeasuredConnection(psycopg.Connection):
        def execute(self, query, *args, **kwargs):
            original = super().execute
            if self.lane == "reader":

                def execute(query, *args, **kwargs):
                    return measure_work("reader_execute", original, query, *args, **kwargs)
            else:
                execute = original
            if self.info.transaction_status == TransactionStatus.IDLE:
                with phase(self.lane + ".first_sql"):
                    cursor = execute(query, *args, **kwargs)
                starts.append((self.lane, self.info.transaction_status.name))
                return cursor
            if (
                self.lane == "writer"
                and isinstance(query, str)
                and query.startswith("INSERT INTO ops.workflow_refresh_admissions(")
            ):
                with phase("receipt_insert"):
                    cursor = execute(query, *args, **kwargs)
                receipt_inserts.append(cursor.rowcount)
                return cursor
            return execute(query, *args, **kwargs)

        def finish(self, action, operation):
            before = self.info.transaction_status.name
            with phase(self.lane + "." + action):
                operation()
            ends.append((self.lane, action, before, self.info.transaction_status.name))

        def commit(self):
            self.finish("commit", super().commit)

        def rollback(self):
            self.finish("rollback", super().rollback)

    def connect(dsn, **kwargs):
        lane = lanes.get(dsn)
        if lane is None:
            return native_connect(dsn, **kwargs)
        with phase(lane + ".connect"):
            conn = MeasuredConnection.connect(dsn, **kwargs)
        conn.lane = lane
        assert lane not in opened
        opened[lane] = conn
        return conn

    native_dispatch = cli.dispatch_connection
    native_admit = refresh.dispatch.admit
    native_ordinary = sequence.replay_ordinary
    native_restore = sequence.restore_anchor
    native_build = sequence.build_anchor
    native_history = sequence.history_rows
    native_proof = sequence.resolve_clock_ttl_proof

    def restore(mode, market, payload, anchor, *args, **kwargs):
        restored_ordinals.append(anchor.ordinal)
        active_restores.append(anchor.ordinal)
        try:
            with phase("restore"):
                return native_restore(mode, market, payload, anchor, *args, **kwargs)
        finally:
            active_restores.pop()

    def build(payload, state, pool, frame, *args, **kwargs):
        built_ordinals.append(frame.ordinal)
        with phase("build_anchor"):
            return native_build(payload, state, pool, frame, *args, **kwargs)

    def history(mode, run, start, end, **kwargs):
        began = perf_counter_ns()
        rows = native_history(mode, run, start, end, **kwargs)
        history_spans.append(
            (
                start,
                end,
                len(rows),
                bool(active_restores),
                round((perf_counter_ns() - began) / 1e6, 3),
            )
        )
        return rows

    def resolve_proof(market, payload, frame, *args, **kwargs):
        if frame.clock_ttl_proof is None:
            return native_proof(market, payload, frame, *args, **kwargs)
        return measure_work("clock_proof", native_proof, market, payload, frame, *args, **kwargs)

    @contextmanager
    def dispatch_connection(*args, **kwargs):
        with phase("writer.scope"):
            with native_dispatch(*args, **kwargs) as conn:
                mark("writer.settings_ready")
                yield conn

    def admit(*args, **kwargs):
        with phase("admit"):
            result = native_admit(*args, **kwargs)
        receipts.append((result.decision, result.job_id is not None))
        return result

    def ordinary(*args, **kwargs):
        with phase("ordinary"):
            result = native_ordinary(*args, **kwargs)
        if abort:
            assert result is not None and result.ordinal == 16 and result.source_quality_ok
            assert receipts == [("cadence", False)]
            mark("fixture.abort_after_ordinary")
            raise ProbeAbort("fixture error after provisional ordinary persistence")
        return result

    def observe(fn, name):
        def wrapped(*args, **kwargs):
            with phase(name):
                return fn(*args, **kwargs)

        return wrapped

    def observe_work(fn, name):
        def wrapped(*args, **kwargs):
            return measure_work(name, fn, *args, **kwargs)

        return wrapped

    status = None
    mark("poll.begin")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(cli, "psycopg", SimpleNamespace(connect=connect))
            patch.setattr(cli, "dispatch_connection", dispatch_connection)
            patch.setattr(sequence, "replay", observe(sequence.replay, "replay"))
            patch.setattr(ingress, "market_snapshot", observe(ingress.market_snapshot, "snapshot"))
            patch.setattr(sequence, "restore_anchor", restore)
            patch.setattr(sequence, "build_anchor", build)
            patch.setattr(sequence, "history_rows", history)
            patch.setattr(
                sequence,
                "recover_anchor_projection",
                observe(sequence.recover_anchor_projection, "projection"),
            )
            patch.setattr(sequence, "resolve", observe_work(sequence.resolve, "frame_resolve"))
            patch.setattr(
                sequence, "scalar_value", observe_work(sequence.scalar_value, "scalar_receipt")
            )
            patch.setattr(
                sequence.groups, "resolve", observe_work(sequence.groups.resolve, "group_receipt")
            )
            patch.setattr(sequence, "resolve_clock_ttl_proof", resolve_proof)
            patch.setattr(refresh, "progress", observe(refresh.progress, "progress"))
            patch.setattr(refresh.dispatch, "admit", admit)
            patch.setattr(sequence, "replay_ordinary", ordinary)
            with pytest.raises(ProbeAbort) if abort else nullcontext():
                status = poll()
    finally:
        mark("poll.end")
        first = events[0][1]
        print(
            "MIXED_MARKET_TX "
            + json.dumps(
                {
                    "case": label,
                    "status": status,
                    "ms": [(name, round((ns - first) / 1_000_000, 3)) for name, ns in events],
                    "begins": starts,
                    "ends": ends,
                    "admissions": receipts,
                    "receipt_inserts": receipt_inserts,
                    "restore_ordinals": restored_ordinals,
                    "build_ordinals": built_ordinals,
                    "history_spans": history_spans,
                    "inclusive_work_ms": {
                        ".".join(key): [count, round(ns / 1e6, 3)]
                        for key, (count, ns) in sorted(work.items())
                    },
                },
                separators=(",", ":"),
            )
        )

    names = [name for name, _ in events]

    def ordered(*labels):
        at = -1
        for name in labels:
            assert name in names[at + 1 :], (name, names)
            at = names.index(name, at + 1)

    finish = "rollback" if abort else "commit"
    outcome = "error" if abort else "end"
    ordered(
        "reader.connect.end",
        "replay.begin",
        "snapshot.begin",
        "reader.first_sql.begin",
        "reader.first_sql.end",
        "snapshot.end",
        "ordinary.begin",
        "ordinary.end",
        "replay." + outcome,
        "reader." + finish + ".begin",
        "reader." + finish + ".end",
    )
    assert tuple(restored_ordinals) == anchors
    if anchors:
        ordered("ordinary.begin", "restore.begin", "restore.end", "ordinary.end")
    start, end = tail
    assert (start, end, end - start, False) in [span[:4] for span in history_spans]
    assert all(conn.closed for conn in opened.values())
    assert starts == [(lane, "INTRANS") for lane in opened]
    assert ends == [
        (lane, finish, "INTRANS", "IDLE") for lane in ("writer", "reader") if lane in opened
    ]
    if "writer" in opened:
        ordered(
            "replay.begin",
            "writer.scope.begin",
            "writer.connect.end",
            "writer.first_sql.begin",
            "writer.first_sql.end",
            "writer.settings_ready",
            "ordinary.end",
            "writer." + finish + ".begin",
            "writer." + finish + ".end",
            "writer.scope." + outcome,
            "replay." + outcome,
        )
    if cadence:
        assert "writer" in opened and receipts == [("cadence", False)]
        assert receipt_inserts == [1]
        if anchors:
            ordered("restore.end", "progress.begin")
        ordered("writer.settings_ready", "admit.begin")
        ordered(
            "progress.begin",
            "admit.begin",
            "receipt_insert.begin",
            "receipt_insert.end",
            "admit.end",
            "progress.end",
            "ordinary.end",
        )
    else:
        assert not receipts and not receipt_inserts
        assert "progress.begin" not in names and "admit.begin" not in names
    return status
