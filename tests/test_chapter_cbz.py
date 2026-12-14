"""Real pinned gallery-dl CBZ writer, synthetic public chapter extractor only."""
import asyncio
import base64
import functools
import http.server
import json
import os
import shutil
import threading
import zipfile

import pytest

from app.adapters.gallery_dl import _verify_cbz, run_gallery_dl
from app.gallery_selection import gallery_url_identity
from app.gallery_preview import inspect_gallery_dl
from app.main import validate_engine_settings

CHAPTER = "https://mangadex.org/chapter/01234567-89ab-cdef-0123-456789abcdef"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jP1sAAAAASUVORK5CYII=")


def test_chapter_cbz_is_job_only_and_capability_is_explicit(client, auth_headers):
    ids = [gallery_url_identity("https://cdn.example/one.png")]
    body = {"url": CHAPTER, "engine": "gallery-dl",
            "overrides": {"gallery_item_ids": ids, "gallery_pack_cbz": True}}
    result = client.post("/api/v1/jobs", headers=auth_headers, json=body)
    assert result.status_code == 202, result.text
    assert result.json()["overrides"] == body["overrides"]
    catalog = client.get("/api/v1/engines/gallery-dl/options", headers=auth_headers)
    assert "selected-chapter-cbz-v1" in catalog.json()["capabilities"]
    for url in ("https://example.org/chapter/123", CHAPTER + "?q=1",
                CHAPTER.replace("/chapter/", "/title/"), CHAPTER.replace("https", "http")):
        assert client.post("/api/v1/jobs", headers=auth_headers, json={**body, "url": url}).status_code == 422
    for options in ({"gallery_pack_cbz": True}, {"gallery_items": "1", "gallery_pack_cbz": True},
                    {**body["overrides"], "gallery_pack_cbz": "true"},
                    {**body["overrides"], "gallery_pack_cbz": False},
                    {**body["overrides"], "cookies_file": "account.txt"},
                    {**body["overrides"], "options": {"extractor.filename": "x"}}):
        assert client.post("/api/v1/jobs", headers=auth_headers, json={**body, "overrides": options}).status_code == 422
    with pytest.raises(ValueError):
        validate_engine_settings("gallery-dl", {"gallery_pack_cbz": True})


@pytest.mark.parametrize("names,data", [
    (["00001.png", "00003.png"], b"not an image"),
    (["00003.png", "00001.png"], PNG),
    (["00001.png", "00001.jpg"], PNG),
    (["../00001.png", "00003.png"], PNG),
    (["00001.png"], PNG),
    (["00000.png", "00001.png"], PNG),
    (["00001xpng", "00003.png"], PNG),
])
def test_invalid_archive_never_delivers(tmp_path, names, data):
    path = tmp_path / "chapter.cbz"
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, data)
    with pytest.raises(RuntimeError, match="no files will be delivered"):
        _verify_cbz(path, 2)


def test_real_pinned_cbz_contains_only_selected_pages_in_original_order(tmp_path, monkeypatch):
    executable = shutil.which("gallery-dl")
    assert executable
    site = tmp_path / "site"
    site.mkdir()
    for index in (1, 2, 3):
        (site / f"{index}.png").write_bytes(PNG)
    listing = site / "pages.json"
    listing.write_text(json.dumps([1, 2, 3]))
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    # Reuse the real pinned MangaDex chapter extractor's route and metadata
    # shape. Replace only its external enumeration with controlled local data.
    # CLI, identity DownloadJob subclass, HTTP downloader, path formatter,
    # and native ZipPP are real. No external provider or copyrighted pages.
    (hooks / "sitecustomize.py").write_text(
        "import os\n"
        "from gallery_dl.extractor.mangadex import MangadexChapterExtractor, Message\n"
        "def fixture_items(self):\n"
        "    root = os.environ['FIXTURE_CHAPTER_ORIGIN']\n"
        "    yield Message.Directory, '', {'title': 'Fixture', 'chapter_id': self.uuid}\n"
        "    for page in self.request(root + '/pages.json').json():\n"
        "        yield Message.Url, root + '/' + str(page) + '.png', "
        "{'page': page, 'title': 'Fixture', 'filename': str(page), 'extension': 'png', 'chapter_id': self.uuid}\n"
        "MangadexChapterExtractor.items = fixture_items\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(hooks) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_): pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("FIXTURE_CHAPTER_ORIGIN", root)
    ids = [gallery_url_identity(root + "/3.png"), gallery_url_identity(root + "/1.png")]
    async def noop(_): pass
    async def no(): return False
    def download(folder, pack=True):
        overrides = {"gallery_item_ids": ids}
        if pack:
            overrides["gallery_pack_cbz"] = True
        return asyncio.run(run_gallery_dl(
            executable=executable, url=CHAPTER, workdir=tmp_path / folder,
            global_settings={}, overrides=overrides, cookie_dir=tmp_path / "cookies",
            on_progress=noop, on_log=noop, is_cancelled=no))
    try:
        preview = asyncio.run(inspect_gallery_dl(CHAPTER, executable=executable, max_entries=2, offset=0))
        assert [row["title"] for row in preview["entries"]] == ["Page 1", "Page 2"]
        assert preview["next_offset"] == 2
        final = asyncio.run(inspect_gallery_dl(CHAPTER, executable=executable, max_entries=2, offset=2))
        assert [row["title"] for row in final["entries"]] == ["Page 3"]
        assert not final["has_more"]
        assert {preview["entries"][0]["selection_id"], final["entries"][0]["selection_id"]} == set(ids)
        files = download("packed")
        assert files == [tmp_path / "packed" / "chapter.cbz"]
        with zipfile.ZipFile(files[0]) as archive:
            assert archive.namelist() == ["00001.png", "00003.png"]
            assert all(archive.read(name) == PNG for name in archive.namelist())
        listing.write_text(json.dumps([1, 2]))
        with pytest.raises(RuntimeError):
            download("missing")
        listing.write_text(json.dumps([3, 1, 2]))
        with pytest.raises(RuntimeError, match="no files will be delivered"):
            download("reordered")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
