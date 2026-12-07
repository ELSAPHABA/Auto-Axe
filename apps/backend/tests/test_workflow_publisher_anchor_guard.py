"""Session78: a fresh verified enrollment may arm, but never guess a genesis."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from autoaxe.infrastructure import workflow_publisher_capture as publisher
from autoaxe.infrastructure import workflow_store as store


def test_arm_validates_seed_vector_authority_and_group_before_persist(monkeypatch):
    source = SimpleNamespace(series_id="UST_10Y", series_version=3)
    policy = SimpleNamespace(checksum=lambda: "policy", reference_at="pinned")
    group = SimpleNamespace(
        reason="ready",
        group_checksum="group",
        permissions={"x": 1},
        pairs={"x": "price"},
        policy=policy,
    )
    proof = SimpleNamespace(authority_hash="same")
    seed = SimpleNamespace(
        reason="ready", policies="body", scalars={"UST_10Y": source}, groups=(group,)
    )
    capture = object()
    now = datetime.now(UTC)

    # No DB I/O in this wiring test: controlled mocks model what the real
    # enrollment and Market snapshot validators have already persisted.
    monkeypatch.setattr(publisher.store, "db_now", Mock(return_value=now))
    enrolled = Mock(return_value=(proof, seed))
    monkeypatch.setattr(publisher.interrupt, "read_enrollment_seed", enrolled)
    monkeypatch.setattr(publisher.sequence, "normalized", Mock(return_value="normalized"))
    authority = Mock(return_value="same")
    monkeypatch.setattr(publisher.sequence, "authority", authority)
    monkeypatch.setattr(
        publisher.mixed,
        "contracts",
        Mock(return_value=({}, {("group", 1): object()}, {"UST_10Y": ("percent", 60)})),
    )
    monkeypatch.setattr(publisher.mixed, "capture", Mock(return_value=capture))
    observed = Mock(return_value=({"UST_10Y": source}, (group,)))
    monkeypatch.setattr(publisher.receipts, "vector", observed)
    record = Mock(return_value=13)
    monkeypatch.setattr(publisher, "_record_verified_anchor", record)

    def arm() -> int:
        return publisher.arm_new_enrollment(None, None, None, "run-1", 7)

    assert arm() == 13
    enrolled.assert_called_once_with(None, None, "run-1", 7, now)
    record.assert_called_once_with(None, None, proof, source)

    record.reset_mock()
    observed.return_value = ({"UST_10Y": object()}, (group,))
    with pytest.raises(store.Conflict, match="source drift"):
        arm()
    record.assert_not_called()

    observed.return_value = ({"UST_10Y": source}, (group,))
    authority.return_value = "different"
    with pytest.raises(store.Conflict, match="authority changed"):
        arm()
    record.assert_not_called()

    authority.return_value = "same"
    observed.return_value = (
        {"UST_10Y": source},
        (SimpleNamespace(**{**vars(group), "permissions": {"x": 2}}),),
    )
    with pytest.raises(store.Conflict, match="group drift"):
        arm()
    record.assert_not_called()

    enrolled.return_value = None
    with pytest.raises(store.Conflict, match="new immutable action enrollment"):
        arm()
    record.assert_not_called()
