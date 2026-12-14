"""Synthetic cookie export and native process lease regression; no providers."""
import hashlib

import pytest

from app.adapters.cobalt_cookies import selected_cookie_payload, translate_cookie_export
from app.cookies import provided_cookie_dir, store_cookie_file

POST = "https://www.instagram.com/p/ABC_123/"
YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
HEADER = "# Netscape HTTP Cookie File\n"


def row(domain=".instagram.com", subdomains="TRUE", path="/", secure="TRUE",
        expiry="0", name="fixture", value="synthetic=value"):
    return "\t".join((domain, subdomains, path, secure, expiry, name, value)) + "\n"


def export(*rows):
    return (HEADER + "".join(rows)).encode()


def test_only_representable_root_domain_cookies_are_translated():
    content = export(
        "#HttpOnly_" + row(),
        row(path="/restricted", name="narrow"),
        row(domain="www.instagram.com", subdomains="FALSE", name="host_only"),
        row(secure="FALSE", name="insecure"),
        row(expiry="20", name="expired"),
    )
    assert translate_cookie_export(POST, content, now=100) == {
        "instagram": ["fixture=synthetic=value"]}
    assert translate_cookie_export(YOUTUBE, export(row(domain=".youtube.com"))) == {
        "youtube": ["fixture=synthetic=value"]}


@pytest.mark.parametrize("content", [
    export(row(path="/restricted")),
    export(row(domain="www.instagram.com", subdomains="FALSE")),
    export(row(domain=".other.example")),
    export(row(name="__proto__")),
    export(row(value="value; injected=1")),
    export(row(value="value with spaces")),
    export(row(), row(value="different")),
    export(row(value="x" * 8193)),
])
def test_unrepresentable_exports_fail_without_echoing_content(content):
    with pytest.raises(ValueError) as error:
        translate_cookie_export(POST, content, now=100)
    assert "synthetic=value" not in str(error.value)


def test_vault_reuses_personal_and_exact_host_scope(settings):
    settings.prepare_directories()
    cookie_dir = settings.data_dir / "cookies"
    name = "nc-" + hashlib.sha256(b"alice").hexdigest()[:24] + "-instagram.com.txt"
    store_cookie_file(cookie_dir, name, export(row()), settings.encryption_key)
    personal = dict(settings=settings, owner_id="alice", url=POST, directory=cookie_dir, filename=name)
    assert selected_cookie_payload(**personal) == {"instagram": ["fixture=synthetic=value"]}
    with pytest.raises(ValueError):
        selected_cookie_payload(**{**personal, "owner_id": "bob"})
    provided = provided_cookie_dir(settings.data_dir)
    store_cookie_file(provided, "www.instagram.com.txt", export(row(value="provided")), settings.encryption_key)
    admin = dict(settings=settings, owner_id="bob", url=POST, directory=provided,
                 filename="www.instagram.com.txt")
    assert selected_cookie_payload(**admin) == {"instagram": ["fixture=provided"]}
    with pytest.raises(ValueError):
        selected_cookie_payload(**{**admin, "url": "https://instagram.com/p/ABC_123/"})

