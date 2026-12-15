"""Approved periodic document capture into an immutable review inbox."""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.adapters.official_documents import (
    HTML,
    DocumentCapture,
    _get_bytes,
    capture_boe_discovered,
    capture_boj,
    capture_nvda_ir,
    capture_policy_document,
    capture_sec_ref,
    discover_boj,
    discover_sec,
)
from autoaxe.application.document_fetch import capture_once
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.issuer_discovery import IR_INDEX_URL, is_ir_document, parse_ir_index
from autoaxe.domain.policy_decision_scope import NEW_SOURCES, validate_decision_url
from autoaxe.domain.policy_discovery import (
    POLICY_INDEX_URLS,
    is_policy_document,
    parse_boe_news_index,
    parse_policy_index,
)
from autoaxe.domain.reviewed_documents import CompanyGuidance, boj_date, validate_ir_url
from autoaxe.infrastructure.document_store import candidate_payload, source_of
from autoaxe.infrastructure.event_store import require_event_permission
from autoaxe.infrastructure.market_store import PermissionDenied, verify_connection


@dataclass(frozen=True)
class Scan:
    scope: str
    capture: DocumentCapture | None


DISCOVERY_SOURCES = (*NEW_SOURCES, "nvda_ir")
RSS_MEDIA = ("application/rss+xml", "application/xml", "text/xml", *HTML)


def _discovery_index(
    client: httpx.Client,
    source: str,
    permit: Callable[[], None],
) -> bytes:
    """Only the reviewed, fixed index endpoints; no arbitrary URL traversal."""
    url = IR_INDEX_URL if source == "nvda_ir" else POLICY_INDEX_URLS[source]
    media = RSS_MEDIA if source in ("nvda_ir", "ecb", "boe") else HTML
    return _get_bytes(client, url, media, permit, "Auto-Axe/0.1 educational collector")


def parse_policy_plan(payload: object) -> dict[str, tuple[tuple[date, str], ...]]:
    """Operator-reviewed exact document identities, not inferred release calendars."""
    if not isinstance(payload, list) or not 1 <= len(payload) <= 96:
        raise ValueError("invalid policy document plan size")
    entries: dict[str, list[tuple[date, str]]] = {}
    for item in payload:
        if not isinstance(item, dict) or set(item) != {"source", "decision_date", "url"}:
            raise ValueError("invalid policy document plan entry")
        source, raw_day, url = item["source"], item["decision_date"], item["url"]
        if not all(isinstance(value, str) for value in (source, raw_day, url)):
            raise ValueError("invalid policy document plan entry")
        if source not in NEW_SOURCES:
            raise ValueError("unsupported policy document source")
        day = date.fromisoformat(raw_day)
        if day.isoformat() != raw_day:
            raise ValueError("noncanonical decision date")
        validate_decision_url(source, url, day)
        group = entries.setdefault(source, [])
        if len(group) >= 32 or any(day == old_day or url == old_url for old_day, old_url in group):
            raise ValueError("duplicate or oversized policy document scope")
        group.append((day, url))
    return {source: tuple(sorted(group, reverse=True)) for source, group in entries.items()}


def next_scope(scopes: tuple[str, ...], previous: str | None) -> str:
    if not scopes:
        raise ValueError("empty document scan scopes")
    if previous not in scopes:
        return scopes[0]
    return scopes[(scopes.index(previous) + 1) % len(scopes)]


def parse_ir_plan(payload: object) -> tuple[str, ...]:
    """A reviewed, ordered list of already published exact issuer URLs."""
    if not isinstance(payload, list) or not 1 <= len(payload) <= 32:
        raise ValueError("invalid issuer plan size")
    urls: list[str] = []
    for url in payload:
        if not isinstance(url, str) or url in urls:
            raise ValueError("invalid or duplicate issuer URL")
        validate_ir_url(url)
        urls.append(url)
    return tuple(urls)


def _seen(conn: Connection[Any], source: str, version: int, keys: list[str]) -> set[str]:
    rows = conn.execute(
        """SELECT DISTINCT document_key FROM ops.official_document_inbox
           WHERE source_id=%s AND permission_version=%s AND document_key=ANY(%s)""",
        (source, version, keys),
    ).fetchall()
    return {str(row[0]) for row in rows}


def _revision_scope(url: str) -> str:
    return "revision:" + hashlib.sha256(url.encode()).hexdigest()


def _next_revision_url(conn: Connection[Any], source: str, urls: tuple[str, ...]) -> str:
    """Rotate only over canonical identities in the current validated index."""
    by_scope = {_revision_scope(url): url for url in urls}
    previous = conn.execute(
        "SELECT last_scope FROM ops.official_document_scan_cursor WHERE source_id=%s",
        (source,),
    ).fetchone()
    return by_scope[next_scope(tuple(by_scope), str(previous[0]) if previous else None)]


def _revision_scan(conn: Connection[Any], item: DocumentCapture, version: int) -> Scan:
    """Preserve immutable historical captures; identical evidence is not a new revision."""
    existing = conn.execute(
        """SELECT 1 FROM ops.official_document_inbox
           WHERE source_id=%s AND permission_version=%s AND document_key=%s
             AND source_url=%s AND raw_sha256=%s LIMIT 1""",
        (item.source_id, version, item.document_key, item.source_url, item.raw_sha256),
    ).fetchone()
    return Scan(_revision_scope(item.source_url), None if existing else item)


def _scan_boe_news(
    conn: Connection[Any],
    client: httpx.Client,
    version: int,
    now: datetime,
    permit: Callable[[], None],
    clock: Callable[[], datetime],
    *,
    recheck_revisions: bool,
) -> Scan:
    """URL-first discovery; day identity is established by the one body GET."""
    raw = _discovery_index(client, "boe", permit)
    try:
        urls = parse_boe_news_index(raw, now)
    except (ValueError, UnicodeError) as exc:
        raise OfficialSourceError("BoE news discovery index contract changed") from exc
    if not urls:
        return Scan(str(now.year), None)
    rows = conn.execute(
        """SELECT DISTINCT document_key,source_url FROM ops.official_document_inbox
           WHERE source_id='boe' AND permission_version=%s
             AND (source_url=ANY(%s) OR document_key IN (
               SELECT document_key FROM ops.official_document_inbox
               WHERE source_id='boe' AND permission_version=%s AND source_url=ANY(%s)
             ))""",
        (version, list(urls), version, list(urls)),
    ).fetchall()
    seen = {url: key for key, url in rows}
    by_day = {key: url for key, url in rows}
    if len(seen) != len(rows) or len(by_day) != len(rows):
        raise OfficialSourceError("conflicting policy document identity")
    url = next((candidate for candidate in urls if candidate not in seen), None)
    revision = url is None and recheck_revisions
    if url is None:
        if not revision:
            return Scan(str(now.year), None)
        url = _next_revision_url(conn, "boe", urls)
    item = capture_boe_discovered(client, url, permit, clock=clock)
    day = date.fromisoformat(item.document_key)
    if day > now.date():
        raise OfficialSourceError("BoE document identity mismatch")
    conflicts = conn.execute(
        """SELECT DISTINCT document_key,source_url FROM ops.official_document_inbox
           WHERE source_id='boe' AND permission_version=%s
             AND (document_key=%s OR source_url=%s)""",
        (version, item.document_key, url),
    ).fetchall()
    if any((key, old_url) != (item.document_key, url) for key, old_url in conflicts):
        raise OfficialSourceError("conflicting policy document identity")
    if revision:
        return _revision_scan(conn, item, version)
    return Scan(str(day.year), item)


def save_scan(conn: Connection[Any], source: str, scan: Scan, version: int) -> None:
    """Called inside the source lock/permission fence, never publishes values."""
    if require_event_permission(conn, source) != version:
        raise PermissionDenied("document grant changed")
    item = scan.capture
    if item is not None:
        if item.source_id != source or not re.fullmatch(r"[a-f0-9]{64}", item.raw_sha256):
            raise ValueError("invalid document capture")
        if source in NEW_SOURCES:
            day = date.fromisoformat(item.document_key)
            validate_decision_url(source, item.source_url, day)
            if day.isoformat() != item.document_key or day > item.captured_at.date():
                raise ValueError("invalid decision capture date")
            if item.candidate is not None or item.parse_status != "review_required":
                raise ValueError("policy capture requires independent review")
        if source == "nvda_ir":
            validate_ir_url(item.source_url)
            if (
                item.document_key != hashlib.sha256(item.source_url.encode()).hexdigest()
                or item.candidate is not None
                or item.parse_status != "review_required"
            ):
                raise ValueError("invalid issuer capture")
        payload = candidate_payload(item.candidate) if item.candidate else None
        if item.candidate is not None and (
            source_of(item.candidate) != source
            or item.candidate.source_url != item.source_url
            or item.candidate.first_seen_at != item.captured_at
            or item.candidate.document_sha256 != hashlib.sha256(item.text.encode()).hexdigest()
        ):
            raise ValueError("document candidate does not match rendered evidence")
        if isinstance(item.candidate, CompanyGuidance) and (
            item.document_key != f"{item.candidate.cik}:{item.candidate.accession}"
            or item.candidate.capture_id is not None
        ):
            raise ValueError("SEC capture identity mismatch")
        conn.execute(
            """INSERT INTO ops.official_document_inbox
               (id,source_id,document_key,source_url,raw_sha256,rendered_text,
                captured_at,permission_version,parse_status,candidate,candidate_hash)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT(source_id,document_key,source_url,raw_sha256,permission_version)
               DO NOTHING""",
            (
                str(uuid4()),
                source,
                item.document_key,
                item.source_url,
                item.raw_sha256,
                item.text,
                item.captured_at,
                version,
                item.parse_status,
                Jsonb(payload) if payload else None,
                canonical_sha256(payload) if payload else None,
            ),
        )
    conn.execute(
        """INSERT INTO ops.official_document_scan_cursor(source_id,last_scope)
           VALUES(%s,%s) ON CONFLICT(source_id) DO UPDATE SET
           last_scope=EXCLUDED.last_scope,checked_at=clock_timestamp()""",
        (source, scan.scope),
    )


def capture_policy_once(
    dsn: str,
    client: httpx.Client,
    source: str,
    url: str,
    day: date,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Scan:
    """Explicit approved one-shot intake; same durable slot and inbox as BOJ."""
    validate_decision_url(source, url, day)
    if day > clock().date():
        raise ValueError("future policy decision")
    return capture_once(
        dsn,
        source,
        lambda permit: Scan(
            str(day.year), capture_policy_document(client, source, url, day, permit, clock=clock)
        ),
        persist=lambda conn, result, version: save_scan(conn, source, result, version),
    )


def capture_ir_once(
    dsn: str,
    client: httpx.Client,
    url: str,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Scan:
    validate_ir_url(url)
    return capture_once(
        dsn,
        "nvda_ir",
        lambda permit: Scan("NVDA", capture_nvda_ir(client, url, permit, clock=clock)),
        persist=lambda conn, result, version: save_scan(conn, "nvda_ir", result, version),
    )


def scan_once(
    dsn: str,
    client: httpx.Client,
    source: str,
    *,
    ciks: tuple[str, ...] = (),
    contact: str = "",
    policy_plan: tuple[tuple[date, str], ...] = (),
    ir_plan: tuple[str, ...] = (),
    automatic: bool = False,
    recheck_revisions: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Scan:
    """One bounded scan per reserved source slot, rotating SEC issuers durably."""
    if source not in ("boj", "sec_edgar", "nvda_ir", *NEW_SOURCES):
        raise ValueError("unsupported document source")
    if automatic and source not in DISCOVERY_SOURCES:
        raise ValueError("automatic discovery not applicable")
    if recheck_revisions and not automatic:
        raise ValueError("revision recheck requires automatic discovery")
    if automatic and (policy_plan or ir_plan):
        raise ValueError("explicit plan and automatic discovery are exclusive")
    if source == "nvda_ir" and not automatic:
        ir_plan = parse_ir_plan(list(ir_plan))
    elif ir_plan:
        raise ValueError("issuer plan not applicable")
    if source in NEW_SOURCES and not automatic:
        policy_plan = parse_policy_plan(
            [
                {"source": source, "decision_date": day.isoformat(), "url": url}
                for day, url in policy_plan
            ]
        )[source]
    elif policy_plan:
        raise ValueError("policy plan not applicable")
    if source == "sec_edgar" and (
        not 1 <= len(ciks) <= 32
        or len(set(ciks)) != len(ciks)
        or any(not re.fullmatch(r"\d{10}", cik) or not int(cik) for cik in ciks)
    ):
        raise ValueError("configure 1 to 32 unique SEC CIKs")

    def fetch(permit: Callable[[], None]) -> Scan:
        permit()
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            verify_connection(conn, write=True)
            version = require_event_permission(conn, source)
            now = clock()
            if source == "boe" and automatic:
                return _scan_boe_news(
                    conn,
                    client,
                    version,
                    now,
                    permit,
                    clock,
                    recheck_revisions=recheck_revisions,
                )
            if source == "nvda_ir":
                urls = ir_plan
                if automatic:
                    raw = _discovery_index(client, source, permit)
                    try:
                        urls = parse_ir_index(raw)
                    except (ValueError, UnicodeError) as exc:
                        raise OfficialSourceError(
                            "issuer discovery index contract changed"
                        ) from exc
                keys = {hashlib.sha256(url.encode()).hexdigest(): url for url in urls}
                seen = _seen(conn, source, version, list(keys))
                for key, url in keys.items():
                    if key not in seen:
                        item = capture_nvda_ir(client, url, permit, clock=clock)
                        if automatic and not is_ir_document(item.text, url):
                            raise OfficialSourceError("issuer document identity mismatch")
                        return Scan("NVDA", item)
                if recheck_revisions and urls:
                    url = _next_revision_url(conn, source, urls)
                    item = capture_nvda_ir(client, url, permit, clock=clock)
                    if not is_ir_document(item.text, url):
                        raise OfficialSourceError("issuer document identity mismatch")
                    return _revision_scan(conn, item, version)
                return Scan("NVDA", None)
            if source in NEW_SOURCES:
                selected_plan = policy_plan
                if automatic:
                    raw = _discovery_index(client, source, permit)
                    try:
                        selected_plan = parse_policy_index(source, raw, now)
                    except (ValueError, UnicodeError) as exc:
                        raise OfficialSourceError(
                            "policy discovery index contract changed"
                        ) from exc
                due_plan = [(day, url) for day, url in selected_plan if day <= now.date()]
                rows = conn.execute(
                    """SELECT DISTINCT document_key,source_url FROM ops.official_document_inbox
                       WHERE source_id=%s AND permission_version=%s
                         AND (document_key=ANY(%s) OR (%s AND source_url=ANY(%s)))""",
                    (
                        source,
                        version,
                        [day.isoformat() for day, _ in due_plan],
                        automatic,
                        [url for _, url in due_plan],
                    ),
                ).fetchall()
                seen_pairs = {(row[0], row[1]) for row in rows}
                if automatic and any(
                    (old_day == day.isoformat()) != (old_url == url)
                    for day, url in due_plan
                    for old_day, old_url in seen_pairs
                ):
                    raise OfficialSourceError("conflicting policy document identity")
                for day, url in due_plan:
                    if (day.isoformat(), url) not in seen_pairs:
                        item = capture_policy_document(
                            client, source, url, day, permit, clock=clock
                        )
                        if automatic and not is_policy_document(source, item.text, url, day):
                            raise OfficialSourceError("policy document identity mismatch")
                        return Scan(str(day.year), item)
                if recheck_revisions and due_plan:
                    days = {url: day for day, url in due_plan}
                    url = _next_revision_url(conn, source, tuple(days))
                    day = days[url]
                    item = capture_policy_document(client, source, url, day, permit, clock=clock)
                    if not is_policy_document(source, item.text, url, day):
                        raise OfficialSourceError("policy document identity mismatch")
                    return _revision_scan(conn, item, version)
                return Scan(str(now.year), None)
            if source == "boj":
                year = now.year
                links = discover_boj(client, year, permit, clock=clock)
                # Prefer HTML over PDF of the same statement when both exist.
                selected: dict[str, str] = {}
                for url in links:
                    key = boj_date(url).isoformat()
                    if boj_date(url) <= now.date() and (
                        key not in selected or url.endswith(".htm")
                    ):
                        selected[key] = url
                seen = _seen(conn, source, version, list(selected))
                pending = sorted(set(selected) - seen, reverse=True)
                if not pending:
                    return Scan(str(year), None)
                return Scan(
                    str(year), capture_boj(client, selected[pending[0]], permit, clock=clock)
                )
            previous = conn.execute(
                "SELECT last_scope FROM ops.official_document_scan_cursor WHERE source_id=%s",
                (source,),
            ).fetchone()
            cik = next_scope(ciks, str(previous[0]) if previous else None)
            refs = [
                row
                for row in discover_sec(client, cik, contact, permit)
                if now - timedelta(days=90) <= datetime.fromisoformat(row["accepted_at"]) <= now
            ]
            refs.sort(key=lambda row: (row["accepted_at"], row["accession"]), reverse=True)
            seen = _seen(conn, source, version, [f"{cik}:{row['accession']}" for row in refs])
            for row in refs:
                if f"{cik}:{row['accession']}" not in seen:
                    return Scan(
                        cik, capture_sec_ref(client, cik, row, contact, permit, clock=clock)
                    )
            return Scan(cik, None)

    return capture_once(
        dsn,
        source,
        fetch,
        persist=lambda conn, result, version: save_scan(conn, source, result, version),
    )
