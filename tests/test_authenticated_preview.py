"""Synthetic authenticated metadata, current generation evidence and owner isolation."""
import base64
import hashlib

from app.discovery import PreviewError, summarize_metadata

SOURCE = "https://media.example.test/watch"
CONTENT = b"# Netscape HTTP Cookie File\nmedia.example.test\tFALSE\t/\tTRUE\t0\tid\tfixture\n"


def name(owner, site="media.example.test"):
    return "nc-" + hashlib.sha256(owner.encode()).hexdigest()[:24] + "-" + site + ".txt"


def upload(client, headers, route):
    assert client.put(route, headers=headers,
                      json={"content_base64": base64.b64encode(CONTENT).decode()}).status_code == 200


def test_preview_materializes_only_selected_owner_cookie(client, settings, auth_headers, monkeypatch):
    filename = name("alice")
    upload(client, auth_headers, "/api/v1/cookies/" + filename)
    upload(client, auth_headers, "/api/v1/cookies/" + name("bob"))
    used = []
    async def inspect(url, *, max_entries, offset, cookie_file=None):
        assert url == SOURCE
        assert cookie_file.read_bytes() == CONTENT
        assert cookie_file.stat().st_mode & 0o777 == 0o600
        used.append(cookie_file)
        return summarize_metadata({"title": "Synthetic", "thumbnail": "https://media.example.test/signed?token=fixture", "formats": []}, max_entries, offset)
    monkeypatch.setattr("app.main.inspect_ytdlp", inspect)
    monkeypatch.setattr("app.main.preflight_source_dns", lambda url: None)
    payload = {"url": SOURCE, "owner_id": "alice", "cookies_file": filename}
    reply = client.post("/api/v1/preview", headers=auth_headers, json=payload)
    assert reply.status_code == 200
    assert len(used) == 1 and not used[0].exists()
    assert CONTENT.decode() not in reply.text
    assert reply.json()["thumbnail"] is None
    assert "token=fixture" not in reply.text
    for other in [name("bob"), name("alice", "other.example.test")]:
        result = client.post("/api/v1/preview", headers=auth_headers,
                             json={**payload, "cookies_file": other})
        assert result.status_code == 422
        assert other not in result.text
    assert len(used) == 1


def test_preview_rejection_and_replacement_are_generation_scoped(client, settings, auth_headers, monkeypatch):
    filename = name("alice")
    route = "/api/v1/cookies/" + filename
    upload(client, auth_headers, route)
    async def reject(url, *, max_entries, offset, cookie_file=None):
        assert cookie_file is not None and cookie_file.read_bytes() == CONTENT
        raise PreviewError("Synthetic typed rejection", "cookie_auth_required")
    monkeypatch.setattr("app.main.inspect_ytdlp", reject)
    monkeypatch.setattr("app.main.preflight_source_dns", lambda url: None)
    payload = {"url": SOURCE, "owner_id": "alice", "cookies_file": filename}
    assert client.post("/api/v1/preview", headers=auth_headers, json=payload).json()["reason_code"] == "cookie_auth_required"
    rows = client.get("/api/v1/cookies", headers=auth_headers).json()
    assert next(row for row in rows if row["filename"] == filename)["authentication_status"] == "expired_or_invalid"
    upload(client, auth_headers, route)
    rows = client.get("/api/v1/cookies", headers=auth_headers).json()
    assert "authentication_status" not in next(row for row in rows if row["filename"] == filename)
    assert not list(settings.data_dir.glob(".downloader-cookie-preview-*"))


def test_shared_preview_cookie_is_used_but_never_disclosed(client, auth_headers, monkeypatch):
    upload(client, auth_headers, "/api/v1/provided-cookies/media.example.test")
    async def reject(url, *, max_entries, offset, cookie_file=None):
        assert cookie_file is not None and cookie_file.read_bytes() == CONTENT
        raise PreviewError("Synthetic typed rejection", "cookie_auth_required")
    monkeypatch.setattr("app.main.inspect_ytdlp", reject)
    monkeypatch.setattr("app.main.preflight_source_dns", lambda url: None)
    reply = client.post("/api/v1/preview", headers=auth_headers, json={"url": SOURCE, "owner_id": "alice"})
    assert reply.status_code == 422
    assert reply.json()["reason_code"] == "could_not_check"
    assert reply.json()["detail"] == "Media preview could not be checked"
    assert client.get("/api/v1/cookies", headers=auth_headers).json() == []


def test_unrelated_cookie_export_is_never_passed_to_probe(client, auth_headers, monkeypatch):
    filename = name("alice")
    contents = CONTENT + b"other.example.test\tFALSE\t/\tTRUE\t0\tid\tunrelated\n"
    assert client.put("/api/v1/cookies/" + filename, headers=auth_headers,
                      json={"content_base64": base64.b64encode(contents).decode()}).status_code == 200
    async def inspect(*args, **kwargs):
        raise AssertionError("Unrelated cookies must not reach preview")
    monkeypatch.setattr("app.main.inspect_ytdlp", inspect)
    monkeypatch.setattr("app.main.preflight_source_dns", lambda url: None)
    reply = client.post("/api/v1/preview", headers=auth_headers,
                        json={"url": SOURCE, "owner_id": "alice", "cookies_file": filename})
    assert reply.status_code == 422
    assert reply.json()["reason_code"] == "could_not_check"
    assert "unrelated" not in reply.text


def test_preview_validation_never_echoes_credential_input(client, auth_headers):
    reply = client.post("/api/v1/preview", headers=auth_headers,
                        json={"url": SOURCE, "cookies_file": {"secret": "synthetic-credential"}})
    assert reply.status_code == 422
    assert "synthetic-credential" not in reply.text


def test_explicit_cookie_test_needs_protected_source_and_current_generation(client, auth_headers, monkeypatch):
    filename = name("alice")
    route = "/api/v1/cookies/" + filename
    upload(client, auth_headers, route)
    monkeypatch.setattr("app.main.preflight_source_dns", lambda url: None)
    calls = []
    async def probe(url, *, max_entries, offset, timeout_seconds, cookie_file=None):
        calls.append(cookie_file is not None)
        assert max_entries == 1 and timeout_seconds == 10
        if cookie_file is None:
            raise PreviewError("fixture", "cookie_auth_required")
        assert cookie_file.read_bytes() == CONTENT
        return summarize_metadata({"title": "fixture", "formats": []}, 1, 0)
    monkeypatch.setattr("app.main.inspect_ytdlp", probe)
    payload = {"owner_id": "alice", "url": SOURCE}
    assert client.post(route + "/test", headers=auth_headers, json=payload).json() == {"result": "valid"}
    assert calls == [False, True]
    assert client.get("/api/v1/cookies", headers=auth_headers).json()[0]["authentication_status"] == "valid"
    for extra in [{"owner_id": "bob"}, {"url": "https://other.example.test/watch"}, {"url": SOURCE.replace("https:", "http:")}]:
        assert client.post(route + "/test", headers=auth_headers, json={**payload, **extra}).status_code == 422
    assert calls == [False, True]
    upload(client, auth_headers, route)
    assert "authentication_status" not in client.get("/api/v1/cookies", headers=auth_headers).json()[0]
    async def public(*args, **kwargs):
        assert kwargs.get("cookie_file") is None
        return {}
    monkeypatch.setattr("app.main.inspect_ytdlp", public)
    assert client.post(route + "/test", headers=auth_headers, json=payload).json() == {"result": "inconclusive"}
    assert "authentication_status" not in client.get("/api/v1/cookies", headers=auth_headers).json()[0]
    async def denied(*args, **kwargs):
        raise PreviewError("fixture", "cookie_auth_required")
    monkeypatch.setattr("app.main.inspect_ytdlp", denied)
    assert client.post(route + "/test", headers=auth_headers, json=payload).json() == {"result": "expired_or_invalid"}
    monkeypatch.setattr("app.main.inspect_ytdlp", probe)
    assert client.post(route + "/test", headers=auth_headers, json=payload).json() == {"result": "inconclusive"}
    assert client.get("/api/v1/cookies", headers=auth_headers).json()[0]["authentication_status"] == "expired_or_invalid"


def test_cookie_test_cannot_certify_replacement_during_probe(client, settings, auth_headers, monkeypatch):
    from app.cookies import store_cookie_file

    filename = name("alice")
    route = "/api/v1/cookies/" + filename
    upload(client, auth_headers, route)
    monkeypatch.setattr("app.main.preflight_source_dns", lambda url: None)
    replacement = CONTENT.replace(b"fixture", b"replacement")

    async def probe(url, *, max_entries, offset, timeout_seconds, cookie_file=None):
        if cookie_file is None:
            raise PreviewError("fixture", "cookie_auth_required")
        assert cookie_file.read_bytes() == CONTENT
        store_cookie_file(settings.data_dir / "cookies", filename, replacement, settings.encryption_key)
        return summarize_metadata({"title": "fixture", "formats": []}, 1, 0)

    monkeypatch.setattr("app.main.inspect_ytdlp", probe)
    payload = {"owner_id": "alice", "url": SOURCE}
    response = client.post(route + "/test", headers=auth_headers, json=payload)
    assert response.status_code == 200
    assert response.json() == {"result": "inconclusive"}
    assert "authentication_status" not in client.get("/api/v1/cookies", headers=auth_headers).json()[0]
    assert not list(settings.data_dir.glob(".downloader-cookie-preview-*"))


def test_original_fallback_never_downgrades_selected_or_provided_credentials(client, auth_headers, monkeypatch):
    site = "www.instagram.com"
    source = "https://www.instagram.com/p/ABC_123/"
    content = CONTENT.replace(b"media.example.test", site.encode())
    filename = name("alice", site)
    routes = ("/api/v1/cookies/" + filename, "/api/v1/provided-cookies/" + site)
    for route in routes:
        assert client.put(route, headers=auth_headers,
                          json={"content_base64": base64.b64encode(content).decode()}).status_code == 200
    used = []

    async def primary(url, *, max_entries, offset, cookie_file=None):
        assert url == source and cookie_file.read_bytes() == content
        used.append(cookie_file)
        raise PreviewError("fixture primary failure", "unsupported_domain")

    async def unexpected(*args, **kwargs):
        raise AssertionError("Authenticated preview must never downgrade to public fallback")

    monkeypatch.setattr("app.main.preflight_source_dns", lambda _: None)
    monkeypatch.setattr("app.main.inspect_ytdlp", primary)
    monkeypatch.setattr("app.background_services.BackgroundServices.inspect_cobalt", unexpected)
    for extra in ({"cookies_file": filename}, {}):
        response = client.post("/api/v1/preview", headers=auth_headers, json={
            "url": source, "owner_id": "alice", "allow_original_fallback": True, **extra,
        })
        assert response.status_code == 422, response.text
        assert response.json()["reason_code"] == "unsupported_domain"
    assert len(used) == 2 and all(not path.exists() for path in used)


def test_original_fallback_reuses_exact_owner_or_provided_private_scope(client, auth_headers, monkeypatch):
    site = "www.instagram.com"
    source = "https://www.instagram.com/p/ABC_123/"
    filename = name("alice", site)
    content = b"# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tfixture\tpersonal\n"
    provided = content.replace(b"personal", b"provided")
    for route, data in (("/api/v1/cookies/" + filename, content),
                        ("/api/v1/provided-cookies/" + site, provided)):
        assert client.put(route, headers=auth_headers, json={
            "content_base64": base64.b64encode(data).decode(),
        }).status_code == 200
    seen = []
    reason = "unsupported_domain"

    async def primary(url, *, max_entries, offset, cookie_file=None):
        assert cookie_file.read_bytes() in {content, provided}
        raise PreviewError("fixture primary", reason)

    async def private(self, url, *, cookie_payload=None):
        assert url == source and cookie_payload is not None
        seen.append(cookie_payload)
        return ("photo", "video")

    monkeypatch.setattr("app.main.preflight_source_dns", lambda _: None)
    monkeypatch.setattr("app.main.inspect_ytdlp", primary)
    monkeypatch.setattr("app.background_services.BackgroundServices.inspect_cobalt", private)
    base = {"url": source, "owner_id": "alice", "allow_original_fallback": True}
    for extra, expected in (({"cookies_file": filename}, "personal"), ({}, "provided")):
        result = client.post("/api/v1/preview", headers=auth_headers, json={**base, **extra})
        assert result.status_code == 200, result.text
        assert result.json()["kind"] == "original" and result.json()["original_item_count"] == 2
        assert seen[-1] == {"instagram": ["fixture=" + expected]}
        assert "fixture=" not in result.text and result.json()["thumbnail"] is None
    for extra in ({"allow_original_fallback": False}, {"offset": 1},
                  {"owner_id": "bob", "cookies_file": filename}):
        response = client.post("/api/v1/preview", headers=auth_headers, json={**base, **extra})
        assert response.status_code == 422
    reason = "cookie_auth_required"
    denied = client.post("/api/v1/preview", headers=auth_headers,
                         json={**base, "cookies_file": filename})
    assert denied.json()["reason_code"] == "cookie_auth_required"
    assert len(seen) == 2
