import asyncio
import platform
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pulsectl
import pytest
from pychromecast.config import APP_BACKDROP, APP_MEDIA_RECEIVER
from pychromecast.controllers.media import STREAM_TYPE_LIVE
from pychromecast.socket_client import CONNECTION_STATUS_LOST
from starlette.routing import Mount

from p_cast import app, device
from tests.helpers import Runtime


async def test_switch_during_reconnect_keeps_only_selected_stream(runtime: Runtime) -> None:
    async with runtime.start():
        await runtime.select("a_cast")
        monitor = runtime.app.state.monitor
        old_cast = runtime.app.state.active_controller.cast
        recover = old_cast.media_controller.register_status_listener.call_args.args[0]._on_recover
        connecting, release, switching = asyncio.Event(), asyncio.Event(), asyncio.Event()
        waits = 0

        async def wait_for_cast() -> None:
            nonlocal waits
            waits += 1
            # The health probe succeeds; hold the subsequent reconnect open.
            if waits == 2:
                connecting.set()
                await release.wait()

        deactivate = monitor._on_deactivate

        async def observe_switch(sink_name: str) -> None:
            switching.set()
            await deactivate(sink_name)

        monitor._on_deactivate = observe_switch
        runtime.waits[UUID(int=1)] = wait_for_cast
        runtime.addresses[UUID(int=1)] = ("192.0.2.30", 8009)
        reconnect = asyncio.create_task(runtime.update(UUID(int=1)))
        await asyncio.wait_for(connecting.wait(), timeout=5)
        switch = asyncio.create_task(runtime.select("b_cast"))
        await asyncio.wait_for(switching.wait(), timeout=5)
        # Let the switch advance if serialization has been broken.
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(asyncio.gather(reconnect, switch), timeout=5)

        assert monitor.active_sink == "b_cast"
        assert runtime.app.state.active_controller.sink_name == "b_cast"
        assert sum(p.returncode is None for p in runtime.encoders) == 1
        assert [r.path for r in runtime.app.routes if isinstance(r, Mount)].count("/stream") == 1
        encoders = len(runtime.encoders)
        await recover("a_cast")
        await deactivate("a_cast")
        assert runtime.app.state.active_controller.sink_name == "b_cast"
        assert len(runtime.encoders) == encoders


@pytest.mark.parametrize("failure", ["unavailable", "pulse_error"])
async def test_failed_activation_can_retry(runtime: Runtime, failure: str, tmp_path: Path) -> None:
    async with runtime.start():
        controller = runtime.app.state.controllers["a_cast"]
        pulse = runtime.pulses["p-cast-a_cast"]
        lookup = pulse.get_sink_by_name.side_effect
        if failure == "unavailable":
            controller.available = False
        else:
            pulse.get_sink_by_name.side_effect = OSError("PulseAudio disconnected")
        await runtime.select("a_cast")
        assert runtime.app.state.monitor.active_sink is None
        assert runtime.app.state.active_controller is None
        assert not runtime.encoders
        assert not list(tmp_path.iterdir())  # noqa: ASYNC240 - local test directory

        controller.available = True
        pulse.get_sink_by_name.side_effect = lookup
        await runtime.select("a_cast")
        cast = controller.cast
        await runtime.until(lambda: cast.media_controller.play_media.called)
        assert runtime.app.state.monitor.active_sink == "a_cast"
        assert runtime.app.state.active_controller is controller


@pytest.mark.parametrize(
    ("host", "restarts"),
    [("192.0.2.30", True), ("::ffff:c000:20a", False), ("[::ffff:c000:20a]", False)],
)
async def test_address_update_preserves_sink(runtime: Runtime, host: str, *, restarts: bool) -> None:
    async with runtime.start():
        await runtime.select("a_cast")
        sink = runtime.sinks["a_cast"]
        runtime.addresses[UUID(int=1)] = (host, 8009)
        await runtime.update(UUID(int=1))
        assert runtime.sinks["a_cast"] is sink
        assert runtime.app.state.active_controller.sink_name == "a_cast"
        assert len(runtime.encoders) == (2 if restarts else 1)
        runtime.pulses["p-cast-a_cast"].module_unload.assert_not_called()


@pytest.mark.parametrize("app_id", [None, APP_BACKDROP, APP_MEDIA_RECEIVER, "705D30C6"])
async def test_subscription_quits_foreign_app_and_loads_live_stream(runtime: Runtime, app_id: str | None) -> None:
    runtime.app_ids[UUID(int=1)] = app_id
    async with runtime.start():
        await runtime.select("a_cast")
        cast = runtime.app.state.active_controller.cast
        await runtime.until(lambda: cast.media_controller.play_media.called)
        cast.media_controller.play_media.assert_called_once_with(
            "http://192.0.2.1:3000/stream/index.m3u8",
            content_type="application/vnd.apple.mpegurl",
            title=f"p-cast stream from {platform.node()}",
            stream_type=STREAM_TYPE_LIVE,
            media_info={"hlsSegmentFormat": "ts_aac"},
        )
        if app_id == "705D30C6":
            cast.quit_app.assert_called_once()
            calls = [call[0] for call in cast.mock_calls]
            assert calls.index("quit_app") < calls.index("media_controller.play_media")
        else:
            cast.quit_app.assert_not_called()


async def test_encoder_exit_recovers_without_cancelling_its_watcher(
    runtime: Runtime, caplog: pytest.LogCaptureFixture
) -> None:
    async with runtime.start():
        await runtime.select("a_cast")
        cast = runtime.app.state.active_controller.cast
        await runtime.until(lambda: cast.media_controller.play_media.called)
        watcher = next(
            t for t in asyncio.all_tasks() if (coro := t.get_coro()) is not None and coro.__name__ == "watch_ffmpeg"
        )
        encoder = runtime.encoders[0]
        directory = Path(encoder.command[-1]).parent
        encoder.finish(1, b"encoder lost its audio input\n")
        await asyncio.wait_for(asyncio.shield(watcher), timeout=5)
        cast = runtime.app.state.active_controller.cast
        await runtime.until(lambda: cast.media_controller.play_media.called)
        assert not watcher.cancelled()
        assert not directory.exists()
        assert len(runtime.encoders) == 2
        assert sum(p.returncode is None for p in runtime.encoders) == 1
        assert "encoder lost its audio input" in caplog.text


async def test_normal_teardown_cleans_resources_without_restarting(runtime: Runtime) -> None:
    async with runtime.start():
        await runtime.select("a_cast")
        controller = runtime.app.state.active_controller
        await runtime.until(lambda: controller.cast.media_controller.play_media.called)
        watchers = [
            t for t in asyncio.all_tasks() if (coro := t.get_coro()) is not None and coro.__name__ == "watch_ffmpeg"
        ]
        directory = Path(runtime.encoders[0].command[-1]).parent
        await runtime.app.state.monitor._on_deactivate("a_cast")
        await asyncio.wait_for(asyncio.gather(*watchers, return_exceptions=True), timeout=5)
        assert runtime.app.state.active_controller is None
        assert all(p.returncode is not None for p in runtime.encoders)
        assert len(runtime.encoders) == 1
        assert "/stream" not in [r.path for r in runtime.app.routes if isinstance(r, Mount)]
        assert not directory.exists()
        controller.cast.media_controller.stop.assert_called_once_with(timeout=1.0)


@pytest.mark.parametrize("failure", ["disconnect", "activation", "health_check"])
async def test_sink_recovers_without_mdns_update(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    monkeypatch.setattr(app, "_RECONNECT_DELAYS", (0,))
    probe = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(app, "_tcp_probe", probe)
    device_id = UUID(int=1)
    async with runtime.start():
        original = runtime.sinks["a_cast"]
        if failure == "disconnect":
            await runtime.select("a_cast")
            cast = runtime.app.state.active_controller.cast
            listener = cast.register_connection_listener.call_args.args[0]
            listener.new_connection_status(SimpleNamespace(status=CONNECTION_STATUS_LOST))
        else:

            def unreachable() -> None:
                runtime.casts[-1].status = None
                del runtime.waits[device_id]

            runtime.waits[device_id] = unreachable
            if failure == "activation":
                await runtime.select("a_cast")
            else:
                await runtime.update(device_id)

        await runtime.until(lambda: "a_cast" in runtime.sinks and runtime.sinks["a_cast"] is not original)
        assert probe.await_count == 2
        await runtime.select("a_cast")
        assert runtime.app.state.active_controller.sink_name == "a_cast"


async def test_audio_returning_during_teardown_restarts_playback(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(device, "_DEACTIVATION_GRACE", 0)
    stopping = asyncio.Event()
    release = asyncio.Event()

    async def slow_stop(**_kwargs: object) -> None:
        stopping.set()
        await release.wait()

    async with runtime.start():
        await runtime.select("a_cast")
        old_cast = runtime.app.state.active_controller.cast
        old_cast.media_controller.stop.side_effect = slow_stop
        source = runtime.inputs.pop()
        runtime.pulses["p-cast-monitor"].events.put_nowait(
            SimpleNamespace(index=source.index, t=pulsectl.PulseEventTypeEnum.remove),
        )
        await asyncio.wait_for(stopping.wait(), timeout=5)
        # Deliver new audio before the pending stop can finish.
        asyncio.get_running_loop().call_soon(release.set)
        await runtime.select("a_cast")
        assert runtime.encoders[0].exited.is_set()
        assert len(runtime.encoders) == 2
        new_cast = runtime.app.state.active_controller.cast
        assert new_cast is not old_cast
        await runtime.until(lambda: new_cast.media_controller.play_media.called)


async def test_device_added_during_sink_refresh_remains_selectable(runtime: Runtime) -> None:
    device_id = UUID(int=2)
    address = runtime.addresses.pop(device_id)
    async with runtime.start():
        pulse = runtime.pulses["p-cast-a_cast"]
        lookup = pulse.get_sink_by_name.side_effect

        async def discover_during_lookup(name: str) -> SimpleNamespace:
            pulse.get_sink_by_name.side_effect = lookup
            runtime.addresses[device_id] = address
            await runtime.update(device_id)
            return runtime.sinks[name]

        pulse.get_sink_by_name.side_effect = discover_during_lookup
        await runtime.app.state.monitor.refresh_sink_indices()
        await runtime.select("b_cast")
        assert runtime.app.state.active_controller.sink_name == "b_cast"
