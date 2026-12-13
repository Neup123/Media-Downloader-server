"""Fetch the reviewed pyLoad wheel and source from PyPI, verifying both hashes.

This is a candidate-only prerequisite, not a production installer. The selected
upstream version is a prerelease; do not silently promote it.
"""
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

VERSION = "0.5.0b3.dev102"
ARTIFACTS = {
    f"pyload_ng-{VERSION}-py3-none-any.whl": "623d123ad953553449efbe6a16acb18b023f5de827672c9e6d51fd7b4109814a",
    f"pyload_ng-{VERSION}.tar.gz": "023cc58c31bf1a69db36c3777aafe04c340b5e554968b51ea82a829dfd481055",
}
LIMIT = 16 * 1024 * 1024


def fetch(destination: Path):
    destination.mkdir(parents=True, exist_ok=True)
    metadata = Request(f"https://pypi.org/pypi/pyload-ng/{VERSION}/json",
                       headers={"User-Agent": "downloader-candidate-verification/1"})
    with urlopen(metadata, timeout=30) as reply:
        raw = reply.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("PyPI metadata exceeds bound")
    rows = json.loads(raw)["urls"]
    for filename, digest in ARTIFACTS.items():
        matches = [row for row in rows if row["filename"] == filename]
        if len(matches) != 1 or matches[0]["digests"]["sha256"] != digest or matches[0]["yanked"]:
            raise ValueError("Reviewed pyLoad artifact identity changed")
        address = urlsplit(matches[0]["url"])
        if address.scheme != "https" or address.hostname != "files.pythonhosted.org":
            raise ValueError("Unexpected pyLoad artifact host")
        with urlopen(matches[0]["url"], timeout=60) as reply:
            if urlsplit(reply.geturl()).hostname != "files.pythonhosted.org":
                raise ValueError("Unexpected redirected artifact host")
            data = reply.read(LIMIT + 1)
        if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("pyLoad artifact hash mismatch")
        (destination / filename).write_bytes(data)
        print(f"Verified {filename}", flush=True)


if __name__ == "__main__":
    fetch(Path(sys.argv[1]))
