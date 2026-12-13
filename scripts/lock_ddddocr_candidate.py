"""Produce a candidate-only hash lock from downloaded binary wheels."""
import email
import hashlib
from pathlib import Path
import re
import sys
import zipfile

ROOT_VERSION = "1.6.1"
ROOT_SHA256 = "c7c70f4ae2d0335440ae8b272eea48c9f6888ecef46785fe2311f0c97a133935"


def lock(folder):
    records = {}
    for wheel in sorted(folder.glob("*.whl")):
        with zipfile.ZipFile(wheel) as archive:
            members = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
            if len(members) != 1:
                raise ValueError("Unexpected wheel metadata")
            metadata = email.message_from_bytes(archive.read(members[0]))
        name = re.sub(r"[-_.]+", "-", metadata["Name"]).lower()
        version = metadata["Version"]
        if not re.fullmatch(r"[a-z0-9-]+", name) or not re.fullmatch(r"[a-zA-Z0-9.+!_-]+", version):
            raise ValueError("Invalid wheel metadata")
        with wheel.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if name in records:
            raise ValueError("Ambiguous wheel resolution")
        records[name] = (version, digest)
    if records.get("ddddocr") != (ROOT_VERSION, ROOT_SHA256):
        raise ValueError("Pinned upstream OCR wheel does not match reviewed PyPI hash")
    return "\n".join(f"{name}=={version} --hash=sha256:{digest}"
                     for name, (version, digest) in sorted(records.items())) + "\n"


if __name__ == "__main__":
    print(lock(Path(sys.argv[1])), end="")
