"""Session73: historical multi-Group Receipt transitions, no inferred event order."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_workflow_interrupt_multi_group_event import seed as pinned_seed

from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_store as store


def next_group(seed, *, groups=None, scalars=None):
    updated = deepcopy(seed.groups) if groups is None else groups
    for group in updated:
        group.pairs["NVDA"].current.series_version += 1
        group.pairs["NVDA"].current.source_event_at += 1
    return SimpleNamespace(
        groups=updated,
        scalars=deepcopy(seed.scalars) if scalars is None else scalars,
        event_origin=None,
        group_event_origin=SimpleNamespace(
            group_checksum=updated[0].group_checksum,
            member_id="NVDA",
            event_id="group-original",
            current=updated[0].pairs["NVDA"].current,
        ),
    )


def test_recovery_shared_group_original_and_serial_scalar(monkeypatch):
    _, original, _ = pinned_seed(monkeypatch)
    first = next_group(original)
    assert receipts.audit_multi_group_transition(original, first, original) == (
        "group",
        "NVDA_REGULAR_PRICE",
    )
    second = deepcopy(first)
    second.scalars["UST_10Y"].series_version += 1
    second.event_origin = second.scalars["UST_10Y"]
    second.group_event_origin = None
    assert receipts.audit_multi_group_transition(first, second, original) == (
        "scalar",
        "UST_10Y",
    )


def test_recovery_does_not_accept_missing_or_multiple_events(monkeypatch):
    _, original, _ = pinned_seed(monkeypatch)
    no_change = SimpleNamespace(
        groups=deepcopy(original.groups),
        scalars=deepcopy(original.scalars),
        event_origin=None,
        group_event_origin=None,
    )
    with pytest.raises(store.Conflict, match="ambiguous or missing"):
        receipts.audit_multi_group_transition(original, no_change, original)
    both = next_group(original)
    both.scalars["UST_10Y"].series_version += 1
    with pytest.raises(store.Conflict, match="ambiguous or missing"):
        receipts.audit_multi_group_transition(original, both, original)
    gap = next_group(original)
    for group in gap.groups:
        group.pairs["NVDA"].current.series_version += 1
    with pytest.raises(store.Conflict, match="price noncontiguous"):
        receipts.audit_multi_group_transition(original, gap, original)


def test_recovery_rejects_shared_reference_and_enrollment_drift(monkeypatch):
    _, original, _ = pinned_seed(monkeypatch)
    divergent = next_group(original)
    divergent.groups[1].pairs["NVDA"].current.source_event_at += 1
    with pytest.raises(store.Conflict, match="shared price diverged"):
        receipts.audit_multi_group_transition(original, divergent, original)
    changed = next_group(original)
    changed.groups[0].pairs["NVDA"].baseline.series_version += 1
    with pytest.raises(store.Conflict, match="baseline/source drift"):
        receipts.audit_multi_group_transition(original, changed, original)
    changed = next_group(original)
    changed.groups[0].permissions["NVDA"] += 1
    with pytest.raises(store.Conflict, match="pinned group changed"):
        receipts.audit_multi_group_transition(original, changed, original)


def test_recovery_requires_proven_exact_origin(monkeypatch):
    _, original, _ = pinned_seed(monkeypatch)
    tampered = next_group(original)
    tampered.group_event_origin.member_id = "QLD"
    with pytest.raises(store.Conflict, match="Group origin mismatch"):
        receipts.audit_multi_group_transition(original, tampered, original)
    tampered = next_group(original)
    tampered.event_origin = SimpleNamespace(series_id="UST_10Y")
    with pytest.raises(store.Conflict, match="Group origin mismatch"):
        receipts.audit_multi_group_transition(original, tampered, original)


def test_recovery_audit_has_bounded_all_history_requirement(monkeypatch):
    proof, original, deps = pinned_seed(monkeypatch)
    monkeypatch.setattr(
        receipts,
        "bounds",
        lambda *_a: (receipts.MAX_RECOVERY_AUDIT + 1, 0, None, None),
    )
    with pytest.raises(store.Conflict, match="capacity exceeded"):
        receipts.audit_multi_group_recovery(None, None, proof, original, deps, 1)
