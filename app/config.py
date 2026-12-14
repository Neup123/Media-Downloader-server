from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    api_token: str
    data_dir: Path
    output_dir: Path
    max_concurrent_downloads: int
    aria2_rpc_port: int
    encryption_key: str | None
    allow_private_targets: bool
    allow_private_webdav_targets: bool = False
    allow_insecure_webdav: bool = False
    # Maximum time spent in a single downloader engine invocation. Long video
    # and playlist jobs can opt into a larger bounded deadline.
    job_timeout_seconds: int = 86400
    # Explicit disposable acceptance opt-in; production remains off until live verification.
    you_get_fallback_candidate: bool = False
    # Deployment-only configuration; no job or settings payload can override commands.
    # Operator assertion: use only with the verified candidate guard overlay.
    # Explicit operator opt-in, only with the isolated candidate image and egress overlay.
    telegram_guarded_runtime: bool = False
    cobalt_guarded_runtime: bool = False
    cobalt_api_url: str = "http://127.0.0.1:9000"
    # Test-only: never loaded from environment or exposed through the API.
    pyload_isolated_candidate_worker: bool = False
    # Only the disposable harness may opt in one fixture owner; never loaded from env.
    pyload_isolated_fixture_owner: str | None = None
    pyload_api_url: str = "http://127.0.0.1:8000"
    pyload_api_key: str | None = None
    pyload_shared_root: Path | None = None
    pyload_command: str | None = None
    cobalt_command: str | None = None
    max_concurrent_per_engine: dict[str, int] = field(
        default_factory=lambda: {"yt-dlp": 1, "aria2c": 1, "gallery-dl": 1, "generic": 1, "you-get": 1, "svtplay-dl": 1, "get-sauce": 1, "n-m3u8dl-re": 1, "bbdown": 1}
    )

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.getenv("DATA_DIR", "/data")).resolve()
        output_dir = Path(os.getenv("OUTPUT_DIR", str(data_dir / "downloads"))).resolve()
        return cls(
            database_url=os.getenv("DATABASE_URL", f"sqlite:///{data_dir / 'downloader.db'}"),
            api_token=os.getenv("APP_API_TOKEN", ""),
            data_dir=data_dir,
            output_dir=output_dir,
            max_concurrent_downloads=max(1, min(8, int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "2")))),
            aria2_rpc_port=int(os.getenv("ARIA2_RPC_PORT", "16800")),
            encryption_key=os.getenv("APP_ENCRYPTION_KEY") or None,
            allow_private_targets=os.getenv("ALLOW_PRIVATE_TARGETS", "false").lower() == "true",
            allow_private_webdav_targets=os.getenv("ALLOW_PRIVATE_WEBDAV_TARGETS", "false").lower() == "true",
            allow_insecure_webdav=os.getenv("ALLOW_INSECURE_WEBDAV", "false").lower() == "true",
            job_timeout_seconds=max(60, min(604800, int(os.getenv("JOB_TIMEOUT_SECONDS", "86400")))),
            you_get_fallback_candidate=os.getenv("YOU_GET_FALLBACK_CANDIDATE", "false").lower() == "true",
            telegram_guarded_runtime=os.getenv("TELEGRAM_GUARDED_RUNTIME", "false").lower() == "true",
            cobalt_guarded_runtime=os.getenv("COBALT_GUARDED_RUNTIME", "false").lower() == "true",
            cobalt_api_url=os.getenv("COBALT_API_URL", "http://127.0.0.1:9000"),
            pyload_api_url=os.getenv("PYLOAD_API_URL", "http://127.0.0.1:8000"),
            pyload_api_key=os.getenv("PYLOAD_API_KEY") or None,
            pyload_shared_root=Path(os.environ["PYLOAD_SHARED_ROOT"]).resolve() if os.getenv("PYLOAD_SHARED_ROOT") else None,
            pyload_command=os.getenv("PYLOAD_COMMAND") or None,
            cobalt_command=os.getenv("COBALT_COMMAND") or None,
            max_concurrent_per_engine={
                "yt-dlp": max(1, min(8, int(os.getenv("MAX_CONCURRENT_YTDLP", "1")))),
                "aria2c": max(1, min(8, int(os.getenv("MAX_CONCURRENT_ARIA2", "1")))),
                "gallery-dl": max(1, min(8, int(os.getenv("MAX_CONCURRENT_GALLERY_DL", "1")))),
                "generic": max(1, min(8, int(os.getenv("MAX_CONCURRENT_GENERIC", "1")))),
                "you-get": max(1, min(8, int(os.getenv("MAX_CONCURRENT_YOU_GET", "1")))),
                "svtplay-dl": max(1, min(8, int(os.getenv("MAX_CONCURRENT_SVTPLAY_DL", "1")))),
                "get-sauce": max(1, min(8, int(os.getenv("MAX_CONCURRENT_GET_SAUCE", "1")))),
                "n-m3u8dl-re": max(1, min(8, int(os.getenv("MAX_CONCURRENT_RAW_MANIFEST", "1")))),
                "bbdown": max(1, min(8, int(os.getenv("MAX_CONCURRENT_BBDOWN", "1")))),
            },
        )

    def prepare_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "jobs").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "cookies").mkdir(parents=True, exist_ok=True)
