"""Start the pinned pyLoad candidate only in a local disposable namespace."""
from __future__ import annotations

import argparse
import os
import socket
from importlib.metadata import version
from pathlib import Path

from pyload.core import Core
from pyload.plugins.base.captcha import BaseCaptcha
from pyload_captcha_owner_hook import CandidateBindings
from pyload_candidate_manual_api import register_manual_api


def main():
    parser = argparse.ArgumentParser()
    for name in ("userdir", "tempdir", "storagedir"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--pidfile", default="")
    args = parser.parse_args()
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    if (args.pidfile or version("pyload-ng") != "0.5.0b3.dev102"
            or os.geteuid() != 10001
            or {name for _, name in socket.if_nameindex()} != {"lo"}
            or any(int(status[name].strip(), 16) != 0 for name in ("CapEff", "CapPrm"))
            or any(line.split()[1] == "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:])):
        raise RuntimeError("Disposable pyLoad candidate isolation required")
    # Refuse to create an unprepared profile (upstream initial credentials).
    if not (Path(args.userdir) / "data").is_dir():
        raise RuntimeError("Prepared private candidate profile required")
    core = Core(args.userdir, args.tempdir, args.storagedir, debug=False)
    bindings = CandidateBindings(core.captcha_manager)
    with bindings.installed(BaseCaptcha):
        register_manual_api(core, bindings)
        core.start()


if __name__ == "__main__":
    main()
