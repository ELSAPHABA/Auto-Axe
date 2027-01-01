"""Different daily adjustment generations and ordinary halted input cannot supply group proof."""

import secrets
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from test_equity_calendar_runtime_fixture import install_runtime_calendar_fixture
from test_workflow_browser import typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import IMAGE, OWNER, ROOT, SCOPES
from test_workflow_member_quorum_db import current_and_basis_refs, group_and_clock_ledgers
from test_workflow_mixed_clock_db import lifecycle_owner
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_ledger
from test_workflow_sequence_db import sequence_owner as sequence_owner
from testcontainers.postgres import PostgresContainer

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_samples import history_candidates
from autoaxe.domain.stock_groups import (
    METRICS,
    GroupPolicy,
    PriceSample,
    StockGroup,
    calculate_metrics,
)
from autoaxe.domain.workflow_calendar import XNYS_VERSION, in_regular_session
from autoaxe.domain.workflow_core import (
    Evaluation,
    Graph,
    GroupFrame,
    Memory,
    NodeResult,
    RunState,
    Truth,
)
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import gate, ingest, set_permission

NVDA, QLD = "XNAS:NVDA:equity", "ARCX:QLD:etf"
DAY0, DAY1 = "2026-11-24", "2026-11-25"
GEN0, GEN1 = "s295-fixture-a", "s295-fixture-b"
DAILY = StockGroup.model_validate(
    {
        "group_id": "s295-daily-adjustment",
        "version": 1,
        "name": "S295 closed daily bar continuity",
        "members": [
            {"instrument_id": NVDA, "exchange": "XNAS"},
            {"instrument_id": QLD, "exchange": "ARCX", "instrument_type": "etf"},
        ],
    }
)
A, B = "fixture:S295-A:equity", "fixture:S295-B:equity"
GROUP = StockGroup.model_validate(
    {
        "group_id": "s295-halt-condition",
        "version": 1,
        "name": "S295 halted synthetic member",
        "members": [{"instrument_id": i, "exchange": "XNYS"} for i in (B, A)],
    }
)
T = datetime(2026, 11, 27, 15, tzinfo=UTC)
BASIS = T - timedelta(seconds=1)
POLICY = GroupPolicy(
    as_of=T,
    reference_at=BASIS,
    session_id="2026-11-27",
    max_age_seconds=10,
    max_skew_seconds=5,
    partial=False,
    min_count=2,
    min_coverage="100",
    min_weight_coverage="100",
)


def ok(response):
    assert (response.status_code, response.headers["cache-control"]) == (200, "no-store"), (
        response.text
    )
    return response.json()


def save_group(owner, group, expected_version):
    path = ROOT + "/groups/" + group.group_id
    wire = group.model_dump(mode="json")
    record = {"data": wire, "checksum": group.checksum()}
    assert (
        ok(owner.put(path, json={"expected_version": expected_version, "definition": wire}))
        == record
    )
    return path, record


@pytest.fixture
def daily_owner(monkeypatch):
    monkeypatch.setenv("AUTOAXE_DISPOSABLE_DB", "true")
    monkeypatch.setenv("AUTOAXE_OWNER_SUBJECT_REF", OWNER)
    with PostgresContainer(
        IMAGE, username="fixture_admin", password=secrets.token_urlsafe(32), dbname="postgres"
    ) as pg:
        opts = dict(host=pg.get_container_host_ip(), port=pg.get_exposed_port(5432))
        assert opts["host"] in {"localhost", "127.0.0.1", "::1"} and str(opts["port"]) != "5432"
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=pg.password
        )
        passwords = provision(admin, Path(__file__).resolve().parents[1] / "alembic.ini")

        def dsn(db, role="runtime"):
            user = f"{db}_{role}"
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=user, password=passwords[user]
            )

        app, mode = dsn("autoaxe_app"), dsn("autoaxe_dry_run")
        writer, reader = dsn("autoaxe_market"), dsn("autoaxe_market", "read")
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
                evidence="disposable S295 reviewed synthetic daily bars",
                fetch=True,
                storage=True,
                trading=True,
            )
        assert_disposable(app, mode)
        for dsn_, role in ((writer, "runtime"), (reader, "read")):
            info = conninfo_to_dict(dsn_)
            assert (info["host"], info["port"], info["dbname"], info["user"]) == (
                opts["host"],
                str(opts["port"]),
                "autoaxe_market",
                f"autoaxe_market_{role}",
            )
        with lifecycle_owner(monkeypatch, app=app, dry=mode, reader=reader) as owner:
            yield owner, app, mode, writer, reader


def daily_bars(symbol, values, stamp, current_generation):
    result = history_candidates(
        symbol,
        [
            {
                "session_at": datetime(2026, 11, day, 15, tzinfo=UTC),
                "open": value,
                "high": value,
                "low": value,
                "close": value,
                "volume": "1000",
                "provider_final": True,
                "provider_final_evidence": "s295-fixture-reviewed",
                "adjustment_generation": generation,
            }
            for day, value, generation in zip(
                (24, 25), values, (GEN0, current_generation), strict=True
            )
        ],
        stamp,
    )
    assert [bar.key for bar in result] == [DAY0, DAY1]
    return result


def market_rows(reader):
    # Normal Market read role; the observation-only envelope view, never ops.outbox.
    with psycopg.connect(reader) as conn:
        return (
            conn.execute(
                "SELECT to_jsonb(r) FROM market.observations r ORDER BY "
                "series_id,source_event_key,revision"
            ).fetchall(),
            conn.execute(
                "SELECT to_jsonb(r) FROM market.source_events r ORDER BY "
                "series_id,source_event_key,revision"
            ).fetchall(),
            conn.execute(
                "SELECT to_jsonb(r) FROM market.workflow_observation_events r "
                "ORDER BY series_id,series_version"
            ).fetchall(),
            conn.execute("SELECT * FROM market.series_versions ORDER BY series_id").fetchall(),
        )


@pytest.mark.integration
def test_pinned_daily_pair_rejects_new_adjustment_generation_without_fallback(
    daily_owner, tmp_path, monkeypatch
):
    # The actual ingestion clock can be in 2027; the historical bar basis stays pinned to 2026.
    install_runtime_calendar_fixture(tmp_path, monkeypatch)
    owner, app, mode, writer, reader = daily_owner
    path, old_group = save_group(owner, DAILY, 0)
    # Keep a genuine different latest Group to reject an implicit latest fallback.
    latest = StockGroup.model_validate(
        {**old_group["data"], "version": 2, "members": [old_group["data"]["members"][1]]}
    )
    _, latest_group = save_group(owner, latest, 1)
    assert ok(owner.get(path)) == latest_group
    assert ok(owner.get(path, params={"version": 1})) == old_group

    with psycopg.connect(reader) as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    # Real stored wall times; local skew guard follows the S62/S294 fixture.
    stamp = min(now, datetime.now(UTC)) - timedelta(seconds=1)
    bars, ids = {}, {}
    with psycopg.connect(writer) as conn:
        for symbol, values in (("NVDA", ("100", "102")), ("QLD", ("50", "49"))):
            for bar in daily_bars(symbol, values, stamp, GEN0):
                permission = gate(conn, bar.series_id)["permission_version"]
                verified = replace(
                    bar, metadata={**bar.metadata, "capture_permission_version": permission}
                )
                bars[symbol, bar.key] = verified
                oid, rev, inserted = ingest(conn, verified)
                assert rev == 1 and inserted
                ids[symbol, bar.key] = oid

    def control_rows():
        return typed_roundtrip_rows(app, mode), group_and_clock_ledgers(app, mode)

    def preview():
        body = ok(
            owner.get(
                path + "/daily-market-preview",
                params={"version": 1, "baseline_session": DAY0, "current_session": DAY1},
            )
        )
        assert (
            body["mode"],
            body["execution_allowed"],
            body["price_basis"],
            body["group_id"],
            body["version"],
            body["group_checksum"],
            body["baseline_session"],
            body["current_session"],
        ) == (
            "committed_daily_group_preview",
            False,
            "provider_adjusted",
            DAILY.group_id,
            1,
            DAILY.checksum(),
            DAY0,
            DAY1,
        )
        assert body["snapshot_hash"] == canonical_sha256(
            {k: v for k, v in body.items() if k != "snapshot_hash"}
        )
        return body

    protected = control_rows()
    old_market = market_rows(reader)
    assert [len(part) for part in old_market] == [4, 4, 4, 2]
    matched = preview()
    assert (
        matched["quality"],
        matched["valid_count"],
        matched["total_count"],
        matched["excluded"],
    ) == ("historical_closed_bars", 2, 2, {})
    for member, symbol, current, baseline, delta in (
        (NVDA, "NVDA", "102", "100", "2"),
        (QLD, "QLD", "49", "50", "-2"),
    ):
        pair = matched["pairs"][member]
        assert (pair["current_close"], pair["baseline_close"], pair["return_pct"]) == (
            current,
            baseline,
            delta,
        )
        for key, day, expected_version in (("current", DAY1, 2), ("baseline", DAY0, 1)):
            source = pair[key]
            assert (
                source["observation_id"],
                source["session_date"],
                source["revision"],
                source["series_version"],
                source["adjustment_generation"],
            ) == (ids[symbol, day], day, 1, expected_version, GEN0)
    assert {
        k: matched["metrics"][k]
        for k in (
            "GROUP_COVERAGE",
            "GROUP_AVG_RETURN",
            "GROUP_WEIGHTED_RETURN",
            "GROUP_RETURN_DISPERSION",
            "GROUP_UP_DOWN_RATIO",
        )
    } == {
        "GROUP_COVERAGE": "100",
        "GROUP_AVG_RETURN": "0",
        "GROUP_WEIGHTED_RETURN": "0",
        "GROUP_RETURN_DISPERSION": "2",
        "GROUP_UP_DOWN_RATIO": "1",
    }
    assert control_rows() == protected and market_rows(reader) == old_market

    # Let the same adapter build both historical bars again so feature
    # metadata are matched. Only the current bar's adjustment generation changes.
    original = bars["NVDA", DAY1]
    _, changed = daily_bars("NVDA", ("100", "102"), stamp, GEN1)
    revised = replace(
        changed,
        metadata={
            **changed.metadata,
            "capture_permission_version": original.metadata["capture_permission_version"],
        },
    )
    assert revised == replace(
        original, metadata={**original.metadata, "adjustment_generation": GEN1}
    )
    with psycopg.connect(writer) as conn:
        revised_id, rev, inserted = ingest(conn, revised)
        assert rev == 2 and inserted and revised_id != ids["NVDA", DAY1]

    current_market = market_rows(reader)
    new_rows = []
    for old, new in zip(old_market[:3], current_market[:3], strict=True):
        assert len(new) == len(old) + 1 and all(row in new for row in old)
        [added] = [row[0] for row in new if row not in old]
        new_rows.append(added)
    observation, raw, envelope = new_rows
    assert (
        observation["observation_id"],
        raw["observation_id"],
        envelope["envelope"]["payload"]["observation_id"],
    ) == (revised_id, revised_id, revised_id)
    assert observation["series_version"] == envelope["series_version"] == 3
    assert observation["metadata"] == revised.metadata and observation["revision"] == 2
    assert dict(current_market[3]) == {"NVDA_DAILY_OHLCV": 3, "QLD_DAILY_OHLCV": 2}

    mismatch = preview()
    assert (mismatch["quality"], mismatch["valid_count"], mismatch["total_count"]) == (
        "UNKNOWN",
        1,
        2,
    )
    assert mismatch["excluded"] == {NVDA: "adjustment_generation_mismatch"}
    assert mismatch["pairs"] == {QLD: matched["pairs"][QLD]}
    assert mismatch["metrics"] == {**dict.fromkeys(METRICS), "GROUP_COVERAGE": "50"}
    assert mismatch["snapshot_hash"] != matched["snapshot_hash"]
    assert ok(owner.get(path, params={"version": 1})) == old_group
    assert ok(owner.get(path)) == latest_group
    assert control_rows() == protected and market_rows(reader) == current_market
    print("S295 daily exact original NVDA", ids["NVDA", DAY0], ids["NVDA", DAY1], revised_id)


def condition_graph():
    return Graph.model_validate(
        {
            "workflow_id": "s295-condition-only",
            "workflow_version": 1,
            "name": "S295 held numeric input is not group proof",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "group",
                    "group_condition",
                    group_id=GROUP.group_id,
                    group_version=1,
                    group_checksum=GROUP.checksum(),
                    policy_checksum=POLICY.checksum(),
                    metric="GROUP_AVG_RETURN",
                    operator="GTE",
                    threshold="4",
                    trigger="level",
                    freshness_seconds=10,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("group", "out")],
        }
    )


def sample(member, number, price):
    at = T + timedelta(seconds=number - 1)
    name = "a" if member == A else "b"
    return PriceSample(
        instrument_id=member,
        observation_id=f"s295-{name}-current-{number}",
        baseline_id=f"s295-{name}-basis",
        price=price,
        baseline="100",
        source_event_at=at,
        available_at=at,
        baseline_at=BASIS,
        baseline_available_at=BASIS,
        session_id=POLICY.session_id,
        adjustment=POLICY.adjustment,
        quality="fixture",
    )


def input_event(number, left, right):
    cut = T + timedelta(seconds=number - 1, milliseconds=250)
    assert in_regular_session(cut, XNYS_VERSION)
    for obs in (left, right):
        assert in_regular_session(obs.source_event_at, XNYS_VERSION)
        assert 0 < (cut - obs.source_event_at).total_seconds() < POLICY.max_age_seconds
        assert obs.available_at <= cut
    return Evaluation(
        event_id=f"s295-event-{number}",
        evaluation_at=cut,
        groups=(
            GroupFrame(
                group_id=GROUP.group_id,
                version=1,
                policy=POLICY.model_copy(update={"as_of": cut}),
                samples=(right, left),
            ),
        ),
    ).model_dump(mode="json")


@pytest.mark.integration
def test_pinned_ordinary_halted_high_is_audited_but_cannot_continue_true(sequence_owner):
    owner, app, mode = sequence_owner
    assert_disposable(app, mode)
    group_path, group_record = save_group(owner, GROUP, 0)
    graph = condition_graph()
    approval = graph.approval_hash()
    record = {"data": graph.model_dump(mode="json"), "approval_hash": approval}
    workflow_path = ROOT + "/workflows/" + graph.workflow_id
    assert (
        ok(owner.put(workflow_path, json={"expected_version": 0, "definition": record["data"]}))
        == record
    )
    pin = {"graph": record["data"], "children": [], "groups": [group_record["data"]]}
    digest = canonical_sha256(pin)

    a1, a2, b1 = sample(A, 1, "106"), sample(A, 2, "106"), sample(B, 1, "104")
    halted = PriceSample.model_validate({**a2.model_dump(mode="json"), "quality": "halted"})
    first, healthy, bad = input_event(1, a1, b1), input_event(2, a2, b1), input_event(2, halted, b1)
    [frame] = bad["groups"]
    assert bad == {**healthy, "groups": [{**healthy["groups"][0], "samples": frame["samples"]}]}
    assert frame["samples"] == [
        healthy["groups"][0]["samples"][0],
        {**healthy["groups"][0]["samples"][1], "quality": "halted"},
    ]
    assert canonical_sha256(healthy) != canonical_sha256(bad)
    lanes = {"s295-halted": bad, "s295-healthy": healthy}
    results, inputs, previews = {}, {}, {}

    for run_id in lanes:
        started = ok(
            owner.post(
                ROOT + "/dry-runs",
                json={
                    "run_id": run_id,
                    "workflow_id": graph.workflow_id,
                    "workflow_version": 1,
                    "approval_hash": approval,
                },
            )
        )
        assert started == RunState(run_id=run_id).model_dump(mode="json")

    def sampled():
        return sequence_ledger(app, mode), group_and_clock_ledgers(app, mode)

    for number in (1, 2):
        for run_id, later in lanes.items():
            body = first if number == 1 else later
            [bound] = body["groups"]
            samples = {s["instrument_id"]: s for s in bound["samples"]}
            blocked = number == 2 and run_id == "s295-halted"
            before_preview = sampled()
            preview = ok(
                owner.post(
                    group_path + "/aggregate",
                    json={k: v for k, v in bound.items() if k != "group_id"},
                )
            )
            assert (
                preview["group_id"],
                preview["version"],
                preview["group_checksum"],
                preview["policy_checksum"],
                preview["policy"],
            ) == (GROUP.group_id, 1, GROUP.checksum(), POLICY.checksum(), bound["policy"])
            assert (
                preview["quality"],
                preview["reason"],
                preview["valid_count"],
                preview["total_count"],
                preview["coverage"],
                preview["weight_coverage"],
            ) == (
                ("UNKNOWN", "strict_coverage", 1, 2, "50", "50")
                if blocked
                else ("fixture", None, 2, 2, "100", "100")
            )
            assert preview["excluded"] == ({A: "halted"} if blocked else {})
            eligible = (B,) if blocked else (A, B)
            proof = {m: [samples[m]["observation_id"], samples[m]["baseline_id"]] for m in eligible}
            assert preview["input_refs"] == proof
            assert preview["returns"] == ({B: "4"} if blocked else {A: "6", B: "4"})
            assert preview["metrics"]["GROUP_AVG_RETURN"] == (None if blocked else "5")
            assert preview["metrics"]["GROUP_RETURN_DISPERSION"] == (None if blocked else "1")
            assert sampled() == before_preview

            path = ROOT + "/dry-runs/" + run_id
            actual = ok(owner.post(path + "/evaluate", json=body))
            truth = Truth.UNKNOWN if blocked else Truth.TRUE
            refs = () if blocked else tuple(ref for m in eligible for ref in proof[m])
            expected = {
                "group": NodeResult(
                    raw=truth,
                    effective=truth,
                    reason="invalid_input" if blocked else "evaluated",
                    value=None if blocked else "5",
                    input_refs=refs,
                ),
                "out": NodeResult(
                    raw=truth, effective=truth, reason="condition_result", input_refs=refs
                ),
            }
            assert actual["nodes"] == {k: n.model_dump(mode="json") for k, n in expected.items()}
            state = actual["state"]
            assert (
                state["run_id"],
                state["evaluation_seq"],
                state["evaluation_at"],
                state["reset_epoch"],
                state["stopped"],
            ) == (run_id, number, body["evaluation_at"], 0, False)
            assert actual["source_quality_ok"] is (not blocked)
            assert actual["new_intents"] == actual["refresh_requests"] == []
            assert not any(
                state.get(k) for k in ("emitted", "action_activations", "pending", "children")
            )
            assert state["watermarks"] == {
                canonical_sha256(["group", GROUP.group_id, 1, m]): [
                    s["source_event_at"],
                    s["observation_id"],
                ]
                for m, s in samples.items()
            }
            expected_memory = (
                Memory()
                if blocked
                else Memory(
                    last_ref=canonical_sha256(refs),
                    last_raw=Truth.TRUE,
                    last_value="5",
                    baseline="5",
                    extreme="5",
                    baseline_refs=refs[1::2],
                )
            )
            assert state["memory"] == {"group": expected_memory.model_dump(mode="json")}
            results[run_id, number] = actual
            inputs[run_id, number] = body
            previews[run_id, number] = preview
        if number == 1:
            original = sampled()

    final, extra = sampled()
    assert (
        final[:3]
        == original[0][:3]
        == (
            [(graph.workflow_id, OWNER, 1)],
            [(graph.workflow_id, 1, approval, record["data"])],
            [(r, OWNER, graph.workflow_id, 1, "imported", pin, digest) for r in lanes],
        )
    )
    assert final[3] == [
        (r, OWNER, graph.workflow_id, 1, digest, pin, results[r, 2]["state"], 2, False)
        for r in lanes
    ]
    assert final[4] == [
        (
            r,
            inputs[r, n]["event_id"],
            n,
            canonical_sha256(inputs[r, n]),
            inputs[r, n],
            results[r, n],
        )
        for r in lanes
        for n in (1, 2)
    ]
    assert [row for row in final[4] if row[2] == 1] == original[0][4]
    assert final[5] == sorted(
        {
            ref
            for (r, _), body in inputs.items()
            for ref in current_and_basis_refs(r, body["groups"][0]["samples"])
        }
    )
    assert len(final[5]) == 10 and len(original[0][5]) == 8
    assert all(row in final[5] for row in original[0][5])
    assert final[6] == (0, 0, 0, 0, 0)
    assert (
        extra[:4]
        == original[1][:4]
        == (
            [(GROUP.group_id, OWNER, 1, None)],
            [(GROUP.group_id, 1, GROUP.checksum(), group_record["data"])],
            [(graph.workflow_id, 1, GROUP.group_id, 1)],
            (0, 0),
        )
    )
    assert len(extra[4]) == 4 and [row for row in extra[4] if row[2] == 1] == original[1][4]
    assert all(row[3] is not None for row in extra[4]) and extra[5] == (0, 0, 0)
    assert previews["s295-halted", 2]["returns"][B] == "4"

    for run_id in lanes:
        path = ROOT + "/dry-runs/" + run_id
        history = owner.get(path + "/evaluations")
        assert ok(history) == {"data": [results[run_id, n] for n in (1, 2)], "next_cursor": None}
        detail = owner.get(path + "/detail")
        view = ok(detail)
        assert (view["definition"], view["latest"], view["committed_enrolled"]) == (
            record,
            results[run_id, 2],
            False,
        )
        for number in (1, 2):
            assert (
                ok(owner.post(path + "/evaluate", json=inputs[run_id, number]))
                == results[run_id, number]
            )
        assert owner.get(path + "/evaluations").content == history.content
        assert owner.get(path + "/detail").content == detail.content
    assert sampled() == (final, extra)
    print("S295 ordinary Group exact pin", GROUP.checksum(), POLICY.checksum(), approval, digest)


def test_population_dispersion_and_zero_down_ratio_are_not_weighted():
    metrics = calculate_metrics(
        {A: Decimal("4"), B: Decimal("0")},
        {A: Decimal("1"), B: Decimal("3")},
        "0",
        "0",
        "GTE",
    )
    assert metrics["GROUP_AVG_RETURN"] == "2" and metrics["GROUP_WEIGHTED_RETURN"] == "1"
    assert metrics["GROUP_RETURN_DISPERSION"] == "2"
    assert metrics["GROUP_UP_COUNT"] == "1" and metrics["GROUP_DOWN_COUNT"] == "0"
    assert metrics["GROUP_UP_DOWN_RATIO"] is None
