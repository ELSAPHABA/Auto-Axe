"""Session80: bounded audit and empty-FIFO safety without external IO."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.infrastructure import workflow_publisher_capture as capture
from autoaxe.infrastructure import workflow_publisher_recovery as recovery
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store


def test_audit_fails_closed_above_limit_and_empty_run_needs_no_inbox(monkeypatch):
    proof = interrupt.Enrollment(
        run_id="isolated",
        as_of=datetime.now(UTC),
        approval_hash="a" * 64,
        authority_hash="b" * 64,
        auth_version=1,
        policy_hash="c" * 64,
        scope="ratios",
        seed_ordinal=1,
        seed_hash="d" * 64,
        paths={"stop": interrupt.EnrollmentLink(frame_hash="e" * 64, result_hash="f" * 64)},
    )
    original = {"source": "synthetic-typed-seed"}
    digest = canonical_sha256(original)
    anchored = capture.Genesis(
        4, "UST_10Y", 7, "seed", digest, canonical_sha256(proof.model_dump(mode="json"))
    )
    monkeypatch.setattr(recovery.capture, "load_anchor", Mock(return_value=anchored))
    monkeypatch.setattr(
        recovery.ObservationEvent,
        "model_validate",
        Mock(
            return_value=SimpleNamespace(
                aggregate_id="UST_10Y",
                model_dump=lambda mode: original,
            )
        ),
    )
    journal = Mock(return_value=SimpleNamespace(head_ordinal=4, entries=()))
    monkeypatch.setattr(recovery.journal, "read_committed", journal)
    no_inbox = Mock(side_effect=AssertionError("empty Run requires no Inbox"))
    monkeypatch.setattr(recovery.delivery, "_consumer_checkpoint", no_inbox)

    class Mode:
        count = 129

        def execute(self, sql, params):
            if "FROM workflow.committed_interrupt_enrollments" in sql:
                value = proof.model_dump(mode="json")
                return SimpleNamespace(fetchone=lambda: (value, canonical_sha256(value)))
            if "count(*),coalesce(max(ordinal),0)" in sql:
                if "committed_interrupt_receipts" in sql:
                    return SimpleNamespace(fetchone=lambda: (self.count, self.count))
                if "committed_interrupt_receipt_outcomes" in sql:
                    return SimpleNamespace(fetchone=lambda: (0, 0))
            if "FROM workflow.committed_interrupt_receipts r" in sql:
                return SimpleNamespace(fetchall=lambda: [])
            if "FROM workflow.committed_mixed_interrupts" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            raise AssertionError(sql)

    class Market:
        def execute(self, sql, params):
            if "FROM market.workflow_observation_events" in sql:
                return SimpleNamespace(fetchone=lambda: (original,))
            raise AssertionError(sql)

    mode = Mode()
    with pytest.raises(store.Conflict, match="audit capacity"):
        recovery.audit(mode, Market(), run_id="isolated", now=datetime.now(UTC))
    journal.assert_not_called()
    no_inbox.assert_not_called()

    mode.count = 0
    assert recovery.audit(mode, Market(), run_id="isolated", now=datetime.now(UTC)) == (
        recovery.Audited(0, 0, 4, False)
    )
    journal.assert_called_once_with(ANY, after=4, limit=1)
    no_inbox.assert_not_called()
