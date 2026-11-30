"""Speed evidence is a pair of consecutive, comparable committed snapshots."""

from datetime import timedelta

from test_workflow_intraday_market import NOW, REFERENCE, group

from autoaxe.domain.stock_groups import GroupPolicy
from autoaxe.infrastructure import workflow_group_sequence as sequence
from autoaxe.infrastructure.workflow_intraday_market import PriceRef


def frame(version, at, *, stamp=None, baseline_version=1):
    definition = group()
    pairs = {}
    stamp = stamp or at - timedelta(milliseconds=100)
    for i, member in enumerate(definition.members):

        def ref(v, t, i=i):
            return PriceRef(
                series_id=f"series-{i}",
                observation_id=f"ref-{i}-{v}",
                revision=1,
                series_version=v,
                permission_version=1,
                mapping_version=1,
                source_event_at=t,
                available_at=t,
                ingested_at=t,
                calendar_version="test",
            )

        pairs[member.instrument_id] = sequence.PairRef(
            current=ref(version, stamp),
            baseline=ref(baseline_version, REFERENCE),
        )
    return sequence.Frame(
        run_id="speed",
        request_id=f"r-{version}",
        ordinal=version,
        approval_hash="a" * 64,
        group_checksum=definition.checksum(),
        policy=GroupPolicy(
            as_of=at,
            reference_at=REFERENCE,
            session_id="2026-11-25",
            max_age_seconds=10,
            max_skew_seconds=5,
        ),
        permissions=dict.fromkeys(pairs, 1),
        pairs=pairs,
        reason="ready",
    )


def test_speed_prior_contiguous_only_and_no_retiming():
    old = frame(2, NOW)
    current = frame(3, NOW + timedelta(seconds=1))
    assert sequence.attach_speed(old, None) == old
    ready = sequence.attach_speed(current, old)
    assert ready.speed_prior is not None
    assert ready.speed_prior.pairs == old.pairs
    unchanged = ready.model_copy(
        update={
            "policy": ready.policy.model_copy(update={"as_of": NOW + timedelta(seconds=2)}),
            "speed_prior": None,
        }
    )
    assert sequence.attach_speed(unchanged, ready).speed_prior == ready.speed_prior
    skipped = frame(4, NOW + timedelta(seconds=2))
    assert sequence.attach_speed(skipped, old).speed_prior is None
    correction = frame(
        3,
        NOW + timedelta(seconds=1),
        stamp=old.pairs[next(iter(old.pairs))].current.source_event_at,
    )
    assert sequence.attach_speed(correction, old).speed_prior is None
    changed = frame(3, NOW + timedelta(seconds=1), baseline_version=2)
    assert sequence.attach_speed(changed, old).speed_prior is None
    stale = frame(3, NOW + timedelta(seconds=11))
    assert sequence.attach_speed(stale, old).speed_prior is None
    unknown = old.model_copy(update={"pairs": {}, "reason": "unknown"})
    assert sequence.attach_speed(current, unknown).speed_prior is None
    assert "speed_prior" not in old.model_dump(mode="json")
