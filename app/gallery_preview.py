"""Metadata-only gallery-dl preview primitive; no job or download submission.

Uses the pinned gallery-dl CLI's documented --dump-json and --range flags.
Only flat direct-file message streams are supported. Child extractors are
not recursively resolved: chapter selection needs its own stable contract.
The authenticated Core preview endpoint uses this same flat selection contract.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from urllib.parse import urlsplit

from gallery_dl.extractor.message import Message

from app.adapters.process_env import downloader_environment
from app.discovery import (
    PREVIEW_TIMEOUT_SECONDS, PreviewError, _optional_bytes, _optional_text,
    read_bounded_preview, summarize_metadata, terminate_preview_process,
)

from app.gallery_transport import commons_cli_options
from app.gallery_selection import MAX_GALLERY_OFFSET, MAX_GALLERY_PAGE, gallery_url_identity, mangadex_source_id


def _validate_window(max_entries: int, offset: int) -> None:
    if type(max_entries) is not int or not 1 <= max_entries <= MAX_GALLERY_PAGE:
        raise ValueError(f"max_entries must be between 1 and {MAX_GALLERY_PAGE}")
    if type(offset) is not int or not 0 <= offset <= MAX_GALLERY_OFFSET:
        raise ValueError(f"gallery preview offset must be between 0 and {MAX_GALLERY_OFFSET}")


def _safe_title(value: object, limit: int = 500) -> str | None:
    title = _optional_text(value, limit)
    if title is None or "://" in title or any(ord(c) < 32 for c in title):
        return None
    return title


def _public_thumbnail(value: object) -> str | None:
    # Never substitute the actual download URL for a thumbnail, or return
    # query-bearing/signed URLs. Only an explicitly named thumbnail is used.
    url = _optional_text(value, 4096)
    if not url or url != value:
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            return None
        from app.security import validate_target_url
        return validate_target_url(url, "gallery-dl", allow_private=False)
    except ValueError:
        return None


def summarize_gallery_messages(messages: object, max_entries: int, offset: int = 0, *,
                               chapter_id: str | None = None) -> dict:
    _validate_window(max_entries, offset)
    if not isinstance(messages, list):
        raise PreviewError("Invalid gallery metadata response")
    entries = []
    identities = []
    title = None
    for message in messages:
        if not isinstance(message, list) or not message or type(message[0]) is not int:
            raise PreviewError("Invalid gallery metadata message")
        kind = message[0]
        if kind == Message.Directory:
            if len(message) != 2 or not isinstance(message[1], dict):
                raise PreviewError("Invalid gallery directory metadata")
            title = title or _safe_title(message[1].get("title"))
            continue
        if kind == Message.Queue:
            raise PreviewError("Nested gallery or chapter selection is not supported yet")
        if kind != Message.Url or len(message) != 3 or not isinstance(message[2], dict):
            # DataJob can report an embedded error despite exiting zero.
            raise PreviewError("Gallery metadata extraction did not complete")
        data = message[2]
        identities.append(gallery_url_identity(message[1]))
        if len(entries) >= max_entries + 1:
            raise PreviewError("Gallery extractor exceeded the requested range")
        index = offset + len(entries) + 1
        if chapter_id is not None:
            # The pinned chapter extractor emits the same chapter title for
            # every page. Use its explicit page number, not that title or the
            # CDN filename. Require the exact requested chapter and range.
            if (data.get("chapter_id") != chapter_id or type(data.get("page")) is not int
                    or data["page"] != index):
                raise PreviewError("Chapter page metadata did not match the requested source and order")
            entry_title = f"Page {index}"
        else:
            entry_title = _safe_title(data.get("title")) or _safe_title(data.get("filename")) or f"Item {index}"
        # Do not expose arbitrary source IDs (they may be URLs), actual file
        # URLs, metadata dictionaries, tokens, cookies or HTTP headers.
        entries.append({
            "id": str(index),
            "title": entry_title,
            "thumbnail": _public_thumbnail(data.get("thumbnail")),
            "filesize": _optional_bytes(data.get("filesize")),
        })
    if not entries and offset == 0:
        raise PreviewError("No selectable gallery files were reported")
    result = summarize_metadata({
        "title": title or "Image gallery",
        "extractor_key": "gallery-dl",
        "entries": entries,
    }, max_entries, offset)
    for entry, identity in zip(result["entries"], identities):
        entry["selection_id"] = identity
    return result


def _chapter_timestamp(value: object) -> int | None:
    # The pinned extractor serializes publishAt as a naive UTC datetime.
    if not isinstance(value, str) or not 10 < len(value) <= 40:
        return None
    try:
        date = datetime.fromisoformat(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        timestamp = int(date.timestamp())
        return timestamp if 0 <= timestamp <= 253402300799 else None
    except (ValueError, OverflowError, OSError):
        return None


def summarize_chapter_directory(messages: object, max_entries: int, offset: int, manga_id: str) -> dict:
    """Bounded, unresolved child records; never follow a child or reveal media URLs."""
    _validate_window(max_entries, offset)
    if not isinstance(messages, list):
        raise PreviewError("Invalid chapter directory metadata")
    raw = []
    sources = []
    title = None
    seen = set()
    for message in messages:
        if (not isinstance(message, list) or len(message) != 3
                or type(message[0]) is not int or message[0] != Message.Queue or not isinstance(message[2], dict)):
            raise PreviewError("Chapter directory extraction did not complete")
        data = message[2]
        child_id = mangadex_source_id(message[1], chapter=True)
        if (not child_id or data.get("chapter_id") != child_id or data.get("manga_id") != manga_id
                or child_id in seen or len(raw) >= max_entries + 1):
            raise PreviewError("Chapter directory did not match the requested source or window")
        seen.add(child_id)
        title = title or _safe_title(data.get("manga"))
        count = data.get("count")
        if type(count) is not int or count < 0:
            raise PreviewError("Invalid chapter page count")
        # Zero-page records may link to an external publisher. Do not follow
        # them or offer them as downloadable chapters. Consume their offset.
        if count == 0:
            raw.append(None)
            sources.append(None)
            continue
        label = f"Chapter {offset + len(raw) + 1}"
        number = data.get("chapter")
        minor = _safe_title(data.get("chapter_minor"), 24) or ""
        if type(number) is int and number >= 0:
            label = f"Chapter {number}{minor}"
        language = _safe_title(data.get("lang"), 16)
        name = _safe_title(data.get("title"), 350)
        if name:
            label += f" · {name}"
        if language:
            label += f" ({language})"
        raw.append({"id": str(offset + len(raw) + 1), "title": label,
                    "timestamp": _chapter_timestamp(data.get("date"))})
        sources.append((f"https://mangadex.org/chapter/{child_id}", count))
    if not raw and offset == 0:
        raise PreviewError("No chapter records were reported")
    result = summarize_metadata({"title": title or "Manga chapters", "extractor_key": "gallery-dl",
                                 "entries": raw}, max_entries, offset)
    result["kind"] = "chapters"
    for entry in result["entries"]:
        source, count = sources[entry["index"] - offset - 1]
        entry["chapter_source"] = source
        entry["chapter_page_count"] = count
    return result


async def inspect_gallery_dl(
    url: str, *, max_entries: int = 50, offset: int = 0,
    executable: str = "gallery-dl", timeout_seconds: float = PREVIEW_TIMEOUT_SECONDS,
    allow_chapter_listing: bool = False,
) -> dict:
    """Only metadata; no config, authentication, external child resolution or files."""
    _validate_window(max_entries, offset)
    from app.security import validate_target_url
    url = validate_target_url(url, "gallery-dl", allow_private=False)
    manga_id = mangadex_source_id(url, chapter=False) if allow_chapter_listing else None
    if allow_chapter_listing and manga_id is None:
        raise ValueError("Chapter directory requires a supported public manga title")
    # Caller must apply existing public DNS/egress enforcement before exposure.
    # Sort at the provider, before --child-range. Sorting each window
    # locally would misorder later pages. Requests omits None-valued keys.
    chapter_options = ["-o", 'extractor.mangadex.api-parameters={"order[volume]":null,"order[chapter]":null,"order[publishAt]":"desc"}'] if manga_id else []
    argv = [
        executable, "--config-ignore", "--no-input", "--no-colors",
        "--dump-json", "--child-range" if manga_id else "--range", f"{offset + 1}-{offset + max_entries + 1}",
        "-o", "extractor.retries=0", *commons_cli_options(url, flat=True), *chapter_options, "--", url,
    ]
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env=downloader_environment(),
        )
    except OSError as exc:
        raise PreviewError("Gallery metadata engine is unavailable") from exc
    try:
        raw = await read_bounded_preview(process, timeout_seconds)
        try:
            code = await asyncio.wait_for(process.wait(), timeout=3)
        except asyncio.TimeoutError as exc:
            raise PreviewError("Gallery metadata inspection timed out") from exc
        if code != 0:
            raise PreviewError("Gallery metadata extraction failed")
        try:
            messages = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise PreviewError("Gallery engine returned invalid metadata") from exc
        if manga_id is not None:
            return summarize_chapter_directory(messages, max_entries, offset, manga_id)
        chapter_id = mangadex_source_id(url, chapter=True)
        return summarize_gallery_messages(messages, max_entries, offset, chapter_id=chapter_id)
    finally:
        await terminate_preview_process(process)
