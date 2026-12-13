"""Interpret red engine-update runs without guessing unclassified failures."""
from __future__ import annotations

import re
from pathlib import Path

PR_CREATION_PERMISSION_ERROR = (
    "GitHub Actions is not permitted to create or approve pull requests (createPullRequest)"
)
GENERIC_INTERPRETATION = (
    "Inspect the first failed gate and compare the relevant upstream release notes; "
    "the automated gate has not assumed a root cause."
)


def first_pass_interpretation(diagnostics: str) -> str:
    """Identify a known infrastructure blocker, not a bad engine candidate."""
    if PR_CREATION_PERMISSION_ERROR in diagnostics:
        return (
            "The first failed gate was candidate PR creation (gh pr create): "
            "GitHub rejected the createPullRequest operation. "
            'The repository Actions setting "Allow GitHub Actions to create and approve pull requests" '
            "is OFF (can_approve_pull_request_reviews=false). "
            "A repository owner must enable it under Settings > Actions > General > "
            "Workflow permissions. The workflow already declares pull-requests: write; "
            "no workflow-file permission change can override this repository setting. "
            "PR creation follows the candidate acceptance gates; this error is not evidence that an engine test failed."
        )
    return GENERIC_INTERPRETATION


def diagnostic_excerpt(diagnostics: str, *, limit: int = 12000) -> str:
    """Retain the permission error even when later diagnostic output is long."""
    if not diagnostics:
        return "Diagnostics not available"
    if len(diagnostics) <= limit:
        return diagnostics
    tail = diagnostics[-limit:]
    if PR_CREATION_PERMISSION_ERROR not in diagnostics or PR_CREATION_PERMISSION_ERROR in tail:
        return tail
    position = diagnostics.index(PR_CREATION_PERMISSION_ERROR)
    priority = diagnostics[max(0, position - 200):position + len(PR_CREATION_PERMISSION_ERROR) + 100]
    separator = "\n... [later diagnostic tail] ...\n"
    remaining = max(0, limit - len(priority) - len(separator))
    return priority + separator + (diagnostics[-remaining:] if remaining else "")


def blocked_issue_body(summary: str, run_url: str, diagnostics: str) -> str:
    excerpt = diagnostic_excerpt(diagnostics)
    interpretation = first_pass_interpretation(diagnostics)
    return (
        f"## Candidate\n{summary}\n\n## Failed acceptance run\n{run_url}\n\n"
        "This run did not complete successfully. Check the PR, main, registry and release state before retrying. "
        "A failure after merge or image push may leave those resources changed; deployment status is not inferred.\n\n"
        "## Diagnostic excerpt (full artifact attached to workflow)\n"
        f"{chr(96)*3}text\n{excerpt}\n{chr(96)*3}\n"
        f"\n## First-pass interpretation\n{interpretation}\n"
    )

# Shared by the pre-promotion and final diagnostic snapshots.
LOG_FILES = (
    "engine-update-detection.log", "debian-engine-detection.log",
    "debian-engine-policy.log", "engine-update-detect-gate.log",
    "engine-update-pr.log", "engine-update-policy.log",
    "engine-update-install-gate.log", "engine-update-tests.log",
    "engine-update-docker.log", "engine-update-fixture-gate.log",
    "engine-update-credentials-gate.log", "engine-update-compose.log",
    "engine-update-webdav.log", "engine-update-promote-gate.log",
    "engine-update-release-gate.log",
)


def collect_diagnostics(root: Path = Path(".")) -> Path:
    output = root / "engine-update-diagnostics.txt"
    with output.open("w", encoding="utf-8") as stream:
        for name in LOG_FILES:
            path = root / name
            if path.is_file():
                content = path.read_text(encoding="utf-8", errors="replace")
                content = re.sub(r"(?i)(token|password|authorization)(\s*[:=]\s*)[^\s,;]+",
                                 r"\1\2[REDACTED]", content)
                stream.write(f"===== {name} =====\n" + content[-25000:] + "\n")
    return output


if __name__ == "__main__":
    collect_diagnostics()
