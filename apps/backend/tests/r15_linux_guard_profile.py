"""Guard-only mixed-load diagnostic. Not the formal Direct-vs-Pool gate."""

ORDER = ("baseline", "batch", "batch", "baseline")
LANES = ("snapshot", "history")
ROLES = ("identity", "market_read")


def install_guard_variant(profiler, variant):
    import ast
    import inspect

    from r15_linux_guard_batch import BATCH, candidate_guard

    from autoaxe.infrastructure import bff_pool

    assert variant in ORDER
    assert bff_pool.IO_WAIT_SECONDS == 6
    assert BATCH == "SET LOCAL statement_timeout = '1s'; SET LOCAL lock_timeout = '1s'"

    def catalog(fn):
        return [
            c
            for c in fn.__code__.co_consts
            if isinstance(c, str) and "pg_catalog.has_database_privilege" in c
        ]

    assert len(catalog(candidate_guard)) == 1
    assert catalog(bff_pool._guard) == catalog(candidate_guard)
    baseline = ast.parse(inspect.getsource(bff_pool._guard)).body[0]
    candidate = ast.parse(inspect.getsource(candidate_guard)).body[0]
    # Ignore function name, annotations and the candidate's local import.
    # The authority query, rollback and exception handling must stay exact.
    assert ast.dump(baseline.body[0]) == ast.dump(candidate.body[1])
    original_try, new_try = baseline.body[1], candidate.body[2]
    assert [ast.dump(node) for node in original_try.body[2:]] == [
        ast.dump(node) for node in new_try.body[1:]
    ]
    assert ast.dump(original_try.handlers[0]) == ast.dump(new_try.handlers[0])
    if variant == "batch":
        # Register before StageProfile.install(), so close() unwinds both
        # instrumentation and this test-only substitution in reverse order.
        profiler.patch(bff_pool, "_guard", candidate_guard)


def verify_guard_arm(result, arm, index):
    assert 1 <= index <= 4 and ORDER[index - 1] == arm
    assert result["mode"] == "guard-profile" and result["arm"] == arm
    assert result["guard_variant"] == arm and result["pool_max_per_role"] == 4
    stats = result["official_workload_stats_including_startup"]
    assert set(stats) == set(ROLES)
    assert all(s["pool_max"] == 4 and s["pool_min"] == 1 for s in stats.values())
    assert not any(result["direct_physical_attempts"].get(role, 0) for role in ROLES)
    assert result["official_lifespan_closed"] is True
    samples = result["stage_profile"]["samples"]
    for lane in (*LANES, "sse_poll"):
        for role in ROLES:
            label = f"operation.{lane}.{role}.guard"
            count = samples[label]["n"]
            waits = samples[label + "_wait_count"]
            assert count > 0 and waits["n"] == count
            expected = 4 if arm == "baseline" else 3
            assert waits["p50_ms"] == waits["p95_ms"] == waits["max_ms"] == expected


def compare_guard_arms(results):
    """Conservative diagnostic screen, fixed before the run.

    Require each REST lane's full handler guard median to save >=1ms and
    >=10% in both pairs, with no >10% guard/REST p95 or throughput regression.
    Queue and per-role guard metrics remain explanatory, not a waiver.
    """
    assert len(results) == 4
    for index, result in enumerate(results, 1):
        verify_guard_arm(result, ORDER[index - 1], index)
    pairs = []
    for a, b in ((0, 1), (3, 2)):
        before, after = results[a], results[b]
        bs, cs = (r["stage_profile"]["samples"] for r in (before, after))
        lanes = {}
        for lane in LANES:
            key = f"handler.{lane}.sum.guard"
            old, new = bs[key]["p50_ms"], cs[key]["p50_ms"]
            assert old > 0 and new > 0
            gain = 100 * (1 - new / old)
            guard_p95 = 100 * (cs[key]["p95_ms"] / bs[key]["p95_ms"] - 1)
            http = 100 * (
                after["timings"][f"http.{lane}"]["p95_ms"]
                / before["timings"][f"http.{lane}"]["p95_ms"]
                - 1
            )
            lanes[lane] = {
                "guard_median_before_ms": old,
                "guard_median_after_ms": new,
                "guard_saving_ms": old - new,
                "guard_reduction_percent": gain,
                "http_p95_change_percent": http,
                "guard_p95_change_percent": guard_p95,
                "passed": old - new >= 1 and gain >= 10 and http <= 10 and guard_p95 <= 10,
            }
        throughput = 100 * (after["rest_per_second"] / before["rest_per_second"] - 1)
        pairs.append(
            {
                "baseline_index": a + 1,
                "batch_index": b + 1,
                "lanes": lanes,
                "throughput_change_percent": throughput,
                "passed": throughput >= -10 and all(v["passed"] for v in lanes.values()),
            }
        )
    return {
        "diagnostic_only": True,
        "pairs": pairs,
        "adoption_screen_passed": all(p["passed"] for p in pairs),
    }
