from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.adapters.bbdown import (
    _cookie_header, effective_settings, is_bilibili_url, run_bbdown,
)
from app.cookies import store_cookie_file
from scripts.new_engine_release_review import check_engine


def test_bilibili_url_and_option_boundary():
    for value in (
        "https://www.bilibili.com/video/BV1fixture",
        "https://m.bilibili.com/video/BV1fixture?p=2",
        "https://b23.tv/fixture",
    ):
        assert is_bilibili_url(value)
    for value in (
        "https://example.org/video/BV1fixture",
        "https://bilibili.com.evil.example/video/BV1fixture",
        "https://user@bilibili.com/video/BV1fixture",
        "file:///video/BV1fixture",
    ):
        assert not is_bilibili_url(value)
    assert effective_settings({"quality": "720p", "pages": "1,3-5,LAST"}) == {
        "quality": "720p", "pages": "1,3-5,LAST",
    }
    for bad in ({"quality": "8k"}, {"pages": "1;--debug"}, {"pages": "0"}, {"extra": True}):
        with pytest.raises(ValueError):
            effective_settings(bad)


def test_cookie_conversion_keeps_only_bilibili_and_prefers_specific_path(tmp_path: Path):
    cookie = tmp_path / "cookies.txt"
    cookie.write_text(
        "# Netscape HTTP Cookie File\n"
        ".bilibili.com\tTRUE\t/\tTRUE\t4102444800\tSESSDATA\troot\n"
        ".bilibili.com\tTRUE\t/video\tTRUE\t4102444800\tSESSDATA\tvideo\n"
        ".bilibili.com\tTRUE\t/\tTRUE\t4102444800\tbili_jct\tcsrf\n"
        ".example.org\tTRUE\t/\tTRUE\t4102444800\tsecret\tunrelated\n",
        encoding="utf-8",
    )
    header = _cookie_header(cookie)
    assert header == "SESSDATA=video; bili_jct=csrf"
    assert "unrelated" not in header and "example.org" not in header


def test_actual_subprocess_uses_private_config_not_cookie_argv(tmp_path: Path):
    executable = tmp_path / "BBDown"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        "args=sys.argv[1:]\n"
        "work=pathlib.Path(args[args.index('--work-dir')+1])\n"
        "config=pathlib.Path(args[args.index('--config-file')+1])\n"
        "(work.parent/'bbdown-observed.json').write_text(json.dumps({'argv':args,'config':config.read_text()}))\n"
        "(work/'fixture.mp4').write_bytes(b'actual synthetic media')\n",
        encoding="utf-8",
    )
    os.chmod(executable, 0o755)
    cookie_dir = tmp_path / "cookies"
    cookie_dir.mkdir()
    key = Fernet.generate_key().decode("ascii")
    store_cookie_file(
        cookie_dir, "bilibili.com.txt",
        ("# Netscape HTTP Cookie File\n"
         ".bilibili.com\tTRUE\t/\tTRUE\t4102444800\tSESSDATA\tsynthetic-secret\n").encode(),
        key,
    )
    logs = []
    async def progress(_): pass
    async def log(value): logs.append(value)
    async def no(): return False
    work = tmp_path / "job"
    result = asyncio.run(run_bbdown(
        executable=str(executable), url="https://www.bilibili.com/video/BV1fixture",
        workdir=work, global_settings={"quality": "best", "pages": ""},
        overrides={"quality": "720p", "pages": "2", "cookies_file": "bilibili.com.txt"},
        cookie_dir=cookie_dir, encryption_key=key,
        on_progress=progress, on_log=log, is_cancelled=no,
    ))
    assert result == [work / "fixture.mp4"]
    observed = json.loads((tmp_path / "bbdown-observed.json").read_text())
    assert "synthetic-secret" not in " ".join(observed["argv"])
    assert "--cookie\nSESSDATA=synthetic-secret\n" in observed["config"]
    assert "--dfn-priority\n720P 高清" in observed["config"]
    assert "--select-page\n2\n" in observed["config"]
    assert not any(path.name == "BBDown.config" for path in tmp_path.rglob("*"))
    assert logs == ["Starting BBDown"]


def test_auto_routes_bilibili_and_rejects_explicit_cross_site(client, auth_headers):
    accepted = client.post("/api/v1/jobs", headers=auth_headers, json={
        "url": "https://www.bilibili.com/video/BV1fixture", "engine": "auto",
    })
    assert accepted.status_code == 202
    assert accepted.json()["engine"] == "bbdown"
    rejected = client.post("/api/v1/jobs", headers=auth_headers, json={
        "url": "https://example.org/video/BV1fixture", "engine": "bbdown",
    })
    assert rejected.status_code == 422
    assert rejected.json()["detail"] == "BBDown accepts only Bilibili video links"


def test_runtime_pin_is_the_release_watch_pin():
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert dockerfile.count("FROM mcr.microsoft.com/dotnet/sdk:10.0.405") == 2
    assert "-p:RuntimeFrameworkVersion=8.0.33" in dockerfile
    assert "-p:PublishAot=false -p:PublishSingleFile=true" in dockerfile
    assert "BBDown --help >/dev/null" in dockerfile
    assert "printf '%s\\n' \"$BBDOWN_VERSION\" > /artifact/UPSTREAM-VERSION" in dockerfile
    assert "ARG BBDOWN_VERSION=1.6.3" in dockerfile
    assert "ARG BBDOWN_SOURCE=45622f79cd766e0fc6f5cbd49fcf4960340f35c3" in dockerfile
    row = check_engine("BBDown", "", dockerfile, lambda _: [{
        "draft": False, "prerelease": False, "tag_name": "1.6.3",
    }])
    assert row["current"] == "1.6.3"
    assert row["outcome"] == "no_new_stable_release"
    assert row["review_required"] is False
