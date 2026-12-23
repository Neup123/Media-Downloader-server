"""Candidate-only ownership proof for the exact upstream CAPTCHA factory.

This is NOT installed in production and exposes no web route. Upstream's
global API does not associate tasks with files. Capture the originating
PyFile while its actual BaseCaptcha method runs; never infer identity from
the URL, task order, package name or a browser-supplied owner ID.
"""
from __future__ import annotations

import base64
import binascii
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import RLock
from weakref import WeakKeyDictionary

from app.pyload_manual_choice import interactive_choice, valid_choice_answer

METHODS = ("decrypt_image", "decrypt_interactive", "decrypt_invisible")
MAX_IMAGE = 96 * 1024
LABEL = re.compile(r"core-[0-9a-f]{32}")


def valid_identity(package_id, file_id, label):
    return (type(package_id) is int and package_id > 0
            and type(file_id) is int and file_id > 0
            and isinstance(label, str) and LABEL.fullmatch(label) is not None)


def file_identity(pyfile):
    package = pyfile.package()
    identity = (package.id, pyfile.id, package.name)
    if not valid_identity(*identity) or package.folder != package.name:
        return None
    return identity


class CandidateBindings:
    """Process-local task object identity, with no credential or URL storage."""

    def __init__(self, manager):
        self.manager = manager
        self._active = ContextVar("pyload_candidate_file", default=None)
        self._bindings = WeakKeyDictionary()
        self._choices = WeakKeyDictionary()
        self._lock = RLock()

    def owner(self, task):
        with self._lock:
            return self._bindings.get(task)

    def _waiting_locked(self, identity, task_id=None):
        # The manager's lock protects matching, submission and removal.
        return [task for task in self.manager.tasks
                if self.owner(task) == identity
                and (task_id is None or task.id == str(task_id))
                and task.get_status() == "waiting" and task.is_waiting()]

    def owned_waiting(self, package_id, file_id, label, task_id):
        """Read only one exact live task; reject missing/expired/cross-file IDs."""
        if not valid_identity(package_id, file_id, label):
            return None
        if type(task_id) is not int or task_id < 0:
            return None
        with self.manager.lock:
            tasks = self._waiting_locked((package_id, file_id, label), task_id)
            return tasks[0] if len(tasks) == 1 else None

    @staticmethod
    def _manual_image(task):
        # No upstream URL, path, headers, tokens, arbitrary HTML or interactive
        # challenge data. Permit only bounded inline raster image data.
        params, image_type, result_type = task.get_captcha()
        if result_type != "textual" or not isinstance(params, dict):
            return None
        src = params.get("src")
        prefixes = {"png": "data:image/png;base64,",
                    "jpg": "data:image/jpg;base64,",
                    "jpeg": "data:image/jpeg;base64,"}
        prefix = prefixes.get(image_type)
        if not prefix or not isinstance(src, str) or not src.startswith(prefix):
            return None
        encoded = src[len(prefix):]
        if len(encoded) > ((MAX_IMAGE + 2) // 3) * 4:
            return None
        try:
            image = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            return None
        signature = b"\x89PNG\r\n\x1a\n" if image_type == "png" else b"\xff\xd8\xff"
        if not image.startswith(signature) or len(image) > MAX_IMAGE:
            return None
        remaining = int(task.wait_until - time.monotonic())
        if remaining <= 0:
            return None
        mime = "image/png" if image_type == "png" else "image/jpeg"
        return {"task_id": int(task.id), "image_mime": mime,
                "image_base64": encoded, "seconds_remaining": remaining}

    def manual_image(self, package_id, file_id, label):
        """One human-readable image for an exact, unique live package/file."""
        if not valid_identity(package_id, file_id, label):
            return None
        with self.manager.lock:
            tasks = self._waiting_locked((package_id, file_id, label))
            if len(tasks) != 1:
                return None
            return self._manual_image(tasks[0])

    def manual_task(self, package_id, file_id, label):
        if not valid_identity(package_id, file_id, label):
            return None
        with self.manager.lock:
            tasks = self._waiting_locked((package_id, file_id, label))
            if len(tasks) != 1:
                return None
            task = tasks[0]
            with self._lock:
                choice = self._choices.get(task)
            if choice is None:
                return self._manual_image(task)
            remaining = int(task.wait_until - time.monotonic())
            if remaining <= 0:
                return None
            return {"task_id": int(task.id), "kind": "interactive",
                    **choice, "seconds_remaining": remaining}

    def submit_manual_text(self, package_id, file_id, label, task_id, answer):
        """Accept a human-entered response once; not a provider-success claim."""
        if (not valid_identity(package_id, file_id, label)
                or type(task_id) is not int or task_id < 0
                or not isinstance(answer, str) or not 1 <= len(answer) <= 128
                or not answer.strip() or not answer.isprintable()):
            return False
        with self.manager.lock:
            tasks = self._waiting_locked((package_id, file_id, label))
            if len(tasks) != 1 or tasks[0].id != str(task_id):
                return False
            task = tasks[0]
            with self._lock:
                choice = self._choices.get(task)
            if choice is not None:
                if not valid_choice_answer(answer, len(choice["choices"])):
                    return False
            elif self._manual_image(task) is None:
                return False
            task.set_result(answer)
            # Upstream remove_task would acquire the same non-reentrant lock.
            self.manager.tasks.remove(task)
            return True

    @contextmanager
    def installed(self, captcha_class):
        # Install once in an isolated candidate interpreter, before threads.
        # Restore every upstream method on exit; no patch survives this test.
        original_factory = self.manager.new_task
        original_methods = {name: getattr(captcha_class, name) for name in METHODS}
        def factory(*args, **kwargs):
            task = original_factory(*args, **kwargs)
            active = self._active.get()
            if active is not None:
                identity, interactive = active
                with self._lock:
                    self._bindings[task] = identity
                    if interactive:
                        params, task_type, result_type = task.get_captcha()
                        if task_type == result_type == "interactive" and isinstance(params, dict):
                            choice = interactive_choice(params.get("core_owned_choice_v1"))
                            if choice is not None:
                                self._choices[task] = choice
            return task

        def bound(name, method):
            @wraps(method)
            def wrapper(captcha, *args, **kwargs):
                if captcha.pyload.captcha_manager is not self.manager:
                    return method(captcha, *args, **kwargs)
                identity = file_identity(captcha.pyfile)
                token = self._active.set((identity, name == "decrypt_interactive") if identity else None)
                try:
                    return method(captcha, *args, **kwargs)
                finally:
                    self._active.reset(token)
            return wrapper

        self.manager.new_task = factory
        try:
            for name, method in original_methods.items():
                setattr(captcha_class, name, bound(name, method))
            yield self
        finally:
            for name, method in original_methods.items():
                setattr(captcha_class, name, method)
            self.manager.new_task = original_factory
