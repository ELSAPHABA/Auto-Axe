"""Session80: bounded audit and empty-FIFO safety without external IO."""

from datetime import UTC, datetime, timedelta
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
        count = recovery.MAX_AUDIT + 1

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


def test_recovery_paginates_complete_prefix_without_resetting_chain(monkeypatch):
    now = datetime.now(UTC)
    proof = interrupt.Enrollment(
        run_id="paged",
        as_of=now,
        approval_hash="a" * 64,
        authority_hash="b" * 64,
        auth_version=1,
        policy_hash="c" * 64,
        scope="ratios",
        seed_ordinal=1,
        seed_hash="d" * 64,
        paths={"stop": interrupt.EnrollmentLink(frame_hash="e" * 64, result_hash="f" * 64)},
    )
    seed = {"publisher_seed": "typed"}
    monkeypatch.setattr(
        recovery.capture,
        "load_anchor",
        lambda mode, run_id: capture.Genesis(
            4,
            "UST_10Y",
            1,
            "seed",
            canonical_sha256(seed),
            canonical_sha256(proof.model_dump(mode="json")),
        ),
    )
    monkeypatch.setattr(
        recovery.ObservationEvent,
        "model_validate",
        lambda payload: SimpleNamespace(aggregate_id="UST_10Y", model_dump=lambda mode: seed),
    )
    monkeypatch.setattr(recovery.delivery, "_consumer_checkpoint", lambda mode, lock: 133)
    monkeypatch.setattr(recovery.delivery, "_inbox_count", lambda mode, count: None)

    class Mode:
        def execute(self, sql, params):
            if "FROM workflow.committed_interrupt_enrollments" in sql:
                obj = proof.model_dump(mode="json")
                return SimpleNamespace(fetchone=lambda: (obj, canonical_sha256(obj)))
            if "count(*),coalesce(max(ordinal),0)" in sql:
                return SimpleNamespace(fetchone=lambda: (129, 129))
            if "FROM workflow.committed_interrupt_receipts r" in sql:
                _, offset, upper, width = params
                assert upper == offset + width
                return SimpleNamespace(
                    fetchall=lambda: [(k,) for k in range(offset + 1, upper + 1)]
                )
            if "FROM workflow.publisher_reference_inbox" in sql:
                _, low, high = params
                return SimpleNamespace(
                    fetchall=lambda: [
                        (ordinal, f"event-{ordinal}", "UST_10Y", ordinal - 3, "a" * 64, "b" * 64)
                        for ordinal in range(low + 1, high + 1)
                    ]
                )
            if "FROM workflow.committed_mixed_interrupts" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            raise AssertionError("unexpected write or read: " + sql)

    class Market:
        def execute(self, sql, params):
            if "FROM market.workflow_observation_events" in sql:
                return SimpleNamespace(fetchone=lambda: (seed,))
            if "FROM market.publisher_reference_ack_checkpoint" in sql:
                return SimpleNamespace(fetchone=lambda: (133,))
            if "count(*),coalesce(max(ordinal),0)" in sql:
                return SimpleNamespace(fetchone=lambda: (133, 133))
            if "FROM market.publisher_reference_acks" in sql:
                _, low, high = params
                return SimpleNamespace(
                    fetchall=lambda: [
                        (ordinal, f"event-{ordinal}", "b" * 64)
                        for ordinal in range(low + 1, high + 1)
                    ]
                )
            raise AssertionError(sql)

    read = Mock(
        side_effect=lambda market, *, after, limit: SimpleNamespace(
            head_ordinal=133,
            entries=tuple(
                recovery.journal.PublisherEntry(
                    ordinal=k,
                    event_id=f"event-{k}",
                    series_id="UST_10Y",
                    series_version=k - 3,
                    envelope_hash="a" * 64,
                )
                for k in range(after + 1, after + limit + 1)
            ),
        )
    )
    monkeypatch.setattr(recovery.journal, "read_committed", read)
    checked = []

    def verify(mode, market, *, number, previous_hash, published, **kwargs):
        assert published.ordinal == number + 4
        assert previous_hash == (f"hash-{number - 1}" if number > 1 else None)
        checked.append(number)
        return f"hash-{number}", now, False

    monkeypatch.setattr(recovery, "_verify_receipt", verify)
    result = recovery.audit(Mode(), Market(), run_id="paged", now=now)
    assert result == recovery.Audited(129, 129, 133, False)
    assert checked == list(range(1, 130))
    assert [(x.kwargs["after"], x.kwargs["limit"]) for x in read.call_args_list] == [
        (4, 128),
        (132, 1),
    ]

    # A failure in page two cannot credit the already verified first page.
    checked.clear()

    def late_failure(mode, market, *, number, previous_hash, published, **kwargs):
        if number == 129:
            raise store.Conflict("old suffix mutated")
        return verify(
            mode, market, number=number, previous_hash=previous_hash, published=published, **kwargs
        )

    monkeypatch.setattr(recovery, "_verify_receipt", late_failure)
    with pytest.raises(store.Conflict, match="old suffix mutated"):
        recovery.audit(Mode(), Market(), run_id="paged", now=now)
    assert checked == list(range(1, 129))


def test_recovery_rejects_journal_entry_without_prevalidated_original(monkeypatch):
    """The optimization cannot turn a string-only stub into trusted evidence."""
    now = datetime.now(UTC)
    origin = SimpleNamespace(
        series_id="UST_10Y", series_version=2, event_id="event", envelope_hash="typed"
    )
    item = SimpleNamespace(
        ordinal=1,
        active=True,
        event_origin=origin,
        group_event_origin=None,
        mixed_event_witness=None,
        multi_group_event_witness=None,
        scalars={"UST_10Y": origin},
        as_of=now,
        previous_hash=None,
    )
    monkeypatch.setattr(recovery.receipts, "checked", lambda row, proof: item)
    db_hash = "a" * 64
    reference_hash = recovery.delivery.receipt_hash(5, "event", "UST_10Y", 2, db_hash)

    class NoDB:
        def execute(self, sql, params):
            raise AssertionError("unexpected DB round-trip to already verified original: " + sql)

    with pytest.raises(store.Conflict, match="missing validated original envelope"):
        recovery._verify_receipt(
            NoDB(),
            NoDB(),
            run_id="run-fixture",
            now=now,
            genesis=capture.Genesis(4, "UST_10Y", 1, "seed", "s" * 64, "e" * 64),
            proof=None,
            row=(1, now, {}, "0" * 64, None, None),
            number=1,
            consumed=0,
            total=1,
            received=5,
            ack_head=5,
            published=recovery.journal.PublisherEntry(
                ordinal=5,
                event_id="event",
                series_id="UST_10Y",
                series_version=2,
                envelope_hash=db_hash,
                # No validated Pydantic observation payload on this entry.
            ),
            inbox=(5, "event", "UST_10Y", 2, db_hash, reference_hash),
            ack=(5, "event", reference_hash),
            previous_hash=None,
            previous_time=now - timedelta(seconds=1),
            terminal=False,
        )
