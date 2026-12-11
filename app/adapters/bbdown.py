"""Pinned BBDown adapter for public and owner-authenticated Bilibili media.

BBDown accepts a cookie string rather than a Netscape cookie file.  Keep that
credential out of argv and the job workspace by writing it to a private,
short-lived BBDown config beside the workspace.  The shared runner owns process
lifecycle and output enumeration; this adapter owns only reviewed BBDown flags.
"""
from __future__ import annotations

import asyncio
import http.cookiejar
import os
import re
import tempfile
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlsplit

from app.adapters.common_cli import run_cli
from app.cookies import cookie_source_path, materialize_cookie_file

QUALITIES = ("best", "1080p", "720p", "480p")
DEFAULTS = {"quality": "best", "pages": ""}
_PAGE_SELECTION = re.compile(
    r"(?:ALL|LAST|LATEST|[1-9]\d{0,3})(?:-(?:[1-9]\d{0,3}))?"
    r"(?:,(?:ALL|LAST|LATEST|[1-9]\d{0,3})(?:-(?:[1-9]\d{0,3}))?)*",
    re.IGNORECASE,
)
_COOKIE_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,256}")
_QUALITY_PRIORITIES = {
    "1080p": "1080P 高清,1080P 高码率,720P 高清,480P 清晰",
    "720p": "720P 高清,480P 清晰,360P 流畅",
    "480p": "480P 清晰,360P 流畅",
}
_MEDIA_SUFFIXES = frozenset({".mp4", ".mkv", ".flv", ".m4a", ".mp3", ".aac"})


def is_bilibili_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        return (parsed.scheme.lower() in {"http", "https"} and not parsed.username
                and not parsed.password and bool(parsed.path)
                and (host == "bilibili.com" or host.endswith(".bilibili.com")
                     or host == "b23.tv"))
    except (TypeError, ValueError):
        return False


def effective_settings(values: dict) -> dict:
    if not isinstance(values, dict) or set(values) - DEFAULTS.keys():
        raise ValueError("Unsupported BBDown settings")
    result = {**DEFAULTS, **values}
    if result["quality"] not in QUALITIES:
        raise ValueError("Invalid BBDown quality")
    pages = result["pages"]
    if not isinstance(pages, str) or len(pages) > 512 or (pages and not _PAGE_SELECTION.fullmatch(pages)):
        raise ValueError("BBDown pages must be indices, ranges, ALL, LAST or LATEST")
    return result


def _cookie_header(path: Path) -> str:
    jar = http.cookiejar.MozillaCookieJar(str(path))
    try:
        jar.load(ignore_discard=True, ignore_expires=False)
    except (OSError, http.cookiejar.LoadError) as exc:
        raise ValueError("Provide a valid Netscape cookies.txt export") from exc
    pairs: list[tuple[str, str, str]] = []
    for cookie in jar:
        domain = cookie.domain.lstrip(".").lower().rstrip(".")
        if not (domain == "bilibili.com" or domain.endswith(".bilibili.com") or domain == "b23.tv"):
            continue
        if (not _COOKIE_NAME.fullmatch(cookie.name) or any(ord(char) < 32 or ord(char) == 127
                for char in cookie.value) or ";" in cookie.value):
            raise ValueError("Cookie export contains a value BBDown cannot safely receive")
        pairs.append((cookie.name, cookie.path or "/", cookie.value))
    # Prefer the most specific path for duplicate names and keep a bounded,
    # deterministic header.  Never include cookies for unrelated sites.
    selected: dict[str, tuple[str, str]] = {}
    for name, path_value, value in sorted(pairs, key=lambda row: (row[0], -len(row[1]), row[1])):
        selected.setdefault(name, (path_value, value))
    header = "; ".join(f"{name}={selected[name][1]}" for name in sorted(selected))
    if not header:
        raise ValueError("Cookie export contains no Bilibili cookies")
    if len(selected) > 200 or len(header.encode("utf-8")) > 32768:
        raise ValueError("Bilibili cookie export is too large")
    return header


def _config_text(values: dict, cookie_header: str | None) -> str:
    lines = ["--hide-streams", "--skip-cover", "--skip-subtitle"]
    if values["quality"] != "best":
        lines += ["--dfn-priority", _QUALITY_PRIORITIES[values["quality"]]]
    if values["pages"]:
        lines += ["--select-page", values["pages"]]
    if cookie_header:
        lines += ["--cookie", cookie_header]
    return "\n".join(lines) + "\n"


async def run_bbdown(*, executable: str, url: str, workdir: Path,
                     global_settings: dict, overrides: dict,
                     cookie_dir: Path, encryption_key: str | None,
                     on_progress, on_log, is_cancelled) -> list[Path]:
    if not is_bilibili_url(url):
        raise ValueError("BBDown accepts only Bilibili video links")
    values = effective_settings({**global_settings, **{key: value for key, value in overrides.items()
                                                        if key != "cookies_file"}})
    cookies_file = overrides.get("cookies_file")
    source = cookie_source_path(cookie_dir, cookies_file) if cookies_file else None
    cookie_context = materialize_cookie_file(source, workdir, encryption_key) if source else nullcontext(None)
    with cookie_context as cookie, tempfile.TemporaryDirectory(
        prefix=f".bbdown-{workdir.name}-", dir=workdir.parent,
    ) as directory:
        config = Path(directory) / "BBDown.config"
        config.write_text(_config_text(values, _cookie_header(cookie) if cookie else None), encoding="utf-8")
        os.chmod(config, 0o600)
        result = await run_cli(
            name="BBDown", argv=[executable, url, "--config-file", str(config),
                                  "--work-dir", str(workdir), "--ffmpeg-path", "ffmpeg"],
            workdir=workdir, on_progress=on_progress, on_log=on_log,
            is_cancelled=is_cancelled, log_cli_output=False, isolate_process_group=True,
        )
    if await is_cancelled():
        raise asyncio.CancelledError
    media = [path for path in result if path.suffix.lower() in _MEDIA_SUFFIXES and path.stat().st_size > 0]
    if not media or len(media) != len(result):
        raise RuntimeError("BBDown produced unexpected or empty output")
    return media
