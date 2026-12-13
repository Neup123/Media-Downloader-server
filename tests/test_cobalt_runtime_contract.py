"""Check package pin and narrow upstream patch; actual process checked in image."""
from pathlib import Path

import pytest

from scripts.patch_cobalt_tunnel import patch
from scripts.new_engine_release_review import SOURCES, integration_pin

ROOT = Path(__file__).resolve().parents[1]


def test_exact_listener_patch_and_drift(tmp_path):
    path = tmp_path / "api/src/core/itunnel.js"
    path.parent.mkdir(parents=True)
    path.write_text("    listen({\n        port: 0,\n        host: '127.0.0.1',\n    });\n")
    patch(tmp_path)
    assert "port: 9001," in path.read_text()
    with pytest.raises(ValueError):
        patch(tmp_path)
    path.write_text("        port: 0,\n        host: '0.0.0.0',")
    with pytest.raises(ValueError):
        patch(tmp_path)


def test_installed_package_pin_and_corresponding_source():
    docker = (ROOT / "Dockerfile").read_text()
    assert integration_pin("", docker, SOURCES["cobalt"])
    assert 'test "$(git rev-parse HEAD)" = "$COBALT_SOURCE"' in docker
    assert "git archive --format=tar.gz" in docker
    assert "/cobalt-source/LICENSE" in docker
    assert "/cobalt-source/patch_cobalt_tunnel.py" in docker
    assert "COPY --from=cobalt-build /cobalt-source /opt/cobalt/source" in docker
    assert "FFMPEG_BIN=/usr/bin/ffmpeg" in docker
    assert "pnpm install --prod --frozen-lockfile" in docker
    assert "EXPOSE 9000" not in docker and "EXPOSE 9001" not in docker
