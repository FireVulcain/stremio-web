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


def run_alass(settings: Settings, reference: Path, candidate: Path, output: Path, split: bool,
              env: dict | None = None) -> None:
    args = [settings.alass, str(reference), str(candidate), str(output), "--encoding-inc", "utf-8"]
    if reference.suffix.lower() == ".srt":
        args += ["--encoding-ref", "utf-8"]
    if not split:
        args.append("--no-split")
    run(args, settings.timeout_alass_s, f"alass ({'split' if split else 'no-split'})", env=env)


def ratio_label(ratio: float) -> str | None:
    """Name the framerate pair behind a ratio, e.g. "25/23,976".

    Several pairs can share one ratio: 24/23,976 and 30/29,97 are both 1001/1000.
    All of them are listed, since the subtitle file alone cannot tell them apart.
    """
    if abs(ratio - 1) < RATIO_TOLERANCE:
        return None
    labels = [f"{label_ref}/{label_inc}"
              for fps_ref, label_ref in FPS for fps_inc, label_inc in FPS
              if fps_ref != fps_inc and abs(ratio - fps_ref / fps_inc) < RATIO_TOLERANCE]
    if not labels:
        return None
    return labels[0] + "".join(f" ou {label}" for label in labels[1:])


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


CANDIDATE_RATIOS = sorted({1.0} | {a / b for a, _ in FPS for b, _ in FPS if a != b})
# A step in the offset larger than this is a cut, not drift: it counts the same
# for every candidate ratio, so it is capped and does not drown the drift.
STEP_CAP_MS = 300
# Below this many milliseconds of difference in total drift, two ratios tie and
# the one closer to 1 wins (no framerate change is the common case).
TIE_MS = 200


def _drift(pairs: list[tuple[int, int]], ratio: float) -> float:
    offsets = [y - ratio * x for x, y in pairs]
    return sum(min(abs(b - a), STEP_CAP_MS) for a, b in zip(offsets, offsets[1:]))


def measure(before: list[Cue], after: list[Cue]) -> Correction:
    """Compare cue start times before and after alass (same order, same count).

    alass applies one framerate ratio to the whole file, then a constant offset
    per segment. So we pick the ratio (from the known framerate pairs) that makes
    offsets piecewise constant, then cut segments where the offset jumps.

    The criterion is the total variation of the offset along the file. A wrong
    ratio leaves a drift that adds up over the whole film, even when it is tiny
    between two cues: 1001/1000 is 3 ms over 3 s, but 7 s over two hours.
    """
    pairs = [(b.start, a.start) for b, a in zip(before, after) if a.start > 0 or b.start == 0]
    if len(pairs) < 2:
        return Correction(1.0, 0, None, [])
    scores = sorted((_drift(pairs, candidate), abs(candidate - 1), candidate) for candidate in CANDIDATE_RATIOS)
    best_score = scores[0][0]
    ratio = min((entry for entry in scores if entry[0] <= best_score + TIE_MS), key=lambda entry: entry[1])[2]
    span = pairs[-1][0] - pairs[0][0]
    # Nothing in the list fits (residual drift above 1 ms per minute): fall back to a robust fit.
    if span > 0 and best_score > STEP_CAP_MS * 4 + span / 60_000:
        fitted, _ = _theil_sen([p[0] for p in pairs], [p[1] for p in pairs])
        if _drift(pairs, fitted) + TIE_MS < best_score:
            ratio = fitted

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


# Cues on each side of a cut that refine_borders may move to the other side.
BORDER_CUES = 6
BORDER_MATCH_MS = 300


def _matches(starts: list[int], time_ms: float) -> bool:
    i = bisect.bisect_left(starts, time_ms)
    return any(0 <= k < len(starts) and abs(starts[k] - time_ms) <= BORDER_MATCH_MS for k in (i - 1, i))


def refine_borders(before: list[Cue], after: list[Cue], reference: list[Cue], ratio: float) -> tuple[list[Cue], int]:
    """Move the cues next to a cut to the side whose offset matches the reference.

    alass places each cut at the cheapest point for the whole file, and can put
    the last cue before a cut (or the first after it) on the wrong side: that cue
    then lands seconds away from its line. For each cut, cues are checked from
    the cut outwards, as in the zone correction: a cue that matches a reference
    cue with the offset of the other side, and not with its own, moves to the
    other side. The first cue that does not stops the walk, so zones stay
    contiguous. Returns the new cues and how many moved.
    """
    starts = sorted(cue.start for cue in reference)
    if len(before) != len(after) or len(before) < 2 or not starts:
        return after, 0
    offsets = [a.start - ratio * b.start for b, a in zip(before, after)]
    result = list(after)
    moved = 0
    for i in range(1, len(before)):
        left, right = offsets[i - 1], offsets[i]
        if abs(right - left) <= SEGMENT_JUMP_MS:
            continue
        # Right side cues taken by the left offset, then the reverse.
        for step, own, other, first in ((1, right, left, i), (-1, left, right, i - 1)):
            k = first
            while 0 <= k < len(before) and abs(k - first) < BORDER_CUES and abs(offsets[k] - own) <= SEGMENT_JUMP_MS:
                time_own = ratio * before[k].start + own
                time_other = ratio * before[k].start + other
                if not (_matches(starts, time_other) and not _matches(starts, time_own)):
                    break
                delta = round(time_other - result[k].start)
                result[k] = Cue(result[k].start + delta, result[k].end + delta, result[k].text)
                offsets[k] = other
                moved += 1
                k += step
    return result, moved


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
