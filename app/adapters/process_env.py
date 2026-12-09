"""Build subprocess environments without ambient network proxy settings.

The service does not trust the host's proxy variables as a network policy.
Deliberately configured per-engine proxy settings are passed as CLI flags
where supported. This is defense in depth, not an outbound firewall.
"""
from __future__ import annotations

import os
from collections.abc import Mapping


def downloader_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """Preserve unrelated configuration while discarding inherited proxy routes."""
    original = os.environ if source is None else source
    # Libraries and helper programs also use prefixed or protocol-specific
    # variables (for example PIP_PROXY, WSS_PROXY and BUNDLE_HTTPS_PROXY).
    # Treat their names case-insensitively just like the standard variables.
    return {key: value for key, value in original.items() if not key.lower().endswith("_proxy")}
