"""Two automatic condition-hit generations share one real disposable Market job."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from threading import Barrier, Event
from time import monotonic_ns

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from test_workflow_browser import typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import IMAGE, ISSUER, ORIGIN, OWNER, ROOT, SCOPES
from test_workflow_retirement_release_browser import assert_disposable
from testcontainers.postgres import PostgresContainer

from autoaxe.application.market_worker import record_health, run_one
from autoaxe.application.polling import CADENCE, schedule_due
from autoaxe.domain import workflow_calendar, workflow_committed_clock
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.market import Candidate
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.api import create_app
from autoaxe.entrypoints.workflow_market_ingress_cli import run_once
from autoaxe.infrastructure import collection_provenance, workflow_ingress_evaluation
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import ingest, set_permission
from autoaxe.infrastructure.sessions import create_session

SIGNAL, TARGET = "UST_10Y", "UST_5Y"
MARKET_OWNER, SCOPE = "poll:yfinance", "yahoo-treasury"
RUNS = ("s294-a", "s294-b")
WORKFLOW = "s294-shared-target"
# Same unmodified graph deadline exercised by the S39/S62 Ingress fixture.
DEADLINE = 300
PARENT, FOLLOWUP = 3, 4
MANAGED = (
    "market_ingress_runs",
    "market_ingress_series",
    "market_ingress_refs",
    "market_ingress_evaluations",
    "market_ingress_refresh",
    "market_ingress_refresh_hits",
    "market_ingress_refresh_outcomes",
)
MARKET = ("series_versions", "source_events", "workflow_collection_results")
OPS = ("jobs", "poll_slots", "workflow_refresh_admissions")


@pytest.fixture
def ingress_owner(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    monkeypatch.setenv("AUTOAXE_PUBLIC_ORIGIN", ORIGIN)

    # S62's all-day disposable calendar keeps real PostgreSQL/source clocks,
    # health/watermarks, receipt ages, generation deadline and poll cadence.
    def fixture_session(day, _version):
        start = datetime.combine(day, time.min, tzinfo=workflow_calendar.NY)
        return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)

    monkeypatch.setattr(workflow_calendar, "bounds", fixture_session)
    monkeypatch.setattr(workflow_committed_clock, "bounds", fixture_session)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        assert opts["host"] in {"localhost", "127.0.0.1", "::1"}
        assert str(opts["port"]) != "5432"
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = f"{db}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, mode = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
        assert_disposable(app, mode)
        for dsn_, role in ((writer, "runtime"), (reader, "read")):
            info = conninfo_to_dict(dsn_)
            assert (info["host"], info["port"], info["dbname"], info["user"]) == (
                opts["host"],
                str(opts["port"]),
                "autoaxe_market",
                f"autoaxe_market_{role}",
            )
        monkeypatch.setenv("AUTOAXE_APP_RUNTIME_DSN", app)
        monkeypatch.setenv("AUTOAXE_DRY_RUN_RUNTIME_DSN", mode)
        monkeypatch.setenv("AUTOAXE_MARKET_READ_DSN", reader)
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'strategy_editor',%s::jsonb)",
                (OWNER, SCOPES.replace("]", ',"indicators:read"]')),
            )
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            set_permission(
                conn,
                "yfinance",
                approved=True,
                evidence="disposable S294 shared refresh",
                fetch=True,
                storage=True,
                trading=True,
            )
        with psycopg.connect(app) as conn:
            sid, csrf = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
        with TestClient(create_app(), base_url=ORIGIN) as owner:
            owner.cookies.set("__Host-autoaxe-sid", sid)
            owner.cookies.set("__Host-autoaxe-csrf", csrf)
            owner.headers.update({"Origin": ORIGIN, "X-CSRF-Token": csrf})
            yield owner, app, mode, writer, reader


def definition(version, threshold):
    return Graph.model_validate(
        {
            "workflow_id": WORKFLOW,
            "workflow_version": version,
            "name": "S294 shared refresh with exact pins",
            "reset_policy": {"calendar_version": workflow_calendar.XNYS_VERSION},
            "risk": {"refresh_timeout_seconds": DEADLINE},
            "nodes": [
                node("hit", "indicator", series_id=SIGNAL, unit="percent", threshold="4"),
                node("target", "indicator", series_id=TARGET, unit="percent", threshold=threshold),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("hit", "both"), edge("target", "both"), edge("both", "out")],
        }
    )


def rows(dsn, schema, tables):
    with psycopg.connect(dsn) as conn:
        return {
            table: [
                row[0]
                for row in conn.execute(
                    sql.SQL("SELECT to_jsonb(r) FROM {} AS r ORDER BY to_jsonb(r)").format(
                        sql.Identifier(schema, table)
                    )
                )
            ]
            for table in tables
        }


def entries(ledger, table, run_id):
    return [row for row in ledger[table] if row["run_id"] == run_id]


def histories(ledger, run_id):
    return sorted(
        entries(ledger, "market_ingress_evaluations", run_id), key=lambda row: row["ordinal"]
    )


def ok(response):
    assert (response.status_code, response.headers["cache-control"]) == (200, "no-store"), (
        response.text
    )
    return response.json()


def request_key(gen):
    return canonical_sha256(["mixed-refresh-admission-v1", gen["generation"], TARGET])


@pytest.mark.integration
@pytest.mark.parametrize("stop_a", (False, True), ids=("both-apply", "stop-one"))
def test_managed_shared_refresh_coalesces_and_keeps_run_local_barriers(ingress_owner, stop_a):
    owner, app, mode, writer, reader = ingress_owner
    a, b = RUNS

    def poll(run_id, **kwargs):
        return run_once(app, mode, reader, OWNER, run_id, **kwargs)

    def evaluate(run_id):
        return poll(run_id, evaluate=True, refresh_scope=SCOPE, dispatch_dsn=writer)

    def history(run_id, ordinal=None):
        prefix = ROOT + f"/dry-runs/{run_id}/ingress-history"
        return ok(owner.get(prefix if ordinal is None else prefix + f"/{ordinal}"))

    def managed():
        return rows(mode, "workflow", MANAGED)

    def market():
        return rows(writer, "ops", OPS) | rows(reader, "market", MARKET)

    def candidate(sid, key, value):
        # Same S62 host/container skew bound; no timestamps are rewritten.
        with psycopg.connect(reader) as conn:
            market_now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        at = min(market_now, datetime.now(UTC)) - timedelta(seconds=1)
        return Candidate(sid, key, value, at, at, at)

    def seed(sid, key, value):
        original = candidate(sid, key, value)
        with psycopg.connect(writer) as conn:
            oid, rev, inserted = ingest(conn, original)
            assert rev == 1 and inserted
            record_health(conn, sid, "healthy", "s294-disposable")
        return oid

    graphs = {a: definition(1, "3"), b: definition(2, "3.4")}
    pins = {}
    for run_id, graph in graphs.items():
        wire = graph.model_dump(mode="json")
        pins[run_id] = {"graph": wire, "children": [], "groups": []}
        approved = graph.approval_hash()
        assert ok(
            owner.put(
                ROOT + "/workflows/" + WORKFLOW,
                json={"expected_version": graph.workflow_version - 1, "definition": wire},
            )
        ) == {"data": wire, "approval_hash": approved}
        start = ok(
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": run_id,
                    "workflow_id": WORKFLOW,
                    "workflow_version": graph.workflow_version,
                    "approval_hash": approved,
                },
            )
        )
        assert (start["run_id"], start["evaluation_seq"], start["stopped"]) == (run_id, 0, False)
        assert poll(run_id, enroll=True, refresh_scope=SCOPE) == "active"

    app_seed, ordinary_seed = typed_roundtrip_rows(app, mode)
    for reservation in app_seed["run_imports"]:
        run_id = reservation["run_id"]
        assert (reservation["owner_ref"], reservation["status"]) == (OWNER, "imported")
        assert reservation["payload"] == pins[run_id]
        assert reservation["payload_hash"] == canonical_sha256(pins[run_id])
    assert len(app_seed["run_imports"]) == 2
    assert {r["run_id"]: (r["definition"], r["payload_hash"]) for r in ordinary_seed["runs"]} == {
        rid: (pin, canonical_sha256(pin)) for rid, pin in pins.items()
    }

    # Receive one original at a time; do not depend on timing of merged baseline receipts.
    seed(SIGNAL, "s294-base-signal", "3.8")
    for run_id in RUNS:
        assert poll(run_id) == "received"
        # Existing Ingress readiness witness; no timer/reset frame is produced.
        assert poll(run_id, clock=True) == "idle"
        assert evaluate(run_id) == "evaluated"
    old_target = seed(TARGET, "s294-base-target", "2.8")
    for run_id in RUNS:
        assert poll(run_id) == "received"
        assert evaluate(run_id) == "evaluated"
    base = managed()
    assert not base["market_ingress_refresh"]
    for run_id in RUNS:
        prior = histories(base, run_id)
        assert [r["ordinal"] for r in prior] == [1, 2]
        assert prior[-1]["projection"]["source_quality_ok"]
        assert prior[-1]["projection"]["nodes"]["out"]["effective"] == "FALSE"
    high = seed(SIGNAL, "s294-trigger", "4.2")
    for run_id in RUNS:
        assert poll(run_id) == "received"
        assert evaluate(run_id) == "evaluated"

    pending = managed()
    generations = {}
    past = {}
    for run_id in RUNS:
        prior = histories(pending, run_id)
        assert [r["ordinal"] for r in prior] == list(range(1, FOLLOWUP))
        assert prior[:-1] == histories(base, run_id)
        last = prior[-1]
        [gen] = entries(pending, "market_ingress_refresh", run_id)
        generations[run_id] = gen
        hit = canonical_sha256(["ingress-refresh-hit-v1", run_id, 0, ["hit"], [high]])
        assert gen["targets"] == [TARGET] and gen["parent_ordinal"] == PARENT and gen["epoch"] == 0
        assert gen["trigger_keys"] == [hit]
        assert gen["frame_hash"] == last["frame_hash"] == canonical_sha256(last["frame"])
        assert gen["generation"] == canonical_sha256(
            ["ingress-refresh-v1", run_id, 0, gen["frame_hash"], [hit], [TARGET]]
        )
        assert datetime.fromisoformat(gen["deadline_at"]) - datetime.fromisoformat(
            gen["created_at"]
        ) == timedelta(seconds=DEADLINE)
        assert last["frame"]["approval_hash"] == graphs[run_id].approval_hash()
        assert last["frame"]["points"][SIGNAL]["observation_id"] == high
        assert last["frame"]["points"][TARGET]["observation_id"] == old_target
        assert last["projection"]["nodes"]["hit"]["effective"] == "TRUE"
        assert last["projection"]["nodes"]["out"]["effective"] == "FALSE"
        past[run_id] = [history(run_id, ordinal) for ordinal in range(1, FOLLOWUP)]
    assert len({g["generation"] for g in generations.values()}) == 2
    assert not pending["market_ingress_refresh_outcomes"]
    assert market()["jobs"] == []

    admission_overlap_ns = None
    if stop_a:
        # Deliberately choose A as the actual first scheduler for the Stop case.
        assert evaluate(a) == evaluate(b) == "waiting_refresh"
    else:
        simultaneous = Barrier(2)

        def request(run_id):
            simultaneous.wait(timeout=5)
            started = monotonic_ns()
            status = evaluate(run_id)
            return started, monotonic_ns(), status

        with ThreadPoolExecutor(max_workers=2) as callers:
            requests = [callers.submit(request, run_id) for run_id in RUNS]
            intervals = [f.result(timeout=15) for f in requests]
        assert [status for _, _, status in intervals] == ["waiting_refresh", "waiting_refresh"]
        admission_overlap_ns = min(end for _, end, _ in intervals) - max(
            start for start, _, _ in intervals
        )
        assert admission_overlap_ns > 0
    waiting = market()
    [job] = waiting["jobs"]
    [slot] = waiting["poll_slots"]
    assert (job["owner_ref"], job["kind"], job["status"], job["input_ref"]["series_id"]) == (
        MARKET_OWNER,
        "collect",
        "queued",
        TARGET,
    )
    assert slot["series_id"] == TARGET
    receipts = {
        r["request_hash"]: r["receipt"]["decision"] for r in waiting["workflow_refresh_admissions"]
    }
    assert len(waiting["workflow_refresh_admissions"]) == 2
    assert set(receipts) == {request_key(g) for g in generations.values()}
    assert sorted(receipts.values()) == ["coalesced", "scheduled"]
    if stop_a:
        assert receipts[request_key(generations[a])] == "scheduled"
    assert {
        (r["receipt"]["job_id"], r["receipt"]["series_id"], r["receipt"]["source_id"])
        for r in waiting["workflow_refresh_admissions"]
    } == {(job["id"], TARGET, "yfinance")}
    assert not waiting["workflow_collection_results"]
    assert managed() == pending

    entered, release = Event(), Event()
    calls = []

    def collector(sid):
        calls.append(sid)
        result = candidate(sid, "s294-shared-original", "3.3")
        entered.set()
        assert release.wait(15), "disposable synthetic collector was not released"
        return [result]

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_one, writer, collector, owner=MARKET_OWNER, series=[TARGET])
        try:
            assert entered.wait(10), "disposable poll job did not claim"
            in_flight = market()
            [running] = in_flight["jobs"]
            assert (running["id"], running["status"]) == (job["id"], "running")
            assert in_flight["series_versions"] == waiting["series_versions"]
            assert in_flight["source_events"] == waiting["source_events"]
            assert not in_flight["workflow_collection_results"]
            assert evaluate(a) == evaluate(b) == "waiting_refresh"
            assert managed() == pending and market() == in_flight

            still_active = (b,) if stop_a else RUNS
            if stop_a:
                before_stop = typed_roundtrip_rows(app, mode)[1]
                stopped = ok(owner.post(ROOT + f"/dry-runs/{a}/stop"))
                assert (stopped["run_id"], stopped["stopped"], stopped["stop_reason"]) == (
                    a,
                    True,
                    "operator",
                )
                assert evaluate(a) == "stopped" and evaluate(b) == "waiting_refresh"
                after_stop = typed_roundtrip_rows(app, mode)[1]
                assert [r for r in before_stop["runs"] if r["run_id"] == b] == [
                    r for r in after_stop["runs"] if r["run_id"] == b
                ]
                [audit] = after_stop["stop_audit"]
                assert (audit["run_id"], audit["reason"]) == (a, "operator")
                assert market() == in_flight
            before_release = managed()
            assert (
                before_release["market_ingress_evaluations"]
                == pending["market_ingress_evaluations"]
            )
            assert before_release["market_ingress_refs"] == pending["market_ingress_refs"]
        finally:
            release.set()
        assert future.result(timeout=15) == "succeeded"

    committed = market()
    [terminal] = committed["jobs"]
    assert (terminal["id"], terminal["status"], calls) == (job["id"], "succeeded", [TARGET])
    assert committed["poll_slots"] == [slot]
    assert committed["workflow_refresh_admissions"] == waiting["workflow_refresh_admissions"]
    assert len(committed["source_events"]) == len(waiting["source_events"]) + 1
    with psycopg.connect(reader) as conn:
        assert (proof := collection_provenance.read(conn, job["id"])) is not None
    [original] = proof.originals
    assert (proof.job_id, proof.series_id, proof.source_id, proof.owner_ref) == (
        job["id"],
        TARGET,
        "yfinance",
        MARKET_OWNER,
    )
    assert (proof.attempt, proof.candidate_count, proof.before_version, proof.after_version) == (
        1,
        1,
        1,
        2,
    )
    assert original.series_version == 2 and original.observation_id != old_target
    # Terminal job cannot explain suppression by an active-job guard.
    assert CADENCE[TARGET] == 900
    with psycopg.connect(writer) as conn:
        cutoff = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        assert cutoff < datetime.fromisoformat(slot["last_enqueued_at"]) + timedelta(
            seconds=CADENCE[TARGET]
        )
        assert schedule_due(conn, [TARGET], cutoff) == []
    assert market() == committed
    assert managed() == before_release

    for run_id in still_active:
        assert evaluate(run_id) == "waiting_ingress"
    assert managed() == before_release
    after_a = None
    for run_id in still_active:
        assert poll(run_id) == "received"
        assert evaluate(run_id) == "evaluated"
        if run_id == a:
            after_a = managed()
            assert histories(after_a, b) == histories(pending, b)
    final = managed()
    assert final["market_ingress_refresh"] == pending["market_ingress_refresh"]
    assert final["market_ingress_refresh_hits"] == pending["market_ingress_refresh_hits"]
    for run_id in RUNS:
        [outcome] = entries(final, "market_ingress_refresh_outcomes", run_id)
        gen = generations[run_id]
        assert outcome["generation"] == gen["generation"]
        saved = histories(final, run_id)
        assert saved[:PARENT] == histories(pending, run_id)
        refs = entries(final, "market_ingress_refs", run_id)
        old_refs = entries(pending, "market_ingress_refs", run_id)
        if run_id not in still_active:
            assert len(saved) == PARENT and refs == old_refs
            assert (outcome["status"], outcome["reason"], outcome["ordinal"]) == (
                "canceled",
                "operator_stop",
                None,
            )
            assert histories(final, run_id) == histories(before_release, run_id)
            assert evaluate(run_id) == poll(run_id) == "stopped"
            continue

        assert [r["ordinal"] for r in saved] == list(range(1, FOLLOWUP + 1))
        assert (outcome["status"], outcome["reason"], outcome["ordinal"]) == (
            "applied",
            "one_followup_evaluation",
            FOLLOWUP,
        )
        [new_ref] = [r for r in refs if r not in old_refs]
        assert len(refs) == len(old_refs) + 1 and all(r in refs for r in old_refs)
        assert (
            new_ref["series_id"],
            new_ref["series_version"],
            new_ref["observation_id"],
            new_ref["event_id"],
            new_ref["envelope_hash"],
            new_ref["status"],
        ) == (
            TARGET,
            2,
            original.observation_id,
            original.event_id,
            original.envelope_hash,
            "ready",
        )
        tail = saved[-1]
        frame = tail["frame"]
        assert tail["frame_hash"] == canonical_sha256(frame)
        assert frame["refresh_generation"] == gen["generation"]
        assert frame["approval_hash"] == graphs[run_id].approval_hash()
        assert (
            not {"refresh_rejected", "pending_refresh", "deferred_refresh", "kind"} & frame.keys()
        )
        assert frame["points"][TARGET]["observation_id"] == original.observation_id
        assert frame["points"][SIGNAL]["observation_id"] == high
        assert frame["points"][SIGNAL]["advanced_hashes"] == []
        target = frame["points"][TARGET]
        assert target["advanced_hashes"] == [target["receipt_hash"]]
        with psycopg.connect(mode) as conn:
            assert target["receipt_hash"] == workflow_ingress_evaluation.receipt_hash(
                workflow_ingress_evaluation.receipt(conn, run_id, TARGET, 2)
            )
        assert (
            proof.finished_at
            <= datetime.fromisoformat(new_ref["received_at"])
            <= datetime.fromisoformat(tail["as_of"])
            < datetime.fromisoformat(gen["deadline_at"])
        )
        effective = "TRUE" if run_id == a else "FALSE"
        assert tail["projection"]["nodes"]["out"]["effective"] == effective
        assert (
            tail["projection"]["source_quality_ok"] and not tail["projection"]["execution_allowed"]
        )
        assert tail["projection"]["nodes"]["out"]["input_refs"] == [high, original.observation_id]
        if run_id == a:
            assert after_a is not None and saved == histories(after_a, a)

    ordinary_final = typed_roundtrip_rows(app, mode)
    assert ordinary_final[0] == app_seed
    ordinary = ordinary_final[1]
    for table in ordinary:
        if table not in {"runs", "stop_audit"}:
            assert ordinary[table] == ordinary_seed[table] == []
    if stop_a:
        assert len(ordinary["stop_audit"]) == 1
    else:
        assert ordinary == ordinary_seed
    assert not ordinary["intents"] and all(r["evaluation_seq"] == 0 for r in ordinary["runs"])

    for run_id in RUNS:
        saved = histories(final, run_id)
        page = history(run_id)
        assert (page["run_id"], page["workflow_version"], page["approval_hash"]) == (
            run_id,
            graphs[run_id].workflow_version,
            graphs[run_id].approval_hash(),
        )
        assert [r["ordinal"] for r in page["data"]] == list(range(len(saved), 0, -1))
        assert page["next_cursor"] is None
        assert [history(run_id, ordinal) for ordinal in range(1, FOLLOWUP)] == past[run_id]
        for row in saved:
            original_reply = history(run_id, row["ordinal"])
            assert original_reply["frame_hash"] == row["frame_hash"]
            assert original_reply["nodes"] == row["projection"]["nodes"]
            assert history(run_id, row["ordinal"]) == original_reply
        assert evaluate(run_id) == ("stopped" if run_id not in still_active else "idle")
    assert managed() == final and market() == committed
    assert typed_roundtrip_rows(app, mode) == ordinary_final

    if not stop_a:
        # A genuinely different B hit inside the same cooldown uses committed
        # cadence, not one more poll job or a manufactured fresh observation.
        for key, value in (("s294-new-low", "3.7"), ("s294-new-high", "4.3")):
            seed(SIGNAL, key, value)
            assert poll(b) == "received" and evaluate(b) == "evaluated"
        ready = managed()
        gens = entries(ready, "market_ingress_refresh", b)
        assert len(gens) == 2 and generations[b] in gens
        [cadence_gen] = [g for g in gens if g != generations[b]]
        assert cadence_gen["targets"] == [TARGET] and cadence_gen["parent_ordinal"] == FOLLOWUP + 2
        assert evaluate(b) == "evaluated"
        cadence = market()
        assert cadence["jobs"] == committed["jobs"] and cadence["poll_slots"] == [slot]
        assert cadence["workflow_collection_results"] == committed["workflow_collection_results"]
        [cadence_admit] = [
            r
            for r in cadence["workflow_refresh_admissions"]
            if r["request_hash"] == request_key(cadence_gen)
        ]
        assert (cadence_admit["receipt"]["decision"], cadence_admit["receipt"]["job_id"]) == (
            "cadence",
            None,
        )
        assert len(cadence["workflow_refresh_admissions"]) == 3
        assert [r for r in cadence["source_events"] if r["series_id"] == TARGET] == [
            r for r in committed["source_events"] if r["series_id"] == TARGET
        ]
        now = managed()
        assert histories(now, a) == histories(final, a)
        assert histories(now, b)[:FOLLOWUP] == histories(final, b)
        [cadence_out] = [
            r
            for r in entries(now, "market_ingress_refresh_outcomes", b)
            if r["generation"] == cadence_gen["generation"]
        ]
        assert (cadence_out["status"], cadence_out["ordinal"]) == ("applied", FOLLOWUP + 3)
        frame = histories(now, b)[-1]["frame"]
        assert frame["refresh_generation"] == cadence_gen["generation"]
        assert frame["points"][TARGET]["observation_id"] == original.observation_id
        assert all(not p["advanced_hashes"] for p in frame["points"].values())
        assert history(b, FOLLOWUP)["frame_hash"] == histories(final, b)[-1]["frame_hash"]
        assert evaluate(b) == "idle" and managed() == now and market() == cadence
        assert typed_roundtrip_rows(app, mode) == ordinary_final

    print(
        "S294 R1 durable",
        "stop-one" if stop_a else "both-apply+cadence",
        "job",
        job["id"],
        "producer_original",
        original.observation_id,
        "runs",
        [(r, generations[r]["generation"], len(histories(final, r))) for r in RUNS],
        "slot",
        slot["last_enqueued_at"],
        "dispatch",
        [(r, receipts[request_key(generations[r])]) for r in RUNS],
        "caller_overlap_ns",
        admission_overlap_ns,
    )
