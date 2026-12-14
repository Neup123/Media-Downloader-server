"""Bounded yt-dlp metadata preview; does not download media."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from app.adapters.process_env import downloader_environment

MAX_PREVIEW_OUTPUT = 2_000_000
PREVIEW_TIMEOUT_SECONDS = 45


REASON_CODES = frozenset({
    "malformed_link", "unsupported_domain", "item_not_found", "not_media", "could_not_check", "cookie_auth_required",
})


class PreviewError(RuntimeError):
    def __init__(self, detail: str, reason_code: str = "could_not_check") -> None:
        super().__init__(detail)
        self.reason_code = reason_code if reason_code in REASON_CODES else "could_not_check"


def _optional_text(value: Any, limit: int = 500) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _optional_number(value: Any) -> float | int | None:
    # A bool is not a duration or a Unix timestamp.
    return value if type(value) in (int, float) and value >= 0 else None


def _optional_bytes(value: Any) -> int | None:
    """Expose finite nonnegative byte counts JS can sum exactly, not arbitrary floats."""
    return value if type(value) is int and 0 <= value <= 9_007_199_254_740_991 else None


def _thumbnail(data: dict[str, Any]) -> str | None:
    """Only expose explicit HTTP(S) image locations, never invent a placeholder."""
    from urllib.parse import urlsplit

    candidates = [data.get("thumbnail")]
    thumbnails = data.get("thumbnails")
    if isinstance(thumbnails, list):
        candidates.extend(item.get("url") for item in reversed(thumbnails) if isinstance(item, dict))
    for candidate in candidates:
        if not isinstance(candidate, str) or not 0 < len(candidate) <= 4096:
            continue
        parsed = urlsplit(candidate)
        if parsed.scheme in {"https", "http"} and parsed.hostname and not parsed.username and not parsed.password:
            return candidate
    return None


def _media_fields(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "thumbnail": _thumbnail(data),
        "duration": _optional_number(data.get("duration")),
        "size_bytes": _optional_bytes(data.get("filesize")),
        "size_estimate_bytes": _optional_bytes(data.get("filesize_approx")),
        "timestamp": _optional_number(data.get("timestamp")),
        "release_timestamp": _optional_number(data.get("release_timestamp")),
        "upload_date": _optional_text(data.get("upload_date"), 16),
        "live_status": _optional_text(data.get("live_status"), 32),
        "is_live": data.get("is_live") if type(data.get("is_live")) is bool else None,
    }


def _bilibili_part_number(source_url: str | None, entry: dict, index: int) -> bool:
    """Only label a flat URL as a part when it proves the same video and index."""
    if not source_url or entry.get("ie_key") != "BiliBili":
        return False
    try:
        source, target = urlsplit(source_url), urlsplit(entry.get("url") or "")
        source_host = (source.hostname or "").lower().rstrip(".")
        target_host = (target.hostname or "").lower().rstrip(".")
        is_bili = lambda host: host == "bilibili.com" or host.endswith(".bilibili.com")
        return (source.scheme in {"http", "https"} and target.scheme in {"http", "https"}
                and not source.username and not source.password and not target.username and not target.password
                and is_bili(source_host) and is_bili(target_host)
                and re.fullmatch(r"/video/BV[A-Za-z0-9]+/?", source.path) is not None
                and source.path.rstrip("/") == target.path.rstrip("/")
                and not target.fragment and parse_qsl(target.query, keep_blank_values=True) == [("p", str(index))])
    except (TypeError, ValueError):
        return False


def _explicit_audio_entry(entry: object) -> bool:
    """A missing video codec is unknown, not proof of an audio-only item."""
    if not isinstance(entry, dict):
        return False
    def real_codec(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip()) and value.lower() != "none"
    if entry.get("vcodec") == "none" and real_codec(entry.get("acodec")):
        formats = entry.get("formats")
        return not isinstance(formats, list) or not any(
            isinstance(f, dict) and real_codec(f.get("vcodec")) for f in formats
        )
    formats = entry.get("formats")
    return (isinstance(formats, list) and bool(formats)
            and all(isinstance(f, dict) and f.get("vcodec") == "none" for f in formats)
            and any(real_codec(f.get("acodec")) for f in formats))


def summarize_metadata(data: dict[str, Any], max_entries: int, offset: int = 0,
                       source_url: str | None = None) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise PreviewError("yt-dlp did not return a media metadata object")
    raw_entries = data.get("entries")
    is_playlist = isinstance(raw_entries, list)
    entries = []
    if is_playlist:
        for index, entry in enumerate(raw_entries[:max_entries], start=offset + 1):
            if not isinstance(entry, dict):
                continue
            entries.append({
                "index": index,
                "id": str(entry.get("id") or "")[:256],
                "title": str(entry.get("title") or entry.get("id") or
                             (f"Part {index}" if data.get("extractor_key") == "BiliBili"
                              and _bilibili_part_number(source_url, entry, index) else "Untitled"))[:500],
                **_media_fields(entry),
            })
    formats = []
    if not is_playlist:
        for item in (data.get("formats") or [])[:200]:
            if not isinstance(item, dict):
                continue
            formats.append({
                "format_id": str(item.get("format_id") or "")[:128],
                "ext": str(item.get("ext") or "")[:32],
                "resolution": str(item.get("resolution") or "")[:80],
                "vcodec": str(item.get("vcodec") or "")[:100],
                "acodec": str(item.get("acodec") or "")[:100],
                "filesize": item.get("filesize") if type(item.get("filesize")) is int else None,
            })
    count = data.get("playlist_count")
    if type(count) is not int or count < 0:
        count = data.get("n_entries")
    if type(count) is not int or count < 0:
        count = None
    has_more = is_playlist and (
        len(raw_entries) > max_entries or (count is not None and count > offset + len(raw_entries))
    )
    result = {
        "title": str(data.get("title") or "Untitled")[:500],
        "id": str(data.get("id") or "")[:256],
        "extractor": str(data.get("extractor_key") or "")[:128],
        "kind": "playlist" if is_playlist else "video",
        "entry_count": count if is_playlist else 0,
        "entries": entries,
        "formats": formats,
        "subtitle_languages": sorted(str(k)[:50] for k in (data.get("subtitles") or {}).keys())[:100],
        **_media_fields(data),
        "offset": offset,
        "max_entries": max_entries,
        "ordering": "source",
        "has_more": bool(has_more),
        "next_offset": offset + len(raw_entries[:max_entries]) if has_more else None,
    }
    # A complete, fully evidenced audio list may use audio-only controls.
    # Do not generalize a flat or incomplete window to a whole playlist.
    if (is_playlist and offset == 0 and not has_more and raw_entries
            and len(raw_entries) == len(entries)
            and (count is None or count == len(entries))
            and all(_explicit_audio_entry(item) for item in raw_entries)):
        result["playlist_media_kind"] = "audio"
    if (source_url and data.get("extractor_key") == "BiliBili" and is_playlist
            and raw_entries and all(isinstance(item, dict) and _bilibili_part_number(source_url, item, index)
                                    for index, item in enumerate(raw_entries, start=offset + 1))):
        result["bbdown_engine"] = "bbdown"
    return result


async def read_bounded_preview(process: asyncio.subprocess.Process, timeout_seconds: float) -> bytes:
    assert process.stdout is not None
    deadline = time.monotonic() + timeout_seconds
    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PreviewError("Media preview timed out")
        try:
            chunk = await asyncio.wait_for(process.stdout.read(65536), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise PreviewError("Media preview timed out") from exc
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_PREVIEW_OUTPUT:
            raise PreviewError("Media preview exceeded the output limit")
        chunks.append(chunk)
    return b"".join(chunks)


async def terminate_preview_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        # A killed child can leave a full paused stdout pipe. Waiting without
        # draining it can deadlock asyncio's process transport.
        try:
            await asyncio.wait_for(process.communicate(), timeout=3)
        except asyncio.TimeoutError:
            pass


async def inspect_ytdlp(
    url: str,
    *,
    max_entries: int = 50,
    offset: int = 0,
    executable: str = "yt-dlp",
    timeout_seconds: int = PREVIEW_TIMEOUT_SECONDS,
    cookie_file: Path | None = None,
) -> dict[str, Any]:
    if not 1 <= max_entries <= 100:
        raise ValueError("max_entries must be between 1 and 100")
    if not 0 <= offset <= 100_000:
        raise ValueError("offset must be between 0 and 100000")
    # The default yt-dlp path uses its Python API in a separate bounded child
    # so typed extractor/network exceptions can be reported as reason codes.
    # Preserve the explicit executable hook for existing CLI callers/tests.
    structured = executable == "yt-dlp"
    argv = (
        [sys.executable, "-m", "app.preview_probe", str(max_entries), str(offset), url]
        if structured else [
            executable, "--ignore-config", "--dump-single-json",
            "--flat-playlist", "--playlist-start", str(offset + 1),
            "--playlist-end", str(offset + max_entries + 1),
            "--skip-download", "--no-warnings", url,
        ]
    )
    if cookie_file is not None:
        if not structured:
            raise ValueError("Authenticated previews require the structured probe")
        argv.append(str(cookie_file))
    process = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE if structured else asyncio.subprocess.DEVNULL,
        env=downloader_environment(),
    )
    assert process.stdout is not None

    try:
        raw = await read_bounded_preview(process, timeout_seconds)
        code = await asyncio.wait_for(process.wait(), timeout=3)
        if code != 0:
            reason_code = "could_not_check"
            if structured:
                assert process.stderr is not None
                try:
                    # The child writes only one bounded JSON diagnostic, no raw
                    # URL, HTTP response body, extractor message, or credentials.
                    diagnostic = await asyncio.wait_for(process.stderr.read(512), timeout=1)
                    supplied = json.loads(diagnostic).get("reason_code")
                    if supplied in REASON_CODES:
                        reason_code = supplied
                except (asyncio.TimeoutError, ValueError, AttributeError, TypeError):
                    pass
            raise PreviewError(f"yt-dlp metadata inspection failed (exit {code})", reason_code)
        try:
            metadata = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise PreviewError("yt-dlp returned invalid metadata JSON") from exc
        return summarize_metadata(metadata, max_entries, offset, source_url=url)
    finally:
        await terminate_preview_process(process)
