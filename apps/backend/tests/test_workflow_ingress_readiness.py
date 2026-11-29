"""Readiness requires continuous run-local poll evidence, not process presence."""

from datetime import UTC, datetime, timedelta

import pytest

from autoaxe.infrastructure import workflow_ingress_readiness as readiness

NOW = datetime(2026, 11, 30, 15, tzinfo=UTC)
HEADS = {"UST_10Y": 7}


def poll(kind, *, age=0, start_age=60, result=None, heads=None):
    return (
        NOW - timedelta(seconds=age),
        result or ("received" if kind == "ingress" else "clocked"),
        HEADS if heads is None and kind == "ingress" else (heads or {}),
        NOW - timedelta(seconds=start_age) if start_age is not None else None,
    )


@pytest.mark.parametrize(
    "evidence,expected",
    [
        ({}, "waiting_ingress_poll"),
        ({"ingress": poll("ingress")}, "waiting_clock_poll"),
        (
            {"ingress": poll("ingress", age=121, start_age=122), "clock": poll("clock")},
            "waiting_ingress_poll",
        ),
        ({"ingress": poll("ingress"), "clock": poll("clock", age=-1)}, "waiting_clock_poll"),
        (
            {"ingress": poll("ingress", start_age=None), "clock": poll("clock")},
            "waiting_ingress_poll",
        ),
        (
            {"ingress": poll("ingress"), "clock": poll("clock", result="checkpointed")},
            "waiting_clock_poll",
        ),
        (
            {"ingress": poll("ingress", start_age=1), "clock": poll("clock", age=2)},
            "waiting_clock_recovery",
        ),
        (
            {"ingress": poll("ingress", heads={"UST_10Y": 6}), "clock": poll("clock")},
            "waiting_ingress_snapshot",
        ),
        (
            {
                "ingress": poll("ingress", age=120, start_age=121),
                "clock": poll("clock", age=120, start_age=121),
            },
            None,
        ),
    ],
)
def test_worker_barrier(evidence, expected):
    assert readiness.barrier(evidence, NOW, HEADS) == expected
    assert readiness.continuity_lost(evidence, NOW) == (
        expected in {"waiting_ingress_poll", "waiting_clock_poll", "waiting_clock_recovery"}
    )
