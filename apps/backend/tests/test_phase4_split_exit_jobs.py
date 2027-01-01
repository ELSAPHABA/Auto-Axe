"""S89: durable fixed synthetic split-exit ledger, actual disposable PG17 and S75 parity.

Integration uses the existing hard-pinned, loopback-only tmpfs PG17 fixture. Never
accept a caller DSN, pull an image, or contact a provider/broker.
"""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from threading import Barrier, Event
from uuid import uuid4

import psycopg
import pytest
from test_phase4_pit_fixture import ACTUAL, SCHEDULE
from test_phase4_replay_jobs import pack as pack_condition
from test_phase4_replay_jobs import pg17 as _shared_pg17
from test_phase4_synthetic_split_exit_ledger import CUTS, ROWS, SIGNALS
from test_phase4_synthetic_split_exit_ledger import build as build_s75

from autoaxe.domain import split_exit_job_request as codec
from autoaxe.domain.split_exit_job_request import (
    SplitExitJobRequest,
    decode_split_exit_job_request,
    encode_split_exit_job_request,
)
from autoaxe.infrastructure import jobs as generic_jobs
from autoaxe.infrastructure import replay_jobs as condition_jobs
from autoaxe.infrastructure import split_exit_jobs as jobs

pg17 = _shared_pg17
OWNER = "fixture-s89-owner"
OTHER = "fixture-s89-other"
BACKTEST = "autoaxe_backtest"
TABLE = "ops.synthetic_split_exit_jobs"
US = timedelta(microseconds=1)
LOCAL = timezone(timedelta(hours=5, minutes=45))


def digest(body):
    return sha256(body).hexdigest()


def wire(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def pack(schedule=CUTS, signals=SIGNALS, prices=ROWS):
    return encode_split_exit_job_request(schedule=schedule, signals=signals, prices=prices)


def _enqueue(conn, key=None, *, owner=OWNER, body=None):
    body = pack() if body is None else body
    return jobs.enqueue(conn, owner, key or uuid4().hex, body, digest(body))


def _advance(conn, lease, body=None):
    return jobs.advance(
        conn, lease, trusted_request_sha256=digest(pack() if body is None else body)
    )


def _result(conn, job, body=None, owner=OWNER):
    return jobs.completed_result(
        conn, owner, job.id, trusted_request_sha256=digest(pack() if body is None else body)
    )


def _stored(conn, job):
    return conn.execute(
        f"SELECT request_bytes,request_sha256,completed_cuts,ledger_bytes,ledger_sha256 "
        f"FROM {TABLE} WHERE id=%s",
        (job.id,),
    ).fetchone()


def _assert_saved(conn, job, body, through, expected):
    row = _stored(conn, job)
    assert row == (
        body,
        digest(body),
        through,
        None if expected is None else expected.canonical_json.encode("utf-8"),
        None if expected is None else expected.sha256,
    )
    assert job.completed_cuts == through and job.total_cuts == 4
    assert job.request_sha256 == digest(body)
    assert job.ledger_sha256 == (None if expected is None else expected.sha256)
    if expected is not None:
        assert digest(row[3]) == row[4]
        assert json.loads(row[3])["external_order_allowed"] is False


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_full_executable_canonical_request_actual_s75_each_prefix(n):
    body = pack()
    decoded = decode_split_exit_job_request(body, digest(body))
    assert decoded.schedule == CUTS
    assert decoded.ledger(n) == build_s75(through=n)
    assert decoded.ledger(n).sha256 == digest(decoded.ledger(n).canonical_json.encode())
    assert pack(decoded.schedule, decoded.signals, decoded.prices) == body


def test_wire_exact_shape_and_fixed_policy_no_layout_provider_or_order_capability():
    body = pack()
    raw = json.loads(body)
    assert wire(raw) == body
    assert set(raw) == {"format_version", "policy", "schedule", "signals", "prices"}
    assert raw["format_version"] == "synthetic-split-exit-job-v1"
    assert set(raw["policy"]) == {
        "signal_series",
        "source",
        "event_key",
        "midpoint_series",
        "calendar",
        "ledger_format",
    }
    assert raw["policy"]["ledger_format"] == "synthetic-split-exit-ledger-v1"
    assert all(t.endswith("Z") for t in raw["schedule"])
    assert all(
        set(row) == {"revision", "unit", "actual", "first_seen_at", "available_at", "released_at"}
        for row in raw["signals"]
    )
    assert all(
        set(row)
        == {
            "ref",
            "revision",
            "event_at",
            "available_at",
            "ingested_at",
            "price",
            "currency",
            "adjustment",
            "generation",
            "final",
        }
        for row in raw["prices"]
    )
    assert b"source_url" not in body and b"forecast" not in body and b"previous" not in body


def test_reorder_numeric_alias_timezone_and_unused_provider_metadata_exact_canonical_identity():
    signals = tuple(
        replace(
            r,
            first_seen_at=r.first_seen_at.astimezone(LOCAL),
            available_at=r.available_at.astimezone(LOCAL),
            released_at=None if r.released_at is None else r.released_at.astimezone(LOCAL),
            actual=None if r.actual is None else r.actual + ".000",
            source_url="https://fixture.invalid/unused",
            forecast="123",
            previous="456",
            scheduled_at=None,
        )
        for r in reversed(SIGNALS)
    )
    prices = tuple(
        replace(
            r,
            price=Decimal(str(r.price) + "000"),
            event_at=r.event_at.astimezone(LOCAL),
            available_at=r.available_at.astimezone(LOCAL),
            ingested_at=r.ingested_at.astimezone(LOCAL),
        )
        for r in reversed(ROWS)
    )
    assert pack(tuple(c.astimezone(LOCAL) for c in CUTS), signals, prices) == pack()


def test_later_tape_and_offslot_facts_pinned_even_if_earlier_prefixes_identical():
    original = pack()
    late_price = replace(ROWS[-1], price=Decimal("800"), ref="later-changed")
    amended = pack(prices=(*ROWS[:-1], late_price))
    assert digest(amended) != digest(original)
    new = decode_split_exit_job_request(amended, digest(amended))
    for n in (1, 2, 3):
        assert new.ledger(n) == build_s75(through=n)
    assert new.ledger(4) != build_s75()
    with pytest.raises(ValueError):
        decode_split_exit_job_request(amended, digest(original))
    unused = replace(ROWS[0], ref="offslot", event_at=ROWS[0].event_at - US)
    off = pack(prices=(*ROWS, unused))
    assert off != original
    assert decode_split_exit_job_request(off, digest(off)).ledger(4) == build_s75()
    # Later-known but not yet released revision is raw pinned too.
    signal = replace(
        ACTUAL, revision=3, actual="99", released_at=CUTS[-1] + US, available_at=CUTS[-1] + US
    )
    late = pack(signals=(*SIGNALS, signal))
    assert (
        late != original
        and decode_split_exit_job_request(late, digest(late)).ledger(4) == build_s75()
    )


def test_unreleased_actual_is_part_of_request_not_a_fake_early_release():
    early = replace(SCHEDULE, actual="99")
    b = pack(signals=(early, ACTUAL))
    assert b != pack()
    assert decode_split_exit_job_request(b, digest(b)).ledger(4) == build_s75()
    assert decode_split_exit_job_request(b, digest(b)).signals[0].actual == "99"


@pytest.mark.parametrize(
    "mutation",
    [
        "extra",
        "duplicate-key",
        "bad-json",
        "utf8",
        "whitespace",
        "wrong-version",
        "wrong-policy",
        "reverse-schedule",
        "extra-signal",
        "extra-price",
        "price-type",
        "boolean-revision",
        "duplicate-signal",
        "duplicate-price",
        "reverse-tape",
        "oversize",
    ],
)
def test_rehashed_invalid_or_noncanonical_bytes_do_not_admit(mutation):
    original = pack()
    raw = json.loads(original)
    if mutation == "extra":
        candidate = wire(raw | {"external_order_allowed": True})
    elif mutation == "duplicate-key":
        candidate = b'{"format_version":"synthetic-split-exit-job-v1",' + original[1:]
    elif mutation == "bad-json":
        candidate = b"[]"
    elif mutation == "utf8":
        candidate = b"\xff"
    elif mutation == "whitespace":
        candidate = original + b"\n"
    elif mutation == "oversize":
        candidate = b"x" * (1024 * 1024 + 1)
    else:
        if mutation == "wrong-version":
            raw["format_version"] = "v999"
        elif mutation == "wrong-policy":
            raw["policy"]["calendar"] = "fixture-1"
        elif mutation == "reverse-schedule":
            raw["schedule"].reverse()
        elif mutation == "extra-signal":
            raw["signals"][0]["source_url"] = "ignored"
        elif mutation == "extra-price":
            raw["prices"][0]["series_id"] = "forged"
        elif mutation == "price-type":
            raw["prices"][0]["price"] = 100
        elif mutation == "boolean-revision":
            raw["prices"][0]["revision"] = True
        elif mutation == "duplicate-signal":
            raw["signals"].append(raw["signals"][0])
        elif mutation == "duplicate-price":
            raw["prices"].append(raw["prices"][0])
        elif mutation == "reverse-tape":
            raw["prices"].reverse()
        candidate = wire(raw)
    with pytest.raises(ValueError):
        decode_split_exit_job_request(candidate, digest(candidate))


@pytest.mark.parametrize("pin", ["", "g" * 64, "0" * 64, True, None])
def test_bad_external_request_pin_rejected(pin):
    with pytest.raises(ValueError):
        decode_split_exit_job_request(pack(), pin)


@pytest.mark.parametrize("n", [0, -1, 5, True, 1.5])
def test_ledger_prefix_bounds(n):
    body = pack()
    with pytest.raises(ValueError):
        decode_split_exit_job_request(body, digest(body)).ledger(n)


@pytest.mark.parametrize(
    "case",
    [
        "short",
        "long",
        "order",
        "same-cut",
        "naive-clock",
        "list",
        "foreign-source",
        "foreign-event",
        "foreign-price-series",
        "duplicate-signal",
        "duplicate-price",
        "bad-revision",
        "bad-final",
        "bad-price",
        "wrong-time",
    ],
)
def test_raw_admission_refuses_wrong_scope_duplicate_or_invalid_scalar(case):
    cuts, sigs, prices = CUTS, SIGNALS, ROWS
    if case == "short":
        cuts = cuts[:3]
    elif case == "long":
        cuts = (*cuts, cuts[-1] + US)
    elif case == "order":
        cuts = cuts[::-1]
    elif case == "same-cut":
        cuts = (*cuts[:3], cuts[2])
    elif case == "naive-clock":
        cuts = (cuts[0].replace(tzinfo=None), *cuts[1:])
    elif case == "list":
        cuts = list(cuts)
    elif case == "foreign-source":
        sigs = (replace(sigs[0], source_id="other"), *sigs[1:])
    elif case == "foreign-event":
        sigs = (replace(sigs[0], event_key="other"), *sigs[1:])
    elif case == "foreign-price-series":
        prices = (replace(prices[0], series_id="other"), *prices[1:])
    elif case == "duplicate-signal":
        sigs = (*sigs, sigs[0])
    elif case == "duplicate-price":
        prices = (*prices, prices[0])
    elif case == "bad-revision":
        prices = (replace(prices[0], revision=True), *prices[1:])
    elif case == "bad-final":
        prices = (replace(prices[0], final=1), *prices[1:])
    elif case == "bad-price":
        p = replace(prices[0])
        object.__setattr__(p, "price", "not-decimal")
        prices = (p, *prices[1:])
    elif case == "wrong-time":
        p = replace(prices[0])
        object.__setattr__(p, "ingested_at", p.event_at - US)
        prices = (p, *prices[1:])
    with pytest.raises(ValueError):
        pack(cuts, sigs, prices)


def test_bound_1024_each_tape_extreme_compact_decimal_and_no_eager_build(monkeypatch):
    signals = tuple(replace(SCHEDULE, revision=i + 1) for i in range(1024))
    prices = tuple(replace(ROWS[0], revision=i + 1, price=Decimal("1e128")) for i in range(1024))

    def forbidden(*args, **kwargs):
        raise AssertionError("enqueue codec must not run S75")

    with monkeypatch.context() as m:
        m.setattr(SplitExitJobRequest, "ledger", forbidden)
        if hasattr(codec, "build_synthetic_split_exit_ledger"):
            m.setattr(codec, "build_synthetic_split_exit_ledger", forbidden)
        b = pack(signals=signals, prices=prices)
        decoded = decode_split_exit_job_request(b, digest(b))
        assert len(decoded.signals) == len(decoded.prices) == 1024
        assert decoded.prices[0].price == Decimal("1e128")
        with pytest.raises(ValueError):
            pack(signals=(*signals, replace(signals[-1], revision=1025)), prices=prices)
        with pytest.raises(ValueError):
            pack(signals=signals, prices=(*prices, replace(prices[-1], revision=1025)))
    assert decoded.ledger(1).completed_cuts == 1


@pytest.mark.integration
def test_actual_pg17_runtime_role_separate_new_and_existing_condition_generic_workers(pg17):
    with psycopg.connect(pg17()) as conn:
        assert 170000 <= conn.info.server_version < 180000
        assert conn.info.host == "127.0.0.1"
        assert conn.execute("SELECT current_database(),current_user").fetchone() == (
            BACKTEST,
            BACKTEST + "_runtime",
        )
        assert (
            conn.execute(
                "SELECT rolsuper,rolcreatedb,rolcreaterole,rolbypassrls "
                "FROM pg_roles WHERE rolname=current_user"
            ).fetchone()
            == (False,) * 4
        )
        fixed = _enqueue(conn)
        condition = pack_condition()
        other = condition_jobs.enqueue(conn, OWNER, uuid4().hex, condition, digest(condition))
        assert condition_jobs.get_job(conn, OWNER, fixed.id) is None
        assert condition_jobs.claim(conn, OWNER, fixed.id) is None
        assert jobs.get_job(conn, OWNER, other.id) is None
        assert jobs.claim(conn, OWNER, other.id) is None
        assert generic_jobs.claim(conn, owner=OWNER) is None
        assert conn.execute(
            "SELECT count(*) FROM ops.jobs WHERE owner_ref=%s", (OWNER,)
        ).fetchone() == (0,)
        _assert_saved(conn, fixed, pack(), 0, None)
    for role in ("read", "relay"):
        with psycopg.connect(pg17(role=role)) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"SELECT id FROM {TABLE}")
    for database in (
        "autoaxe_dev",
        "autoaxe_test",
        "autoaxe_market",
        "autoaxe_app",
        "autoaxe_dry_run",
        "autoaxe_paper_local",
        "autoaxe_paper_broker",
        "autoaxe_live",
        "autoaxe_identity",
    ):
        # All these DB names belong only to the same newly provisioned temp cluster.
        with psycopg.connect(pg17(database)) as conn:
            assert conn.execute("SELECT to_regclass(%s)", (TABLE,)).fetchone() == (None,)
            assert conn.execute("SELECT to_regclass('ops.synthetic_replay_jobs')").fetchone() == (
                None,
            )
            with pytest.raises(ValueError):
                _enqueue(conn)


@pytest.mark.integration
def test_enqueue_pins_full_future_tape_idempotent_per_owner_before_any_s75_evaluation(
    pg17, monkeypatch
):
    original = pack()
    modified = pack(prices=(*ROWS[:-1], replace(ROWS[-1], price=Decimal("999"))))
    key = uuid4().hex

    def no_compute(*args, **kwargs):
        raise AssertionError("enqueue must not evaluate a ledger")

    with monkeypatch.context() as m, psycopg.connect(pg17()) as conn:
        m.setattr(SplitExitJobRequest, "ledger", no_compute)
        if hasattr(codec, "build_synthetic_split_exit_ledger"):
            m.setattr(codec, "build_synthetic_split_exit_ledger", no_compute)
        initial = _enqueue(conn, key, body=original)
        _assert_saved(conn, initial, original, 0, None)
        assert (initial.owner, initial.status, initial.generation) == (OWNER, "queued", 0)
        assert _enqueue(conn, key, body=original) == initial
        with pytest.raises(ValueError):
            _enqueue(conn, key, body=modified)
        with pytest.raises(ValueError):
            jobs.enqueue(conn, OWNER, key, modified, digest(original))
        other = _enqueue(conn, key, owner=OTHER, body=modified)
        assert other.id != initial.id
        assert jobs.get_job(conn, OTHER, initial.id) is None
        assert jobs.claim(conn, OTHER, initial.id) is None
        assert jobs.cancel(conn, OTHER, initial.id) is None
        assert _result(conn, initial, owner=OTHER) is None
        assert _result(conn, initial) is None
    with psycopg.connect(pg17()) as conn:
        assert jobs.get_job(conn, OWNER, initial.id) == initial
        assert jobs.get_job(conn, OTHER, other.id) == other


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mask", "truth", "want"),
    [
        ((1, 1, 1), "TRUE", "CLOSED"),
        ((1, 1, 0), "TRUE", "PARTIALLY_CLOSED"),
        ((1, 0, 1), "TRUE", "PARTIALLY_CLOSED"),
        ((1, 0, 0), "TRUE", "OPEN_UNVALUED"),
        ((0, 1, 1), "TRUE", "ENTRY_UNFILLED"),
        ((1, 1, 1), "FALSE", "NO_SIGNAL"),
        ((1, 1, 1), "UNKNOWN", "INDETERMINATE"),
    ],
)
def test_actual_db_exact_each_committed_s75_prefix_and_completed_terminal_not_necessarily_closed(
    pg17, mask, truth, want
):
    prices = tuple(r for r, present in zip(ROWS, mask, strict=True) if present)
    signals = (
        SIGNALS
        if truth == "TRUE"
        else ((SCHEDULE, replace(ACTUAL, actual="4")) if truth == "FALSE" else ())
    )
    body = pack(signals=signals, prices=prices)
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn, body=body)
        lease = jobs.claim(conn, OWNER, job.id, lease_seconds=60)
        assert lease and lease.generation == 1
    for n in (1, 2, 3, 4):
        expected = build_s75(through=n, signals=signals, prices=prices)
        with psycopg.connect(pg17()) as conn:
            actual = _advance(conn, lease, body)
            _assert_saved(conn, actual, body, n, expected)
            assert actual.status == ("completed" if n == 4 else "running")
            assert _result(conn, actual, body) == (expected if n == 4 else None)
            assert _result(conn, actual, body, owner=OTHER) is None
    with psycopg.connect(pg17()) as conn:
        final = _result(conn, actual, body)
        assert final == build_s75(signals=signals, prices=prices)
        info = json.loads(final.canonical_json)
        assert info["status"] == want and info["decision_truth"] == truth
        assert (info["cost"] is not None) == (want == "CLOSED")
        if want == "CLOSED":
            assert info["cost"]["total_cost"] == "0.15"
        elif want == "PARTIALLY_CLOSED":
            assert info["remaining_quantity"] == "1"
        assert jobs.claim(conn, OWNER, job.id) is None
        assert jobs.cancel(conn, OWNER, job.id) == actual
        with pytest.raises(jobs.StaleSplitExitLease):
            _advance(conn, lease, body)


@pytest.mark.integration
def test_only_caller_commits_enqueue_claim_advance_cancel_and_autocommit_refused(pg17):
    with psycopg.connect(pg17()) as writer, psycopg.connect(pg17()) as observer:
        abandoned = _enqueue(writer)
        assert jobs.get_job(observer, OWNER, abandoned.id) is None
        writer.rollback()
        assert jobs.get_job(observer, OWNER, abandoned.id) is None
        job = _enqueue(writer)
        writer.commit()
        lease = jobs.claim(writer, OWNER, job.id)
        assert lease and jobs.get_job(observer, OWNER, job.id) == job
        writer.rollback()
        assert jobs.get_job(observer, OWNER, job.id) == job
        lease = jobs.claim(writer, OWNER, job.id)
        assert lease
        writer.commit()
        one = _advance(writer, lease)
        _assert_saved(writer, one, pack(), 1, build_s75(through=1))
        assert jobs.get_job(observer, OWNER, job.id).completed_cuts == 0
        writer.rollback()
        assert jobs.get_job(observer, OWNER, job.id).completed_cuts == 0
        cancelled = jobs.cancel(writer, OWNER, job.id)
        assert cancelled.status == "cancelled"
        assert jobs.get_job(observer, OWNER, job.id).status == "running"
        writer.rollback()
        assert _advance(writer, lease) == one
        writer.commit()
        assert jobs.get_job(observer, OWNER, job.id) == one
    with psycopg.connect(pg17(), autocommit=True) as conn:
        with pytest.raises(ValueError):
            _enqueue(conn)
        with pytest.raises(ValueError):
            _advance(conn, lease)
        with pytest.raises(ValueError):
            jobs.cancel(conn, OWNER, job.id)


@pytest.mark.integration
@pytest.mark.parametrize("n", [0, 1, 2, 3])
def test_owner_cancellation_terminal_preserves_only_last_committed_prefix(pg17, n):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = None
        if n:
            lease = jobs.claim(conn, OWNER, job.id)
            assert lease
            for _ in range(n):
                _advance(conn, lease)
    with psycopg.connect(pg17()) as conn:
        assert jobs.cancel(conn, OTHER, job.id) is None
        cancelled = jobs.cancel(conn, OWNER, job.id)
        assert cancelled.status == "cancelled"
        _assert_saved(conn, cancelled, pack(), n, build_s75(through=n) if n else None)
    with psycopg.connect(pg17()) as conn:
        assert jobs.cancel(conn, OWNER, job.id) == cancelled
        assert jobs.claim(conn, OWNER, job.id) is None
        assert _result(conn, job) is None
        if lease:
            with pytest.raises(jobs.StaleSplitExitLease):
                _advance(conn, lease)


@pytest.mark.integration
def test_racing_claims_one_winner_exact_fence_and_external_request_pin(pg17):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
    barrier = Barrier(2)

    def claimant():
        with psycopg.connect(pg17()) as conn:
            conn.execute("SET LOCAL statement_timeout='10s'")
            barrier.wait(15)
            return jobs.claim(conn, OWNER, job.id, lease_seconds=30)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = (pool.submit(claimant) for _ in range(2))
        results = (a.result(timeout=20), b.result(timeout=20))
    assert results.count(None) == 1
    winner = next(x for x in results if x)
    with psycopg.connect(pg17()) as conn:
        for wrong in (
            replace(winner, generation=winner.generation + 1),
            replace(winner, token=str(uuid4())),
            replace(winner, owner=OTHER),
            replace(winner, job_id=str(uuid4())),
        ):
            with pytest.raises(jobs.StaleSplitExitLease):
                _advance(conn, wrong)
        with pytest.raises(ValueError):
            jobs.advance(conn, winner, trusted_request_sha256="0" * 64)
        assert jobs.get_job(conn, OWNER, job.id).completed_cuts == 0
        one = _advance(conn, winner)
        _assert_saved(conn, one, pack(), 1, build_s75(through=1))


@pytest.mark.integration
def test_crashed_separate_worker_loses_uncommitted_cut_then_natural_lease_expiry_and_new_generation(
    pg17,
):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
    # No credentials in argv/logs, DSN delivered via stdin only; no Python finally/conn close.
    child = """
import json,os,sys
import psycopg
from autoaxe.infrastructure import split_exit_jobs as jobs
dsn,owner,jid,pin=json.load(sys.stdin)
conn=psycopg.connect(dsn)
assert conn.info.host=='127.0.0.1' and conn.info.dbname=='autoaxe_backtest'
lease=jobs.claim(conn,owner,jid,lease_seconds=3)
assert lease and lease.generation==1
for n in (1,2):
    first=jobs.advance(conn,lease,trusted_request_sha256=pin)
    assert first.completed_cuts==n
conn.commit()
third=jobs.advance(conn,lease,trusted_request_sha256=pin)
assert third.completed_cuts==3
print(lease.token,flush=True)
os._exit(23)
"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", child],
        input=json.dumps([pg17(), OWNER, job.id, digest(pack())]),
        text=True,
        capture_output=True,
        timeout=35,
    )
    assert run.returncode == 23, "child did not reach induced crash after provisional third cut"
    token = run.stdout.strip()
    with psycopg.connect(pg17()) as conn:
        observed = jobs.get_job(conn, OWNER, job.id)
        assert observed.generation == 1
        _assert_saved(conn, observed, pack(), 2, build_s75(through=2))
        conn.execute(
            f"SELECT pg_sleep(greatest(0,extract(epoch FROM lease_until-clock_timestamp()))"
            f"::float8+0.02) FROM {TABLE} WHERE id=%s",
            (job.id,),
        )
        stale = jobs.SplitExitLease(job.id, OWNER, 1, token)
        with pytest.raises(jobs.StaleSplitExitLease):
            _advance(conn, stale)
        next_lease = jobs.claim(conn, OWNER, job.id)
        assert next_lease and next_lease.generation == 2 and next_lease.token != token
        with pytest.raises(jobs.StaleSplitExitLease):
            _advance(conn, stale)
        resumed = _advance(conn, next_lease)
        _assert_saved(conn, resumed, pack(), 3, build_s75(through=3))
    with psycopg.connect(pg17()) as conn:
        last = _advance(conn, next_lease)
        assert last.status == "completed"
        assert _result(conn, last) == build_s75()


@pytest.mark.integration
def test_runtime_has_no_immutable_request_owner_key_delete_or_checksum_bypass_privileges(pg17):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        for column in (
            "id",
            "owner_ref",
            "idempotency_key",
            "request_bytes",
            "request_sha256",
            "total_cuts",
        ):
            assert not conn.execute(
                "SELECT has_column_privilege(current_user,%s,%s,'UPDATE')", (TABLE, column)
            ).fetchone()[0]
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(f"UPDATE {TABLE} SET request_bytes=request_bytes WHERE id=%s", (job.id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(f"DELETE FROM {TABLE} WHERE id=%s", (job.id,))
        lease = jobs.claim(conn, OWNER, job.id)
        assert lease
        one = _advance(conn, lease)
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute(f"UPDATE {TABLE} SET ledger_sha256=%s WHERE id=%s", ("0" * 64, job.id))
        _assert_saved(conn, one, pack(), 1, build_s75(through=1))


@pytest.mark.integration
@pytest.mark.parametrize("complete", [False, True])
def test_rehashed_forged_saved_ledger_bytes_refused_by_actual_prefix_and_full_result_recompute(
    pg17, complete
):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = jobs.claim(conn, OWNER, job.id)
        assert lease
        n = 4 if complete else 2
        for _ in range(n):
            actual = _advance(conn, lease)
        body = bytearray(build_s75(through=n).canonical_json.encode())
        decoded = json.loads(body)
        decoded["remaining_quantity"] = "99"
        tampered = wire(decoded)
        assert digest(tampered) != actual.ledger_sha256
        # New digest and altered bytes are internally consistent at the SQL storage layer.
        conn.execute(
            f"UPDATE {TABLE} SET ledger_bytes=%s,ledger_sha256=%s WHERE id=%s",
            (tampered, digest(tampered), job.id),
        )
    with psycopg.connect(pg17()) as conn:
        with pytest.raises(ValueError):
            if complete:
                _result(conn, actual)
            else:
                _advance(conn, lease)
        saved = _stored(conn, actual)
        assert saved[2:] == (n, tampered, digest(tampered))


@pytest.mark.integration
def test_trusted_request_pin_is_external_even_if_admin_replaces_full_raw_bytes_and_checksum(pg17):
    body = pack()
    modified = pack(prices=(*ROWS[:-1], replace(ROWS[-1], price=Decimal("999"))))
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn, body=body)
        lease = jobs.claim(conn, OWNER, job.id)
        assert lease
        first = _advance(conn, lease, body)
        _assert_saved(conn, first, body, 1, build_s75(through=1))
    # Deliberate owner-capability fault injection only on this disposable fixture.
    with psycopg.connect(pg17(role="migration")) as conn:
        conn.execute(
            f"UPDATE {TABLE} SET request_bytes=%s,request_sha256=%s WHERE id=%s",
            (modified, digest(modified), job.id),
        )
    with psycopg.connect(pg17()) as conn:
        with pytest.raises(ValueError):
            _advance(conn, lease, body)
        assert _stored(conn, job) == (
            modified,
            digest(modified),
            1,
            build_s75(through=1).canonical_json.encode(),
            build_s75(through=1).sha256,
        )


@pytest.mark.integration
def test_cancel_commits_while_worker_computes_then_delayed_publish_refused(pg17, monkeypatch):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = jobs.claim(conn, OWNER, job.id)
        assert lease
    computed, release = Event(), Event()
    real = SplitExitJobRequest.ledger

    def pause(self, n):
        actual = real(self, n)
        computed.set()
        assert release.wait(15)
        return actual

    monkeypatch.setattr(SplitExitJobRequest, "ledger", pause)

    def worker():
        with psycopg.connect(pg17()) as conn:
            return _advance(conn, lease)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(worker)
        try:
            assert computed.wait(15)
            with psycopg.connect(pg17()) as conn:
                conn.execute("SET LOCAL lock_timeout='3s'")
                cancelled = jobs.cancel(conn, OWNER, job.id)
                assert cancelled.status == "cancelled" and cancelled.completed_cuts == 0
        finally:
            release.set()
        with pytest.raises(jobs.StaleSplitExitLease):
            pending.result(timeout=15)
    with psycopg.connect(pg17()) as conn:
        assert jobs.get_job(conn, OWNER, job.id) == cancelled
        assert _result(conn, job) is None
        _assert_saved(conn, cancelled, pack(), 0, None)


@pytest.mark.parametrize(
    ("changes", "status", "reason"),
    [
        ({"final": False}, "PARTIALLY_CLOSED", "not_final"),
        ({"generation": "incompatible-v2"}, "PARTIALLY_CLOSED", "price_basis_mismatch"),
    ],
)
def test_wire_preserves_latest_wrong_basis_or_nonfinal_without_selecting_older_fallback(
    changes, status, reason
):
    winner = replace(ROWS[-1], revision=2, ref="unusable-latest", **changes)
    rows = (*ROWS, winner)
    b = pack(prices=rows)
    read = decode_split_exit_job_request(b, digest(b))
    assert len(read.prices) == len(rows)
    result = read.ledger(4)
    assert result == build_s75(prices=rows)
    raw = json.loads(result.canonical_json)
    assert raw["status"] == status and raw["cost"] is None
    assert raw["attempts"][-1]["reason"] == reason
    assert raw["remaining_quantity"] == "1"


@pytest.mark.integration
def test_actual_same_lease_concurrent_advances_only_one_publishes_observed_prefix(
    pg17, monkeypatch
):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = jobs.claim(conn, OWNER, job.id, lease_seconds=60)
        assert lease
    barrier = Barrier(2)
    real = SplitExitJobRequest.ledger

    def rendezvous(self, n):
        output = real(self, n)
        assert n == 1
        barrier.wait(15)
        return output

    def attempt():
        with psycopg.connect(pg17()) as conn:
            try:
                return _advance(conn, lease)
            except jobs.StaleSplitExitLease:
                return None

    with monkeypatch.context() as m:
        m.setattr(SplitExitJobRequest, "ledger", rendezvous)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = (pool.submit(attempt) for _ in range(2))
            outcomes = (a.result(timeout=20), b.result(timeout=20))
    assert outcomes.count(None) == 1
    one = next(x for x in outcomes if x)
    with psycopg.connect(pg17()) as conn:
        assert jobs.get_job(conn, OWNER, job.id) == one
        _assert_saved(conn, one, pack(), 1, build_s75(through=1))
        two = _advance(conn, lease)
        _assert_saved(conn, two, pack(), 2, build_s75(through=2))


@pytest.mark.integration
def test_actual_s75_resume_called_only_after_exact_prior_ledger_rebuild(pg17, monkeypatch):
    with psycopg.connect(pg17()) as conn:
        job = _enqueue(conn)
        lease = jobs.claim(conn, OWNER, job.id)
        assert lease
    originals, resumes = [], []
    build = codec.build_synthetic_split_exit_ledger
    resume = jobs.resume_synthetic_split_exit_ledger

    def build_spy(**kw):
        originals.append(kw["through"])
        return build(**kw)

    def resume_spy(prefix, **kw):
        resumes.append((prefix.completed_cuts, prefix.sha256, kw["trusted_sha256"], kw["through"]))
        return resume(prefix, **kw)

    monkeypatch.setattr(codec, "build_synthetic_split_exit_ledger", build_spy)
    monkeypatch.setattr(jobs, "resume_synthetic_split_exit_ledger", resume_spy)
    for n in range(1, 5):
        with psycopg.connect(pg17()) as conn:
            actual = _advance(conn, lease)
            assert actual.completed_cuts == n
    assert originals == [1, 1, 2, 3]
    assert resumes == [
        (n, build_s75(through=n).sha256, build_s75(through=n).sha256, n + 1) for n in range(1, 4)
    ]
