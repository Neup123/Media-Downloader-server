"""Core-owned foreground subprocesses. Only persisted mode grants permission.

No Docker API, detached processes, or PID-only killing: an occupied port is
reported explicitly rather than killing a process whose identity is unknown.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app.db import EngineSetting, Job, append_log, utcnow
from app.job_states import ENGINE_PROGRESS_STATUSES, TERMINAL_STATUSES, transition_job

ENGINES = frozenset({"pyload", "cobalt"})


class ServiceMode(StrEnum):
    OFF = "off"
    ALWAYS = "always"
    ON_DEMAND = "on-demand"


class ServiceState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"


# The manager is the single writer. A failed stop may return to running;
# a dead process may be restarted directly from the last observed state.
SERVICE_TRANSITIONS = {
    ServiceState.STOPPED: frozenset({ServiceState.STOPPED, ServiceState.STARTING, ServiceState.STOPPING}),
    ServiceState.STARTING: frozenset({ServiceState.RUNNING, ServiceState.STOPPING, ServiceState.STOPPED}),
    ServiceState.RUNNING: frozenset({ServiceState.STARTING, ServiceState.STOPPING, ServiceState.STOPPED}),
    # A cancelled stop retains its process handle. Resuming the same stop
    # under the service lock is idempotent and must precede any new boot.
    ServiceState.STOPPING: frozenset({ServiceState.STOPPING, ServiceState.STOPPED, ServiceState.RUNNING}),
}
MODES = frozenset(ServiceMode)
logger = logging.getLogger(__name__)


def service_mode(session, name):
    row = session.get(EngineSetting, name)
    mode = (row.settings or {}).get("mode", "off") if row else "off"
    return ServiceMode(mode) if isinstance(mode, str) and mode in MODES else ServiceMode.OFF


@dataclass(frozen=True)
class PyloadPackageBinding:
    # Bound to a process object, not a reusable PID or daemon task number.
    process: object = field(repr=False)
    owner_id: str | None = field(repr=False)
    package_id: int
    file_id: int
    label: str


@dataclass
class PyloadManualTask:
    binding: PyloadPackageBinding = field(repr=False)
    task_id: int = field(repr=False)
    token: str = field(repr=False)
    deadline: float
    consumed: bool = False
    # One local OCR attempt per live owned package, inherited by later tasks.
    # This never marks a response consumed; only the canonical answer path does.
    local_ocr_attempted: bool = False


@dataclass(frozen=True)
class CobaltPrivateLease:
    # One verified Core job owns an entire process generation and its
    # temporary HOME/cookie directory. No credential data in repr/logs.
    # A string is a verified Job ID; a unique object is a bounded inspection.
    claim: str | object = field(repr=False)
    directory: tempfile.TemporaryDirectory = field(repr=False)


@dataclass
class Service:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    process: object = None
    state: ServiceState = ServiceState.STOPPED
    error: str | None = None
    users: set = field(default_factory=set)
    # One bounded read-only request; never represented by a fake database Job.
    inspection: object | None = field(default=None, repr=False)
    logs: set = field(default_factory=set)
    idle: asyncio.Task | None = None
    reader: asyncio.Task | None = None
    retry_after: float = 0
    applied_mode: ServiceMode = ServiceMode.OFF
    cobalt_key: str | None = field(default=None, repr=False)
    cobalt_key_dir: tempfile.TemporaryDirectory | None = field(default=None, repr=False)
    cobalt_private: CobaltPrivateLease | None = field(default=None, repr=False)
    pyload_bindings: dict[str, PyloadPackageBinding] = field(default_factory=dict, repr=False)
    pyload_manual_tasks: dict[str, PyloadManualTask] = field(default_factory=dict, repr=False)

    @property
    def has_leases(self) -> bool:
        return bool(self.users) or self.inspection is not None

    def transition(self, target: ServiceState) -> None:
        if not isinstance(target, ServiceState) or target not in SERVICE_TRANSITIONS[self.state]:
            raise ValueError("Invalid background service transition")
        self.state = target


class BackgroundServices:
    def __init__(self, session_factory, settings, *, grace=180, readiness_timeout=30, stop_timeout=10):
        self.sessions = session_factory
        self.settings = settings
        self.services = {name: Service() for name in ENGINES}
        self.grace = grace
        self.readiness_timeout = readiness_timeout
        self.stop_timeout = stop_timeout
        self.closed = False

    def mode(self, name):
        with self.sessions() as session:
            return service_mode(session, name)

    def status(self, name):
        service = self.services[name]
        state = service.state
        if service.process and service.process.returncode is not None and state == "running":
            state = "stopped"
            service.error = f"Service exited unexpectedly ({service.process.returncode})"
        return {"state": state, "service_error": service.error}

    def phase(self, job_id, name, phase):
        with self.sessions() as session:
            job = session.get(Job, job_id)
            if job and job.status not in TERMINAL_STATUSES:
                progress = dict(job.progress or {})
                if phase is None:
                    progress.pop("phase", None)
                    progress.pop("service", None)
                else:
                    progress.update(phase=phase, service=name)
                transition_job(job, job.status, progress=progress)
                job.updated_at = utcnow()
                session.commit()

    def log(self, name, message):
        safe = f"[{name} service] {message}"
        logger.info(safe)
        with self.sessions() as session:
            for job_id in self.services[name].logs:
                job = session.get(Job, job_id)
                if job and job.status not in TERMINAL_STATUSES:
                    append_log(job, safe)
            session.commit()

    def endpoint(self, name):
        endpoint = self.settings.pyload_api_url if name == "pyload" else self.settings.cobalt_api_url
        parsed = urlsplit(endpoint or "")
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1"} or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise RuntimeError(f"{name} service requires a loopback HTTP API URL")
        return endpoint.rstrip("/"), parsed.hostname, parsed.port or 80

    def _clear_cobalt_key(self, service):
        service.cobalt_key = None
        if service.cobalt_key_dir is not None:
            service.cobalt_key_dir.cleanup()
            service.cobalt_key_dir = None

    def _clear_cobalt_private(self, service):
        # Called only after the process has exited and its output is drained.
        lease = service.cobalt_private
        if lease is not None:
            lease.directory.cleanup()
            if isinstance(lease.claim, str):
                service.users.discard(lease.claim)
            elif service.inspection is lease.claim:
                service.inspection = None
            service.cobalt_private = None

    def _new_cobalt_private(self, service, claim, payload):
        if service.cobalt_private is not None or service.process is not None or service.has_leases:
            raise RuntimeError("Exclusive cobalt process required")
        directory = tempfile.TemporaryDirectory(prefix="cobalt-private-job-")
        try:
            path = Path(directory.name) / "cookies.json"
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(payload, file)
            lease = CobaltPrivateLease(claim, directory)
            service.cobalt_private = lease
            return lease
        except BaseException:
            directory.cleanup()
            raise

    def _new_cobalt_key(self, service):
        self._clear_cobalt_key(service)
        service.cobalt_key_dir = tempfile.TemporaryDirectory(prefix="cobalt-core-auth-")
        path = Path(service.cobalt_key_dir.name) / "keys.json"
        service.cobalt_key = str(uuid4())
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump({service.cobalt_key: {"name": "Core local client"}}, file)
        return path.as_uri()

    def cobalt_candidate_allowed(self):
        # Deployment-only gate; the guarded Compose overlay supplies it.
        # A custom fixture command is not an authenticated provider fallback.
        return (self.settings.cobalt_guarded_runtime
                and not self.settings.allow_private_targets
                and not self.settings.cobalt_command
                and self.settings.cobalt_api_url in (
                    "http://127.0.0.1:9000", "http://127.0.0.1:9000/"))

    def _cobalt_live(self, service):
        return (self.cobalt_candidate_allowed() and not self.closed
                and self.mode("cobalt") != ServiceMode.OFF
                and service.state == ServiceState.RUNNING
                and service.process is not None and service.process.returncode is None
                and bool(service.cobalt_key))

    def cobalt_authorization(self, job_id):
        """Only an admitted live job lease may obtain its ephemeral API key."""
        service = self.services["cobalt"]
        if (job_id not in service.users or not self._cobalt_live(service)
                or (service.cobalt_private is not None and service.cobalt_private.claim != job_id)):
            raise RuntimeError("Authenticated cobalt service lease required")
        return service.cobalt_key

    async def inspect_cobalt(self, url, *, cookie_payload=None):
        """One bounded, guarded read-only lease, with no Job or progress writes.

        The inspection slot is absent -> held -> absent. The manager owns all
        writes under the same service lock as job acquisition and mode changes.
        Off/shutdown revokes the slot; a stale result is never accepted after
        revocation or a process-generation change.
        """
        from app.adapters.cobalt_tunnel import eligible_single_post, inspect_cobalt_post
        if not eligible_single_post(url) or not self.cobalt_candidate_allowed():
            raise RuntimeError("cobalt inspection unavailable")
        service = self.services["cobalt"]
        token = object()
        try:
            async with asyncio.timeout(self.readiness_timeout + 35):
                while True:
                    async with service.lock:
                        if (self.closed or self.mode("cobalt") == ServiceMode.OFF
                                or not self.cobalt_candidate_allowed()):
                            raise RuntimeError("cobalt inspection unavailable")
                        if cookie_payload is None:
                            if service.inspection is not None or service.cobalt_private is not None:
                                raise RuntimeError("cobalt inspection unavailable")
                            service.inspection = token
                            await self._prepare_lease_locked("cobalt")
                        elif not service.has_leases and service.cobalt_private is None:
                            await self._reserve_cobalt_private_locked(token, cookie_payload)
                        else:
                            # Private preview never joins a download or a public
                            # preview process; its existing deadline bounds contention.
                            pass
                        if service.inspection is token:
                            if not self._cobalt_live(service):
                                raise RuntimeError("Authenticated cobalt service lease required")
                            process = service.process
                            key = service.cobalt_key
                            break
                    await asyncio.sleep(.1)
                result = await inspect_cobalt_post(
                    url=url, base_url=self.settings.cobalt_api_url, api_key=key,
                )
                async with service.lock:
                    if (service.inspection is not token or service.process is not process
                            or service.cobalt_key != key or not self._cobalt_live(service)):
                        raise RuntimeError("cobalt inspection revoked")
                    if cookie_payload is not None:
                        # Release and verify cleanup before exposing the count.
                        await self._stop("cobalt")
                        if service.cobalt_private is not None or service.process is not None:
                            raise RuntimeError("Private cobalt inspection cleanup not verified")
                    return result
        finally:
            async with service.lock:
                if service.inspection is token:
                    service.inspection = None
                    if service.cobalt_private is not None and service.cobalt_private.claim is token:
                        await self._stop("cobalt")
                    else:
                        self._schedule_idle_stop_locked("cobalt")

    def pyload_candidate_authorization(self, job_id):
        """Only the isolated worker's live lease may access the candidate key."""
        from app.engine_gate import pyload_isolated_worker_allowed
        service = self.services["pyload"]
        if (not pyload_isolated_worker_allowed(self.settings)
                or self.closed or self.mode("pyload") == ServiceMode.OFF
                or job_id not in service.users or service.state != ServiceState.RUNNING
                or not service.process or service.process.returncode is not None):
            raise RuntimeError("Authenticated isolated pyLoad service lease required")
        return self.settings.pyload_api_key

    async def bind_pyload_package(self, job_id, identity):
        """One process-local writer for the isolated adapter's verified package.

        The callback supplies only the verified upstream identity; owner and
        job state are read from Core. None revokes before cleanup.
        """
        service = self.services["pyload"]
        async with service.lock:
            if identity is None:
                service.pyload_bindings.pop(job_id, None)
                service.pyload_manual_tasks.pop(job_id, None)
                return
            self.pyload_candidate_authorization(job_id)
            package_id, file_id, label = identity
            if (any(type(value) is not int or value <= 0 for value in (package_id, file_id))
                    or not isinstance(label, str) or len(label) != 37
                    or not label.startswith("core-")
                    or any(ch not in "0123456789abcdef" for ch in label[5:])):
                raise ValueError("Invalid owned pyLoad package identity")
            if job_id in service.pyload_bindings or any(
                binding.package_id == package_id or binding.file_id == file_id
                for binding in service.pyload_bindings.values()
            ):
                raise RuntimeError("Duplicate live pyLoad package identity")
            with self.sessions() as session:
                job = session.get(Job, job_id)
                if (job is None or job.engine != "pyload"
                        or job.status not in ENGINE_PROGRESS_STATUSES or job.cancel_requested):
                    raise RuntimeError("Live pyLoad job required")
                service.pyload_bindings[job_id] = PyloadPackageBinding(
                    service.process, job.owner_id, package_id, file_id, label)

    def _owned_pyload_binding_locked(self, service, job_id, owner_id):
        if not isinstance(owner_id, str) or not owner_id:
            return None
        binding = service.pyload_bindings.get(job_id)
        if (binding is None or binding.owner_id != owner_id
                or binding.process is not service.process):
            return None
        try:
            self.pyload_candidate_authorization(job_id)
        except RuntimeError:
            return None
        with self.sessions() as session:
            job = session.get(Job, job_id)
            if (job is None or job.owner_id != owner_id or job.engine != "pyload"
                    or job.status not in ENGINE_PROGRESS_STATUSES or job.cancel_requested):
                return None
        return binding

    async def owned_pyload_package(self, job_id, owner_id):
        """Internal identity lookup; caller must authenticate the owner."""
        service = self.services["pyload"]
        async with service.lock:
            binding = self._owned_pyload_binding_locked(service, job_id, owner_id)
            return (binding.package_id, binding.file_id, binding.label) if binding else None

    async def read_pyload_manual_task(self, job_id, owner_id):
        """Internal candidate bridge; no public endpoint or native task identifiers."""
        from app.adapters.pyload_candidate import read_manual_image
        service = self.services["pyload"]
        async with service.lock:
            binding = self._owned_pyload_binding_locked(service, job_id, owner_id)
            if binding is None:
                return None
            task = await read_manual_image(api_url=self.settings.pyload_api_url,
                api_key=self.settings.pyload_api_key,
                identity=(binding.package_id, binding.file_id, binding.label))
            if self._owned_pyload_binding_locked(service, job_id, owner_id) is not binding or task is None:
                return None
            previous = service.pyload_manual_tasks.get(job_id)
            attempted = bool(previous is not None and previous.binding is binding
                             and previous.local_ocr_attempted)
            now = time.monotonic()
            deadline = now + task["seconds_remaining"]
            if previous is not None and previous.binding is binding:
                # A daemon generation assigns increasing native task IDs.
                # Never resurrect a previously presented or consumed task.
                if task["task_id"] < previous.task_id:
                    return None
                if task["task_id"] == previous.task_id:
                    previous.deadline = min(previous.deadline, deadline)
                    if previous.consumed or previous.deadline <= now:
                        return None
                else:
                    previous = None
            else:
                previous = None
            if previous is None:
                previous = PyloadManualTask(binding, task["task_id"], uuid4().hex, deadline,
                                            local_ocr_attempted=attempted)
                service.pyload_manual_tasks[job_id] = previous
            return {"verification_id": previous.token, "image_mime": task["image_mime"],
                    "image_base64": task["image_base64"],
                    "seconds_remaining": max(0, int(previous.deadline - now))}

    async def _try_owned_local_text(self, job_id, owner_id, view):
        """Claim at most one local attempt under the current owned lease.

        OCR-attempt state: unattempted -> attempted (single writer here);
        never resets on a newer task in the same bound package. Lease
        revocation clears the existing task record. Low confidence does
        not consume the response token or alter the manual state.
        """
        from app.local_text_ocr import OCR_TIMEOUT_SECONDS, recognize_local_text
        if view is None or view["seconds_remaining"] <= OCR_TIMEOUT_SECONDS + 2:
            return
        service = self.services["pyload"]
        async with service.lock:
            binding = self._owned_pyload_binding_locked(service, job_id, owner_id)
            task = service.pyload_manual_tasks.get(job_id)
            if (binding is None or task is None or task.binding is not binding
                    or task.token != view["verification_id"] or task.consumed
                    or task.local_ocr_attempted
                    or task.deadline - time.monotonic() <= OCR_TIMEOUT_SECONDS + 2):
                return
            task.local_ocr_attempted = True
        try:
            # Model runs locally without holding the service lock; a manual
            # response or cancellation may win. No retry on slow inference.
            answer = await asyncio.wait_for(
                asyncio.to_thread(recognize_local_text, view["image_base64"], view["image_mime"]),
                timeout=OCR_TIMEOUT_SECONDS)
        except TimeoutError:
            return
        if answer:
            # Reuse the one-use owner/task/expiry checks and exact native
            # task response; never invent a second submission or paid fallback.
            await self.answer_pyload_manual_task(job_id, owner_id, view["verification_id"], answer)

    async def pyload_wait_deadline(self, job_id, owner_id, *, was_waiting=False):
        """Worker poll: local-first, then existing live owned manual wait."""
        from app.engine_failures import EngineFailure, EngineFailureKind
        view = await self.read_pyload_manual_task(job_id, owner_id)
        await self._try_owned_local_text(job_id, owner_id, view)
        service = self.services["pyload"]
        async with service.lock:
            binding = self._owned_pyload_binding_locked(service, job_id, owner_id)
            task = service.pyload_manual_tasks.get(job_id)
            if binding is None or task is None or task.binding is not binding or task.consumed:
                return None
            remaining = task.deadline - time.monotonic()
            if remaining <= 0:
                if was_waiting:
                    raise EngineFailure(EngineFailureKind.CAPTCHA_TIMEOUT, "Owned manual verification expired")
                return None
            if view is None or view["verification_id"] != task.token:
                return None
            return time.time() + remaining

    async def list_pyload_manual_waiting(self, owner_id):
        """Live, owner-filtered waiting summaries; never expose answer tokens or images."""
        service = self.services["pyload"]
        async with service.lock:
            jobs = tuple(job_id for job_id in service.pyload_bindings
                         if self._owned_pyload_binding_locked(service, job_id, owner_id) is not None)
        waiting = []
        for job_id in jobs:
            # Reuse the canonical task/lease check, including revocation,
            # consumed-response and monotonic deadline handling.
            view = await self.read_pyload_manual_task(job_id, owner_id)
            if view is not None and view["seconds_remaining"] > 0:
                waiting.append({"job_id": job_id, "seconds_remaining": view["seconds_remaining"]})
        return waiting

    async def answer_pyload_manual_task(self, job_id, owner_id, verification_id, answer):
        """One opaque response token, valid only for the current owned lease."""
        from app.adapters.pyload_candidate import submit_manual_answer, valid_manual_answer
        if not isinstance(verification_id, str) or not valid_manual_answer(answer):
            return False
        service = self.services["pyload"]
        async with service.lock:
            binding = self._owned_pyload_binding_locked(service, job_id, owner_id)
            task = service.pyload_manual_tasks.get(job_id)
            if (binding is None or task is None or task.binding is not binding
                    or task.token != verification_id or task.consumed or task.deadline <= time.monotonic()):
                return False
            # A failed or ambiguous acknowledgement is never retried blindly.
            task.consumed = True
            accepted = await submit_manual_answer(api_url=self.settings.pyload_api_url,
                api_key=self.settings.pyload_api_key,
                identity=(binding.package_id, binding.file_id, binding.label),
                task_id=task.task_id, answer=answer)
            return accepted and self._owned_pyload_binding_locked(service, job_id, owner_id) is binding

    async def ready(self, name):
        base, _, _ = self.endpoint(name)
        headers = {"X-API-Key": self.settings.pyload_api_key} if name == "pyload" else {}
        route = "/api/get_server_version" if name == "pyload" else "/"
        try:
            async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
                response = await client.get(base + route, headers=headers)
                if not response.is_success:
                    return False
                if name != "cobalt" or self.settings.cobalt_command:
                    return True
                # GET / is public metadata. The native key loader is
                # asynchronous; readiness requires a real authenticated POST.
                # An empty body cannot trigger a provider lookup.
                key = self.services[name].cobalt_key
                if not key:
                    return False
                good = await client.post(base + "/", json={}, headers={
                    "Accept": "application/json", "Authorization": "Api-Key " + key,
                })
                if good.status_code != 400 or good.json().get("error", {}).get("code") != "error.api.link.missing":
                    return False
                denied = await client.post(base + "/", json={}, headers={"Accept": "application/json"})
                return (denied.status_code == 400
                        and denied.json().get("error", {}).get("code") == "error.api.auth.key.missing")
        except (httpx.HTTPError, ValueError, AttributeError):
            return False

    def command(self, name):
        raw = self.settings.pyload_command if name == "pyload" else self.settings.cobalt_command
        if raw:
            argv = json.loads(raw)
            # argv[0] must name an executable. Empty subsequent arguments
            # are valid, notably pyLoad's --pidfile "" foreground mode.
            if (not isinstance(argv, list) or not argv
                    or not isinstance(argv[0], str) or not argv[0]
                    or not all(isinstance(x, str) and "\x00" not in x for x in argv)):
                raise ValueError("Service command must be a nonempty JSON argv array")
            return argv
        if name == "pyload":
            return ["pyload", "--userdir", str(self.settings.data_dir / "services" / "pyload"),
                    "--pidfile", "", "--storagedir", str(self.settings.pyload_shared_root or self.settings.data_dir / "pyload-downloads")]
        return ["node", "/opt/cobalt/api/src/cobalt.js"]

    async def _capture(self, name, process):
        while True:
            chunk = await process.stdout.read(4096)
            if not chunk:
                break
            # Drain output without persisting third-party credentials or URL tokens.
            # Only Core-owned lifecycle diagnostics reach job logs.
            pass

    async def _start(self, name, *, cobalt_private=None):
        service = self.services[name]
        if name == "cobalt" and service.cobalt_private is not cobalt_private:
            raise RuntimeError("Exclusive cobalt lease cannot be restarted or shared")
        if self.closed or self.mode(name) == "off":
            raise RuntimeError(f"{name} service is off")
        if service.state == ServiceState.STOPPING:
            await self._stop(name)
            if service.process is not None:
                raise RuntimeError(f"{name} service did not start: interrupted stop could not be completed")
            if cobalt_private is not None:
                raise RuntimeError("Exclusive cobalt lease cannot be restarted or shared")
        if service.process and service.process.returncode is None:
            if service.state == "running" and service.error is None:
                return
            # A failed readiness cleanup may retain a live child. Never treat
            # that handle as a successful boot on the following job.
            await self._stop(name)
            if service.process and service.process.returncode is None:
                raise RuntimeError(f"The {'pyLoad' if name == 'pyload' else name} service did not start: previous process could not be stopped; see service_error")
        if name == "pyload":
            service.pyload_bindings.clear()
            service.pyload_manual_tasks.clear()
        service.transition(ServiceState.STARTING)
        service.error = None
        try:
            base, host, port = self.endpoint(name)
            if name == "cobalt" and not self.settings.cobalt_command and not self.cobalt_candidate_allowed():
                raise RuntimeError("cobalt service requires the explicit guarded candidate runtime")
            if name == "pyload" and not self.settings.pyload_api_key:
                raise RuntimeError("pyLoad requires an owner-provisioned API key")
            # An unowned listener may be a stale daemon. Never adopt it or
            # kill an arbitrary process using a stale/reused PID file.
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 1)
            except (OSError, TimeoutError):
                pass
            else:
                writer.close()
                await writer.wait_closed()
                raise RuntimeError(f"port {port} is occupied by an unowned or stale process; free it before retrying")
            directory = self.settings.data_dir / "services" / name
            directory.mkdir(parents=True, exist_ok=True)
            # We run foreground, never read or trust daemon PID/lock files.
            # Do not inherit the Core token, encryption key, proxy routes,
            # or unrelated third-party credentials into long-lived children.
            env = {key: value for key, value in os.environ.items()
                   if key in {"PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "SSL_CERT_FILE", "SSL_CERT_DIR"}}
            env["HOME"] = str(directory)
            if name == "cobalt":
                env.update(API_URL=base + "/", API_PORT=str(port), API_LISTEN_ADDRESS=host)
                if not self.settings.cobalt_command:
                    # Use the distro ffmpeg installed with Core; no extra binary
                    # fetched by the npm dependency and no inherited proxy.
                    env["FFMPEG_BIN"] = "/usr/bin/ffmpeg"
                    env["API_KEY_URL"] = self._new_cobalt_key(service)
                    env["API_AUTH_REQUIRED"] = "1"
                    if cobalt_private is not None:
                        private_home = cobalt_private.directory.name
                        env.update(HOME=private_home, TMPDIR=private_home,
                                   TMP=private_home, TEMP=private_home,
                                   XDG_CACHE_HOME=private_home,
                                   COOKIE_PATH=str(Path(private_home) / "cookies.json"))
            service.process = await asyncio.create_subprocess_exec(
                *self.command(name), stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, env=env,
                cwd="/opt/cobalt/api" if name == "cobalt" and not self.settings.cobalt_command else directory,
                start_new_session=os.name != "nt",
            )
            service.reader = asyncio.create_task(self._capture(name, service.process))
            async with asyncio.timeout(self.readiness_timeout):
                while not await self.ready(name):
                    if self.closed or self.mode(name) == "off":
                        raise RuntimeError("start revoked by owner")
                    if service.process.returncode is not None:
                        raise RuntimeError("service process exited before readiness")
                    await asyncio.sleep(.2)
            if service.process.returncode is not None:
                raise RuntimeError("process exited during readiness")
            service.transition(ServiceState.RUNNING)
            service.retry_after = 0
            self.log(name, "API ready")
        except BaseException as exc:
            await self._stop(name)
            reason = "readiness timed out" if isinstance(exc, TimeoutError) else (
                str(exc) if isinstance(exc, RuntimeError) and str(exc).startswith(
                    ("port ", "pyLoad requires ", "start revoked", "service process exited", "process exited during", "pyload service requires", "cobalt service requires")
                ) else type(exc).__name__)
            service.error = f"{name} service did not start: {reason}"
            service.retry_after = time.monotonic() + 30
            self.log(name, service.error)
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise RuntimeError(service.error) from exc

    async def _stop(self, name, job_id=None):
        service = self.services[name]
        if name == "pyload":
            service.pyload_bindings.clear()
            service.pyload_manual_tasks.clear()
        process = service.process
        if not process:
            if name == "cobalt":
                self._clear_cobalt_key(service)
                self._clear_cobalt_private(service)
            service.transition(ServiceState.STOPPED)
            return
        service.transition(ServiceState.STOPPING)
        if job_id:
            self.phase(job_id, name, "stopping_service")
        try:
            if process.returncode is None:
                try:
                    if os.name != "nt":
                        os.killpg(process.pid, signal.SIGTERM)
                    else:
                        process.terminate()
                    await asyncio.wait_for(process.wait(), self.stop_timeout)
                except TimeoutError:
                    service.error = "Service required forced termination after stop timeout"
                    self.log(name, service.error)
                    if os.name != "nt":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    await asyncio.wait_for(process.wait(), self.stop_timeout)
                except ProcessLookupError:
                    pass
            if service.reader:
                await asyncio.wait_for(asyncio.shield(service.reader), self.stop_timeout)
            if name == "cobalt":
                self._clear_cobalt_key(service)
                self._clear_cobalt_private(service)
            service.process = None
            service.transition(ServiceState.STOPPED)
        except Exception as exc:
            service.error = f"Service stop failed: {type(exc).__name__}"
            self.log(name, service.error)
            # Keep the process handle: the next stop/acquire can retry safely.
            service.transition(ServiceState.RUNNING if process.returncode is None else ServiceState.STOPPED)
        finally:
            if job_id:
                self.phase(job_id, name, None)

    async def _prepare_lease_locked(self, name):
        service = self.services[name]
        if self.closed or self.mode(name) == ServiceMode.OFF:
            raise RuntimeError(f"{name} service is off")
        if name == "cobalt" and service.cobalt_private is not None:
            raise RuntimeError("Exclusive cobalt process in use")
        if service.idle:
            service.idle.cancel()
            service.idle = None
        await self._start(name)

    async def acquire(self, name, job_id):
        service = self.services[name]
        # Publish before waiting for the lock/readiness, including shared boots.
        if service.state != "running" or service.error is not None or not service.process or service.process.returncode is not None:
            self.phase(job_id, name, "starting_service")
        service.logs.add(job_id)
        try:
            while True:
                async with service.lock:
                    if name != "cobalt" or service.cobalt_private is None:
                        await self._prepare_lease_locked(name)
                        service.users.add(job_id)
                        break
                    if self.closed or self.mode(name) == ServiceMode.OFF:
                        raise RuntimeError(f"{name} service is off")
                # Existing job deadline bounds contention with private jobs.
                await asyncio.sleep(.1)
        except BaseException:
            # A revoked mode or cancellation while waiting for the lock must
            # not leave a phantom subscriber or a stale starting phase.
            if job_id not in service.users:
                service.logs.discard(job_id)
                self.phase(job_id, name, None)
            raise

    async def _reserve_cobalt_private_locked(self, claim, payload):
        """One writer for the private generation, for either job or inspection."""
        service = self.services["cobalt"]
        if service.has_leases or service.cobalt_private is not None:
            raise RuntimeError("Exclusive cobalt process required")
        if service.idle:
            service.idle.cancel()
            service.idle = None
        await self._stop("cobalt")
        if service.process is not None:
            raise RuntimeError("Previous cobalt process not reaped")
        lease = self._new_cobalt_private(service, claim, payload)
        if isinstance(claim, str):
            service.users.add(claim)
        else:
            service.inspection = claim
        try:
            await self._start("cobalt", cobalt_private=lease)
            if not self._cobalt_live(service):
                raise RuntimeError("Authenticated cobalt service lease required")
        except BaseException:
            await self._stop("cobalt")
            raise

    async def acquire_cobalt_private(self, job_id, owner_id, url, payload):
        """Reserve an entire fresh process; never share a credential session.

        The shared reservation helper runs under the service lock.
        Ordinary leases drain before reservation. A failed stop quarantines
        the process until cleanup succeeds, rather than permitting reuse.
        """
        from app.adapters.cobalt_tunnel import eligible_single_post
        if not owner_id or not eligible_single_post(url) or not self.cobalt_candidate_allowed():
            raise RuntimeError("Private cobalt candidate unavailable")
        service = self.services["cobalt"]
        self.phase(job_id, "cobalt", "starting_service")
        service.logs.add(job_id)
        try:
            while True:
                async with service.lock:
                    if self.closed or self.mode("cobalt") == ServiceMode.OFF:
                        raise RuntimeError("cobalt service is off")
                    with self.sessions() as session:
                        job = session.get(Job, job_id)
                        if (job is None or job.owner_id != owner_id or job.url != url
                                or job.engine != "yt-dlp" or job.cancel_requested
                                or job.status not in ENGINE_PROGRESS_STATUSES):
                            raise RuntimeError("Live owned cobalt fallback job required")
                    if not service.has_leases and service.cobalt_private is None:
                        await self._reserve_cobalt_private_locked(job_id, payload)
                        return self.cobalt_authorization(job_id)
                await asyncio.sleep(.1)
        except BaseException:
            if job_id not in service.users:
                service.logs.discard(job_id)
                self.phase(job_id, "cobalt", None)
            raise

    async def release(self, name, job_id, *, private_key=None):
        service = self.services[name]
        async with service.lock:
            private = service.cobalt_private if name == "cobalt" else None
            owns_private = private is not None and private.claim == job_id
            revoked = private_key is not None and (
                not owns_private or service.cobalt_key != private_key or not self._cobalt_live(service))
            service.users.discard(job_id)
            if owns_private:
                await self._stop(name, job_id)
                if service.cobalt_private is not None or service.process is not None:
                    raise RuntimeError("Private cobalt process cleanup not verified")
            if name == "pyload":
                service.pyload_bindings.pop(job_id, None)
                service.pyload_manual_tasks.pop(job_id, None)
            service.logs.discard(job_id)
            self.phase(job_id, name, None)
            self._schedule_idle_stop_locked(name, job_id)
            if revoked:
                raise RuntimeError("Private cobalt lease revoked")

    def _schedule_idle_stop_locked(self, name, job_id=None):
        service = self.services[name]
        if not service.has_leases and self.mode(name) == ServiceMode.ON_DEMAND and not self.closed:
            if service.idle:
                service.idle.cancel()
            service.idle = asyncio.create_task(self._idle_stop(name, job_id))

    async def _idle_stop(self, name, job_id):
        await asyncio.sleep(self.grace)
        service = self.services[name]
        async with service.lock:
            if not service.has_leases and self.mode(name) == ServiceMode.ON_DEMAND:
                await self._stop(name, job_id)
                service.logs.clear()
            service.idle = None

    async def _apply_locked(self, name):
        service = self.services[name]
        mode = self.mode(name)
        if mode == ServiceMode.ON_DEMAND and service.applied_mode == mode:
            # An unchanged autosave must preserve the existing idle grace.
            return
        if service.idle:
            service.idle.cancel()
            service.idle = None
        service.applied_mode = mode
        if mode == ServiceMode.ALWAYS:
            if name != "cobalt" or service.cobalt_private is None:
                await self._start(name)
        elif mode == ServiceMode.OFF or not service.has_leases:
            if mode == ServiceMode.OFF:
                service.inspection = None
            await self._stop(name)
            service.logs.clear()
            if mode == ServiceMode.OFF:
                service.users.clear()

    async def apply(self, name):
        async with self.services[name].lock:
            await self._apply_locked(name)

    def activation_available(self, name):
        """Read-only installation capability, not a provider/health attestation."""
        if name == "cobalt":
            return bool(self.cobalt_candidate_allowed()
                        and shutil.which("node")
                        and Path("/opt/cobalt/api/src/cobalt.js").is_file())
        # pyLoad remains an isolated transport candidate, not an admitted
        # downloader worker. A configured test command is not availability.
        return False

    def settings_view(self, name):
        return {"engine": name, "settings": {"mode": self.mode(name)},
                "activation_available": self.activation_available(name), **self.status(name)}

    async def save_mode(self, name, values):
        """One serialized administrative writer; a failed boot retains its mode."""
        if (not isinstance(values, dict) or set(values) != {"mode"}
                or not isinstance(values["mode"], str) or values["mode"] not in MODES):
            raise ValueError("Service settings require mode: off / always / on-demand")
        async with self.services[name].lock:
            if self.closed:
                raise RuntimeError("Background service manager is shutting down")
            with self.sessions() as session:
                row = session.get(EngineSetting, name)
                normalized = {"mode": str(ServiceMode(values["mode"]))}
                if row is None:
                    row = EngineSetting(engine=name, settings=normalized)
                    session.add(row)
                else:
                    row.settings = normalized
                    row.updated_at = utcnow()
                session.commit()
                session.refresh(row)
                if row.settings != normalized:
                    raise RuntimeError("Background service mode was not persisted")
            try:
                await self._apply_locked(name)
            except RuntimeError:
                # _start records a bounded, safe diagnostic. Do not silently
                # turn a failed start into off or retry a paid/provider operation.
                if self.services[name].error is None:
                    raise
            return self.settings_view(name)

    async def maintain(self):
        """Reconcile persisted Always-on mode separately from queue readiness."""
        while not self.closed:
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Background service reconciliation failed: %s", type(exc).__name__)
                await asyncio.sleep(5)
            await asyncio.sleep(1)

    async def reconcile(self):
        # Captcha jobs retain their lease across worker invocations. Release
        # only when cancelled/terminal; queued captcha resumes reuse the lease.
        for name, service in self.services.items():
            # Off remains authoritative even if a previous stop failed or
            # an interrupted administrative request left a process behind.
            if self.mode(name) == ServiceMode.OFF:
                async with service.lock:
                    if self.mode(name) == ServiceMode.OFF and service.process is not None:
                        if time.monotonic() >= service.retry_after:
                            service.retry_after = time.monotonic() + 5
                            await self._apply_locked(name)
                    if self.mode(name) == ServiceMode.OFF:
                        continue
            for job_id in list(service.users):
                with self.sessions() as session:
                    job = session.get(Job, job_id)
                    done = job is None or job.status in TERMINAL_STATUSES
                if done:
                    await self.release(name, job_id)
            # A private credential generation must never be automatically
            # restarted. Reap a dead or abandoned generation before reuse.
            if name == "cobalt" and service.cobalt_private is not None:
                async with service.lock:
                    if (service.cobalt_private is not None
                            and (not service.has_leases or not service.process
                                 or service.process.returncode is not None)):
                        await self._stop(name)
                continue
            # Always-on and captcha-held services survive unexpected child
            # exits. Bound failed background retries rather than spinning.
            if (not self.closed and self.mode(name) != "off"
                    and (self.mode(name) == "always" or service.users)
                    and (not service.process or service.process.returncode is not None)
                    and time.monotonic() >= service.retry_after):
                async with service.lock:
                    try:
                        # Mode or leases may have changed while waiting for the lock.
                        mode = self.mode(name)
                        if (not self.closed and mode != ServiceMode.OFF
                                and (mode == ServiceMode.ALWAYS or service.users)
                                and (not service.process or service.process.returncode is not None)
                                and time.monotonic() >= service.retry_after
                                and (name != "cobalt" or service.cobalt_private is None)):
                            await self._start(name)
                    except RuntimeError:
                        pass  # Specific error already retained in live state/logs.

    async def close(self):
        self.closed = True
        for name, service in self.services.items():
            # The idle task may already hold this lock and be reaping its
            # process. Never cancel it in the middle of that stop operation.
            async with service.lock:
                if service.idle:
                    service.idle.cancel()
                    await asyncio.gather(service.idle, return_exceptions=True)
                    service.idle = None
                service.inspection = None
                await self._stop(name)
                service.users.clear()
                service.logs.clear()

