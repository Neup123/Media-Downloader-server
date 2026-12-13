"""Exercise the actual pinned Telethon client offline; no account or traffic."""
from __future__ import annotations

import asyncio
from pathlib import Path
from importlib.metadata import version

from telethon import TelegramClient
from telethon.crypto import AuthKey
from telethon.sessions import StringSession

from app.adapters.telegram_candidate import TelegramIdentity, _make_client


def fixture_session(address: str, port: int = 443, dc: int = 2) -> str:
    session = StringSession()
    session.set_dc(dc, address, port)
    # Synthetic deterministic bytes: never an actual account key.
    session.auth_key = AuthKey(data=bytes(range(256)))
    return session.save()


async def main():
    assert version("telethon") == "1.45.0"
    # /sys/class/net may reflect the inherited sysfs mount rather than the
    # new network namespace. /proc/net/dev is resolved for this process.
    interfaces = {
        line.split(":", 1)[0].strip()
        for line in Path("/proc/net/dev").read_text().splitlines()[2:]
        if ":" in line
    }
    assert interfaces == {"lo"}, "Network isolation required"
    assert not any(
        row.split()[1] == "00000000"
        for row in Path("/proc/net/route").read_text().splitlines()[1:]
        if row.split()
    ), "Unexpected default route"
    fixture = TelegramIdentity(1, "0" * 32, fixture_session("149.154.167.51"))
    fixture.validate()
    client = _make_client(fixture)
    try:
        assert isinstance(client, TelegramClient)
        assert not client.is_connected()
        assert client.session.save() == fixture.session_string
        assert client.session.port == 443
        assert client.flood_sleep_threshold == 0
    finally:
        await client.disconnect()
    for addr, port, dc in (("127.0.0.1", 443, 2), ("10.0.0.1", 443, 2),
                           ("149.154.167.51", 80, 2), ("149.154.167.51", 443, 6)):
        rejected = TelegramIdentity(1, "0" * 32, fixture_session(addr, port, dc))
        try:
            _make_client(rejected)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid session endpoint accepted")
    print("Pinned Telethon StringSession roundtrip, offline constructor and endpoint rejection PASS")


if __name__ == "__main__":
    asyncio.run(main())
