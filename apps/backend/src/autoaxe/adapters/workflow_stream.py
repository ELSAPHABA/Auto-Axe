"""Bounded, authorization-rechecked workflow view stream; not an execution channel."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from threading import BoundedSemaphore
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from autoaxe.adapters.authorized_dashboard import sse_event

_connections = BoundedSemaphore(8)
POLL_SECONDS = 2
MAX_POLLS = 450


@dataclass(frozen=True)
class View:
    authority: tuple[str, int]
    as_of: str
    data: dict[str, Any]


def frame(name: str, seq: int, view: View) -> str:
    data: dict[str, object] = {
        "schema_version": 1,
        "mode": "DRY_RUN",
        "sequence": seq,
        "as_of": view.as_of,
    }
    if name != "heartbeat":
        data["data"] = view.data
    if name == "workflow.delta":
        data["base_sequence"] = seq - 1
    return sse_event(name, data)


async def stream_views(
    request: Request, read: Callable[[], View], initial: View
) -> AsyncIterator[str]:
    previous = initial
    seq = 0
    yield frame("workflow.snapshot", seq, initial)
    for _ in range(MAX_POLLS):
        if await request.is_disconnected():
            return
        await asyncio.sleep(POLL_SECONDS)
        if await request.is_disconnected():
            return
        try:
            current = await run_in_threadpool(read)
        except HTTPException:
            yield sse_event("resync", {"reason": "authority_unavailable"})
            return
        if current.authority != initial.authority:
            yield sse_event("resync", {"reason": "authorization_changed"})
            return
        if current.data != previous.data:
            seq += 1
            yield frame("workflow.delta", seq, current)
        else:
            yield frame("heartbeat", seq, current)
        previous = current


class CapacityResponse(StreamingResponse):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            _connections.release()


async def open_stream(request: Request, read: Callable[[], View]) -> StreamingResponse:
    if not _connections.acquire(blocking=False):
        raise HTTPException(503, "workflow stream capacity reached")
    try:
        initial = await run_in_threadpool(read)
    except BaseException:
        _connections.release()
        raise
    return CapacityResponse(
        stream_views(request, read, initial),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
