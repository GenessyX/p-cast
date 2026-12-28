from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from p_cast import status

if TYPE_CHECKING:
    from starlette.types import Message

    from tests.helpers import Runtime


async def test_status_and_live_events(runtime: Runtime) -> None:
    async with runtime.start(), asyncio.timeout(5):
        incoming: asyncio.Queue[Message] = asyncio.Queue()
        outgoing: asyncio.Queue[Message] = asyncio.Queue()
        incoming.put_nowait({"type": "websocket.connect"})
        socket = asyncio.create_task(
            runtime.app({"type": "websocket", "path": "/events", "headers": []}, incoming.get, outgoing.put)
        )
        try:
            assert (await outgoing.get())["type"] == "websocket.accept"
            initial = json.loads((await outgoing.get())["text"])
            assert initial["type"] == "status"
            assert initial["status"]["events"][-1]["code"] == "started"

            await runtime.select("a_cast")
            event = json.loads((await outgoing.get())["text"])["event"]
            assert event["code"] == "activated"
            assert event["args"]["app"] == "Test Player"
            while True:
                update = json.loads((await outgoing.get())["text"])
                if update["type"] == "status":
                    break
            assert update["status"]["stream"]["sink_name"] == "a_cast"
        finally:
            incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
            await socket

        scope = {"type": "http", "method": "GET", "path": "/status", "headers": [], "asgi": {"spec_version": "2.4"}}
        await runtime.app(scope, incoming.get, outgoing.put)
        assert (await outgoing.get())["status"] == 200
        snapshot = json.loads((await outgoing.get())["body"])
        assert snapshot["stream"]["source_app"] == "Test Player"
        assert snapshot["stream"]["last_segment_at"] is None
        assert event in snapshot["events"]


async def test_only_sustained_buffering_interrupts_playing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(status, "_BUFFERING_GRACE", 0.01)
    tracker = status.StatusTracker()
    tracker.set_phase("a_cast", "loading")
    tracker.player_state("a_cast", "BUFFERING", 6)
    assert tracker.phase_of("a_cast") == "buffering"
    tracker.player_state("a_cast", "PLAYING", 6)
    tracker.player_state("a_cast", "BUFFERING", 6)
    assert tracker.phase_of("a_cast") == "playing"
    tracker.player_state("a_cast", "PLAYING", 6)
    await asyncio.sleep(0.03)
    assert tracker.phase_of("a_cast") == "playing"
    assert len(tracker.snapshot()["events"]) == 1

    tracker.player_state("a_cast", "BUFFERING", 6)
    await asyncio.sleep(0.03)
    device = tracker.snapshot()["devices"][0]
    assert device["phase"] == "buffering"
    assert device["deadline"] - device["since"] == pytest.approx(5.99)
    assert device["buffering_last_minute"] == 2
