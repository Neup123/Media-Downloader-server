"""Real subprocess tests for the authenticated lifecycle control plane."""
import json
import socket
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.background_services import ServiceMode, ServiceState
from app.db import EngineSetting
from app.main import create_app
from app.engine_registry import ENGINE_NAMES


def fixture_settings(settings):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [
        sys.executable, "-u", "-c",
        f"import http.server; http.server.HTTPServer(('127.0.0.1', {port}), http.server.SimpleHTTPRequestHandler).serve_forever()",
    ]
    return replace(settings, cobalt_api_url=f"http://127.0.0.1:{port}", cobalt_command=json.dumps(command)), port


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def test_authenticated_service_modes_and_real_child_teardown(settings, auth_headers):
    config, port = fixture_settings(settings)
    app = create_app(config, start_worker=True)
    path = "/api/v1/engines/cobalt/settings"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.put(path, json={"settings": {"mode": "always"}}).status_code == 401
        assert client.get(path, headers=auth_headers).json() == {
            "engine": "cobalt", "settings": {"mode": "off"}, "state": "stopped", "service_error": None, "activation_available": False,
        }
        assert not listening(port)
        for value in (True, None, "enabled", [], {}):
            assert client.put(path, headers=auth_headers, json={"settings": {"mode": value}}).status_code == 422
        assert client.put(path, headers=auth_headers, json={"settings": {"mode": "always", "command": ["x"]}}).status_code == 422
        assert client.put("/api/v1/engines/cobalt/policy", headers=auth_headers, json={"enabled": True}).status_code == 422
        assert client.get("/api/v1/engines/not-a-daemon/settings", headers=auth_headers).status_code == 404
        assert client.post("/api/v1/jobs", headers=auth_headers, json={"url": "https://example.org/a", "engine": "cobalt"}).status_code == 422
        for mode, state in (("on-demand", "stopped"), ("always", "running"), ("on-demand", "stopped"), ("always", "running"), ("off", "stopped")):
            reply = client.put(path, headers=auth_headers, json={"settings": {"mode": mode}})
            assert reply.status_code == 200
            assert reply.json() == {"engine": "cobalt", "settings": {"mode": mode}, "state": state, "service_error": None, "activation_available": False}
            assert listening(port) == (state == "running")
            assert client.get(path, headers=auth_headers).json() == reply.json()
        client.put(path, headers=auth_headers, json={"settings": {"mode": "always"}})
        assert listening(port)
    assert not listening(port)


def test_persisted_always_mode_reconciles_on_worker_start(settings, auth_headers):
    config, port = fixture_settings(settings)
    app = create_app(config, start_worker=True)
    with app.state.session_factory() as session:
        session.add(EngineSetting(engine="cobalt", settings={"mode": "always"}))
        session.commit()
    with TestClient(app) as client:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not listening(port):
            time.sleep(.1)
        assert listening(port)
        assert client.get("/api/v1/engines/cobalt/settings", headers=auth_headers).json()["settings"]["mode"] == "always"
    assert not listening(port)


def test_failed_start_persists_mode_and_returns_safe_diagnostic(settings, auth_headers):
    config, port = fixture_settings(settings)
    config = replace(config, cobalt_command=json.dumps(["/nonexistent-service-binary"]))
    with TestClient(create_app(config, start_worker=False)) as client:
        path = "/api/v1/engines/cobalt/settings"
        reply = client.put(path, headers=auth_headers, json={"settings": {"mode": "always"}})
        assert reply.status_code == 200
        assert reply.json()["settings"] == {"mode": "always"}
        assert reply.json()["state"] == "stopped"
        assert "did not start" in reply.json()["service_error"]
        assert "/nonexistent" not in reply.json()["service_error"]
        assert client.get(path, headers=auth_headers).json() == reply.json()
        assert not listening(port)


def test_legacy_boolean_never_grants_background_permission(settings, auth_headers):
    app = create_app(settings, start_worker=False)
    with app.state.session_factory() as session:
        session.add(EngineSetting(engine="pyload", settings={"enabled": True, "mode": True}))
        session.commit()
    with TestClient(app) as client:
        reply = client.get("/api/v1/engines/pyload/settings", headers=auth_headers)
        assert reply.json()["settings"] == {"mode": "off"}
        normal = client.get("/api/v1/engines/yt-dlp/settings", headers=auth_headers)
        assert normal.status_code == 200 and set(normal.json()) == {"engine", "settings"}
        assert not {"pyload", "cobalt"} & set(ENGINE_NAMES)


def test_openapi_service_mode_and_state_are_canonical():
    spec = yaml.safe_load((Path(__file__).resolve().parents[1] / "openapi.yaml").read_text())
    props = spec["components"]["schemas"]["BackgroundServiceSettingsOut"]["properties"]
    assert props["settings"]["properties"]["mode"]["enum"] == [mode.value for mode in ServiceMode]
    assert props["state"]["enum"] == [state.value for state in ServiceState]


def test_activation_available_reports_candidate_installation_not_fixture(settings, auth_headers, monkeypatch):
    # No actual binaries/processes are needed to verify read-only admission.
    config = replace(settings, cobalt_guarded_runtime=True, allow_private_targets=False)
    monkeypatch.setattr("app.background_services.shutil.which", lambda name: "/fixture/node" if name == "node" else None)
    original_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: True if str(path) == "/opt/cobalt/api/src/cobalt.js" else original_is_file(path))
    for candidate, expected in ((config, True),
                                (replace(config, cobalt_guarded_runtime=False), False),
                                (replace(config, allow_private_targets=True), False),
                                (replace(config, cobalt_command=json.dumps(["fixture"])), False)):
        with TestClient(create_app(candidate, start_worker=False)) as client:
            response = client.get("/api/v1/engines/cobalt/settings", headers=auth_headers)
            assert response.status_code == 200 and response.json()["activation_available"] is expected
            assert client.get("/api/v1/engines/pyload/settings", headers=auth_headers).json()["activation_available"] is False
    monkeypatch.setattr("app.background_services.shutil.which", lambda _: None)
    with TestClient(create_app(config, start_worker=False)) as client:
        assert client.get("/api/v1/engines/cobalt/settings", headers=auth_headers).json()["activation_available"] is False


@pytest.mark.parametrize("first,second", [("pyload", "cobalt"), ("cobalt", "pyload")])
def test_admin_controls_two_independent_service_processes(settings, auth_headers, first, second):
    """Actual child listeners via Core HTTP; fixture daemons, no provider traffic."""
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        ports = {"pyload": a.getsockname()[1], "cobalt": b.getsockname()[1]}
    def command(port):
        return json.dumps([sys.executable, "-u", "-c",
            "import http.server; "
            f"http.server.HTTPServer(('127.0.0.1', {port}), http.server.SimpleHTTPRequestHandler).serve_forever()"])
    config = replace(settings,
        pyload_api_url=f"http://127.0.0.1:{ports['pyload']}",
        pyload_command=command(ports["pyload"]),
        pyload_api_key="fixture-local-key",
        cobalt_api_url=f"http://127.0.0.1:{ports['cobalt']}",
        cobalt_command=command(ports["cobalt"]))
    # The pyLoad readiness endpoint needs a real 200 rather than a static-file 404.
    config = replace(config, pyload_command=json.dumps([sys.executable, "-u", "-c",
        "from http.server import HTTPServer, BaseHTTPRequestHandler\n"
        "class Handler(BaseHTTPRequestHandler):\n"
        " def do_GET(self):\n"
        "  ok = self.path == '/api/get_server_version' and self.headers.get('X-API-Key') == 'fixture-local-key'\n"
        "  self.send_response(200 if ok else 403); self.end_headers()\n"
        f"HTTPServer(('127.0.0.1', {ports['pyload']}), Handler).serve_forever()"]))
    app = create_app(config, start_worker=True)
    with TestClient(app) as client:
        def path(name):
            return f"/api/v1/engines/{name}/settings"
        def set_mode(name, mode):
            reply = client.put(path(name), headers=auth_headers, json={"settings": {"mode": mode}})
            assert reply.status_code == 200
            assert reply.json()["settings"] == {"mode": mode}
            assert reply.json()["state"] == ("running" if mode == "always" else "stopped")
            assert reply.json()["service_error"] is None
        def verify(active):
            for name, port in ports.items():
                reply = client.get(path(name), headers=auth_headers)
                assert reply.status_code == 200
                assert reply.json()["state"] == ("running" if name in active else "stopped")
                assert listening(port) == (name in active)
        verify(set())
        for name in ports:
            assert client.put(path(name), json={"settings": {"mode": "always"}}).status_code == 401
        verify(set())
        set_mode(first, "always")
        verify({first})
        set_mode(second, "always")
        verify({first, second})
        set_mode(first, "off")
        verify({second})
        set_mode(first, "always")
        verify({first, second})
        set_mode(second, "off")
        verify({first})
        set_mode(first, "off")
        verify(set())
        set_mode(second, "always")
        verify({second})
    assert not any(listening(port) for port in ports.values())
