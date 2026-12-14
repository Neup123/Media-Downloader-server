"""Actual pinned Flask authentication and scoped dummy manual image tasks.

No provider, external connection, paid service, or real CAPTCHA answer.
"""
import base64
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace as NS

from pyload.core import Core
from pyload.plugins.base.captcha import BaseCaptcha
from pyload_captcha_owner_hook import CandidateBindings
from pyload_candidate_manual_api import PREFIX, register_manual_api

assert version("pyload-ng") == "0.5.0b3.dev102"
assert {name for _, name in socket.if_nameindex()} == {"lo"}
SCRIPTS = Path(__file__).resolve().parent
IMAGE = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aA3sAAAAASUVORK5CYII=")
SOURCE = "https://example.test/fixture.bin"


def fixture(core, label, plugin):
    package_id = core.api.add_package(label, [SOURCE], dest=0)
    package = core.api.get_package_data(package_id)
    file_id = package.links[0].fid
    identity = {"package_id": package_id, "file_id": file_id, "label": label}
    captcha = object.__new__(BaseCaptcha)
    captcha.pyload = core
    captcha.pyfile = NS(id=file_id, package=lambda: core.files.get_package(package_id),
                        url=SOURCE, plugin=NS(__name__=plugin, check_status=lambda: None))
    captcha.task = None
    captcha._ = lambda value: value
    captcha.log_info = lambda *args: None
    captcha.remove = lambda path, **kwargs: Path(path).unlink(missing_ok=True)
    return captcha, identity


def verify(core, key):
    core.addon_manager.active_plugins = lambda: []
    manager = core.captcha_manager
    bindings = CandidateBindings(manager)
    with bindings.installed(BaseCaptcha):
        register_manual_api(core, bindings)
        first, a = fixture(core, "core-" + "a"*32, "FixtureA")
        second, b = fixture(core, "core-" + "b"*32, "FixtureB")
        # Use the actual upstream Flask app, database, API-key authentication
        # and permission check. No network listener or mock authorization.
        with core.webserver.app.test_client() as client:
            def post(route, body, supplied=key, remote="127.0.0.1"):
                headers = {"X-API-Key": supplied} if supplied else {}
                return client.post(PREFIX + route, json=body, headers=headers,
                                   environ_base={"REMOTE_ADDR": remote})
            core.last_client_connected = 0
            assert post("/attach", a, None).status_code in (401, 403)
            assert post("/attach", a, remote="192.0.2.1").status_code == 403
            assert post("/attach", {**a, "label": b["label"]}).status_code == 404
            assert core.last_client_connected == 0
            assert post("/image", a).status_code == 404
            attached = post("/attach", a)
            assert attached.status_code == 200 and attached.get_json() == {"attached": True}
            assert attached.headers["Cache-Control"] == "no-store"
            assert core.is_client_connected()
            assert post("/attach", b).get_json() == {"attached": True}
            core.api.push_to_queue(a["package_id"])
            core.api.push_to_queue(b["package_id"])
            assert post("/attach", a).status_code == 404
            assert post("/image", a, None).status_code in (401, 403)
            assert post("/image", a, "invalid").status_code in (401, 403)
            assert post("/image", a, remote="192.0.2.1").status_code == 403
            assert post("/image", {**a, "owner": "forbidden"}).status_code == 400
            assert post("/image", {**a, "label": b["label"]}).status_code == 404
            assert post("/image", a).get_json() == {"task": None}
            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = [pool.submit(c.decrypt_image, IMAGE, "png", "textual", False, 60)
                         for c in (first, second)]
                try:
                    deadline = time.monotonic() + 8
                    while not all(c.task is not None and c.task in manager.tasks for c in (first, second)):
                        assert time.monotonic() < deadline, "Dummy tasks unavailable"
                        time.sleep(.02)
                    ra, rb = post("/image", a), post("/image", b)
                    assert ra.status_code == rb.status_code == 200
                    assert ra.headers["Cache-Control"] == rb.headers["Cache-Control"] == "no-store"
                    va, vb = ra.get_json()["task"], rb.get_json()["task"]
                    assert va["task_id"] == int(first.task.id) and vb["task_id"] == int(second.task.id)
                    assert set(va) == set(vb) == {"task_id", "image_mime", "image_base64", "seconds_remaining"}
                    assert base64.b64decode(va["image_base64"], validate=True) == IMAGE
                    assert post("/answer", {**a, "task_id": vb["task_id"], "answer": "fixture"}).get_json() == {"accepted": False}
                    assert post("/answer", {**a, "task_id": va["task_id"], "answer": "fixture"}, None).status_code in (401, 403)
                    assert post("/answer", {**a, "task_id": va["task_id"], "answer": "fixture-a"}).get_json() == {"accepted": True}
                    assert post("/answer", {**a, "task_id": va["task_id"], "answer": "replay"}).get_json() == {"accepted": False}
                    assert post("/image", b).get_json()["task"]["task_id"] == vb["task_id"]
                    assert post("/answer", {**b, "task_id": vb["task_id"], "answer": "fixture-b"}).get_json() == {"accepted": True}
                    assert [f.result(timeout=5) for f in tasks] == ["fixture-a", "fixture-b"]
                    assert post("/image", a).get_json() == {"task": None}
                finally:
                    for captcha in (first, second):
                        if captcha.task is not None:
                            core.api.set_captcha_result(int(captcha.task.id), "fixture-cleanup")
                    core.api.delete_packages([a["package_id"], b["package_id"]])
            assert post("/image", a).status_code == 404
            assert not manager.tasks


with tempfile.TemporaryDirectory(prefix="pyload-manual-api-") as directory:
    root = Path(directory)
    profile, cache, storage, key_file = (root / n for n in ("profile", "cache", "storage", "key"))
    subprocess.run([sys.executable, str(SCRIPTS / "prepare_disposable_pyload_profile.py"),
                    str(profile), str(cache), str(storage), str(key_file)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    key = key_file.read_text()
    key_file.unlink()
    core = Core(str(profile), str(cache), str(storage), debug=False, dry=True)
    try:
        verify(core, key)
    finally:
        core.db.shutdown()
        core.db.join(timeout=10)
        assert not core.db.is_alive()

print("ACTUAL_PYLOAD_PRIVATE_MANUAL_API=PASS", flush=True)
