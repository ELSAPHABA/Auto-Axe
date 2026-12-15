"""Observe a bodyless REST GET disconnect at a safe between-loan boundary."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextvars import ContextVar
from threading import Event

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)
_disconnect: ContextVar[Event | None] = ContextVar("bff_rest_disconnect", default=None)


async def _observe_disconnect(request: Request, disconnected: Event) -> None:
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            disconnected.set()
            return
        # Do not drain an unexpected request body. The monitored routes
        # accept no body, and only explicitly bodyless GETs enter this path.
        if message["type"] != "http.request" or message.get("body") or message.get("more_body"):
            return


async def watch_rest_disconnect(request: Request) -> AsyncIterator[None]:
    """Function-scoped dependency: sole receive consumer until route returns.

    End the watcher before response sending. Never abandon or cancel a
    synchronous DB worker, its transaction, or its pool loan.
    """
    if (
        request.method != "GET"
        or any(value != "0" for value in request.headers.getlist("content-length"))
        or "transfer-encoding" in request.headers
        or "expect" in request.headers
    ):
        yield
        return
    disconnected = Event()
    request.state.bff_rest_disconnected = disconnected
    watcher = asyncio.create_task(_observe_disconnect(request, disconnected))
    token = _disconnect.set(disconnected)
    try:
        yield
    finally:
        _disconnect.reset(token)
        watcher.cancel()
        # gather consumes cancellation of the child without swallowing a
        # cancellation of the owning request. No receiver survives teardown.
        (result,) = await asyncio.gather(watcher, return_exceptions=True)
        if isinstance(result, Exception):
            logger.warning("REST disconnect observation unavailable")


def stop_before_market() -> None:
    # AnyIO copies the request context to its synchronous worker. Calls
    # outside these REST dependencies (including SSE polling) have no event.
    disconnected = _disconnect.get()
    if disconnected is not None and disconnected.is_set():
        # The identity transaction and its loan must already be returned.
        # This response is discarded by the disconnected transport.
        raise HTTPException(503, "request disconnected")
