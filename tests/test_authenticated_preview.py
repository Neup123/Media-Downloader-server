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
