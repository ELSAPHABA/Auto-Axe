"""S90: committed S89 jobs to exact S76 analytics and explicit immutable local approval.

Real database tests use only S67's pinned, disposable loopback/tmpfs PG17 fixture.
The independent report oracle starts from original raw S75 tapes, never DB receipts.
"""

import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from test_phase4_replay_jobs import pack as pack_condition
from test_phase4_replay_jobs import pg17 as _shared_pg17
from test_phase4_synthetic_ledger_realized_report import OPENING, PERIODS, RF, START, WEEK
from test_phase4_synthetic_ledger_realized_report import coverage as weeks
from test_phase4_synthetic_ledger_realized_report import member as raw_member

from autoaxe.application import synthetic_split_exit_report as application
from autoaxe.domain.split_exit_job_request import encode_split_exit_job_request
from autoaxe.domain.synthetic_ledger_realized_report import build_synthetic_ledger_realized_report
from autoaxe.domain.synthetic_split_exit_report import (
    SplitExitJobRef,
    validate_completed_split_exit_report,
)
from autoaxe.infrastructure import replay_jobs as condition_jobs
from autoaxe.infrastructure import split_exit_jobs as jobs
from autoaxe.infrastructure import synthetic_split_exit_report_registry as registry

pg17 = _shared_pg17
OWNER = "fixture/S90:Owner"
OTHER = "fixture/s90:Owner"
RID = "split-report-01"
TABLE = "ops.synthetic_split_exit_jobs"
STEP = timedelta(seconds=10)
DEFAULT_WEEKS = weeks(True, True, True, True, True)
INVALID = (ValueError, PermissionError, OSError)


def digest(value):
    return sha256(value).hexdigest()


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


@pytest.fixture(autouse=True)
def fixture_env(monkeypatch):
    for key in list(os.environ):
        if key.upper().startswith(("AUTOAXE_", "PG")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")


def schedule(day):
    start = START + timedelta(days=day)
    return tuple(start + i * STEP for i in range(4))


def source(day, prices=("100", "102", "103"), actual="11"):
    return raw_member(schedule(day), prices, actual)


def _input(member):
    return encode_split_exit_job_request(
        schedule=member.schedule, signals=member.signals, prices=member.prices
    )


def _seed(conn, member, *, owner=OWNER):
    payload = _input(member)
    return jobs.enqueue(conn, owner, uuid4().hex, payload, digest(payload))


def _complete_in(conn, member, *, owner=OWNER):
    job = _seed(conn, member, owner=owner)
    lease = jobs.claim(conn, owner, job.id, lease_seconds=60)
    assert lease
    for n in range(1, 5):
        done = jobs.advance(conn, lease, trusted_request_sha256=job.request_sha256)
        assert done.completed_cuts == n
    assert done.status == "completed" and done.ledger_sha256 == member.trusted_sha256
    return SplitExitJobRef(done.id, done.request_sha256, done.ledger_sha256)


def _complete(pg17, member, *, owner=OWNER):
    with psycopg.connect(pg17()) as conn:
        return _complete_in(conn, member, owner=owner)


def _cohort(members, **kw):
    return build_synthetic_ledger_realized_report(
        **{
            "members": members,
            "start_at": START,
            "opening_balance": OPENING,
            "coverage": DEFAULT_WEEKS,
            "weekly_risk_free": RF,
            "periods_per_year": PERIODS,
            **kw,
        }
    )


def _params(refs, owner=OWNER, **kw):
    return {
        "owner": owner,
        "jobs": refs,
        "start_at": START,
        "opening_balance": OPENING,
        "coverage": DEFAULT_WEEKS,
        "weekly_risk_free": RF,
        "periods_per_year": PERIODS,
        **kw,
    }


def _export(pg17, refs, owner=OWNER, **kw):
    with psycopg.connect(pg17(), autocommit=True) as conn:
        return application.export_completed_split_exit_report(conn, **_params(refs, owner, **kw))


def _outer(cohort, refs, owner=OWNER):
    return canonical(
        {
            "format_version": "synthetic-split-exit-job-report-v1",
            "scope": "HYPOTHETICAL_SYNTHETIC_REPLAY",
            "external_order_allowed": False,
            "owner_sha256": digest(owner.encode("utf-8")),
            "jobs": [
                {
                    "job_id": r.job_id,
                    "request_sha256": r.request_sha256,
                    "ledger_sha256": r.ledger_sha256,
                }
                for r in refs
            ],
            "cohort_sha256": cohort.sha256,
            "cohort": json.loads(cohort.canonical_json),
            "artifact_sha256": cohort.artifact.sha256,
            "artifact": json.loads(cohort.artifact.canonical_json),
        }
    )


def _pure_fixture():
    members = (source(3), source(10, ("100", "102", None)), source(17, actual="9"))
    refs = tuple(
        SplitExitJobRef(str(uuid4()), digest(_input(m)), m.trusted_sha256) for m in members
    )
    c = _cohort(members)
    return _outer(c, refs), c, refs, members


@pytest.fixture(scope="module")
def completed(pg17):
    # Weekly support: week 1 CLOSED net 4.85; week 2 CLOSED hidden by partial;
    # week3 known idle; week4 entry unfilled; after gap wk5 independent net
    # remains known, but balances/returns cannot restart from opening amount.
    members = (
        source(3),
        source(10, ("100", "100.05", "100.10")),
        source(11, ("100", None, "900")),
        source(17, actual="9"),
        source(24, (None, "102", "103")),
        source(31, ("100", "101", "101")),
    )
    with psycopg.connect(pg17()) as conn:
        refs = tuple(_complete_in(conn, m) for m in members)
    return members, refs


def _approve(pg17, root, result, refs, *, owner=OWNER, rid=RID, approved=True, **kw):
    params = _params(refs, owner, **kw)
    params.pop("owner")
    with psycopg.connect(pg17(), autocommit=True) as conn:
        return registry.approve_completed_split_exit_report(
            conn,
            registry_root=root,
            owner_subject_ref=owner,
            report_id=rid,
            report_sha256=result.sha256,
            approved=approved,
            **params,
        )


def _read(root, result, pin, *, owner=OWNER, rid=RID):
    return registry.read_approved_completed_split_exit_report(
        registry_root=root,
        owner_subject_ref=owner,
        report_id=rid,
        report_sha256=result.sha256,
        approval_sha256=pin,
    )


def _files(root, result, owner=OWNER, rid=RID):
    ownerhash = digest(owner.encode("utf-8"))
    marker = root / f"split-exit-job-report-approved-{ownerhash}-{rid}.json"
    asset = root / f"split-exit-job-report-aggregate-{result.sha256}.json"
    return marker, asset


def _db_state(pg17, refs):
    with psycopg.connect(pg17()) as conn:
        return conn.execute(
            f"SELECT id,owner_ref,status,generation,completed_cuts,request_bytes,request_sha256,"
            f"ledger_bytes,ledger_sha256,lease_until,lease_token FROM {TABLE} "
            "WHERE id=ANY(%s::uuid[]) ORDER BY id",
            ([r.job_id for r in refs],),
        ).fetchall()


def test_pure_validator_accepts_actual_s76_nested_canonical_bytes_and_exact_owner_pin():
    body, cohort, refs, _ = _pure_fixture()
    validate_completed_split_exit_report(body, digest(body), owner=OWNER)
    expected = json.loads(body)
    assert canonical(expected["cohort"]) == cohort.canonical_json
    assert canonical(expected["artifact"]) == cohort.artifact.canonical_json
    assert expected["cohort_sha256"] == cohort.sha256
    assert expected["artifact_sha256"] == cohort.artifact.sha256
    assert [j["ledger_sha256"] for j in expected["jobs"]] == [r.ledger_sha256 for r in refs]
    for pin in ("0" * 64, "", digest(body).upper()):
        with pytest.raises(ValueError):
            validate_completed_split_exit_report(body, pin, owner=OWNER)
    with pytest.raises(ValueError):
        validate_completed_split_exit_report(body, digest(body), owner=OTHER)


def _repin_nested(raw):
    raw["artifact_sha256"] = digest(canonical(raw["artifact"]))
    raw["cohort"]["artifact_sha256"] = raw["artifact_sha256"]
    raw["cohort_sha256"] = digest(canonical(raw["cohort"]))
    return canonical(raw)


@pytest.mark.parametrize(
    "variant",
    [
        "extra",
        "duplicate-key",
        "utf8",
        "wrong-format",
        "scope",
        "external",
        "owner",
        "job-duplicate",
        "job-pin",
        "job-order",
        "job-id",
        "job-unknown-field",
        "cohort-pin",
        "artifact-pin",
        "nested-trade-net",
        "nested-week-net",
        "nested-hidden-close",
        "nested-coverage",
        "nested-status",
        "nested-affected",
        "nested-job-pin",
        "nested-format",
        "hidden-ref",
        "whitespace",
        "oversize",
    ],
)
def test_strict_rehashed_invalid_or_contradictory_report_cannot_validate(variant):
    body, _, _, _ = _pure_fixture()
    raw = json.loads(body)
    if variant == "extra":
        candidate = canonical(raw | {"raw_tape": []})
    elif variant == "duplicate-key":
        candidate = b'{"format_version":"synthetic-split-exit-job-report-v1",' + body[1:]
    elif variant == "utf8":
        candidate = b"\xff"
    elif variant == "oversize":
        candidate = b"x" * (4 * 1024 * 1024 + 1)
    elif variant == "whitespace":
        candidate = body + b"\n"
    else:
        if variant == "wrong-format":
            raw["format_version"] = "other"
        elif variant == "scope":
            raw["scope"] = "LIVE"
        elif variant == "external":
            raw["external_order_allowed"] = True
        elif variant == "owner":
            raw["owner_sha256"] = "0" * 64
        elif variant == "job-duplicate":
            raw["jobs"][1] = raw["jobs"][0]
        elif variant == "job-pin":
            raw["jobs"][0]["request_sha256"] = "bad"
        elif variant == "job-order":
            raw["jobs"].reverse()
        elif variant == "job-id":
            raw["jobs"][0]["job_id"] = "not-uuid"
        elif variant == "job-unknown-field":
            raw["jobs"][0]["net"] = "99999"
        elif variant == "cohort-pin":
            raw["cohort_sha256"] = "0" * 64
        elif variant == "artifact-pin":
            raw["artifact_sha256"] = "0" * 64
        elif variant == "nested-trade-net":
            raw["artifact"]["trade_log"][0]["net"] = "99999"
        elif variant == "nested-week-net":
            raw["artifact"]["weekly_returns"][0]["net"] = "99999"
        elif variant == "nested-hidden-close":
            raw["artifact"]["trade_log"][0]["closed_at"] = raw["artifact"]["weekly_returns"][1][
                "end_at"
            ]
        elif variant == "nested-coverage":
            raw["cohort"]["coverage"][1]["effective_complete"] = True
        elif variant == "nested-status":
            raw["cohort"]["members"][1]["status"] = "CLOSED"
        elif variant == "nested-affected":
            raw["cohort"]["members"][1]["incomplete_week_ends"] = []
        elif variant == "nested-job-pin":
            raw["cohort"]["members"][0]["sha256"] = "0" * 64
        elif variant == "nested-format":
            raw["cohort"]["members"][0]["format_version"] = "other"
        elif variant == "hidden-ref":
            raw["artifact"]["raw_quotes"] = [{"ref": "forbidden"}]
        candidate = (
            _repin_nested(raw)
            if variant.startswith("nested-") or variant == "hidden-ref"
            else canonical(raw)
        )
    with pytest.raises((ValueError, OSError)):
        validate_completed_split_exit_report(candidate, digest(candidate), owner=OWNER)


@pytest.mark.integration
def test_actual_committed_cohort_exact_s76_lineage_and_s26_masked_analytics(pg17, completed):
    members, refs = completed
    before = _db_state(pg17, refs)
    actual = _export(pg17, refs)
    expected = _cohort(members)
    assert actual.cohort == expected
    assert actual.canonical_json == _outer(expected, refs)
    assert actual.sha256 == digest(actual.canonical_json)
    body = json.loads(actual.canonical_json)
    statuses = [m["status"] for m in body["cohort"]["members"]]
    assert statuses == [
        "CLOSED",
        "CLOSED",
        "PARTIALLY_CLOSED",
        "NO_SIGNAL",
        "ENTRY_UNFILLED",
        "CLOSED",
    ]
    assert [r["effective_complete"] for r in body["cohort"]["coverage"]] == [
        True,
        False,
        True,
        False,
        True,
    ]
    report = body["artifact"]
    assert [w["net"] for w in report["weekly_returns"]] == ["4.85", None, "0", None, "1.85"]
    assert [r["status"] for r in report["close_activity"]["weeks"]] == [
        "ACTIVE",
        "UNKNOWN",
        "CONFIRMED_IDLE",
        "UNKNOWN",
        "ACTIVE",
    ]
    assert report["equity"] is None and report["payoff"] is None
    assert report["weekly_sharpe"]["status"] == "INCOMPLETE_COVERAGE"
    assert [w["opening_balance"] for w in report["weekly_returns"]] == [
        "1000",
        None,
        None,
        None,
        None,
    ]
    assert [r["net"] for r in report["trade_log"]] == ["4.85", "1.85"]
    # No raw selected midpoint or signal payload/driver identity emitted.
    for prohibited in (
        b'"signals"',
        b'"prices"',
        b'"fills"',
        b'"selected_midpoints"',
        b"fixture-designated",
        b"fixture-release-v2",
        b"password",
        OWNER.encode(),
    ):
        assert prohibited not in actual.canonical_json
    assert _db_state(pg17, refs) == before
    validate_completed_split_exit_report(actual.canonical_json, actual.sha256, owner=OWNER)


@pytest.mark.integration
def test_committed_actual_cross_week_partial_member_downgrades_empty_intermediate_week(pg17):
    m = raw_member(
        (START + WEEK, START + WEEK + STEP, START + 2 * WEEK + STEP, START + 3 * WEEK),
        ("100", "101", None),
        "11",
    )
    ref = _complete(pg17, m)
    actual = _export(pg17, (ref,))
    assert actual.cohort == _cohort((m,))
    data = json.loads(actual.canonical_json)
    assert [w["effective_complete"] for w in data["cohort"]["coverage"]] == [
        False,
        False,
        False,
        True,
        True,
    ]
    assert data["cohort"]["members"][0]["status"] == "PARTIALLY_CLOSED"
    assert data["artifact"]["trade_log"] == []
    assert [w["net"] for w in data["artifact"]["weekly_returns"]] == [None, None, None, "0", "0"]


@pytest.mark.integration
def test_independent_false_coverage_never_promoted_by_no_signal_or_closed(pg17, completed):
    members, refs = completed
    flags = weeks(False, True, False, True, False)
    r = _export(pg17, refs, coverage=flags)
    assert r.cohort == _cohort(members, coverage=flags)
    assert [
        w["effective_complete"] for w in json.loads(r.canonical_json)["cohort"]["coverage"]
    ] == [False, False, False, False, False]


@pytest.mark.integration
def test_only_committed_complete_job_visible_same_writer_and_explicit_begin_refused(pg17):
    m = source(3)
    with psycopg.connect(pg17()) as writer, psycopg.connect(pg17(), autocommit=True) as reader:
        ref = _complete_in(writer, m)
        with pytest.raises(INVALID):
            application.export_completed_split_exit_report(writer, **_params((ref,)))
        with pytest.raises(INVALID):
            application.export_completed_split_exit_report(reader, **_params((ref,)))
        writer.commit()
        accepted = application.export_completed_split_exit_report(reader, **_params((ref,)))
        assert accepted.cohort == _cohort((m,))
        reader.execute("BEGIN")
        try:
            with pytest.raises(INVALID):
                application.export_completed_split_exit_report(reader, **_params((ref,)))
        finally:
            reader.execute("ROLLBACK")


@pytest.mark.integration
@pytest.mark.parametrize("state", ["queued", "running", "cancelled"])
def test_not_complete_job_never_aggregated_or_approved(pg17, completed, tmp_path, state):
    _, refs = completed
    m = source(4)
    with psycopg.connect(pg17()) as conn:
        job = _seed(conn, m)
        if state != "queued":
            lease = jobs.claim(conn, OWNER, job.id)
            assert lease
            jobs.advance(conn, lease, trusted_request_sha256=job.request_sha256)
        if state == "cancelled":
            jobs.cancel(conn, OWNER, job.id)
    wrong = SplitExitJobRef(job.id, job.request_sha256, m.trusted_sha256)
    with pytest.raises(INVALID):
        _export(pg17, (refs[0], wrong))
    good = _export(pg17, (refs[0],))
    with pytest.raises(INVALID):
        _approve(pg17, tmp_path, good, (refs[0], wrong))
    assert tuple(tmp_path.iterdir()) == ()


@pytest.mark.integration
def test_owner_id_pin_order_duplicate_overlap_and_old_lane_isolation(pg17, completed):
    members, refs = completed
    before = _db_state(pg17, refs)
    another = _complete(pg17, source(4), owner=OTHER)
    overlap = _complete(pg17, members[0])
    with psycopg.connect(pg17()) as conn:
        body = pack_condition()
        old = condition_jobs.enqueue(conn, OWNER, uuid4().hex, body, digest(body))
    fake = SplitExitJobRef(old.id, old.request_sha256, refs[0].ledger_sha256)
    for selected in (
        (replace(refs[0], job_id=str(uuid4())),),
        (replace(refs[0], request_sha256="0" * 64),),
        (replace(refs[0], ledger_sha256="0" * 64),),
        (replace(refs[0], request_sha256=refs[1].request_sha256),),
        (refs[1], refs[0]),
        (refs[0], refs[0]),
        (refs[0], overlap),
        (refs[0], another),
        (fake,),
    ):
        with pytest.raises(INVALID):
            _export(pg17, selected)
    with pytest.raises(INVALID):
        _export(pg17, (refs[0],), owner=OTHER)
    assert _export(pg17, (another,), owner=OTHER).cohort == _cohort((source(4),))
    assert _db_state(pg17, refs) == before


@pytest.mark.integration
@pytest.mark.parametrize("target", ["request", "ledger"])
def test_rehashed_database_mutation_not_trusted_without_actual_raw_and_external_pins(pg17, target):
    m = source(3)
    ref = _complete(pg17, m)
    if target == "ledger":
        with psycopg.connect(pg17()) as conn:
            raw = conn.execute(
                f"SELECT ledger_bytes FROM {TABLE} WHERE id=%s", (ref.job_id,)
            ).fetchone()[0]
            wire = json.loads(raw)
            wire["cost"]["net"] = "9999"
            forged = canonical(wire)
            conn.execute(
                f"UPDATE {TABLE} SET ledger_bytes=%s,ledger_sha256=%s WHERE id=%s",
                (forged, digest(forged), ref.job_id),
            )
        with pytest.raises(INVALID):
            _export(pg17, (replace(ref, ledger_sha256=digest(forged)),))
    else:
        amended = source(3, ("100", "102", "999"))
        forged = _input(amended)
        with psycopg.connect(pg17(role="migration")) as conn:
            conn.execute(
                f"UPDATE {TABLE} SET request_bytes=%s,request_sha256=%s WHERE id=%s",
                (forged, digest(forged), ref.job_id),
            )
        with pytest.raises(INVALID):
            _export(pg17, (replace(ref, request_sha256=digest(forged)),))
    with pytest.raises(INVALID):
        _export(pg17, (ref,))


@pytest.mark.integration
def test_fresh_autocommit_actual_runtime_db_and_fixture_permission_required(
    pg17, completed, monkeypatch
):
    _, refs = completed
    for dsn in (pg17("autoaxe_app"), pg17(role="read"), pg17(role="migration")):
        with psycopg.connect(dsn, autocommit=True) as conn:
            with pytest.raises(INVALID):
                application.export_completed_split_exit_report(conn, **_params((refs[0],)))
    with psycopg.connect(pg17()) as conn:
        with pytest.raises(INVALID):
            application.export_completed_split_exit_report(conn, **_params((refs[0],)))
    with psycopg.connect(pg17(), autocommit=True) as conn:
        monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "false")
        with pytest.raises(INVALID):
            application.export_completed_split_exit_report(conn, **_params((refs[0],)))


@pytest.mark.integration
@pytest.mark.parametrize(
    "case",
    [
        "empty",
        "list",
        "oversized",
        "invalid-ref",
        "invalid-id",
        "bad-raw-pin",
        "bad-terminal-pin",
        "owner-invalid",
        "bad-opening",
        "bad-rf",
        "bad-periods",
        "short-coverage",
        "outside-coverage",
    ],
)
def test_bad_cohort_request_fails_closed_without_mutating_actual_jobs(pg17, completed, case):
    _, refs = completed
    args = _params((refs[0],))
    if case == "empty":
        args["jobs"] = ()
    elif case == "list":
        args["jobs"] = list(refs)
    elif case == "oversized":
        args["jobs"] = (refs[0],) * 33
    elif case == "invalid-ref":
        args["jobs"] = (object(),)
    elif case == "invalid-id":
        args["jobs"] = (replace(refs[0], job_id="not-uuid"),)
    elif case == "bad-raw-pin":
        args["jobs"] = (replace(refs[0], request_sha256="x" * 64),)
    elif case == "bad-terminal-pin":
        args["jobs"] = (replace(refs[0], ledger_sha256=None),)
    elif case == "owner-invalid":
        args["owner"] = " "
    elif case == "bad-opening":
        args["opening_balance"] = Decimal("NaN")
    elif case == "bad-rf":
        args["weekly_risk_free"] = Decimal("NaN")
    elif case == "bad-periods":
        args["periods_per_year"] = True
    elif case == "short-coverage":
        args["coverage"] = ()
    elif case == "outside-coverage":
        args["jobs"] = (refs[-1],)
        args["coverage"] = weeks(True)
    before = _db_state(pg17, refs)
    with psycopg.connect(pg17(), autocommit=True) as conn, pytest.raises(INVALID):
        application.export_completed_split_exit_report(conn, **args)
    assert _db_state(pg17, refs) == before


@pytest.mark.integration
def test_member_and_coverage_exact_limits_32_and_256_and_one_over(pg17):
    # Actual 32 distinct ordered jobs, 4 genuine durable cuts each. Use
    # 4 slots per each weekday of 7 reviewed weeks; no provider or trading I/O.
    days = []
    day = 3
    while len(days) < 32:
        d = START + timedelta(days=day)
        if d.weekday() < 5 and d.date().isoformat() not in {"2026-11-26", "2026-12-25"}:
            days.append(day)
        day += 1
    members = tuple(source(day, actual="9") for day in days)
    with psycopg.connect(pg17()) as conn:
        refs = tuple(_complete_in(conn, m) for m in members)
    full = weeks(*([True] * 256))
    result = _export(pg17, refs, coverage=full)
    assert result.cohort == _cohort(members, coverage=full)
    assert len(json.loads(result.canonical_json)["jobs"]) == 32
    assert len(json.loads(result.canonical_json)["artifact"]["weekly_returns"]) == 256
    with pytest.raises(INVALID):
        _export(pg17, (*refs, refs[0]), coverage=full)
    with pytest.raises(INVALID):
        _export(pg17, refs, coverage=weeks(*([True] * 257)))


@pytest.mark.integration
def test_explicit_approval_only_actual_recomputed_report_and_immutable_owner_id_retry(
    pg17, completed, tmp_path
):
    _, refs = completed
    result = _export(pg17, refs)
    assert tuple(tmp_path.iterdir()) == ()  # export never writes/approves
    with pytest.raises(INVALID):
        _approve(pg17, tmp_path, result, refs, approved=False)
    fake = replace(result, sha256="0" * 64)
    with pytest.raises(INVALID):
        _approve(pg17, tmp_path, fake, refs)
    assert tuple(tmp_path.iterdir()) == ()
    pin = _approve(pg17, tmp_path, result, refs)
    marker, asset = _files(tmp_path, result)
    assert asset.read_bytes() == result.canonical_json
    assert digest(marker.read_bytes()) == pin
    times = (marker.stat().st_mtime_ns, asset.stat().st_mtime_ns)
    assert _read(tmp_path, result, pin) == result.canonical_json
    assert _approve(pg17, tmp_path, result, refs) == pin
    assert (marker.stat().st_mtime_ns, asset.stat().st_mtime_ns) == times
    different = _export(pg17, refs, opening_balance=Decimal("1001"))
    with pytest.raises(INVALID):
        _approve(pg17, tmp_path, different, refs, opening_balance=Decimal("1001"))
    with pytest.raises(INVALID):
        _read(tmp_path, result, pin, owner=OTHER)
    with pytest.raises(INVALID):
        _read(tmp_path, result, pin, rid="another-id")
    with pytest.raises(INVALID):
        _read(tmp_path, result, "0" * 64)
    # A separate report ID is explicitly a new approval, not a replacement.
    new_pin = _approve(
        pg17, tmp_path, different, refs, rid="another-id", opening_balance=Decimal("1001")
    )
    assert _read(tmp_path, different, new_pin, rid="another-id") == different.canonical_json
    assert _read(tmp_path, result, pin) == result.canonical_json


@pytest.mark.integration
def test_same_owner_id_rehashed_consistent_alternate_artifact_cannot_be_published_without_db_match(
    pg17, completed, tmp_path
):
    members, refs = completed
    actual = _export(pg17, refs)
    # Valid, self-consistent canonical artifact under alternate independent
    # opening balance; validator alone is not an authentication primitive.
    alternate = _cohort(members, opening_balance=Decimal("1001"))
    body = _outer(alternate, refs)
    validate_completed_split_exit_report(body, digest(body), owner=OWNER)
    fake = replace(actual, canonical_json=body, sha256=digest(body), cohort=alternate)
    with pytest.raises(INVALID):
        _approve(pg17, tmp_path, fake, refs)  # no change to actual DB report inputs
    assert tuple(tmp_path.iterdir()) == ()
    assert _approve(pg17, tmp_path, actual, refs)


@pytest.mark.integration
def test_approval_and_report_owner_case_exact_new_owner_separate_registry_binding(
    pg17, completed, tmp_path
):
    members, refs = completed
    original = _export(pg17, (refs[0],))
    foreign = _complete(pg17, members[0], owner=OTHER)
    different = _export(pg17, (foreign,), owner=OTHER)
    assert original.cohort == different.cohort
    assert original.sha256 != different.sha256
    pin1 = _approve(pg17, tmp_path, original, (refs[0],))
    pin2 = _approve(pg17, tmp_path, different, (foreign,), owner=OTHER)
    assert pin1 != pin2
    assert _read(tmp_path, original, pin1) == original.canonical_json
    assert _read(tmp_path, different, pin2, owner=OTHER) == different.canonical_json
    with pytest.raises(INVALID):
        _read(tmp_path, original, pin1, owner=OTHER)


@pytest.mark.integration
@pytest.mark.parametrize(
    "corrupt", ["asset", "marker", "asset-missing", "marker-missing", "hardlink"]
)
def test_corrupted_or_missing_registry_files_fail_closed_no_automatic_repair(
    pg17, completed, tmp_path, corrupt
):
    _, refs = completed
    result = _export(pg17, refs)
    pin = _approve(pg17, tmp_path, result, refs)
    marker, asset = _files(tmp_path, result)
    if corrupt == "asset":
        asset.write_bytes(b"corrupt")
    elif corrupt == "marker":
        marker.write_bytes(b"corrupt")
    elif corrupt == "asset-missing":
        asset.unlink()
    elif corrupt == "marker-missing":
        marker.unlink()
    else:
        alias = tmp_path / "second-hardlink"
        os.link(asset, alias)
        # Shared S64 atomic publication permits an ordinary extra hardlink.
        # It must verify the bytes, not mistake link count for authentication.
        assert _read(tmp_path, result, pin) == result.canonical_json
        alias.write_bytes(b"corrupt-through-alias")
    with pytest.raises(INVALID):
        _read(tmp_path, result, pin)
    if corrupt != "marker-missing":
        with pytest.raises(INVALID):
            _approve(pg17, tmp_path, result, refs)
    if corrupt == "asset":
        assert asset.read_bytes() == b"corrupt"
    if corrupt == "marker":
        assert marker.read_bytes() == b"corrupt"
    if corrupt == "asset-missing":
        assert not asset.exists()


@pytest.mark.integration
def test_fresh_process_approved_read_only_exact_bytes_without_db_or_raw_inputs(
    pg17, completed, tmp_path
):
    _, refs = completed
    result = _export(pg17, refs)
    pin = _approve(pg17, tmp_path, result, refs)
    marker, asset = _files(tmp_path, result)
    times = (marker.stat().st_mtime_ns, asset.stat().st_mtime_ns)
    child = """
import json,sys
from pathlib import Path
from autoaxe.infrastructure.synthetic_split_exit_report_registry import (
    read_approved_completed_split_exit_report,
)
root,owner,rid,report_pin,approval_pin=json.load(sys.stdin)
sys.stdout.buffer.write(read_approved_completed_split_exit_report(
    registry_root=Path(root),owner_subject_ref=owner,report_id=rid,
    report_sha256=report_pin,approval_sha256=approval_pin))
"""
    # Fresh CPython receives only the approved path and external pins, no DSN,
    # original tapes, job runner or network password.
    result_child = subprocess.run(
        [sys.executable, "-B", "-c", child],
        input=json.dumps([str(tmp_path), OWNER, RID, result.sha256, pin]).encode(),
        capture_output=True,
        timeout=30,
    )
    assert result_child.returncode == 0
    assert result_child.stdout == result.canonical_json
    assert (marker.stat().st_mtime_ns, asset.stat().st_mtime_ns) == times


@pytest.mark.integration
def test_exact_8192_aggregate_raw_tape_rows_bound_and_one_over(pg17):
    from autoaxe.domain.synthetic_split_exit_ledger import build_synthetic_split_exit_ledger

    members = []
    for i in range(8):
        m = source(3 + i * 7, actual=None)
        # Each valid request includes 1024 quote rows, even though unknown
        # decision means no quote examined or used as a hypothetical fill.
        tape = tuple(replace(m.prices[0], revision=j + 1) for j in range(1024))
        receipt = build_synthetic_split_exit_ledger(schedule=m.schedule, signals=(), prices=tape)
        members.append(replace(m, prices=tape, trusted_sha256=receipt.sha256))
    extra = source(3 + 8 * 7, (None, "101", None), actual=None)
    with psycopg.connect(pg17()) as conn:
        refs = tuple(_complete_in(conn, m) for m in members)
        one_more = _complete_in(conn, extra)
    report = _export(pg17, refs, coverage=weeks(*([True] * 9)))
    assert report.cohort == _cohort(tuple(members), coverage=weeks(*([True] * 9)))
    assert [m["status"] for m in json.loads(report.canonical_json)["cohort"]["members"]] == [
        "INDETERMINATE"
    ] * 8
    with pytest.raises(INVALID):
        _export(pg17, (*refs, one_more), coverage=weeks(*([True] * 9)))
