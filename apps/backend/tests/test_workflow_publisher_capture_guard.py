"""Wiring contract: the Publisher fence runs before any Interrupt receipt INSERT."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_publisher_capture as publisher
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store


def test_publisher_guard_precedes_unchanged_receipt_append(monkeypatch):
    now = datetime.now(UTC)
    ref = SimpleNamespace(
        series_id="UST_10Y",
        series_version=2,
        event_id="event-fixture",
        envelope_hash="a" * 64,
    )
    proof = SimpleNamespace(authority_hash="pinned")
    seed = SimpleNamespace(policies=())
    saved = Mock(return_value=(proof, seed))
    monkeypatch.setattr(interrupt, "read_enrollment_seed", saved)
    monkeypatch.setattr(sequence, "normalized", Mock(return_value=()))
    monkeypatch.setattr(sequence, "authority", Mock(return_value="pinned"))
    monkeypatch.setattr(
        sequence.mixed,
        "contracts",
        Mock(return_value=({}, {}, {"UST_10Y": ("percent", 60)})),
    )
    monkeypatch.setattr(
        receipts,
        "next_market_event",
        Mock(return_value=("UST_10Y", 2, "event-fixture")),
    )
    monkeypatch.setattr(receipts, "active_at", Mock(return_value=True))
    monkeypatch.setattr(sequence.mixed, "capture", Mock(return_value=object()))
    monkeypatch.setattr(receipts, "vector", Mock(return_value=({"UST_10Y": ref}, ())))
    monkeypatch.setattr(receipts, "bounds", Mock(return_value=(0, 0, None, None)))
    append = Mock()
    monkeypatch.setattr(receipts, "append", append)
    verify = Mock(side_effect=store.Conflict("publisher capture acknowledgement pending"))
    monkeypatch.setattr(publisher, "verify_next", verify)

    def run(*, fenced: bool) -> object:
        return sequence.enrolled_interrupt_snapshot(
            None,
            None,
            None,
            "owner",
            "run-fixture",
            "digest",
            1,
            now,
            capture_only=True,
            publisher_event_only=fenced,
            market_event_only=not fenced,
        )

    with pytest.raises(store.Conflict, match="acknowledgement pending"):
        run(fenced=True)
    append.assert_not_called()
    verify.assert_called_once_with(
        None,
        None,
        run_id="run-fixture",
        candidate=("UST_10Y", 2, "event-fixture"),
        envelope_hash="a" * 64,
        previous=None,
    )

    verify.reset_mock(return_value=True, side_effect=True)
    assert run(fenced=True) is not None
    append.assert_called_once()

    # Legacy, explicitly selected capture remains unchanged and never claims
    # to be Publisher-fenced.
    append.reset_mock()
    verify.reset_mock()
    assert run(fenced=False) is not None
    append.assert_called_once()
    verify.assert_not_called()
