"""Audio reference: WAV windows placed on the video timeline, and alass checks on them.

alass aligns a subtitle on audio with its own voice activity detection. In the
samples and window modes only a few windows of audio are decoded; they are
written into one WAV as long as the video, silent elsewhere, so that alass sees
them at their real position. 8 kHz mono 16 bit: 58 MiB per hour.
"""

from __future__ import annotations

import logging
import statistics
import wave
from pathlib import Path

from . import subs
from .config import Settings
from .media import AUDIO_RATE, run

log = logging.getLogger("autosync.audio")

BYTES_PER_MS = AUDIO_RATE * 2 // 1000
_CHUNK = 1024 * 1024


def alass_env(settings: Settings) -> dict:
    """alass decodes audio with ffmpeg: point it at the same binaries."""
    return {"ALASS_FFMPEG_PATH": settings.ffmpeg or "ffmpeg", "ALASS_FFPROBE_PATH": settings.ffprobe or "ffprobe"}


def _frames(path: Path) -> bytes:
    with wave.open(str(path), "rb") as source:
        if source.getnchannels() != 1 or source.getsampwidth() != 2 or source.getframerate() != AUDIO_RATE:
            raise ValueError(f"unexpected WAV format in {path.name}")
        return source.readframes(source.getnframes())


def write_timeline(windows: list[tuple[int, int, Path]], duration_ms: int, output: Path) -> None:
    """Write a WAV of duration_ms, silent except for each (start_ms, length_ms, wav)."""
    total = duration_ms * BYTES_PER_MS
    with wave.open(str(output), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(AUDIO_RATE)
        position = 0
        for start_ms, _, path in sorted(windows):
            data = _frames(path)
            start = min(start_ms * BYTES_PER_MS, total)
            _silence(target, start - position)
            data = data[:max(0, total - start)]
            target.writeframes(data)
            position = start + len(data)
        _silence(target, total - position)


def _silence(target: wave.Wave_write, size: int) -> None:
    zeros = bytes(_CHUNK)
    while size > 0:
        step = min(size, _CHUNK)
        target.writeframes(zeros[:step])
        size -= step


def window_check(settings: Settings, corrected: list[subs.Cue], windows: list[tuple[int, int, Path]],
                 workdir: Path, margin_ms: int = 5_000) -> list[dict]:
    """Re-align the corrected subtitle on each audio window alone (constant offset).

    Same idea as align.window_check with a subtitle reference: residuals near 0
    in every window mean the correction holds; residuals that differ mean cuts.
    There is no reference cue to count matches with, so matchRate stays None.
    """
    results = []
    for number, (start_ms, duration_ms, wav_path) in enumerate(windows, start=1):
        entry = {"startMs": start_ms, "durationMs": duration_ms, "referenceCues": None,
                 "candidateCues": 0, "residualMs": None, "matchRate": None}
        results.append(entry)
        end_ms = start_ms + duration_ms
        # The WAV starts at start_ms: cues before it cannot be placed, so the
        # margin only extends after the window.
        window = [subs.Cue(c.start - start_ms, c.end - start_ms, c.text) for c in corrected
                  if start_ms <= c.start < end_ms + margin_ms]
        entry["candidateCues"] = sum(1 for c in window if c.start < duration_ms)
        if entry["candidateCues"] < 5:
            continue
        cand_path, out_path = workdir / f"audio_check_{number}.srt", workdir / f"audio_check_{number}_out.srt"
        subs.save_srt(window, cand_path)
        args = [settings.alass, str(wav_path), str(cand_path), str(out_path), "--no-split",
                "--disable-fps-guessing", "--encoding-inc", "utf-8"]
        run(args, settings.timeout_alass_s, f"alass audio check window {number}", env=alass_env(settings))
        shifted = subs.parse_srt(out_path.read_text(encoding="utf-8"), raw=True)
        deltas = [a.start - b.start for b, a in zip(window, shifted) if a.start > 0]
        if deltas:
            entry["residualMs"] = int(statistics.median(deltas))
    return results
