import pytest

from app.adapters.streamlink import live_page_provider, recording_offer
from app.discovery import summarize_metadata


YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
TWITCH = "https://www.twitch.tv/fixture_channel"


@pytest.mark.parametrize("url, extractor", [(YOUTUBE, "Youtube"), (TWITCH, "TwitchStream")])
def test_positive_live_offer_only_when_enabled(client, auth_headers, monkeypatch, url, extractor):
    monkeypatch.setattr("app.main.preflight_source_dns", lambda _: None)
    metadata = {
        "id": "test", "title": "live", "extractor_key": extractor,
        "is_live": True, "live_status": "is_live",
    }

    async def preview(*args, **kwargs):
        return summarize_metadata(metadata, 50)

    monkeypatch.setattr("app.main.inspect_ytdlp", preview)

    def inspect():
        response = client.post("/api/v1/preview", headers=auth_headers, json={"url": url})
        assert response.status_code == 200
        return response.json()

    assert "recording_engine" not in inspect()
    assert client.put(
        "/api/v1/engines/streamlink/policy", headers=auth_headers, json={"enabled": True},
    ).status_code == 200
    assert inspect()["recording_engine"] == "streamlink"
    metadata["is_live"] = False
    metadata["live_status"] = "was_live"
    assert "recording_engine" not in inspect()


@pytest.mark.parametrize("url", [
    "https://youtube.com.evil.example/watch?v=abcdefghijk",
    "https://www.twitch.tv/videos/123",
    "https://www.twitch.tv/directory",
    "https://www.youtube.com/playlist?list=123",
    "http://www.twitch.tv/channel",
    "https://user@www.twitch.tv/channel",
    "https://www.twitch.tv:444/channel",
    "https://www.youtube.com/watch?v=abcdefghijk&v=12345678901",
])
def test_provider_boundary(url):
    assert live_page_provider(url) is None
    assert not recording_offer(url, {"kind": "video", "extractor": "Youtube", "is_live": True})


def test_mismatched_playlist_and_conflicting_metadata_never_offer():
    baseline = {"kind": "video", "extractor": "Youtube", "is_live": True}
    for change in (
        {"extractor": "Generic"}, {"kind": "playlist"}, {"is_live": False},
        {"live_status": "was_live"},
    ):
        assert not recording_offer(YOUTUBE, {**baseline, **change})


def test_provider_shapes_are_exact_and_do_not_claim_liveness():
    assert live_page_provider(YOUTUBE) == "youtube"
    assert live_page_provider("https://youtu.be/abcdefghijk") == "youtube"
    assert live_page_provider("https://www.youtube.com/live/abcdefghijk") == "youtube"
    assert live_page_provider(TWITCH) == "twitch"
    assert not recording_offer(YOUTUBE, {"kind": "video", "extractor": "Youtube"})
