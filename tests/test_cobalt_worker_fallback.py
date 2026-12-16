"""Guarded worker orchestration; provider responses are deterministic doubles."""
import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from test_cobalt_tunnel import local_api  # shared pytest fixture

from app.completion import load_completed_files
from app.db import EngineSetting, Job, initialize_database, make_engine, make_session_factory
from app.engine_failures import EngineFailure, EngineFailureKind
from app.main import job_to_dict
from app.worker import JobWorker

POST = "https://www.youtube.com/watch?v=abcdefghijk"
PRIMARY = "Primary fixture failure"


def prepare(settings, *, url=POST, overrides=None, mode="on-demand", guarded=True,
            globals_=None, owner_id=None):
    settings = replace(settings, cobalt_guarded_runtime=guarded)
    settings.prepare_directories()
    db = make_engine(settings.database_url)
    initialize_database(db)
    sessions = make_session_factory(db)
    with sessions() as session:
        job = Job(url=url, engine="yt-dlp", overrides=overrides or {}, owner_id=owner_id)
        session.add(job)
        session.add(EngineSetting(engine="cobalt", settings={"mode": mode}))
        if globals_ is not None:
            session.add(EngineSetting(engine="yt-dlp", settings=globals_))
        session.commit()
        job_id = job.id
    worker = JobWorker(sessions, settings)
    return db, sessions, worker, job_id


def doubles(monkeypatch, worker, kind=EngineFailureKind.UNSUPPORTED, *, secondary_error=False,
            cancelled=False, primary_success=False):
    monkeypatch.setattr("app.worker.preflight_source_dns", lambda url: None)
    async def primary(**kwargs):
        path = kwargs["workdir"] / "primary.mp4"
        path.write_bytes(b"primary")
        if primary_success:
            return [path]
        raise EngineFailure(kind, PRIMARY)
    monkeypatch.setattr("app.worker.run_ytdlp", primary)
    acquire = AsyncMock()
    release = AsyncMock()
    monkeypatch.setattr(worker.services, "acquire", acquire)
    monkeypatch.setattr(worker.services, "release", release)
    monkeypatch.setattr(worker.services, "cobalt_authorization",
                        lambda job_id: "00000000-0000-4000-8000-000000000001")

    async def secondary(**kwargs):
        assert not list(kwargs["workdir"].iterdir()), "Primary bytes must be discarded"
        assert kwargs["api_key"] == "00000000-0000-4000-8000-000000000001"
        if cancelled:
            raise asyncio.CancelledError
        if secondary_error:
            raise EngineFailure(EngineFailureKind.NETWORK, "secret secondary URL")
        path = kwargs["workdir"] / "fallback.mp4"
        path.write_bytes(b"verified secondary fixture")
        return [path]
    cobalt = AsyncMock(side_effect=secondary)
    monkeypatch.setattr("app.worker.run_cobalt_tunnel", cobalt)
    delivered = AsyncMock(return_value=[])
    async def delivery(files, *args, **kwargs):
        return [{"path": str(path), "delivery": "local", "verified": True} for path in files]
    delivered.side_effect = delivery
    monkeypatch.setattr("app.worker.deliver_files", delivered)
    return acquire, release, cobalt, delivered


def get_job(sessions, job_id):
    with sessions() as session:
        return job_to_dict(session.get(Job, job_id))


def test_guarded_fallback_delivers_secondary_and_preserves_identity(settings, monkeypatch):
    db, sessions, worker, job_id = prepare(settings)
    acquire, release, cobalt, delivered = doubles(monkeypatch, worker)
    try:
        asyncio.run(worker._execute(job_id))
        acquire.assert_awaited_once_with("cobalt", job_id)
        release.assert_awaited_once_with("cobalt", job_id)
        cobalt.assert_awaited_once()
        delivered.assert_awaited_once()
        result = get_job(sessions, job_id)
        assert result["status"] == "completed", result["error"]
        assert result["engine"] == "yt-dlp" and result["output_engine"] == "cobalt"
        assert "Trying eligible single-post cobalt fallback" in result["log_text"]
        workdir = settings.data_dir / "jobs" / job_id
        assert load_completed_files(workdir) == [workdir / "fallback.mp4"]
        assert not (workdir / "primary.mp4").exists()
        # A retry after verified download must not invoke either engine again.
        from app.db import requeue_job
        with sessions() as session:
            requeue_job(session.get(Job, job_id), reason="verified retry")
            session.commit()
        asyncio.run(worker._execute(job_id))
        cobalt.assert_awaited_once()
        assert get_job(sessions, job_id)["output_engine"] == "cobalt"
    finally:
        db.dispose()


@pytest.mark.parametrize("options,kind", [
    ({"mode": "off"}, EngineFailureKind.UNSUPPORTED),
    ({"guarded": False}, EngineFailureKind.UNSUPPORTED),
    ({"url": POST + "&list=collection"}, EngineFailureKind.UNSUPPORTED),
    ({"url": "https://www.youtube.com/@channel"}, EngineFailureKind.UNSUPPORTED),
    ({"url": "https://other.invalid/watch?v=abcdefghijk"}, EngineFailureKind.UNSUPPORTED),
    ({"overrides": {"cookies_file": "personal.txt"}}, EngineFailureKind.UNSUPPORTED),
    ({"globals_": {"cookies_file": "admin.txt"}}, EngineFailureKind.UNSUPPORTED),
    ({"overrides": {"format": "bestaudio"}}, EngineFailureKind.UNSUPPORTED),
    ({"overrides": {"write_subtitles": True}}, EngineFailureKind.UNSUPPORTED),
    ({"overrides": {"allow_playlist": True}}, EngineFailureKind.UNSUPPORTED),
    ({}, EngineFailureKind.AUTH_REQUIRED),
    ({}, EngineFailureKind.ACCESS_DENIED),
    ({}, EngineFailureKind.RATE_LIMITED),
    ({}, EngineFailureKind.NETWORK),
])
def test_unqualified_failure_never_starts_daemon(settings, monkeypatch, options, kind):
    db, sessions, worker, job_id = prepare(settings, **options)
    acquire, release, cobalt, delivered = doubles(monkeypatch, worker, kind)
    try:
        asyncio.run(worker._execute(job_id))
        for call in (acquire, release, cobalt, delivered):
            call.assert_not_awaited()
        result = get_job(sessions, job_id)
        assert result["status"] == "failed"
        assert result["output_engine"] is None
        assert "Trying eligible single-post cobalt fallback" not in result["log_text"]
    finally:
        db.dispose()


@pytest.mark.parametrize("cancelled", [False, True])
def test_secondary_failure_or_cancel_releases_lease(settings, monkeypatch, cancelled):
    db, sessions, worker, job_id = prepare(settings)
    acquire, release, cobalt, delivered = doubles(
        monkeypatch, worker, secondary_error=not cancelled, cancelled=cancelled)
    try:
        asyncio.run(worker._execute(job_id))
        acquire.assert_awaited_once_with("cobalt", job_id)
        release.assert_awaited_once_with("cobalt", job_id)
        delivered.assert_not_awaited()
        result = get_job(sessions, job_id)
        assert result["status"] == ("cancelled" if cancelled else "failed")
        assert result["output_engine"] is None
        assert "secret secondary URL" not in result["log_text"]
        if not cancelled:
            assert PRIMARY in result["log_text"]
    finally:
        db.dispose()


def test_primary_success_never_runs_cobalt(settings, monkeypatch):
    db, sessions, worker, job_id = prepare(settings)
    acquire, release, cobalt, delivered = doubles(monkeypatch, worker, primary_success=True)
    try:
        asyncio.run(worker._execute(job_id))
        acquire.assert_not_awaited()
        cobalt.assert_not_awaited()
        result = get_job(sessions, job_id)
        assert result["status"] == "completed" and result["output_engine"] is None
    finally:
        db.dispose()


def test_failed_release_does_not_publish_success(settings, monkeypatch):
    db, sessions, worker, job_id = prepare(settings)
    acquire, release, cobalt, delivered = doubles(monkeypatch, worker)
    release.side_effect = RuntimeError("private release diagnostic")
    try:
        asyncio.run(worker._execute(job_id))
        delivered.assert_not_awaited()
        result = get_job(sessions, job_id)
        assert result["status"] == "failed"
        assert result["output_engine"] is None
        assert PRIMARY in result["log_text"]
        assert "private release diagnostic" not in result["log_text"]
        assert not load_completed_files(settings.data_dir / "jobs" / job_id)
    finally:
        db.dispose()


def test_additive_producer_migration_preserves_existing_job(settings):
    from sqlalchemy import text
    db, sessions, worker, job_id = prepare(settings)
    try:
        with db.begin() as conn:
            conn.execute(text("ALTER TABLE jobs DROP COLUMN output_engine"))
        initialize_database(db)
        result = get_job(sessions, job_id)
        assert result["engine"] == "yt-dlp" and result["output_engine"] is None
    finally:
        db.dispose()


def test_single_post_carousel_commits_all_artifacts(settings, monkeypatch):
    db, sessions, worker, job_id = prepare(settings, url="https://www.instagram.com/p/ABC_123/")
    acquire, release, cobalt, delivered = doubles(monkeypatch, worker)
    async def carousel(**kwargs):
        paths = [kwargs["workdir"] / "instagram_item_01.jpg",
                 kwargs["workdir"] / "instagram_item_02.mp4"]
        for path in paths:
            path.write_bytes(b"fixture")
        return paths
    cobalt.side_effect = carousel
    try:
        asyncio.run(worker._execute(job_id))
        acquire.assert_awaited_once_with("cobalt", job_id)
        release.assert_awaited_once_with("cobalt", job_id)
        result = get_job(sessions, job_id)
        assert result["status"] == "completed", result["error"]
        assert result["output_engine"] == "cobalt"
        workdir = settings.data_dir / "jobs" / job_id
        expected = [workdir / "instagram_item_01.jpg", workdir / "instagram_item_02.mp4"]
        assert load_completed_files(workdir) == expected
        assert delivered.await_args.args[0] == expected
    finally:
        db.dispose()


@pytest.mark.parametrize("source", ["personal", "provided", "wrong-owner", "auth-rejected"])
def test_scoped_cookies_only_use_exclusive_worker_lease(settings, monkeypatch, source):
    import hashlib
    from app.cookies import provided_cookie_dir, store_cookie_file
    url = "https://www.instagram.com/p/ABC_123/"
    settings.prepare_directories()
    content = b"# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tfixture\tdummy\n"
    overrides = {}
    if source == "provided":
        store_cookie_file(provided_cookie_dir(settings.data_dir), "www.instagram.com.txt",
                          content, settings.encryption_key)
    else:
        owner = "bob" if source == "wrong-owner" else "alice"
        filename = "nc-" + hashlib.sha256(owner.encode()).hexdigest()[:24] + "-instagram.com.txt"
        store_cookie_file(settings.data_dir / "cookies", filename, content, settings.encryption_key)
        overrides["cookies_file"] = filename
    db, sessions, worker, job_id = prepare(settings, url=url, overrides=overrides, owner_id="alice")
    kind = EngineFailureKind.AUTH_REQUIRED if source == "auth-rejected" else EngineFailureKind.UNSUPPORTED
    acquire, release, cobalt, delivered = doubles(monkeypatch, worker, kind)
    key = "00000000-0000-4000-8000-000000000001"
    private = AsyncMock(return_value=key)
    monkeypatch.setattr(worker.services, "acquire_cobalt_private", private)
    try:
        asyncio.run(worker._execute(job_id))
        acquire.assert_not_awaited()
        result = get_job(sessions, job_id)
        if source in {"personal", "provided"}:
            private.assert_awaited_once_with(job_id, "alice", url, {"instagram": ["fixture=dummy"]})
            release.assert_awaited_once_with("cobalt", job_id, private_key=key)
            cobalt.assert_awaited_once()
            assert result["status"] == "completed", result["error"]
            assert result["output_engine"] == "cobalt"
        else:
            private.assert_not_awaited()
            cobalt.assert_not_awaited()
            delivered.assert_not_awaited()
            assert result["status"] == "failed"
        assert "fixture=dummy" not in result["log_text"]
    finally:
        db.dispose()


def test_worker_fallback_with_real_http_tunnel(settings, monkeypatch, local_api):
    """Join worker orchestration to the actual adapter over loopback HTTP.

    The provider and primary engine are fixtures; no public network is used.
    """
    from app.adapters.cobalt_tunnel import run_cobalt_tunnel
    api = local_api
    db, sessions, worker, job_id = prepare(settings)
    try:
        acquire, release, _, delivered = doubles(monkeypatch, worker)
        monkeypatch.setattr("app.worker.run_cobalt_tunnel", run_cobalt_tunnel)
        worker.settings = replace(worker.settings, cobalt_api_url=api.base)
        asyncio.run(worker._execute(job_id))
        result = get_job(sessions, job_id)
        assert result["status"] == "completed", result["error"]
        assert result["output_engine"] == "cobalt"
        files = load_completed_files(settings.data_dir / "jobs" / job_id)
        assert len(files) == 1
        assert files[0].read_bytes() == b"synthetic fixture bytes"
        assert api.requests == [("POST", "/"), ("GET", "/tunnel?id=synthetic-secret")]
        assert api.authorization == ["Api-Key 00000000-0000-4000-8000-000000000001", None]
        acquire.assert_awaited_once_with("cobalt", job_id)
        release.assert_awaited_once_with("cobalt", job_id)
        delivered.assert_awaited_once()
        assert "synthetic-secret" not in result["log_text"]
    finally:
        db.dispose()


@pytest.mark.parametrize("failure", ["redirect", "truncated", "non-media"])
def test_worker_real_tunnel_failure_retains_original_error(settings, monkeypatch, local_api, failure):
    """Actual HTTP adapter failure must not publish or misattribute a worker job."""
    from app.adapters.cobalt_tunnel import run_cobalt_tunnel
    api = local_api
    if failure == "redirect":
        api.code = 302
    elif failure == "truncated":
        api.length += 10
    else:
        api.mime = "text/html"
    db, sessions, worker, job_id = prepare(settings)
    try:
        acquire, release, _, delivered = doubles(monkeypatch, worker)
        monkeypatch.setattr("app.worker.run_cobalt_tunnel", run_cobalt_tunnel)
        worker.settings = replace(worker.settings, cobalt_api_url=api.base)
        asyncio.run(worker._execute(job_id))
        result = get_job(sessions, job_id)
        assert result["status"] == "failed"
        assert result["output_engine"] is None
        assert PRIMARY in result["log_text"]
        assert "synthetic-secret" not in result["log_text"]
        assert api.requests == [("POST", "/"), ("GET", "/tunnel?id=synthetic-secret")]
        acquire.assert_awaited_once_with("cobalt", job_id)
        release.assert_awaited_once_with("cobalt", job_id)
        delivered.assert_not_awaited()
        workdir = settings.data_dir / "jobs" / job_id
        assert not load_completed_files(workdir)
        assert not (workdir / "media.mp4").exists()
        assert not (workdir / "media.mp4.part").exists()
    finally:
        db.dispose()


@pytest.mark.parametrize("second_failure", [False, True])
def test_worker_real_carousel_is_atomic(settings, monkeypatch, local_api, second_failure):
    """Join the existing picker fixture to actual worker delivery and rollback."""
    from app.adapters.cobalt_tunnel import run_cobalt_tunnel
    from test_cobalt_tunnel import set_carousel, INSTAGRAM_POST

    set_carousel(local_api)
    if second_failure:
        local_api.item_responses["/tunnel?id=video"] = (200, "text/html")
    db, sessions, worker, job_id = prepare(settings, url=INSTAGRAM_POST)
    try:
        acquire, release, _, delivered = doubles(monkeypatch, worker)
        monkeypatch.setattr("app.worker.run_cobalt_tunnel", run_cobalt_tunnel)
        worker.settings = replace(worker.settings, cobalt_api_url=local_api.base)
        asyncio.run(worker._execute(job_id))
        result = get_job(sessions, job_id)
        workdir = settings.data_dir / "jobs" / job_id
        files = [workdir / "instagram_item_01.jpg", workdir / "instagram_item_02.mp4"]
        assert local_api.requests == [("POST", "/"), ("GET", "/tunnel?id=photo"),
                                      ("GET", "/tunnel?id=video")]
        acquire.assert_awaited_once_with("cobalt", job_id)
        release.assert_awaited_once_with("cobalt", job_id)
        if second_failure:
            assert result["status"] == "failed"
            assert result["output_engine"] is None
            assert PRIMARY in result["log_text"]
            assert not load_completed_files(workdir)
            assert all(not path.exists() for path in files)
            assert not list(workdir.glob("*.part"))
            delivered.assert_not_awaited()
        else:
            assert result["status"] == "completed", result["error"]
            assert result["output_engine"] == "cobalt"
            assert load_completed_files(workdir) == files
            assert all(path.read_bytes() == b"synthetic fixture bytes" for path in files)
            delivered.assert_awaited_once()
            assert delivered.await_args.args[0] == files
    finally:
        db.dispose()
