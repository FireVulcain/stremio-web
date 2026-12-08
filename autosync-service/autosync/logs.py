from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

from .config import Settings


def setup_logging(settings: Settings, level: int = logging.INFO) -> None:
    log_dir = Path(settings.log_dir) if settings.log_dir else settings.data_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s")
    root = logging.getLogger("autosync")
    root.setLevel(level)
    root.handlers.clear()
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root.addHandler(console)
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "service.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
