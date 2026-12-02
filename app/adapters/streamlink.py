"""Streamlink recording adapter for explicitly admitted jobs.

Uses pinned Streamlink's native recording CLI. The existing shared CLI runner
owns process cancellation and graceful stop; no second subprocess state machine.
Provider detection is based on a separately obtained positive live preview.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from contextlib import nullcontext
from urllib.parse import urlsplit

from app.adapters.common_cli import run_cli
from app.adapters.process_env import downloader_environment
from app.discovery import read_bounded_preview, terminate_preview_process
from app.cookies import cookie_source_path, materialize_cookie_file

QUALITY = re.compile(r"(?:best|worst|[1-9][0-9]{1,3}p(?:[1-9][0-9]?)?)(?:,(?:best|worst|[1-9][0-9]{1,3}p(?:[1-9][0-9]?)?)){0,4}\Z")
RECORDING_NAME = "recording.media"
FORMAT_SUFFIXES = {"mpegts": ".ts", "matroska": ".mkv", "webm": ".mkv", "mp4": ".mp4", "mov": ".mp4"}


# Narrow first-party public page URLs. Never advertise recording merely
# because a hostname or arbitrary extractor says it is live.
def live_page_provider(url: str) -> str | None:
    try:
        p = urlsplit(url)
        if p.scheme != "https" or p.username or p.password or p.port not in (None, 443):
            return None
    except ValueError:
        return None
    host = p.hostname
    if host in {"www.twitch.tv", "twitch.tv", "m.twitch.tv"}:
        channel = p.path.strip("/")
        if re.fullmatch(r"[a-zA-Z0-9_]{1,25}", channel) and channel.lower() not in {
            "directory", "videos", "downloads", "settings", "search", "subscriptions",
        }:
            return "twitch"
    if host in {"www.youtube.com", "youtube.com", "m.youtube.com"}:
        from urllib.parse import parse_qs
        if p.path == "/watch":
            values = parse_qs(p.query).get("v", [])
            if len(values) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{11}", values[0]):
                return "youtube"
        if re.fullmatch(r"/live/[A-Za-z0-9_-]{11}/?", p.path):
            return "youtube"
    if host == "youtu.be" and re.fullmatch(r"/[A-Za-z0-9_-]{11}/?", p.path):
        return "youtube"
    return None


def recording_offer(url: str, preview: dict) -> bool:
    provider = live_page_provider(url)
    expected = {"twitch": "twitchstream", "youtube": "youtube"}.get(provider)
    return bool(expected and preview.get("kind") == "video"
                and str(preview.get("extractor", "")).lower() == expected
                and preview.get("is_live") is not False
                and preview.get("live_status") in (None, "is_live")
                and (preview.get("is_live") is True or preview.get("live_status") == "is_live"))


def streamlink_command(executable: str, url: str, quality: str, output: Path,
                       cookies: Path | None = None) -> list[str]:
    if not isinstance(quality, str) or not QUALITY.fullmatch(quality):
        raise ValueError("Invalid Streamlink quality; choose a resolution or best/worst")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Streamlink requires a validated HTTP(S) source")
    # Direct HLS protocol is used by the local deterministic adapter fixture.
    # Page/source validation and engine routing remain the caller's responsibility.
    source = "hls://" + url if parsed.path.lower().endswith(".m3u8") else url
    args = [executable, "--no-config", "--no-plugin-cache", "--no-plugin-sideloading",
            "--auto-version-check", "no", "--webbrowser", "no", "--http-ignore-env",
            "--loglevel", "error", "--progress", "no", "--ffmpeg-fout", "mpegts",
            "--skip", "--output", str(output)]
    if cookies is not None:
        # Streamlink's documented cookie-jar option preserves domain/path
        # constraints. --http-cookie sends values to every request.
        args.extend(["--http-cookies-file", str(cookies)])
    return [*args, "--", source, quality]


async def validate_recording(path: Path) -> Path:
    if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
        raise RuntimeError("Recording contains no media")
    # Read only a small local interval and never enable network protocols.
    process = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
        "-read_intervals", "%+1", "-count_packets", "-show_entries",
        "format=format_name:stream=codec_type,nb_read_packets", "-of", "json", str(path),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=downloader_environment(),
    )
    try:
        raw = await read_bounded_preview(process, 20.0)
        if await asyncio.wait_for(process.wait(), 3.0) != 0:
            raise RuntimeError("Recording could not be parsed")
        data = json.loads(raw)
        formats = data.get("format", {}).get("format_name", "").split(",")
        suffix = next((FORMAT_SUFFIXES[name] for name in formats if name in FORMAT_SUFFIXES), None)
        if not suffix or not any(
            stream.get("codec_type") in {"audio", "video"}
            and str(stream.get("nb_read_packets", "")).isdigit()
            and int(stream["nb_read_packets"]) > 0
            for stream in data.get("streams", [])
        ):
            raise RuntimeError("Recording has no supported playable media packets")
    finally:
        await terminate_preview_process(process)
    result = path.with_suffix(suffix)
    if result == path:
        return path
    if result.exists():
        raise RuntimeError("Recording output already exists")
    path.rename(result)
    return result


async def run_streamlink(
    *, executable: str, url: str, workdir: Path, quality: str,
    on_progress, on_log, is_cancelled, is_stopped,
    cookie_dir: Path | None = None, cookies_file: str | None = None,
    encryption_key: str | None = None,
) -> list[Path]:
    workdir = workdir.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    output = workdir / RECORDING_NAME
    if output.exists():
        raise RuntimeError("Recording requires a fresh workspace")
    if cookies_file and cookie_dir is None:
        raise ValueError("Cookie vault is unavailable")
    source = cookie_source_path(cookie_dir, cookies_file) if cookies_file and cookie_dir is not None else None
    context = materialize_cookie_file(source, workdir, encryption_key) if source else nullcontext(None)
    with context as cookie:
        argv = streamlink_command(executable, url, quality, output, cookies=cookie)
        files = await run_cli(
            name="streamlink", argv=argv, workdir=workdir, on_progress=on_progress,
            on_log=on_log, is_cancelled=is_cancelled, is_stopped=is_stopped,
            log_cli_output=False,
        )
    if files != [output]:
        raise RuntimeError("Unexpected recording output; no files will be delivered")
    if await is_cancelled():
        raise asyncio.CancelledError
    return [await validate_recording(output)]
