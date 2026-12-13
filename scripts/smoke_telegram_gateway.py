"""Test the actual candidate container's guarded HTTP API without external network."""
from dataclasses import replace
from pathlib import Path
import tempfile

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.telegram_gateway import PREFIX, candidate_runtime_ready


def main():
    # The smoke must run only with loopback and no default route.
    import socket
    assert {name for _, name in socket.if_nameindex()} == {"lo"}
    assert not any(line.split()[1] == "00000000"
                   for line in Path("/proc/net/route").read_text().splitlines()[1:])
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        settings = Settings(
            database_url=f"sqlite:///{root / 'db.sqlite'}",
            api_token="synthetic-local-test-token",
            data_dir=root / "data", output_dir=root / "output",
            max_concurrent_downloads=1, aria2_rpc_port=16891,
            encryption_key=Fernet.generate_key().decode("ascii"),
            allow_private_targets=False, telegram_guarded_runtime=True,
        )
        assert candidate_runtime_ready(settings)
        assert not candidate_runtime_ready(replace(settings, allow_private_targets=True))
        assert not candidate_runtime_ready(replace(settings, encryption_key=None))
        headers = {"X-API-Key": settings.api_token}
        with TestClient(create_app(replace(settings, telegram_guarded_runtime=False),
                                  start_worker=False)) as client:
            assert client.post(PREFIX + "/status", headers=headers,
                               json={"owner_id": None}).status_code == 404
        with TestClient(create_app(settings, start_worker=False)) as client:
            assert client.post(PREFIX + "/status", json={"owner_id": None}).status_code == 401
            for scope in (None, "alice"):
                result = client.post(PREFIX + "/status", headers=headers, json={"owner_id": scope})
                assert result.status_code == 200 and result.json() == {"configured": False, "pending": None}
                assert result.headers["cache-control"] == "no-store"
                assert client.post(PREFIX + "/disconnect", headers=headers,
                                   json={"owner_id": scope}).json() == {"removed": False, "remote_revoked": None}
            invalid = client.post(PREFIX + "/start", headers=headers,
                                  json={"owner_id": "alice", "api_hash": "synthetic-secret-marker"})
            assert invalid.status_code == 422 and "synthetic-secret-marker" not in invalid.text
    print("ACTUAL_GUARDED_TELEGRAM_CANDIDATE_CONNECTION_API=PASS")


if __name__ == "__main__":
    main()
