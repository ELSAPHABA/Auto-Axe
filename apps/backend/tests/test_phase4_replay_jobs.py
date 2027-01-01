"""S67: pinned executable synthetic replay, checked against S17 and a private PG17.

The integration cases create their own loopback-only, RAM-backed Postgres from an
already-cached immutable image. No supplied DSN, image pull, or broker access.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta, timezone
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest
import test_phase4_replay_branch_join as branch
import test_phase4_replay_cooldown_boundary as cooldown
import test_phase4_replay_fork_join_modes as fork
import test_phase4_replay_latch_wait as latch
import test_phase4_replay_node_capability as catalog
import test_phase4_replay_switch_priority as switch
import test_phase4_replay_timeout_boundary as timeout
from test_phase4_workflow_replay_checkpoint import CUTS, ROWS, SCOPE, _sequence_graph

from autoaxe.domain.replay_job_request import decode_replay_job_request, encode_replay_job_request
from autoaxe.domain.workflow_core import Graph
from autoaxe.domain.workflow_replay import build_workflow_replay_checkpoint
from autoaxe.infrastructure import jobs as generic_jobs
from autoaxe.infrastructure import replay_jobs as jobs
from autoaxe.infrastructure.db_bootstrap import provision

PG_IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
BACKTEST = "autoaxe_backtest"
OWNER = "fixture-research-owner"
OTHER = "fixture-other-owner"
LOCAL = timezone(timedelta(hours=5, minutes=45))


def digest(body):
    return sha256(body).hexdigest()


def pack(rows=ROWS, cuts=CUTS, graph=None, **scope):
    return encode_replay_job_request(
        graph or _sequence_graph(), rows=rows, cutoffs=cuts, **(SCOPE | scope)
    )


def original_prefix(n):
    return build_workflow_replay_checkpoint(_sequence_graph(), rows=ROWS, cutoffs=CUTS[:n], **SCOPE)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


@pytest.mark.parametrize("n", range(1, len(CUTS) + 1))
def test_each_prefix_is_byte_identical_to_independent_executable_s17(n):
    body = pack()
    request = decode_replay_job_request(body, digest(body))
    expected = original_prefix(n)
    assert request.checkpoint(n) == expected
    assert expected.sha256 == digest(expected.canonical_json.encode())
    visible = json.loads(expected.canonical_json)
    refs = (
        None,
        "fixture-release-v2",
        "fixture-release-v2",
        "fixture-release-v3",
        "fixture-release-v3",
        "fixture-release-v3",
    )
    assert visible["offered_refs"] == list(refs[:n])
    assert visible["state"]["evaluation_seq"] == n
    assert not visible["state"]["pending"] and not visible["state"]["emitted"]


def test_canonical_request_keeps_future_executable_tape_but_not_provider_metadata_or_layout():
    body = pack()
    raw = json.loads(body)
    assert body == canonical(raw)
    assert set(raw) == {
        "format_version",
        "graph",
        "series_id",
        "source_id",
        "event_key",
        "rows",
        "cutoffs",
    }
    assert raw["format_version"] == "synthetic-replay-job-v1"
    assert [row["revision"] for row in raw["rows"]] == [1, 2, 3]
    assert all(
        set(item) == {"revision", "unit", "actual", "first_seen_at", "available_at", "released_at"}
        for item in raw["rows"]
    )
    assert "presentation" not in raw["graph"]
    assert [row["actual"] for row in raw["rows"]] == [None, "8", "11"]
    assert raw["rows"][2]["available_at"] != raw["rows"][2]["released_at"]
    model = _sequence_graph().model_dump(mode="json")
    model["presentation"] = {"signal": {"x": 20.0, "y": 30.0}}
    rows = tuple(
        replace(
            r,
            source_url="https://example.invalid/private/omitted",
            previous="123",
            forecast="456",
            scheduled_at=None,
            actual=None if r.actual is None else r.actual + ".000",
            first_seen_at=r.first_seen_at.astimezone(LOCAL),
            available_at=r.available_at.astimezone(LOCAL),
            released_at=None if r.released_at is None else r.released_at.astimezone(LOCAL),
        )
        for r in reversed(ROWS)
    )
    assert pack(rows, tuple(c.astimezone(LOCAL) for c in CUTS), Graph.model_validate(model)) == body
    changed = pack((*ROWS[:2], replace(ROWS[-1], actual="0")))
    assert digest(body) != digest(changed)
    assert decode_replay_job_request(changed, digest(changed)).checkpoint(2) == original_prefix(2)
    assert decode_replay_job_request(changed, digest(changed)).checkpoint(
        len(CUTS)
    ) != original_prefix(len(CUTS))


def test_all_twelve_admitted_kinds_execute_after_canonical_roundtrip():
    seen = set()
    for factory in (
        branch._graph,
        fork._graph,
        cooldown._graph,
        latch._graph,
        switch._graph,
        timeout._graph,
        _sequence_graph,
    ):
        graph = factory()
        seen.update(node.node_type for node in graph.nodes)
        (series,) = {node.config.series_id for node in graph.nodes if node.node_type == "indicator"}
        body = pack(graph=graph, series_id=series)
        decoded = decode_replay_job_request(body, digest(body))
        expected = build_workflow_replay_checkpoint(
            graph, rows=ROWS, cutoffs=CUTS, **(SCOPE | {"series_id": series})
        )
        assert decoded.checkpoint(len(CUTS)) == expected
    assert seen == catalog.REPLAY_ALLOWED


@pytest.mark.parametrize("kind", sorted(catalog.REPLAY_BLOCKED))
def test_runtime_valid_but_nonreplay_graph_rejected_on_both_inputs(kind):
    graph = catalog._blocked_probe(kind)
    with pytest.raises(ValueError):
        encode_replay_job_request(graph, rows=catalog.TAPE, cutoffs=catalog.CUTS, **catalog.SCOPE)
    raw = json.loads(
        encode_replay_job_request(
            catalog._scalar_graph(), rows=catalog.TAPE, cutoffs=catalog.CUTS, **catalog.SCOPE
        )
    )
    raw["graph"] = graph.model_dump(mode="json", exclude={"presentation"})
    candidate = canonical(raw)
    with pytest.raises(ValueError):
        decode_replay_job_request(candidate, digest(candidate))


@pytest.mark.parametrize(
    "mutation",
    [
        "extra",
        "duplicate-key",
        "bad-json",
        "utf8",
        "whitespace",
        "wrong-version",
        "reversed",
        "extra-row-field",
        "oversize",
    ],
)
def test_external_pin_alone_does_not_admit_invalid_or_noncanonical_bytes(mutation):
    body = pack()
    raw = json.loads(body)
    if mutation == "extra":
        candidate = canonical(raw | {"external_order_allowed": True})
    elif mutation == "duplicate-key":
        candidate = b'{"format_version":"synthetic-replay-job-v1",' + body[1:]
    elif mutation == "bad-json":
        candidate = b"[]"
    elif mutation == "utf8":
        candidate = b"\xff"
    elif mutation == "whitespace":
        candidate = body + b"\n"
    elif mutation == "wrong-version":
        candidate = canonical(raw | {"format_version": "v999"})
    elif mutation == "reversed":
        candidate = canonical(raw | {"rows": list(reversed(raw["rows"]))})
    elif mutation == "extra-row-field":
        raw["rows"][0]["source_url"] = "https://fixture.invalid/unused"
        candidate = canonical(raw)
    else:
        candidate = b"x" * (1024 * 1024 + 1)
    with pytest.raises(ValueError):
        decode_replay_job_request(candidate, digest(candidate))


@pytest.mark.parametrize("pin", ["", "1234", "g" * 64, "0" * 64])
def test_right_bytes_wrong_or_malformed_external_pin_is_rejected(pin):
    with pytest.raises(ValueError):
        decode_replay_job_request(pack(), pin)


@pytest.mark.parametrize("n", [0, -1, True, 1.5, len(CUTS) + 1])
def test_prefix_bound_includes_neither_zero_bool_nor_past_end(n):
    body = pack()
    with pytest.raises(ValueError):
        decode_replay_job_request(body, digest(body)).checkpoint(n)


def test_bounds_admit_1024_distinct_rows_and_256_strictly_increasing_cuts():
    rows = tuple(replace(ROWS[1], revision=i + 1) for i in range(1024))
    cuts = tuple(CUTS[0] + timedelta(microseconds=i) for i in range(256))
    body = pack(rows, cuts)
    read = decode_replay_job_request(body, digest(body))
    assert len(read.rows) == 1024 and read.cutoffs == cuts
    assert read.checkpoint(1) == build_workflow_replay_checkpoint(
        _sequence_graph(), rows=rows, cutoffs=cuts[:1], **SCOPE
    )
    with pytest.raises(ValueError):
        pack((*rows, replace(rows[-1], revision=1025)), cuts)
    with pytest.raises(ValueError):
        pack(rows, (*cuts, cuts[-1] + timedelta(microseconds=1)))


@pytest.mark.parametrize(
    "invalid",
    [
        "missing-cuts",
        "duplicate-cut",
        "reversed-cut",
        "naive-cut",
        "duplicate-row",
        "wrong-source",
        "wrong-event",
        "wrong-series",
    ],
)
def test_inadmissible_scope_tape_or_clock_has_no_fallback(invalid):
    with pytest.raises(ValueError):
        if invalid == "missing-cuts":
            pack(cuts=())
        elif invalid == "duplicate-cut":
            pack(cuts=(CUTS[0], CUTS[0]))
        elif invalid == "reversed-cut":
            pack(cuts=CUTS[::-1])
        elif invalid == "naive-cut":
            pack(cuts=(CUTS[0].replace(tzinfo=None),))
        elif invalid == "duplicate-row":
            pack(rows=(*ROWS, ROWS[-1]))
        elif invalid == "wrong-source":
            pack(rows=(replace(ROWS[0], source_id="other"),))
        elif invalid == "wrong-event":
            pack(rows=(replace(ROWS[0], event_key="other"),))
        else:
            pack(series_id="other")


def _docker(*args, env=None):
    endpoint = (
        "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"
    )
    return subprocess.run(
        ["docker", "--host", endpoint, *args],
        check=True,
        timeout=90,
        env=env,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture(scope="module")
def pg17():
    """Create and clean exactly one private fixture; never fall back to a supplied DB."""
    secret = secrets.token_urlsafe(32)
    label = f"autoaxe-s67-test-{uuid4().hex}"
    cid = _docker(
        "create",
        "--pull",
        "never",
        "--name",
        label,
        "--label",
        f"autoaxe.fixture={label}",
        "--tmpfs",
        "/var/lib/postgresql/data:rw,nosuid,nodev,size=512m",
        "--publish",
        "127.0.0.1::5432",
        "--env",
        "POSTGRES_PASSWORD",
        "--env",
        "POSTGRES_DB=postgres",
        PG_IMAGE,
        env=dict(os.environ, POSTGRES_PASSWORD=secret),
    )
    assert re.fullmatch("[0-9a-f]{64}", cid)
    try:
        _docker("start", cid)
        bound = _docker("port", cid, "5432/tcp")
        port = re.fullmatch(r"127\.0\.0\.1:([0-9]+)", bound)
        assert port, "refusing a non-loopback/multiple published port"
        local = dict(host="127.0.0.1", port=port[1], connect_timeout=3, sslmode="disable")
        admin = psycopg.conninfo.make_conninfo(
            dbname="postgres", user="postgres", password=secret, **local
        )
        until = time.monotonic() + 75
        while True:
            try:
                with psycopg.connect(admin) as conn:
                    assert 170000 <= conn.info.server_version < 180000
                break
            except psycopg.OperationalError:
                if time.monotonic() >= until:
                    pytest.fail("fresh loopback PG17 was not ready in 75s")
                time.sleep(0.2)
        with patch.dict(os.environ, {"AUTOAXE_DISPOSABLE_DB": "true"}):
            passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(database=BACKTEST, role="runtime"):
            user = f"{database}_{role}"
            return psycopg.conninfo.make_conninfo(
                dbname=database, user=user, password=passwords[user], **local
            )

        yield dsn
    finally:
        # Immutable ID returned by this create only; no project-wide prune.
        _docker("rm", "--force", "--volumes", cid)


def _enqueue(conn, key=None):
    body = pack()
    return jobs.enqueue(conn, OWNER, key or uuid4().hex, body, digest(body))


@pytest.mark.integration
def test_migration_and_generic_worker_are_separate_in_actual_disposable_cluster(pg17):
    with psycopg.connect(pg17()) as conn:
        assert conn.execute("SELECT current_database(), current_user").fetchone() == (
            BACKTEST,
            BACKTEST + "_runtime",
        )
        assert (
            conn.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls "
                "FROM pg_roles WHERE rolname=current_user"
            ).fetchone()
            == (False,) * 4
        )
        job = _enqueue(conn)
        raw = conn.execute(
            "SELECT request_bytes, request_sha256, total_cuts "
            "FROM ops.synthetic_replay_jobs WHERE id=%s",
            (job.id,),
        ).fetchone()
        assert raw == (pack(), digest(pack()), len(CUTS))
        assert generic_jobs.claim(conn, owner=OWNER) is None
        assert conn.execute(
            "SELECT count(*) FROM ops.jobs WHERE owner_ref=%s", (OWNER,)
        ).fetchone() == (0,)
    with psycopg.connect(pg17(role="read")) as reader:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("SELECT id FROM ops.synthetic_replay_jobs")
    with psycopg.connect(pg17("autoaxe_app")) as app:
        assert app.execute("SELECT to_regclass('ops.synthetic_replay_jobs')").fetchone() == (None,)
        assert generic_jobs.claim(app, owner=OWNER) is None
        assert app.execute("SELECT count(*) FROM ops.jobs WHERE id=%s", (job.id,)).fetchone() == (
            0,
        )


@pytest.mark.integration
def test_enqueuing_is_exact_idempotent_and_owner_scoped_across_requests(pg17):
    key = uuid4().hex
    body = pack()
    changed = pack(rows=(*ROWS[:2], replace(ROWS[-1], actual="62")))
    with psycopg.connect(pg17()) as conn:
        initial = _enqueue(conn, key)
        assert (
            initial.owner,
            initial.status,
            initial.generation,
            initial.completed_cuts,
            initial.total_cuts,
            initial.checkpoint_sha256,
        ) == (OWNER, "queued", 0, 0, len(CUTS), None)
        assert initial.request_sha256 == digest(body)
        assert jobs.enqueue(conn, OWNER, key, body, digest(body)) == initial
        assert jobs.completed_result(conn, OWNER, initial.id) is None
        assert jobs.get_job(conn, OTHER, initial.id) is None
        assert jobs.claim(conn, OTHER, initial.id) is None
        assert jobs.cancel(conn, OTHER, initial.id) is None
        assert jobs.completed_result(conn, OTHER, initial.id) is None
        other = jobs.enqueue(conn, OTHER, key, changed, digest(changed))
        assert other.id != initial.id and other.owner == OTHER
        assert jobs.get_job(conn, OWNER, other.id) is None
        with pytest.raises(ValueError):
            jobs.enqueue(conn, OWNER, key, changed, digest(changed))
        with pytest.raises(ValueError):
            jobs.enqueue(conn, OWNER, key, body, "f" * 64)
    with psycopg.connect(pg17()) as conn:
        assert jobs.get_job(conn, OWNER, initial.id) == initial
        assert jobs.get_job(conn, OTHER, other.id) == other


@pytest.mark.integration
def test_caller_owns_enqueue_claim_advance_and_cancel_transactions(pg17):
    with psycopg.connect(pg17()) as writer, psycopg.connect(pg17()) as observer:
        abandoned = _enqueue(writer)
        assert jobs.get_job(observer, OWNER, abandoned.id) is None
        writer.rollback()
        assert jobs.get_job(observer, OWNER, abandoned.id) is None
        job = _enqueue(writer)
        writer.commit()
        lease = jobs.claim(writer, OWNER, job.id)
        assert lease
        assert jobs.get_job(observer, OWNER, job.id) == job
        writer.rollback()
        assert jobs.get_job(observer, OWNER, job.id) == job
        lease = jobs.claim(writer, OWNER, job.id)
        assert lease
        writer.commit()
        first = jobs.advance(writer, lease, max_cuts=2)
        assert first.completed_cuts == 2 and first.checkpoint_sha256 == original_prefix(2).sha256
        assert jobs.get_job(observer, OWNER, job.id).completed_cuts == 0
        writer.rollback()
        assert jobs.get_job(observer, OWNER, job.id).completed_cuts == 0
        jobs.cancel(writer, OWNER, job.id)
        assert jobs.get_job(observer, OWNER, job.id).status == "running"
        writer.rollback()
        assert jobs.advance(writer, lease, max_cuts=2) == first
        writer.commit()
        assert jobs.get_job(observer, OWNER, job.id) == first


@pytest.mark.integration
def test_durable_prefixes_and_recomputed_final_result_equal_existing_evaluator(pg17):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = jobs.claim(conn, OWNER, job.id, lease_seconds=30)
        assert lease and lease.generation == 1
    for n, step in [(1, 1), (4, 3), (len(CUTS), 16)]:
        with psycopg.connect(pg17()) as conn:
            result = jobs.advance(conn, lease, max_cuts=step)
            expected = original_prefix(n)
            assert (result.completed_cuts, result.checkpoint_sha256) == (n, expected.sha256)
            if n < len(CUTS):
                assert (
                    result.status == "running"
                    and jobs.completed_result(conn, OWNER, job.id) is None
                )
            else:
                assert result.status == "completed"
    with psycopg.connect(pg17()) as conn:
        final = jobs.completed_result(conn, OWNER, job.id)
        assert final == original_prefix(len(CUTS))
        assert jobs.completed_result(conn, OTHER, job.id) is None
        assert jobs.cancel(conn, OWNER, job.id) == result
        assert jobs.claim(conn, OWNER, job.id) is None
        with pytest.raises(jobs.StaleReplayLease):
            jobs.advance(conn, lease)


@pytest.mark.integration
@pytest.mark.parametrize("start_after", [0, 1, 3])
def test_committed_cancel_is_terminal_and_preserves_only_confirmed_prefix(pg17, start_after):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = None
        if start_after:
            lease = jobs.claim(conn, OWNER, job.id)
            assert lease
            jobs.advance(conn, lease, max_cuts=start_after)
    with psycopg.connect(pg17()) as conn:
        cancelled = jobs.cancel(conn, OWNER, job.id)
        assert (cancelled.status, cancelled.completed_cuts, cancelled.checkpoint_sha256) == (
            "cancelled",
            start_after,
            original_prefix(start_after).sha256 if start_after else None,
        )
    with psycopg.connect(pg17()) as conn:
        assert jobs.get_job(conn, OWNER, job.id) == cancelled
        assert jobs.cancel(conn, OWNER, job.id) == cancelled
        assert jobs.completed_result(conn, OWNER, job.id) is None
        assert jobs.claim(conn, OWNER, job.id) is None
        if lease:
            with pytest.raises(jobs.StaleReplayLease):
                jobs.advance(conn, lease, max_cuts=4)


@pytest.mark.integration
def test_only_one_of_two_concurrent_claimants_wins_and_its_fence_is_exact(pg17):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
    rendezvous = Barrier(2)

    def contending_claim():
        with psycopg.connect(pg17()) as conn:
            conn.execute("SET LOCAL statement_timeout='10s'")
            rendezvous.wait(timeout=15)
            return jobs.claim(conn, OWNER, job.id, lease_seconds=30)

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(contending_claim) for _ in range(2)]
        leases = [t.result(timeout=20) for t in attempts]
    assert leases.count(None) == 1
    (winner,) = (lease for lease in leases if lease)
    with psycopg.connect(pg17()) as conn:
        for wrong in (
            replace(winner, generation=winner.generation + 1),
            replace(winner, token=str(uuid4())),
            replace(winner, owner=OTHER),
            replace(winner, job_id=str(uuid4())),
        ):
            with pytest.raises(jobs.StaleReplayLease):
                jobs.advance(conn, wrong)
        for invalid in (0, 17, True):
            with pytest.raises(ValueError):
                jobs.advance(conn, winner, max_cuts=invalid)
        assert jobs.get_job(conn, OWNER, job.id).completed_cuts == 0
        assert jobs.advance(conn, winner).checkpoint_sha256 == original_prefix(1).sha256


@pytest.mark.integration
def test_killed_worker_loses_only_uncommitted_prefix_next_generation_resumes(pg17):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
    # The private DSN travels only via stdin. Commit 2 cuts, perform another
    # uncommitted advance, then simulate abrupt process death without finally.
    child = """
import json, os, sys
import psycopg
from autoaxe.infrastructure import replay_jobs as jobs
dsn, owner, jid = json.load(sys.stdin)
conn = psycopg.connect(dsn)
assert conn.info.host == '127.0.0.1' and conn.info.dbname == 'autoaxe_backtest'
lease = jobs.claim(conn, owner, jid, lease_seconds=3)
assert lease and lease.generation == 1
first = jobs.advance(conn, lease, max_cuts=2)
assert first.completed_cuts == 2
conn.commit()
next_cut = jobs.advance(conn, lease, max_cuts=1)
assert next_cut.completed_cuts == 3
print(lease.token, flush=True)
os._exit(23)
"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", child],
        input=json.dumps([pg17(), OWNER, job.id]),
        capture_output=True,
        text=True,
        timeout=35,
    )
    assert run.returncode == 23, "child failed before the induced post-write/pre-commit exit"
    token = run.stdout.strip()
    with psycopg.connect(pg17()) as conn:
        after_exit = jobs.get_job(conn, OWNER, job.id)
        assert (after_exit.generation, after_exit.completed_cuts, after_exit.checkpoint_sha256) == (
            1,
            2,
            original_prefix(2).sha256,
        )
        conn.execute(
            "SELECT pg_sleep(greatest(0, extract(epoch FROM lease_until-clock_timestamp())) "
            "::float8 + 0.02) FROM ops.synthetic_replay_jobs WHERE id=%s",
            (job.id,),
        )
        old = jobs.ReplayLease(job_id=job.id, owner=OWNER, generation=1, token=token)
        # Old fence is invalid by DB time, even before another claimant exists.
        with pytest.raises(jobs.StaleReplayLease):
            jobs.advance(conn, old)
        new = jobs.claim(conn, OWNER, job.id)
        assert new and new.generation == 2 and new.token != token
        with pytest.raises(jobs.StaleReplayLease):
            jobs.advance(conn, old)
        finished = jobs.advance(conn, new, max_cuts=16)
        assert finished.status == "completed"
        assert jobs.completed_result(conn, OWNER, job.id) == original_prefix(len(CUTS))


@pytest.mark.integration
def test_immutable_input_and_owner_columns_are_not_runtime_update_privileges(pg17):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        for column in (
            "owner_ref",
            "idempotency_key",
            "request_bytes",
            "request_sha256",
            "total_cuts",
        ):
            assert not conn.execute(
                "SELECT has_column_privilege(current_user, "
                "'ops.synthetic_replay_jobs', %s, 'UPDATE')",
                (column,),
            ).fetchone()[0]
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(
                "UPDATE ops.synthetic_replay_jobs SET request_bytes=request_bytes WHERE id=%s",
                (job.id,),
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute("DELETE FROM ops.synthetic_replay_jobs WHERE id=%s", (job.id,))
        assert jobs.get_job(conn, OWNER, job.id) == job


@pytest.mark.integration
@pytest.mark.parametrize("complete", [False, True])
def test_wrong_saved_prefix_digest_is_not_trusted_as_progress_or_result(pg17, complete):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = jobs.claim(conn, OWNER, job.id)
        assert lease
        n = len(CUTS) if complete else 1
        assert jobs.advance(conn, lease, max_cuts=n).completed_cuts == n
        conn.execute(
            "UPDATE ops.synthetic_replay_jobs SET checkpoint_sha256=%s WHERE id=%s",
            ("0" * 64, job.id),
        )
    with psycopg.connect(pg17()) as conn:
        with pytest.raises(ValueError):
            if complete:
                jobs.completed_result(conn, OWNER, job.id)
            else:
                jobs.advance(conn, lease)
        assert jobs.get_job(conn, OWNER, job.id).completed_cuts == n


@pytest.mark.integration
def test_cancellation_commits_while_worker_computes_then_rejects_delayed_publish(pg17, monkeypatch):
    from threading import Event

    from autoaxe.domain.replay_job_request import ReplayJobRequest

    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = jobs.claim(conn, OWNER, job.id)
        assert lease
    computed = Event()
    release = Event()
    original = ReplayJobRequest.checkpoint

    def pause_after_genuine_prefix(self, n):
        checkpoint = original(self, n)
        computed.set()
        if not release.wait(15):
            raise AssertionError("worker not released by concurrent cancelling transaction")
        return checkpoint

    monkeypatch.setattr(ReplayJobRequest, "checkpoint", pause_after_genuine_prefix)

    def advance_and_commit():
        with psycopg.connect(pg17()) as conn:
            return jobs.advance(conn, lease, max_cuts=2)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(advance_and_commit)
        try:
            assert computed.wait(15)
            with psycopg.connect(pg17()) as conn:
                conn.execute("SET LOCAL lock_timeout='3s'")
                cancelled = jobs.cancel(conn, OWNER, job.id)
                assert cancelled.status == "cancelled" and cancelled.completed_cuts == 0
        finally:
            release.set()
        with pytest.raises(jobs.StaleReplayLease):
            pending.result(timeout=15)
    with psycopg.connect(pg17()) as conn:
        assert jobs.get_job(conn, OWNER, job.id) == cancelled
        assert jobs.completed_result(conn, OWNER, job.id) is None


@pytest.mark.integration
def test_transaction_and_database_scope_fail_closed_before_work(pg17):
    with psycopg.connect(pg17(), autocommit=True) as conn:
        with pytest.raises(ValueError):
            _enqueue(conn)
    with psycopg.connect(pg17("autoaxe_app")) as conn:
        with pytest.raises(ValueError):
            _enqueue(conn)
        with pytest.raises(ValueError):
            jobs.get_job(conn, OWNER, str(uuid4()))
