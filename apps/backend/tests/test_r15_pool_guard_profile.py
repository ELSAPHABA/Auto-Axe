"""Guard profile variant isolation and predeclared decision contracts."""

import json

import pytest
from r15_linux_guard_profile import LANES, ORDER, ROLES, compare_guard_arms, install_guard_variant
from r15_linux_pool_benchmark import summarize, verify_balanced_clock_output
from r15_linux_pool_profile import StageProfile
from test_r15_pool_balanced_profile import result

from autoaxe.infrastructure import bff_pool


def arm(variant):
    body = result()
    body.update(
        mode="guard-profile",
        arm=variant,
        guard_variant=variant,
        pool_max_per_role=4,
        direct_physical_attempts={"writer": 72},
        official_lifespan_closed=True,
        rest_per_second=8,
    )
    body["official_workload_stats_including_startup"] = {
        r: {"pool_min": 1, "pool_max": 4} for r in ROLES
    }
    samples = body["stage_profile"]["samples"]
    for lane in (*LANES, "sse_poll"):
        for role in ROLES:
            label = f"operation.{lane}.{role}.guard"
            samples[label] = {"n": 240, "omitted_after_cap": 0}
            count = 4 if variant == "baseline" else 3
            samples[label + "_wait_count"] = {
                "n": 240,
                "omitted_after_cap": 0,
                "p50_ms": count,
                "p95_ms": count,
                "max_ms": count,
            }
    for lane in LANES:
        samples[f"handler.{lane}.sum.guard"] = {
            "p50_ms": 10 if variant == "baseline" else 8,
            "p95_ms": 20 if variant == "baseline" else 16,
            "omitted_after_cap": 0,
        }
        body["timings"][f"http.{lane}"]["p95_ms"] = 500
    return body


def test_guard_candidate_restored_after_profiler():
    original = bff_pool._guard
    profile = StageProfile(summarize, enhanced=True, guard_waits=True)
    try:
        install_guard_variant(profile, "batch")
        assert bff_pool._guard is not original
        profile.install()
    finally:
        profile.close()
    assert bff_pool._guard is original


def test_guard_baseline_stays_original():
    original = bff_pool._guard
    profile = StageProfile(summarize, enhanced=True, guard_waits=True)
    install_guard_variant(profile, "baseline")
    assert bff_pool._guard is original
    profile.close()


def test_candidate_requires_both_pairs():
    results = [arm(v) for v in ORDER]
    assert compare_guard_arms(results)["adoption_screen_passed"]
    results[2]["timings"]["http.history"]["p95_ms"] = 600
    comparison = compare_guard_arms(results)
    assert not comparison["adoption_screen_passed"]
    assert comparison["pairs"][0]["passed"] and not comparison["pairs"][1]["passed"]


def test_candidate_absolute_gain_required():
    results = [arm(v) for v in ORDER]
    for i in (0, 3):
        results[i]["stage_profile"]["samples"]["handler.snapshot.sum.guard"]["p50_ms"] = 0.8
    for i in (1, 2):
        results[i]["stage_profile"]["samples"]["handler.snapshot.sum.guard"]["p50_ms"] = 0.4
    assert not compare_guard_arms(results)["adoption_screen_passed"]


def test_guard_report_rejects_wrong_variant_waits_and_official_mode():
    body = arm("batch")
    clock = {
        "arm": "batch",
        "index": 2,
        "status": "relative_clock_passed",
        "absolute_utc_verified": False,
        "failure": None,
        "rate_windows": 1,
        "workload": {"reference_seconds": 60},
    }

    def output():
        return "R15_POOL_CLOCK " + json.dumps(clock) + "\nR15_POOL_RESULT " + json.dumps(body)

    verify_balanced_clock_output(output(), "batch", 2, profiled=True, guard_compare=True)
    with pytest.raises(AssertionError):
        verify_balanced_clock_output(output(), "batch", 2, profiled=True)
    body["stage_profile"]["samples"]["operation.snapshot.identity.guard_wait_count"]["max_ms"] = 4
    with pytest.raises(AssertionError):
        verify_balanced_clock_output(output(), "batch", 2, profiled=True, guard_compare=True)
