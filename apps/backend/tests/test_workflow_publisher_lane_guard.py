"""Session79: Publisher-anchored Runs cannot fall back to legacy producers."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest

from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_publisher_capture as publisher
from autoaxe.infrastructure import workflow_publisher_recovery as recovery
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store


def test_replay_gates_each_unfenced_path_before_market_snapshot(monkeypatch):
    payload = SimpleNamespace(graph=object())
    fixture = SimpleNamespace(stopped=False, evaluation_seq=0)
    monkeypatch.setattr(sequence.store, "_run", Mock(return_value=(payload, fixture)))
    monkeypatch.setattr(sequence, "has_actions", Mock(return_value=True))

    class Mode:
        def execute(self, statement, params):
            if "FROM workflow.market_ingress_runs" in statement:
                return SimpleNamespace(fetchone=lambda: None)
            if "FROM workflow.committed_mixed_workers" in statement:
                return SimpleNamespace(fetchone=lambda: (1, "pinned", "ratios", True))
            raise AssertionError(f"unexpected query before source-lane admission: {statement}")

    market_snapshot = Mock(side_effect=AssertionError("market snapshot was taken"))
    monkeypatch.setattr(sequence.ingress, "market_snapshot", market_snapshot)
    enforce = Mock(
        side_effect=store.Conflict("publisher capture anchored run requires fenced receipt lane")
    )
    monkeypatch.setattr(publisher, "enforce_lane", enforce)

    def replay(**kwargs):
        return sequence.replay(
            Mode(),
            None,
            "owner",
            "anchored-run",
            "digest",
            1,
            "new-request",
            **kwargs,
        )

    for flags in (
        {"capture_interrupt": True},
        {"capture_market_event": True},
        {"capture_market_vector": True},
        {"capture_group_event": True},
        {"capture_mixed_event": True},
        {"capture_multi_group_event": True},
        {"clock_only": True},
        {"automatic": True, "poll_scope": "ratios", "intent_enabled": True},
    ):
        with pytest.raises(store.Conflict, match="requires fenced receipt lane"):
            replay(**flags)
        enforce.assert_called_with(
            ANY,
            "anchored-run",
            publisher_event_only=False,
            interrupt_only=False,
        )
    assert enforce.call_count == 8
    market_snapshot.assert_not_called()

    # A verified lane does not imply its older saved receipts are intact.
    # Recovery must run before capture or Stop FIFO can write anything.
    enforce.side_effect = None
    enforce.return_value = True
    market_snapshot.side_effect = None
    market_snapshot.return_value = datetime.now(UTC)
    preflight = Mock(side_effect=store.Conflict("publisher recovery older receipt tampered"))
    monkeypatch.setattr(recovery, "audit", preflight)
    receipt_append = Mock(side_effect=AssertionError("receipt appended before audit"))
    monkeypatch.setattr(receipts, "append", receipt_append)
    for flags in ({"capture_publisher_event": True}, {"interrupt_only": True}):
        with pytest.raises(store.Conflict, match="older receipt tampered"):
            replay(**flags)
    assert preflight.call_count == 2
    receipt_append.assert_not_called()
    # A valid full audit at the hard bound must not allow a new 1,025th
    # Receipt which would then make future full audits impossible.
    preflight.side_effect = None
    preflight.return_value = recovery.Audited(
        recovery.MAX_AUDIT, recovery.MAX_AUDIT, recovery.MAX_AUDIT + 1, False
    )
    with pytest.raises(store.Conflict, match="capacity prohibits new receipt"):
        replay(capture_publisher_event=True)
    receipt_append.assert_not_called()


def test_only_saved_fifo_is_consumed_without_new_current_snapshot(monkeypatch):
    now = datetime.now(UTC)
    older = SimpleNamespace(as_of=now - timedelta(seconds=2))
    later = SimpleNamespace(as_of=now - timedelta(seconds=1))
    proof = SimpleNamespace(authority_hash="pinned")
    monkeypatch.setattr(
        interrupt,
        "read_enrollment_seed",
        Mock(return_value=(proof, SimpleNamespace(policies=()))),
    )
    monkeypatch.setattr(sequence, "normalized", Mock(return_value=()))
    monkeypatch.setattr(sequence, "authority", Mock(return_value="pinned"))
    monkeypatch.setattr(sequence.mixed, "contracts", Mock(return_value=({}, {}, {})))
    monkeypatch.setattr(receipts, "pending", Mock(return_value=[older, later]))
    monkeypatch.setattr(receipts, "resolve", Mock(side_effect=["saved-1", "saved-2"]))
    monkeypatch.setattr(receipts, "digest", Mock(return_value="saved-receipt-hash"))
    checks = Mock(side_effect=[(True, False), (False, True)])
    monkeypatch.setattr(sequence, "check_interrupts", checks)
    consumed = Mock()
    monkeypatch.setattr(receipts, "acknowledge", consumed)
    current = Mock(side_effect=AssertionError("unpinned current market was evaluated"))
    monkeypatch.setattr(sequence.mixed, "capture", current)
    monkeypatch.setattr(receipts, "active_at", current)

    reply = sequence.enrolled_interrupt_snapshot(
        None,
        None,
        None,
        "owner",
        "anchored-run",
        "digest",
        1,
        now,
        consume_receipts_only=True,
    )
    assert reply == (False, True, "saved-2", "pinned")
    assert [call.args[11] for call in checks.call_args_list] == [older.as_of, later.as_of]
    assert consumed.call_count == 2
    current.assert_not_called()

    # No saved Receipt means idle, not a newly invented negative Stop.
    consumed.reset_mock()
    checks.reset_mock()
    receipts.pending.return_value = []
    assert sequence.enrolled_interrupt_snapshot(
        None,
        None,
        None,
        "owner",
        "anchored-run",
        "digest",
        1,
        now,
        consume_receipts_only=True,
    ) == (False, False, None, "pinned")
    consumed.assert_not_called()
    checks.assert_not_called()
    current.assert_not_called()
