"""Narrow, not-yet-admitted transport for the isolated pyLoad candidate.

The caller owns the daemon lease, network isolation and a private empty
workspace. No user/account settings, captcha handling or production routing.
The pinned upstream contract is collector (0) -> queue (1), with per-link
DownloadStatus values from pyload/core/datatypes/enums.py.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import re
import json
import os
import stat
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app.adapters.generic import effective_settings
from app.engine_failures import EngineFailure, EngineFailureKind
from app.pyload_manual_choice import interactive_choice
from app.security import validate_target_url

MAX_RESPONSE = 256 * 1024
PENDING = frozenset({2, 3, 5, 6, 7, 10, 11, 12, 13, 14})
REJECTED = {1: EngineFailureKind.NOT_FOUND, 4: EngineFailureKind.NO_OUTPUT,
            8: EngineFailureKind.UNKNOWN, 9: EngineFailureKind.UNKNOWN}


def _fail(message, kind=EngineFailureKind.UNKNOWN):
    return EngineFailure(kind, message)


def _endpoint(value):
    p = urlsplit(validate_target_url(value, "generic", allow_private=True))
    if (p.scheme != "http" or p.hostname != "127.0.0.1" or not p.port
            or p.netloc != f"127.0.0.1:{p.port}" or p.path not in ("", "/")
            or p.query or p.fragment):
        raise ValueError("pyLoad requires an exact local IPv4 HTTP endpoint")
    return f"http://127.0.0.1:{p.port}"


class _Api:
    def __init__(self, client, base, prefix="/api/"):
        self.client, self.base, self.prefix = client, base, prefix

    async def call(self, method, route, **kwargs):
        try:
            async with self.client.stream(method, self.base + self.prefix + route, **kwargs) as response:
                if response.status_code != 200:
                    kinds = {401: EngineFailureKind.AUTH_REQUIRED, 403: EngineFailureKind.ACCESS_DENIED,
                             429: EngineFailureKind.RATE_LIMITED}
                    raise _fail("pyLoad API rejected a request", kinds.get(response.status_code, EngineFailureKind.UNKNOWN))
                data = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE:
                        raise _fail("pyLoad API response exceeds bound")
            result = json.loads(data)
        except httpx.HTTPError:
            raise _fail("pyLoad local API transport failed", EngineFailureKind.NETWORK) from None
        except (ValueError, UnicodeError):
            raise _fail("Invalid pyLoad API response") from None
        if isinstance(result, dict) and "error" in result:
            raise _fail("pyLoad API reported a failure")
        return result

    async def package(self, identifier, label):
        result = await self.call("GET", "get_package_data", params={"package_id": identifier})
        if (not isinstance(result, dict) or type(result.get("pid")) is not int
                or result["pid"] != identifier or result.get("name") != label
                or result.get("folder") != label):
            raise _fail("pyLoad package identity or isolated folder mismatch")
        return result

    async def delete_owned(self, identifier, label):
        # Revalidate ownership immediately before deleting; never delete all
        # finished transfers or another package based on a reused numeric ID.
        await self.package(identifier, label)
        await self.call("POST", "delete_packages", json={"package_ids": [identifier]})
        for route in ("get_queue", "get_collector"):
            rows = await self.call("GET", route)
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise _fail("Invalid pyLoad cleanup readback")
            if any(row.get("pid") == identifier for row in rows):
                raise _fail("pyLoad package was not removed")


def valid_manual_answer(answer):
    return (isinstance(answer, str) and 1 <= len(answer) <= 128
            and bool(answer.strip()) and answer.isprintable())


async def _manual_call(api_url, api_key, identity, route, extra, transport):
    base = _endpoint(api_url)
    package_id, file_id, label = identity
    if (any(type(v) is not int or v <= 0 for v in (package_id, file_id))
            or not isinstance(label, str) or not re.fullmatch(r"core-[0-9a-f]{32}", label)
            or not isinstance(api_key, str) or not api_key.startswith("pl_") or len(api_key) < 8):
        raise ValueError("Invalid private pyLoad manual request")
    try:
        async with asyncio.timeout(5):
            async with httpx.AsyncClient(headers={"X-API-Key": api_key}, trust_env=False,
                                         follow_redirects=False, timeout=5, transport=transport) as client:
                return await _Api(client, base, "/core-candidate/manual/").call(
                    "POST", route, json={"package_id": package_id, "file_id": file_id, "label": label, **extra})
    except TimeoutError:
        raise _fail("pyLoad manual request timed out", EngineFailureKind.TIMEOUT) from None


async def attach_manual_client(*, api_url, api_key, identity, transport=None):
    """Attach the trusted human-response gateway to an owned collector before queueing."""
    result = await _manual_call(api_url, api_key, identity, "attach", {}, transport)
    if not isinstance(result, dict) or set(result) != {"attached"} or result["attached"] is not True:
        raise _fail("pyLoad manual client attachment was not confirmed")


async def read_manual_task(*, api_url, api_key, identity, transport=None):
    """Private candidate transport: never return arbitrary upstream fields."""
    result = await _manual_call(api_url, api_key, identity, "task", {}, transport)
    if not isinstance(result, dict) or set(result) != {"task"}:
        raise _fail("Invalid pyLoad manual response")
    task = result["task"]
    if task is None:
        return None
    if (not isinstance(task, dict)
            or type(task.get("task_id")) is not int or task["task_id"] < 0
            or type(task.get("seconds_remaining")) is not int
            or not 1 <= task["seconds_remaining"] <= 3600):
        raise _fail("Invalid pyLoad manual task")
    if task.get("kind") == "interactive":
        if (set(task) != {"task_id", "kind", "prompt", "choices", "seconds_remaining"}
                or interactive_choice({"prompt": task["prompt"], "choices": task["choices"]}) is None):
            raise _fail("Invalid pyLoad interactive task")
        return task
    if (set(task) != {"task_id", "image_mime", "image_base64", "seconds_remaining"}
            or task["image_mime"] not in ("image/png", "image/jpeg")
            or not isinstance(task["image_base64"], str) or len(task["image_base64"]) > 131072):
        raise _fail("Invalid pyLoad manual task")
    try:
        image = base64.b64decode(task["image_base64"], validate=True)
    except (ValueError, binascii.Error):
        raise _fail("Invalid pyLoad manual image") from None
    magic = b"\x89PNG\r\n\x1a\n" if task["image_mime"] == "image/png" else b"\xff\xd8\xff"
    if not image.startswith(magic) or len(image) > 96 * 1024:
        raise _fail("Invalid pyLoad manual image")
    return task


async def submit_manual_answer(*, api_url, api_key, identity, task_id, answer, transport=None):
    """Send only a human-entered response, once; no provider-success claim."""
    if type(task_id) is not int or task_id < 0 or not valid_manual_answer(answer):
        raise ValueError("Invalid manual answer")
    result = await _manual_call(api_url, api_key, identity, "answer",
                                {"task_id": task_id, "answer": answer}, transport)
    if not isinstance(result, dict) or set(result) != {"accepted"} or type(result["accepted"]) is not bool:
        raise _fail("Invalid pyLoad manual acknowledgement")
    return result["accepted"]


def _link(package, identifier, fid=None):
    rows = package.get("links")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise _fail("pyLoad candidate requires exactly one package file", EngineFailureKind.UNSUPPORTED)
    row = rows[0]
    if (type(row.get("fid")) is not int or row["fid"] <= 0
            or type(row.get("package_id")) is not int or row["package_id"] != identifier
            or (fid is not None and row["fid"] != fid)
            or type(row.get("status")) is not int):
        raise _fail("pyLoad returned an unexpected file identity")
    return row


async def _handoff(shared_root, label, row, workdir, is_cancelled):
    name, expected = row.get("name"), row.get("size")
    try:
        if not isinstance(name, str) or not name:
            raise ValueError
        name = effective_settings({}, {"filename": name})["filename"]
    except ValueError:
        raise _fail("Unsafe pyLoad file name") from None
    if type(expected) is not int or expected <= 0:
        raise _fail("Invalid pyLoad output size", EngineFailureKind.NO_OUTPUT)
    if shared_root.is_symlink() or workdir.is_symlink():
        raise _fail("Redirected pyLoad storage or workspace")
    final = workdir / name
    partial = workdir / (name + ".part")
    if final.exists() or final.is_symlink():
        raise _fail("pyLoad output already exists")
    created = False
    root_fd = folder_fd = source_fd = None
    try:
        # Directory-relative opens prevent symlink traversal even if the
        # shared storage changes between metadata inspection and opening.
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        root_fd = os.open(shared_root, flags)
        folder_fd = os.open(label, flags, dir_fd=root_fd)
        source_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd)
        before = os.fstat(source_fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != expected:
            raise _fail("pyLoad output is not one complete regular file", EngineFailureKind.NO_OUTPUT)
        count = 0
        with partial.open("xb") as target:
            created = True
            while chunk := os.read(source_fd, 1024 * 1024):
                if await is_cancelled():
                    raise asyncio.CancelledError
                count += len(chunk)
                if count > expected:
                    raise _fail("pyLoad file changed during handoff", EngineFailureKind.NO_OUTPUT)
                target.write(chunk)
                await asyncio.sleep(0)
            target.flush()
            os.fsync(target.fileno())
        after = os.fstat(source_fd)
        if (count != expected or after.st_size != expected
                or after.st_mtime_ns != before.st_mtime_ns or after.st_ctime_ns != before.st_ctime_ns):
            raise _fail("pyLoad file changed during handoff", EngineFailureKind.NO_OUTPUT)
        if await is_cancelled():
            raise asyncio.CancelledError
        final.hardlink_to(partial)
        return final, (_directory_identity(os.fstat(root_fd)),
                       _directory_identity(os.fstat(folder_fd)), _file_identity(after))
    except OSError:
        raise _fail("pyLoad file handoff failed", EngineFailureKind.NO_OUTPUT) from None
    finally:
        for fd in (source_fd, folder_fd, root_fd):
            if fd is not None:
                os.close(fd)
        if created:
            partial.unlink(missing_ok=True)


def _directory_identity(info):
    return info.st_dev, info.st_ino


def _file_identity(info):
    return (info.st_dev, info.st_ino, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def _snapshot_failed_source(shared_root, label, row):
    """Capture only the known regular file in a verified owned package."""
    name = row.get("name")
    if not isinstance(name, str) or not name:
        raise _fail("Cannot identify failed pyLoad source safely")
    try:
        name = effective_settings({}, {"filename": name})["filename"]
    except ValueError:
        raise _fail("Cannot identify failed pyLoad source safely") from None
    root_fd = folder_fd = None
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        root_fd = os.open(shared_root, flags)
        try:
            folder_fd = os.open(label, flags, dir_fd=root_fd)
        except FileNotFoundError:
            return None
        entries = os.listdir(folder_fd)
        if entries not in ([], [name]):
            raise _fail("Unexpected files remain in failed pyLoad package")
        file_id = None
        if entries:
            info = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise _fail("Failed pyLoad source is not an owned regular file")
            file_id = _file_identity(info)
        return name, (_directory_identity(os.fstat(root_fd)),
                      _directory_identity(os.fstat(folder_fd)), file_id)
    except OSError:
        raise _fail("Failed pyLoad source identity could not be verified") from None
    finally:
        for fd in (folder_fd, root_fd):
            if fd is not None:
                os.close(fd)


def _remove_completed_source(shared_root, label, name, identity):
    """After verified package deletion, remove ONLY the identified source.

    A substituted directory/file or extra entry is not ours to delete.
    No recursive traversal and no cleanup on unconfirmed package deletion.
    """
    root_id, folder_id, file_id = identity
    root_fd = folder_fd = None
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        root_fd = os.open(shared_root, flags)
        if _directory_identity(os.fstat(root_fd)) != root_id:
            raise _fail("pyLoad storage changed before source cleanup")
        try:
            folder_fd = os.open(label, flags, dir_fd=root_fd)
        except FileNotFoundError:
            # The daemon may already have removed the owned folder.
            return
        if _directory_identity(os.fstat(folder_fd)) != folder_id:
            raise _fail("pyLoad owned folder changed before source cleanup")
        entries = os.listdir(folder_fd)
        if entries not in ([], [name]):
            raise _fail("Unexpected files remain in pyLoad owned folder")
        if entries:
            current = os.stat(name, dir_fd=folder_fd, follow_symlinks=False)
            if not stat.S_ISREG(current.st_mode) or _file_identity(current) != file_id:
                raise _fail("pyLoad source changed before cleanup")
            os.unlink(name, dir_fd=folder_fd)
        current_folder = os.stat(label, dir_fd=root_fd, follow_symlinks=False)
        if not stat.S_ISDIR(current_folder.st_mode) or _directory_identity(current_folder) != folder_id:
            raise _fail("pyLoad owned folder changed during cleanup")
        os.rmdir(label, dir_fd=root_fd)
    except OSError:
        raise _fail("pyLoad source cleanup could not be verified") from None
    finally:
        for fd in (folder_fd, root_fd):
            if fd is not None:
                os.close(fd)


async def run_pyload_candidate(*, url: str, api_url: str, api_key: str, shared_root: Path,
                               workdir: Path, on_progress, on_log, is_cancelled,
                               poll_interval=2.0, transport=None, on_owned_package=None,
                               on_manual_wait=None) -> list[Path]:
    """One owned package and cleanup; optional read-only manual wait observation.

    Only used by disposable candidate validation. A deployment egress policy,
    owner provisioning and admission are separate promotion requirements.
    """
    base = _endpoint(api_url)
    source = validate_target_url(url, "generic")
    if urlsplit(source).scheme not in {"http", "https"}:
        raise ValueError("pyLoad candidate requires HTTP(S)")
    if not isinstance(api_key, str) or not api_key.startswith("pl_") or len(api_key) < 8:
        raise ValueError("pyLoad requires an owner-provisioned API key")
    if shared_root.is_symlink() or not shared_root.is_dir():
        raise ValueError("pyLoad requires a real dedicated shared directory")
    workdir.mkdir(parents=True, exist_ok=True)
    if workdir.is_symlink() or any(workdir.iterdir()):
        raise ValueError("pyLoad candidate requires a fresh workspace")
    if workdir.resolve().is_relative_to(shared_root.resolve()) or shared_root.resolve().is_relative_to(workdir.resolve()):
        raise ValueError("pyLoad workspace and service storage must be separate")
    label = "core-" + uuid4().hex
    identifier = None
    fid = None
    output = None
    owned = False
    bound = False
    complete = False
    was_waiting = False
    async with httpx.AsyncClient(headers={"X-API-Key": api_key}, trust_env=False,
                                 follow_redirects=False, timeout=15, transport=transport) as client:
        api = _Api(client, base)
        try:
            if await is_cancelled():
                raise asyncio.CancelledError
            # Verify isolated ownership and exact input before allowing any
            # queued download. Never retry this non-idempotent POST blindly.
            identifier = await api.call("POST", "add_package", json={"name": label, "links": [source], "dest": 0})
            if type(identifier) is not int or identifier <= 0:
                raise _fail("pyLoad did not return a package identifier")
            package = await api.package(identifier, label)
            owned = True
            row = _link(package, identifier)
            if package.get("dest") != 0 or row.get("url") != source:
                raise _fail("pyLoad collector did not preserve the requested input")
            fid = row["fid"]
            if on_owned_package is not None:
                bound = True
                await on_owned_package((identifier, fid, label))
            if await is_cancelled():
                raise asyncio.CancelledError
            # The pinned upstream will discard a fast manual task if it
            # sees no attached client. Confirm presence before queue admission.
            if on_manual_wait is not None:
                await attach_manual_client(api_url=api_url, api_key=api_key,
                                           identity=(identifier, fid, label), transport=transport)
            if await is_cancelled():
                raise asyncio.CancelledError
            await api.call("POST", "push_to_queue", json={"package_id": identifier})
            await on_log("pyLoad owned package queued")
            while True:
                if await is_cancelled():
                    raise asyncio.CancelledError
                package = await api.package(identifier, label)
                if package.get("dest") != 1:
                    raise _fail("pyLoad package left the download queue")
                row = _link(package, identifier, fid)
                status = row["status"]
                if status == 0:
                    if bound:
                        await on_owned_package(None)
                        bound = False
                    output, identity = await _handoff(shared_root, label, row, workdir, is_cancelled)
                    break
                deadline = None
                if on_manual_wait is not None and (status in PENDING or was_waiting):
                    deadline = await on_manual_wait(was_waiting)
                if status in REJECTED:
                    raise _fail("pyLoad transfer did not complete", REJECTED[status])
                if status not in PENDING:
                    raise _fail("Unknown pyLoad transfer status")
                was_waiting = deadline is not None
                progress = {"state": "captcha-waiting" if was_waiting else "downloading",
                            "percent": None, "downloaded_bytes": None,
                            "total_bytes": row.get("size") if type(row.get("size")) is int and row["size"] > 0 else None}
                if was_waiting:
                    progress["verification_expires_at"] = deadline
                await on_progress(progress)
                await asyncio.sleep(poll_interval)
            await api.delete_owned(identifier, label)
            owned = False
            _remove_completed_source(shared_root, label, output.name, identity)
            if await is_cancelled():
                raise asyncio.CancelledError
            await on_log("pyLoad output handoff and package cleanup verified")
            complete = True
            return [output]
        finally:
            try:
                if bound:
                    # Even a failed registration may have acquired a binding.
                    await on_owned_package(None)
            finally:
                if owned:
                    snapshot = None
                    if fid is not None:
                        try:
                            package = await asyncio.wait_for(api.package(identifier, label), timeout=10)
                            snapshot = _snapshot_failed_source(shared_root, label, _link(package, identifier, fid))
                        except (Exception, asyncio.CancelledError):
                            await on_log("pyLoad failed-source identity could not be verified; retained residual files")
                    try:
                        # No unbounded shield or persistent orphaned task.
                        await asyncio.wait_for(api.delete_owned(identifier, label), timeout=20)
                        if snapshot is not None:
                            name, identity = snapshot
                            _remove_completed_source(shared_root, label, name, identity)
                    except (Exception, asyncio.CancelledError):
                        await on_log("pyLoad owned-package cleanup could not be verified")
                elif identifier is not None and not complete and output is None:
                    await on_log("pyLoad package ownership or cleanup was not confirmed")
                if output is not None and not complete:
                    output.unlink(missing_ok=True)
