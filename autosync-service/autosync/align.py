"""alass invocation and measurement of the correction it applied."""

from __future__ import annotations

import bisect
import random
import statistics
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .media import run
from .subs import Cue, parse_srt, save_srt

FPS = [(24000 / 1001, "23,976"), (24.0, "24"), (25.0, "25"), (30000 / 1001, "29,97"), (30.0, "30")]
RATIO_TOLERANCE = 0.0004
SEGMENT_JUMP_MS = 250


def run_alass(settings: Settings, reference: Path, candidate: Path, output: Path, split: bool) -> None:
    args = [settings.alass, str(reference), str(candidate), str(output),
            "--encoding-ref", "utf-8", "--encoding-inc", "utf-8"]
    if not split:
        args.append("--no-split")
    run(args, settings.timeout_alass_s, f"alass ({'split' if split else 'no-split'})")


def ratio_label(ratio: float) -> str | None:
    if abs(ratio - 1) < RATIO_TOLERANCE:
        return None
    for fps_ref, label_ref in FPS:
        for fps_inc, label_inc in FPS:
            if fps_ref != fps_inc and abs(ratio - fps_ref / fps_inc) < RATIO_TOLERANCE:
                return f"{label_ref}/{label_inc}"
    return None


@dataclass
class Segment:
    start_ms: int  # in corrected time
    end_ms: int
    offset_ms: int  # offset of this segment, after scaling
    cues: int


@dataclass
class Correction:
    ratio: float
    offset_ms: int  # offset of the largest segment, after scaling
    ratio_label: str | None
    segments: list[Segment]

    def to_dict(self) -> dict:
        return {
            "ratio": round(self.ratio, 6),
            "ratioLabel": self.ratio_label,
            "offsetMs": self.offset_ms,
            "segments": [segment.__dict__ for segment in self.segments],
            "splits": max(0, len(self.segments) - 1),
        }


def _theil_sen(xs: list[int], ys: list[int]) -> tuple[float, float]:
    n = len(xs)
    rng = random.Random(42)
    slopes = []
    for _ in range(min(20000, n * (n - 1) // 2)):
        i, j = rng.randrange(n), rng.randrange(n)
        if abs(xs[i] - xs[j]) > 60_000:
            slopes.append((ys[i] - ys[j]) / (xs[i] - xs[j]))
    slope = statistics.median(slopes) if slopes else 1.0
    intercept = statistics.median(y - slope * x for x, y in zip(xs, ys))
    return slope, intercept


CANDIDATE_RATIOS = [1.0] + [a / b for a, _ in FPS for b, _ in FPS if a != b]
STEADY_MS = 30


def measure(before: list[Cue], after: list[Cue]) -> Correction:
    """Compare cue start times before and after alass (same order, same count).

    alass applies one framerate ratio to the whole file, then a constant offset
    per segment. So we pick the ratio (from the known framerate pairs) that makes
    offsets piecewise constant, then cut segments where the offset jumps.
    """
    pairs = [(b.start, a.start) for b, a in zip(before, after) if a.start > 0 or b.start == 0]
    if len(pairs) < 2:
        return Correction(1.0, 0, None, [])
    best_steady, ratio = -1, 1.0
    for candidate in CANDIDATE_RATIOS:
        offsets = [y - candidate * x for x, y in pairs]
        steady = sum(1 for a, b in zip(offsets, offsets[1:]) if abs(a - b) < STEADY_MS)
        if steady > best_steady:
            best_steady, ratio = steady, candidate
    if best_steady < 0.6 * (len(pairs) - 1):
        ratio, _ = _theil_sen([p[0] for p in pairs], [p[1] for p in pairs])

    segments: list[Segment] = []
    current: list[tuple[int, float]] = []
    for x, y in pairs:
        offset = y - ratio * x
        if current and abs(offset - current[-1][1]) > SEGMENT_JUMP_MS:
            segments.append(_segment(current))
            current = []
        current.append((y, offset))
    if current:
        segments.append(_segment(current))
    # Tiny segments are usually alass noise around a cut.
    segments = [segment for segment in segments if segment.cues >= 3] or segments
    main = max(segments, key=lambda segment: segment.cues)
    return Correction(ratio, main.offset_ms, ratio_label(ratio), segments)


def _segment(points: list[tuple[int, float]]) -> Segment:
    return Segment(
        start_ms=int(points[0][0]),
        end_ms=int(points[-1][0]),
        offset_ms=int(round(statistics.median(p[1] for p in points))),
        cues=len(points),
    )


def window_check(settings: Settings, reference: list[Cue], corrected: list[Cue],
                 windows: list[tuple[int, int]], workdir: Path, margin_ms: int = 45_000) -> list[dict]:
    """Re-align each window on its own (alass, constant offset) against the corrected output.

    A residual near 0 everywhere means the correction holds over the whole video.
    Residuals that differ between windows mean cuts the global fit did not model.
    """
    results = []
    for number, (start_ms, duration_ms) in enumerate(windows, start=1):
        end_ms = start_ms + duration_ms
        ref_window = [c for c in reference if start_ms <= c.start < end_ms]
        cand_window = [c for c in corrected if start_ms - margin_ms <= c.start < end_ms + margin_ms]
        entry = {"startMs": start_ms, "durationMs": duration_ms, "referenceCues": len(ref_window),
                 "residualMs": None, "matchRate": None}
        results.append(entry)
        if len(ref_window) < 5 or len(cand_window) < 5:
            continue
        ref_path, cand_path, out_path = (workdir / f"check_{number}_{kind}.srt" for kind in ("ref", "cand", "out"))
        save_srt(ref_window, ref_path)
        save_srt(cand_window, cand_path)
        args = [settings.alass, str(ref_path), str(cand_path), str(out_path), "--no-split",
                "--disable-fps-guessing", "--encoding-ref", "utf-8", "--encoding-inc", "utf-8"]
        run(args, settings.timeout_alass_s, f"alass check window {number}")
        shifted = parse_srt(out_path.read_text(encoding="utf-8"), raw=True)
        deltas = [a.start - b.start for b, a in zip(cand_window, shifted) if a.start > 0]
        if not deltas:
            continue
        residual = int(statistics.median(deltas))
        entry["residualMs"] = residual
        starts = sorted(c.start + residual for c in cand_window)
        matched = 0
        for cue in ref_window:
            position = bisect.bisect_left(starts, cue.start)
            if any(0 <= k < len(starts) and abs(starts[k] - cue.start) <= 300 for k in (position - 1, position)):
                matched += 1
        entry["matchRate"] = round(matched / len(ref_window), 3)
    return results
