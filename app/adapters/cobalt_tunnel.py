"""Narrow transport for a Core-owned cobalt instance.

This module does not admit jobs or start services. The worker must hold a
BackgroundServices lease and enforce the deployment egress policy before
calling it. No provider cookies are passed to this shared daemon.
"""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from app.adapters.generic import effective_settings
from app.engine_failures import EngineFailure, EngineFailureKind
from app.security import UnsafeUrlError, validate_target_url

MAX_RESPONSE_BYTES = 64 * 1024
RESOLUTION_TIMEOUT_SECONDS = 30
CANCELLATION_POLL_SECONDS = 0.25
MEDIA_TYPE_PREFIXES = ("video/", "audio/", "image/")
MEDIA_TYPES = {"application/octet-stream", "application/ogg"}


def eligible_single_post(url: str) -> bool:
    """Conservative first-pass subset of the pinned upstream service patterns."""
    try:
        p = urlsplit(validate_target_url(url, "generic"))
        if p.scheme != "https" or p.port not in (None, 443) or p.fragment:
            return False
        host = p.hostname
        path = p.path.rstrip("/")
        query = parse_qs(p.query, keep_blank_values=True, max_num_fields=40)
        # Reject playlists even on watch URLs; do not strip the collection
        # context and silently download just one of its entries.
        if {"list", "playlist", "index", "start_radio"} & set(query):
            return False
        if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            if path == "/watch":
                return len(query.get("v", [])) == 1 and bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", query["v"][0]))
            return bool(re.fullmatch(r"/(?:shorts|embed|v)/[A-Za-z0-9_-]{11}", path))
        if host == "youtu.be":
            return bool(re.fullmatch(r"/[A-Za-z0-9_-]{11}", path))
        if host in {"instagram.com", "www.instagram.com"}:
            return bool(re.fullmatch(r"/(?:p|reel|tv)/[A-Za-z0-9_-]+", path))
        if host in {"tiktok.com", "www.tiktok.com"}:
            return bool(re.fullmatch(r"/@[A-Za-z0-9_.-]+/(?:video|photo)/[0-9]+", path))
        if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}:
            return bool(re.fullmatch(r"/[A-Za-z0-9_]+/status/[0-9]+", path))
        if host in {"facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com"}:
            return bool(re.fullmatch(r"/(?:reel/[0-9]+|[A-Za-z0-9_.-]+/videos/[0-9]+)", path))
    except (ValueError, UnsafeUrlError):
        return False
    return False


def _base_endpoint(base: str) -> str:
    try:
        p = urlsplit(validate_target_url(base, "generic", allow_private=True))
        if (p.scheme != "http" or p.hostname != "127.0.0.1" or not p.port
                or p.netloc != f"127.0.0.1:{p.port}" or p.path not in ("", "/")
                or p.query or p.fragment):
            raise ValueError
        return f"http://127.0.0.1:{p.port}"
    except (ValueError, UnsafeUrlError):
        raise EngineFailure(EngineFailureKind.UNSUPPORTED, "Invalid local cobalt endpoint") from None


def _tunnel_url(base: str, url: str) -> str:
    try:
        p = urlsplit(validate_target_url(url, "generic", allow_private=True))
        if (f"{p.scheme}://{p.netloc}" != base or p.path != "/tunnel"
                or not p.query or p.fragment):
            raise ValueError
        return url
    except (ValueError, UnsafeUrlError):
        raise EngineFailure(EngineFailureKind.UNSUPPORTED, "Rejected non-local cobalt tunnel") from None


def _status(response: httpx.Response) -> None:
    if response.status_code != 200:
        kinds = {401: EngineFailureKind.AUTH_REQUIRED, 403: EngineFailureKind.ACCESS_DENIED,
                 404: EngineFailureKind.NOT_FOUND, 429: EngineFailureKind.RATE_LIMITED}
        raise EngineFailure(kinds.get(response.status_code, EngineFailureKind.UNKNOWN),
                            f"cobalt HTTP status {response.status_code}")


async def _resolve(client, base, url, api_key):
    headers = {"Accept": "application/json"}
    if api_key is not None:
        headers["Authorization"] = "Api-Key " + api_key
    async with client.stream("POST", base + "/", json={
        "url": url, "alwaysProxy": True, "localProcessing": "disabled", "videoQuality": "max",
    }, headers=headers) as response:
        _status(response)
        raw = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=8192):
            raw.extend(chunk)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise EngineFailure(EngineFailureKind.UNKNOWN, "Oversized cobalt response")
    try:
        data = json.loads(raw)
    except (UnicodeError, ValueError):
        raise EngineFailure(EngineFailureKind.UNKNOWN, "Invalid cobalt JSON response") from None
    if not isinstance(data, dict):
        raise EngineFailure(EngineFailureKind.UNKNOWN, "Invalid cobalt response shape")
    if data.get("status") == "picker":
        # The pinned Instagram extractor creates one local proxy stream per
        # carousel item when alwaysProxy=True. This is a single post, not a
        # playlist. No thumbnails, external links or optional audio are fetched.
        source = urlsplit(url)
        if source.hostname not in {"instagram.com", "www.instagram.com"} or not re.fullmatch(
                r"/p/[A-Za-z0-9_-]{1,80}/?", source.path):
            raise EngineFailure(EngineFailureKind.UNSUPPORTED, "Unsupported cobalt picker source")
        items = data.get("picker")
        if (not isinstance(items, list) or not 1 <= len(items) <= 20
                or data.get("audio") is not None or data.get("audioFilename") is not None):
            raise EngineFailure(EngineFailureKind.UNSUPPORTED, "Unsupported cobalt picker shape")
        targets = set()
        result = []
        for index, item in enumerate(items, 1):
            if (not isinstance(item, dict) or item.get("type") not in {"photo", "video"}
                    or not isinstance(item.get("url"), str)):
                raise EngineFailure(EngineFailureKind.UNSUPPORTED, "Unsupported cobalt picker item")
            target = _tunnel_url(base, item["url"])
            if target in targets:
                raise EngineFailure(EngineFailureKind.UNSUPPORTED, "Duplicate cobalt picker item")
            targets.add(target)
            result.append((target, f"instagram_item_{index:02d}", item["type"]))
        # Validate every target before fetching even the first item.
        return result
    if data.get("status") != "tunnel":
        raise EngineFailure(EngineFailureKind.UNSUPPORTED, "cobalt did not return local media")
    name = data.get("filename")
    target = data.get("url")
    if not isinstance(name, str) or not name or not isinstance(target, str):
        raise EngineFailure(EngineFailureKind.UNKNOWN, "Incomplete cobalt tunnel response")
    try:
        name = effective_settings({}, {"filename": name})["filename"]
    except ValueError:
        raise EngineFailure(EngineFailureKind.UNKNOWN, "Unsafe cobalt output filename") from None
    return [(_tunnel_url(base, target), name, None)]


def _resolution_endpoint(url: str, base_url: str, api_key: str | None) -> str:
    if not eligible_single_post(url):
        raise EngineFailure(EngineFailureKind.UNSUPPORTED, "Not an admitted single-post cobalt source")
    base = _base_endpoint(base_url)
    if api_key is not None and (not isinstance(api_key, str) or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", api_key)):
        raise ValueError("Invalid local cobalt API key")
    return base


async def inspect_cobalt_post(*, url: str, base_url: str, api_key: str | None = None) -> tuple[str | None, ...]:
    """Resolve the same admitted post as the worker, without fetching media.

    The caller must own a live guarded service lease. This returns only an
    ordered tuple of reported item kinds; None means the tunnel's media type
    is not yet known. Never expose a filename, tunnel URL, thumbnail, upstream
    error or credential. This is resolver evidence, not proof of delivery.
    """
    base = _resolution_endpoint(url, base_url, api_key)
    try:
        # A read-only probe has an absolute deadline, even if a peer drips
        # response chunks within the per-operation HTTP timeout.
        async with asyncio.timeout(RESOLUTION_TIMEOUT_SECONDS):
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0),
                                         trust_env=False, follow_redirects=False) as client:
                items = await _resolve(client, base, url, api_key)
                return tuple(kind for _, _, kind in items)
    except TimeoutError:
        raise EngineFailure(EngineFailureKind.TIMEOUT, "cobalt local inspection timed out") from None
    except httpx.HTTPError:
        raise EngineFailure(EngineFailureKind.NETWORK, "cobalt local inspection failed") from None


async def _await_cancellable(operation, is_cancelled, *, dispose=None):
    """Own and drain an operation before its enclosing transport is closed."""
    pending = asyncio.create_task(operation)
    delivered = False
    try:
        while not pending.done():
            await asyncio.wait({pending}, timeout=CANCELLATION_POLL_SECONDS)
            if await is_cancelled():
                raise asyncio.CancelledError
        result = pending.result()
        delivered = True
        return result
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        if not delivered and dispose is not None and not pending.cancelled() and pending.exception() is None:
            await dispose(pending.result())


@asynccontextmanager
async def _cancellable_media_response(client, target, is_cancelled):
    request = client.build_request("GET", target, headers={"Accept-Encoding": "identity"})

    async def close(response):
        await response.aclose()

    response = await _await_cancellable(client.send(request, stream=True), is_cancelled, dispose=close)
    try:
        yield response
    finally:
        await response.aclose()


async def _cancellable_chunks(response, is_cancelled):
    iterator = response.aiter_raw(chunk_size=65536)
    while True:
        try:
            yield await _await_cancellable(anext(iterator), is_cancelled)
        except StopAsyncIteration:
            return


async def run_cobalt_tunnel(*, url: str, base_url: str, workdir: Path,
                            on_progress, on_log, is_cancelled, api_key: str | None = None) -> list[Path]:
    base = _resolution_endpoint(url, base_url, api_key)
    workdir.mkdir(parents=True, exist_ok=True)
    partial = None
    outputs = []
    completed_bytes = 0
    complete = False
    picker_extensions = {
        "photo": {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"},
        "video": {"video/mp4": ".mp4", "video/webm": ".webm"},
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0),
                                     trust_env=False, follow_redirects=False) as client:
            if await is_cancelled():
                raise asyncio.CancelledError
            # Bound metadata resolution independently of media streaming.
            # Per-read HTTP timeouts alone permit an indefinitely dripping peer.
            try:
                async with asyncio.timeout(RESOLUTION_TIMEOUT_SECONDS):
                    items = await _await_cancellable(_resolve(client, base, url, api_key), is_cancelled)
            except TimeoutError:
                raise EngineFailure(EngineFailureKind.TIMEOUT, "cobalt local resolution timed out") from None
            await on_log("Starting local cobalt media tunnel")
            for index, (target, stem, kind) in enumerate(items):
                if await is_cancelled():
                    raise asyncio.CancelledError
                async with _cancellable_media_response(client, target, is_cancelled) as response:
                    _status(response)
                    mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if kind is not None:
                        suffix = picker_extensions[kind].get(mime)
                        if suffix is None:
                            raise EngineFailure(EngineFailureKind.NO_OUTPUT, "cobalt picker media type mismatch")
                        name = stem + suffix
                    else:
                        name = stem
                        if not (mime.startswith(MEDIA_TYPE_PREFIXES) or mime in MEDIA_TYPES):
                            raise EngineFailure(EngineFailureKind.NO_OUTPUT, "cobalt tunnel did not return media")
                    destination = workdir / name
                    candidate = workdir / (name + ".part")
                    if destination.exists() or destination.is_symlink():
                        raise EngineFailure(EngineFailureKind.UNKNOWN, "cobalt output already exists")
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise EngineFailure(EngineFailureKind.UNKNOWN, "Unexpected cobalt media encoding")
                    length = response.headers.get("content-length")
                    total = int(length) if length and length.isascii() and length.isdecimal() and len(length) <= 20 else None
                    if length is not None and (total is None or total <= 0):
                        raise EngineFailure(EngineFailureKind.NO_OUTPUT, "Invalid cobalt media length")
                    downloaded = 0
                    with candidate.open("xb") as output:
                        partial = candidate
                        async for chunk in _cancellable_chunks(response, is_cancelled):
                            if await is_cancelled():
                                raise asyncio.CancelledError
                            output.write(chunk)
                            downloaded += len(chunk)
                            if total is not None and downloaded > total:
                                raise EngineFailure(EngineFailureKind.NO_OUTPUT, "cobalt media length mismatch")
                            fraction = None if total is None else downloaded / total
                            percent = None if fraction is None else (index + fraction) * 100 / len(items)
                            await on_progress({"state": "downloading", "downloaded_bytes": completed_bytes + downloaded,
                                               "total_bytes": total if len(items) == 1 else None,
                                               "percent": percent, "speed_bytes_per_second": None,
                                               "eta_seconds": None, "filename": name})
                    if not downloaded or (total is not None and downloaded != total):
                        raise EngineFailure(EngineFailureKind.NO_OUTPUT, "Incomplete cobalt media")
                    if await is_cancelled():
                        raise asyncio.CancelledError
                    destination.hardlink_to(partial)
                    outputs.append(destination)
                    partial.unlink()
                    partial = None
                    completed_bytes += downloaded
            if await is_cancelled():
                raise asyncio.CancelledError
            complete = True
            return outputs
    except httpx.HTTPError:
        # Never retain the exception's URL, which may contain tunnel tokens.
        raise EngineFailure(EngineFailureKind.NETWORK, "cobalt local transport failed") from None
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)
        if not complete:
            # One job is one post: do not hand off a partially fetched carousel.
            for output in outputs:
                output.unlink(missing_ok=True)
