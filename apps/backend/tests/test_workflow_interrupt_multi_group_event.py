"""Session72: distinct Group frames may share one market source, never one fake order."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_store as store


def frame(checksum, members):
    return SimpleNamespace(
        group_checksum=checksum,
        reason="ready",
        permissions={member: 1 for member, _ in members},
        policy=SimpleNamespace(reference_at=1, checksum=lambda: "policy"),
        pairs={
            member: SimpleNamespace(
                current=SimpleNamespace(
                    series_id=series,
                    series_version=3 if "NVDA" in series else 8,
                    source_event_at=1,
                    permission_version=1,
                    mapping_version=1,
                    calendar_version="XNYS-v1",
                ),
                baseline=SimpleNamespace(series_id=series, series_version=1),
            )
            for member, series in members
        },
    )


def seed(monkeypatch, last=None, scalars=True):
    monkeypatch.setattr(receipts, "bounds", lambda *_a: (1 if last else 0, 0, last, None))
    first = frame("a" * 64, (("NVDA", "NVDA_REGULAR_PRICE"), ("QLD", "QLD_REGULAR_PRICE")))
    second = frame("b" * 64, (("NVDA", "NVDA_REGULAR_PRICE"),))
    data = {"UST_10Y": SimpleNamespace(series_id="UST_10Y", series_version=5)} if scalars else {}
    return (
        SimpleNamespace(run_id="run"),
        SimpleNamespace(reason="ready", scalars=data, groups=(first, second)),
        {"UST_10Y": ("percent", 30)} if scalars else {},
    )


class Market:
    def __init__(self, heads, missing=None):
        self.heads = heads
        self.missing = missing
        self.queried = []

    def execute(self, sql, args):
        self.queried.append((sql, args))
        if "series_versions" in sql:
            return SimpleNamespace(
                fetchone=lambda: (self.heads[args[0]],) if self.heads.get(args[0]) else None
            )
        if "workflow_observation_events" in sql:
            event = None if args[0] == self.missing else f"event-{args[0]}-{args[1]}"
            return SimpleNamespace(
                fetchone=lambda: (
                    (event, {"event_id": event})
                    if event is not None and "envelope" in sql
                    else (event,)
                    if event is not None
                    else None
                )
            )
        raise AssertionError(sql)


HEAD = {"NVDA_REGULAR_PRICE": 3, "QLD_REGULAR_PRICE": 8, "UST_10Y": 5}


def test_shared_member_source_once_then_scalar_and_restart(monkeypatch):
    proof, original, deps = seed(monkeypatch)
    assert receipts.next_multi_group_event(None, Market(HEAD), proof, original, deps) is None
    market = Market({**HEAD, "NVDA_REGULAR_PRICE": 4})
    first = receipts.next_multi_group_event(None, market, proof, original, deps)
    assert first is not None and first[0][0] == "group"
    assert first[0][1][:3] == ("NVDA", 4, "event-NVDA_REGULAR_PRICE-4")
    assert [row[1][0] for row in market.queried if "series_versions" in row[0]] == [
        "NVDA_REGULAR_PRICE",
        "QLD_REGULAR_PRICE",
        "UST_10Y",
    ]
    updated = deepcopy(original.groups)
    for group in updated:
        group.pairs["NVDA"].current.series_version = 4
        group.pairs["NVDA"].current.source_event_at = 2
    captured = SimpleNamespace()
    with monkeypatch.context() as patch:
        patch.setattr(receipts, "vector", lambda _: (original.scalars, updated))
        patch.setattr(
            receipts,
            "verify_group_capture",
            lambda *_args, **_kwargs: SimpleNamespace(current=updated[0].pairs["NVDA"].current),
        )
        selected = receipts.verify_multi_group_event(None, captured, first, 1)
    assert selected[0] is None and selected[1].current.series_version == 4
    last = SimpleNamespace(
        active=True,
        multi_group_event_witness=True,
        scalars=original.scalars,
        groups=updated,
    )
    proof, original, deps = seed(monkeypatch, last=last)
    heads = {**HEAD, "NVDA_REGULAR_PRICE": 4}
    assert receipts.next_multi_group_event(None, Market(heads), proof, original, deps) is None
    second = receipts.next_multi_group_event(
        None, Market({**heads, "UST_10Y": 6}), proof, original, deps
    )
    assert second is not None and second[0][0] == "scalar"
    assert second[0][1] == ("UST_10Y", 6, "event-UST_10Y-6")


def test_group_only_two_pinned_groups(monkeypatch):
    proof, original, deps = seed(monkeypatch, scalars=False)
    selected = receipts.next_multi_group_event(
        None, Market({**HEAD, "QLD_REGULAR_PRICE": 9}), proof, original, deps
    )
    assert selected is not None and selected[0][0] == "group"
    assert selected[0][1][0] == "QLD"


@pytest.mark.parametrize(
    ("heads", "message"),
    [
        ({**HEAD, "NVDA_REGULAR_PRICE": 4, "QLD_REGULAR_PRICE": 9}, "unordered simultaneous"),
        ({**HEAD, "UST_10Y": 6, "NVDA_REGULAR_PRICE": 4}, "unordered simultaneous"),
        ({**HEAD, "NVDA_REGULAR_PRICE": 5}, "skipped source"),
        ({**HEAD, "UST_10Y": 7}, "skipped source"),
        ({**HEAD, "NVDA_REGULAR_PRICE": 2}, "version regressed"),
    ],
)
def test_multi_group_ambiguous_or_missing_versions(monkeypatch, heads, message):
    proof, original, deps = seed(monkeypatch)
    with pytest.raises(store.Conflict, match=message):
        receipts.next_multi_group_event(None, Market(heads), proof, original, deps)


def test_multi_group_missing_outbox_or_wrong_producer(monkeypatch):
    proof, original, deps = seed(monkeypatch)
    with pytest.raises(store.Conflict, match="price original missing"):
        receipts.next_multi_group_event(
            None,
            Market({**HEAD, "NVDA_REGULAR_PRICE": 4}, missing="NVDA_REGULAR_PRICE"),
            proof,
            original,
            deps,
        )
    wrong = SimpleNamespace(multi_group_event_witness=None)
    proof, original, deps = seed(monkeypatch, last=wrong)
    with pytest.raises(store.Conflict, match="producer lane mismatch"):
        receipts.next_multi_group_event(None, Market(HEAD), proof, original, deps)


def test_multi_group_rejects_shared_ref_drift_or_duplicate_or_scalar_overlap(monkeypatch):
    proof, original, deps = seed(monkeypatch)
    original.groups[1].pairs["NVDA"].current.series_version = 2
    with pytest.raises(store.Conflict, match="shared source mismatch"):
        receipts.next_multi_group_event(None, Market(HEAD), proof, original, deps)
    proof, original, deps = seed(monkeypatch)
    original.groups = (original.groups[0], original.groups[0])
    with pytest.raises(store.Conflict, match="duplicate or missing"):
        receipts.next_multi_group_event(None, Market(HEAD), proof, original, deps)
    proof, original, deps = seed(monkeypatch)
    original.scalars["NVDA_REGULAR_PRICE"] = SimpleNamespace(
        series_id="NVDA_REGULAR_PRICE", series_version=3
    )
    deps["NVDA_REGULAR_PRICE"] = ("percent", 30)
    with pytest.raises(store.Conflict, match="scalar/price source overlap"):
        receipts.next_multi_group_event(None, Market(HEAD), proof, original, deps)


def test_multi_group_capture_must_advance_every_shared_member(monkeypatch):
    proof, original, deps = seed(monkeypatch)
    selected = receipts.next_multi_group_event(
        None, Market({**HEAD, "NVDA_REGULAR_PRICE": 4}), proof, original, deps
    )
    assert selected is not None
    captured = SimpleNamespace()
    wrong = deepcopy(original.groups)
    wrong[0].pairs["NVDA"].current.series_version = 4
    wrong[0].pairs["NVDA"].current.source_event_at = 2
    with monkeypatch.context() as patch:
        patch.setattr(receipts, "vector", lambda _: (original.scalars, wrong))
        with pytest.raises(store.Conflict, match="shared source not advanced"):
            receipts.verify_multi_group_event(None, captured, selected, 1)
    altered = deepcopy(original.groups)
    for group in altered:
        group.pairs["NVDA"].current.series_version = 4
        group.pairs["NVDA"].current.source_event_at = 2
    altered[1].pairs["NVDA"].current.source_event_at = 3
    with monkeypatch.context() as patch:
        patch.setattr(receipts, "vector", lambda _: (original.scalars, altered))
        with pytest.raises(store.Conflict, match="shared source current mismatch"):
            receipts.verify_multi_group_event(None, captured, selected, 1)
