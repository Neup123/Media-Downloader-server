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
    fixtures = {
        "api/src/core/api.js": (
            "    http.createServer(app).listen({\n"
            "        if (env.cookiePath) {\n            Cookies.setup(env.cookiePath);\n        }\n\n"
        ),
        "api/src/processing/cookie/manager.js": (
            "        console.error('error:', e);\n    }\n}\n"
            "    if (!cookie) return;\n\n    const parsed"
        ),
        "api/src/processing/services/instagram.js": "    const dispatcher = obj.dispatcher;",
        "api/src/processing/services/youtube.js": (
            "                return fetch(request, {\n                    ...init,\n"
            "                    dispatcher: o.dispatcher\n                });"
        ),
    }
    for relative, content in fixtures.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    patch(tmp_path)
    assert "port: 9001," in path.read_text()
    api = (tmp_path / "api/src/core/api.js").read_text()
    assert api.index("await Cookies.setup") < api.index("http.createServer")
    assert api.count("Cookies.setup") == 1
    for provider in ("instagram", "youtube"):
        assert "Private cookie origin rejected" in (
            tmp_path / f"api/src/processing/services/{provider}.js").read_text()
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


def test_candidate_package_is_excluded_from_default_image():
    docker = (ROOT / "Dockerfile").read_text()
    default, candidate = docker.split("FROM runtime AS cobalt-runtime", 1)
    assert "COPY --from=cobalt-build" not in default
    assert "COPY --from=cobalt-build" in candidate
    assert docker.rstrip().endswith("FROM runtime AS production")


def test_candidate_overlay_is_explicit_and_loopback_only():
    import yaml
    base = yaml.safe_load((ROOT / "compose.egress.yaml").read_text())["services"]
    overlay = yaml.safe_load((ROOT / "compose.cobalt-candidate.yaml").read_text())["services"]
    assert "COBALT_GUARDED_RUNTIME" not in base["downloader-server"]["environment"]
    assert overlay["downloader-server"]["build"]["target"] == "cobalt-runtime"
    assert overlay["downloader-server"]["environment"] == {"COBALT_GUARDED_RUNTIME": "true"}
    assert "ports" not in overlay["downloader-server"] and "ports" not in overlay["egress-guard"]
    assert overlay["egress-guard"]["environment"] == {"COBALT_LOCAL_PORTS": "1"}
    rules = (ROOT / "scripts/egress_guard.sh").read_text()
    assert 'if [ "${COBALT_LOCAL_PORTS:-0}" = "1" ]; then' in rules
    for port in (9000, 9001):
        assert f"127.0.0.1/32 -p tcp --dport {port} -j ACCEPT" in rules
