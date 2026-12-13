"""Read-only, owner/exact-link scoped evidence; never a speculative auth probe."""
import base64
import hashlib

from app.cookies import current_cookie_auth_fingerprint
from app.db import CookieAuthRejection, Job
from app.job_states import JobFailureReason

URL = "https://media.example.test/private.m3u8"
CONTENT = b"# Netscape HTTP Cookie File\nmedia.example.test\tFALSE\t/\tTRUE\t0\tid\tfixture\n"


def name(owner, site="media.example.test"):
    return "nc-" + hashlib.sha256(owner.encode()).hexdigest()[:24] + "-" + site + ".txt"


def seed(client, owner="alice", url=URL, engine="n-m3u8dl-re", status="failed", reason=True):
    with client.app.state.session_factory() as session:
        session.add(Job(owner_id=owner, url=url, engine=engine, status=status,
                        failure_reason=JobFailureReason.COOKIE_AUTH_REQUIRED if reason else None))
        session.commit()


def check(client, headers, owner="alice", url=URL, filename=None):
    data = {"owner_id": owner, "url": url}
    if filename is not None:
        data["cookies_file"] = filename
    reply = client.post("/api/v1/cookie-remedy", headers=headers, json=data)
    assert reply.status_code == 200
    assert set(reply.json()) == {"required"}
    return reply.json()["required"]


def enable(client, headers):
    assert client.put("/api/v1/engines/n-m3u8dl-re/policy", headers=headers,
                      json={"enabled": True}).status_code == 200


def upload(client, headers, path):
    assert client.put(path, headers=headers,
                      json={"content_base64": base64.b64encode(CONTENT).decode()}).status_code == 200


def test_exact_owner_and_link_only(client, auth_headers):
    enable(client, auth_headers)
    assert not check(client, auth_headers)
    seed(client)
    assert check(client, auth_headers)
    assert not check(client, auth_headers, owner="bob")
    assert not check(client, auth_headers, url=URL + "?different=1")
    assert not check(client, auth_headers, url="https://media.example.test/page")
    assert client.post("/api/v1/cookie-remedy", json={"owner_id": "alice", "url": URL}).status_code == 401
    assert client.put("/api/v1/engines/n-m3u8dl-re/policy", headers=auth_headers,
                      json={"enabled": False}).status_code == 200
    assert not check(client, auth_headers)


def test_later_success_or_active_attempt_suppresses_old_failure(client, auth_headers):
    enable(client, auth_headers)
    seed(client)
    assert check(client, auth_headers)
    seed(client, engine="yt-dlp", status="completed", reason=False)
    assert not check(client, auth_headers)
    seed(client)
    assert check(client, auth_headers)
    seed(client, status="queued", reason=False)
    assert not check(client, auth_headers)


def test_rejected_generation_and_replacement(client, settings, auth_headers):
    enable(client, auth_headers)
    seed(client)
    filename = name("alice")
    route = "/api/v1/cookies/" + filename
    upload(client, auth_headers, route)
    assert not check(client, auth_headers, filename=filename)
    path = settings.data_dir / "cookies" / filename
    with client.app.state.session_factory() as session:
        session.add(CookieAuthRejection(filename=filename, fingerprint=current_cookie_auth_fingerprint(path)))
        session.commit()
    assert check(client, auth_headers, filename=filename)
    upload(client, auth_headers, route)
    assert not check(client, auth_headers, filename=filename)
    assert client.delete(route, headers=auth_headers).status_code == 200
    assert check(client, auth_headers)


def test_silent_fallback_never_disclosed(client, auth_headers):
    enable(client, auth_headers)
    seed(client)
    route = "/api/v1/provided-cookies/media.example.test"
    upload(client, auth_headers, route)
    assert not check(client, auth_headers)
    assert client.delete(route, headers=auth_headers).status_code == 200
    assert check(client, auth_headers)


def test_foreign_or_unrelated_selection_is_refused(client, auth_headers):
    enable(client, auth_headers)
    seed(client)
    for filename in [name("bob"), name("alice", "other.example.test"), name("alice", "../example.test")]:
        result = client.post("/api/v1/cookie-remedy", headers=auth_headers,
                             json={"owner_id": "alice", "url": URL, "cookies_file": filename})
        assert result.status_code == 422
        assert filename not in result.text


def test_general_link_only_matches_actual_auto_route(client, auth_headers):
    url = "https://media.example.test/watch/123"
    seed(client, url=url, engine="yt-dlp")
    assert check(client, auth_headers, url=url)
    # Different engine, different link, and later non-auth failure do not
    # inherit the original source's authentication requirement.
    seed(client, url=url, engine="gallery-dl")
    assert not check(client, auth_headers, url=url)
    seed(client, url=url, engine="yt-dlp", reason=False)
    assert not check(client, auth_headers, url=url)
    seed(client, url=url, engine="yt-dlp")
    assert check(client, auth_headers, url=url)
    assert client.put("/api/v1/engines/yt-dlp/policy", headers=auth_headers,
                      json={"enabled": False}).status_code == 200
    assert not check(client, auth_headers, url=url)


def test_recording_remedy_only_for_admitted_live_source(client, auth_headers):
    url = "https://www.twitch.tv/fixture"
    assert client.put("/api/v1/engines/streamlink/policy", headers=auth_headers,
                      json={"enabled": True}).status_code == 200
    seed(client, url=url, engine="streamlink")
    payload = {"url": url, "owner_id": "alice", "engine": "streamlink"}
    def remedy(**extra):
        response = client.post("/api/v1/cookie-remedy", headers=auth_headers, json={**payload, **extra})
        assert response.status_code == 200
        return response.json()["required"]
    assert remedy()
    assert not remedy(owner_id="bob")
    assert not remedy(url="https://www.twitch.tv/other")
    assert not remedy(engine="yt-dlp")
    seed(client, url="https://example.test/recording", engine="streamlink")
    assert not remedy(url="https://example.test/recording")
    assert client.put("/api/v1/engines/streamlink/policy", headers=auth_headers,
                      json={"enabled": False}).status_code == 200
    assert not remedy()
