"""Shared pinned gallery-dl transport defaults for public Commons sources."""
from urllib.parse import urlsplit

COMMONS_USER_AGENT = (
    "DownloaderServer/1.0 (https://github.com/Neup123/Media-Downloader-server)"
)


def commons_cli_options(url: str, *, flat: bool = False) -> list[str]:
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"https", "http"}
                or parts.hostname != "commons.wikimedia.org"
                or parts.username is not None or parts.password is not None
                or parts.port not in (None, 80, 443)):
            return []
    except ValueError:
        return []
    # The pinned 1.32.22 Wikimedia extractor reads the legacy
    # "useragent" configuration key before BaseExtractor initialization.
    options = ["-o", "extractor.wikimedia.useragent=" + COMMONS_USER_AGENT]
    # The flat preview/selection contract deliberately excludes child
    # extractors. Whole-gallery downloads keep their existing behavior.
    if flat:
        options += ["-o", "extractor.wikimedia.subcategories=false"]
    return options
