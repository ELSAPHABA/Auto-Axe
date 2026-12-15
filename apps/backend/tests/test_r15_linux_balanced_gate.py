"""Offline ABBA evidence checks; no formal workloads or Docker."""

import copy
from types import SimpleNamespace

import pytest
import r15_linux_pool_benchmark as bench


def arm(mode, *, p95=100, rest_n=240, seconds=60):
    return {
        "mode": "official",
        "arm": mode,
        "passed": True,
        "target_seconds": 60,
        "workload_seconds": seconds,
        "rest_per_second": rest_n * 2 / seconds,
        "timings": {
            f"http.{lane}": {"n": rest_n, "p95_ms": p95} for lane in ("snapshot", "history")
        },
        "commits": dict.fromkeys(bench.SERIES, 24),
        "heads": dict.fromkeys(bench.SERIES, 444),
        "rollbacks": 15,
        "invalidations": 576,
        "heartbeats": [3] * 8,
        "returned_permits": 8,
        "runtime_sessions_after_close": 0,
        "official_lifespan_closed": True,
        "strict_shutdown": {
            "schema_version": 1,
            "strict": True,
            "wait_status": "completed",
            "serve_task_completed": True,
            "force_exit": False,
            "connections": 0,
            "tasks": 0,
            "asyncio_active": [0],
            "clean_shutdown": True,
        },
        "role_transaction_revocation_checks": True,
        "direct_physical_attempts": {"identity": 700, "market_read": 700, "writer": 72}
        if mode == "direct"
        else {"writer": 72},
        "official_workload_stats_including_startup": {}
        if mode == "direct"
        else {
            role: {"pool_min": 1, "pool_max": 4, "connections_num": 4}
            for role in ("identity", "market_read")
        },
        "connect_revoke_only": {
            role: {
                "fresh_connect_denied": True,
                "retained_sql_works": True,
                "rest_statuses": {"snapshot": 503, "market/VIX": 503},
                "sse_terminal_resync_eof": True,
                "recovered_snapshot": 200,
            }
            for role in ("identity", "market_read")
        },
    }


def arms():
    return [arm(mode) for mode in ("direct", "pooled", "pooled", "direct")]


@pytest.mark.parametrize("defect", ["p95", "work"])
def test_balanced_host_nonzero_for_failed_comparison(monkeypatch, defect):
    results = arms()
    if defect == "p95":
        results[1]["timings"]["http.snapshot"]["p95_ms"] = 156
    else:
        results[3] = arm("direct", rest_n=233)
    docker_calls = []
    emitted = []

    def docker(*args, **kwargs):
        docker_calls.append(args)
        return SimpleNamespace(stdout="true" if args[:2] == ("network", "inspect") else "")

    monkeypatch.setattr(bench, "docker", docker)
    monkeypatch.setattr(bench, "verified_wheel", lambda: {})
    monkeypatch.setattr(bench.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(bench, "run_balanced_worker", lambda *_a, index, **_kw: results[index - 1])
    monkeypatch.setattr(bench, "emit", lambda label, value: emitted.append((label, value)))
    with pytest.raises(RuntimeError, match="balanced comparison"):
        bench.host(official=True, balanced=True)
    assert docker_calls[-1][:2] == ("network", "rm")
    assert [r["index"] for label, r in emitted if label == "R15_POOL_ARM_EXIT"] == [1, 2, 3, 4]
    result = next(value for label, value in emitted if label == "R15_POOL_BALANCED_COMPARISON")
    assert result["status"] == "NOT_MET" and result["acceptance_verified"] is False


def test_both_pairs_and_exact_boundary_pass_only_for_review():
    data = arms()
    for pooled in data[1:3]:
        pooled["timings"]["http.snapshot"]["p95_ms"] = 110
        pooled["official_workload_stats_including_startup"]["identity"]["connections_num"] = 140
        pooled["official_workload_stats_including_startup"]["market_read"]["connections_num"] = 140
    report = bench.compare_balanced_arms(data)
    assert report["status"] == "REVIEW_REQUIRED" and not report["issues"]
    assert all(pair["passed"] for pair in report["pairs"])
    assert report["acceptance_verified"] is report["absolute_utc_verified"] is False


@pytest.mark.parametrize(
    "mutation",
    [
        "short",
        "wrong_order",
        "profile",
        "rollback",
        "sse",
        "cleanup",
        "authority",
        "nan",
        "bool_count",
        "p95",
        "throughput",
        "churn",
        "missing_role",
        "bad_return",
        "shutdown_timeout",
    ],
)
def test_false_pass_cases(mutation):
    data = arms()
    row = data[2]
    if mutation == "short":
        data.pop()
    elif mutation == "wrong_order":
        data[0], data[1] = data[1], data[0]
    elif mutation == "profile":
        row["mode"] = "balanced-profile"
    elif mutation == "rollback":
        row["rollbacks"] = 14
    elif mutation == "sse":
        row["invalidations"] = 575
    elif mutation == "cleanup":
        row["runtime_sessions_after_close"] = 1
    elif mutation == "authority":
        row["connect_revoke_only"]["identity"]["recovered_snapshot"] = 503
    elif mutation == "nan":
        row["timings"]["http.history"]["p95_ms"] = float("nan")
    elif mutation == "bool_count":
        row["returned_permits"] = True
    elif mutation == "p95":
        row["timings"]["http.history"]["p95_ms"] = 110.001
    elif mutation == "throughput":
        row["workload_seconds"] = 67
        row["rest_per_second"] = 480 / 67
    elif mutation == "churn":
        row["official_workload_stats_including_startup"]["identity"]["connections_num"] = 277
    elif mutation == "missing_role":
        del row["official_workload_stats_including_startup"]["identity"]
    elif mutation == "bad_return":
        row["official_workload_stats_including_startup"]["identity"]["returns_bad"] = 1
    elif mutation == "shutdown_timeout":
        row["strict_shutdown"]["wait_status"] = "cancelled"
    original = copy.deepcopy(data)
    report = bench.compare_balanced_arms(data)
    assert report["status"] == "NOT_MET" and report["issues"]
    assert report["acceptance_verified"] is False
    assert data == original or mutation == "nan"
