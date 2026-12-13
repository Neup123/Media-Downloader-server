"""Offline tests of the operator-only acceptance harness; no real accounts."""
import asyncio
import hashlib

import pytest

from app.adapters.telegram_candidate import TelegramIdentity
from app.telegram_identity import select_identity, store_identity
from app.telegram_login_candidate import LoginPhase
from scripts.telegram_owner_live_smoke import OWNER, exercise, revoke

DATA = b"synthetic owner test document"
IDENTITY = TelegramIdentity(1, "0" * 32, "1fixture")
URL = "https://t.me/fixture_channel/123"


@pytest.mark.parametrize("case", ["success", "wrong_hash", "download_failure", "logout_failure"])
def test_acceptance_reports_only_outcome_and_revokes(tmp_path, case):
    values = iter([URL, "0" * 64 if case == "wrong_hash" else hashlib.sha256(DATA).hexdigest(),
                   "1", "0" * 32, "+10000000000", "00000", "fixture-password"])
    reports = []
    revoked = []
    factories = []

    class Coordinator:
        def __init__(self, sessions, key):
            self.sessions, self.key = sessions, key
            factories.append(self)

        async def start(self, owner, api_id, api_hash, phone):
            assert owner == OWNER
            return LoginPhase.CODE

        async def complete(self, owner, **credentials):
            if "code" in credentials:
                return LoginPhase.PASSWORD
            with self.sessions() as session:
                store_identity(session, owner, IDENTITY, self.key)
                session.commit()
            return LoginPhase.CONNECTED

        async def close(self):
            pass

    async def download(**kwargs):
        assert kwargs["url"] == URL and kwargs["identity"] == IDENTITY
        if case == "download_failure":
            raise RuntimeError("private diagnostic " + URL)
        work = kwargs["workdir"]
        work.mkdir()
        output = work / "test.bin"
        output.write_bytes(DATA)
        await kwargs["on_progress"]({"downloaded_bytes": len(DATA), "total_bytes": len(DATA)})
        return [output]

    async def logout(identity):
        assert identity == IDENTITY
        revoked.append(identity)
        return case != "logout_failure"

    result = asyncio.run(exercise(
        tmp_path, prompt=lambda _: next(values), coordinator_factory=Coordinator,
        download=download, revoke_session=logout, report=reports.append,
    ))
    assert result is (case == "success")
    assert revoked == [IDENTITY]
    assert "TELEGRAM_LOGIN_AND_ENCRYPTED_SCOPE=PASS" in reports
    assert "TELEGRAM_AUTHORIZED_DOCUMENT_SHA256=PASS" in reports if case in {"success", "logout_failure"} else "TELEGRAM_OWNER_SMOKE_FAILED_STAGE=download" in reports
    assert reports[-1] == "TELEGRAM_TEMP_SESSION_REMOTE_LOGOUT=" + ("UNCONFIRMED" if case == "logout_failure" else "PASS")
    assert all(URL not in line and "fixture" not in line and "private diagnostic" not in line for line in reports)
    with factories[0].sessions() as session:
        assert select_identity(session, OWNER, factories[0].key) is None


def test_remote_logout_failure_is_not_reported_as_pass():
    class Client:
        async def connect(self): pass
        async def is_user_authorized(self): return True
        async def log_out(self): return False
        async def disconnect(self): pass

    assert asyncio.run(revoke(IDENTITY, factory=lambda _: Client())) is False
