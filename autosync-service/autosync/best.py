"""Best French subtitle: sync every candidate on one reference, keep the best.

The UI sends the French subtitles the addons offer (OpenSubtitles first, then
the other addons in their order). Each one is downloaded (cached per video),
synchronized like the auto mode does, and scored AFTER correction:

a. match: share of corrected cues whose start falls within 750 ms of a
   reference cue (text reference) or of a sound onset (audio fallback);
b. simplicity of the correction: offset only, then offset and framerate ratio,
   then zones with cuts;
c. coverage: share of reference cues that have a candidate cue within 3 s
   (holes, early end); a candidate with fewer than a quarter of the cues of the
   reference is a forced track. Below `best_recall_ok`, the missing coverage is
   taken off the score;
d. on a tie: the candidate that needed no correction, then the addon order.

score = match - max(0, best_recall_ok - coverage) - 0.3 if forced. Candidates
within `best_tie` of the best score are tied on (a) and ranked by (b), then by
(c) in steps of 5 %, then (d).

The reference is read once for all candidates: the probe and the reader are
shared (index_state), the timings come from the Matroska Cues when they have
durations (no request at all), and otherwise the windows read for the first
candidate are the only ones the others see (index_state["frozen"]). A text
candidate that already falls on the reference without correction (match at
least `best_early_match`, coverage fine) ends the search: no more downloads.
"""

from __future__ import annotations

import bisect
import dataclasses
import logging
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import align, media, mkvindex, subs
from .config import Settings
from .pipeline import (MAX_ALIGN_CUE_MS, Progress, SyncError, SyncRequest, VideoSource, _index_read, _indexed,
                       _prepare_candidate, _to_player_time, run_sync)
from .progressive import Position

log = logging.getLogger("autosync.best")

MATCH_MS = 750
COVER_MS = 3_000
FORCED_SHARE = 0.25
FORCED_PENALTY = 0.3
ALREADY_OFFSET_MS = 200
COVER_STEP = 0.05
SIMPLICITY_LABELS = ("décalage seul", "décalage et framerate", "zones avec coupures")


@dataclass
class Candidate:
    index: int  # rank in the UI list (OpenSubtitles first, then the addon order)
    url: str
    label: str = ""
    origin: str = ""
    lang: str = ""


@dataclass
class Outcome:
    candidate: Candidate
    error: str | None = None
    cues: list[subs.Cue] = field(default_factory=list, repr=False)
    corrected: list[subs.Cue] = field(default_factory=list, repr=False)
    srt: str | None = field(default=None, repr=False)
    report: dict | None = field(default=None, repr=False)
    early: bool = False  # already on the reference without correction: kept as is
    match: float = 0.0
    coverage: float = 0.0
    forced: bool = False
    simplicity: int = 0
    already: bool = False
    score: float = 0.0

    def to_dict(self) -> dict:
        data = {"index": self.candidate.index, "origin": self.candidate.origin, "lang": self.candidate.lang,
                "label": self.candidate.label[:120]}
        if self.error:
            data["error"] = self.error
            return data
        correction = (self.report or {}).get("correction") or {}
        data.update(score=round(self.score, 3), match=round(self.match, 3), coverage=round(self.coverage, 3),
                    forced=self.forced, simplicity=self.simplicity, simplicityLabel=SIMPLICITY_LABELS[self.simplicity],
                    already=self.already, early=self.early, cues=len(self.cues),
                    offsetMs=correction.get("offsetMs", 0), ratio=correction.get("ratio", 1.0),
                    splits=correction.get("splits", 0))
        return data


class Skipped(Exception):
    """Automatic trigger on a video where it does not run (not indexed, audio)."""


def _near(sorted_points: list[int], value: int, within: int) -> bool:
    i = bisect.bisect_left(sorted_points, value - within)
    return i < len(sorted_points) and sorted_points[i] <= value + within


def _inside(ranges: list[tuple[int, int]], value: int) -> bool:
    return any(a <= value < b for a, b in ranges)


def score(cues: list[subs.Cue], reference: list[int], covered: list[tuple[int, int]],
          max_cues: int | None = None, duration_ms: int | None = None) -> tuple[float, float, bool]:
    """(match, coverage, forced) of `cues` against reference starts (sorted).

    Text reference: coverage is the share of reference points with a cue
    within 3 s. Audio (max_cues given: the reference points are sound onsets,
    any noise included): coverage is the cue count against the fullest
    candidate, times the share of the video the cues reach."""
    kept = [c for c in cues if c.end - c.start <= MAX_ALIGN_CUE_MS and _inside(covered, c.start)]
    points = [p for p in reference if _inside(covered, p)]
    if not kept or not points:
        return 0.0, 0.0, True
    match = sum(_near(points, c.start, MATCH_MS) for c in kept) / len(kept)
    starts = sorted(c.start for c in kept)
    if max_cues is None:
        coverage = sum(_near(starts, p, COVER_MS) for p in points) / len(points)
        forced = len(kept) < FORCED_SHARE * len(points)
    else:
        reach = min(1.0, starts[-1] / (0.9 * duration_ms)) if duration_ms else 1.0
        coverage = min(1.0, len(kept) / (0.8 * max_cues)) * reach
        forced = len(kept) < FORCED_SHARE * max_cues
    return match, coverage, forced


def simplicity(correction: dict) -> int:
    if len(correction.get("segments") or []) > 1 or correction.get("splits"):
        return 2
    if abs(correction.get("ratio", 1.0) - 1) >= align.RATIO_TOLERANCE:
        return 1
    return 0


def rank(outcomes: list[Outcome], settings: Settings) -> list[Outcome]:
    """Scored outcomes, best first (see the module docstring)."""
    scored = [o for o in outcomes if o.error is None]
    if not scored:
        return []
    top = max(o.score for o in scored)
    tied = [o for o in scored if o.score >= top - settings.best_tie]
    rest = [o for o in scored if o not in tied]
    tied.sort(key=lambda o: (o.simplicity, -round(o.coverage / COVER_STEP), not o.already, o.candidate.index))
    rest.sort(key=lambda o: (-o.score, o.candidate.index))
    return tied + rest


def _onsets(settings: Settings, wav: Path) -> list[int]:
    run = subprocess.run([settings.ffmpeg, "-hide_banner", "-nostats", "-i", str(wav), "-af",
                          "silencedetect=noise=-35dB:d=0.15", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace", timeout=settings.timeout_window_s)
    return [round(float(m) * 1000) for m in re.findall(r"silence_end: ([\d.]+)", run.stderr)]


def _audio_reference(settings: Settings, base: SyncRequest, reference_cache: Path, report: dict
                     ) -> tuple[list[int], list[tuple[int, int]]]:
    """Sound onsets of the audio windows the first candidate used (cached wavs)."""
    stage = report.get("stage") or ""
    if stage == "full":
        request = dataclasses.replace(base, mode="full")
    else:
        minutes = float(stage.split("-", 1)[1].replace(",", ".")) if stage.startswith("samples-") else None
        request = dataclasses.replace(base, mode="samples", sample_minutes=minutes)
    key = request.reference_key()
    windows = report.get("windows") or [{"startMs": 0, "durationMs": None}]
    points, covered = [], []
    for number, window in enumerate(windows, start=1):
        wavs = sorted(reference_cache.glob(f"{key}-a*-{number}.wav"))
        if not wavs:
            continue
        start = window["startMs"]
        found = _onsets(settings, wavs[0])
        points.extend(start + p for p in found)
        length = window["durationMs"] or (max(found) + 1 if found else 0)
        covered.append((start, start + length))
    return sorted(points), covered


def run_best(settings: Settings, video: VideoSource, candidates: list[Candidate], workdir: Path,
             reference_cache: Path, download: Callable[[str], bytes], progress: Progress,
             position: Position | None = None, audio: dict | None = None, trigger: str = "click"
             ) -> tuple[dict, str | None]:
    """Report of the search, and the SRT of the winner (None when the winner is
    kept as it is: already on the reference without correction)."""
    started = time.monotonic()
    reference_cache.mkdir(parents=True, exist_ok=True)
    state: dict = {"cache_dir": reference_cache}
    base = SyncRequest(video=video, subtitle=b"", mode="auto", audio=audio, position=position,
                       index_state=state).resolved(settings)
    try:
        progress("Meilleur FR : analyse de la vidéo")
        probe = media.probe(settings, video.url, video.allow_file)
        state["probe"] = probe
        track = media.choose_reference_track(probe.subtitles, None)
        indexed = _indexed(settings, base, track) if track is not None else None
        timings = indexed is not None and settings.index_timings_only and \
            mkvindex.timings(indexed[1], indexed[2], 0, 1) is not None
        kind = "timings" if timings else "blocks" if indexed is not None else "ffmpeg" if track is not None else \
            "audio" if probe.audio else None
        if kind is None:
            raise SyncError("Ni piste de sous-titres texte ni piste audio dans la vidéo.")
        if trigger == "auto" and kind != "timings":
            reasons = {"blocks": "index sans durées", "ffmpeg": "piste non indexée", "audio": "repli audio"}
            raise Skipped(reasons[kind])
        # After a change of source (UI "switch"): like a click, except the audio
        # fallback, which only runs on an explicit click.
        if trigger == "switch" and kind == "audio":
            raise Skipped("repli audio")
        duration = probe.duration_ms
        reference: list[int] = []
        covered: list[tuple[int, int]] = []
        if kind == "timings":
            cues, _ = _index_read(settings, base, indexed, None, None)
            reference = sorted(c.start for c in _to_player_time(cues, probe.start_ms))
            covered = [(-10 ** 9, 10 ** 12)]
        limit = min(len(candidates), settings.best_max_candidates_cap)
        outcomes: list[Outcome] = []
        for number, candidate in enumerate(candidates[:limit], start=1):
            outcome = Outcome(candidate)
            outcomes.append(outcome)
            where = workdir / f"c{number}"
            where.mkdir(parents=True, exist_ok=True)
            progress(f"Meilleur FR : candidat {number}/{limit} ({candidate.origin or 'addon'})")
            try:
                data = download(candidate.url)
                request = dataclasses.replace(base, subtitle=data, subtitle_name=candidate.label or f"candidat {number}")
                outcome.cues = _prepare_candidate(settings, request, where)
                if kind == "timings":
                    match, coverage, forced = score(outcome.cues, reference, covered)
                    if match >= settings.best_early_match and coverage >= settings.best_recall_ok and not forced:
                        outcome.early = True
                        outcome.corrected = outcome.cues
                        log.info("candidate %d already on the reference (match %.2f, coverage %.2f): search stops",
                                 number, match, coverage)
                        break
                report, srt = run_sync(settings, request, where, reference_cache)
                outcome.report, outcome.srt = report, srt
                outcome.corrected = subs.parse_srt(srt)
            except SyncError as error:
                outcome.error = str(error)
                log.info("candidate %d (%s): %s", number, candidate.origin, error)
            finally:
                # The windows read for the first candidate are all the others see:
                # no request to the server per candidate (blocks or ffmpeg path).
                if kind in ("blocks", "ffmpeg") and any(o.report for o in outcomes):
                    state["frozen"] = True
        if kind in ("blocks", "ffmpeg"):
            reference = sorted(c.start for c in state.get("refCues", {}).values())
            covered = list(state.get("covered", []))
        elif kind == "audio":
            first = next((o for o in outcomes if o.report), None)
            if first is not None:
                reference, covered = _audio_reference(settings, base, reference_cache, first.report)
        max_cues = max((len(o.cues) for o in outcomes if o.error is None), default=0) if kind == "audio" else None
        for outcome in outcomes:
            if outcome.error:
                continue
            outcome.match, outcome.coverage, outcome.forced = score(outcome.corrected, reference, covered, max_cues,
                                                                     duration)
            correction = (outcome.report or {}).get("correction") or {}
            outcome.simplicity = simplicity(correction)
            outcome.already = outcome.early or (outcome.simplicity == 0 and
                                                abs(correction.get("offsetMs", 0)) <= ALREADY_OFFSET_MS)
            outcome.score = outcome.match - max(0.0, settings.best_recall_ok - outcome.coverage) - \
                (FORCED_PENALTY if outcome.forced else 0.0)
        ranking = rank(outcomes, settings)
        if not ranking:
            errors = "; ".join(f"{o.candidate.origin or 'addon'} : {o.error}" for o in outcomes[:3])
            raise SyncError(f"Aucun sous-titre FR utilisable ({errors}).")
        winner = ranking[0]
        report = {
            "kind": "best",
            "trigger": trigger,
            "reference": kind,
            "tested": len(outcomes),
            "offered": len(candidates),
            "limit": limit,
            "winner": winner.candidate.index,
            "keepOriginal": winner.already,
            "candidates": [o.to_dict() for o in outcomes],
            "ranking": [o.candidate.index for o in ranking],
            "winnerReport": winner.report,
            "requests": state["reader"].counters.requests if state.get("reader") is not None else 0,
            "elapsedS": round(time.monotonic() - started, 2),
        }
        report["summary"] = best_summary(report)
        for o in outcomes:
            log.info("candidate %s", o.to_dict())
        log.info("best: winner %d of %d tested (%s), %s", winner.candidate.index, len(outcomes), kind,
                 report["summary"])
        return report, None if report["keepOriginal"] else winner.srt
    finally:
        reader = state.get("reader")
        if reader is not None:
            reader.close()


def best_summary(report: dict) -> str:
    """Toast text: "Meilleur FR : 3/5 testés, score 91 %, décalage +1,20 s"."""
    winner = next(c for c in report["candidates"] if c["index"] == report["winner"])
    parts = [f"Meilleur FR : {report['tested']}/{report['limit']} testés", f"score {winner['score'] * 100:.0f} %"]
    if report["keepOriginal"]:
        parts.append("déjà calé, aucune correction")
    else:
        correction = f"décalage {winner['offsetMs'] / 1000:+.2f} s".replace(".", ",")
        if winner["simplicity"] == 1:
            correction += " et framerate"
        elif winner["simplicity"] == 2:
            correction += f", {winner['splits']} coupure(s)"
        parts.append(correction)
    origin = winner.get("origin")
    if origin:
        parts.append(origin)
    return " · ".join(parts)
