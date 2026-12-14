"""Review-only discovery of new-engine/component releases; never change pins.

The existing pinned engine workflow remains the only candidate promotion path.
Missing integration pins are reported, not interpreted as installed engines.
Binary/service installers must expose their actual immutable version via the
named Dockerfile ARG (not an independent watch-only version).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen

from packaging.version import InvalidVersion, Version
from scripts.engine_updates import PIN, select_stable_release

SOURCES = {
    "pyLoad": ("pypi", "pyload-ng", "pyload/pyload"),
    "Streamlink": ("pypi", "streamlink", "streamlink/streamlink"),
    "N_m3u8DL-RE": ("github", "N_M3U8DL_RE_VERSION", "nilaoda/N_m3u8DL-RE"),
    "cobalt": ("github", "COBALT_VERSION", "imputnet/cobalt"),
    "BBDown": ("github", "BBDOWN_VERSION", "nilaoda/BBDown"),
    "musicdl": ("pypi", "musicdl", "CharlesPikachu/musicdl"),
    "ddddocr": ("pypi", "ddddocr", "sml2h3/ddddocr"),
    "Telegram": ("pypi", "telethon", "LonamiWebs/Telethon"),
}
VERSION_TEXT = re.compile(r"[vV]?[0-9][0-9A-Za-z.+-]{0,79}\Z")
# Some older GitHub projects published bare prerelease tags such as ``rc3``
# without setting GitHub's prerelease flag.  These are unambiguously not stable
# versions, but they must not make the entire stable-release watch fail.  Keep
# this exception deliberately narrow; every other unrecognised tag still fails
# closed so a changed upstream version scheme cannot be silently ignored.
BARE_PRERELEASE_TAG = re.compile(r"(?:alpha|beta|rc)[0-9]+\Z", re.I)
SHA256 = re.compile(r"[a-fA-F0-9]{64}\Z")
GITHUB_PAGE_SIZE = 100
GITHUB_MAX_PAGES = 20


def integration_pin(requirements: str, dockerfile: str, source: tuple[str, str, str]) -> str | None:
    kind, name, _ = source
    if kind == "pypi":
        pins = [m.group(2) for line in requirements.splitlines()
                if (m := PIN.fullmatch(line.strip())) and m.group(1).lower().replace("_", "-") == name]
    else:
        pins = re.findall(r"^ARG " + re.escape(name) + r"=([^\s#]+)[ \t]*$", dockerfile, re.M)
    if len(pins) > 1:
        raise ValueError("Duplicate integration pin")
    if not pins:
        return None
    if not VERSION_TEXT.fullmatch(pins[0]):
        raise ValueError("Invalid integration version")
    Version(pins[0])
    return pins[0]


def fetch_json(url: str) -> dict | list:
    request = Request(url, headers={"Accept": "application/json",
                                   "User-Agent": "downloader-server-release-review/1"})
    with urlopen(request, timeout=20) as response:
        raw = response.read(8_000_001)
    if len(raw) > 8_000_000:
        raise ValueError("Release metadata exceeds bound")
    data = json.loads(raw)
    if not isinstance(data, (dict, list)):
        raise ValueError("Expected release object or collection")
    return data


def select_github_stable_release(source_url: str, reader=fetch_json) -> str | None:
    """Select the highest stable version from a bounded, complete release listing.

    GitHub's prerelease flag alone is insufficient: some upstreams publish
    beta-tagged releases with prerelease=false. A successful empty or
    prerelease-only listing is distinct from a malformed/incomplete listing.
    """
    selected: tuple[Version, str] | None = None
    for page in range(1, GITHUB_MAX_PAGES + 1):
        rows = reader(f"{source_url}?per_page={GITHUB_PAGE_SIZE}&page={page}")
        if not isinstance(rows, list) or len(rows) > GITHUB_PAGE_SIZE:
            raise ValueError("Invalid GitHub release page")
        for row in rows:
            if (not isinstance(row, dict) or type(row.get("draft")) is not bool
                    or type(row.get("prerelease")) is not bool):
                raise ValueError("Invalid GitHub release entry")
            if row["draft"] or row["prerelease"]:
                continue
            tag = row.get("tag_name")
            if isinstance(tag, str) and BARE_PRERELEASE_TAG.fullmatch(tag):
                continue
            if not isinstance(tag, str) or not VERSION_TEXT.fullmatch(tag):
                raise ValueError("Unrecognized release tag")
            version = Version(tag)
            if version.is_prerelease or version.is_devrelease:
                continue
            if selected is None or version > selected[0]:
                selected = (version, tag)
        if len(rows) < GITHUB_PAGE_SIZE:
            return selected[1] if selected is not None else None
    raise ValueError("GitHub release listing exceeds page bound")


def check_engine(engine: str, requirements: str, dockerfile: str, reader=fetch_json,
                 *, candidate_pin: str | None = None) -> dict:
    kind, name, repo = SOURCES[engine]
    source_url = (f"https://pypi.org/pypi/{name}/json" if kind == "pypi"
                  else f"https://api.github.com/repos/{repo}/releases")
    current = integration_pin(requirements, dockerfile, SOURCES[engine])
    scope = "production" if current is not None else "not_integrated"
    if candidate_pin is not None:
        if not VERSION_TEXT.fullmatch(candidate_pin):
            raise ValueError("Invalid reviewed candidate version")
        Version(candidate_pin)
        # Production requirements take precedence over a separately retained
        # prerelease. A declared optional Docker target is itself a candidate.
        if current is None or (engine == "cobalt" and current == candidate_pin):
            current = candidate_pin
            scope = "candidate_only"
    result = {"engine": engine, "source": source_url, "upstream": f"https://github.com/{repo}",
              "current": current, "integration_scope": scope,
              "candidate": None, "review_required": False}
    if current is None:
        return {**result, "outcome": "not_integrated"}
    if kind == "pypi":
        data = reader(source_url)
        if not isinstance(data, dict):
            raise ValueError("Expected PyPI release object")
        try:
            latest, digest = select_stable_release(data)
        except ValueError as exc:
            if str(exc) != "No stable, non-yanked release with a verified artifact digest":
                raise
            return {**result, "outcome": "no_eligible_stable_artifact"}
        if not SHA256.fullmatch(digest):
            raise ValueError("Missing valid distribution artifact digest")
        result["artifact_sha256"] = digest
    else:
        latest = select_github_stable_release(source_url, reader)
        if latest is None:
            return {**result, "outcome": "no_eligible_stable_release"}
    if not isinstance(latest, str) or not VERSION_TEXT.fullmatch(latest):
        raise ValueError("Unrecognized release tag")
    candidate = Version(latest)
    if candidate.is_prerelease or candidate.is_devrelease:
        raise ValueError("Candidate is not stable")
    update = candidate > Version(current)
    return {**result, "candidate": latest, "review_required": update,
            "outcome": "new_stable_release" if update else "no_new_stable_release"}


def plan(requirements: str, dockerfile: str, reader=fetch_json, *, candidate_pins=None) -> list[dict]:
    results = []
    for engine in SOURCES:
        try:
            results.append(check_engine(engine, requirements, dockerfile, reader,
                                        candidate_pin=(candidate_pins or {}).get(engine)))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            # Do not expose raw upstream response or treat failed discovery as up-to-date.
            results.append({"engine": engine, "outcome": "discovery_failed",
                            "review_required": False})
    return results


def issue_title(row: dict) -> str:
    if row.get("engine") not in SOURCES or not VERSION_TEXT.fullmatch(row.get("candidate") or ""):
        raise ValueError("Invalid review record")
    # Candidate only, independent of the old pin or whether a prior issue is closed.
    return f"engine-update-blocked: {row['engine']} {row['candidate']}"


def record_reviews(rows: list[dict], run_url: str, gh=subprocess.check_output) -> None:
    pending = [row for row in rows if row.get("review_required") is True]
    if not pending:
        return
    # Use the issue collection, not eventually indexed search or a fixed
    # result cap. Include closed/unlabelled issues; exclude pull requests.
    pages = json.loads(gh(["gh", "api", "--paginate", "--slurp",
                           "repos/{owner}/{repo}/issues?state=all&per_page=100"], text=True))
    if not isinstance(pages, list) or not pages or any(not isinstance(p, list) for p in pages):
        raise ValueError("Invalid review ledger response")
    recorded: set[tuple[str, Version]] = set()
    prefix = "engine-update-blocked: "
    for page in pages:
        for item in page:
            if not isinstance(item, dict) or not isinstance(item.get("title"), str):
                raise ValueError("Invalid review ledger entry")
            if "pull_request" in item or not item["title"].startswith(prefix):
                continue
            engine, sep, version = item["title"][len(prefix):].partition(" ")
            if not sep or engine not in SOURCES or not VERSION_TEXT.fullmatch(version):
                continue
            try:
                recorded.add((engine, Version(version)))
            except InvalidVersion:
                continue
    for row in pending:
        title = issue_title(row)
        key = (row["engine"], Version(row["candidate"]))
        if key in recorded:
            continue
        body = ("Refs #153. Stable upstream version discovered; not an approved update.\n\n"
                f"Current pin: {row['current']}\nCandidate: {row['candidate']}\n"
                f"Integration scope: {row.get('integration_scope', 'production')}\n"
                f"Official upstream: {row['upstream']}\nMetadata: {row['source']}\nRun: {run_url}\n\n"
                "Review license/activation and CLI/API compatibility before preparing a candidate PR. "
                "Require engine-specific legal download and WebDAV integrity acceptance, then the existing "
                "candidate gate. Never merge or release merely because a version was discovered.")
        gh(["gh", "issue", "create", "--title", title, "--label", "engine-update-blocked",
            "--body", body], text=True)
        recorded.add(key)


def candidate_install_pins(root: Path, dockerfile: str) -> dict[str, str]:
    """Read the actual build's reviewed pins, not a second version inventory."""
    result = {}
    candidate = root / "Dockerfile.pyload-candidate"
    if candidate.is_file():
        source = candidate.read_text(encoding="utf-8")
        if "COPY scripts/fetch_pyload_candidate.py /tmp/fetch_pyload_candidate.py" not in source:
            raise ValueError("pyLoad candidate installer changed; review its watch source")
        # This is the exact hash-verified wheel/source install pin.
        from scripts.fetch_pyload_candidate import VERSION
        result["pyLoad"] = VERSION
    ocr_candidate = root / "Dockerfile.ddddocr-candidate"
    if ocr_candidate.is_file():
        source = ocr_candidate.read_text(encoding="utf-8")
        from scripts.lock_ddddocr_candidate import ROOT_VERSION
        pins = re.findall(r"\bddddocr==([^\s\\]+)", source)
        if (pins != [ROOT_VERSION]
                or "COPY scripts/lock_ddddocr_candidate.py ." not in source
                or "python lock_ddddocr_candidate.py /wheels" not in source):
            raise ValueError("ddddocr candidate installer changed; review its watch source")
        result["ddddocr"] = ROOT_VERSION
    if "FROM runtime AS cobalt-runtime" in dockerfile:
        pin = integration_pin("", dockerfile, SOURCES["cobalt"])
        if pin is None:
            raise ValueError("Optional cobalt runtime lacks an exact install pin")
        result["cobalt"] = pin
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--record-reviews", action="store_true")
    parser.add_argument("--run-url", default="")
    args = parser.parse_args()
    dockerfile = Path("Dockerfile").read_text()
    rows = plan(Path("requirements.txt").read_text(), dockerfile,
                candidate_pins=candidate_install_pins(Path("."), dockerfile))
    args.report.write_text(json.dumps(rows, indent=2) + "\n")
    if args.record_reviews:
        record_reviews(rows, args.run_url)
    if any(row["outcome"] == "discovery_failed" for row in rows):
        raise SystemExit("At least one integrated engine could not be checked; see report")


if __name__ == "__main__":
    main()
