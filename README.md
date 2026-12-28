# P-Cast

**Cast anything you can hear on your Linux desktop to any Chromecast‑compatible speaker, TV or Nest device — live, with \~3 s latency.**

P‑Cast captures audio directly from PipeWire / PulseAudio, encodes it as AAC with FFmpeg and exposes the result as an HLS live stream that is played by Chromecast. This is a full, modern `pulseaudio-dlna` replacement for PipeWire with Chromecast devices (but not DLNA-only devices)

## Quick start

Install p-cast with [uv](https://docs.astral.sh/uv/getting-started/installation/), and run it as needed, or at startup:

    ```bash
    uv tool install p-cast  # once to install
    p-cast                  # when you want to use it (see optional arguments below)
    ```

**THEN** while running, under system Sound Settings, simply choose the Chromecast device of your choice (set it as default sink or route an app explicitly). Audio will be cast to your device.

Note: Ensure that the chosen port (3000 by default) is open for incoming connections from your Chromecasts.

### Alternatively:

- Run once to test (ephemeral install):
    - Using `uvx`: `uvx p-cast`
    - Using `pipx`:  `pipx run p-cast`

- Run from source code using `uv`:

    ```bash
    git clone https://github.com/GenessyX/p-cast
    cd p-cast

    uv run python p_cast
    ```

- Run from source code using `pip`:

    ```bash
    git clone https://github.com/GenessyX/p-cast
    cd p-cast

    python3 -m venv .venv
    source .venv/bin/activate
    pip install .
    python p_cast
    ```

## Features

* **Automatic device discovery** – finds all Chromecast devices and speaker groups on your LAN via mDNS.
* **Virtual sinks** - creates a sink for each Chromecast device or group
* **On‑the‑fly transcoding** – AAC @ 256 kbps by default (this is the best available codec; bit rate customizable)
* **Live HLS** – 0.5 s segments; Chromecast buffers 6 -> \~3 s end‑to‑end delay.
* **Volume follow** – changes between the PipeWire sink volume Chromecast volume are synced.
* **Tiny footprint** – single Python process + FFmpeg child; no browser or GUI required.

## Playback status

On the streaming port (default `3000`), `GET /status` returns JSON with device phases,
the current audio source, stream request times and the last 50 events.

Connect to `ws://localhost:3000/events` for live updates. The first `status` message
includes the event history. Later `status` messages omit the history and arrive
when state changes or every five seconds. Each new `event` message includes a
code, arguments and a human-readable description.

The server listens on all IPv4 interfaces. Anyone who can reach the port can read
device names, playback activity, source application names and the local IP address
without signing in. Restrict access to trusted devices.

## Command line arguments:

    options:
        -h, --help             show help message and exit
        -b, --bitrate BITRATE  audio bitrate (default: 256k)
        -p, --port PORT        streaming server tcp port (default: 3000)
        --ffmpeg FFMPEG        path to ffmpeg binary supporting 'pulse' format (default: ffmpeg)
        --log-file             write logs to this filename instead of to the console
        --log-level {DEBUG,INFO,WARNING,ERROR}
                               logging level (default: INFO)
        --daemonize            detach from terminal and run as a background daemon (requires --log-file)
        --pid-file PATH        write PID to this file on startup
        --sink-gain GAIN       fixed linear gain applied by the virtual sinks; 1.0 is unity (default: 1.0)

## Requirements

| Component         | Purpose                     |
| ----------------- | --------------------------- |
| Linux w/ PipeWire | audio capture               |
| Python ≥ 3.12     | application runtime         |
| FFmpeg ≥ 6.1 w/ pulse support | encoding & HLS muxing  |
| Chromecast        | playback device on same LAN |

Dependencies are declared in **pyproject.toml**. We prefer [**uv**](https://github.com/astral-sh/uv) but regular `pip` works just as well.

Your **firewall** must not block your Chromecast from reaching your chosen local TCP port, or mDNS discovery (5353/UDP).

## Run as a systemd service

After installing p-cast, it can be set up as a as a user service using systemd.

Install and enable the [service](p-cast.service) to run at boot:

```bash
# Adjust ExecStart path if p-cast isn't at ~/.local/bin/p-cast
# Add any additional arguments to ExectStart as desired
cp p-cast.service ~/.config/systemd/user/
systemctl --user daemon-reload

# Enable service running at startup
systemctl --user enable --now p-cast
```

Start / Stop / check Status (*choose one!*):

```bash
systemctl --user [start|stop|status] p-cast
```

Check logs at `~/.local/state/p-cast/p-cast.log`

## Optional: keep PipeWire from re‑connecting to another device

Unplugging headphones or switching default sink can make PipeWire migrate *all* streams – including the monitor the server is recording – to a new sink, resulting in streaming input from switched device to the Chromecast.
If that annoys you, add the supplied pipewire config:

```bash
mkdir -p ~/.config/pipewire/pipewire-pulse.conf.d
cp ./p-cast-stream.conf ~/.config/pipewire/pipewire-pulse.conf.d/p-cast-stream.conf
systemctl --user restart pipewire
```

The file sets:

```ini
node.dont-reconnect = true        # stay on the chosen device
node.latency        = "64/48000"  # optional, lowers internal latency
```

## Optional: prevent desktop notifications or other sounds from being cast

Use `pavucontrol` or another advanced volume controller to choose Playback to your Chromecast device only from your desired sound source (eg, the music/video player), while leaving something else as the default output device.

## How it works (TL;DR)

1. main app starts [Granian](https://github.com/emmett-framework/granian) and serves the Starlette app on default port **:3000**.
2. `app.py`
   1. discovers a Chromecast (`cast.find_chromecast`),
   2. creates a **null sink** named `P‑Cast` (`device.SinkController`),
   3. launches FFmpeg (`ffmpeg.create_ffmpeg_stream_command`) to read from `P‑Cast.monitor` and write HLS segments to a temp dir,
   4. mounts that dir at **/stream**.
3. After ~3 s the Chromecast receives `http://<host>:<port>/stream/index.m3u8` via the Media Controller and starts buffering. (port defaults to 3000)
4. There is monitoring for device lifetime, health, disconnects, buffering, and volume changes on both sides

Everything runs in a single Python process; FFmpeg is the only external binary. The program remains in foreground but can be put in the background using `--daemonize` (just putting it in the background will not work).

![[p-cast Signal flow diagram]](p-cast-signal-flow.png)


## 🔊 Audio Delay: PipeWire to Chromecast

The **minimum practical delay** between audio captured from a PipeWire sink and audio output on a Chromecast device is approximately **3 seconds**.

This delay is primarily due to how Chromecast handles **HLS streaming**, which includes:

1. **Buffering**: Chromecast typically buffers **3 full segments** before beginning playback.

2. **Playlist polling interval**: The device refreshes the playlist based on the `#EXT-X-TARGETDURATION` value, which defines the **expected segment duration** and how frequently the `.m3u8` file is reloaded.

3. **Segment duration limitations**: While the [Google Chromecast documentation](https://developers.google.com/cast/docs/media/streaming_protocols#http_live_streaming_hls) states:

   > `#EXT-X-TARGETDURATION` — How long in seconds each segment is.
   > This also determines how often we download/refresh the playlist manifest for a live stream.
   > The Web Receiver Player does not support durations shorter than **0.1 seconds**.

   In practice, **Chromecast cannot reliably handle `#EXT-X-TARGETDURATION` values below 1 second**. Attempting to use smaller values (e.g., 0.25s) may result in playback stop.

4. **Comparison with VLC**: Local media players like **VLC** can handle much shorter segment durations (e.g., 0.25s) and respond to playlist updates more aggressively, leading to **lower latency** compared to Chromecast.

## Known limitations

* Audio only. Support for dummy video tracks is stubbed out in `ffmpeg.py`.
* Tested on **Manjaro Linux** / **PipeWire 1.4.1** and ***Linux Mint 22.3 (ubuntu 24.04) *** / ***PipeWire 1.0.5***
* ~3 seconds delay (this is essentially a chromecast limitation)
* Only one chromecast may be streamed to at a time. You can make use of Google Home to create Speaker Groups for synced playback to multiple chromecasts (each group will become a selectable audio sink)

## Roadmap

* Configuration with envs:
   | Variable            | Default  | Description                     |
   | ------------------- | -------- | ------------------------------- |
   | `PCAST_BITRATE`     | `256k`   | AAC bitrate fed to FFmpeg       |
   | `PCAST_SAMPLE_RATE` | `48000`  | Override Sampling rate (Hz)     |
   | `PCAST_PORT`        | `3000`   | Port used for streaming to chromecast |

    * currently environment variables are used internally but not exposed to the user (you can use the command line however)

* Enhance repository structure.
* Show currently playing media on chromecast (title/artist/album cover)
* Qt tray app to control chromecast device (pause/play).
* When switching between our own chromecast sinks, retain the ffmpeg/http components rather than stopping and re-creating, if possible

## Contributing

Install development dependencies and pre-commit hooks:

```bash
uv sync --locked
uv run pre-commit install
```

Run the same checks as CI:

```bash
uv run ruff check .
uv run ruff format --check .
uv run --group test mypy --strict p_cast tests
```

Ruff, mypy and pre-commit are development dependencies; installing `p-cast` from
PyPI does not install them. For a runtime-only source environment, use
`uv sync --locked --no-default-groups`.

Install the optional test group and run the application behavior tests:

```bash
uv sync --locked --group test
uv run --no-sync pytest
```

The tests mock Chromecast, PulseAudio and FFmpeg I/O; they need no devices, audio
server or encoder. Linux still needs `libpulse0` to import the PulseAudio bindings.
CI runs the same suite with locked dependencies and with the latest runtime
dependencies allowed by the project's version bounds. Both test jobs and linting
must pass before an automatic release. To require them before merging, select
**Linting**, **Tests (locked)** and **Tests (latest)** in the branch rules.

## License

[GPL-3.0](LICENSE)
