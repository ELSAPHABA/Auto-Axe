"""Run-locked FIFO of explicitly witnessed, reference-only market snapshots."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain import workflow_calendar
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import SOURCE as PRICE_SOURCE
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import Hash
from autoaxe.infrastructure import workflow_group_sequence as groups
from autoaxe.infrastructure import workflow_intraday_market as price
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt
from autoaxe.infrastructure import workflow_store as store

MAX_PENDING = 32
MAX_RECEIPTS = 65536
MAX_RECOVERY_AUDIT = 256


class GroupEventOrigin(Model):
    group_checksum: Hash
    member_id: Id
    event_id: Id
    envelope_hash: Hash
    current: price.PriceRef


class Receipt(Model):
    run_id: Id
    ordinal: Annotated[int, Field(ge=1, le=MAX_RECEIPTS)]
    as_of: Time
    enrollment_hash: Hash
    previous_hash: Hash | None
    active: bool
    scalars: dict[Id, sequence.ScalarRef]
    groups: Annotated[tuple[groups.Frame, ...], Field(max_length=8)]
    # Only an opt-in single-series committed-event capture carries this pin.
    # Omit for Session67 receipts to preserve their original canonical hashes.
    event_origin: sequence.ScalarRef | None = Field(default=None, exclude_if=lambda v: v is None)
    group_event_origin: GroupEventOrigin | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    # Session71 receipts are exclusively mixed-lane events; legacy digests
    # omit this field entirely.
    mixed_event_witness: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    # Session72: separate producer with two or more pinned Group frames.
    multi_group_event_witness: Literal[True] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class Outcome(Model):
    run_id: Id
    ordinal: Annotated[int, Field(ge=1, le=MAX_RECEIPTS)]
    receipt_hash: Hash
    result: Literal["clear", "uncertain", "stopped"]
    terminal_hash: Hash | None = None


def digest(value: Model) -> str:
    return canonical_sha256(value.model_dump(mode="json"))


def active_at(payload: store.Imported, body: mixed.MixedPreviewInput, now: datetime) -> bool:
    session = workflow_calendar.bounds(
        now.astimezone(workflow_calendar.NY).date(), payload.graph.reset_policy.calendar_version
    )
    return bool(session and session[0] <= now < session[1]) and all(
        now - timedelta(days=1) <= p.policy.reference_at < now for p in body.policies
    )


def group_origin_bound(frames: tuple[groups.Frame, ...], origin: GroupEventOrigin) -> bool:
    selected = [g for g in frames if g.group_checksum == origin.group_checksum]
    return (
        len(selected) == 1
        and origin.member_id in selected[0].pairs
        and selected[0].pairs[origin.member_id].current == origin.current
    )


def checked(row: tuple[Any, ...], proof: interrupt.Enrollment) -> Receipt:
    item = Receipt.model_validate(row[2])
    if (
        (item.run_id, item.ordinal, item.as_of) != (proof.run_id, row[0], row[1])
        or item.enrollment_hash != digest(proof)
        or item.as_of <= proof.as_of
        or item.model_dump(mode="json") != row[2]
        or digest(item) != row[3]
        or (not item.active and (item.scalars or item.groups))
        or (
            item.event_origin is not None
            and item.scalars.get(item.event_origin.series_id) != item.event_origin
        )
        or (
            item.group_event_origin is not None
            and (
                item.event_origin is not None
                or not item.active
                or (
                    item.scalars
                    and item.mixed_event_witness is None
                    and item.multi_group_event_witness is None
                )
                or (len(item.groups) != 1 and item.multi_group_event_witness is None)
                or not group_origin_bound(item.groups, item.group_event_origin)
            )
        )
        or (
            item.mixed_event_witness is not None
            and (
                not item.active
                or not item.scalars
                or len(item.groups) != 1
                or ((item.event_origin is None) == (item.group_event_origin is None))
                or item.multi_group_event_witness is not None
            )
        )
        or (
            item.multi_group_event_witness is not None
            and (
                not item.active
                or not 2 <= len(item.groups) <= 8
                or item.mixed_event_witness is not None
                or ((item.event_origin is None) == (item.group_event_origin is None))
                or len({g.group_checksum for g in item.groups}) != len(item.groups)
            )
        )
    ):
        raise store.Conflict("interrupt receipt integrity")
    return item


def bounds(
    mode: Connection[Any],
    proof: interrupt.Enrollment,
    *,
    read_last: bool = True,
) -> tuple[int, int, Receipt | None, Receipt | None]:
    run = proof.run_id
    received = mode.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM workflow.committed_interrupt_receipts WHERE run_id=%s",
        (run,),
    ).fetchone()
    applied = mode.execute(
        "SELECT count(*),coalesce(max(ordinal),0) "
        "FROM workflow.committed_interrupt_receipt_outcomes WHERE run_id=%s",
        (run,),
    ).fetchone()
    assert received is not None and applied is not None
    end, cursor = received[1], applied[1]
    if received[0] != end or applied[0] != cursor or not 0 <= end - cursor <= MAX_PENDING:
        raise store.Conflict("interrupt receipt queue gap or capacity")

    def read(ordinal: int) -> Receipt | None:
        if not ordinal:
            return None
        row = mode.execute(
            "SELECT ordinal,as_of,receipt,receipt_hash "
            "FROM workflow.committed_interrupt_receipts WHERE run_id=%s AND ordinal=%s",
            (run, ordinal),
        ).fetchone()
        if row is None:
            raise store.Conflict("interrupt receipt missing")
        return checked(row, proof)

    last = read(end) if read_last else None
    prior = last if last is not None and cursor == end else read(cursor)
    if prior is not None:
        saved = mode.execute(
            "SELECT outcome,outcome_hash FROM workflow.committed_interrupt_receipt_outcomes "
            "WHERE run_id=%s AND ordinal=%s",
            (run, cursor),
        ).fetchone()
        assert saved is not None
        outcome = Outcome.model_validate(saved[0])
        if (
            outcome.model_dump(mode="json") != saved[0]
            or digest(outcome) != saved[1]
            or (outcome.run_id, outcome.ordinal, outcome.receipt_hash)
            != (run, cursor, digest(prior))
            or outcome.result == "stopped"
            or outcome.terminal_hash is not None
        ):
            raise store.Conflict("interrupt receipt outcome binding")
    return end, cursor, last, prior


def vector(
    captured: mixed.Capture | None,
) -> tuple[dict[str, sequence.ScalarRef], tuple[groups.Frame, ...]]:
    refs = {}
    pairs = []
    if captured is not None:
        ready = {o.series_id for o in captured.observations}
        for ref in captured.evidence:
            if ref.get("series_id") in ready:
                scalar = sequence.ScalarRef.model_validate(
                    {k: ref[k] for k in sequence.ScalarRef.model_fields}
                )
                if scalar.series_id in refs:
                    raise store.Conflict("duplicate interrupt receipt scalar")
                refs[scalar.series_id] = scalar
            elif "group_checksum" in ref:
                pairs.append(groups.Frame.model_validate(ref))
        if refs.keys() != ready or len(pairs) != len(captured.snapshots):
            raise store.Conflict("interrupt receipt capture binding")
    return refs, tuple(pairs)


def verify_same_time(item: Receipt, captured: mixed.Capture | None) -> None:
    refs, pairs = vector(captured)
    if (item.active, item.scalars, item.groups) != (captured is not None, refs, pairs):
        raise store.Conflict("interrupt receipt conflicting same-time snapshot")


def verify_current_time(
    mode: Connection[Any],
    proof: interrupt.Enrollment,
    now: datetime,
    captured: mixed.Capture | None,
) -> None:
    row = mode.execute(
        "SELECT ordinal,as_of,receipt,receipt_hash "
        "FROM workflow.committed_interrupt_receipts WHERE run_id=%s AND as_of=%s",
        (proof.run_id, now),
    ).fetchone()
    if row is not None:
        verify_same_time(checked(row, proof), captured)


def append(
    mode: Connection[Any],
    proof: interrupt.Enrollment,
    captured: mixed.Capture | None,
    now: datetime,
    *,
    event_origin: sequence.ScalarRef | None = None,
    group_event_origin: GroupEventOrigin | None = None,
    mixed_event_witness: Literal[True] | None = None,
    multi_group_event_witness: Literal[True] | None = None,
) -> None:
    end, cursor, last, _ = bounds(mode, proof)
    refs, pairs = vector(captured)
    if event_origin is not None and refs.get(event_origin.series_id) != event_origin:
        raise store.Conflict("interrupt market event not in witnessed snapshot")
    if group_event_origin is not None and (
        event_origin is not None
        or (refs and mixed_event_witness is None and multi_group_event_witness is None)
        or (len(pairs) != 1 and multi_group_event_witness is None)
        or not group_origin_bound(pairs, group_event_origin)
    ):
        raise store.Conflict("interrupt group event not in witnessed snapshot")
    if mixed_event_witness is not None and (
        captured is None
        or not refs
        or len(pairs) != 1
        or ((event_origin is None) == (group_event_origin is None))
        or multi_group_event_witness is not None
    ):
        raise store.Conflict("interrupt mixed event origin missing or ambiguous")
    if multi_group_event_witness is not None and (
        captured is None
        or not 2 <= len(pairs) <= 8
        or mixed_event_witness is not None
        or ((event_origin is None) == (group_event_origin is None))
        or len({g.group_checksum for g in pairs}) != len(pairs)
    ):
        raise store.Conflict("interrupt multi-group event origin missing or ambiguous")
    latest = mode.execute(
        "SELECT max(as_of) FROM workflow.committed_scalar_interrupt_history WHERE run_id=%s",
        (proof.run_id,),
    ).fetchone()
    assert latest is not None
    if last is not None and now == last.as_of and (latest[0] is None or latest[0] <= now):
        verify_same_time(last, captured)
        return
    if (
        now <= proof.as_of
        or (last is not None and now <= last.as_of)
        or (latest[0] is not None and now <= latest[0])
        or end >= MAX_RECEIPTS
        or end - cursor >= MAX_PENDING
    ):
        raise store.Conflict("interrupt receipt time or capacity")
    item = Receipt(
        run_id=proof.run_id,
        ordinal=end + 1,
        as_of=now,
        enrollment_hash=digest(proof),
        previous_hash=digest(last) if last else None,
        active=captured is not None,
        scalars=refs,
        groups=pairs,
        event_origin=event_origin,
        group_event_origin=group_event_origin,
        mixed_event_witness=mixed_event_witness,
        multi_group_event_witness=multi_group_event_witness,
    )
    mode.execute(
        "INSERT INTO workflow.committed_interrupt_receipts "
        "(run_id,ordinal,as_of,receipt,receipt_hash) VALUES (%s,%s,%s,%s,%s)",
        (item.run_id, item.ordinal, item.as_of, Jsonb(item.model_dump(mode="json")), digest(item)),
    )


def next_market_event(
    mode: Connection[Any],
    market: Connection[Any],
    proof: interrupt.Enrollment,
    seed: sequence.Frame,
    deps: dict[str, tuple[str, int]],
) -> tuple[str, int, str] | None:
    """Admit only the next visible *current* committed scalar outbox event.

    An outbox backlog is not a historical ready snapshot. Never substitute
    the newest quote for an intermediate event or invent its observation time.
    """
    if len(deps) != 1 or seed.reason != "ready" or len(seed.scalars) != 1:
        raise store.Conflict("interrupt market ingress requires one ready seed scalar")
    sid = next(iter(deps))
    baseline = seed.scalars.get(sid)
    if baseline is None:
        raise store.Conflict("interrupt market ingress seed dependency mismatch")
    end, _, last, _ = bounds(mode, proof)
    if last is not None and (
        last.event_origin is None
        or getattr(last, "mixed_event_witness", None) is not None
        or getattr(last, "multi_group_event_witness", None) is not None
        or set(last.scalars) != {sid}
        or last.event_origin.series_id != sid
    ):
        raise store.Conflict("interrupt market ingress mixed receipt lanes")
    if end and last is None:
        raise store.Conflict("interrupt market ingress receipt missing")
    prior_version = (
        last.event_origin.series_version if last and last.event_origin else baseline.series_version
    )
    row = market.execute(
        "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
    ).fetchone()
    if row is None or row[0] < prior_version:
        raise store.Conflict("interrupt market ingress source version regressed")
    if row[0] == prior_version:
        return None
    if row[0] != prior_version + 1:
        raise store.Conflict("interrupt market ingress skipped source event")
    outbox = market.execute(
        "SELECT event_id::text FROM market.workflow_observation_events "
        "WHERE series_id=%s AND series_version=%s",
        (sid, row[0]),
    ).fetchone()
    if outbox is None:
        raise store.Conflict("interrupt market ingress original event missing")
    return sid, row[0], outbox[0]


def next_market_vector(
    mode: Connection[Any],
    market: Connection[Any],
    proof: interrupt.Enrollment,
    seed: sequence.Frame,
    deps: dict[str, tuple[str, int]],
) -> tuple[tuple[str, int, str], sequence.Frame | Receipt] | None:
    """Witness one serial source advance across a fully pinned scalar vector.

    Different source commits in the same snapshot have no proven global
    ordering. Never turn them into a synthetic sequential Stop evaluation.
    """
    if not 2 <= len(deps) <= 32 or seed.reason != "ready" or seed.scalars.keys() != deps.keys():
        raise store.Conflict("interrupt market vector requires complete ready scalar seed")
    _, _, last, _ = bounds(mode, proof)
    if last is not None and (
        last.event_origin is None
        or getattr(last, "mixed_event_witness", None) is not None
        or getattr(last, "multi_group_event_witness", None) is not None
        or last.scalars.keys() != deps.keys()
        or not last.active
    ):
        raise store.Conflict("interrupt market vector mixed receipt lanes")
    baseline: sequence.Frame | Receipt = last if last is not None else seed
    changed: list[tuple[str, int, str]] = []
    # Read *every* source head from the same repeatable-read market snapshot,
    # even when an earlier source has not advanced.
    for sid in sorted(deps):
        row = market.execute(
            "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
        ).fetchone()
        version = baseline.scalars[sid].series_version
        if row is None or row[0] < version:
            raise store.Conflict("interrupt market vector source version regressed")
        if row[0] > version + 1:
            raise store.Conflict("interrupt market vector skipped source event")
        if row[0] == version + 1:
            outbox = market.execute(
                "SELECT event_id::text FROM market.workflow_observation_events "
                "WHERE series_id=%s AND series_version=%s",
                (sid, row[0]),
            ).fetchone()
            if outbox is None:
                raise store.Conflict("interrupt market vector original event missing")
            changed.append((sid, row[0], outbox[0]))
    if len(changed) > 1:
        raise store.Conflict("interrupt market vector unordered simultaneous source events")
    return (changed[0], baseline) if changed else None


def group_origins(frames: tuple[groups.Frame, ...]) -> tuple[Any, ...]:
    """Ignore time-dependent policy.as_of; compare only immutable group inputs."""
    return tuple(
        sorted(
            (
                frame.group_checksum,
                tuple(sorted(frame.permissions.items())),
                tuple(sorted(frame.pairs.items())),
            )
            for frame in frames
        )
    )


def verify_market_vector(
    captured: mixed.Capture | None,
    baseline: sequence.Frame | Receipt,
    origin: tuple[str, int, str],
) -> sequence.ScalarRef:
    """Reject non-event changes or missing group/series proof in one snapshot."""
    refs, frames = vector(captured)
    sid, version, event_id = origin
    if (
        captured is None
        or refs.keys() != baseline.scalars.keys()
        or group_origins(frames) != group_origins(baseline.groups)
    ):
        raise store.Conflict("interrupt market vector incomplete or unobserved group advance")
    for key, ref in refs.items():
        previous = baseline.scalars[key]
        if key == sid:
            if (ref.series_version, ref.event_id) != (version, event_id):
                raise store.Conflict("interrupt market vector advanced event not ready")
        elif ref != previous:
            raise store.Conflict("interrupt market vector unchanged source modified")
    return refs[sid]


def next_group_event(
    mode: Connection[Any],
    market: Connection[Any],
    proof: interrupt.Enrollment,
    seed: sequence.Frame,
) -> tuple[str, int, str, Any, groups.Frame] | None:
    """Read a pinned group's price heads; one source advance at most.

    A Group has no independent market event stream. Its constituent prices
    have individual immutable observation outbox events; multiple changed
    members in one snapshot have no proven ordering.
    """
    if (
        seed.reason != "ready"
        or seed.scalars
        or len(seed.groups) != 1
        or seed.groups[0].reason != "ready"
        or not 1 <= len(seed.groups[0].pairs) <= 32
    ):
        raise store.Conflict("interrupt group event requires one ready pinned group")
    _, _, last, _ = bounds(mode, proof)
    if last is not None and (
        last.group_event_origin is None
        or getattr(last, "mixed_event_witness", None) is not None
        or getattr(last, "multi_group_event_witness", None) is not None
        or not last.active
        or last.scalars
        or len(last.groups) != 1
    ):
        raise store.Conflict("interrupt group event mixed receipt lanes")
    previous = last.groups[0] if last is not None else seed.groups[0]
    if (
        previous.group_checksum != seed.groups[0].group_checksum
        or previous.permissions != seed.groups[0].permissions
        or previous.pairs.keys() != seed.groups[0].pairs.keys()
    ):
        raise store.Conflict("interrupt group event pinned definition changed")
    changed: list[tuple[str, int, str, Any, groups.Frame]] = []
    seen: set[str] = set()
    for member, pair in sorted(previous.pairs.items()):
        sid = pair.current.series_id
        if sid in seen:
            raise store.Conflict("interrupt group event duplicate source")
        seen.add(sid)
        row = market.execute(
            "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
        ).fetchone()
        old_version = pair.current.series_version
        if row is None or row[0] < old_version:
            raise store.Conflict("interrupt group event source version regressed")
        if row[0] > old_version + 1:
            raise store.Conflict("interrupt group event skipped source event")
        if row[0] == old_version + 1:
            outbox = market.execute(
                "SELECT event_id::text,envelope FROM market.workflow_observation_events "
                "WHERE series_id=%s AND series_version=%s",
                (sid, row[0]),
            ).fetchone()
            if outbox is None:
                raise store.Conflict("interrupt group event original outbox missing")
            changed.append((member, row[0], outbox[0], outbox[1], previous))
    if len(changed) > 1:
        raise store.Conflict("interrupt group event unordered simultaneous member events")
    return changed[0] if changed else None


def verified_group_outbox(market: Connection[Any], origin: GroupEventOrigin, now: datetime) -> None:
    """Recheck immutable original identity even when it is no longer latest."""
    row = market.execute(
        "SELECT envelope FROM market.workflow_observation_events "
        "WHERE series_id=%s AND series_version=%s AND event_id::text=%s",
        (origin.current.series_id, origin.current.series_version, origin.event_id),
    ).fetchone()
    if row is None:
        raise store.Conflict("interrupt group event original outbox missing")
    event = ObservationEvent.model_validate(row[0])
    ref = origin.current
    if (
        canonical_sha256(event.model_dump(mode="json")) != origin.envelope_hash
        or event.event_type != "market.observation.recorded"
        or event.origin_db != "autoaxe_market"
        or event.source != PRICE_SOURCE
        or (event.event_id, event.series_id, event.aggregate_id)
        != (origin.event_id, ref.series_id, ref.series_id)
        or event.aggregate_version != ref.series_version
        or (event.payload.observation_id, event.payload.revision)
        != (ref.observation_id, ref.revision)
        or (event.source_event_at, event.available_at) != (ref.source_event_at, ref.available_at)
        or event.committed_at > now
    ):
        raise store.Conflict("interrupt group event original outbox binding")


def verify_group_capture(
    market: Connection[Any],
    captured: mixed.Capture | None,
    advance: tuple[str, int, str, Any, groups.Frame],
    now: datetime,
    *,
    allow_scalars: bool = False,
    allow_multiple_groups: bool = False,
) -> GroupEventOrigin:
    member, version, event_id, envelope, previous = advance
    refs, frames = vector(captured)
    if (
        captured is None
        or (refs and not allow_scalars)
        or (len(frames) != 1 and not allow_multiple_groups)
    ):
        raise store.Conflict("interrupt group event incomplete current snapshot")
    matches = [g for g in frames if g.group_checksum == previous.group_checksum]
    if len(matches) != 1:
        raise store.Conflict("interrupt group event original group missing or duplicated")
    current = matches[0]
    if (
        current.group_checksum != previous.group_checksum
        or current.permissions != previous.permissions
        or current.pairs.keys() != previous.pairs.keys()
        or current.policy.reference_at != previous.policy.reference_at
        or current.policy.checksum() != previous.policy.checksum()
    ):
        raise store.Conflict("interrupt group event original policy changed")
    for key, pair in current.pairs.items():
        old = previous.pairs[key]
        if pair.baseline != old.baseline:
            raise store.Conflict("interrupt group event original baseline changed")
        if key == member:
            if (
                pair.current.series_id != old.current.series_id
                or pair.current.series_version != old.current.series_version + 1
                or pair.current.series_version != version
                or pair.current.source_event_at <= old.current.source_event_at
            ):
                raise store.Conflict("interrupt group event current price mismatch")
        elif pair.current != old.current:
            raise store.Conflict("interrupt group event unchanged member modified")
    ref = current.pairs[member].current
    origin = GroupEventOrigin(
        group_checksum=current.group_checksum,
        member_id=member,
        event_id=event_id,
        envelope_hash=canonical_sha256(
            ObservationEvent.model_validate(envelope).model_dump(mode="json")
        ),
        current=ref,
    )
    verified_group_outbox(market, origin, now)
    # Current-source health/latest and price payload are already checked by
    # mixed.capture/group.resolve; repeat the outbox's live ready admission.
    result = ingress.read_reference(
        market,
        event_id,
        ref.series_id,
        version,
        envelope,
        (PRICE_SOURCE, ref.permission_version, ref.mapping_version),
        price.TTL,
        now,
    )
    if (
        result[11] != "ready"
        or (result[3], result[4]) != (ref.observation_id, ref.revision)
        or (result[7], result[8], result[9])
        != (ref.source_event_at, ref.available_at, ref.ingested_at)
    ):
        raise store.Conflict("interrupt group event not currently verified")
    return origin


def next_mixed_event(
    mode: Connection[Any],
    market: Connection[Any],
    proof: interrupt.Enrollment,
    seed: sequence.Frame,
    deps: dict[str, tuple[str, int]],
) -> tuple[tuple[str, tuple[Any, ...]], sequence.Frame | Receipt] | None:
    """Admit one witnessed scalar OR member-price advance, never both.

    All heads are read from the same market snapshot. A synthetic order across
    independent sources would hide a possible intermediate terminal Stop.
    """
    if (
        seed.reason != "ready"
        or not deps
        or seed.scalars.keys() != deps.keys()
        or len(seed.groups) != 1
        or seed.groups[0].reason != "ready"
        or not 1 <= len(seed.groups[0].pairs)
        or len(deps) + len(seed.groups[0].pairs) > 32
    ):
        raise store.Conflict("interrupt mixed event requires ready scalar and pinned group")
    _, _, last, _ = bounds(mode, proof)
    if last is not None and (
        last.mixed_event_witness is not True
        or not last.active
        or last.scalars.keys() != deps.keys()
        or len(last.groups) != 1
    ):
        raise store.Conflict("interrupt mixed event producer lane mismatch")
    baseline: sequence.Frame | Receipt = last if last is not None else seed
    previous_group = baseline.groups[0]
    enrolled_group = seed.groups[0]
    if (
        previous_group.group_checksum != enrolled_group.group_checksum
        or previous_group.permissions != enrolled_group.permissions
        or previous_group.pairs.keys() != enrolled_group.pairs.keys()
        or previous_group.policy.checksum() != enrolled_group.policy.checksum()
        or previous_group.policy.reference_at != enrolled_group.policy.reference_at
    ):
        raise store.Conflict("interrupt mixed event pinned group changed")
    seen: set[str] = set()
    candidate: list[tuple[str, tuple[Any, ...]]] = []
    # Re-read every source head even after finding a changed series. One
    # snapshot with two advances must reject the entire receipt transaction.
    for sid in sorted(deps):
        seen.add(sid)
        row = market.execute(
            "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
        ).fetchone()
        version = baseline.scalars[sid].series_version
        if row is None or row[0] < version:
            raise store.Conflict("interrupt mixed event scalar version regressed")
        if row[0] > version + 1:
            raise store.Conflict("interrupt mixed event skipped scalar event")
        if row[0] == version + 1:
            event = market.execute(
                "SELECT event_id::text FROM market.workflow_observation_events "
                "WHERE series_id=%s AND series_version=%s",
                (sid, row[0]),
            ).fetchone()
            if event is None:
                raise store.Conflict("interrupt mixed event scalar original missing")
            candidate.append(("scalar", (sid, row[0], event[0])))
    for member, pair in sorted(previous_group.pairs.items()):
        sid = pair.current.series_id
        if sid in seen:
            raise store.Conflict("interrupt mixed event duplicate source across inputs")
        seen.add(sid)
        row = market.execute(
            "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
        ).fetchone()
        version = pair.current.series_version
        if row is None or row[0] < version:
            raise store.Conflict("interrupt mixed event member version regressed")
        if row[0] > version + 1:
            raise store.Conflict("interrupt mixed event skipped member event")
        if row[0] == version + 1:
            event = market.execute(
                "SELECT event_id::text,envelope FROM market.workflow_observation_events "
                "WHERE series_id=%s AND series_version=%s",
                (sid, row[0]),
            ).fetchone()
            if event is None:
                raise store.Conflict("interrupt mixed event member original missing")
            candidate.append(("group", (member, row[0], event[0], event[1], previous_group)))
    if len(candidate) > 1:
        raise store.Conflict("interrupt mixed event unordered simultaneous inputs")
    return (candidate[0], baseline) if candidate else None


def verify_mixed_event(
    market: Connection[Any],
    captured: mixed.Capture | None,
    admitted: tuple[tuple[str, tuple[Any, ...]], sequence.Frame | Receipt],
    now: datetime,
) -> tuple[sequence.ScalarRef | None, GroupEventOrigin | None]:
    (kind, event), baseline = admitted
    refs, frames = vector(captured)
    if (
        captured is None
        or refs.keys() != baseline.scalars.keys()
        or len(frames) != 1
        or frames[0].policy.checksum() != baseline.groups[0].policy.checksum()
        or frames[0].policy.reference_at != baseline.groups[0].policy.reference_at
    ):
        raise store.Conflict("interrupt mixed event incomplete verified snapshot")
    if kind == "scalar":
        origin = verify_market_vector(captured, baseline, (event[0], event[1], event[2]))
        return origin, None
    if kind == "group":
        if refs != baseline.scalars:
            raise store.Conflict("interrupt mixed event unchanged scalar modified")
        group_origin = verify_group_capture(
            market,
            captured,
            (event[0], event[1], event[2], event[3], event[4]),
            now,
            allow_scalars=True,
        )
        return None, group_origin
    raise store.Conflict("interrupt mixed event origin type")


def multi_group_frames(
    source: tuple[groups.Frame, ...],
    enrollment: tuple[groups.Frame, ...],
) -> dict[str, groups.Frame]:
    """Validate every immutable Group pin, independent of frame ordering."""
    if not 2 <= len(source) == len(enrollment) <= 8:
        raise store.Conflict("interrupt multi-group requires two to eight pinned groups")
    original = {frame.group_checksum: frame for frame in enrollment}
    current = {frame.group_checksum: frame for frame in source}
    if (
        len(original) != len(enrollment)
        or len(current) != len(source)
        or current.keys() != original.keys()
    ):
        raise store.Conflict("interrupt multi-group duplicate or missing pinned group")
    for key, frame in current.items():
        pinned = original[key]
        if (
            frame.reason != "ready"
            or pinned.reason != "ready"
            or frame.permissions != pinned.permissions
            or frame.pairs.keys() != pinned.pairs.keys()
            or frame.policy.checksum() != pinned.policy.checksum()
            or frame.policy.reference_at != pinned.policy.reference_at
            or not frame.pairs
        ):
            raise store.Conflict("interrupt multi-group pinned group changed")
    return current


def next_multi_group_event(
    mode: Connection[Any],
    market: Connection[Any],
    proof: interrupt.Enrollment,
    seed: sequence.Frame,
    deps: dict[str, tuple[str, int]],
) -> tuple[tuple[str, tuple[Any, ...]], sequence.Frame | Receipt] | None:
    """Read all unique scalar/member heads; admit one proven +1 advance.

    Shared price series may be referenced by several Groups, but they are a
    single original event. Every reference to that series must agree.
    """
    if seed.reason != "ready" or seed.scalars.keys() != deps.keys():
        raise store.Conflict("interrupt multi-group requires complete ready seed")
    original = multi_group_frames(seed.groups, seed.groups)
    _, _, last, _ = bounds(mode, proof)
    if last is not None and (
        last.multi_group_event_witness is not True
        or not last.active
        or last.scalars.keys() != deps.keys()
    ):
        raise store.Conflict("interrupt multi-group producer lane mismatch")
    baseline: sequence.Frame | Receipt = last if last is not None else seed
    pinned = multi_group_frames(baseline.groups, seed.groups)
    # Group overlap is allowed only for identical original current PriceRefs.
    unique: dict[str, tuple[price.PriceRef, list[tuple[str, str]]]] = {}
    for checksum, frame in sorted(pinned.items()):
        for member, pair in sorted(frame.pairs.items()):
            sid = pair.current.series_id
            if sid in deps:
                raise store.Conflict("interrupt multi-group scalar/price source overlap")
            if sid in unique:
                if unique[sid][0] != pair.current:
                    raise store.Conflict("interrupt multi-group shared source mismatch")
                unique[sid][1].append((checksum, member))
            else:
                unique[sid] = (pair.current, [(checksum, member)])
    if not unique or len(unique) + len(deps) > 32:
        raise store.Conflict("interrupt multi-group unique source capacity")
    if any(
        frame.pairs[member].current.series_id not in unique
        for frame in original.values()
        for member in frame.pairs
    ):
        raise store.Conflict("interrupt multi-group seed source mismatch")
    admitted: list[tuple[str, tuple[Any, ...]]] = []
    for sid in sorted(set(deps) | set(unique)):
        old_version = (
            baseline.scalars[sid].series_version if sid in deps else unique[sid][0].series_version
        )
        row = market.execute(
            "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
        ).fetchone()
        if row is None or row[0] < old_version:
            raise store.Conflict("interrupt multi-group source version regressed")
        if row[0] > old_version + 1:
            raise store.Conflict("interrupt multi-group skipped source event")
        if row[0] == old_version + 1:
            if sid in deps:
                outbox = market.execute(
                    "SELECT event_id::text FROM market.workflow_observation_events "
                    "WHERE series_id=%s AND series_version=%s",
                    (sid, row[0]),
                ).fetchone()
                if outbox is None:
                    raise store.Conflict("interrupt multi-group scalar original missing")
                admitted.append(("scalar", (sid, row[0], outbox[0])))
            else:
                outbox = market.execute(
                    "SELECT event_id::text,envelope FROM market.workflow_observation_events "
                    "WHERE series_id=%s AND series_version=%s",
                    (sid, row[0]),
                ).fetchone()
                if outbox is None:
                    raise store.Conflict("interrupt multi-group price original missing")
                first_checksum, first_member = unique[sid][1][0]
                admitted.append(
                    ("group", (first_member, row[0], outbox[0], outbox[1], pinned[first_checksum]))
                )
    if len(admitted) > 1:
        raise store.Conflict("interrupt multi-group unordered simultaneous sources")
    return (admitted[0], baseline) if admitted else None


def verify_multi_group_event(
    market: Connection[Any],
    captured: mixed.Capture | None,
    admitted: tuple[tuple[str, tuple[Any, ...]], sequence.Frame | Receipt],
    now: datetime,
) -> tuple[sequence.ScalarRef | None, GroupEventOrigin | None]:
    (kind, event), baseline = admitted
    refs, frames = vector(captured)
    if captured is None or refs.keys() != baseline.scalars.keys():
        raise store.Conflict("interrupt multi-group incomplete scalar snapshot")
    previous = multi_group_frames(baseline.groups, baseline.groups)
    current = multi_group_frames(frames, baseline.groups)
    if kind == "scalar":
        scalar = verify_market_vector(captured, baseline, (event[0], event[1], event[2]))
        return scalar, None
    if kind != "group" or refs != baseline.scalars:
        raise store.Conflict("interrupt multi-group event source mismatch")
    member, version, _, _, selected = event
    target = selected.pairs[member].current.series_id
    new_ref: price.PriceRef | None = None
    changed = 0
    for checksum, frame in current.items():
        earlier = previous[checksum]
        for key, pair in frame.pairs.items():
            old = earlier.pairs[key]
            if pair.baseline != old.baseline:
                raise store.Conflict("interrupt multi-group baseline modified")
            if old.current.series_id == target:
                if (
                    pair.current.series_id != target
                    or pair.current.series_version != old.current.series_version + 1
                    or pair.current.series_version != version
                    or pair.current.source_event_at <= old.current.source_event_at
                    or pair.current.permission_version != old.current.permission_version
                    or pair.current.mapping_version != old.current.mapping_version
                    or pair.current.calendar_version != old.current.calendar_version
                ):
                    raise store.Conflict("interrupt multi-group shared source not advanced")
                if new_ref is not None and new_ref != pair.current:
                    raise store.Conflict("interrupt multi-group shared source current mismatch")
                new_ref = pair.current
                changed += 1
            elif pair.current != old.current:
                raise store.Conflict("interrupt multi-group unrelated source modified")
    if changed == 0:
        raise store.Conflict("interrupt multi-group witnessed source missing")
    origin = verify_group_capture(
        market,
        captured,
        (event[0], event[1], event[2], event[3], event[4]),
        now,
        allow_scalars=True,
        allow_multiple_groups=True,
    )
    if origin.current != new_ref:
        raise store.Conflict("interrupt multi-group origin current mismatch")
    return None, origin


def audit_multi_group_transition(
    previous: sequence.Frame | Receipt,
    current: Receipt,
    enrollment: sequence.Frame,
) -> tuple[str, str]:
    """Confirm exactly one original advance across the entire pinned vector."""
    older = multi_group_frames(previous.groups, enrollment.groups)
    newer = multi_group_frames(current.groups, enrollment.groups)
    if current.scalars.keys() != previous.scalars.keys():
        raise store.Conflict("interrupt recovery scalar dependency drift")
    changes: set[tuple[str, str]] = set()
    for sid, before in previous.scalars.items():
        after = current.scalars[sid]
        if after != before:
            if after.series_id != sid or after.series_version != before.series_version + 1:
                raise store.Conflict("interrupt recovery scalar noncontiguous")
            changes.add(("scalar", sid))
    prices: dict[str, price.PriceRef] = {}
    for checksum, later in newer.items():
        prior = older[checksum]
        for member, pair in later.pairs.items():
            old = prior.pairs[member]
            sid = pair.current.series_id
            if (
                sid in current.scalars
                or old.current.series_id != sid
                or pair.baseline != old.baseline
            ):
                raise store.Conflict("interrupt recovery Group baseline/source drift")
            shared = prices.setdefault(sid, pair.current)
            if shared != pair.current:
                raise store.Conflict("interrupt recovery shared price diverged")
            if pair.current != old.current:
                if (
                    pair.current.series_version != old.current.series_version + 1
                    or pair.current.source_event_at <= old.current.source_event_at
                    or pair.current.permission_version != old.current.permission_version
                    or pair.current.mapping_version != old.current.mapping_version
                    or pair.current.calendar_version != old.current.calendar_version
                ):
                    raise store.Conflict("interrupt recovery Group price noncontiguous")
                changes.add(("group", sid))
    if len(prices) + len(current.scalars) > 32 or len(changes) != 1:
        raise store.Conflict("interrupt recovery ambiguous or missing source event")
    kind, sid = next(iter(changes))
    if kind == "scalar":
        if current.event_origin != current.scalars[sid] or current.group_event_origin is not None:
            raise store.Conflict("interrupt recovery scalar origin mismatch")
    elif (
        current.event_origin is not None
        or current.group_event_origin is None
        or current.group_event_origin.current.series_id != sid
        or not group_origin_bound(current.groups, current.group_event_origin)
    ):
        raise store.Conflict("interrupt recovery Group origin mismatch")
    return kind, sid


def audit_multi_group_recovery(
    mode: Connection[Any],
    market: Connection[Any],
    proof: interrupt.Enrollment,
    seed: sequence.Frame,
    deps: dict[str, tuple[str, int]],
    now: datetime,
) -> tuple[int, int]:
    """Read-only restart preflight, not an assertion of lossless global delivery.

    The caller holds the DRY_RUN run row lock and an immutable repeatable-read
    market snapshot. No cursor is advanced or missed state reconstructed.
    """
    if seed.reason != "ready" or seed.scalars.keys() != deps.keys():
        raise store.Conflict("interrupt recovery invalid enrolled seed")
    multi_group_frames(seed.groups, seed.groups)
    end, cursor, _, _ = bounds(mode, proof)
    if end > MAX_RECOVERY_AUDIT:
        raise store.Conflict("interrupt recovery audit capacity exceeded")
    rows = mode.execute(
        "SELECT r.ordinal,r.as_of,r.receipt,r.receipt_hash,o.outcome,o.outcome_hash "
        "FROM workflow.committed_interrupt_receipts r "
        "LEFT JOIN workflow.committed_interrupt_receipt_outcomes o "
        "ON (r.run_id,r.ordinal)=(o.run_id,o.ordinal) "
        "WHERE r.run_id=%s ORDER BY r.ordinal",
        (proof.run_id,),
    ).fetchall()
    if len(rows) != end:
        raise store.Conflict("interrupt recovery missing receipt")
    preceding: sequence.Frame | Receipt = seed
    previous_receipt: Receipt | None = None
    seen_events: set[str] = set()
    terminal = False
    for ordinal, row in enumerate(rows, 1):
        item = checked(row[:4], proof)
        if (
            item.ordinal != ordinal
            or item.multi_group_event_witness is not True
            or not item.active
            or item.as_of > now
            or item.as_of <= preceding.as_of
            or item.previous_hash != (digest(previous_receipt) if previous_receipt else None)
        ):
            raise store.Conflict("interrupt recovery receipt chain or producer drift")
        kind, sid = audit_multi_group_transition(preceding, item, seed)
        origin_id = (
            item.event_origin.event_id
            if kind == "scalar" and item.event_origin is not None
            else item.group_event_origin.event_id
            if item.group_event_origin is not None
            else None
        )
        if origin_id is None or origin_id in seen_events:
            raise store.Conflict("interrupt recovery duplicate or absent original")
        seen_events.add(origin_id)
        if kind == "group":
            assert item.group_event_origin is not None
            verified_group_outbox(market, item.group_event_origin, item.as_of)
        else:
            assert item.event_origin is not None
            ref = item.event_origin
            original = market.execute(
                "SELECT envelope FROM market.workflow_observation_events "
                "WHERE series_id=%s AND series_version=%s AND event_id::text=%s",
                (sid, ref.series_version, ref.event_id),
            ).fetchone()
            if original is None:
                raise store.Conflict("interrupt recovery scalar outbox missing")
            event = ObservationEvent.model_validate(original[0])
            if (
                event.origin_db != "autoaxe_market"
                or canonical_sha256(event.model_dump(mode="json")) != ref.envelope_hash
                or event.event_id != ref.event_id
                or event.series_id != sid
                or event.aggregate_id != sid
                or event.aggregate_version != ref.series_version
                or (event.payload.observation_id, event.payload.revision)
                != (ref.observation_id, ref.revision)
                or (event.source_event_at, event.available_at)
                != (ref.source_event_at, ref.available_at)
                or event.committed_at > item.as_of
            ):
                raise store.Conflict("interrupt recovery scalar original mismatch")
        outcome, outcome_hash = row[4:]
        if ordinal <= cursor:
            if outcome is None:
                raise store.Conflict("interrupt recovery consumed receipt missing outcome")
            checked_outcome = Outcome.model_validate(outcome)
            stopped = checked_outcome.result == "stopped"
            if (
                checked_outcome.model_dump(mode="json") != outcome
                or digest(checked_outcome) != outcome_hash
                or (checked_outcome.run_id, checked_outcome.ordinal, checked_outcome.receipt_hash)
                != (proof.run_id, ordinal, digest(item))
                or (stopped and checked_outcome.terminal_hash is None)
                or (not stopped and checked_outcome.terminal_hash is not None)
                or terminal
            ):
                raise store.Conflict("interrupt recovery outcome chain mismatch")
            terminal = stopped
            if stopped:
                saved = mode.execute(
                    "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
                    "WHERE run_id=%s",
                    (proof.run_id,),
                ).fetchone()
                if (
                    saved is None
                    or saved[0] != item.as_of
                    or saved[2] != checked_outcome.terminal_hash
                    or canonical_sha256(saved[1]) != saved[2]
                    or saved[1].get("interrupt_receipt_hash") != digest(item)
                ):
                    raise store.Conflict("interrupt recovery terminal proof mismatch")
        elif outcome is not None or outcome_hash is not None:
            raise store.Conflict("interrupt recovery unexpected future outcome")
        preceding, previous_receipt = item, item
    # Audit the current market head against the last proven receipt/seed.
    # A missed two-version advance remains blocked, not backfilled.
    if not terminal:
        next_multi_group_event(mode, market, proof, seed, deps)
    return end, cursor


def pending(
    mode: Connection[Any],
    proof: interrupt.Enrollment,
    now: datetime,
) -> Iterator[Receipt]:
    end, cursor, _, prior = bounds(mode, proof, read_last=False)
    if prior is not None and prior.as_of > now:
        raise store.Conflict("interrupt receipt clock regression")
    rows = mode.execute(
        "SELECT ordinal,as_of,receipt,receipt_hash FROM workflow.committed_interrupt_receipts "
        "WHERE run_id=%s AND ordinal>%s ORDER BY ordinal LIMIT %s",
        (proof.run_id, cursor, MAX_PENDING + 1),
    ).fetchall()
    if len(rows) != end - cursor:
        raise store.Conflict("interrupt receipt queue range")
    for ordinal, row in enumerate(rows, cursor + 1):
        item = checked(row, proof)
        if (
            item.ordinal != ordinal
            or item.as_of > now
            or item.previous_hash != (digest(prior) if prior else None)
            or (prior is not None and item.as_of <= prior.as_of)
        ):
            raise store.Conflict("interrupt receipt order binding")
        yield item
        prior = item


def verify_link(mode: Connection[Any], frame: interrupt.Frame) -> None:
    """An evaluated queued frame remains bound to its witnessed origin."""
    row = mode.execute(
        """SELECT r.ordinal,r.as_of,r.receipt,r.receipt_hash,
                  e.proof,e.proof_hash,o.outcome,o.outcome_hash
           FROM workflow.committed_interrupt_receipts r
           JOIN workflow.committed_interrupt_enrollments e ON e.run_id=r.run_id
           JOIN workflow.committed_interrupt_receipt_outcomes o
             ON (o.run_id,o.ordinal)=(r.run_id,r.ordinal)
           WHERE r.run_id=%s AND r.as_of=%s""",
        (frame.run_id, frame.as_of),
    ).fetchone()
    if row is None:
        raise store.Conflict("interrupt receipt frame origin missing")
    proof = interrupt.Enrollment.model_validate(row[4])
    item = checked(row[:4], proof)
    outcome = Outcome.model_validate(row[6])
    if (
        proof.model_dump(mode="json") != row[4]
        or digest(proof) != row[5]
        or (proof.approval_hash, proof.authority_hash, proof.auth_version)
        != (frame.approval_hash, frame.authority_hash, frame.auth_version)
        or digest(item) != frame.receipt_hash
        or outcome.model_dump(mode="json") != row[6]
        or digest(outcome) != row[7]
        or (outcome.run_id, outcome.ordinal, outcome.receipt_hash)
        != (item.run_id, item.ordinal, digest(item))
        or outcome.result == "stopped"
        or outcome.terminal_hash is not None
        or (not item.active and frame.reason != "unknown")
        or any(item.scalars.get(sid) != ref for sid, ref in frame.refs.items())
        or any(
            saved.model_copy(update={"speed_prior": None}) not in item.groups
            for saved in frame.groups
        )
    ):
        raise store.Conflict("interrupt receipt frame origin binding")


def resolve(
    market: Connection[Any],
    payload: store.Imported,
    seed: sequence.Frame,
    receipt: Receipt,
    now: datetime,
) -> mixed.Capture | None:
    body = sequence.normalized(seed.policies, receipt.as_of)
    policies, definitions, deps = mixed.contracts(payload, body)
    if (
        receipt.as_of > now
        or receipt.active != active_at(payload, body, receipt.as_of)
        or not receipt.scalars.keys() <= deps.keys()
    ):
        raise store.Conflict("interrupt receipt snapshot binding")
    if not receipt.active:
        return None
    if receipt.multi_group_event_witness is not None:
        pinned = multi_group_frames(receipt.groups, seed.groups)
        unique_prices: dict[str, price.PriceRef] = {}
        for frame in pinned.values():
            for pair in frame.pairs.values():
                current = pair.current
                if current.series_id in receipt.scalars:
                    raise store.Conflict("interrupt multi-group replay scalar/price overlap")
                earlier = unique_prices.get(current.series_id)
                if earlier is not None and earlier != current:
                    raise store.Conflict("interrupt multi-group replay shared source mismatch")
                unique_prices[current.series_id] = current
        if len(unique_prices) + len(receipt.scalars) > 32:
            raise store.Conflict("interrupt multi-group replay source capacity")
    if receipt.group_event_origin is not None:
        verified_group_outbox(market, receipt.group_event_origin, receipt.as_of)
    observations = []
    evidence: list[dict[str, Any]] = []
    for sid, ref in sorted(receipt.scalars.items()):
        if sid != ref.series_id:
            raise store.Conflict("interrupt receipt scalar binding")
        observations.append(sequence.scalar_value(market, ref, *deps[sid], receipt.as_of, now))
        evidence.append({**ref.model_dump(mode="json"), "reason": "ready"})
    snapshots = []
    group_status = []
    by_checksum = {g.checksum(): key for key, g in definitions.items()}
    if receipt.multi_group_event_witness is not None and (
        len(receipt.groups) != len(definitions)
        or len({g.group_checksum for g in receipt.groups}) != len(definitions)
        or receipt.scalars.keys() != deps.keys()
    ):
        raise store.Conflict("interrupt multi-group receipt full pin missing")
    seen = set()
    for frame in receipt.groups:
        key = by_checksum.get(frame.group_checksum)
        if (
            key is None
            or key in seen
            or frame.run_id != receipt.run_id
            or frame.approval_hash != seed.approval_hash
            or frame.policy != policies[key]
            or frame.request_id != "mixed-preview"
            or frame.ordinal != 1
            or frame.reason != "ready"
            or frame.discontinuity is not None
            or frame.refresh_generation is not None
            or frame.refresh_reason is not None
            or frame.speed_prior is not None
        ):
            raise store.Conflict("interrupt receipt group binding")
        seen.add(key)
        definition = definitions[key]
        snapshot = groups.resolve(
            market, definition, frame, groups.bindings(market, definition), now
        )
        assert snapshot is not None
        snapshots.append(
            snapshot.model_copy(
                update={
                    "baseline_times": {
                        i: p.baseline.source_event_at for i, p in frame.pairs.items()
                    },
                }
            )
        )
        evidence.append(frame.model_dump(mode="json"))
        group_status.append({"group_id": key[0], "version": str(key[1]), "status": "ready"})
    return mixed.Capture(
        evidence,
        observations,
        snapshots,
        {sid: "ready" if sid in receipt.scalars else "unknown" for sid in deps},
        group_status,
    )


def acknowledge(mode: Connection[Any], receipt: Receipt, clear: bool, stopped: bool) -> None:
    terminal_hash = None
    if stopped:
        row = mode.execute(
            "SELECT as_of,evidence,evidence_hash FROM workflow.committed_mixed_interrupts "
            "WHERE run_id=%s",
            (receipt.run_id,),
        ).fetchone()
        if (
            row is None
            or row[0] != receipt.as_of
            or canonical_sha256(row[1]) != row[2]
            or row[1].get("interrupt_receipt_hash") != digest(receipt)
        ):
            raise store.Conflict("interrupt receipt terminal binding")
        terminal_hash = row[2]
    outcome = Outcome(
        run_id=receipt.run_id,
        ordinal=receipt.ordinal,
        receipt_hash=digest(receipt),
        result="stopped" if stopped else "clear" if clear else "uncertain",
        terminal_hash=terminal_hash,
    )
    mode.execute(
        "INSERT INTO workflow.committed_interrupt_receipt_outcomes "
        "(run_id,ordinal,outcome,outcome_hash) VALUES (%s,%s,%s,%s)",
        (receipt.run_id, receipt.ordinal, Jsonb(outcome.model_dump(mode="json")), digest(outcome)),
    )
