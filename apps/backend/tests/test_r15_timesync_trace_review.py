import pytest
from r15_timesync_trace_review import review_trace


def sample_rows():
    return [
        dict(
            reference_ns=i * 250_000_000,
            mono_ns=i * 250_000_000,
            utc_ns=i * 250_000_000,
            span_ns=1000,
        )
        for i in range(361)
    ]


def test_review_passes_complete_stable_trace():
    result = review_trace(sample_rows())
    assert result["status"] == "relative_clock_passed"
    assert result["absolute_utc_verified"] is False
    assert result["rolling"]["60"]["count"] == 121


def test_review_rejects_net_rate_cancellation_and_step():
    rows = sample_rows()
    for i, r in enumerate(rows):
        r["mono_ns"] -= min(i, 360 - i) * 2_500_000
        r["utc_ns"] = r["mono_ns"] + (400_000_000 if i >= 180 else 0)
    result = review_trace(rows)
    assert result["total_rate_percent"]["mono"] == 0
    assert result["status"] == "relative_clock_failed"
    assert "rolling_30s_mono_rate" in result["reasons"]
    assert "wall_step" in result["reasons"]


def test_review_incomplete_or_bad_reference_is_inconclusive():
    assert review_trace(sample_rows()[:-1])["status"] == "inconclusive"
    rows = sample_rows()
    rows[2]["reference_ns"] = rows[1]["reference_ns"]
    assert review_trace(rows)["status"] == "inconclusive"


@pytest.mark.parametrize("direction", [-1, 1])
def test_inclusive_rate_boundary(direction):
    rows = sample_rows()
    for row in rows:
        row["mono_ns"] += direction * (row["reference_ns"] // 200)
        row["utc_ns"] = row["mono_ns"]
    assert review_trace(rows)["status"] == "relative_clock_passed"
    rows[-1]["mono_ns"] += direction
    rows[-1]["utc_ns"] += direction
    assert review_trace(rows)["status"] == "relative_clock_failed"


def test_wall_step_exact_boundary_and_one_nanosecond_over():
    rows = sample_rows()
    for row in rows[180:]:
        row["utc_ns"] += 250_000_000
    result = review_trace(rows)
    assert not result["wall_steps"]
    for row in rows[180:]:
        row["utc_ns"] += 1
    result = review_trace(rows)
    assert result["wall_steps"][0]["signed_step_ns"] == 250_000_001
    assert "wall_step" in result["reasons"]
