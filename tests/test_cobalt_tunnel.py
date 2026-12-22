"""Offline boundary tests for the pinned cobalt tunnel response contract."""
import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import pytest

from app.adapters.cobalt_tunnel import eligible_single_post, inspect_cobalt_post, run_cobalt_tunnel
from app.engine_failures import EngineFailure, EngineFailureKind


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://youtu.be/dQw4w9WgXcQ",
    "https://www.instagram.com/p/ABC_123/",
    "https://www.tiktok.com/@author/video/1234",
    "https://x.com/author/status/123",
    "https://www.facebook.com/reel/123",
])
def test_single_posts(url):
    assert eligible_single_post(url)


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/playlist?list=PL123",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123",
    "https://www.youtube.com/@author",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&v=aaaaaaaaaaa",
    "https://www.youtube.com.evil.example/watch?v=dQw4w9WgXcQ",
    "https://www.youtube.com@127.0.0.1/watch?v=dQw4w9WgXcQ",
    "https://www.youtube.com:0/watch?v=dQw4w9WgXcQ",
    "https://www.instagram.com/author/",
    "https://www.tiktok.com/@author",
    "https://x.com/author",
    "https://www.facebook.com/author/videos",
    "https://www.youtube.com/live/dQw4w9WgXcQ",
    "http://www.youtube.com/watch?v=dQw4w9WgXcQ",
])
def test_denied_sources(url):
    assert not eligible_single_post(url)


@pytest.fixture
def local_api():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.server.requests.append(("POST", self.path))
            self.server.authorization.append(self.headers.get("Authorization"))
            self.server.payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            reply = self.server.reply
            if reply is None:
                reply = {"status": "tunnel", "filename": "media.mp4",
                         "url": self.server.base + "/tunnel?id=synthetic-secret"}
            data = json.dumps(reply).encode()
            if self.server.stall_headers == "POST":
                self.server.stalled.set()
                self.server.unstall.wait(5)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.server.requests.append(("GET", self.path))
            self.server.authorization.append(self.headers.get("Authorization"))
            code, mime = self.server.item_responses.get(self.path, (self.server.code, self.server.mime))
            if self.server.stall_headers == self.path:
                self.server.stalled.set()
                self.server.unstall.wait(5)
                return
            self.send_response(code)
            if code == 302:
                self.send_header("Location", self.server.base + "/private")
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(self.server.length))
            self.end_headers()
            if self.path == self.server.stall_path:
                self.wfile.flush()
                self.server.stalled.set()
                self.server.unstall.wait(5)
                return
            self.wfile.write(b"synthetic fixture bytes")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.base = f"http://127.0.0.1:{server.server_port}"
    server.requests = []
    server.authorization = []
    server.reply = None
    server.code = 200
    server.mime = "video/mp4"
    server.item_responses = {}
    server.stall_path = None
    server.stall_headers = None
    server.stalled = Event()
    server.unstall = Event()
    server.length = len(b"synthetic fixture bytes")
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.unstall.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


async def noop(_):
    pass


async def not_cancelled():
    return False


def run(api, directory, **overrides):
    options = dict(url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                   base_url=api.base, workdir=directory, on_progress=noop,
                   on_log=noop, is_cancelled=not_cancelled)
    options.update(overrides)
    return asyncio.run(run_cobalt_tunnel(**options))


def test_real_loopback_stream(local_api, tmp_path):
    files = run(local_api, tmp_path)
    assert files == [tmp_path / "media.mp4"]
    assert files[0].read_bytes() == b"synthetic fixture bytes"
    assert list(tmp_path.iterdir()) == files
    assert local_api.payload["alwaysProxy"] is True
    assert local_api.payload["localProcessing"] == "disabled"
    assert len(local_api.requests) == 2


@pytest.mark.parametrize("reply", [
    {"status": "redirect", "url": "https://example.com/media.mp4", "filename": "media.mp4"},
    {"status": "picker", "picker": [{"url": "http://127.0.0.1/private"}]},
    {"status": "local-processing"},
    {"status": "tunnel", "url": "http://169.254.169.254/tunnel?id=x", "filename": "media.mp4"},
    {"status": "tunnel", "url": "http://127.0.0.1:1/tunnel?id=x", "filename": "media.mp4"},
    {"status": "tunnel", "url": "file:///etc/passwd", "filename": "media.mp4"},
])
def test_reject_unsafe_responses(local_api, tmp_path, reply):
    local_api.reply = reply
    with pytest.raises(EngineFailure):
        run(local_api, tmp_path)
    assert len(local_api.requests) == 1
    assert not list(tmp_path.iterdir())


def test_bad_path_and_filename(local_api, tmp_path):
    for url, name in [(local_api.base + "/private?x=1", "media.mp4"),
                      (local_api.base + "/tunnel?id=x", "../escape"),
                      (local_api.base + "/tunnel?id=x", ".hidden"),
                      (local_api.base + "/tunnel?id=x#fragment", "media.mp4")]:
        local_api.reply = {"status": "tunnel", "url": url, "filename": name}
        with pytest.raises(EngineFailure):
            run(local_api, tmp_path)
    assert all(method == "POST" for method, _ in local_api.requests)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("code,mime,extra", [(302, "video/mp4", 0), (200, "text/html", 0),
                                             (200, "video/mp4", 10), (429, "video/mp4", 0)])
def test_bad_media_response_never_publishes(local_api, tmp_path, code, mime, extra):
    local_api.code, local_api.mime = code, mime
    local_api.length += extra
    with pytest.raises(EngineFailure) as exc:
        run(local_api, tmp_path)
    assert "synthetic-secret" not in str(exc.value)
    assert len(local_api.requests) == 2
    assert not list(tmp_path.iterdir())


def test_cancel_removes_partial(local_api, tmp_path):
    calls = 0
    async def cancel():
        nonlocal calls
        calls += 1
        return calls >= 2
    with pytest.raises(asyncio.CancelledError):
        run(local_api, tmp_path, is_cancelled=cancel)
    assert not list(tmp_path.iterdir())


def test_existing_partial_is_not_overwritten(local_api, tmp_path):
    old = tmp_path / "media.mp4.part"
    old.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        run(local_api, tmp_path)
    assert old.read_bytes() == b"existing"


def test_api_key_only_sent_to_resolution_not_media_tunnel(local_api, tmp_path):
    key = "12345678-1234-4234-8234-123456789abc"
    assert run(local_api, tmp_path, api_key=key) == [tmp_path / "media.mp4"]
    assert local_api.authorization == ["Api-Key " + key, None]


@pytest.mark.parametrize("key", ["wrong", "1234\r\nHeader: injected"])
def test_invalid_local_key_never_sends_request(local_api, tmp_path, key):
    with pytest.raises(ValueError):
        run(local_api, tmp_path, api_key=key)
    assert not local_api.requests


INSTAGRAM_POST = "https://www.instagram.com/p/ABC_123/"


def set_carousel(api):
    api.reply = {"status": "picker", "picker": [
        {"type": "photo", "url": api.base + "/tunnel?id=photo", "thumb": "https://example.com/thumb.jpg"},
        {"type": "video", "url": api.base + "/tunnel?id=video"},
    ]}
    api.item_responses = {
        "/tunnel?id=photo": (200, "image/jpeg"),
        "/tunnel?id=video": (200, "video/mp4"),
    }


def test_instagram_carousel_returns_all_items(local_api, tmp_path):
    set_carousel(local_api)
    files = run(local_api, tmp_path, url=INSTAGRAM_POST)
    assert files == [tmp_path / "instagram_item_01.jpg", tmp_path / "instagram_item_02.mp4"]
    assert all(f.read_bytes() == b"synthetic fixture bytes" for f in files)
    assert sorted(tmp_path.iterdir()) == sorted(files)
    assert local_api.requests == [("POST", "/"), ("GET", "/tunnel?id=photo"), ("GET", "/tunnel?id=video")]


def test_picker_validates_all_tunnels_before_fetching(local_api, tmp_path):
    set_carousel(local_api)
    local_api.reply["picker"][1]["url"] = "https://example.com/video.mp4"
    with pytest.raises(EngineFailure):
        run(local_api, tmp_path, url=INSTAGRAM_POST)
    assert local_api.requests == [("POST", "/")]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", [(429, "video/mp4"), (200, "text/html"), (200, "image/jpeg")])
def test_picker_rolls_back_first_item_if_second_fails(local_api, tmp_path, failure):
    set_carousel(local_api)
    local_api.item_responses["/tunnel?id=video"] = failure
    with pytest.raises(EngineFailure):
        run(local_api, tmp_path, url=INSTAGRAM_POST)
    assert len(local_api.requests) == 3
    assert not list(tmp_path.iterdir())


def test_picker_collision_preserves_existing_file(local_api, tmp_path):
    set_carousel(local_api)
    existing = tmp_path / "instagram_item_02.mp4"
    existing.write_bytes(b"existing")
    with pytest.raises(EngineFailure):
        run(local_api, tmp_path, url=INSTAGRAM_POST)
    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"existing"


def test_picker_rejects_duplicate_tunnel(local_api, tmp_path):
    set_carousel(local_api)
    local_api.reply["picker"][1]["url"] = local_api.reply["picker"][0]["url"]
    with pytest.raises(EngineFailure):
        run(local_api, tmp_path, url=INSTAGRAM_POST)
    assert local_api.requests == [("POST", "/")]


def test_picker_is_not_general_playlist_or_audio_admission(local_api, tmp_path):
    set_carousel(local_api)
    with pytest.raises(EngineFailure):
        run(local_api, tmp_path)
    local_api.reply["audio"] = local_api.base + "/tunnel?id=audio"
    with pytest.raises(EngineFailure):
        run(local_api, tmp_path, url=INSTAGRAM_POST)
    assert all(method == "POST" for method, _ in local_api.requests)


def test_inspection_returns_unknown_single_item_without_media_fetch(local_api):
    result = asyncio.run(inspect_cobalt_post(
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ", base_url=local_api.base,
    ))
    assert result == (None,)
    assert local_api.requests == [("POST", "/")]


def test_inspection_preserves_carousel_types_but_never_returns_urls(local_api):
    set_carousel(local_api)
    result = asyncio.run(inspect_cobalt_post(url=INSTAGRAM_POST, base_url=local_api.base))
    assert result == ("photo", "video")
    assert local_api.requests == [("POST", "/")]


def test_inspection_rejects_bad_carousel_before_reporting_any_items(local_api):
    set_carousel(local_api)
    local_api.reply["picker"][1]["url"] = "https://example.com/video.mp4"
    with pytest.raises(EngineFailure):
        asyncio.run(inspect_cobalt_post(url=INSTAGRAM_POST, base_url=local_api.base))
    assert local_api.requests == [("POST", "/")]


@pytest.mark.parametrize("source", ["https://www.youtube.com/playlist?list=PL123",
                                    "https://www.youtube.com/@author",
                                    "https://example.org/post"])
def test_inspection_denies_non_posts_without_request(local_api, source):
    with pytest.raises(EngineFailure):
        asyncio.run(inspect_cobalt_post(url=source, base_url=local_api.base))
    assert local_api.requests == []


def test_download_resolution_has_absolute_deadline(local_api, tmp_path, monkeypatch):
    from app.adapters import cobalt_tunnel

    cancelled = []

    async def stalled_resolution(*args):
        try:
            await asyncio.sleep(60)
        finally:
            cancelled.append(True)

    monkeypatch.setattr(cobalt_tunnel, "RESOLUTION_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(cobalt_tunnel, "_resolve", stalled_resolution)
    with pytest.raises(EngineFailure, match="local resolution timed out") as exc:
        run(local_api, tmp_path)
    assert exc.value.kind == EngineFailureKind.TIMEOUT
    assert cancelled == [True]
    assert not local_api.requests
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("carousel", [False, True])
def test_cancel_during_stalled_media_read_rolls_back(local_api, tmp_path, carousel):
    if carousel:
        set_carousel(local_api)
        local_api.stall_path = "/tunnel?id=video"
    else:
        local_api.stall_path = "/tunnel?id=synthetic-secret"

    async def cancel():
        return local_api.stalled.is_set()

    async def exercise():
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(3):
                await run_cobalt_tunnel(
                    url=INSTAGRAM_POST if carousel else "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    base_url=local_api.base, workdir=tmp_path, on_progress=noop,
                    on_log=noop, is_cancelled=cancel,
                )

    try:
        asyncio.run(exercise())
        assert local_api.stalled.is_set()
        assert not list(tmp_path.iterdir())
        assert local_api.requests[-1] == ("GET", local_api.stall_path)
    finally:
        local_api.unstall.set()


@pytest.mark.parametrize("phase", ["resolution", "media", "carousel"])
def test_cancel_before_response_headers(local_api, tmp_path, phase):
    if phase == "carousel":
        set_carousel(local_api)
        local_api.stall_headers = "/tunnel?id=video"
    elif phase == "media":
        local_api.stall_headers = "/tunnel?id=synthetic-secret"
    else:
        local_api.stall_headers = "POST"

    async def cancel():
        return local_api.stalled.is_set()

    async def exercise():
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(3):
                await run_cobalt_tunnel(
                    url=INSTAGRAM_POST if phase == "carousel" else "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    base_url=local_api.base, workdir=tmp_path, on_progress=noop,
                    on_log=noop, is_cancelled=cancel,
                )

    try:
        asyncio.run(exercise())
        assert local_api.stalled.is_set()
        assert len(local_api.requests) == {"resolution": 1, "media": 2, "carousel": 3}[phase]
        assert not list(tmp_path.iterdir())
    finally:
        local_api.unstall.set()
