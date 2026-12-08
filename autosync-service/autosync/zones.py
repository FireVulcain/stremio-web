"""Correction by zones when the sample windows disagree (several cuts, and no
full analysis: file over the auto limit, or samples mode chosen by hand).

Each window gets its own constant offset (alass on that window alone). A
framerate ratio is kept only if it explains every window, or failing that the
most neighbouring windows: a ratio is never picked to absorb cuts. Where two
neighbouring windows disagree, a window is read halfway between them, and so on
until the cut sits between two windows less than `precision_ms` apart, or the
read budget is spent. The reference cues of the two windows around a cut then
tell, cue by cue, which offset holds: the cut lies between the last cue of one
and the first cue of the other.

The candidate gets one offset per zone, the zones being cut at those points.
"""

from __future__ import annotations

import bisect
import logging
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import align, subs
from .config import Settings
from .media import run

log = logging.getLogger("autosync.zones")

TOLERANCE_MS = 400
MATCH_MS = 300
# A window's offset is trusted when half its reference cues have a candidate cue
# within RELIABLE_MS: subtitles from another release split lines differently, so
# a strict 300 ms would reject right offsets (eye test 1, end of the film).
RELIABLE_MS = 750
MIN_WINDOW_CUES = 8
MIN_MATCH_RATE = 0.5

# fetch(start_ms, length_ms) -> (reference cues of that window, bytes read), or
# None when the window cannot be read (replay without the video).
Fetch = Callable[[int, int], "tuple[list[subs.Cue], int] | None"]


@dataclass
class Window:
    start_ms: int
    length_ms: int
    cues: list[subs.Cue]
    added: bool = False
    offsets: dict[float, int | None] = field(default_factory=dict)
    match: dict[float, float | None] = field(default_factory=dict)

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.length_ms


def _scaled(candidate: list[subs.Cue], ratio: float) -> list[subs.Cue]:
    return [subs.Cue(round(c.start * ratio), round(c.end * ratio), c.text) for c in candidate]


def _match_rate(reference: list[subs.Cue], starts: list[int], tolerance_ms: int = MATCH_MS) -> float:
    matched = 0
    for cue in reference:
        i = bisect.bisect_left(starts, cue.start)
        if any(0 <= k < len(starts) and abs(starts[k] - cue.start) <= tolerance_ms for k in (i - 1, i)):
            matched += 1
    return matched / len(reference) if reference else 0.0


def _alass_offset(settings: Settings, reference: list[subs.Cue], scaled: list[subs.Cue], workdir: Path,
                  tag: str) -> int | None:
    ref_path, cand_path, out_path = (workdir / f"zone_{tag}_{kind}.srt" for kind in ("ref", "cand", "out"))
    subs.save_srt(reference, ref_path)
    subs.save_srt(scaled, cand_path)
    run([settings.alass, str(ref_path), str(cand_path), str(out_path), "--no-split", "--disable-fps-guessing",
         "--encoding-ref", "utf-8", "--encoding-inc", "utf-8"], settings.timeout_alass_s, f"alass zone {tag}")
    moved = subs.parse_srt(out_path.read_text(encoding="utf-8"), raw=True)
    deltas = [a.start - b.start for b, a in zip(scaled, moved) if a.start > 0]
    return int(statistics.median(deltas)) if deltas else None


def window_offset(settings: Settings, window: Window, candidate: list[subs.Cue], ratio: float,
                  workdir: Path, tag: str, around_ms: int, max_shift_ms: int) -> None:
    """Constant offset that puts candidate * ratio on this window's reference cues.

    The search is bounded: only candidate cues that land near the window with an
    offset within max_shift_ms of around_ms (the global offset of the samples)
    take part, and a result outside that range is dropped. Without the bound, a
    window with few cues can match a chance timing pattern minutes away. The
    offset is trusted if half the reference cues then have a candidate cue
    within RELIABLE_MS.
    """
    window.offsets[ratio], window.match[ratio] = None, None
    if len(window.cues) < MIN_WINDOW_CUES:
        return
    scaled = _scaled(candidate, ratio)
    margin = max_shift_ms + window.length_ms
    near = [c for c in scaled if window.start_ms - margin <= c.start + around_ms < window.end_ms + margin]
    if len(near) < MIN_WINDOW_CUES:
        return
    folder = workdir / f"zone_{tag}"
    folder.mkdir(exist_ok=True)
    offset = _alass_offset(settings, window.cues, near, folder, "window")
    if offset is None or abs(offset - around_ms) > max_shift_ms:
        log.info("zones: window at %d ms, offset %s too far from %s: not trusted", window.start_ms, offset, around_ms)
        return
    starts = sorted(c.start + offset for c in scaled)
    window.match[ratio] = round(_match_rate(window.cues, starts), 3)
    if _match_rate(window.cues, starts, RELIABLE_MS) >= MIN_MATCH_RATE:
        window.offsets[ratio] = offset


def _agree(a: int | None, b: int | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= TOLERANCE_MS


def choose_ratio(windows: list[Window], ratios: list[float]) -> tuple[float, bool]:
    """(ratio, explains every window). Ties go to the ratio closest to 1."""
    explained = []
    scored = []
    for ratio in ratios:
        offsets = [w.offsets.get(ratio) for w in windows]
        known = [o for o in offsets if o is not None]
        if len(known) >= 2 and max(known) - min(known) <= TOLERANCE_MS:
            explained.append(ratio)
        pairs = sum(_agree(a, b) for a, b in zip(offsets, offsets[1:]))
        scored.append((-pairs, -len(known), abs(ratio - 1), ratio))
    if explained:
        return min(explained, key=lambda r: abs(r - 1)), True
    return min(scored)[3], False


@dataclass
class Cut:
    left: Window
    right: Window
    at_ms: int
    uncertainty_ms: int


@dataclass
class ZoneResult:
    ratio: float
    ratio_explains_all: bool
    windows: list[Window]
    cuts: list[Cut]
    corrected: list[subs.Cue]
    segments: list[dict]
    read_bytes: int
    budget_exhausted: bool
    unresolved: int


def _locate_in_pair(left: Window, right: Window, candidate_scaled: list[subs.Cue], ratio: float) -> tuple[int, int]:
    """Cut position between two windows, from which offset each reference cue matches."""
    off_a, off_b = left.offsets[ratio], right.offsets[ratio]
    starts_a = sorted(c.start + off_a for c in candidate_scaled)
    starts_b = sorted(c.start + off_b for c in candidate_scaled)
    last_a, first_b = left.start_ms, right.end_ms
    for cue in sorted(left.cues + right.cues, key=lambda c: c.start):
        a = _match_rate([cue], starts_a) > 0
        b = _match_rate([cue], starts_b) > 0
        if a and not b:
            last_a = max(last_a, cue.start)
        elif b and not a:
            first_b = min(first_b, cue.start)
    if first_b <= last_a:
        # Mixed matches: fall back to the gap between the windows.
        last_a, first_b = left.end_ms, right.start_ms
    return (last_a + first_b) // 2, max(5_000, (first_b - last_a) // 2)


def correct_by_zones(settings: Settings, candidate: list[subs.Cue], aligned: list[subs.Cue],
                     initial: list[tuple[int, int, list[subs.Cue]]], fetch: Fetch, duration_ms: int,
                     window_ms: int, precision_ms: int, budget_bytes: int, workdir: Path,
                     progress: Callable[[str], None] = lambda step: None,
                     max_shift_ms: int = 120_000) -> ZoneResult | None:
    """Zones from the sample windows, refined by extra windows where they disagree.

    candidate: every cue; aligned: the cues used for alignment (long ones left out).
    initial: the sample windows (start_ms, length_ms, reference cues).
    """
    windows = [Window(s, l, cues) for s, l, cues in initial]
    all_reference = [cue for window in windows for cue in window.cues]
    global_offsets: dict[float, int | None] = {}

    def measure_ratio(k: int, other: float) -> None:
        # Global offset at this ratio, from all the sample windows at once.
        folder = workdir / f"zone_global_r{k}"
        folder.mkdir(exist_ok=True)
        global_offsets[other] = _alass_offset(settings, all_reference, _scaled(aligned, other), folder, "all")
        for n, window in enumerate(windows, start=1):
            if global_offsets[other] is None:
                window.offsets[other] = None
            else:
                window_offset(settings, window, aligned, other, workdir, f"w{n}r{k}", global_offsets[other],
                              max_shift_ms)

    # Ratio 1 first: when it explains every window, no other can be preferred.
    ratios = [1.0] + [r for r in align.CANDIDATE_RATIOS if r != 1.0]
    measure_ratio(0, 1.0)
    ratio, explains = choose_ratio(windows, [1.0])
    if not explains:
        for k, other in enumerate(ratios[1:], start=1):
            measure_ratio(k, other)
        ratio, explains = choose_ratio(windows, ratios)
    known = [w for w in windows if w.offsets.get(ratio) is not None]
    log.info("zones: ratio %s (explains every window: %s), offsets %s", ratio, explains,
             [w.offsets.get(ratio) for w in windows])
    if len(known) < 2 and not explains:
        return None

    read_bytes = 0
    budget_exhausted = False
    stuck: set[tuple[int, int]] = set()
    added = 0
    while True:
        known = sorted((w for w in windows if w.offsets.get(ratio) is not None), key=lambda w: w.start_ms)
        open_pairs = [(a, b) for a, b in zip(known, known[1:])
                      if not _agree(a.offsets[ratio], b.offsets[ratio])
                      and b.start_ms - a.end_ms > precision_ms and (a.start_ms, b.start_ms) not in stuck]
        if not open_pairs:
            break
        a, b = max(open_pairs, key=lambda pair: pair[1].start_ms - pair[0].end_ms)
        cost = read_bytes / added if added else None
        if cost is not None and read_bytes + cost > budget_bytes:
            budget_exhausted = True
            break
        start = max(0, (a.end_ms + b.start_ms) // 2 - window_ms // 2)
        progress(f"localisation des coupures, extrait {added + 1}")
        fetched = fetch(start, window_ms)
        if fetched is None:
            stuck.add((a.start_ms, b.start_ms))
            continue
        cues, size = fetched
        read_bytes += size
        added += 1
        window = Window(start, window_ms, cues, added=True)
        # Bounded around its neighbours' offsets.
        around = (a.offsets[ratio] + b.offsets[ratio]) // 2
        window_offset(settings, window, aligned, ratio, workdir, f"a{added}", around,
                      max_shift_ms + abs(a.offsets[ratio] - b.offsets[ratio]) // 2)
        windows.append(window)
        log.info("zones: extra window at %d ms, %d cues, offset %s, %.1f MiB read so far", start, len(cues),
                 window.offsets.get(ratio), read_bytes / 1048576)
        if window.offsets.get(ratio) is None:
            # No usable cue there (silence, music): this interval stays as is.
            stuck.add((a.start_ms, b.start_ms))
        if read_bytes >= budget_bytes:
            budget_exhausted = True
            break

    windows.sort(key=lambda w: w.start_ms)
    known = [w for w in windows if w.offsets.get(ratio) is not None]
    scaled_aligned = _scaled(aligned, ratio)
    # Zones: runs of neighbouring windows that agree.
    groups: list[list[Window]] = [[known[0]]]
    for window in known[1:]:
        if _agree(groups[-1][-1].offsets[ratio], window.offsets[ratio]):
            groups[-1].append(window)
        else:
            groups.append([window])
    cuts = []
    for left_group, right_group in zip(groups, groups[1:]):
        at, uncertainty = _locate_in_pair(left_group[-1], right_group[0], scaled_aligned, ratio)
        cuts.append(Cut(left_group[-1], right_group[0], at, uncertainty))
    offsets = [int(statistics.median(w.offsets[ratio] for w in group)) for group in groups]
    # Zone boundaries in candidate time: the cut point seen from the left zone.
    bounds = [(cut.at_ms - offsets[i]) / ratio for i, cut in enumerate(cuts)]
    corrected, counts = [], [0] * len(groups)
    for cue in candidate:
        zone = bisect.bisect_right(bounds, cue.start)
        counts[zone] += 1
        start = max(0, round(cue.start * ratio + offsets[zone]))
        end = round(cue.end * ratio + offsets[zone])
        if end > start:
            corrected.append(subs.Cue(start, end, cue.text))
    corrected.sort(key=lambda c: c.start)
    edges = [0] + [cut.at_ms for cut in cuts] + [duration_ms]
    segments = [{"start_ms": edges[i], "end_ms": edges[i + 1], "offset_ms": offsets[i], "cues": counts[i]}
                for i in range(len(groups))]
    unresolved = sum(1 for cut in cuts if cut.right.start_ms - cut.left.end_ms > precision_ms)
    return ZoneResult(ratio, explains, windows, cuts, corrected, segments, read_bytes, budget_exhausted, unresolved)
