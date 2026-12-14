"""Exercise the actual pinned BaseCaptcha entry points with dummy local tasks.

No provider access, external solving, real CAPTCHA, login, user data or
public task API. Two files deliberately share the same source URL.
"""
import base64
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace as NS

from pyload.core.api import Api
from pyload.core.managers.captcha_manager import CaptchaManager
from pyload.plugins.base.captcha import BaseCaptcha
from pyload_captcha_owner_hook import CandidateBindings, METHODS

assert version("pyload-ng") == "0.5.0b3.dev102"
assert {name for _, name in socket.if_nameindex()} == {"lo"}

# A benign one-pixel image, only to exercise upstream's local image factory.
image = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aA3sAAAAASUVORK5CYII=")
core = NS(_=lambda value: value, is_client_connected=lambda: True,
          addon_manager=NS(active_plugins=lambda: []))
manager = CaptchaManager(core)
core.captcha_manager = manager
api = Api(core)
bindings = CandidateBindings(manager)

def fixture_captcha(package_id, file_id):
    # Reuse actual BaseCaptcha methods without booting a provider plugin.
    # The only stubbed parts are local plugin logging/check/cleanup and PyFile.
    captcha = object.__new__(BaseCaptcha)
    captcha.pyload = core
    captcha.pyfile = NS(id=file_id, package=lambda: NS(id=package_id),
                        url="https://example.test/same-source",
                        plugin=NS(__name__="Fixture" + str(file_id),
                                  check_status=lambda: None))
    captcha.task = None
    captcha._ = lambda value: value
    captcha.log_info = lambda *args: None
    captcha.remove = lambda path, **kwargs: Path(path).unlink(missing_ok=True)
    return captcha

def wait_for(predicate):
    deadline = time.monotonic() + 8
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Expected fixture tasks did not appear")
        time.sleep(.02)

original = {name: getattr(BaseCaptcha, name) for name in METHODS}
with tempfile.TemporaryDirectory() as temp:
    core.tempdir = temp
    with bindings.installed(BaseCaptcha):
        first, second, third = (fixture_captcha(10, 11), fixture_captcha(20, 21),
                                fixture_captcha(10, 12))
        # A raw global factory call must never acquire a guessed owner.
        unrelated = manager.new_task("fixture", {}, "textual")
        assert bindings.owner(unrelated) is None
        assert manager.handle_captcha(unrelated, 60)
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [
                pool.submit(first.decrypt_interactive, {}, 60),
                pool.submit(second.decrypt_invisible, {}, 60),
                pool.submit(third.decrypt_image, image, "png", "textual", False, 60),
            ]
            try:
                wait_for(lambda: all(c.task is not None and c.task in manager.tasks
                                     for c in (first, second, third)))
                for captcha, package_id, file_id in ((first, 10, 11), (second, 20, 21), (third, 10, 12)):
                    task = captcha.task
                    tid = int(task.id)
                    assert bindings.owner(task) == (package_id, file_id)
                    assert bindings.owned_waiting(package_id, file_id, tid) is task
                    assert bindings.owned_waiting(99, file_id, tid) is None
                    assert bindings.owned_waiting(package_id, 99, tid) is None
                    assert bindings.owned_waiting(package_id, file_id, int(unrelated.id)) is None
                assert bindings.owned_waiting(10, 11, int(second.task.id)) is None
                assert bindings.owned_waiting(10, 11, int(third.task.id)) is None
                # Complete only dummy tasks inside this offline fixture using
                # the existing upstream API. This is not a public answer route.
                for captcha in (first, second, third):
                    api.set_captcha_result(int(captcha.task.id), "fixture-answer")
                for job in jobs:
                    assert job.result(timeout=5) == "fixture-answer"
                for captcha, package_id, file_id in ((first, 10, 11), (second, 20, 21), (third, 10, 12)):
                    assert bindings.owned_waiting(package_id, file_id, int(captcha.task.id)) is None
            finally:
                # A failure must not leave the executor waiting for task expiry.
                for captcha in (first, second, third):
                    if captcha.task is not None:
                        api.set_captcha_result(int(captcha.task.id), "fixture-cleanup")
                manager.remove_task(unrelated)
    assert not manager.tasks
assert all(getattr(BaseCaptcha, name) is method for name, method in original.items())
print("ACTUAL_PYLOAD_CAPTCHA_FILE_BINDING=PASS", flush=True)
