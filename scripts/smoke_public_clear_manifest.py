"""Opt-in real public clear-manifest test through the pinned Core adapter.

The two fixed Shaka developer examples are public, unencrypted test assets:
https://github.com/shaka-project/shaka-player-embedded/blob/main/sample_xcode_project/sample_xcode_project/assets.plist
Run only in a disposable guarded namespace. No credentials, production
delivery, external user URL, DRM, or unbounded retry is involved.
"""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import subprocess
import tempfile

from app.adapters.raw_manifest import run_manifest
from app.security import preflight_source_dns, validate_target_url

SOURCES = (
    ("HLS", "https://storage.googleapis.com/shaka-demo-assets/angel-one-hls/hls.m3u8"),
    ("DASH", "https://storage.googleapis.com/shaka-demo-assets/angel-one/dash.mpd"),
)


async def main():
    async def no(*_args):
        return False

    with tempfile.TemporaryDirectory(prefix="public-manifest-") as directory:
        root = Path(directory)
        for label, source in SOURCES:
            url = validate_target_url(source, "n-m3u8dl-re", False)
            await asyncio.to_thread(preflight_source_dns, url)
            result = await asyncio.wait_for(
                run_manifest(executable="N_m3u8DL-RE", url=url, workdir=root / label,
                             settings={"container": "mp4", "quality": "best"},
                             on_progress=no, on_log=no, is_cancelled=no),
                timeout=150,
            )
            assert len(result) == 1 and result[0].suffix == ".mp4"
            media = result[0]
            assert 0 < media.stat().st_size <= 100 * 1024 * 1024
            subprocess.run(
                ["ffmpeg", "-v", "error", "-protocol_whitelist", "file,pipe",
                 "-i", str(media), "-frames:v", "1", "-f", "null", "-"],
                check=True, timeout=20,
            )
            duration = float(subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(media)],
                text=True, timeout=15,
            ).strip())
            assert 0 < duration <= 180, "Unexpected sample duration"
            with media.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            print(f"Public {label}: {duration:.3f}s, {media.stat().st_size} bytes, "
                  f"SHA-256 {digest}, merged MP4 and decoded frame PASS", flush=True)
            media.unlink()


if __name__ == "__main__":
    asyncio.run(main())
