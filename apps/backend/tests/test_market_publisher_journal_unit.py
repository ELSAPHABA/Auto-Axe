"""Bounded prospective journal reader rejects missing or corrupted evidence."""

from types import SimpleNamespace

import pytest

from autoaxe.infrastructure import market_publisher_journal as journal
from autoaxe.infrastructure import workflow_store as store


class Market:
    def __init__(self, head, rows):
        self.head = head
        self.rows = rows
        self.info = SimpleNamespace(dbname="autoaxe_market")

    def execute(self, sql, params=None):
        if "publisher_commit_counter" in sql:
            return SimpleNamespace(fetchone=lambda: (self.head,) if self.head is not None else None)
        assert "publisher_journal_events" in sql
        assert params is not None
        after, limit = params
        return SimpleNamespace(fetchall=lambda: [r for r in self.rows if r[0] > after][:limit])


def record(ordinal, *, sha="original"):
    return (
        ordinal,
        f"event-{ordinal}",
        "UST_10Y",
        ordinal,
        sha,
        {"marker": ordinal},
        "original",
    )


def test_reader_returns_strict_next_ordinal(monkeypatch):
    def event(payload):
        ident = payload["marker"]
        return SimpleNamespace(
            event_id=f"event-{ident}",
            series_id="UST_10Y",
            aggregate_id="UST_10Y",
            aggregate_version=ident,
            origin_db="autoaxe_market",
        )

    monkeypatch.setattr(journal.ObservationEvent, "model_validate", event)
    market = Market(3, [record(1), record(2), record(3)])
    batch = journal.read_committed(market, after=1, limit=2)
    assert batch.head_ordinal == 3
    assert [x.ordinal for x in batch.entries] == [2, 3]
    assert [x.event.event_id for x in batch.entries if x.event is not None] == [
        "event-2",
        "event-3",
    ]
    assert journal.read_committed(market, after=3).entries == ()
    with pytest.raises(store.Conflict, match="cursor ahead"):
        journal.read_committed(market, after=4)
    for after, limit in [(-1, 1), (0, 0), (0, journal.MAX_BATCH + 1)]:
        with pytest.raises(ValueError, match="out of bounds"):
            journal.read_committed(market, after=after, limit=limit)


def test_reader_rejects_missing_or_noncontiguous_publication(monkeypatch):
    monkeypatch.setattr(
        journal.ObservationEvent,
        "model_validate",
        lambda payload: SimpleNamespace(
            event_id=f"event-{payload['marker']}",
            series_id="UST_10Y",
            aggregate_id="UST_10Y",
            aggregate_version=payload["marker"],
            origin_db="autoaxe_market",
        ),
    )
    with pytest.raises(store.Conflict, match="counter missing"):
        journal.read_committed(Market(None, []), after=0)
    with pytest.raises(store.Conflict, match="head missing original"):
        journal.read_committed(Market(2, []), after=0)
    with pytest.raises(store.Conflict, match="missing tail original"):
        journal.read_committed(Market(2, [record(1)]), after=0)
    with pytest.raises(store.Conflict, match="ordinal gap"):
        journal.read_committed(Market(2, [record(2)]), after=0)
    with pytest.raises(store.Conflict, match="original event binding"):
        journal.read_committed(Market(1, [record(1, sha="tampered")]), after=0)
    with pytest.raises(store.Conflict, match="ordinal gap"):
        journal.read_committed(Market(1, [record(2)]), after=0)
