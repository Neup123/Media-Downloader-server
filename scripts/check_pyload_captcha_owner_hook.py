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

def fixture_captcha(package_id, file_id, label=None):
    label = label or "core-" + f"{package_id:032x}"
    # Reuse actual BaseCaptcha methods without booting a provider plugin.
    # The only stubbed parts are local plugin logging/check/cleanup and PyFile.
    captcha = object.__new__(BaseCaptcha)
    captcha.__name__ = "OwnedFixture"
    captcha.pyload = core
    captcha.pyfile = NS(id=file_id, package=lambda: NS(id=package_id, name=label, folder=label),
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
                pool.submit(first.decrypt_interactive, {"core_owned_choice_v1": {
                    "prompt": "Choose the requested fixture label.",
                    "choices": ["First choice", "Second choice"],
                }}, 60),
                pool.submit(second.decrypt_invisible, {}, 60),
                pool.submit(third.decrypt_image, image, "png", "textual", False, 60),
            ]
            try:
                wait_for(lambda: all(c.task is not None and c.task in manager.tasks
                                     for c in (first, second, third)))
                for captcha, package_id, file_id in ((first, 10, 11), (second, 20, 21), (third, 10, 12)):
                    task = captcha.task
                    tid = int(task.id)
                    label = "core-" + f"{package_id:032x}"
                    assert bindings.owner(task) == (package_id, file_id, label)
                    assert bindings.owned_waiting(package_id, file_id, label, tid) is task
                    assert bindings.owned_waiting(99, file_id, label, tid) is None
                    assert bindings.owned_waiting(package_id, 99, label, tid) is None
                    assert bindings.owned_waiting(package_id, file_id, "core-" + "0"*32, tid) is None
                    assert bindings.owned_waiting(package_id, file_id, label, int(unrelated.id)) is None
                label = "core-" + f"{10:032x}"
                tid = int(third.task.id)
                assert bindings.owned_waiting(10, 11, label, int(second.task.id)) is None
                assert bindings.owned_waiting(10, 11, label, tid) is None
                assert bindings.manual_image(10, 11, label) is None
                assert bindings.manual_image(20, 21, "core-" + f"{20:032x}") is None
                assert bindings.manual_image(10, 12, "core-" + "0"*32) is None
                view = bindings.manual_image(10, 12, label)
                assert set(view) == {"task_id", "image_mime", "image_base64", "seconds_remaining"}
                assert view["task_id"] == tid and view["image_mime"] == "image/png"
                assert base64.b64decode(view["image_base64"], validate=True) == image
                assert 0 < view["seconds_remaining"] <= 60
                assert not bindings.submit_manual_text(10, 11, label, tid, "fixture-answer")
                assert not bindings.submit_manual_text(10, 12, label, tid, "a\n")
                assert not bindings.submit_manual_text(10, 12, label, tid, "")
                assert not bindings.submit_manual_text(10, 12, label, tid, "x"*129)
                assert not bindings.submit_manual_text(10, 12, label, int(unrelated.id), "fixture-answer")
                # This is an offline dummy response, not an automated solver.
                # Two competing submissions must not both mutate the task.
                with ThreadPoolExecutor(max_workers=2) as answers:
                    accepted = list(answers.map(lambda _: bindings.submit_manual_text(
                        10, 12, label, tid, "fixture-answer"), range(2)))
                assert sorted(accepted) == [False, True]
                assert bindings.manual_image(10, 12, label) is None
                assert not bindings.submit_manual_text(10, 12, label, tid, "fixture-answer")
                interaction = bindings.manual_task(10, 11, label)
                assert interaction["kind"] == "interactive"
                assert interaction["choices"] == ["First choice", "Second choice"]
                assert bindings.manual_task(20, 21, "core-" + f"{20:032x}") is None
                assert not bindings.submit_manual_text(20, 21, "core-" + f"{20:032x}",
                                                       interaction["task_id"], "2")
                assert not bindings.submit_manual_text(10, 11, label, interaction["task_id"], "9")
                assert bindings.submit_manual_text(10, 11, label, interaction["task_id"], "2")
                assert not bindings.submit_manual_text(10, 11, label, interaction["task_id"], "2")
                assert jobs[0].result(timeout=5) == "2"
                assert not jobs[1].done()
                api.set_captcha_result(int(second.task.id), "fixture-cleanup")
                assert jobs[1].result(timeout=5) == "fixture-cleanup"
                assert jobs[2].result(timeout=5) == "fixture-answer"
                for captcha, package_id, file_id in ((first, 10, 11), (second, 20, 21), (third, 10, 12)):
                    assert bindings.owned_waiting(package_id, file_id, "core-" + f"{package_id:032x}", int(captcha.task.id)) is None
            finally:
                # A failure must not leave the executor waiting for task expiry.
                for captcha in (first, second, third):
                    if captcha.task is not None:
                        api.set_captcha_result(int(captcha.task.id), "fixture-cleanup")
                manager.remove_task(unrelated)
    assert not manager.tasks
assert all(getattr(BaseCaptcha, name) is method for name, method in original.items())
print("ACTUAL_PYLOAD_CAPTCHA_FILE_BINDING=PASS", flush=True)
print("ACTUAL_PYLOAD_SCOPED_MANUAL_IMAGE_RESPONSE=PASS", flush=True)
print("ACTUAL_PYLOAD_SCOPED_INTERACTIVE_RESPONSE_AND_RESUME=PASS", flush=True)
