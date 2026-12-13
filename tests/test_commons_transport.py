"""Verify Commons defaults without contacting Wikimedia."""
import asyncio
import json

import pytest

from app.adapters.gallery_dl import run_gallery_dl
from app.gallery_preview import inspect_gallery_dl
from app.gallery_transport import COMMONS_USER_AGENT, commons_cli_options

CATEGORY = "https://commons.wikimedia.org/wiki/Category:Sun_Setting_over_a_Lake"
IDENTIFIER = "extractor.wikimedia.useragent=" + COMMONS_USER_AGENT
FLAT = "extractor.wikimedia.subcategories=false"


@pytest.mark.parametrize("url", [
    "https://example.org/wiki/Category:Example",
    "https://commons.wikimedia.org.example.org/wiki/Category:Example",
    "https://user@commons.wikimedia.org/wiki/File:Example.jpg",
    "https://commons.wikimedia.org:8443/wiki/File:Example.jpg",
    "https://commons.wikimedia.org:bad/wiki/File:Example.jpg",
])
def test_defaults_do_not_apply_to_other_or_ambiguous_origins(url):
    assert commons_cli_options(url, flat=True) == []


def test_preview_and_selected_download_share_flat_defaults(tmp_path, monkeypatch):
    captured = []
    executable = tmp_path / "fake-gallery-dl"
    executable.write_text(
        "#!/usr/bin/env python3\nimport json,sys\n"
        "assert " + repr(IDENTIFIER) + " in sys.argv\n"
        "assert " + repr(FLAT) + " in sys.argv\n"
        "print(json.dumps([[3, 'https://upload.wikimedia.org/example.jpg', {'filename':'Example'}]]))\n"
    )
    executable.chmod(0o755)
    preview = asyncio.run(inspect_gallery_dl(CATEGORY, executable=str(executable), max_entries=1))
    assert preview["entries"][0]["index"] == 1

    async def execute(argv, workdir, *args):
        captured.append(argv)
        output = workdir / "example.jpg"
        output.write_bytes(b"fixture")
        return [output]

    monkeypatch.setattr("app.adapters.gallery_dl._execute_gallery_dl", execute)

    async def noop(_): pass
    async def cancelled(): return False

    def download(overrides, folder):
        return asyncio.run(run_gallery_dl(
            executable="gallery-dl", url=CATEGORY, workdir=tmp_path / folder,
            global_settings={}, overrides=overrides, cookie_dir=tmp_path / "cookies",
            on_progress=noop, on_log=noop, is_cancelled=cancelled,
        ))

    download({"gallery_items": "1"}, "selected")
    download({"gallery_item_ids": [preview["entries"][0]["selection_id"]]}, "identity")
    download({}, "whole")
    download({"options": {"extractor.wikimedia.useragent": "ExplicitOperator/1"}}, "custom")
    assert all(IDENTIFIER in argv for argv in captured)
    assert FLAT in captured[0] and FLAT in captured[1]
    assert FLAT not in captured[2] and FLAT not in captured[3]
    assert captured[3].index(IDENTIFIER) < captured[3].index("extractor.wikimedia.useragent=ExplicitOperator/1")
