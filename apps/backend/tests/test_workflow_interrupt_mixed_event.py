"""Session71: one original advance across both scalar and Group-price sources."""

from types import SimpleNamespace

import pytest

from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_store as store


def frame():
    policy = SimpleNamespace(reference_at=1, checksum=lambda: "pinned-policy")
    return SimpleNamespace(
        group_checksum="a" * 64,
        permissions={"NVDA": 1, "QLD": 1},
        policy=policy,
        pairs={
            "NVDA": SimpleNamespace(
                current=SimpleNamespace(series_id="NVDA_REGULAR_PRICE", series_version=3)
            ),
            "QLD": SimpleNamespace(
                current=SimpleNamespace(series_id="QLD_REGULAR_PRICE", series_version=8)
            ),
        },
        reason="ready",
    )


def setup(monkeypatch, *, last=None):
    monkeypatch.setattr(receipts, "bounds", lambda *_args: (1 if last else 0, 0, last, None))
    group = frame()
    seed = SimpleNamespace(
        reason="ready",
        scalars={"UST_10Y": SimpleNamespace(series_id="UST_10Y", series_version=5)},
        groups=(group,),
    )
    return SimpleNamespace(run_id="run"), seed, {"UST_10Y": ("percent", 30)}


class Market:
    def __init__(self, heads, *, missing=None):
        self.heads = heads
        self.missing = missing
        self.queried = []

    def execute(self, query, params):
        self.queried.append((query, params))
        if "series_versions" in query:
            return SimpleNamespace(
                fetchone=lambda: (
                    (self.heads[params[0]],) if self.heads.get(params[0]) is not None else None
                )
            )
        if "workflow_observation_events" in query:
            event = None if params[0] == self.missing else f"event-{params[0]}-{params[1]}"
            return SimpleNamespace(
                fetchone=lambda: (
                    (event, {"event_id": event})
                    if event is not None and "envelope" in query
                    else (event,)
                    if event is not None
                    else None
                )
            )
        raise AssertionError(f"unexpected query: {query}")


HEAD = {"UST_10Y": 5, "NVDA_REGULAR_PRICE": 3, "QLD_REGULAR_PRICE": 8}


def test_one_scalar_then_one_group_price_across_same_receipt_lane(monkeypatch):
    proof, seed, deps = setup(monkeypatch)
    assert receipts.next_mixed_event(None, Market(HEAD), proof, seed, deps) is None
    market = Market({**HEAD, "UST_10Y": 6})
    scalar = receipts.next_mixed_event(None, market, proof, seed, deps)
    assert scalar is not None and scalar[0] == ("scalar", ("UST_10Y", 6, "event-UST_10Y-6"))
    assert [p[0] for sql, p in market.queried if "series_versions" in sql] == [
        "UST_10Y",
        "NVDA_REGULAR_PRICE",
        "QLD_REGULAR_PRICE",
    ]
    advanced = SimpleNamespace(series_id="UST_10Y", series_version=6, event_id="event-UST_10Y-6")
    captured = SimpleNamespace()
    with monkeypatch.context() as patch:
        patch.setattr(receipts, "vector", lambda _: ({"UST_10Y": advanced}, seed.groups))
        verified = receipts.verify_mixed_event(None, captured, scalar, 1)
    assert verified == (advanced, None)
    last = SimpleNamespace(
        mixed_event_witness=True,
        active=True,
        scalars={"UST_10Y": advanced},
        groups=seed.groups,
        event_origin=advanced,
        group_event_origin=None,
    )
    proof, seed, deps = setup(monkeypatch, last=last)
    assert (
        receipts.next_mixed_event(None, Market({**HEAD, "UST_10Y": 6}), proof, seed, deps) is None
    )
    group_update = receipts.next_mixed_event(
        None,
        Market({**HEAD, "UST_10Y": 6, "NVDA_REGULAR_PRICE": 4}),
        proof,
        seed,
        deps,
    )
    assert group_update is not None
    assert group_update[0][0] == "group"
    assert group_update[0][1][:3] == ("NVDA", 4, "event-NVDA_REGULAR_PRICE-4")
    assert group_update[1] is last
    with monkeypatch.context() as patch:
        origin = SimpleNamespace(member_id="NVDA")
        patch.setattr(receipts, "vector", lambda _: ({"UST_10Y": advanced}, seed.groups))
        patch.setattr(receipts, "verify_group_capture", lambda *a, **kw: origin)
        assert receipts.verify_mixed_event(None, captured, group_update, 1) == (None, origin)


@pytest.mark.parametrize(
    ("heads", "error"),
    [
        ({**HEAD, "UST_10Y": 6, "NVDA_REGULAR_PRICE": 4}, "unordered simultaneous"),
        ({**HEAD, "NVDA_REGULAR_PRICE": 4, "QLD_REGULAR_PRICE": 9}, "unordered simultaneous"),
        ({**HEAD, "UST_10Y": 7}, "skipped scalar"),
        ({**HEAD, "QLD_REGULAR_PRICE": 10}, "skipped member"),
        ({**HEAD, "UST_10Y": 4}, "scalar version regressed"),
        ({**HEAD, "NVDA_REGULAR_PRICE": None}, "member version regressed"),
    ],
)
def test_mixed_collision_gap_regression_fail_closed(monkeypatch, heads, error):
    proof, seed, deps = setup(monkeypatch)
    with pytest.raises(store.Conflict, match=error):
        receipts.next_mixed_event(None, Market(heads), proof, seed, deps)


def test_mixed_missing_outbox_and_previous_lane_fail_closed(monkeypatch):
    proof, seed, deps = setup(monkeypatch)
    with pytest.raises(store.Conflict, match="scalar original missing"):
        receipts.next_mixed_event(
            None,
            Market({**HEAD, "UST_10Y": 6}, missing="UST_10Y"),
            proof,
            seed,
            deps,
        )
    with pytest.raises(store.Conflict, match="member original missing"):
        receipts.next_mixed_event(
            None,
            Market({**HEAD, "QLD_REGULAR_PRICE": 9}, missing="QLD_REGULAR_PRICE"),
            proof,
            seed,
            deps,
        )
    manual = SimpleNamespace(mixed_event_witness=None)
    proof, seed, deps = setup(monkeypatch, last=manual)
    with pytest.raises(store.Conflict, match="producer lane mismatch"):
        receipts.next_mixed_event(None, Market(HEAD), proof, seed, deps)


def test_mixed_capture_rejects_unwitnessed_other_lane_change(monkeypatch):
    proof, seed, deps = setup(monkeypatch)
    selected = receipts.next_mixed_event(
        None,
        Market({**HEAD, "NVDA_REGULAR_PRICE": 4}),
        proof,
        seed,
        deps,
    )
    assert selected is not None
    captured = SimpleNamespace()
    changed = SimpleNamespace(series_id="UST_10Y", series_version=6)
    with monkeypatch.context() as patch:
        patch.setattr(receipts, "vector", lambda _: ({"UST_10Y": changed}, seed.groups))
        with pytest.raises(store.Conflict, match="unchanged scalar modified"):
            receipts.verify_mixed_event(None, captured, selected, 1)
    selected = receipts.next_mixed_event(
        None,
        Market({**HEAD, "UST_10Y": 6}),
        proof,
        seed,
        deps,
    )
    assert selected is not None
    bad_group = frame()
    bad_group.pairs["QLD"].current.series_version = 9
    with monkeypatch.context() as patch:
        patch.setattr(receipts, "vector", lambda _: ({"UST_10Y": changed}, (bad_group,)))
        with pytest.raises(store.Conflict, match="unobserved group advance"):
            receipts.verify_mixed_event(None, captured, selected, 1)


def test_mixed_rejects_overlapping_or_unpinned_sources(monkeypatch):
    proof, seed, deps = setup(monkeypatch)
    seed.groups[0].pairs["NVDA"].current.series_id = "UST_10Y"
    with pytest.raises(store.Conflict, match="duplicate source"):
        receipts.next_mixed_event(None, Market(HEAD), proof, seed, deps)
    proof, seed, deps = setup(monkeypatch)
    seed.groups = ()
    with pytest.raises(store.Conflict, match="requires ready scalar and pinned group"):
        receipts.next_mixed_event(None, Market(HEAD), proof, seed, deps)
