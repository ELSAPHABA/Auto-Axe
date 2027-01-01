"""Canonical executable input for a bounded, synthetic condition-only replay job.

Only S16 evaluation inputs are retained. Provider metadata, graph layout and caller
state never enter a job. The SHA pins exact bytes, not an identity or external provenance.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.types import decimal_string, utc_datetime, utc_string
from autoaxe.domain.workflow_core import Graph
from autoaxe.domain.workflow_replay import (
    MAX_REPLAY_CUTOFFS,
    MAX_REPLAY_ROWS,
    WorkflowReplayCheckpoint,
    _prepare_replay,
    build_workflow_replay_checkpoint,
)

FORMAT = "synthetic-replay-job-v1"
MAX_REQUEST_BYTES = 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


@dataclass(frozen=True)
class ReplayJobRequest:
    graph: Graph
    series_id: str
    source_id: str
    event_key: str
    rows: tuple[EventRevision, ...]
    cutoffs: tuple[datetime, ...]

    def checkpoint(self, n: int) -> WorkflowReplayCheckpoint:
        """Recompute the *actual* S17 prefix, never accepting caller state or progress."""
        if type(n) is not int or not 1 <= n <= len(self.cutoffs):
            raise ValueError("invalid replay prefix length")
        return build_workflow_replay_checkpoint(
            self.graph,
            series_id=self.series_id,
            source_id=self.source_id,
            event_key=self.event_key,
            rows=self.rows,
            cutoffs=self.cutoffs[:n],
        )


def _id(value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid replay identifier")
    return value


def _time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid replay timestamp")
    return utc_datetime(datetime.fromisoformat(value))


def encode_replay_job_request(
    graph: Graph,
    *,
    series_id: str,
    source_id: str,
    event_key: str,
    rows: tuple[EventRevision, ...],
    cutoffs: tuple[datetime, ...],
) -> bytes:
    """Pin a single family and all supplied revisions, including later revisions.

    A schedule without a release cannot offer an actual. Forecast, previous, URL,
    presentation and other fields unused by S16 are not serialized.
    """
    for value in (series_id, source_id, event_key):
        _id(value)
    if not isinstance(rows, tuple) or len(rows) > MAX_REPLAY_ROWS:
        raise ValueError("invalid replay rows")
    if not isinstance(cutoffs, tuple) or not 1 <= len(cutoffs) <= MAX_REPLAY_CUTOFFS:
        raise ValueError("invalid replay cutoffs")
    if not isinstance(graph, Graph) or any(not isinstance(cut, datetime) for cut in cutoffs):
        raise ValueError("invalid replay graph or cutoff")
    tape = []
    revisions: set[int] = set()
    for row in rows:
        if not isinstance(row, EventRevision) or (row.source_id, row.event_key) != (
            source_id,
            event_key,
        ):
            raise ValueError("replay rows must belong to the pinned family")
        if (
            type(row.revision) is not int
            or not 1 <= row.revision <= 9_007_199_254_740_991
            or row.revision in revisions
        ):
            raise ValueError("invalid or duplicate replay revision")
        revisions.add(row.revision)
        _id(f"{event_key}-v{row.revision}")
        if utc_datetime(row.available_at) < utc_datetime(row.first_seen_at):
            raise ValueError("replay availability precedes first observation")
        actual = (
            None if row.actual is None or row.released_at is None else decimal_string(row.actual)
        )
        if actual is not None and len(actual) > 128:
            raise ValueError("canonical replay actual exceeds decimal input limit")
        tape.append(
            (
                row.revision,
                {
                    "revision": row.revision,
                    "unit": _id(row.unit),
                    "actual": actual,
                    "released_at": None if row.released_at is None else utc_string(row.released_at),
                    "first_seen_at": utc_string(row.first_seen_at),
                    "available_at": utc_string(row.available_at),
                },
            )
        )
    # Same admission gate as S16/S17, including all 12 supported node types and
    # the single pinned series. Preparing is validation, not running the evaluator.
    prepared = _prepare_replay(graph, series_id, source_id, event_key, rows, cutoffs)
    body = json.dumps(
        {
            "format_version": FORMAT,
            "graph": prepared.graph.model_dump(mode="json", exclude={"presentation"}),
            "series_id": series_id,
            "source_id": source_id,
            "event_key": event_key,
            "rows": [data for _, data in sorted(tape, key=lambda pair: pair[0])],
            "cutoffs": [utc_string(cut) for cut in prepared.cutoffs],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(body) > MAX_REQUEST_BYTES:
        raise ValueError("replay request exceeds byte limit")
    return body


def decode_replay_job_request(body: bytes, trusted_sha256: str) -> ReplayJobRequest:
    if (
        type(body) is not bytes
        or not 1 <= len(body) <= MAX_REQUEST_BYTES
        or not isinstance(trusted_sha256, str)
        or sha256(body).hexdigest() != trusted_sha256
    ):
        raise ValueError("invalid replay request size or pin")
    try:
        wire = json.loads(body.decode("utf-8"))
        if not isinstance(wire, dict) or wire["format_version"] != FORMAT:
            raise ValueError("invalid replay request format")
        rows, cuts = wire["rows"], wire["cutoffs"]
        if not isinstance(rows, list) or len(rows) > MAX_REPLAY_ROWS:
            raise ValueError("invalid replay rows")
        if not isinstance(cuts, list) or not 1 <= len(cuts) <= MAX_REPLAY_CUTOFFS:
            raise ValueError("invalid replay cutoffs")
        series, source, event = (_id(wire[k]) for k in ("series_id", "source_id", "event_key"))
        request = ReplayJobRequest(
            graph=Graph.model_validate(wire["graph"]),
            series_id=series,
            source_id=source,
            event_key=event,
            rows=tuple(
                EventRevision(
                    source_id=source,
                    event_key=event,
                    revision=item["revision"],
                    unit=_id(item["unit"]),
                    first_seen_at=_time(item["first_seen_at"]),
                    available_at=_time(item["available_at"]),
                    released_at=None if item["released_at"] is None else _time(item["released_at"]),
                    actual=item["actual"],
                    scheduled_at=None,
                    forecast=None,
                    previous=None,
                    source_url="https://fixture.invalid/replay",
                )
                for item in rows
            ),
            cutoffs=tuple(_time(cut) for cut in cuts),
        )
        canonical = encode_replay_job_request(
            request.graph,
            series_id=series,
            source_id=source,
            event_key=event,
            rows=request.rows,
            cutoffs=request.cutoffs,
        )
        if canonical != body:
            # Includes duplicate/unknown keys, noncanonical types, ordering, and encoding.
            raise ValueError("noncanonical replay request")
    except (AttributeError, IndexError, KeyError, OverflowError, RecursionError, TypeError) as exc:
        raise ValueError("invalid replay request") from exc
    return request
