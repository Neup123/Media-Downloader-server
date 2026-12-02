import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.adapters.streamlink import live_page_provider, recording_offer, run_streamlink
from app.discovery import summarize_metadata
from app.db import Job
from app.cookies import store_cookie_file
from app.engine_failures import EngineFailure, EngineFailureKind

YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
TWITCH = "https://www.twitch.tv/fixture_channel"


@pytest.mark.parametrize("url, extractor", [(YOUTUBE, "Youtube"), (TWITCH, "TwitchStream")])
def test_positive_live_offer_only_when_enabled(client, auth_headers, monkeypatch, url, extractor):
    monkeypatch.setattr("app.main.preflight_source_dns", lambda _: None)
    meta = {"id": "test", "title": "live", "extractor_key": extractor, "is_live": True, "live_status": "is_live"}
    async def preview(*args, **kwargs):
        return summarize_metadata(meta, 50)
    monkeypatch.setattr("app.main.inspect_ytdlp", preview)
    def inspect():
        response = client.post("/api/v1/preview", headers=auth_headers, json={"url": url})
        assert response.status_code == 200
        return response.json()
    assert "recording_engine" not in inspect()
    assert client.put("/api/v1/engines/streamlink/policy", headers=auth_headers, json={"enabled": True}).status_code == 200
    assert inspect()["recording_engine"] == "streamlink"
    meta["is_live"] = False
    meta["live_status"] = "was_live"
    assert "recording_engine" not in inspect()


@pytest.mark.parametrize("url", [
    "https://youtube.com.evil.example/watch?v=abcdefghijk",
    "https://www.twitch.tv/videos/123", "https://www.twitch.tv/directory",
    "https://www.youtube.com/playlist?list=123", "http://www.twitch.tv/channel",
    "https://user@www.twitch.tv/channel", "https://www.twitch.tv:444/channel",
    "https://www.youtube.com/watch?v=abcdefghijk&v=12345678901",
])
def test_provider_boundary(url):
    assert live_page_provider(url) is None
    assert not recording_offer(url, {"kind":"video","extractor":"Youtube","is_live":True})


def test_mismatched_playlist_and_conflicting_metadata_never_offer():
    for change in ({"extractor":"Generic"}, {"kind":"playlist"}, {"is_live":False}, {"live_status":"was_live"}):
        assert not recording_offer(YOUTUBE, {**{"kind":"video","extractor":"Youtube","is_live":True}, **change})


def test_owned_recording_admission_and_graceful_stop(client, auth_headers):
    body = {"engine":"streamlink","url":YOUTUBE,"owner_id":"alice",
            "delivery":{"mode":"webdav","webdav_url":"https://cloud.example.org/remote.php/dav/files/alice",
                        "username":"alice","app_password":"synthetic"}}
    assert client.post("/api/v1/jobs",headers=auth_headers,json=body).status_code == 422
    client.put("/api/v1/engines/streamlink/policy",headers=auth_headers,json={"enabled":True})
    assert client.post("/api/v1/jobs",headers=auth_headers,json={**body,"url":"https://example.org/live"}).status_code == 422
    accepted=client.post("/api/v1/jobs",headers=auth_headers,json=body)
    assert accepted.status_code == 202, accepted.text
    jid=accepted.json()["id"]
    with client.app.state.session_factory() as session:
        job=session.get(Job,jid)
        job.status="downloading"
        session.commit()
    assert client.get("/api/v1/jobs/"+jid,headers=auth_headers).json()["can_stop"]
    for _ in range(2):
        result=client.post("/api/v1/jobs/"+jid+"/stop",headers=auth_headers)
        assert result.status_code==200 and result.json()["stop_requested"]


def test_recording_uses_private_cookie_jar_and_cleans_up(settings, monkeypatch, tmp_path):
    data=b"# Netscape HTTP Cookie File\n.example.org\tTRUE\t/\tTRUE\t0\tid\tsynthetic-private\n"
    vault=tmp_path/"cookies"
    store_cookie_file(vault,"example.org.txt",data,settings.encryption_key)
    work=tmp_path/"work"
    captured=[]
    async def fake_cli(**kw):
        argv=kw["argv"]
        jar=Path(argv[argv.index("--http-cookies-file")+1])
        captured.append(jar)
        assert jar.read_bytes()==data and jar.stat().st_mode & 0o777==0o600
        assert "synthetic-private" not in str(argv)
        assert "--http-cookie" not in argv and not kw["log_cli_output"]
        raise EngineFailure(EngineFailureKind.AUTH_REQUIRED,"synthetic authentication failure")
    monkeypatch.setattr("app.adapters.streamlink.run_cli",fake_cli)
    from app.cookies import CookieAuthenticationRejected
    async def no(*args): return False
    with pytest.raises(CookieAuthenticationRejected):
        asyncio.run(run_streamlink(executable="streamlink",url="https://example.org/live",workdir=work,
            quality="best",on_progress=no,on_log=no,is_cancelled=no,is_stopped=no,
            cookie_dir=vault,cookies_file="example.org.txt",encryption_key=settings.encryption_key))
    assert captured and not captured[0].exists()
