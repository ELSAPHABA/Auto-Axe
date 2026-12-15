"""Explicitly authorized, bounded BLS Public Data API v1 collection.

This is a transport adapter shared by the scheduled and explicit poll paths,
not permission to operate: the caller must verify and record source rights
before each request and before the resulting database transaction.
"""

import hashlib
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx

from autoaxe.adapters.macro_sources import BLS_IDS, parse_bls_actual
from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.types import utc_datetime

BLS_ENDPOINT = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
MAX_RESPONSE_BYTES = 262_144
MAX_SERIES = 3


class OfficialSourceError(RuntimeError):
    """Retriable and non-retriable provider failures both fail closed."""

    def __init__(
        self, message: str, *, status: int | None = None, retry_header: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_header = retry_header


def collect_bls_v1(
    client: httpx.Client,
    *,
    authorize: Callable[[], None],
    series_ids: tuple[str, ...],
    received_at: datetime | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[EventRevision]:
    """Perform one v1 POST with no redirects, proxy fallback or token.

    The caller supplies a dedicated HTTPS client with trust_env=False and
    follow_redirects=False; we enforce both invariants here as defense in depth.
    """
    if not series_ids or len(series_ids) > MAX_SERIES or len(set(series_ids)) != len(series_ids):
        raise ValueError("invalid BLS series selection")
    if any(series not in BLS_IDS for series in series_ids):
        raise ValueError("unknown BLS series")
    if client.follow_redirects or client.trust_env:
        raise ValueError("BLS transport must disable redirects and environment proxies")
    authorize()
    try:
        with client.stream(
            "POST",
            BLS_ENDPOINT,
            json={"seriesid": list(series_ids)},
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "User-Agent": "Auto-Axe/0.1 public BLS client",
            },
            follow_redirects=False,
            timeout=httpx.Timeout(10.0),
        ) as response:
            if response.status_code in (401, 403, 429):
                raise OfficialSourceError(
                    f"BLS access denied or throttled: {response.status_code}",
                    status=response.status_code,
                    retry_header=response.headers.get("retry-after"),
                )
            if response.status_code != 200:
                raise OfficialSourceError(
                    f"BLS unavailable: {response.status_code}",
                    status=response.status_code,
                    retry_header=response.headers.get("retry-after"),
                )
            content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
            if content_type != "application/json":
                raise OfficialSourceError("BLS response is not JSON")
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise OfficialSourceError("unexpected BLS content encoding")
            length = response.headers.get("content-length")
            if length:
                if not length.isdecimal():
                    raise OfficialSourceError("invalid BLS content length")
                if int(length) > MAX_RESPONSE_BYTES:
                    raise OfficialSourceError("BLS body exceeds limit")
            parts: list[bytes] = []
            size = 0
            for part in response.iter_bytes():
                size += len(part)
                if size > MAX_RESPONSE_BYTES:
                    raise OfficialSourceError("BLS streaming body exceeds limit")
                parts.append(part)
            raw = b"".join(parts)
    except httpx.HTTPError as exc:
        raise OfficialSourceError("BLS transport unavailable") from exc
    authorize()  # Permission changes during an in-flight request fence the result.
    try:
        payload: dict[str, Any] = strict_json(raw.decode("utf-8", errors="strict"))
        if not isinstance(payload, dict):
            raise ValueError("invalid BLS JSON root")
        captured = utc_datetime(received_at or clock())
        events = parse_bls_actual(payload, captured)
        returned = {event.event_key.split(":", 1)[0] for event in events}
        requested = {BLS_IDS[item][0] for item in series_ids}
        if not events or returned != requested:
            raise ValueError("BLS returned incomplete or unexpected series")
        digest = hashlib.sha256(raw).hexdigest()
        return [replace(event, response_sha256=digest) for event in events]
    except (ValueError, TypeError, KeyError) as exc:
        raise OfficialSourceError("invalid BLS release payload") from exc
