"""Fixed-work profile acceptance and instrumentation unit contracts."""

import json

import pytest
from r15_linux_pool_benchmark import summarize, verify_balanced_clock_output
from r15_linux_pool_profile import ResourceProfile, StageProfile, verify_equal_work


def result():
    series = ("VIX", "UST_10Y", "UST_3M_PAR_YIELD")
    return {
        "passed": True,
        "arm": "pooled",
        "mode": "balanced-profile",
        "timings": {name: {"n": 240} for name in ("http.snapshot", "http.history")},
        "commits": dict.fromkeys(series, 24),
        "heads": dict.fromkeys(series, 444),
        "rollbacks": 15,
        "invalidations": 576,
        "returned_permits": 8,
        "runtime_sessions_after_close": 0,
        "resources": {"sample_count": 60},
        "stage_profile": {
            "errors": [],
            "samples": {
                f"handler.{lane}.wall": {"n": count, "omitted_after_cap": 0}
                for lane, count in (("snapshot", 240), ("history", 240), ("writer", 72))
            },
        },
        "official_workload_stats_including_startup": {"identity": {}, "market_read": {}},
    }


def test_fixed_work_gate():
    verify_equal_work(result())
    bad = result()
    bad["timings"]["http.history"]["n"] = 233
    with pytest.raises(AssertionError):
        verify_equal_work(bad)


@pytest.mark.parametrize(
    "key,value",
    [
        ("invalidations", 575),
        ("returned_permits", 7),
        ("rollbacks", 14),
        ("resources", {"sample_count": 2}),
    ],
)
def test_fixed_work_rejects_partial(key, value):
    bad = result()
    bad[key] = value
    with pytest.raises(AssertionError):
        verify_equal_work(bad)


def test_profile_host_requires_profiled_and_equal_work():
    clock = {
        "arm": "pooled",
        "index": 2,
        "status": "relative_clock_passed",
        "absolute_utc_verified": False,
        "failure": None,
        "rate_windows": 1,
        "workload": {"reference_seconds": 60},
    }
    body = result()

    def output():
        return "R15_POOL_CLOCK " + json.dumps(clock) + "\nR15_POOL_RESULT " + json.dumps(body)

    verify_balanced_clock_output(output(), "pooled", 2, profiled=True)
    with pytest.raises(AssertionError):
        verify_balanced_clock_output(output(), "pooled", 2)
    body["timings"]["http.snapshot"]["n"] = 239
    with pytest.raises(AssertionError):
        verify_balanced_clock_output(output(), "pooled", 2, profiled=True)


def test_tail_vectors_bounded_and_nested_counts():
    profile = StageProfile(summarize, enhanced=True)

    def body():
        profile.frame.get()[2].update(count=2, ms=0.1)
        return 42

    for _ in range(7):
        assert profile.run("snapshot", body) == 42
    report = profile.report()
    assert report["samples"]["handler.snapshot.nested_driver_wait_count"]["p95_ms"] == 2
    assert len(report["slowest_handler_vectors"]["snapshot"]) == 5
    assert all(
        v["nested_driver_wait_count"] == 2 for v in report["slowest_handler_vectors"]["snapshot"]
    )


def test_resource_delta_scope():
    profile = ResourceProfile(summarize)
    assert profile.report() == {"sample_count": 0}
    profile.samples = [
        {
            "elapsed": 1,
            "ticks": [0] * 8,
            "runner_cpu": 1,
            "available_kib": 200,
            "swap_free_kib": 100,
            "cgroup": {"usage_usec": 1000},
            "waits": {"total": 2},
        },
        {
            "elapsed": 3,
            "ticks": [20, 0, 10, 60, 10, 0, 0, 0],
            "runner_cpu": 2,
            "available_kib": 180,
            "swap_free_kib": 100,
            "cgroup": {"usage_usec": 2000},
            "waits": {"total": 4, "active.IO": 1},
        },
    ]
    report = profile.report()
    assert report["vm_cpu_busy_percent"] == 30
    assert report["vm_iowait_percent"] == 10
    assert report["runner_mean_cpu_cores"] == 0.5
    assert report["min_mem_available_kib"] == 180
    assert report["runner_cgroup_cpu_delta"] == {"usage_usec": 1000}
    assert report["pg_sample_mean_occupancy"] == {"total": 3, "active.IO": 0.5}
