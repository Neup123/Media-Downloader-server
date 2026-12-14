"""Bounded public .torrent metadata transport, shared by preview and job admission."""
from __future__ import annotations

import asyncio
import hashlib
import re
from urllib.parse import urlsplit

from app.adapters.process_env import downloader_environment
from app.security import resolve_http_target, validate_target_url

MAX_TORRENT_BYTES = 2_000_000


def remote_torrent_source(url: object) -> bool:
    if not isinstance(url, str):
        return False
    try:
        p = urlsplit(url)
        return (p.scheme in {"http", "https"} and bool(p.hostname)
                and p.username is None and p.password is None and not p.fragment
                and p.path.lower().endswith(".torrent"))
    except ValueError:
        return False


def valid_metadata_digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def metadata_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_metadata_bytes(data: bytes) -> bytes:
    if not 20 <= len(data) <= MAX_TORRENT_BYTES or not data.startswith(b"d") or not data.endswith(b"e"):
        raise ValueError("Invalid or oversized .torrent metadata")
    # aria2's existing paused addTorrent parser validates the actual metainfo.
    return data


async def _read_response(stream: asyncio.StreamReader) -> bytes:
    data = bytearray()
    while True:
        part = await stream.read(min(65536, MAX_TORRENT_BYTES + 5 - len(data)))
        if not part:
            break
        data.extend(part)
        if len(data) > MAX_TORRENT_BYTES + 4:
            raise ValueError(".torrent metadata exceeds 2 MB")
    if len(data) < 4 or data[-4:] != b"\n200":
        raise ValueError("Torrent metadata endpoint did not return HTTP 200")
    return validate_metadata_bytes(bytes(data[:-4]))


async def fetch_remote_torrent(url: str) -> bytes:
    """One credential-free DNS-pinned GET; no proxy, redirect, or payload download."""
    clean = validate_target_url(url, "generic", allow_private=False)
    if not remote_torrent_source(clean):
        raise ValueError("Provide a public HTTP(S) .torrent URL")
    pin = await asyncio.to_thread(resolve_http_target, clean, False)
    argv = ["curl", "--disable", "--fail", "--silent", "--globoff",
            "--proto", "=http,https", "--proto-redir", "=http,https",
            "--connect-timeout", "5", "--max-time", "15",
            "--max-filesize", str(MAX_TORRENT_BYTES), "--noproxy", "*", "--proxy", "",
            "--write-out", "\\n%{http_code}"]
    if pin:
        argv.extend(["--resolve", pin])
    argv.extend(["--", clean])
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=downloader_environment())
    except OSError:
        raise ValueError("Torrent metadata transport unavailable") from None
    try:
        assert proc.stdout is not None
        raw = await asyncio.wait_for(_read_response(proc.stdout), timeout=18)
        if await asyncio.wait_for(proc.wait(), timeout=3) != 0:
            raise ValueError("Could not retrieve torrent metadata")
        return raw
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
