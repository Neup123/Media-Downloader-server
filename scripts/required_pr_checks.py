"""Fail closed unless each normal Core PR CI job has succeeded."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REQUIRED = frozenset({
    ("Test", "python-tests"),
    ("Test", "container-build"),
    ("Live Nextcloud WebDAV E2E", "standalone-compose"),
    ("Live Nextcloud WebDAV E2E", "live-webdav"),
})


def verify_checks(rows: object) -> None:
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Malformed PR check evidence")
    for workflow, name in sorted(REQUIRED):
        matches = [row for row in rows
                   if row.get("workflow") == workflow and row.get("name") == name]
        if not matches or any(row.get("state") != "SUCCESS" for row in matches):
            raise ValueError(f"Required PR check is missing or not successful: {workflow} / {name}")


def verify_dispatched_checks(rows: object, sha: str, repository: str, runs: object) -> None:
    """Require the four real GitHub Actions jobs of the two dispatched runs."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Invalid candidate SHA")
    if not isinstance(runs, dict) or set(runs) != {workflow for workflow, _ in REQUIRED}:
        raise ValueError("Missing dispatched workflow identities")
    if any(type(value) is not int or value <= 0 for value in runs.values()) or len(set(runs.values())) != 2:
        raise ValueError("Invalid dispatched run identities")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Malformed commit check evidence")
    for workflow, name in sorted(REQUIRED):
        prefix = f"https://github.com/{repository}/actions/runs/{runs[workflow]}/job/"
        matches = [row for row in rows if row.get("name") == name
                   and isinstance(row.get("details_url"), str)
                   and re.fullmatch(re.escape(prefix) + r"[0-9]+", row["details_url"])]
        if len(matches) != 1:
            raise ValueError(f"Missing or ambiguous dispatched check: {workflow} / {name}")
        row = matches[0]
        if (row.get("head_sha") != sha or row.get("status") != "completed"
                or row.get("conclusion") != "success"
                or not isinstance(row.get("app"), dict)
                or row["app"].get("slug") != "github-actions"):
            raise ValueError(f"Untrusted or unsuccessful dispatched check: {workflow} / {name}")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m scripts.required_pr_checks CHECKS.json")
    try:
        verify_checks(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    print("All four Core PR checks succeeded")


if __name__ == "__main__":
    main()
