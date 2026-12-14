"""Read-only chapter directory: actual pinned DataJob, synthetic metadata only."""
import asyncio
import json
import os
import shutil

import pytest
from gallery_dl.extractor.message import Message
from app.discovery import PreviewError
from app.gallery_preview import inspect_gallery_dl, summarize_chapter_directory, _chapter_timestamp
from app.schemas import MediaPreviewOut

MANGA = "01234567-89ab-cdef-0123-456789abcdef"
TITLE = "https://mangadex.org/title/" + MANGA + "/example"
IDS = [f"00000000-0000-4000-8000-{i:012d}" for i in range(1, 5)]


def record(index, count=3):
    identity = IDS[index - 1]
    return [Message.Queue, "https://mangadex.org/chapter/" + identity,
            {"chapter_id": identity, "manga_id": MANGA, "manga": "Synthetic series",
             "chapter": index, "chapter_minor": "", "count": count, "lang": "en",
             "title": "Synthetic", "_external_url": "https://example.test/secret?token=hidden"}]


def test_publish_date_metadata_is_utc_and_never_invented():
    row = record(1)
    row[2]["date"] = "2026-12-14 06:00:00"
    result = summarize_chapter_directory([row], 2, 0, MANGA)
    assert result["entries"][0]["timestamp"] == 1797228000
    assert _chapter_timestamp("2026-12-14T08:00:00+02:00") == result["entries"][0]["timestamp"]
    for invalid in (None, "", "not a date", 3, True, "1900-01-01 00:00:00"):
        assert _chapter_timestamp(invalid) is None


def test_directory_skips_unavailable_without_changing_source_offsets():
    result = summarize_chapter_directory([record(1), record(2, 0), record(3)], 2, 0, MANGA)
    MediaPreviewOut.model_validate(result)
    assert result["kind"] == "chapters"
    assert result["title"] == "Synthetic series"
    assert result["has_more"] and result["next_offset"] == 2
    assert len(result["entries"]) == 1
    entry = result["entries"][0]
    assert entry["index"] == 1
    assert entry["chapter_source"] == "https://mangadex.org/chapter/" + IDS[0]
    assert entry["chapter_page_count"] == 3 and "selection_id" not in entry
    assert "secret" not in json.dumps(result) and "token=" not in json.dumps(result)
    empty_window = summarize_chapter_directory([record(2, 0), record(3)], 1, 1, MANGA)
    assert empty_window["entries"] == [] and empty_window["next_offset"] == 2


@pytest.mark.parametrize("change", [
    {"chapter_id": IDS[1]}, {"manga_id": IDS[1]}, {"count": True},
    {"count": -1}, {"count": "3"},
])
def test_bad_chapter_metadata_rejected(change):
    row = record(1)
    row[2].update(change)
    with pytest.raises(PreviewError):
        summarize_chapter_directory([row], 2, 0, MANGA)


@pytest.mark.parametrize("url", [
    "https://example.org/chapter/" + IDS[0],
    "https://mangadex.org/chapter/" + IDS[0] + "?token=hidden",
    "https://user@mangadex.org/chapter/" + IDS[0],
    "http://mangadex.org/chapter/" + IDS[0],
    123, [], None,
])
def test_noncanonical_chapter_reference_is_never_forwarded(url):
    row = record(1)
    row[1] = url
    with pytest.raises(PreviewError):
        summarize_chapter_directory([row], 2, 0, MANGA)


def test_duplicate_mixed_or_error_records_fail_closed():
    for rows in ([record(1), record(1)], [record(1), [-1, {"message": "secret"}]],
                 [[Message.Url, "https://cdn.example/a.png", {}]]):
        with pytest.raises(PreviewError) as failure:
            summarize_chapter_directory(rows, 2, 0, MANGA)
        assert "secret" not in str(failure.value)


def test_api_explicit_opt_in_and_old_client_behavior(client, auth_headers, monkeypatch):
    calls = []

    async def preview(url, *, max_entries, offset, **kwargs):
        calls.append((url, kwargs))
        if kwargs.get("allow_chapter_listing") is not True:
            raise PreviewError("Nested gallery or chapter selection is not supported yet")
        return summarize_chapter_directory([record(1)], max_entries, offset, MANGA)

    monkeypatch.setattr("app.main.inspect_gallery_dl", preview)
    monkeypatch.setattr("app.main.preflight_source_dns", lambda _: None)
    body = {"url": TITLE, "engine": "gallery-dl", "max_entries": 2}
    assert client.post("/api/v1/preview", headers=auth_headers, json=body).status_code == 422
    assert calls == [(TITLE, {})]
    for extra in ({"engine": "yt-dlp"}, {"url": "https://example.org/title/123"},
                  {"allow_original_fallback": True}, {"allow_chapter_listing": "true"},
                  {"offset": 1001}):
        bad = {**body, "allow_chapter_listing": True, **extra}
        assert client.post("/api/v1/preview", headers=auth_headers, json=bad).status_code == 422
    assert len(calls) == 1
    result = client.post("/api/v1/preview", headers=auth_headers,
                         json={**body, "allow_chapter_listing": True})
    assert result.status_code == 200, result.text
    assert result.json()["kind"] == "chapters"
    assert result.json()["entries"][0]["chapter_page_count"] == 3
    assert calls[-1] == (TITLE, {"allow_chapter_listing": True})


def test_actual_pinned_unresolved_directory_range_never_follows_children(tmp_path, monkeypatch):
    executable = shutil.which("gallery-dl")
    assert executable
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "from gallery_dl.extractor.mangadex import MangadexMangaExtractor, MangadexChapterExtractor, Message\n"
        "def items(self):\n"
        "    expected = {'order[volume]': None, 'order[chapter]': None, 'order[publishAt]': 'desc'}\n"
        "    if self.config('api-parameters') != expected:\n"
        "        raise AssertionError('Missing provider-side newest-first ordering')\n"
        "    for i in range(1, 5):\n"
        "        child = f'00000000-0000-4000-8000-{i:012d}'\n"
        "        yield Message.Queue, f'https://mangadex.org/chapter/{child}', "
        "{'manga': 'Synthetic series', 'manga_id': self.uuid, 'chapter_id': child, 'chapter': i, "
        "'count': 0 if i == 2 else 3, 'lang': 'en', '_extractor': MangadexChapterExtractor}\n"
        "def forbidden(self):\n"
        "    raise AssertionError('Chapter extraction must not be called')\n"
        "MangadexMangaExtractor.items = items\n"
        "MangadexChapterExtractor.items = forbidden\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(hooks) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    first = asyncio.run(inspect_gallery_dl(TITLE, executable=executable, max_entries=2,
                                           allow_chapter_listing=True))
    assert [entry["index"] for entry in first["entries"]] == [1]
    assert first["next_offset"] == 2
    second = asyncio.run(inspect_gallery_dl(TITLE, executable=executable, max_entries=2, offset=2,
                                            allow_chapter_listing=True))
    assert [entry["index"] for entry in second["entries"]] == [3, 4]
    assert not second["has_more"]
    assert second["entries"][1]["chapter_source"].endswith(IDS[3])
    with pytest.raises(PreviewError):
        asyncio.run(inspect_gallery_dl(TITLE, executable=executable, max_entries=2))
