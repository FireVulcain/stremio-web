"""Progressive calibration: auto mode with a text reference.

The scene being played comes first: one short window of the reference track
around the player position, read through the Matroska index when the track is
indexed (about 1 KiB per cue). Its offset is applied to the whole file at once.
Then the part still to come, window after window from the position onwards,
with the cuts located on the way (a window halfway between two windows that
disagree, and so on). Then the part already seen, from the position backwards.
A seek moves the priority to the new position: the next window is read there.

Windows are `spacing_ms` apart; two neighbours that agree (same offset, give or
take TOLERANCE_MS plus a small drift per second of distance) are taken as one
zone, and the offset is interpolated between their centres. A drift of
24/23,976 (1 ms per second) thus stays one zone instead of a cut every few
windows. A framerate ratio other than 1 is taken when it explains the windows
with fewer zones (from RATIO_MIN_WINDOWS trusted windows on).

A window offset comes from a scan of every offset of its search range (250 ms
steps, cue starts matched within 300 and 750 ms), then alass within a few
seconds of the best one for precision. It is trusted with enough cues, half of
them matched within 750 ms and a third within 300 ms, and a best score clearly above that of every other
offset 3 s away or more: alass alone, given a wide range and few cues, picks
chance patterns (eye test 1, 90 min: 21 cues, -282 s instead of +114 s). The
first window has no neighbour to bound its search: it scans `first_shift_ms`
around 0, asks for a larger margin (FIRST_MIN_CONTRAST), and widens step by
step (25 s up to 120 s each side of the position) until its offset is trusted.

The caller reads the windows (fetch), publishes the results as they come and
decides at the end whether the zones are good enough (unreliable()).
"""

from __future__ import annotations

import bisect
import logging
import statistics
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import align, subs, zones
from .config import Settings
from .zones import Window

log = logging.getLogger("autosync.progressive")

# Agreement between two windows: zones.TOLERANCE_MS plus this many ms per
# second between their centres (24/23,976 drifts by 1 ms per second).
DRIFT_MS_PER_S = 1.2
SCENE_RADII_MS = (25_000, 30_000, 35_000, 40_000, 45_000, 52_000, 60_000, 75_000, 90_000, 120_000)
SCAN_STEP_MS = 250
# Margin of the best offset over every other one, for the first window (wide
# search, more chance patterns) and for the others (search bounded by a neighbour).
FIRST_MIN_CONTRAST = 0.15
# A cut counts as located when at most this many candidate cues fall in its
# uncertainty interval (a long silence between two lines needs no precision).
CUT_CUES_AT_RISK = 5
MIN_CONTRAST = zones.MIN_CONTRAST
# Share of the window's cues matched within 300 ms. A window that straddles a
# cut gets an offset between the two (eye test 1, 5 to 7 min: 24 % within 300 ms).
MIN_STRICT_MATCH = 0.35
RATIO_MIN_WINDOWS = 3
RATIO_MIN_SPAN_MS = 600_000
# Another ratio on the first window: only with this many cues, and a clear margin
# (eye test 1 at 10 min, 16 cues: 1,25 passed the usual margin by chance).
RATIO_FIRST_MIN_CUES = 25
RATIO_FIRST_MIN_CONTRAST = 0.3
RATIO_MIN_DRIFT_GAIN_MS = 500
# Windows tried from each edge of the video inwards, until one is trusted.
EDGE_TRIES = 3
# A window whose offset differs from its trusted neighbours (a new zone) is
# trusted only if a window next to it confirms that offset: in repetitive
# passages (a song) one window can match a wrong offset well (eye test 1,
# 22 to 25 min: +152 s and +253 s at 65 % within 300 ms, the zone being +110 s).
CONFIRM_SHIFT_MS = 2_000
CONFIRM_MIN_CUES = 5
MAX_WINDOWS = 200
# A seek is a jump of more than this from where the position should be.
SEEK_MS = 5_000

# fetch(start_ms, end_ms) -> (reference cues starting in [start_ms, end_ms) in
# player time, bytes read), or None when the range cannot be read.
Fetch = Callable[[int, int], "tuple[list[subs.Cue], int] | None"]


class Position:
    """Player position, updated by the UI while the job runs."""

    def __init__(self, ms: int = 0, playing: bool = True):
        self._lock = threading.Lock()
        self.ms, self.playing, self.at, self.seeks = max(0, int(ms)), playing, time.monotonic(), 0

    def _now(self) -> int:
        return self.ms + (round((time.monotonic() - self.at) * 1000) if self.playing else 0)

    def update(self, ms: int, playing: bool) -> bool:
        """Record a new position; True when it is a seek."""
        with self._lock:
            seek = abs(int(ms) - self._now()) > SEEK_MS
            self.ms, self.playing, self.at = max(0, int(ms)), playing, time.monotonic()
            if seek:
                self.seeks += 1
            return seek

    def current(self) -> tuple[int, int]:
        """(position in ms, number of seeks so far)."""
        with self._lock:
            return self._now(), self.seeks


@dataclass
class Plan:
    window_ms: int = 60_000
    spacing_ms: int = 360_000
    precision_ms: int = 60_000
    first_shift_ms: int = 600_000
    shift_ms: int = 120_000
    budget_bytes: int = 1 << 62


@dataclass
class Task:
    kind: str  # scene, forward, cut, backward
    start_ms: int
    pair: tuple[Window, Window] | None = None
    ahead: bool = True  # at or after the player position


@dataclass
class Result:
    ratio: float
    windows: list[Window]
    cuts: list[zones.Cut]
    corrected: list[subs.Cue]
    # Corrected (start, end) of every candidate cue, in candidate order.
    timings: list[tuple[int, int]]
    segments: list[dict]
    unresolved: int


@dataclass
class Engine:
    settings: Settings
    candidate: list[subs.Cue]
    aligned: list[subs.Cue]
    duration_ms: int
    fetch: Fetch
    workdir: Path
    plan: Plan = field(default_factory=Plan)
    windows: list[Window] = field(default_factory=list)
    ratio: float = 1.0
    read_bytes: int = 0
    budget_exhausted: bool = False
    stuck: set = field(default_factory=set)
    attempts: list[tuple[int, int]] = field(default_factory=list)
    measured: int = 0

    # ---- reading and measuring ----------------------------------------------

    def _grow(self, window: Window, start: int, end: int) -> bool:
        """Read what the window lacks to cover [start, end)."""
        start, end = max(0, start), min(self.duration_ms, end)
        if window.length_ms == 0:
            parts = [(start, end)]
            window.start_ms = start
        else:
            parts = [(start, window.start_ms), (window.end_ms, end)]
        for a, b in parts:
            if b <= a:
                continue
            if self.read_bytes >= self.plan.budget_bytes:
                self.budget_exhausted = True
                return False
            fetched = self.fetch(a, b)
            if fetched is None:
                return False
            cues, size = fetched
            self.read_bytes += size
            window.cues.extend(cues)
        window.cues.sort(key=lambda cue: cue.start)
        new_start = min(start, window.start_ms)
        window.length_ms = max(end, window.end_ms) - new_start
        window.start_ms = new_start
        return True

    def _anchor(self, start: int, end: int) -> tuple[int, int]:
        """(around, max shift) for the offset search of a window over [start, end)."""
        trusted = self.trusted()
        if not trusted:
            return 0, self.plan.first_shift_ms
        centre = (start + end) // 2
        left = [w for w in trusted if _centre(w) <= centre]
        right = [w for w in trusted if _centre(w) > centre]
        if left and right:
            a, b = left[-1].offsets[self.ratio], right[0].offsets[self.ratio]
            return (a + b) // 2, self.plan.shift_ms + abs(a - b) // 2
        nearest = left[-1] if left else right[0]
        return nearest.offsets[self.ratio], self.plan.shift_ms

    def _measure(self, window: Window, ratio: float | None = None, anchor: tuple[int, int] | None = None) -> int | None:
        ratio = self.ratio if ratio is None else ratio
        first = anchor is None and not self.trusted()
        around, shift = anchor or self._anchor(window.start_ms, window.end_ms)
        window.offsets[ratio], window.match[ratio] = None, None
        if len(window.cues) < zones.MIN_WINDOW_CUES:
            return None
        base = sorted(round(c.start * ratio) for c in self.aligned)
        found = scan(window.cues, base, around, shift)
        if found is None:
            return None
        offset, contrast = found
        starts = [b + offset for b in base]
        window.match[ratio] = round(zones._match_rate(window.cues, starts), 3)
        reliable = zones._match_rate(window.cues, starts, zones.RELIABLE_MS)
        strict = window.match[ratio]
        if (reliable < zones.MIN_MATCH_RATE or strict < MIN_STRICT_MATCH
                or contrast < (FIRST_MIN_CONTRAST if first else MIN_CONTRAST)):
            log.info("window %d-%d ms: best offset %d, contrast %.2f, %.0f%% within 750 ms: not trusted",
                     window.start_ms, window.end_ms, offset, contrast, reliable * 100)
            return None
        # alass for precision, within a few seconds of the scan.
        self.measured += 1
        zones.window_offset(self.settings, window, self.aligned, ratio, self.workdir, f"p{self.measured}", offset,
                            zones.REFINE_SHIFT_MS)
        refined = window.offsets.get(ratio)
        if refined is None or abs(refined - offset) > 1_000 or (window.match.get(ratio) or 0) < MIN_STRICT_MATCH:
            # alass sees another offset (or none) near the scan's: not trusted.
            log.info("window %d-%d ms: scan %d, alass %s: not trusted", window.start_ms, window.end_ms, offset, refined)
            window.offsets[ratio] = None
        return window.offsets[ratio]

    def _first_ratio(self, window: Window) -> bool:
        """First window, nothing trusted at the current ratio: another framerate
        ratio may explain it (25/23,976 drifts by 2,5 s a minute, enough to blur a
        one-minute window at ratio 1). Taken if exactly one ratio is trusted, or
        the one with the clearest margin."""
        if self.trusted() or len(window.cues) < RATIO_FIRST_MIN_CUES:
            return False
        found = []
        for ratio in align.CANDIDATE_RATIOS:
            if ratio == self.ratio:
                continue
            base = sorted(round(c.start * ratio) for c in self.aligned)
            result = scan(window.cues, base, 0, self.plan.first_shift_ms) if len(window.cues) >= zones.MIN_WINDOW_CUES else None
            if result is not None and result[1] >= RATIO_FIRST_MIN_CONTRAST:
                found.append((result[1], ratio))
        for _, ratio in sorted(found, reverse=True)[:2]:
            if self._measure(window, ratio) is not None:
                log.info("first window: ratio %s", ratio)
                self.ratio = ratio
                return True
        return False

    def scene(self, position_ms: int) -> Window:
        """A window around the position, widened until its offset is trusted."""
        p = max(0, min(position_ms, self.duration_ms))
        window = Window(p, 0, [], added=True)
        for radius in SCENE_RADII_MS:
            if not self._grow(window, p - radius, p + radius):
                break
            if self._measure(window) is not None:
                break
            if self._first_ratio(window):
                break
        if window.length_ms == 0:
            # Unreadable: kept as explored, so that it is not read again.
            window.start_ms, window.length_ms = max(0, p - SCENE_RADII_MS[0]), 2 * SCENE_RADII_MS[0]
        self._keep(window)
        if window.offsets.get(self.ratio) is None:
            self.attempts.append((window.start_ms, window.end_ms))
        log.info("scene at %d ms: window %d-%d ms, %d cues, offset %s", p, window.start_ms, window.end_ms,
                 len(window.cues), window.offsets.get(self.ratio))
        return window

    def window(self, start_ms: int) -> Window:
        """A window of window_ms from start_ms, doubled once if its offset is not trusted."""
        length = self.plan.window_ms
        start = max(0, min(start_ms, self.duration_ms - length))
        window = Window(start, 0, [], added=True)
        if self._grow(window, start, start + length) and self._measure(window) is None:
            if window.end_ms < self.duration_ms and self._grow(window, start, start + 2 * length):
                if self._measure(window) is None:
                    self._first_ratio(window)
        if window.length_ms == 0:
            window.start_ms, window.length_ms = start, min(length, self.duration_ms - start)
        self._keep(window)
        log.info("window %d-%d ms: %d cues, offset %s, ratio %s", window.start_ms, window.end_ms, len(window.cues),
                 window.offsets.get(self.ratio), self.ratio)
        return window

    def _keep(self, window: Window) -> None:
        if window.length_ms > 0:
            self.windows.append(window)
            self.windows.sort(key=lambda w: w.start_ms)

    # ---- zones ---------------------------------------------------------------

    def trusted(self, ratio: float | None = None) -> list[Window]:
        ratio = self.ratio if ratio is None else ratio
        return [w for w in self.windows if w.offsets.get(ratio) is not None]

    def _offset_at(self, window: Window, ratio: float) -> int | None:
        if ratio in window.offsets:
            return window.offsets[ratio]
        for measured, offset in window.offsets.items():
            if offset is not None:
                return zones._projected(window, measured, ratio)
        return None

    def agree(self, a: Window, b: Window, ratio: float | None = None) -> bool:
        ratio = self.ratio if ratio is None else ratio
        oa, ob = self._offset_at(a, ratio), self._offset_at(b, ratio)
        if oa is None or ob is None:
            return False
        return abs(oa - ob) <= zones.TOLERANCE_MS + DRIFT_MS_PER_S * abs(_centre(a) - _centre(b)) / 1000

    def _groups(self, windows: list[Window], ratio: float) -> list[list[Window]]:
        groups: list[list[Window]] = []
        for window in windows:
            if groups and self.agree(groups[-1][-1], window, ratio):
                groups[-1].append(window)
            else:
                groups.append([window])
        return groups

    def choose_ratio(self) -> bool:
        """Take the ratio that explains the trusted windows best: at most half
        the zones of the current one, or as many zones with clearly less drift
        inside them (RATIO_MIN_DRIFT_GAIN_MS over the zones, the windows spanning
        RATIO_MIN_SPAN_MS at least). True when it changed; the windows are then
        measured again at that ratio. Half, not just fewer: with a few windows
        and real cuts, some ratio often saves one zone by chance (eye test 1 at
        90 min: 25/24 for 3 windows around two cuts)."""
        known = [w for w in self.windows if any(o is not None for o in w.offsets.values())]
        if len(known) < RATIO_MIN_WINDOWS or known[-1].end_ms - known[0].start_ms < RATIO_MIN_SPAN_MS:
            return False

        def score(ratio: float) -> tuple[int, int]:
            offsets = [self._offset_at(w, ratio) for w in known]
            usable = [w for w, o in zip(known, offsets) if o is not None]
            groups = self._groups(usable, ratio)
            drift = sum(max(o) - min(o) for o in ([self._offset_at(w, ratio) for w in g] for g in groups))
            return len(groups) + len(known) - len(usable), drift

        current = score(self.ratio)
        scores = {ratio: score(ratio) for ratio in align.CANDIDATE_RATIOS}
        best = min(scores, key=lambda ratio: (scores[ratio][0], scores[ratio][1] // RATIO_MIN_DRIFT_GAIN_MS,
                                              abs(ratio - 1)))
        zones_won = scores[best][0] * 2 <= current[0]
        drift_won = scores[best][0] <= current[0] and scores[best][1] + RATIO_MIN_DRIFT_GAIN_MS <= current[1]
        if best == self.ratio or not (zones_won or drift_won):
            return False
        for window in known:
            around = self._offset_at(window, best)
            if around is not None:
                self._measure(window, best, (around, zones.REFINE_SHIFT_MS))
        trusted = self.trusted(best)
        if len(trusted) * 2 < len(known) or len(self._groups(trusted, best)) > current[0]:
            log.info("progressive: ratio %s not kept after measuring (%d/%d windows trusted)", best, len(trusted),
                     len(known))
            return False
        log.info("progressive: ratio %s -> %s (zones and drift %s instead of %s over %d windows)", self.ratio, best,
                 scores[best], current, len(known))
        self.ratio = best
        return True

    # ---- cuts -------------------------------------------------------------------

    def _between(self, a: Window, b: Window) -> list[Window]:
        return [w for w in self.windows if w is not a and w is not b and w.end_ms > a.end_ms and w.start_ms < b.start_ms]

    def _locate(self, a: Window, b: Window) -> tuple[int, int, bool]:
        """Cut position between trusted windows a and b that disagree, its
        uncertainty, and whether it is confirmed.

        Every reference cue of a, b and the windows read between them says which
        offset it matches, if only one (a trusted window may overlap the cut by a
        few cues: episode test, 26,8 min window, cut at 27 min). The cut goes where
        the fewest cues are on the wrong side; it is bounded by runs of two cues
        or more on each side, so that a chance match does not fake a precise
        location. Confirmed: on each side of the cut, 2 of the 3 nearest cues fit
        that side (cues of a and b that match neither offset count for their
        window). Cues of the windows between that match neither offset, next to
        the cut, point to a zone not seen yet (eye test 1: +134 s from 96 to
        100 min, between +114 s and +148 s)."""
        base = sorted(round(c.start * self.ratio) for c in self.aligned)
        oa, ob = a.offsets[self.ratio], b.offsets[self.ratio]
        own: dict[tuple[int, str], int] = {}
        default: dict[tuple[int, str], int] = {}
        for window, fallback in [(w, 0) for w in self._between(a, b)] + [(a, -1), (b, 1)]:
            for cue in window.cues:
                if not a.start_ms <= cue.start < b.end_ms:
                    continue
                in_a = _near(base, cue.start - oa, zones.MATCH_MS)
                in_b = _near(base, cue.start - ob, zones.MATCH_MS)
                key = (cue.start, cue.text)
                own[key] = 0 if in_a == in_b else (-1 if in_a else 1)
                default[key] = own[key] or fallback or default.get(key, 0)
        keys = sorted(own)
        side = [own[k] for k in keys]
        # Split k: keys[:k] on a's side, keys[k:] on b's.
        best_k, best_errors = 0, None
        errors = sum(1 for v in side if v == -1)
        for k in range(len(keys) + 1):
            if best_errors is None or errors < best_errors:
                best_k, best_errors = k, errors
            if k < len(keys):
                errors += (side[k] == 1) - (side[k] == -1)
        low, high = a.start_ms, b.end_ms
        run = [k for k in keys[:best_k] if own[k] != 0]
        for i in range(len(run) - 1, 0, -1):
            if own[run[i]] == -1 and own[run[i - 1]] == -1:
                low = run[i][0]
                break
        run = [k for k in keys[best_k:] if own[k] != 0]
        for i in range(len(run) - 1):
            if own[run[i]] == 1 and own[run[i + 1]] == 1:
                high = run[i][0]
                break
        if high < low:
            low, high = a.end_ms, b.start_ms
        weighted = [default[k] for k in keys]
        before, after = weighted[max(0, best_k - 3):best_k], weighted[best_k:best_k + 3]
        confirmed = sum(v == -1 for v in before) >= min(2, len(before)) and             sum(v == 1 for v in after) >= min(2, len(after))
        return (low + high) // 2, max(2_000, (high - low) // 2), confirmed

    def at_risk(self, a: Window, b: Window, at: int, uncertainty: int) -> int:
        """Candidate cues whose side changes when the cut moves within its
        uncertainty interval (the zone boundary is taken with a's offset)."""
        low, high = at - uncertainty, at + uncertainty
        oa = a.offsets[self.ratio]
        return sum(1 for cue in self.aligned if low <= cue.start * self.ratio + oa <= high)

    def _open_gap(self, a: Window, b: Window) -> tuple[int, int] | None:
        """Largest stretch between a and b that no window covers, if the cut is
        not located well enough yet and that stretch is wide enough."""
        at, uncertainty, confirmed = self._locate(a, b)
        if confirmed and (2 * uncertainty <= self.plan.precision_ms
                          or self.at_risk(a, b, at, uncertainty) <= CUT_CUES_AT_RISK):
            return None
        edges = [a.end_ms] + [x for w in sorted(self._between(a, b), key=lambda w: w.start_ms)
                              for x in (w.start_ms, w.end_ms)] + [b.start_ms]
        gaps = [(edges[i], edges[i + 1]) for i in range(0, len(edges) - 1, 2) if edges[i + 1] - edges[i] > 0]
        if not gaps:
            return None
        gap = max(gaps, key=lambda g: g[1] - g[0])
        return gap if gap[1] - gap[0] > self.plan.precision_ms // 2 else None

    # ---- what to read next -----------------------------------------------------

    def _covered(self, p: int, trusted: list[Window]) -> bool:
        half = self.plan.spacing_ms // 2
        for a, b in zip(trusted, trusted[1:]):
            if a.end_ms <= p <= b.start_ms:
                return self.agree(a, b) or p - a.end_ms <= half or b.start_ms - p <= half
        return any(w.start_ms - half <= p <= w.end_ms + half for w in trusted)

    def next_task(self, p: int) -> Task | None:
        """The next window to read for a player at position p, or None when done."""
        if len(self.windows) >= MAX_WINDOWS or self.budget_exhausted:
            return None
        trusted = self.trusted()
        half = self.plan.spacing_ms // 2
        tried = any(a - half <= p <= b + half for a, b in self.attempts)
        if not self._covered(p, trusted) and not tried:
            return Task("scene", p)
        length, spacing = self.plan.window_ms, self.plan.spacing_ms
        forward: list[tuple[int, Task]] = []
        backward: list[tuple[int, Task]] = []
        for a, b in zip(trusted, trusted[1:]):
            if self.agree(a, b):
                continue
            gap = self._open_gap(a, b)
            if gap is None:
                continue
            start = max(gap[0], (gap[0] + gap[1] - length) // 2)
            if b.start_ms > p:
                forward.append((max(a.end_ms, p), Task("cut", start, (a, b))))
            else:
                backward.append((-b.start_ms, Task("cut", start, (a, b), ahead=False)))
        spans = [(0, 0)] + [(w.start_ms, w.end_ms) for w in self.windows] + [(self.duration_ms, self.duration_ms)]
        last = len(spans) - 2
        for k, ((_, gap_start), (gap_end, _)) in enumerate(zip(spans, spans[1:])):
            gap = gap_end - gap_start
            edge = k == 0 or k == last
            if gap <= 0 or not (gap > spacing or (edge and gap > half)):
                continue
            if ((gap_start + gap_end) // 2 >= p and k != 0) or k == last:
                # Ahead of the player (or the end of the video): from the left neighbour.
                start = gap_start + spacing if gap > spacing else gap_end - length
                if start + length > gap_end:
                    start = gap_end - length if k == last else (gap_start + gap_end - length) // 2
                forward.append((max(gap_start, p), Task("forward", start)))
            else:
                start = gap_end - spacing - length if gap > spacing else gap_start
                if start < gap_start:
                    start = gap_start if k == 0 else (gap_start + gap_end - length) // 2
                backward.append((-gap_end, Task("backward", max(0, start), ahead=False)))
        if trusted:
            # Edges: the first and last windows may fall on credits or music;
            # try inwards until one is trusted.
            for edge_windows, gap_side in (([w for w in self.windows if w.end_ms <= trusted[0].start_ms], "head"),
                                           ([w for w in self.windows if w.start_ms >= trusted[-1].end_ms], "tail")):
                if not edge_windows or len(edge_windows) >= EDGE_TRIES + 1:
                    continue
                low = 0 if gap_side == "head" else trusted[-1].end_ms
                high = trusted[0].start_ms if gap_side == "head" else self.duration_ms
                edges = [low] + [x for w in edge_windows for x in (w.start_ms, w.end_ms)] + [high]
                free = [(edges[i], edges[i + 1]) for i in range(0, len(edges) - 1, 2)
                        if edges[i + 1] - edges[i] >= length]
                if not free or len(edge_windows) >= EDGE_TRIES:
                    continue
                a, b = free[0] if gap_side == "head" else free[-1]
                start = a if gap_side == "head" else b - length
                task = Task("forward" if gap_side == "tail" else "backward", start, ahead=gap_side == "tail")
                (forward if task.ahead else backward).append((start if task.ahead else -start - length, task))
        if forward:
            return min(forward, key=lambda item: item[0])[1]
        if backward:
            return min(backward, key=lambda item: item[0])[1]
        return None

    def run_task(self, task: Task) -> Window:
        if task.kind == "scene":
            return self.scene(task.start_ms)
        window = self.window(task.start_ms)
        self._confirm(window)
        return window

    def _confirm(self, window: Window) -> None:
        """A trusted window that starts a new zone keeps its offset only if a
        window next to it gives the same: one already read (untrusted so far),
        else a new one after it, then before it, each doubled if it has too few
        cues."""
        offset = window.offsets.get(self.ratio)
        if offset is None:
            return
        others = [w for w in self.trusted() if w is not window]
        left = [w for w in others if w.start_ms < window.start_ms]
        right = [w for w in others if w.start_ms > window.start_ms]
        neighbours = ([left[-1]] if left else []) + ([right[0]] if right else [])
        if not neighbours or any(self.agree(window, w) for w in neighbours):
            return
        reach = self.plan.spacing_ms // 2
        nearby = [w for w in self.windows if w is not window and w.offsets.get(self.ratio) is None
                  and w.cues and w.start_ms < window.end_ms + reach and w.end_ms > window.start_ms - reach]
        for other in sorted(nearby, key=lambda w: abs(_centre(w) - _centre(window))):
            if self._supports(other, offset):
                return
        length = self.plan.window_ms
        for start in (window.end_ms, window.start_ms - length):
            if start < 0 or start + length > self.duration_ms:
                continue
            check = Window(start, 0, [], added=True)
            ok = False
            if self._grow(check, start, start + length):
                ok = self._supports(check, offset)
                if not ok and len(check.cues) < CONFIRM_MIN_CUES:
                    wider = (start, start + 2 * length) if start >= window.end_ms else (start - length, start + length)
                    if wider[0] >= 0 and wider[1] <= self.duration_ms and self._grow(check, *wider):
                        ok = self._supports(check, offset)
            if check.length_ms:
                self._keep(check)
            if ok:
                return
        log.info("window %d-%d ms: new zone at %d ms not confirmed next to it: not trusted", window.start_ms,
                 window.end_ms, offset)
        window.offsets[self.ratio] = None

    def _supports(self, window: Window, offset: int) -> bool:
        """The window's cues fit `offset` (give or take CONFIRM_SHIFT_MS): enough
        cues, half matched within 750 ms and a third within 300 ms at the best
        offset of that small range."""
        if len(window.cues) < CONFIRM_MIN_CUES:
            return False
        base = sorted(round(c.start * self.ratio) for c in self.aligned)
        best = max(range(offset - CONFIRM_SHIFT_MS, offset + CONFIRM_SHIFT_MS + 1, SCAN_STEP_MS),
                   key=lambda o: zones._score(window.cues, [b + o for b in base]))
        starts = [b + best for b in base]
        return (zones._match_rate(window.cues, starts, zones.RELIABLE_MS) >= zones.MIN_MATCH_RATE
                and zones._match_rate(window.cues, starts) >= MIN_STRICT_MATCH)

    # ---- result ----------------------------------------------------------------

    def result(self) -> Result | None:
        trusted = self.trusted()
        if not trusted:
            return None
        ratio = self.ratio
        groups = self._groups(trusted, ratio)
        cuts, unresolved = [], 0
        for left, right in zip(groups, groups[1:]):
            at, uncertainty, _ = self._locate(left[-1], right[0])
            cuts.append(zones.Cut(left[-1], right[0], at, uncertainty))
            # Not located, and windows were left unread (stopped early), or
            # located loosely with cues at stake.
            if self._open_gap(left[-1], right[0]) is not None or (
                    2 * uncertainty > self.plan.precision_ms
                    and self.at_risk(left[-1], right[0], at, uncertainty) > CUT_CUES_AT_RISK):
                unresolved += 1
        # Zone boundaries and window centres in candidate time.
        bounds = [(cut.at_ms - cut.left.offsets[ratio]) / ratio for cut in cuts]
        points = [[((_centre(w) - w.offsets[ratio]) / ratio, w.offsets[ratio]) for w in group] for group in groups]
        timings, counts = [], [0] * len(groups)
        for cue in self.candidate:
            zone = bisect.bisect_right(bounds, cue.start)
            counts[zone] += 1
            offset = _interpolate(points[zone], cue.start)
            timings.append((max(0, round(cue.start * ratio + offset)), round(cue.end * ratio + offset)))
        corrected = sorted((subs.Cue(s, e, cue.text) for (s, e), cue in zip(timings, self.candidate) if e > s),
                           key=lambda cue: cue.start)
        edges = [0] + [cut.at_ms for cut in cuts] + [self.duration_ms]
        segments = [{"start_ms": edges[i], "end_ms": edges[i + 1],
                     "offset_ms": int(statistics.median(w.offsets[ratio] for w in group)), "cues": counts[i]}
                    for i, group in enumerate(groups)]
        return Result(ratio, list(self.windows), cuts, corrected, timings, segments, unresolved)

    def unreliable(self, result: Result | None) -> list[str]:
        """Reasons not to keep the zones as the final result."""
        if result is None:
            return ["noTrustedWindow"]
        issues = []
        if result.unresolved:
            issues.append("cutImprecise")
        usable = [w for w in self.windows if len(w.cues) >= zones.MIN_WINDOW_CUES]
        if len(self.trusted()) < 2 or len(self.trusted()) < len(usable) / 2:
            issues.append("fewTrusted")
        if self.budget_exhausted:
            issues.append("budget")
        return issues


def scan(reference: list[subs.Cue], base: list[int], around: int, shift: int) -> tuple[int, float] | None:
    """(best offset, contrast) over [around - shift, around + shift] in SCAN_STEP_MS
    steps, with zones._score (share of reference cues with a candidate start
    within 300 ms, plus within 750 ms). base: candidate starts (sorted, scaled).
    The contrast is the best score minus the best score of the offsets 3 s away
    or more. Each reference cue adds 1 to every offset that brings a candidate
    start within the tolerance (intervals on the offset grid, merged per cue)."""
    lo = reference[0].start - around - shift - zones.RELIABLE_MS
    hi = reference[-1].start - around + shift + zones.RELIABLE_MS
    near = base[bisect.bisect_left(base, lo):bisect.bisect_right(base, hi)]
    if len(near) < zones.MIN_WINDOW_CUES:
        return None
    first = around - shift
    bins = 2 * shift // SCAN_STEP_MS + 1
    total = [0.0] * (bins + 1)
    for tolerance in (zones.MATCH_MS, zones.RELIABLE_MS):
        for cue in reference:
            # Offsets o with |c + o - cue.start| <= tolerance, as bin ranges.
            spans = []
            k = bisect.bisect_left(near, cue.start - around - shift - tolerance)
            while k < len(near) and near[k] <= cue.start - first + tolerance:
                d = cue.start - near[k]
                a = max(0, -(-(d - tolerance - first) // SCAN_STEP_MS))
                b = min(bins - 1, (d + tolerance - first) // SCAN_STEP_MS)
                if a <= b:
                    spans.append((a, b))
                k += 1
            ranges: list[list[int]] = []
            for a, b in sorted(spans):
                if ranges and a <= ranges[-1][1] + 1:
                    ranges[-1][1] = max(ranges[-1][1], b)
                else:
                    ranges.append([a, b])
            for a, b in ranges:
                total[a] += 1
                total[b + 1] -= 1
    scores, running = [], 0.0
    for i in range(bins):
        running += total[i]
        scores.append(running / len(reference))
    best_bin = max(range(bins), key=lambda i: scores[i])
    exclude = zones.CONTRAST_EXCLUDE_MS // SCAN_STEP_MS
    others = [scores[i] for i in range(bins) if abs(i - best_bin) >= exclude]
    return first + best_bin * SCAN_STEP_MS, scores[best_bin] - (max(others) if others else 0.0)


def _near(sorted_values: list[int], value: int, tolerance: int) -> bool:
    i = bisect.bisect_left(sorted_values, value - tolerance)
    return i < len(sorted_values) and sorted_values[i] <= value + tolerance


def _centre(window: Window) -> int:
    return window.start_ms + window.length_ms // 2


def _interpolate(points: list[tuple[float, int]], at: float) -> float:
    """Offset at candidate time `at`: linear between window centres, constant outside."""
    if at <= points[0][0]:
        return points[0][1]
    if at >= points[-1][0]:
        return points[-1][1]
    i = bisect.bisect_right([p[0] for p in points], at)
    (x0, y0), (x1, y1) = points[i - 1], points[i]
    return y0 + (y1 - y0) * (at - x0) / (x1 - x0) if x1 > x0 else y0


def moved(before: list[tuple[int, int]] | None, after: list[tuple[int, int]], tolerance_ms: int = 50) -> list[int]:
    """Corrected starts (after) of the cues that moved by more than tolerance_ms."""
    if before is None or len(before) != len(after):
        return [start for start, _ in after]
    return [a[0] for a, b in zip(after, before) if abs(a[0] - b[0]) > tolerance_ms or abs(a[1] - b[1]) > tolerance_ms]
