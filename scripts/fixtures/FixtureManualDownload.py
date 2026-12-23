"""Synthetic manual-answer fixture. Never install into a real pyLoad profile."""
import base64
import os
from pathlib import Path
import socket
from urllib.parse import urlsplit

from pyload.plugins.downloaders.DefaultPlugin import DefaultPlugin


class FixtureManualDownload(DefaultPlugin):
    __name__ = "FixtureManualDownload"
    __type__ = "downloader"
    __version__ = "0.01"
    __status__ = "testing"
    __pattern__ = r"^http://192\.0\.0\.9:[0-9]+/fixture(?:-interactive)?\.bin$"
    __config__ = [("enabled", "bool", "Activated", True)]
    __description__ = "Disposable local manual answer test fixture"

    def process(self, pyfile):
        # Only a newly generated network-none fixture profile receives this
        # plugin. The fixture cannot issue a request to an external site.
        target = urlsplit(pyfile.url)
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
        assert os.geteuid() == 10001
        assert {name for _, name in socket.if_nameindex()} == {"lo"}
        assert all(int(status[name].strip(), 16) == 0 for name in ("CapEff", "CapPrm", "CapBnd"))
        assert all(line.split()[1] != "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:])
        assert target.scheme == "http" and target.hostname == "192.0.0.9"
        assert target.path in ("/fixture.bin", "/fixture-interactive.bin")
        assert not (target.query or target.fragment or target.username or target.password)
        # Immediate challenge: do not wait for the worker's first queue poll.
        # The real trusted gateway must already have attached in the collector.
        assert self.pyload.is_client_connected(), "Manual client was not attached before queueing"
        if target.path == "/fixture-interactive.bin":
            answer = self.captcha.decrypt_interactive({"core_owned_choice_v1": {
                "prompt": "Choose the second fixture label.",
                "choices": ["First label", "Second label"],
            }}, 60)
            expected = "2"
        else:
            image = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aA3sAAAAASUVORK5CYII=")
            answer = self.captcha.decrypt_image(image, "png", "textual", False, 60)
            expected = "fixture-manual-answer"
        if answer != expected:
            self.fail("Synthetic fixture answer did not match")
        super().process(pyfile)
