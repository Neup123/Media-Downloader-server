"""Candidate-only ownership proof for the exact upstream CAPTCHA factory.

This is NOT installed in production and exposes no web route. Upstream's
global API does not associate tasks with files. Capture the originating
PyFile while its actual BaseCaptcha method runs; never infer identity from
the URL, task order, package name or a browser-supplied owner ID.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import RLock
from weakref import WeakKeyDictionary

METHODS = ("decrypt_image", "decrypt_interactive", "decrypt_invisible")


def file_identity(pyfile):
    package_id, file_id = pyfile.package().id, pyfile.id
    if any(type(value) is not int or value <= 0 for value in (package_id, file_id)):
        raise ValueError("Invalid upstream package or file identity")
    return package_id, file_id


class CandidateBindings:
    """Process-local task object identity, with no credential or URL storage."""

    def __init__(self, manager):
        self.manager = manager
        self._active = ContextVar("pyload_candidate_file", default=None)
        self._bindings = WeakKeyDictionary()
        self._lock = RLock()

    def owner(self, task):
        with self._lock:
            return self._bindings.get(task)

    def owned_waiting(self, package_id, file_id, task_id):
        """Read only one exact live task; reject missing/expired/cross-file IDs."""
        if any(type(value) is not int or value <= 0 for value in (package_id, file_id)):
            return None
        if type(task_id) is not int or task_id < 0:
            return None
        with self.manager.lock:
            for task in self.manager.tasks:
                if task.id == str(task_id) and self.owner(task) == (package_id, file_id):
                    if task.is_waiting():
                        return task
        return None

    @contextmanager
    def installed(self, captcha_class):
        # Install once in an isolated candidate interpreter, before threads.
        # Restore every upstream method on exit; no patch survives this test.
        original_factory = self.manager.new_task
        original_methods = {name: getattr(captcha_class, name) for name in METHODS}
        def factory(*args, **kwargs):
            task = original_factory(*args, **kwargs)
            identity = self._active.get()
            if identity is not None:
                with self._lock:
                    self._bindings[task] = identity
            return task

        def bound(method):
            @wraps(method)
            def wrapper(captcha, *args, **kwargs):
                if captcha.pyload.captcha_manager is not self.manager:
                    return method(captcha, *args, **kwargs)
                identity = file_identity(captcha.pyfile)
                token = self._active.set(identity)
                try:
                    return method(captcha, *args, **kwargs)
                finally:
                    self._active.reset(token)
            return wrapper

        self.manager.new_task = factory
        try:
            for name, method in original_methods.items():
                setattr(captcha_class, name, bound(method))
            yield self
        finally:
            for name, method in original_methods.items():
                setattr(captcha_class, name, method)
            self.manager.new_task = original_factory
