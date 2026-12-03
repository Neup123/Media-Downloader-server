from pathlib import Path
import asyncio
import pytest
from app.adapters.raw_manifest import is_manifest_url, manifest_command, effective_settings, run_manifest

@pytest.mark.parametrize("url", ["https://example.org/a.m3u8", "https://example.org/a.MPD?token=fixture"])
def test_claim_raw_manifest_only(url):
    assert is_manifest_url(url)

@pytest.mark.parametrize("url", ["https://example.org/watch?file=a.m3u8", "file:///tmp/a.mpd",
                                  "https://user@example.org/a.m3u8", "https://example.org/a.mpd/"])
def test_no_page_or_local_file_claim(url):
    assert not is_manifest_url(url)

def test_fixed_cli_flags():
    base = manifest_command("N_m3u8DL-RE", "https://example.org/a.m3u8", Path("/output"), Path("/temp"), {})
    assert base[:2] == ["N_m3u8DL-RE", "https://example.org/a.m3u8"]
    assert "--auto-select" in base and "--select-video" not in base
    assert "format=ts:keep=false:skip_sub=true" in base
    selected = manifest_command("N_m3u8DL-RE", "https://example.org/a.mpd", Path("/output"), Path("/temp"), {"quality":"720p", "container":"mkv"})
    assert "--auto-select" not in selected and "res=x720$:for=best" in selected
    assert "format=mkv:keep=false:skip_sub=true" in selected
    for bad in [{"quality":"--force"},{"container":"foo"},{"headers":{"Cookie":"fixture"}},{"key":"fixture"},{"quality":[]}]:
        with pytest.raises(ValueError):
            effective_settings(bad)

def test_api_policy_and_routing(client, auth_headers):
    url="https://example.org/a.m3u8"
    path="/api/v1/engines/n-m3u8dl-re/policy"
    assert client.get(path,headers=auth_headers).json()["enabled"] is False
    assert client.post("/api/v1/jobs",headers=auth_headers,json={"url":url,"engine":"n-m3u8dl-re"}).status_code==422
    assert client.put(path,headers=auth_headers,json={"enabled":True}).status_code==200
    response=client.post("/api/v1/jobs",headers=auth_headers,json={"url":url,"engine":"auto"})
    assert response.status_code==202, response.text
    assert response.json()["engine"]=="n-m3u8dl-re"
    response=client.post("/api/v1/jobs",headers=auth_headers,json={"url":"https://example.org/watch","engine":"auto"})
    assert response.status_code==202 and response.json()["engine"]=="yt-dlp"
    assert client.post("/api/v1/jobs",headers=auth_headers,json={"url":"https://example.org/watch","engine":"n-m3u8dl-re"}).status_code==422

def test_output_boundary_and_private_temp_cleanup(tmp_path, monkeypatch):
    work=tmp_path/"work"
    temporary=[]
    async def fake_cli(**kw):
        argv=kw["argv"]
        directory=Path(argv[argv.index("--tmp-dir")+1])
        temporary.append(directory)
        assert directory.parent==work.parent and directory!=work
        assert not kw["log_cli_output"] and kw["isolate_process_group"]
        (directory/"segment.bin").write_bytes(b"fixture")
        one=work/"manifest.mp4"
        two=work/"unexpected.mp4"
        one.write_bytes(b"fixture")
        two.write_bytes(b"fixture")
        return [one,two]
    monkeypatch.setattr("app.adapters.raw_manifest.run_cli",fake_cli)
    async def no(*args): return False
    with pytest.raises(RuntimeError,match="one merged"):
        asyncio.run(run_manifest(executable="fixture",url="https://example.org/a.mpd",workdir=work,
            settings={},on_progress=no,on_log=no,is_cancelled=no))
    assert temporary and not temporary[0].exists()


def test_cookie_material_is_private_and_cleaned_after_failure(tmp_path, monkeypatch):
    work = tmp_path / "work"
    directory = tmp_path / "cookies"
    directory.mkdir()
    (directory / "site.txt").write_text("# Netscape HTTP Cookie File\n.example.org\tTRUE\t/\tTRUE\t0\tauth\tcookie-value-unique\n")
    observed = []
    async def fake_cli(**kw):
        path = Path(kw["private_env"]["DOWNLOADER_MANIFEST_COOKIE_FILE"])
        observed.append(path)
        assert path.is_file() and path.stat().st_mode & 0o777 == 0o600
        assert kw["private_env"]["DOWNLOADER_MANIFEST_COOKIE_ORIGIN"] == "https://example.org/"
        assert "cookie-value-unique" not in repr(kw["argv"])
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr("app.adapters.raw_manifest.run_cli", fake_cli)
    async def no(*args): return False
    with pytest.raises(RuntimeError, match="synthetic failure"):
        asyncio.run(run_manifest(executable="fixture", url="https://example.org/a.m3u8?secret=ignored", workdir=work,
            settings={}, on_progress=no, on_log=no, is_cancelled=no, cookie_dir=directory, cookies_file="site.txt"))
    assert observed and not observed[0].exists()


def test_manifest_cookie_filename_validation(client, auth_headers):
    capability = client.get("/api/v1/engines/n-m3u8dl-re/options", headers=auth_headers)
    assert capability.json()["capabilities"] == ["origin-scoped-cookies-v1"]
    path = "/api/v1/engines/n-m3u8dl-re/policy"
    assert client.put(path, headers=auth_headers, json={"enabled": True}).status_code == 200
    for bad in ("../secret", "/etc/passwd", "nested\\file"):
        result = client.post("/api/v1/jobs", headers=auth_headers,
            json={"url": "https://example.org/a.m3u8", "engine": "n-m3u8dl-re", "overrides": {"cookies_file": bad}})
        assert result.status_code == 422
