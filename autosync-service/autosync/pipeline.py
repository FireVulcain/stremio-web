"""Synchronization pipeline: reference extraction, alass, measurement, output."""

from __future__ import annotations

import bisect
import hashlib
import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import align, media, subs
from .config import VERSION, Settings

log = logging.getLogger("autosync.pipeline")

MODES = ("samples", "window", "full")
MIN_CUES = 10
# Above this spread between window residuals, the windows disagree: there are cuts.
WINDOW_SPREAD_WARNING_MS = 400
# Cues longer than this are not dialogue (release credits, signs, a title kept
# on screen for half an hour in some fansubs). alass reads each cue as speech:
# one of them can pull the whole alignment. They are left out of the alignment
# and get the correction of their nearest neighbour.
MAX_ALIGN_CUE_MS = 15_000


class SyncError(RuntimeError):
    """Error with a message meant for the user (French, shown in the toast)."""


@dataclass
class VideoSource:
    url: str
    key: str  # stable identity of the video, for the cache
    allow_file: bool = False


@dataclass
class SyncRequest:
    video: VideoSource
    subtitle: bytes
    subtitle_name: str = "subtitle"
    mode: str = "samples"
    sample_minutes: float | None = None
    sample_positions: list[float] | None = None
    window_minutes: float | None = None
    # Languages never used as reference (tests: keep the ground truth track out).
    exclude_reference_languages: list[str] | None = None
    params: dict = field(default_factory=dict)

    def resolved(self, settings: Settings) -> "SyncRequest":
        if self.mode not in MODES:
            raise SyncError(f"Mode inconnu : {self.mode}")
        self.sample_minutes = self.sample_minutes or settings.sample_minutes
        self.sample_positions = self.sample_positions or settings.sample_positions
        self.window_minutes = self.window_minutes or settings.window_minutes
        return self

    def reference_key(self) -> str:
        parts = {"v": VERSION, "video": self.video.key, "mode": self.mode}
        if self.mode == "samples":
            parts.update(minutes=self.sample_minutes, positions=self.sample_positions)
        elif self.mode == "window":
            parts.update(minutes=self.window_minutes)
        if self.exclude_reference_languages:
            parts.update(exclude=sorted(self.exclude_reference_languages))
        return _hash(json.dumps(parts, sort_keys=True).encode())

    def result_key(self) -> str:
        return _hash(self.reference_key().encode() + hashlib.sha256(self.subtitle).digest())


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:32]


Progress = Callable[[str], None]


def _plan_windows(mode: str, duration_ms: int | None, request: SyncRequest) -> list[tuple[int, int]] | None:
    """Return [(start_ms, duration_ms)], or None for the whole file."""
    if mode == "full":
        return None
    if mode == "window" or duration_ms is None:
        return [(0, int(request.window_minutes * 60_000))]
    length = int(request.sample_minutes * 60_000)
    if duration_ms < length * len(request.sample_positions) * 1.5:
        return [(0, min(duration_ms, int(request.window_minutes * 60_000)))]
    windows = []
    for position in sorted(request.sample_positions):
        start = int(max(0.0, min(position, 1.0)) * duration_ms)
        start = min(start, duration_ms - length)
        if windows and start < windows[-1][0] + windows[-1][1]:
            start = windows[-1][0] + windows[-1][1]
        if start + length <= duration_ms:
            windows.append((start, length))
    return windows


def _prepare_candidate(settings: Settings, request: SyncRequest, workdir: Path) -> list[subs.Cue]:
    text = subs.decode_bytes(request.subtitle)
    kind = subs.detect_format(text)
    log.info("candidate %s: format %s, %d bytes", request.subtitle_name, kind, len(request.subtitle))
    if kind == "srt":
        cues = subs.parse_srt(text)
    elif kind in ("ass", "vtt", "microdvd"):
        source = workdir / f"candidate_source.{ 'sub' if kind == 'microdvd' else kind }"
        source.write_text(text, encoding="utf-8")
        converted = workdir / "candidate_converted.srt"
        media.convert_to_srt(settings, source, converted)
        cues = subs.load_srt(converted)
    else:
        raise SyncError("Format de sous-titre non reconnu.")
    if len(cues) < MIN_CUES:
        raise SyncError("Le sous-titre sélectionné contient trop peu de répliques.")
    return cues


def _to_player_time(cues: list[subs.Cue], start_time_ms: int) -> list[subs.Cue]:
    """Container pts to player clock: mpv and HTML5 video start the clock at 0."""
    if start_time_ms:
        for cue in cues:
            cue.start -= start_time_ms
            cue.end -= start_time_ms
    return cues


def _extract_reference(settings: Settings, request: SyncRequest, probe: media.ProbeResult,
                       track: media.SubtitleTrack, windows: list[tuple[int, int]] | None,
                       workdir: Path, progress: Progress) -> tuple[list[subs.Cue], list[media.ReadStats]]:
    """Return the reference cues in player time and what each extraction read."""
    video = request.video
    if windows is None:
        progress("Extraction de la piste de référence complète")
        output = workdir / "reference_full.srt"
        stats = media.extract_subtitle_window(settings, video.url, track, output, None, None,
                                              probe.start_ms, video.allow_file)
        return _to_player_time(subs.load_srt(output), probe.start_ms), [stats]

    cues: list[subs.Cue] = []
    reads: list[media.ReadStats] = []
    for number, (start_ms, duration_ms) in enumerate(windows, start=1):
        progress(f"Extraction de la référence, fenêtre {number}/{len(windows)}")
        output = workdir / f"reference_{number}.srt"
        reads.append(media.extract_subtitle_window(settings, video.url, track, output, start_ms, duration_ms,
                                                   probe.start_ms, video.allow_file))
        window_cues = _to_player_time(subs.load_srt(output), probe.start_ms)
        kept = subs.cues_in_range(window_cues, start_ms, start_ms + duration_ms)
        log.info("window %d: %d reference cues", number, len(kept))
        cues.extend(kept)
    return cues, reads


def _for_alignment(cues: list[subs.Cue]) -> list[subs.Cue]:
    kept = [cue for cue in cues if cue.end - cue.start <= MAX_ALIGN_CUE_MS]
    return kept if len(kept) >= MIN_CUES else cues


def _apply(candidate: list[subs.Cue], aligned: list[subs.Cue], after: list[subs.Cue],
           ratio: float) -> list[subs.Cue]:
    """Apply what alass did to `aligned` (a subset of `candidate`) to every candidate cue.

    Each cue takes the offset of the aligned cue nearest in time, so cuts found by
    alass carry over to the cues it did not see.
    """
    points = sorted((b.start, a.start - ratio * b.start)
                    for b, a in zip(aligned, after) if a.start > 0 or b.start == 0)
    if not points:
        return candidate
    starts = [point[0] for point in points]
    out = []
    for cue in candidate:
        i = bisect.bisect_left(starts, cue.start)
        neighbours = [k for k in (i - 1, i) if 0 <= k < len(points)]
        offset = min((points[k] for k in neighbours), key=lambda point: abs(point[0] - cue.start))[1]
        start = max(0, round(cue.start * ratio + offset))
        end = round(cue.end * ratio + offset)
        if end > start:
            out.append(subs.Cue(start, end, cue.text))
    return sorted(out, key=lambda cue: cue.start)


def run_sync(settings: Settings, request: SyncRequest, workdir: Path, reference_cache: Path,
             progress: Progress = lambda step: None) -> tuple[dict, str]:
    """Run one synchronization. Returns (report, corrected SRT text)."""
    request.resolved(settings)
    started = time.monotonic()
    timings: dict[str, float] = {}

    def timed(name: str, start: float) -> None:
        timings[name] = round(time.monotonic() - start, 2)

    t = time.monotonic()
    progress("Lecture du sous-titre")
    candidate = _prepare_candidate(settings, request, workdir)
    timed("candidate", t)

    reference_cache.mkdir(parents=True, exist_ok=True)
    ref_key = request.reference_key()
    ref_srt = reference_cache / f"{ref_key}.srt"
    ref_meta = reference_cache / f"{ref_key}.json"

    if ref_srt.is_file() and ref_meta.is_file():
        log.info("reference cache hit %s", ref_key)
        meta = json.loads(ref_meta.read_text(encoding="utf-8"))
        reference = subs.load_srt(ref_srt)
        timings["reference"] = 0.0
        read = {"cached": True, "bytes": 0}
    else:
        t = time.monotonic()
        progress("Analyse de la vidéo")
        probe = media.probe(settings, request.video.url, request.video.allow_file)
        log.info("probe: duration %s ms, %d subtitle tracks, audio %s",
                 probe.duration_ms, len(probe.subtitles), probe.has_audio)
        windows = _plan_windows(request.mode, probe.duration_ms, request)
        track = media.choose_reference_track(probe.subtitles, request.exclude_reference_languages)
        timed("probe", t)

        t = time.monotonic()
        if track is not None:
            log.info("reference track: %s", track.describe())
            reference, reads = _extract_reference(settings, request, probe, track, windows, workdir, progress)
            method = "subtitles"
            source = track.describe()
        else:
            image_tracks = [s.codec for s in probe.subtitles if not s.is_text]
            log.info("no text subtitle track (image tracks: %s)", image_tracks)
            raise SyncError("Aucune piste de sous-titres texte dans la vidéo (fallback audio : étape 4).")
        timed("reference", t)
        read = {
            "cached": False,
            "probeBytes": probe.read.bytes,
            "extractBytes": [stats.bytes for stats in reads],
            "seeks": probe.read.seeks + sum(stats.seeks for stats in reads),
            "bytes": probe.read.bytes + sum(stats.bytes for stats in reads),
        }
        log.info("read from the video: %.1f MiB (probe %.2f MiB, extraction %s MiB)", read["bytes"] / 1048576,
                 probe.read.bytes / 1048576, ", ".join(f"{b / 1048576:.1f}" for b in read["extractBytes"]))
        if len(reference) < MIN_CUES:
            raise SyncError("La piste de référence contient trop peu de répliques dans les fenêtres analysées.")
        meta = {
            "method": method,
            "source": source,
            "windows": windows,
            "durationMs": probe.duration_ms,
            "read": read,
        }
        subs.save_srt(reference, ref_srt)
        ref_meta.write_text(json.dumps(meta), encoding="utf-8")

    windows = meta["windows"]
    t = time.monotonic()
    progress("Synchronisation avec alass")
    candidate_path = workdir / "candidate.srt"
    output_path = workdir / "output.srt"
    aligned = _for_alignment(candidate)
    reference_aligned = _for_alignment(reference)
    log.info("alignment: %d/%d candidate cues, %d/%d reference cues (longer than %d s left out)",
             len(aligned), len(candidate), len(reference_aligned), len(reference), MAX_ALIGN_CUE_MS // 1000)
    subs.save_srt(aligned, candidate_path)
    subs.save_srt(reference_aligned, workdir / "reference.srt")
    split = request.mode == "full"
    align.run_alass(settings, workdir / "reference.srt", candidate_path, output_path, split=split)
    after_raw = subs.parse_srt(subs.decode_bytes(output_path.read_bytes()), raw=True)
    timed("alass", t)
    if len(after_raw) != len(aligned):
        log.warning("alass returned %d cues for %d", len(after_raw), len(aligned))

    correction = align.measure(aligned, after_raw)
    corrected = _apply(candidate, aligned, after_raw, correction.ratio)
    if windows:
        check_windows = [tuple(w) for w in windows]
    else:
        duration = meta.get("durationMs") or (reference[-1].end if reference else 0)
        check_windows = _plan_windows("samples", duration, request) or []
    t = time.monotonic()
    progress("Vérification par fenêtre")
    checks = align.window_check(settings, reference_aligned, _for_alignment(corrected), check_windows, workdir)
    timed("check", t)

    residuals = [c["residualMs"] for c in checks if c["residualMs"] is not None]
    warnings = []
    if len(residuals) >= 2 and max(residuals) - min(residuals) > WINDOW_SPREAD_WARNING_MS:
        if request.mode == "full":
            warnings.append("Décalages différents selon les fenêtres : résultat à vérifier.")
        else:
            warnings.append("Décalages différents selon les fenêtres : coupures probables, essaie l'analyse complète.")
    rates = [c["matchRate"] for c in checks if c["matchRate"] is not None]
    if rates and min(rates) < 0.5:
        warnings.append("Correspondance faible sur une partie de la vidéo : résultat à vérifier.")

    report = {
        "version": VERSION,
        "mode": request.mode,
        "method": meta["method"],
        "reference": meta["source"],
        "windows": [{"startMs": w[0], "durationMs": w[1]} for w in windows] if windows else None,
        "correction": correction.to_dict(),
        "checks": checks,
        "warnings": warnings,
        "cues": len(corrected),
        "timings": timings,
        "read": read,
        "elapsedS": round(time.monotonic() - started, 2),
    }
    log.info("result: %s", json.dumps({k: report[k] for k in ("mode", "method", "correction", "warnings")}, ensure_ascii=False))
    return report, subs.write_srt(corrected)


def summary(report: dict) -> str:
    """One line in French for the toast."""
    correction = report["correction"]
    method = "sous-titres intégrés" if report["method"] == "subtitles" else "audio"
    parts = [method]
    offset = correction["offsetMs"] / 1000
    parts.append(f"décalage {offset:+.2f} s".replace(".", ","))
    if correction["ratioLabel"]:
        parts.append(f"framerate {correction['ratioLabel']}")
    elif abs(correction["ratio"] - 1) >= align.RATIO_TOLERANCE:
        parts.append(f"ratio {correction['ratio']:.4f}".replace(".", ","))
    if correction["splits"]:
        offsets = ", ".join(f"{s['offset_ms'] / 1000:+.1f} s".replace(".", ",") for s in correction["segments"][:4])
        parts.append(f"{correction['splits']} coupure(s) ({offsets})")
    if report["mode"] == "window":
        parts.append("coupures non détectables dans ce mode (début seul)")
    return " · ".join(parts)
