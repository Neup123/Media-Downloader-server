"""Synthetic manual-answer fixture. Never install into a real pyLoad profile."""
import base64
import os
from pathlib import Path
import socket
from urllib.parse import urlsplit

from pyload.plugins.downloaders.DefaultPlugin import DefaultPlugin

FIXTURE_IMAGE_BASE64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aA3sAAAAASUVORK5CYII="
FIXTURE_EXPECTED_ANSWER = "fixture-manual-answer"


class FixtureManualDownload(DefaultPlugin):
    __name__ = "FixtureManualDownload"
    __type__ = "downloader"
    __version__ = "0.01"
    __status__ = "testing"
    __pattern__ = r"^http://192\.0\.0\.9:[0-9]+/fixture\.bin$"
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
        assert target.scheme == "http" and target.hostname == "192.0.0.9" and target.path == "/fixture.bin"
        assert not (target.query or target.fragment or target.username or target.password)
        # Immediate challenge: do not wait for the worker's first queue poll.
        # The real trusted gateway must already have attached in the collector.
        assert self.pyload.is_client_connected(), "Manual client was not attached before queueing"
        image = base64.b64decode(FIXTURE_IMAGE_BASE64)
        answer = self.captcha.decrypt_image(image, "png", "textual", False, 60)
        if answer != FIXTURE_EXPECTED_ANSWER:
            self.fail("Synthetic fixture answer did not match")
        super().process(pyfile)
