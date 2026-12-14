from __future__ import annotations

import asyncio
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.adapters.aria2 import Aria2Rpc
from app.adapters.gallery_dl import run_gallery_dl
from app.adapters.generic import run_generic
from app.adapters.you_get import effective_settings as you_get_settings, permits_youtube_fallback, run_you_get
from app.adapters.svtplay import run_svtplay
from app.adapters.get_sauce import run_get_sauce
from app.adapters.yt_dlp import run_ytdlp
from app.adapters.cobalt_tunnel import eligible_single_post, run_cobalt_tunnel
from app.adapters.cobalt_cookies import selected_cookie_payload
from app.engine_failures import EngineFailure, EngineFailureKind, YouGetFallbackFailure
from app.adapters.streamlink import run_streamlink
from app.adapters.raw_manifest import run_manifest
from app.adapters.bbdown import run_bbdown
from app.adapters.pyload_candidate import run_pyload_candidate
from app.completion import WorkspaceRecoveryState, inspect_workspace_recovery, save_completed_files
from app.config import Settings
from app.background_services import BackgroundServices
from app.db import EngineSetting, Job, append_log, get_queued_jobs, record_cookie_auth_rejection, utcnow
from app.job_states import JobStatus, TERMINAL_STATUSES, ACTIVE_STATUSES, ENGINE_PROGRESS_STATUSES, InvalidJobTransition, transition_job
from app.delivery import deliver_files
from app.redaction import _redact
from app.engine_registry import ENGINE_DEFAULTS, ENGINE_DESCRIPTIONS, ENGINE_SETTING_KEYS
from app.engine_gate import disabled_engines, engine_permitted, pyload_candidate_permitted, telegram_candidate_permitted
from app.telegram_download import run_scoped_telegram
from app.cookies import CookieAuthenticationRejected, provided_cookie_for_url
from app.user_failures import user_failure_message, user_failure_reason
from app.security import preflight_source_dns


LOGGER = logging.getLogger(__name__)


def cobalt_original_settings(settings: dict, overrides: dict | None = None) -> bool:
    """Shared preview/download contract: only unmodified, cookie-free defaults."""
    defaults = ENGINE_DEFAULTS["yt-dlp"]
    effective = {**defaults, **settings, **(overrides or {})}
    # The existing standalone cookie selector sends an empty string when
    # cleared. That is explicitly no credential, not an engine customization.
    if effective.get("cookies_file") == "":
        effective.pop("cookies_file")
    return effective == defaults


def delivery_completion_status(delivered: list[dict[str, Any]]) -> JobStatus:
    """One derived final outcome: an existing Files collision is not delivery."""
    return (JobStatus.SKIPPED if any(item.get("skipped") is True for item in delivered)
            else JobStatus.COMPLETED)


class JobWorker:
    def __init__(self, session_factory, settings: Settings) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.aria2: Aria2Rpc | None = None
        self.services = BackgroundServices(session_factory, settings)
        self._service_task: asyncio.Task | None = None
        self._task: asyncio.Task | None = None
        self._active: set[asyncio.Task] = set()
        # Explicit identity mapping: names are diagnostic only, never an
        # authority for deciding which DB jobs to cancel at shutdown.
        self._active_jobs: dict[str, asyncio.Task] = {}
        self._active_engines: dict[str, str] = {}
        self._engine_deadlines: dict[str, asyncio.Timeout] = {}
        self._paused_remaining: dict[str, float] = {}
        self._stopping = False
        self._scheduler_consecutive_errors = 0
        self._last_scheduler_success: float | None = None
        self._last_scheduler_warning: float | None = None

    def readiness(self) -> tuple[bool, str]:
        """Dispatcher readiness (does not prove individual engine or destination health)."""
        if self._scheduler_consecutive_errors >= 3:
            return False, "scheduler_errors"
        if self._stopping:
            return False, "scheduler_stopping"
        if self._task is None:
            return False, "scheduler_not_started"
        if self._task.done():
            return False, "scheduler_stopped"
        if self._last_scheduler_success is None:
            return False, "scheduler_starting"
        if time.monotonic() - self._last_scheduler_success > 10.0:
            return False, "scheduler_stalled"
        return True, "ready"

    def get_aria2(self) -> Aria2Rpc:
        """Use one daemon for manifests and downloads, not competing RPC ports."""
        if self.aria2 is None:
            self.aria2 = Aria2Rpc(self.settings.data_dir, self.settings.aria2_rpc_port)
        return self.aria2

    async def pause_job(self, job_id: str) -> None:
        if self.aria2 is None or not self.aria2.can_control(job_id):
            raise RuntimeError("This job has no active aria2 transfer to pause")
        await self.aria2.pause(job_id)
        deadline = self._engine_deadlines.get(job_id)
        if deadline is not None and deadline.when() is not None:
            self._paused_remaining[job_id] = max(0.0, deadline.when() - asyncio.get_running_loop().time())
            deadline.reschedule(None)

    async def resume_job(self, job_id: str) -> None:
        if self.aria2 is None or not self.aria2.can_control(job_id):
            raise RuntimeError("This job has no paused aria2 transfer to resume")
        await self.aria2.resume(job_id)
        remaining = self._paused_remaining.pop(job_id, None)
        deadline = self._engine_deadlines.get(job_id)
        if deadline is not None and remaining is not None:
            deadline.reschedule(asyncio.get_running_loop().time() + remaining)

    async def start(self) -> None:
        self.settings.prepare_directories()
        self._recover_jobs()
        self._stopping = False
        self._scheduler_consecutive_errors = 0
        self._last_scheduler_success = None
        self._last_scheduler_warning = None
        if self.services.closed:
            self.services = BackgroundServices(self.session_factory, self.settings)
        self._task = asyncio.create_task(self._run_loop(), name="downloader-job-worker")
        self._service_task = asyncio.create_task(self.services.maintain(), name="downloader-service-lifecycle")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._service_task is not None:
            self._service_task.cancel()
            await asyncio.gather(self._service_task, return_exceptions=True)
            self._service_task = None
        active_ids = list(self._active_jobs)
        if active_ids:
            with self.session_factory() as session:
                for job_id in active_ids:
                    current = session.get(Job, job_id)
                    if current and current.status not in TERMINAL_STATUSES:
                        current.cancel_requested = True
                session.commit()
        if self._active:
            try:
                await asyncio.wait_for(asyncio.gather(*list(self._active), return_exceptions=True), timeout=12)
            except asyncio.TimeoutError:
                for task in list(self._active):
                    task.cancel()
                await asyncio.gather(*list(self._active), return_exceptions=True)
        if self.aria2 is not None:
            await self.aria2.close()
            self.aria2 = None
        await self.services.close()

    def _recover_jobs(self) -> None:
        with self.session_factory() as session:
            running = session.scalars(select(Job).where(Job.status.in_([s.value for s in ACTIVE_STATUSES if s != JobStatus.QUEUED]))).all()
            for job in running:
                transition_job(job, JobStatus.QUEUED)
                job.cancel_requested = False
                append_log(job, "Service restarted; job returned to the queue for recovery.")
            # An unclean shutdown can strand queued work with a stale cancellation flag.
            # A deliberately cancelled queued job has status "cancelled".
            stranded = session.scalars(
                select(Job).where(Job.status == "queued", Job.cancel_requested.is_(True))
            ).all()
            for job in stranded:
                job.cancel_requested = False
                append_log(job, "Cleared stale shutdown cancellation flag; job returned to the queue.")
            session.commit()

    def _select_queued_jobs(self, queued_jobs: list[Job], slots: int) -> list[Job]:
        engine_counts: dict[str, int] = {}
        for engine_name in self._active_engines.values():
            engine_counts[engine_name] = engine_counts.get(engine_name, 0) + 1

        selected: list[Job] = []
        for job in queued_jobs:
            if len(selected) >= slots:
                break
            limit = 1 if job.engine in {"pyload", "telegram"} else self.settings.max_concurrent_per_engine.get(job.engine, 1)
            if engine_counts.get(job.engine, 0) >= limit:
                continue
            selected.append(job)
            engine_counts[job.engine] = engine_counts.get(job.engine, 0) + 1
        return selected

    def _task_done(self, job_id: str, task: asyncio.Task) -> None:
        if task.done() and not task.cancelled():
            failure = task.exception()
            if failure is not None:
                # Never log raw engine output, URLs or credentials.
                LOGGER.error("download_job_task_unhandled exception_type=%s",
                             type(failure).__name__)
        self._active.discard(task)
        # A delayed callback must not erase a newer attempt with the same ID.
        if self._active_jobs.get(job_id) is task:
            self._active_jobs.pop(job_id, None)
            self._active_engines.pop(job_id, None)

    def _available_slots(self) -> int:
        # Keep the pyLoad lease and per-engine cap while an owned challenge is
        # waiting. Other engines can progress; a resumed pyLoad can temporarily
        # exceed the global transfer cap by one, but no new work is admitted then.
        candidates = [job_id for job_id, task in self._active_jobs.items()
                      if task in self._active and self._active_engines.get(job_id) == "pyload"]
        waiting = 0
        if candidates:
            with self.session_factory() as session:
                waiting = len(session.scalars(select(Job.id).where(
                    Job.id.in_(candidates), Job.engine == "pyload",
                    Job.status == JobStatus.CAPTCHA_WAITING)).all())
        return max(0, self.settings.max_concurrent_downloads - len(self._active) + waiting)

    async def _run_loop(self) -> None:
        while not self._stopping:
            try:
                slots = self._available_slots()
                if slots:
                    active_counts: dict[str, int] = {}
                    for engine_name in self._active_engines.values():
                        active_counts[engine_name] = active_counts.get(engine_name, 0) + 1
                    saturated_engines = {
                        engine_name
                        for engine_name, engine_limit in self.settings.max_concurrent_per_engine.items()
                        if active_counts.get(engine_name, 0) >= engine_limit
                    }
                    # Filter saturated engines in SQL *before* applying LIMIT;
                    # otherwise 100 queued items of a busy engine can hide a
                    # runnable job of another engine.
                    with self.session_factory() as session:
                        blocked = saturated_engines | disabled_engines(session)
                        if active_counts.get("pyload", 0) or not pyload_candidate_permitted(session, self.settings):
                            blocked.add("pyload")
                        if active_counts.get("telegram", 0) or not telegram_candidate_permitted(self.settings):
                            blocked.add("telegram")
                        queued = get_queued_jobs(session, max(100, slots), blocked)
                    for job in self._select_queued_jobs(queued, slots):
                        job_id = job.id
                        task = asyncio.create_task(self._execute(job_id), name=f"download-{job_id}")
                        self._active.add(task)
                        self._active_jobs[job_id] = task
                        self._active_engines[job_id] = job.engine
                        task.add_done_callback(
                            lambda done, identifier=job_id: self._task_done(identifier, done)
                        )
                self._last_scheduler_success = time.monotonic()
                self._scheduler_consecutive_errors = 0
                await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._scheduler_consecutive_errors += 1
                now = time.monotonic()
                if self._last_scheduler_warning is None or now - self._last_scheduler_warning >= 60:
                    LOGGER.warning(
                        "download_scheduler_failure consecutive=%d exception_type=%s",
                        self._scheduler_consecutive_errors, type(exc).__name__,
                    )
                    self._last_scheduler_warning = now
                await asyncio.sleep(1.0)

    def _reserve_youtube_fallback(self, job_id: str) -> bool:
        """Transfer this job's existing slot, honoring target admission."""
        if self._active_engines.get(job_id) != "you-get":
            return False
        limit = self.settings.max_concurrent_per_engine.get("yt-dlp", 1)
        if sum(name == "yt-dlp" for name in self._active_engines.values()) >= limit:
            return False
        with self.session_factory() as session:
            if not engine_permitted(session, "yt-dlp"):
                return False
            row = session.get(EngineSetting, "yt-dlp")
            configured = {**ENGINE_DEFAULTS["yt-dlp"], **(row.settings or {})} if row else ENGINE_DEFAULTS["yt-dlp"]
            if configured != ENGINE_DEFAULTS["yt-dlp"]:
                return False
        if shutil.which("yt-dlp") is None:
            return False
        self._active_engines[job_id] = "yt-dlp"
        return True

    async def _youtube_fallback(self, *, primary, job_id, url, workdir,
                                global_settings, overrides, cookie_dir,
                                on_progress, on_log, is_cancelled):
        if await is_cancelled():
            raise asyncio.CancelledError
        if not self.settings.you_get_fallback_candidate:
            raise primary
        if not permits_youtube_fallback(url, global_settings, overrides, primary):
            raise primary
        if not self._reserve_youtube_fallback(job_id):
            await on_log("yt-dlp fallback not admitted: policy, capacity, executable or settings")
            raise primary
        # The canonical worker publishes attribution and completion; never
        # mix partial primary output with a verified secondary result.
        shutil.rmtree(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        await on_log("you-get reported unsupported YouTube video format; trying yt-dlp")
        selected_cookie = you_get_settings(global_settings, overrides)["cookies_file"]
        fallback_overrides = {"cookies_file": selected_cookie} if selected_cookie else {}
        try:
            return await run_ytdlp(
                executable="yt-dlp", url=url, workdir=workdir,
                global_settings={}, overrides=fallback_overrides, cookie_dir=cookie_dir,
                encryption_key=self.settings.encryption_key, on_progress=on_progress,
                on_log=on_log, is_cancelled=is_cancelled,
            )
        except asyncio.CancelledError:
            raise
        except EngineFailure as secondary:
            raise YouGetFallbackFailure(secondary.kind) from None
        except TimeoutError:
            raise YouGetFallbackFailure(EngineFailureKind.TIMEOUT) from None
        except Exception:
            raise YouGetFallbackFailure(EngineFailureKind.UNKNOWN) from None

    async def _cobalt_fallback(self, *, primary, job_id, url, workdir,
                               global_settings, overrides, on_progress, on_log,
                               is_cancelled, owner_id=None, cookie_dir=None):
        """One secondary attempt; preserve primary errors and job identity.

        Explicit selections and modified formats remain ineligible. A vault
        credential is usable only inside a dedicated process generation.
        """
        filename = overrides.get("cookies_file")
        private = bool(filename and owner_id and cookie_dir is not None
                       and not global_settings.get("cookies_file"))
        checked_overrides = ({k: v for k, v in overrides.items() if k != "cookies_file"}
                             if private else overrides)
        if (primary.kind not in {EngineFailureKind.UNSUPPORTED, EngineFailureKind.NO_OUTPUT}
                or not eligible_single_post(url)
                or not cobalt_original_settings(global_settings, checked_overrides)
                or not self.services.cobalt_candidate_allowed()
                or self.services.mode("cobalt") == "off"):
            raise primary
        if await is_cancelled():
            raise asyncio.CancelledError
        try:
            private_key = None
            if private:
                payload = selected_cookie_payload(settings=self.settings, owner_id=owner_id,
                                                  url=url, directory=cookie_dir, filename=filename)
                private_key = await self.services.acquire_cobalt_private(job_id, owner_id, url, payload)
            else:
                await self.services.acquire("cobalt", job_id)
            try:
                if await is_cancelled():
                    raise asyncio.CancelledError
                key = self.services.cobalt_authorization(job_id)
                # A failed primary engine may leave incomplete media. A second
                # attempt must never mix it with the secondary's verified output.
                shutil.rmtree(workdir)
                workdir.mkdir(parents=True, exist_ok=True)
                await on_log("Trying eligible single-post cobalt fallback")
                return await run_cobalt_tunnel(
                    url=url, base_url=self.settings.cobalt_api_url,
                    api_key=key, workdir=workdir, on_progress=on_progress,
                    on_log=on_log, is_cancelled=is_cancelled,
                )
            finally:
                if private_key is not None:
                    await self.services.release("cobalt", job_id, private_key=private_key)
                else:
                    await self.services.release("cobalt", job_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Secondary diagnostics may contain capability URLs or secrets.
            # A failed release must not turn unconfirmed cleanup into success.
            if await is_cancelled() or asyncio.current_task().cancelling():
                raise asyncio.CancelledError from None
            await on_log("Cobalt fallback did not complete; retaining primary failure")
            raise primary from None

    async def _execute(self, job_id: str) -> None:
        with self.session_factory() as session:
            job = session.get(Job, job_id)
            if not job or job.status != "queued":
                return
            # Recheck after scheduler selection in case the admin changed the
            # policy between SQL selection and worker admission.
            if job.engine == "pyload":
                if not pyload_candidate_permitted(session, self.settings):
                    return
            elif job.engine == "telegram":
                if not telegram_candidate_permitted(self.settings):
                    return
            elif not engine_permitted(session, job.engine):
                return
            transition_job(job, JobStatus.STARTING)
            # Preserve previously verified delivery records on crash recovery.
            # The explicit retry API clears these records itself; if the
            # completed-download manifest is missing we clear them below.
            job.updated_at = utcnow()
            append_log(job, f"Job started with engine {job.engine}")
            url, engine, overrides = job.url, job.engine, dict(job.overrides or {})
            owner_id = job.owner_id
            engine_row = session.get(EngineSetting, engine)
            global_settings = {**ENGINE_DEFAULTS.get(engine, {}), **(engine_row.settings if engine_row else {})}
            session.commit()

        # Capture only the caller's selection, before silent administrator
        # fallback mutates the local overrides. Explicit gallery selections
        # must stay unauthenticated; fallback credentials are never reported.
        personal_cookie = overrides.get("cookies_file") if owner_id is not None else None
        cookie_guidance = None
        if ("cookies_file" in ENGINE_SETTING_KEYS.get(engine, ())
                and "gallery_items" not in overrides and "gallery_item_ids" not in overrides):
            cookie_guidance = "selected" if overrides.get("cookies_file") else "available"

        async def on_log(message: str) -> None:
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                if current:
                    safe = _redact(message)
                    append_log(current, safe)
                    session.commit()

        async def on_progress(data: dict[str, Any]) -> None:
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                if current:
                    state = data.get("state", JobStatus.DOWNLOADING.value)
                    if state not in ENGINE_PROGRESS_STATUSES:
                        raise InvalidJobTransition("Engine emitted an unsupported progress state")
                    # RPC polling may briefly report an old active state after pause.
                    if current.status == JobStatus.PAUSED and state == JobStatus.DOWNLOADING and job_id in self._paused_remaining:
                        return
                    transition_job(current, state, progress={**data, "state": state})
                    current.updated_at = utcnow()
                    session.commit()

        async def is_cancelled() -> bool:
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                return not current or current.cancel_requested

        async def is_stopped() -> bool:
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                return bool(current and current.stop_requested and not current.cancel_requested)

        async def on_delivered(item: dict[str, Any]) -> None:
            # Keep verified partial results if cancellation interrupts a
            # multi-file delivery; remote writes cannot be rolled back safely.
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                if current:
                    # Re-delivery after a restart may verify the same file
                    # again. Replace the old record rather than duplicating it.
                    existing = [
                        old for old in (current.output_files or [])
                        if not (
                            isinstance(old, dict)
                            and old.get("path") == item.get("path")
                            and old.get("delivery") == item.get("delivery")
                        )
                    ]
                    current.output_files = [*existing, item]
                    session.commit()

        verified_output = False
        output_engine = None
        try:
            if engine == "pyload":
                # Reject non-fixture jobs before any recovery or delivery, too.
                from urllib.parse import urlsplit
                parsed = urlsplit(url)
                if (owner_id != self.settings.pyload_isolated_fixture_owner
                        or (owner_id is not None and not (self.settings.allow_private_webdav_targets
                                                          and self.settings.allow_insecure_webdav))
                        or overrides or parsed.scheme != "http"
                        or parsed.hostname != "192.0.0.9" or parsed.path != "/fixture.bin"
                        or parsed.username or parsed.password or parsed.query or parsed.fragment):
                    raise ValueError("Isolated pyLoad candidate accepts fixture jobs only")
            if engine == "telegram":
                from app.adapters.telegram_candidate import parse_telegram_post
                parse_telegram_post(url)
                if overrides:
                    raise ValueError("Telegram candidate does not accept job overrides")
            # A workspace error must pass through the normal FAILED transition.
            workdir = (self.settings.data_dir / "jobs" / job_id).resolve()
            workdir.mkdir(parents=True, exist_ok=True)
            recovery = inspect_workspace_recovery(workdir)
            existing_files = list(recovery.files)
            verified_output = bool(existing_files)
            if recovery.state != WorkspaceRecoveryState.VERIFIED_COMPLETION:
                # The only durable authority to preserve previous delivery
                # records is a verified complete-download manifest.
                with self.session_factory() as session:
                    current = session.get(Job, job_id)
                    if current and (current.output_files or current.output_engine):
                        current.output_files = []
                        current.output_engine = None
                        append_log(
                            current,
                            "Cleared prior delivery records: no verified completed-download manifest survived recovery",
                        )
                        session.commit()
            if recovery.state == WorkspaceRecoveryState.DISCARD_UNVERIFIED:
                # Treat partial files (with or without an invalid manifest)
                # explicitly as interrupted output, never reusable media.
                shutil.rmtree(workdir)
                workdir.mkdir(parents=True, exist_ok=True)
                await on_log("Discarded unverified output left by an interrupted download")
            if engine == "streamlink" and not existing_files and await is_stopped():
                # A crash/shutdown after accepted Stop must not start recording
                # again. Only the normal verified manifest can be recovered.
                raise RuntimeError("Recording was interrupted before finalization")
            if not existing_files and not self.settings.allow_private_targets and engine != "generic":
                # Check every A/AAAA answer before the engine starts. This is
                # defense in depth, not DNS pinning: an egress firewall is
                # still required for redirects and engine-discovered URLs.
                await asyncio.to_thread(preflight_source_dns, url)
            # The owner gateway has already chosen an explicit or matching
            # personal cookie. Only if none was selected, resolve the current
            # provisioned exact-host fallback at execution time. Never persist
            # or return the administrator's filename in the job.
            cookie_dir = self.settings.data_dir / "cookies"
            if (not existing_files and owner_id is not None
                    and engine in {"yt-dlp", "gallery-dl", "you-get", "streamlink", "n-m3u8dl-re", "bbdown"}
                    and not overrides.get("cookies_file") and "gallery_items" not in overrides and "gallery_item_ids" not in overrides):
                provided = provided_cookie_for_url(self.settings.data_dir, url)
                if provided is not None:
                    cookie_dir = provided.parent
                    overrides["cookies_file"] = provided.name
            # Deadline covers the engine invocation, not verified delivery or
            # checksum readback; an expired engine fails with a distinct error.
            async with asyncio.timeout(self.settings.job_timeout_seconds) as deadline:
                self._engine_deadlines[job_id] = deadline
                if existing_files:
                    await on_log(f"Recovery verified {len(existing_files)} completed output file(s); skipping another download")
                    files = existing_files
                elif engine == "yt-dlp":
                    try:
                        files = await run_ytdlp(
                            executable="yt-dlp", url=url, workdir=workdir,
                            global_settings=global_settings, overrides=overrides,
                            cookie_dir=cookie_dir,
                            encryption_key=self.settings.encryption_key,
                            on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                        )
                    except EngineFailure as primary:
                        files = await self._cobalt_fallback(
                            primary=primary, job_id=job_id, url=url, workdir=workdir,
                            global_settings=global_settings, overrides=overrides,
                            on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                            owner_id=owner_id, cookie_dir=cookie_dir,
                        )
                        output_engine = "cobalt"
                elif engine == "gallery-dl":
                    files = await run_gallery_dl(
                        executable="gallery-dl", url=url, workdir=workdir,
                        global_settings=global_settings, overrides=overrides,
                        cookie_dir=cookie_dir,
                        encryption_key=self.settings.encryption_key,
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                    )
                elif engine == "generic":
                    files = await run_generic(
                        executable="curl", url=url, workdir=workdir,
                        global_settings=global_settings, overrides=overrides,
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                        allow_private_targets=self.settings.allow_private_targets,
                    )
                elif engine == "you-get":
                    try:
                        files = await run_you_get(
                            executable="you-get", url=url, workdir=workdir,
                            global_settings=global_settings, overrides=overrides,
                            cookie_dir=cookie_dir, encryption_key=self.settings.encryption_key,
                            on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                        )
                    except EngineFailure as primary:
                        files = await self._youtube_fallback(
                            primary=primary, job_id=job_id, url=url, workdir=workdir,
                            global_settings=global_settings, overrides=overrides,
                            cookie_dir=cookie_dir, on_progress=on_progress, on_log=on_log,
                            is_cancelled=is_cancelled,
                        )
                        output_engine = "yt-dlp"
                elif engine == "get-sauce":
                    files = await run_get_sauce(
                        executable="get-sauce", url=url, workdir=workdir,
                        global_settings=global_settings, overrides=overrides,
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                    )
                elif engine == "svtplay-dl":
                    files = await run_svtplay(
                        executable="svtplay-dl", url=url, workdir=workdir,
                        global_settings=global_settings, overrides=overrides,
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                    )
                elif engine == "n-m3u8dl-re":
                    files = await run_manifest(
                        executable="N_m3u8DL-RE", url=url, workdir=workdir,
                        settings={key: value for key, value in {**global_settings, **overrides}.items() if key != "cookies_file"},
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                        cookie_dir=cookie_dir, cookies_file=overrides.get("cookies_file"),
                        encryption_key=self.settings.encryption_key,
                    )
                elif engine == "streamlink":
                    files = await run_streamlink(
                        executable="streamlink", url=url, workdir=workdir,
                        quality=overrides.get("quality", global_settings["quality"]),
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                        is_stopped=is_stopped, cookie_dir=cookie_dir,
                        cookies_file=overrides.get("cookies_file"), encryption_key=self.settings.encryption_key,
                    )
                elif engine == "bbdown":
                    files = await run_bbdown(
                        executable="BBDown", url=url, workdir=workdir,
                        global_settings=global_settings, overrides=overrides,
                        cookie_dir=cookie_dir, encryption_key=self.settings.encryption_key,
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                    )
                elif engine == "telegram":
                    files = await run_scoped_telegram(
                        session_factory=self.session_factory, encryption_key=self.settings.encryption_key,
                        owner_id=owner_id, url=url, workdir=workdir,
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                    )
                elif engine == "pyload":
                    # Internal fixture only; public job admission is unchanged.
                    await self.services.acquire("pyload", job_id)
                    try:
                        key = self.services.pyload_candidate_authorization(job_id)
                        async def bind_package(identity):
                            await self.services.bind_pyload_package(job_id, identity)
                        async def manual_wait(was_waiting):
                            return await self.services.pyload_wait_deadline(job_id, owner_id, was_waiting=was_waiting)
                        files = await run_pyload_candidate(
                            url=url, api_url=self.settings.pyload_api_url, api_key=key,
                            shared_root=self.settings.pyload_shared_root, workdir=workdir,
                            on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                            on_owned_package=bind_package,
                            on_manual_wait=manual_wait if owner_id else None,
                        )
                    finally:
                        await self.services.release("pyload", job_id)
                elif engine == "aria2c":
                    files = await self.get_aria2().download(
                        url=url, job_id=job_id, workdir=workdir,
                        global_settings=global_settings, overrides=overrides,
                        on_progress=on_progress, on_log=on_log, is_cancelled=is_cancelled,
                    )
                else:
                    raise ValueError(f"Unsupported engine: {engine}")
            if await is_cancelled():
                raise asyncio.CancelledError
            if not existing_files:
                # Commit attribution before publishing the durable manifest.
                # Recovery clears it if no valid manifest survived a crash.
                with self.session_factory() as session:
                    current = session.get(Job, job_id)
                    if current:
                        current.output_engine = output_engine
                        session.commit()
                save_completed_files(workdir, files)
                verified_output = True
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                if current:
                    transition_job(current, JobStatus.DELIVERING)
                    append_log(current, "Download complete; delivering output files")
                    session.commit()
            delivered = await deliver_files(
                files, job_id, self.session_factory, self.settings,
                is_cancelled=is_cancelled, on_delivered=on_delivered,
            )
            if await is_cancelled():
                raise asyncio.CancelledError
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                if current:
                    outcome = delivery_completion_status(delivered)
                    transition_job(current, outcome)
                    current.output_files = delivered
                    current.progress = {**(current.progress or {}), "state": outcome.value, "percent": 100}
                    current.finished_at = utcnow()
                    if outcome == JobStatus.SKIPPED:
                        append_log(current, "Delivery skipped: existing destination item kept")
                    else:
                        append_log(current, f"Delivery verified for {len(delivered)} file(s)")
                    session.commit()
        except asyncio.CancelledError:
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                if current:
                    if not verified_output:
                        current.output_engine = None
                    if self._stopping:
                        transition_job(current, JobStatus.QUEUED)
                        current.cancel_requested = False
                        append_log(current, "Service is stopping; unfinished job returned to the queue")
                    else:
                        was_delivering = current.status == "delivering"
                        transition_job(current, JobStatus.CANCELLED)
                        if was_delivering and current.output_files:
                            current.progress = {**(current.progress or {}),
                                                "partial_delivery": True,
                                                "verified_file_count": len(current.output_files)}
                        if was_delivering:
                            append_log(
                                current,
                                "Delivery cancelled; some files may already exist at the destination. "
                                "Verified completed uploads remain listed in output_files.",
                            )
                        else:
                            append_log(current, "Job cancelled")
                    session.commit()
        except Exception as exc:
            message = _redact(str(exc))
            with self.session_factory() as session:
                current = session.get(Job, job_id)
                if current:
                    if not verified_output:
                        current.output_engine = None
                    was_delivering = current.status == JobStatus.DELIVERING
                    # Only actual typed rejection from materialization of the
                    # original personal selection is evidence. Never invalidate
                    # admin fallback, globals, transport errors or delivery.
                    if (not was_delivering and cookie_guidance == "selected"
                            and isinstance(exc, CookieAuthenticationRejected)
                            and personal_cookie and exc.source == self.settings.data_dir / "cookies" / personal_cookie):
                        if not record_cookie_auth_rejection(session, personal_cookie, exc.fingerprint):
                            append_log(current, "Could not record cookie authentication evidence; retry or replace the cookie.")
                    transition_job(current, JobStatus.FAILED, failure_reason=user_failure_reason(
                        exc, during_delivery=was_delivering, cookie_guidance=cookie_guidance,
                    ))
                    if was_delivering and current.output_files:
                        current.progress = {**(current.progress or {}),
                                            "partial_delivery": True,
                                            "verified_file_count": len(current.output_files)}
                    current.error = user_failure_message(
                        exc, during_delivery=was_delivering,
                        cookie_guidance=cookie_guidance,
                    )
                    current.finished_at = utcnow()
                    append_log(current, f"Job failed: {message}")
                    session.commit()

        finally:
            self._engine_deadlines.pop(job_id, None)
            self._paused_remaining.pop(job_id, None)
