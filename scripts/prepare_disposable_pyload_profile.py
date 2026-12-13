"""Test fixture only: create a NEW isolated pyLoad profile without a listener.

Run this under the separately installed upstream pyLoad interpreter. Refuse
existing profiles. Generate disposable credentials locally; never print them.
"""
import os
import secrets
import sys
from pathlib import Path

from pyload.core import Core
from pyload.core.config.parser import ConfigParser


def main():
    profile, temp, downloads, key_file = map(Path, sys.argv[1:])
    if profile.exists() or key_file.exists():
        raise RuntimeError("Only a new disposable pyLoad profile is accepted")
    profile.mkdir(mode=0o700, parents=True)
    temp.mkdir(mode=0o700)
    downloads.mkdir(mode=0o700)
    config = ConfigParser(str(profile))
    for section, option, value in (
        ("webui", "host", "127.0.0.1"), ("webui", "port", 8000),
        ("webui", "enabled", True), ("webui", "autologin", False),
        ("webui", "develop", False), ("webui", "use_ssl", False),
        ("webui", "trusted_proxies", 0), ("general", "debug_mode", False),
        ("reconnect", "enabled", False), ("proxy", "enabled", False),
        ("general", "folder_per_package", True),
        ("download", "chunks", 1),
        ("log", "filelog", False),
    ):
        config.set(section, option, value)
    core = Core(str(profile), str(temp), str(downloads), debug=False, dry=True)
    try:
        # The upstream constructor initializes its DB before start() opens a
        # listener. Replace the disposable default credential at that point.
        password = secrets.token_urlsafe(48)
        assert core.db.change_password(core.DEFAULT_USERNAME, core.DEFAULT_PASSWORD, password)
        assert not core.api.check_auth(core.DEFAULT_USERNAME, core.DEFAULT_PASSWORD)
        created = core.api.generate_apikey(core.DEFAULT_USERNAME, password, "disposable smoke")
        assert created["success"]
        key = created["data"]["key"]
        assert key.startswith("pl_")
        for plugin in ("ClickNLoad", "UpdateManager"):
            if plugin in core.config.plugin:
                core.config.set_plugin(plugin, "enabled", False)
                assert core.config.get_plugin(plugin, "enabled") is False
        fd = os.open(key_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(key)
    finally:
        core.db.shutdown()
        core.db.join(timeout=10)
        assert not core.db.is_alive()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Do not export arbitrary upstream log lines or exception messages.
        print('PYLOAD_PROFILE_PREPARE_FAILED=' + type(exc).__name__, file=sys.stderr, flush=True)
        raise SystemExit(1) from None
