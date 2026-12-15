from r15_clock_trace import analyze


def test_trace_separates_wall_jump_from_rate_difference():
    rows = [
        dict(reference_ns=0, mono_ns=0, utc_ns=100, aux_ns=0, span_ns=1),
        dict(reference_ns=1000, mono_ns=960, utc_ns=1060, aux_ns=960, span_ns=1),
        dict(reference_ns=2000, mono_ns=1920, utc_ns=7020, aux_ns=1920, span_ns=1),
    ]
    report = analyze(rows)
    assert report["largest_wall_steps"][0]["utc_minus_mono_ns"] == 5000
    assert report["largest_wall_steps"][0]["mono_minus_ref_ns"] == -40
    assert report["largest_wall_steps"][0]["aux_minus_mono_ns"] == 0
    assert report["absolute_utc_verified"] is False
