"""Pin the separately licensed cobalt internal tunnel to one IPv4 loopback port.

Apply to the verified upstream source before building. Fail closed if its exact
source shape changes. Keep this patch alongside the corresponding source.
"""
import sys
from pathlib import Path


def patch(root: Path) -> None:
    path = root / "api/src/core/itunnel.js"
    source = path.read_text(encoding="utf-8")
    old = "        port: 0,\n        host: '127.0.0.1',"
    new = "        port: 9001,\n        host: '127.0.0.1',"
    if source.count(old) != 1:
        raise ValueError("Unexpected cobalt tunnel listener source")
    path.write_text(source.replace(old, new), encoding="utf-8")


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
