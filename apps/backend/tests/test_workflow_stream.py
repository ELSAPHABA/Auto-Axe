"""Connection-local sequence, revocation and bounded stream admission."""

import asyncio
import json
from typing import cast

import pytest
from fastapi import HTTPException, Request

from autoaxe.adapters import workflow_stream as stream


class Connected:
    async def is_disconnected(self):
        return False


def view(value=0, authority=("session", 1)):
    return stream.View(authority, "2026-11-29T00:00:00Z", {"evaluation_seq": value})


def decode(frame):
    name, data, *_ = frame.splitlines()
    return name.removeprefix("event: "), json.loads(data.removeprefix("data: "))


def test_snapshot_delta_heartbeat_and_authority_change(monkeypatch):
    monkeypatch.setattr(stream, "POLL_SECONDS", 0)
    monkeypatch.setattr(stream, "MAX_POLLS", 8)
    values = iter([view(), view(2), view(2), view(3, ("session", 2))])

    async def run():
        return [
            decode(f)
            async for f in stream.stream_views(
                cast(Request, Connected()), lambda: next(values), view()
            )
        ]

    messages = asyncio.run(run())
    assert [m[0] for m in messages] == [
        "workflow.snapshot",
        "heartbeat",
        "workflow.delta",
        "heartbeat",
        "resync",
    ]
    assert messages[2][1]["base_sequence"] == 0
    assert messages[2][1]["sequence"] == 1
    assert messages[2][1]["data"] == {"evaluation_seq": 2}
    assert messages[-1][1] == {"reason": "authorization_changed"}


def test_authority_error_has_no_snapshot_and_admission_releases(monkeypatch):
    monkeypatch.setattr(stream, "POLL_SECONDS", 0)

    def denied():
        raise HTTPException(401)

    async def run():
        for _ in range(10):
            with pytest.raises(HTTPException) as exc:
                await stream.open_stream(cast(Request, Connected()), denied)
            assert exc.value.status_code == 401
        return [
            decode(f) async for f in stream.stream_views(cast(Request, Connected()), denied, view())
        ]

    messages = asyncio.run(run())
    assert messages[-1] == ("resync", {"reason": "authority_unavailable"})
