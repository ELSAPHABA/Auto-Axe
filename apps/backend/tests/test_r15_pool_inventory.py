import pytest
from r15_linux_pool_benchmark import summarize
from r15_pool_inventory import InventoryProfile, verify_inventory


def test_inventory_correlates_by_sample_not_pool_size():
    now = [100.0]
    probe = InventoryProfile(summarize, clock=lambda: now[0])
    stats = {role: {"pool_size": 1, "pool_available": 1} for role in ("identity", "market_read")}
    probe.mark("admission")
    probe.sample(lambda: stats, None, force=True)
    now[0] += 0.5
    probe.mark("workload")
    for role in stats.values():
        role["pool_size"] = 4
    probe.sample(lambda: stats, [("autoaxe_app_runtime", "idle", None, 4)])
    probe.request("http.snapshot", 100.6, 100.8)
    now[0] += 1
    probe.sample(
        lambda: stats,
        [
            ("autoaxe_app_runtime", "idle", None, 4),
            ("autoaxe_market_read", "idle", None, 4),
        ],
    )
    probe.request("http.snapshot", 101.6, 101.8)
    probe.request("http.history", 111, 111.2)
    report = probe.report()
    assert report["first_full_observed"] == 1.5
    assert report["samples"][0]["pg_sessions"] is None
    assert report["bins"]["http.snapshot"]["before_first_full"]["n"] == 1
    assert report["bins"]["http.snapshot"]["after_first_full"]["n"] == 1
    assert report["bins"]["http.history"]["after_10s"]["n"] == 1
    assert report["request_count"] == 3
    with pytest.raises(AssertionError):
        verify_inventory({"inventory_profile": report})


def test_inventory_rate_limit_and_omission():
    now = [0.0]
    probe = InventoryProfile(summarize, clock=lambda: now[0])
    calls = []

    def read_stats():
        calls.append(1)
        return {}

    probe.sample(read_stats, [])
    probe.sample(read_stats, [])
    assert len(calls) == 1
    assert len(probe.report()["samples"]) == 1
    for _ in range(480):
        probe.request("http.history", 1, 2)
    probe.request("http.history", 1, 2)
    assert probe.report()["omitted"] == 1


def test_inventory_complete_contract():
    now = [0.0]
    probe = InventoryProfile(summarize, clock=lambda: now[0])
    stats = {
        role: {"pool_min": 1, "pool_max": 4, "pool_size": 1, "pool_available": 1}
        for role in ("identity", "market_read")
    }
    probe.mark("admission")
    probe.sample(lambda: stats, None, force=True)
    probe.mark("workload")
    for _ in range(60):
        now[0] += 1
        probe.sample(lambda: stats, [])
    for lane in ("http.snapshot", "http.history"):
        for i in range(240):
            probe.request(lane, i / 4, i / 4 + 0.1)
    probe.mark("drain")
    probe.mark("end")
    verify_inventory({"inventory_profile": probe.report()})
