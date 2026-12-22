"""Set release metadata before building and testing an automatic pin candidate."""

import json
import re
import sys
from pathlib import Path


VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def version_tuple(text):
    return tuple(map(int, text.split(".")))


def stage_patch_release(root, published_tags):
    version_path = root / "VERSION"
    current = version_path.read_text(encoding="utf-8").strip()
    if VERSION.fullmatch(current) is None:
        raise ValueError("VERSION is not a stable version")
    published = (version_tuple(tag[1:]) for tag in published_tags
                 if tag.startswith("v") and VERSION.fullmatch(tag[1:]))
    major, minor, patch = max(version_tuple(current), max(published, default=(0, 0, 0)))
    next_version = f"{major}.{minor}.{patch + 1}"

    spec_path = root / "openapi.yaml"
    spec = spec_path.read_text(encoding="utf-8")
    header = re.search(r"(?m)(^info:\n(?:^  [^\n]*\n)*?^  version: )([^\n]+)$", spec)
    if header is None or header.group(2) != current:
        raise ValueError("OpenAPI version does not match VERSION")
    spec = spec[:header.start(2)] + next_version + spec[header.end(2):]

    web_path = root / "web/package.json"
    lock_path = root / "web/package-lock.json"
    web_text = web_path.read_text(encoding="utf-8")
    web = json.loads(web_text)
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if any(item.get("version") != current for item in (web, lock, lock["packages"][""])):
        raise ValueError("Web manifest or lock version does not match VERSION")
    for item in (web, lock, lock["packages"][""]):
        item["version"] = next_version
    version_prefix = '  "version": '
    web_text = web_text.replace(version_prefix + json.dumps(current) + ",\n",
                                version_prefix + json.dumps(next_version) + ",\n", 1)
    if json.loads(web_text) != web:
        raise ValueError("Could not update the web package version")

    updates = {
        version_path: next_version + "\n",
        spec_path: spec,
        web_path: web_text,
        lock_path: json.dumps(lock, ensure_ascii=False, indent=2) + "\n",
    }
    for path, content in updates.items():
        path.write_text(content, encoding="utf-8")
    return next_version


if __name__ == "__main__":
    print(stage_patch_release(Path.cwd(), sys.stdin.read().splitlines()))
