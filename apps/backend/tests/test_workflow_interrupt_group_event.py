"""A pinned Group member price is one witnessed event, not a made-up Group stream."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import SOURCE
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.workflow_intraday_market import PriceRef

NOW = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)
GROUP = "a" * 64
MEMBER_A = "XNAS:NVDA:equity"
MEMBER_B = "ARCX:QLD:etf"


def ref(series, version, at=None):
    at = at or NOW - timedelta(seconds=3)
    return PriceRef(
        series_id=series,
        observation_id=f"{series}-{version}",
        revision=1,
        series_version=version,
        permission_version=1,
        mapping_version=1,
        source_event_at=at,
        available_at=at,
        ingested_at=at + timedelta(milliseconds=1),
        calendar_version="XNYS-v1",
    )


def group_frame(a, b, *, baseline_a=None, baseline_b=None):
    policy = SimpleNamespace(reference_at=NOW - timedelta(minutes=1), checksum=lambda: GROUP)
    return SimpleNamespace(
        group_checksum=GROUP,
        reason="ready",
        permissions={MEMBER_A: 1, MEMBER_B: 1},
        pairs={
            MEMBER_A: SimpleNamespace(current=a, baseline=baseline_a or ref(a.series_id, 1)),
            MEMBER_B: SimpleNamespace(current=b, baseline=baseline_b or ref(b.series_id, 1)),
        },
        policy=policy,
    )


class Market:
    def __init__(self, heads, envelope=None):
        self.heads = heads
        self.envelope = envelope
        self.calls = []

    def execute(self, sql, args):
        self.calls.append((sql, args))
        if "series_versions" in sql:
            return SimpleNamespace(
                fetchone=lambda: (
                    (self.heads[args[0]],) if self.heads.get(args[0]) is not None else None
                )
            )
        if "workflow_observation_events" in sql:
            return SimpleNamespace(
                fetchone=lambda: (
                    ("event-6", self.envelope)
                    if self.envelope is not None and len(args) == 2
                    else (self.envelope,)
                    if self.envelope is not None
                    else None
                )
            )
        raise AssertionError("unexpected SQL")


def seed(monkeypatch, *, last=None):
    monkeypatch.setattr(receipts, "bounds", lambda *_args: (1 if last else 0, 0, last, None))
    a = ref("NVDA_REGULAR_PRICE", 5)
    b = ref("QLD_REGULAR_PRICE", 9)
    frame = group_frame(a, b)
    original = SimpleNamespace(reason="ready", scalars={}, groups=(frame,))
    return SimpleNamespace(run_id="run"), original, frame


def original_event(current):
    return ObservationEvent(
        event_id="event-6",
        event_type="market.observation.recorded",
        schema_version=1,
        origin_db="autoaxe_market",
        aggregate_type="market_series",
        aggregate_id=current.series_id,
        aggregate_version=current.series_version,
        source=SOURCE,
        series_id=current.series_id,
        source_event_at=current.source_event_at,
        occurred_at=NOW - timedelta(seconds=1),
        available_at=current.available_at,
        committed_at=NOW - timedelta(seconds=1),
        correlation_id="event-6",
        causation_id=None,
        mode=None,
        account_ref=None,
        payload={"observation_id": current.observation_id, "revision": 1, "quality": "valid"},
    ).model_dump(mode="json")


def test_group_member_event_serial_head_and_retry(monkeypatch):
    proof, original, frame = seed(monkeypatch)
    newer = ref("NVDA_REGULAR_PRICE", 6, NOW - timedelta(seconds=1))
    event = original_event(newer)
    market = Market({newer.series_id: 6, "QLD_REGULAR_PRICE": 9}, event)
    found = receipts.next_group_event(None, market, proof, original)
    assert found is not None and found[:3] == (MEMBER_A, 6, "event-6")
    assert {query[1][0] for query in market.calls if "series_versions" in query[0]} == {
        "NVDA_REGULAR_PRICE",
        "QLD_REGULAR_PRICE",
    }
    captured_frame = group_frame(newer, frame.pairs[MEMBER_B].current)
    captured = SimpleNamespace()
    with monkeypatch.context() as observer:
        observer.setattr(receipts, "vector", lambda _: ({}, (captured_frame,)))
        observer.setattr(
            receipts.ingress,
            "read_reference",
            lambda *_args: (
                newer.series_id,
                6,
                "event-6",
                newer.observation_id,
                1,
                1,
                1,
                newer.source_event_at,
                newer.available_at,
                newer.ingested_at,
                "e" * 64,
                "ready",
                "ready_reference",
            ),
        )
        result = receipts.verify_group_capture(market, captured, found, NOW)
    assert result.current == newer
    assert result.member_id == MEMBER_A
    assert result.envelope_hash == canonical_sha256(event)
    # On a fresh worker, the same head is not delivered again.
    last = SimpleNamespace(
        group_event_origin=result, groups=(captured_frame,), scalars={}, active=True
    )
    proof, original, _ = seed(monkeypatch, last=last)
    assert (
        receipts.next_group_event(
            None, Market({"NVDA_REGULAR_PRICE": 6, "QLD_REGULAR_PRICE": 9}, event), proof, original
        )
        is None
    )


@pytest.mark.parametrize(
    ("heads", "error"),
    [
        ({"NVDA_REGULAR_PRICE": 6, "QLD_REGULAR_PRICE": 10}, "unordered simultaneous"),
        ({"NVDA_REGULAR_PRICE": 7, "QLD_REGULAR_PRICE": 9}, "skipped source"),
        ({"NVDA_REGULAR_PRICE": 4, "QLD_REGULAR_PRICE": 9}, "regressed"),
        ({"NVDA_REGULAR_PRICE": 5, "QLD_REGULAR_PRICE": None}, "regressed"),
    ],
)
def test_group_member_unprovable_events_fail_closed(monkeypatch, heads, error):
    proof, original, _ = seed(monkeypatch)
    with pytest.raises(store.Conflict, match=error):
        receipts.next_group_event(None, Market(heads, {}), proof, original)


def test_group_member_rejects_manual_lane_or_bad_seed(monkeypatch):
    manual = SimpleNamespace(group_event_origin=None, groups=(), scalars={}, active=True)
    proof, original, _ = seed(monkeypatch, last=manual)
    with pytest.raises(store.Conflict, match="mixed receipt lanes"):
        receipts.next_group_event(
            None, Market({"NVDA_REGULAR_PRICE": 6, "QLD_REGULAR_PRICE": 9}, {}), proof, original
        )
    proof, original, _ = seed(monkeypatch)
    original.scalars["UST_10Y"] = object()
    with pytest.raises(store.Conflict, match="requires one ready pinned group"):
        receipts.next_group_event(
            None, Market({"NVDA_REGULAR_PRICE": 6, "QLD_REGULAR_PRICE": 9}, {}), proof, original
        )


def test_group_event_outbox_is_checked_on_historical_replay(monkeypatch):
    proof, original, frame = seed(monkeypatch)
    newer = ref("NVDA_REGULAR_PRICE", 6, NOW - timedelta(seconds=1))
    event = original_event(newer)
    origin = receipts.GroupEventOrigin(
        group_checksum=GROUP,
        member_id=MEMBER_A,
        event_id="event-6",
        envelope_hash=canonical_sha256(event),
        current=newer,
    )
    market = Market({}, event)
    receipts.verified_group_outbox(market, origin, NOW)
    corrupt = {**event, "aggregate_version": 7}
    with pytest.raises(store.Conflict, match="outbox binding"):
        receipts.verified_group_outbox(Market({}, corrupt), origin, NOW)
    with pytest.raises(store.Conflict, match="outbox missing"):
        receipts.verified_group_outbox(Market({}, None), origin, NOW)
    proof = SimpleNamespace(
        run_id="run",
        as_of=NOW - timedelta(seconds=1),
        model_dump=lambda mode: {"run_id": "run"},
    )
    receipt = receipts.Receipt(
        run_id="run",
        ordinal=1,
        as_of=NOW,
        enrollment_hash=receipts.digest(proof),
        previous_hash=None,
        active=True,
        scalars={},
        groups=(),  # Full receipt must bind the matching group/current reference.
        group_event_origin=origin,
    )
    # Checked receipt integrity is guarded separately from Pydantic coercion.
    with pytest.raises(store.Conflict, match="receipt integrity"):
        receipts.checked(
            (1, NOW, receipt.model_dump(mode="json"), receipts.digest(receipt)),
            proof,
        )
