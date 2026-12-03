"""Public clear-stream HLS/DASH adapter; fixed argv, one verified output.

No arbitrary headers, decryption keys, manifest files, or command flags are
accepted. The shared CLI runner owns cancellation and the worker owns jobs.
"""
from __future__ import annotations

import asyncio
import tempfile
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlsplit

from app.adapters.common_cli import run_cli
from app.adapters.streamlink import validate_recording
from app.cookies import cookie_source_path, materialize_cookie_file

QUALITIES = ("best", "1080p", "720p", "480p")
CONTAINERS = ("original", "mp4", "mkv", "ts")
DEFAULTS = {"quality": "best", "container": "original"}


def is_manifest_url(url: str) -> bool:
    try:
        p = urlsplit(url)
        return (p.scheme.lower() in {"http", "https"} and bool(p.hostname)
                and p.username is None and p.password is None
                and p.path.lower().endswith((".m3u8", ".mpd")))
    except (TypeError, ValueError):
        return False


def effective_settings(values: dict) -> dict:
    if not isinstance(values, dict) or set(values) - DEFAULTS.keys():
        raise ValueError("Unsupported manifest settings")
    result = {**DEFAULTS, **values}
    if result["quality"] not in QUALITIES or result["container"] not in CONTAINERS:
        raise ValueError("Invalid manifest quality or container")
    return result


def output_container(url: str, container: str) -> str:
    # No transcoding. For Original use the protocol's conservative mux target.
    # An individual source may still have a different original container.
    return ("ts" if urlsplit(url).path.lower().endswith(".m3u8") else "mp4") if container == "original" else container


def manifest_command(executable: str, url: str, workdir: Path, tempdir: Path,
                     values: dict) -> list[str]:
    if not is_manifest_url(url):
        raise ValueError("This engine requires a direct .m3u8 or .mpd URL")
    options = effective_settings(values)
    quality = options["quality"]
    container = output_container(url, options["container"])
    # AutoSelect takes precedence over explicit video filters upstream, so
    # never combine them. An unavailable exact quality must not silently fall back.
    selection = ["--auto-select"] if quality == "best" else [
        "--select-video", f"res=x{quality[:-1]}$:for=best", "--select-audio", "best",
    ]
    return [executable, url, "--save-dir", str(workdir), "--tmp-dir", str(tempdir),
            "--save-name", "manifest", "--no-date-info", "--no-log",
            "--write-meta-json", "false", "--disable-update-check", "--use-system-proxy", "false",
            "--no-ansi-color", "--ui-language", "en-US", "--log-level", "ERROR",
            "--check-segments-count", "true", "--thread-count", "4", "--download-retry-count", "2",
            "--drop-subtitle", "all", *selection,
            "--mux-after-done", f"format={container}:keep=false:skip_sub=true"]


async def run_manifest(*, executable: str, url: str, workdir: Path, settings: dict,
                       on_progress, on_log, is_cancelled, cookie_dir: Path | None = None,
                       cookies_file: str | None = None, encryption_key: str | None = None) -> list[Path]:
    workdir = workdir.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    if any(workdir.iterdir()):
        raise RuntimeError("Manifest download requires a fresh workspace")
    options = effective_settings(settings)
    expected_suffix = "." + output_container(url, options["container"])
    # Segment/cache data stays out of delivery enumeration even on failure.
    if cookies_file and cookie_dir is None:
        raise ValueError("A cookie directory is required")
    source = cookie_source_path(cookie_dir, cookies_file) if cookie_dir is not None and cookies_file else None
    cookie_context = materialize_cookie_file(source, workdir, encryption_key) if source else nullcontext(None)
    parsed = urlsplit(url)
    origin = f"{parsed.scheme}://{parsed.netloc}/"
    with cookie_context as cookie, tempfile.TemporaryDirectory(prefix=f".manifest-{workdir.name}-", dir=workdir.parent) as temp:
        result = await run_cli(
            name="N_m3u8DL-RE", argv=manifest_command(executable, url, workdir, Path(temp), options),
            workdir=workdir, on_progress=on_progress, on_log=on_log,
            is_cancelled=is_cancelled, log_cli_output=False, isolate_process_group=True,
            private_env={"DOWNLOADER_MANIFEST_COOKIE_FILE": str(cookie) if cookie else "",
                         "DOWNLOADER_MANIFEST_COOKIE_ORIGIN": origin if cookie else ""},
            auth_rejection_marker="__DOWNLOADER_MANIFEST_AUTH_401__",
        )
    if await is_cancelled():
        raise asyncio.CancelledError
    if len(result) != 1 or result[0].parent != workdir:
        raise RuntimeError("Manifest engine did not produce one merged media file")
    verified = await validate_recording(result[0])
    if verified.suffix != expected_suffix:
        raise RuntimeError("Manifest engine did not produce the requested container")
    return [verified]
