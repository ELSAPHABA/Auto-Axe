"""Single-source committed outbox event admission is conservative and ordered."""

from types import SimpleNamespace

import pytest

from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_store as store


class Market:
    def __init__(self, head, event="verified-event"):
        self.head, self.event = head, event
        self.queries = []

    def execute(self, sql, params):
        self.queries.append((sql, params))
        if "series_versions" in sql:
            return SimpleNamespace(fetchone=lambda: (self.head,) if self.head is not None else None)
        if "workflow_observation_events" in sql:
            return SimpleNamespace(fetchone=lambda: (self.event,) if self.event else None)
        raise AssertionError("unexpected market query")


def setup(monkeypatch, *, baseline=4, last=None):
    monkeypatch.setattr(
        receipts,
        "bounds",
        lambda *_args: (1 if last else 0, 0, last, None),
    )
    seed = SimpleNamespace(
        reason="ready",
        scalars={"UST_10Y": SimpleNamespace(series_version=baseline)},
    )
    return SimpleNamespace(run_id="run"), seed, {"UST_10Y": ("percent", 30)}


def test_next_outbox_event_is_exactly_contiguous(monkeypatch):
    proof, seed, deps = setup(monkeypatch)
    assert receipts.next_market_event(None, Market(4), proof, seed, deps) is None
    market = Market(5)
    assert receipts.next_market_event(None, market, proof, seed, deps) == (
        "UST_10Y",
        5,
        "verified-event",
    )
    assert all(params[0] == "UST_10Y" for _, params in market.queries)
    for head, reason in ((None, "regressed"), (3, "regressed"), (6, "skipped")):
        with pytest.raises(store.Conflict, match=reason):
            receipts.next_market_event(None, Market(head), proof, seed, deps)
    with pytest.raises(store.Conflict, match="original event missing"):
        receipts.next_market_event(None, Market(5, event=None), proof, seed, deps)


def test_next_event_never_splices_manual_receipts_or_unready_seed(monkeypatch):
    proof, seed, deps = setup(monkeypatch, last=SimpleNamespace(event_origin=None))
    with pytest.raises(store.Conflict, match="mixed receipt lanes"):
        receipts.next_market_event(None, Market(5), proof, seed, deps)
    proof, seed, deps = setup(monkeypatch)
    seed.reason = "unknown"
    with pytest.raises(store.Conflict, match="one ready seed scalar"):
        receipts.next_market_event(None, Market(5), proof, seed, deps)
    seed.reason = "ready"
    with pytest.raises(store.Conflict, match="one ready seed scalar"):
        receipts.next_market_event(
            None, Market(5), proof, seed, {**deps, "UST_2Y": ("percent", 30)}
        )


def test_legacy_receipt_hash_shape_has_no_added_origin():
    from datetime import UTC, datetime

    value = receipts.Receipt(
        run_id="run",
        ordinal=1,
        as_of=datetime(2026, 11, 25, tzinfo=UTC),
        enrollment_hash="a" * 64,
        previous_hash=None,
        active=False,
        scalars={},
        groups=(),
    )
    assert "event_origin" not in value.model_dump(mode="json")
    assert "group_event_origin" not in value.model_dump(mode="json")
    assert "mixed_event_witness" not in value.model_dump(mode="json")
    assert "multi_group_event_witness" not in value.model_dump(mode="json")
    assert "event_origin" not in receipts.Receipt.model_validate(
        value.model_dump(mode="json")
    ).model_dump(mode="json")
    assert "group_event_origin" not in receipts.Receipt.model_validate(
        value.model_dump(mode="json")
    ).model_dump(mode="json")
    assert "mixed_event_witness" not in receipts.Receipt.model_validate(
        value.model_dump(mode="json")
    ).model_dump(mode="json")
    assert "multi_group_event_witness" not in receipts.Receipt.model_validate(
        value.model_dump(mode="json")
    ).model_dump(mode="json")


class VectorMarket:
    def __init__(self, heads, events=None):
        self.heads = heads
        self.events = events or {}
        self.queries = []

    def execute(self, sql, params):
        self.queries.append((sql, params))
        if "series_versions" in sql:
            return SimpleNamespace(
                fetchone=lambda: (
                    (self.heads[params[0]],) if self.heads.get(params[0]) is not None else None
                )
            )
        if "workflow_observation_events" in sql:
            event = self.events.get(params, f"event-{params[0]}-{params[1]}")
            return SimpleNamespace(fetchone=lambda: (event,) if event else None)
        raise AssertionError("unexpected market vector query")


def multi_setup(monkeypatch, *, last=None):
    monkeypatch.setattr(receipts, "bounds", lambda *_args: (1 if last else 0, 0, last, None))
    seed = SimpleNamespace(
        reason="ready",
        scalars={
            "UST_10Y": SimpleNamespace(series_version=4, event_id="old-10"),
            "UST_3M": SimpleNamespace(series_version=7, event_id="old-3"),
        },
        groups=(),
    )
    deps = {"UST_3M": ("percent", 30), "UST_10Y": ("percent", 30)}
    return SimpleNamespace(run_id="run"), seed, deps


def test_multi_scalar_single_advance_and_duplicate(monkeypatch):
    proof, seed, deps = multi_setup(monkeypatch)
    assert (
        receipts.next_market_vector(
            None, VectorMarket({"UST_10Y": 4, "UST_3M": 7}), proof, seed, deps
        )
        is None
    )
    market = VectorMarket({"UST_10Y": 5, "UST_3M": 7})
    selected = receipts.next_market_vector(None, market, proof, seed, deps)
    assert selected == (("UST_10Y", 5, "event-UST_10Y-5"), seed)
    assert [params[0] for query, params in market.queries if "series_versions" in query] == [
        "UST_10Y",
        "UST_3M",
    ]
    advanced = SimpleNamespace(series_version=5, event_id="event-UST_10Y-5")
    captured = SimpleNamespace()
    with monkeypatch.context() as observed:
        observed.setattr(
            receipts,
            "vector",
            lambda _: ({**seed.scalars, "UST_10Y": advanced}, ()),
        )
        assert receipts.verify_market_vector(captured, seed, selected[0]) is advanced
    last = SimpleNamespace(
        event_origin=advanced,
        scalars={**seed.scalars, "UST_10Y": advanced},
        groups=(),
        active=True,
    )
    proof, seed, deps = multi_setup(monkeypatch, last=last)
    assert (
        receipts.next_market_vector(
            None, VectorMarket({"UST_10Y": 5, "UST_3M": 7}), proof, seed, deps
        )
        is None
    )
    selected = receipts.next_market_vector(
        None, VectorMarket({"UST_10Y": 5, "UST_3M": 8}), proof, seed, deps
    )
    assert selected is not None and selected[0] == ("UST_3M", 8, "event-UST_3M-8")
    assert selected[1] is last


@pytest.mark.parametrize(
    ("heads", "error"),
    [
        ({"UST_10Y": 5, "UST_3M": 8}, "unordered simultaneous"),
        ({"UST_10Y": 6, "UST_3M": 7}, "skipped source"),
        ({"UST_10Y": 3, "UST_3M": 7}, "regressed"),
        ({"UST_10Y": 4, "UST_3M": None}, "regressed"),
    ],
)
def test_multi_scalar_unprovable_order_fails_closed(monkeypatch, heads, error):
    proof, seed, deps = multi_setup(monkeypatch)
    with pytest.raises(store.Conflict, match=error):
        receipts.next_market_vector(None, VectorMarket(heads), proof, seed, deps)


def test_multi_scalar_rejects_missing_origin_mixed_lane_and_incomplete_seed(monkeypatch):
    proof, seed, deps = multi_setup(monkeypatch)
    with pytest.raises(store.Conflict, match="original event missing"):
        receipts.next_market_vector(
            None,
            VectorMarket(
                {"UST_10Y": 5, "UST_3M": 7},
                {("UST_10Y", 5): None},
            ),
            proof,
            seed,
            deps,
        )
    seed.scalars.pop("UST_3M")
    with pytest.raises(store.Conflict, match="complete ready scalar seed"):
        receipts.next_market_vector(
            None, VectorMarket({"UST_10Y": 5, "UST_3M": 7}), proof, seed, deps
        )
    manual = SimpleNamespace(event_origin=None, scalars={}, active=True)
    proof, seed, deps = multi_setup(monkeypatch, last=manual)
    with pytest.raises(store.Conflict, match="mixed receipt lanes"):
        receipts.next_market_vector(
            None, VectorMarket({"UST_10Y": 5, "UST_3M": 7}), proof, seed, deps
        )


def test_multi_scalar_rejects_other_source_and_group_drift(monkeypatch):
    proof, seed, deps = multi_setup(monkeypatch)
    changed = SimpleNamespace(series_version=5, event_id="new")
    untouched = SimpleNamespace(series_version=8, event_id="unverified")
    captured = SimpleNamespace()
    with monkeypatch.context() as observed:
        observed.setattr(
            receipts,
            "vector",
            lambda _: ({"UST_10Y": changed, "UST_3M": untouched}, ()),
        )
        with pytest.raises(store.Conflict, match="unchanged source modified"):
            receipts.verify_market_vector(captured, seed, ("UST_10Y", 5, "new"))
    group_frame = SimpleNamespace(group_checksum="pinned-group", permissions={}, pairs={})
    seed.groups = (group_frame,)
    with monkeypatch.context() as observed:
        observed.setattr(
            receipts,
            "vector",
            lambda _: ({"UST_10Y": changed, "UST_3M": seed.scalars["UST_3M"]}, ()),
        )
        with pytest.raises(store.Conflict, match="unobserved group advance"):
            receipts.verify_market_vector(captured, seed, ("UST_10Y", 5, "new"))
