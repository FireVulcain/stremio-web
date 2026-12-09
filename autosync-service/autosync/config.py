"""Service settings.

Defaults live here. Overrides come from `config.json` next to this package's
parent folder, then from environment variables prefixed with `AUTOSYNC_`.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field, fields
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent.parent
VERSION = "4"
# Contract between the web UI and this service (routes, payloads, job fields).
# Bumped on any incompatible change; the UI checks it in /health
# (src/custom/autosync/client.ts, SERVICE_API_VERSION).
API_VERSION = 5

# The service only ever listens on the loopback interface. This is not a setting.
HOST = "127.0.0.1"


def _find_binary(name: str, env_var: str) -> str | None:
    explicit = os.environ.get(env_var)
    if explicit:
        return explicit
    for candidate in (SERVICE_DIR / "bin" / f"{name}.exe", SERVICE_DIR / "bin" / name):
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


@dataclass
class Settings:
    port: int = 11488
    allowed_origins: list[str] = field(default_factory=lambda: [
        "https://firevulcain.github.io",
        "https://localhost:8080",
        # UI served locally for the desktop shell (see CUSTOM.md).
        "http://local.strem.io",
    ])
    # Streaming servers whose host is always accepted for the video URL.
    streaming_servers: list[str] = field(default_factory=lambda: [
        "http://127.0.0.1:11470",
        "http://localhost:11470",
    ])
    data_dir: str = str(SERVICE_DIR / "data")
    # Rotating logs; empty means data_dir/logs.
    log_dir: str = ""
    # Web UI served by this same process for the desktop shell (launcher):
    # the folder of a verified build, served on 127.0.0.1:ui_port to the Host
    # ui_host only. Empty: no UI server.
    ui_root: str = ""
    ui_port: int = 80
    ui_host: str = "local.strem.io"

    # Sampling mode: several short windows spread over the video. The first
    # length is tried first; the next ones only when the result is not
    # trustworthy (too few reference cues, windows that disagree).
    sample_minutes_steps: list[float] = field(default_factory=lambda: [2.0, 4.0])
    # Where each window starts, as a fraction of the video duration.
    sample_positions: list[float] = field(default_factory=lambda: [0.05, 0.48, 0.85])
    # Single window mode: the first N minutes.
    window_minutes: float = 15.0
    default_mode: str = "auto"
    # auto mode: above this file size, no automatic switch to the full analysis
    # (the toast proposes it, with the size).
    auto_full_max_bytes: int = 8_000_000_000
    # In auto, over auto_full_max_bytes, a reference track indexed in the Cues
    # still gets the full analysis when its targeted read is estimated under this.
    auto_full_max_targeted_s: int = 600
    # auto mode, text reference: progressive calibration (progressive.py).
    # Windows of this length (doubled once when their offset is not trusted),
    # this far apart, the scene being played first.
    progressive_window_s: int = 60
    progressive_spacing_s: int = 360
    # Offset search of the first window, which has no neighbour to bound it.
    first_max_shift_s: int = 600
    # A result that changes cues within this horizon after the player position
    # is published at once; other changes at most every interim_min_interval_s.
    interim_horizon_s: int = 600
    interim_min_interval_s: int = 30
    # Samples that disagree, without a full analysis: extra windows to locate
    # the cuts, within this read budget, until a cut is known to about this.
    cut_search_max_bytes: int = 4_000_000_000
    cut_search_precision_s: int = 60
    # Largest offset change a cut may bring, from the global offset of the samples.
    cut_search_max_shift_s: int = 120
    # Targeted read of an indexed subtitle track (Matroska Cues), see mkvindex.py.
    index_read: bool = True
    # Remote servers (debrid): one connection, at most this many requests and bytes per second.
    index_max_requests_per_s: float = 4.0
    index_max_bytes_per_s: int = 4_000_000
    index_max_retries: int = 4
    # Block reads (requests) per job on a remote file, index included. Past it the
    # job stops reading blocks: zones with what was read, ffmpeg for a full read.
    # 1000 at index_max_requests_per_s (4) is at most about 4 min of requests.
    index_max_requests_per_job: int = 1000
    index_backoff_s: float = 1.0
    index_timeout_s: int = 20
    index_coalesce_bytes: int = 65_536
    # Reference timings from the Matroska Cues alone (start and CueDuration of each
    # block), without reading the blocks: no request per cue.
    index_timings_only: bool = True
    index_max_cues_bytes: int = 32_000_000
    # Used to choose between a targeted and a complete read when nothing was measured yet.
    assumed_throughput_bytes_per_s: int = 30_000_000
    assumed_request_s: float = 0.2

    max_concurrent_jobs: int = 2
    max_queued_jobs: int = 8
    max_subtitle_bytes: int = 5 * 1024 * 1024

    # Meilleur FR (best.py): candidates tested per search (the UI may ask for
    # fewer, never more than the cap), score thresholds, and the downloads.
    best_max_candidates: int = 5
    best_max_candidates_cap: int = 10
    best_early_match: float = 0.8
    best_recall_ok: float = 0.75
    best_tie: float = 0.03
    best_download_interval_s: float = 1.0
    best_max_download_bytes: int = 20 * 1024 * 1024
    best_cache_days: int = 14

    # Seek-bar thumbnails (thumbs.py): targeted read of one key frame (Matroska
    # Cues, MP4 sample tables), same reader and rate cap as the sync. Disk cache
    # (oldest removed first past the size), request budget per video (the UI may
    # ask for less, never more than the cap), pause after a refusal.
    thumbs_width: int = 240
    thumbs_cache_max_bytes: int = 200 * 1024 * 1024
    thumbs_budget_default: int = 300
    thumbs_budget_cap: int = 2000
    thumbs_backoff_s: float = 30.0
    thumbs_backoff_max_s: float = 900.0
    thumbs_timeout_decode_s: int = 20

    timeout_probe_s: int = 60
    timeout_window_s: int = 300
    timeout_full_s: int = 3600
    timeout_alass_s: int = 600
    timeout_download_s: int = 30

    ffmpeg: str | None = None
    ffprobe: str | None = None
    alass: str | None = None

    def __post_init__(self) -> None:
        self.ffmpeg = self.ffmpeg or _find_binary("ffmpeg", "AUTOSYNC_FFMPEG")
        self.ffprobe = self.ffprobe or _find_binary("ffprobe", "AUTOSYNC_FFPROBE")
        self.alass = self.alass or _find_binary("alass-cli", "AUTOSYNC_ALASS") or _find_binary("alass", "AUTOSYNC_ALASS")

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir)

    def check_binaries(self) -> list[str]:
        missing = []
        for name in ("ffmpeg", "ffprobe", "alass"):
            if not getattr(self, name):
                missing.append(name)
        return missing


def _coerce(value: str, current):
    if isinstance(current, bool):
        return value.lower() in ("1", "true", "yes")
    if isinstance(current, int):
        return int(value)
    if isinstance(current, float):
        return float(value)
    if isinstance(current, list):
        parts = [part.strip() for part in value.split(",") if part.strip()]
        if current and isinstance(current[0], float):
            return [float(part) for part in parts]
        return parts
    return value


def load_settings(extra_config: Path | None = None) -> Settings:
    """Defaults, then config.json next to the package, then extra_config (the
    launcher's, in its install folder), then AUTOSYNC_* variables."""
    settings = Settings()
    for config_file in (SERVICE_DIR / "config.json", extra_config):
        if config_file is None or not config_file.is_file():
            continue
        overrides = json.loads(config_file.read_text(encoding="utf-8-sig"))
        for key, value in overrides.items():
            if hasattr(settings, key):
                setattr(settings, key, value)
    for f in fields(Settings):
        env_value = os.environ.get(f"AUTOSYNC_{f.name.upper()}")
        if env_value is not None and f.name not in ("ffmpeg", "ffprobe", "alass"):
            setattr(settings, f.name, _coerce(env_value, getattr(settings, f.name)))
    settings.allowed_origins = [origin.rstrip("/") for origin in settings.allowed_origins]
    return settings
