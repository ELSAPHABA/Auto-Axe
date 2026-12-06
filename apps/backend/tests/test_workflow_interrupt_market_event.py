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
    assert "event_origin" not in receipts.Receipt.model_validate(
        value.model_dump(mode="json")
    ).model_dump(mode="json")
