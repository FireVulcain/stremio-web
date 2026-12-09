"""Synchronization pipeline: reference extraction, alass, measurement, output."""

from __future__ import annotations

import bisect
import dataclasses
import hashlib
import json
import logging
import shutil
import statistics
import time
import urllib.parse
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import align, audio, media, mkvindex, progressive, subs, zones
from .config import VERSION, Settings

log = logging.getLogger("autosync.pipeline")

MODES = ("auto", "samples", "window", "full")
# A sample window with fewer reference cues than this says little.
MIN_WINDOW_REFERENCE_CUES = 8
MIN_SAMPLE_REFERENCE_CUES = 25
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
    # Audio track the player plays: {"ordinal": N, "lang": ..., "label": ...}.
    audio: dict | None = None
    # "audio" skips the text tracks (tests); None: text first, audio as fallback.
    reference_kind: str | None = None
    params: dict = field(default_factory=dict)
    sample_minutes_steps: list[float] = field(default_factory=list)
    auto_full_max_bytes: int = 0
    # Per job, shared by the stage requests (dataclasses.replace keeps the same
    # dict): range reader, Matroska index, measured throughput, decisions.
    index_state: dict = field(default_factory=dict, compare=False, repr=False)
    # Player position, updated by the UI while the job runs (auto mode).
    position: progressive.Position | None = field(default=None, compare=False, repr=False)

    def resolved(self, settings: Settings) -> "SyncRequest":
        if self.mode not in MODES:
            raise SyncError(f"Mode inconnu : {self.mode}")
        # sample_minutes stays None unless asked for: the samples then start short
        # and widen only when the result is not trustworthy.
        self.sample_minutes_steps = [self.sample_minutes] if self.sample_minutes else list(settings.sample_minutes_steps)
        self.auto_full_max_bytes = settings.auto_full_max_bytes
        self.sample_positions = self.sample_positions or settings.sample_positions
        self.window_minutes = self.window_minutes or settings.window_minutes
        return self

    def reference_key(self) -> str:
        parts = {"v": VERSION, "video": self.video.key, "mode": self.mode}
        if self.mode == "samples" and self.sample_minutes:
            parts.update(minutes=self.sample_minutes, positions=self.sample_positions)
        elif self.mode in ("samples", "auto"):
            parts.update(steps=self.sample_minutes_steps, positions=self.sample_positions)
            if self.mode == "auto":
                parts.update(fullMax=self.auto_full_max_bytes, window=self.window_minutes)
        elif self.mode == "window":
            parts.update(minutes=self.window_minutes)
        if self.exclude_reference_languages:
            parts.update(exclude=sorted(self.exclude_reference_languages))
        if self.reference_kind:
            parts.update(kind=self.reference_kind)
        return _hash(json.dumps(parts, sort_keys=True).encode())

    def result_key(self) -> str:
        # The audio choice only matters when there is no text track, but it is
        # not known yet: it is part of the result key either way.
        choice = json.dumps(self.audio or {}, sort_keys=True).encode()
        return _hash(self.reference_key().encode() + choice + hashlib.sha256(self.subtitle).digest())


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:32]


# progress(step, stage=None, eta_s=None): step is shown to the user; stage names
# the current analysis ("samples-2", "samples-4", "window", "zones", "full") when
# it changes; eta_s is the estimated time left for that analysis, when known.
Progress = Callable[..., None]
# interim(report, srt, reason): a result to apply while the job goes on
# (reason: scene, seek, progress, ahead, beforeFull); the final result replaces it.
Interim = Callable[[dict, str, str], None]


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


def _is_local(url: str) -> bool:
    """The streaming server on this machine (torrents): no rate cap, but each read
    fetches whole pieces, so the targeted read only serves windows."""
    host = urllib.parse.urlsplit(url).hostname or ""
    return host in ("127.0.0.1", "localhost", "::1")


def _indexed(settings: Settings, request: SyncRequest, track: media.SubtitleTrack):
    """(reader, index, track index) when this subtitle track is in the Matroska Cues, else None."""
    state = request.index_state
    if not settings.index_read or state.get("disabled"):
        return None
    video = request.video
    try:
        reader = state.get("reader")
        if reader is None:
            if video.allow_file and not video.url.startswith(("http://", "https://")):
                reader = mkvindex.FileReader(video.url)
            else:
                reader = mkvindex.RangeReader(settings, video.url, capped=not _is_local(video.url))
            state["reader"] = reader
        index = state.get("index")
        if index is None:
            cache = state.get("cache_dir")
            path = cache / f"{hashlib.sha256(video.key.encode()).hexdigest()[:32]}.mkvindex.json" if cache else None
            index = mkvindex.MkvIndex.load(path) if path and path.is_file() else None
            if index is None:
                index = mkvindex.read_index(reader, settings.index_max_cues_bytes)
                log.info("Matroska index: %s, read %d bytes in %d requests",
                         [(t.number, t.codec, len(t.points)) for t in index.tracks], index.index_bytes,
                         index.index_requests)
                if path:
                    index.save(path)
            state["index"] = index
        entry = index.track_for(track.sub_index, track.codec)
        if entry is None:
            log.info("track %s not indexed in the Cues: ffmpeg read", track.describe())
            return None
        return reader, index, entry
    except (mkvindex.NotIndexed, mkvindex.ReadRefused, OSError, ValueError) as error:
        state["disabled"] = f"{type(error).__name__}: {error}"
        log.info("targeted read off for this job: %s", state["disabled"])
        return None


def _index_read(settings: Settings, request: SyncRequest, indexed, start_ms: int | None,
                end_ms: int | None, on_read=None) -> tuple[list[subs.Cue], media.ReadStats] | None:
    """Cues in [start_ms, end_ms) of container time through the index, or None if the server refuses."""
    reader, index, entry = indexed
    if settings.index_timings_only:
        cues = mkvindex.timings(index, entry, start_ms, end_ms)
        if cues is not None:
            request.index_state["timingReads"] = request.index_state.get("timingReads", 0) + 1
            return cues, media.ReadStats()
    before = (reader.counters.bytes, reader.counters.requests)
    blocks = _BlockCache.open(request, entry)
    try:
        cues = []
        # Frozen (Meilleur FR, after the first candidate): only what was read.
        for a, b in [] if request.index_state.get("frozen") else blocks.missing(start_ms, end_ms):
            cues = mkvindex.read_cues(reader, index, entry, a, b, settings.index_coalesce_bytes, on_read)
            blocks.add(a, b, cues)
        cues = blocks.get(start_ms, end_ms)
    except (mkvindex.ReadRefused, OSError, ValueError) as error:
        request.index_state["disabled"] = f"{type(error).__name__}: {error}"
        request.index_state["budget"] = isinstance(error, mkvindex.RequestBudget)
        log.info("targeted read refused, back to ffmpeg: %s", request.index_state["disabled"])
        return None
    finally:
        blocks.save()
    stats = media.ReadStats(reader.counters.bytes - before[0], reader.counters.requests - before[1])
    request.index_state.setdefault("indexReads", media.ReadStats()).add(stats)
    request.index_state["blockReads"] = request.index_state.get("blockReads", 0) + 1
    return cues, stats


class _BlockCache:
    """Reference cues already read block by block, per video and track, kept in the
    cache folder: a second sync on the same video (another subtitle, a seek, a
    retry) does not ask the server again for the same blocks."""

    def __init__(self, path: Path | None, ranges: list, cues: dict):
        self.path, self.ranges, self.cues, self.changed = path, ranges, cues, False

    @classmethod
    def open(cls, request: SyncRequest, entry) -> "_BlockCache":
        state = request.index_state.setdefault("blockCache", {})
        if entry.number in state:
            return state[entry.number]
        cache = request.index_state.get("cache_dir")
        path = None
        if cache:
            name = hashlib.sha256(f"{request.video.key}:{entry.number}".encode()).hexdigest()[:32]
            path = cache / f"{name}.blocks.json"
        ranges, cues = [], {}
        if path and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                ranges = [tuple(r) for r in data["ranges"]]
                cues = {tuple(c): subs.Cue(*c) for c in data["cues"]}
            except (OSError, ValueError, KeyError, TypeError):
                ranges, cues = [], {}
        state[entry.number] = cls(path, ranges, cues)
        return state[entry.number]

    def missing(self, start_ms: int | None, end_ms: int | None) -> list[tuple[int | None, int | None]]:
        low, high = start_ms if start_ms is not None else 0, end_ms if end_ms is not None else 1 << 62
        out, at = [], low
        for a, b in sorted(self.ranges):
            if b <= at or a >= high:
                continue
            if a > at:
                out.append((at, a))
            at = max(at, b)
        if at < high:
            out.append((at, high))
        return [(a if a > 0 else start_ms, b if b < 1 << 62 else end_ms) for a, b in out]

    def add(self, start_ms: int | None, end_ms: int | None, cues: list[subs.Cue]) -> None:
        low, high = start_ms if start_ms is not None else 0, end_ms if end_ms is not None else 1 << 62
        for cue in cues:
            self.cues[(cue.start, cue.end, cue.text)] = cue
        merged = []
        for a, b in sorted(self.ranges + [(low, high)]):
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        self.ranges, self.changed = merged, True

    def get(self, start_ms: int | None, end_ms: int | None) -> list[subs.Cue]:
        # Copies: the caller moves them to player time in place.
        return sorted((subs.Cue(c.start, c.end, c.text) for c in self.cues.values()
                       if (start_ms is None or c.start >= start_ms) and (end_ms is None or c.start < end_ms)),
                      key=lambda c: c.start)

    def save(self) -> None:
        if self.path is None or not self.changed:
            return
        try:
            self.path.write_text(json.dumps({"ranges": self.ranges, "cues": [[c.start, c.end, c.text]
                                                                            for c in self.cues.values()]}),
                                 encoding="utf-8")
            self.changed = False
        except OSError as error:
            log.info("block cache not saved: %s", error)


def _timed_extract(settings: Settings, request: SyncRequest, *args) -> media.ReadStats:
    """ffmpeg extraction, timed to measure the throughput of the source."""
    started = time.monotonic()
    stats = media.extract_subtitle_window(settings, request.video.url, *args)
    elapsed = time.monotonic() - started
    if stats.bytes > 4_000_000 and elapsed > 0:
        request.index_state.setdefault("throughput", []).append((stats.bytes, elapsed))
    return stats


def _full_read_decision(settings: Settings, request: SyncRequest, probe: media.ProbeResult, indexed) -> dict:
    """Targeted or complete read of the whole track, from an estimate of both times."""
    if indexed is None:
        reason = request.index_state.get("disabled") or "piste non indexée"
        return {"method": "ffmpeg", "reason": reason}
    if _is_local(request.video.url):
        return {"method": "ffmpeg", "reason": "torrent : lecture ciblée réservée aux extraits"}
    reader, index, entry = indexed
    measured = request.index_state.get("throughput") or []
    if measured:
        throughput = sum(b for b, _ in measured) / sum(t for _, t in measured)
        source = "mesuré"
    else:
        throughput = settings.assumed_throughput_bytes_per_s
        source = "supposé"
    request_s = reader.counters.request_s if reader.counters.request_s is not None else settings.assumed_request_s
    timings_only = settings.index_timings_only and all(point[1] is not None for point in entry.points)
    requests = 0 if timings_only else mkvindex.count_reads(index, entry, settings.index_coalesce_bytes)
    targeted_s = mkvindex.estimate(len(entry.points), requests, request_s, reader.capped, settings)
    complete_s = probe.size_bytes / throughput if probe.size_bytes else None
    method = "targeted" if complete_s is None or targeted_s < complete_s else "ffmpeg"
    left = settings.index_max_requests_per_job - reader.counters.requests
    over_budget = reader.capped and requests > left
    if over_budget:
        method = "ffmpeg"
    decision = {
        "method": method,
        "blocks": len(entry.points),
        "requests": requests,
        "requestMs": round(request_s * 1000),
        "capped": reader.capped,
        "targetedS": round(targeted_s, 1),
        "completeS": round(complete_s, 1) if complete_s else None,
        "throughputMBs": round(throughput / 1e6, 1),
        "throughputSource": source,
        "timingsOnly": timings_only,
    }
    if over_budget:
        decision["reason"] = f"budget de requêtes : {requests} demandées, {max(0, left)} restantes"
    log.info("full read: %s", decision)
    return decision


def _extract_reference(settings: Settings, request: SyncRequest, probe: media.ProbeResult,
                       track: media.SubtitleTrack, windows: list[tuple[int, int]] | None,
                       workdir: Path, progress: Progress, label: str) -> tuple[list[subs.Cue], list[media.ReadStats]]:
    """Return the reference cues in player time and what each extraction read.

    An indexed track (Matroska Cues) is read block by block: always for windows,
    and for the whole track when the estimate says it is faster (see
    _full_read_decision). ffmpeg reads the rest, and takes over if the server
    refuses the targeted reads.
    """
    video = request.video
    indexed = _indexed(settings, request, track)
    if windows is None:
        progress(f"{label} : extraction de la piste de référence")
        decision = _full_read_decision(settings, request, probe, indexed)
        request.index_state["fullRead"] = decision
        if decision["method"] == "targeted":
            step = f"{label} : lecture ciblée de la piste ({decision['blocks']} blocs)"
            progress(step, eta_s=decision["targetedS"])
            started = time.monotonic()
            last = [started]

            def on_read(done: int, total: int) -> None:
                now = time.monotonic()
                if now - last[0] >= 2 or done == total:
                    last[0] = now
                    progress(step, eta_s=round((now - started) / done * (total - done)))

            result = _index_read(settings, request, indexed, None, None, on_read)
            if result is not None:
                return _to_player_time(result[0], probe.start_ms), [result[1]]
            decision["fallback"] = request.index_state.get("disabled")
            progress(f"{label} : extraction de la piste de référence")
        output = workdir / "reference_full.srt"
        measured = request.index_state.get("throughput") or []
        if decision.get("completeS"):
            progress(f"{label} : extraction de la piste de référence", eta_s=decision["completeS"])
        elif measured and probe.size_bytes:
            rate = sum(b for b, _ in measured) / sum(t for _, t in measured)
            progress(f"{label} : extraction de la piste de référence", eta_s=round(probe.size_bytes / rate))
        stats = _timed_extract(settings, request, track, output, None, None, probe.start_ms, video.allow_file)
        return _to_player_time(subs.load_srt(output), probe.start_ms), [stats]

    cues: list[subs.Cue] = []
    reads: list[media.ReadStats] = []
    for number, (start_ms, duration_ms) in enumerate(windows, start=1):
        progress(f"{label} : fenêtre {number}/{len(windows)}")
        result = None
        if indexed is not None and not request.index_state.get("disabled"):
            # Cues that start up to 15 s before the window may still cover it.
            begin = start_ms + probe.start_ms - MAX_ALIGN_CUE_MS
            result = _index_read(settings, request, indexed, begin, start_ms + probe.start_ms + duration_ms)
        if result is not None:
            window_cues = _to_player_time(result[0], probe.start_ms)
            reads.append(result[1])
        else:
            output = workdir / f"reference_{number}.srt"
            reads.append(_timed_extract(settings, request, track, output, start_ms, duration_ms, probe.start_ms,
                                        video.allow_file))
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


def _format_minutes(minutes: float) -> str:
    return f"{minutes:g}".replace(".", ",")


def _stage_label(name: str, minutes: float | None, request: SyncRequest) -> str:
    if name == "full":
        return "Analyse complète"
    if name == "window":
        return f"Début ({_format_minutes(request.window_minutes)} min)"
    return f"Extraits ({len(request.sample_positions)} × {_format_minutes(minutes)} min)"


def _reference(settings: Settings, request: SyncRequest, workdir: Path, reference_cache: Path,
               progress: Progress, label: str, probe: media.ProbeResult | None = None) -> tuple[dict, dict, dict]:
    """Return (reference, meta, what was read for it).

    reference is {"kind": "subtitles", "cues": [...]} (text track, preferred) or
    {"kind": "audio", "timeline": wav, "windows": [(start_ms, length_ms, wav)]}
    (the audio track the player plays, when the video has no text track).
    """
    ref_key = request.reference_key()
    ref_srt = reference_cache / f"{ref_key}.srt"
    ref_meta = reference_cache / f"{ref_key}.json"
    meta = json.loads(ref_meta.read_text(encoding="utf-8")) if ref_meta.is_file() else None
    read = {"cached": True, "bytes": 0, "firstRead": meta.get("read") if meta else None}

    if meta and meta["method"] == "subtitles" and ref_srt.is_file():
        log.info("reference cache hit %s (%s)", ref_key, label)
        return {"kind": "subtitles", "cues": subs.load_srt(ref_srt)}, meta, read

    if meta is not None and meta["method"] == "audio":
        probe = None
    else:
        if probe is None:
            progress(f"{label} : analyse de la vidéo")
            probe = media.probe(settings, request.video.url, request.video.allow_file)
        log.info("probe: duration %s ms, size %s, %d subtitle tracks, %d audio tracks",
                 probe.duration_ms, probe.size_bytes, len(probe.subtitles), len(probe.audio))
        windows = _plan_windows(request.mode, probe.duration_ms, request)
        track = None
        if request.reference_kind != "audio":
            track = media.choose_reference_track(probe.subtitles, request.exclude_reference_languages)
        if track is not None:
            log.info("reference track: %s", track.describe())
            index_before = request.index_state.get("indexReads", media.ReadStats()).seeks
            served_before = request.index_state.get("timingReads", 0) + request.index_state.get("blockReads", 0)
            reference, reads = _extract_reference(settings, request, probe, track, windows, workdir, progress, label)
            index_requests = request.index_state.get("indexReads", media.ReadStats()).seeks - index_before
            served = request.index_state.get("timingReads", 0) + request.index_state.get("blockReads", 0) - served_before
            read = {
                "cached": False,
                "method": "index" if index_requests or served else "ffmpeg",
                "indexRequests": index_requests,
                "probeBytes": probe.read.bytes,
                "extractBytes": [stats.bytes for stats in reads],
                "seeks": probe.read.seeks + sum(stats.seeks for stats in reads),
                "bytes": probe.read.bytes + sum(stats.bytes for stats in reads),
            }
            log.info("read from the video: %.1f MiB (probe %.2f MiB, extraction %s MiB)", read["bytes"] / 1048576,
                     probe.read.bytes / 1048576, ", ".join(f"{b / 1048576:.1f}" for b in read["extractBytes"]))
            meta = {"method": "subtitles", "source": track.describe(), "windows": windows,
                    "durationMs": probe.duration_ms, "sizeBytes": probe.size_bytes, "read": read}
            if len(reference) >= MIN_CUES:
                subs.save_srt(reference, ref_srt)
                ref_meta.write_text(json.dumps(meta), encoding="utf-8")
            return {"kind": "subtitles", "cues": reference}, meta, read
        if not probe.audio:
            raise SyncError("Ni piste de sous-titres texte ni piste audio dans la vidéo.")
        image_tracks = [t.codec for t in probe.subtitles if not t.is_text]
        log.info("no text subtitle track (image tracks: %s): audio reference", image_tracks)
        meta = {"method": "audio", "windows": windows, "durationMs": probe.duration_ms,
                "sizeBytes": probe.size_bytes, "audioTracks": [t.__dict__ for t in probe.audio],
                "probeBytes": probe.read.bytes}
        ref_meta.write_text(json.dumps(meta), encoding="utf-8")

    # Audio reference: the track the player plays, one WAV per window (cached per track).
    tracks = [media.AudioTrack(**t) for t in meta["audioTracks"]]
    track = media.choose_audio_track(tracks, request.audio)
    log.info("audio reference: %s (player choice %s)", track.describe(), request.audio)
    windows = meta["windows"]
    spans = [tuple(w) for w in windows] if windows else [(0, None)]
    extract_bytes, wavs = [], []
    for number, (start_ms, length_ms) in enumerate(spans, start=1):
        wav = reference_cache / f"{ref_key}-a{track.index}-{number}.wav"
        if not wav.is_file():
            progress(f"{label} : audio, fenêtre {number}/{len(spans)}" if windows else f"{label} : extraction de l'audio")
            partial = wav.with_suffix(".part.wav")
            stats = media.extract_audio_window(settings, request.video.url, track, partial, start_ms, length_ms,
                                               request.video.allow_file)
            partial.replace(wav)
            extract_bytes.append(stats.bytes)
        wavs.append((start_ms, length_ms, wav))
    probe_bytes = probe.read.bytes if probe else 0
    if probe or extract_bytes:
        read = {"cached": False, "probeBytes": probe_bytes, "extractBytes": extract_bytes,
                "bytes": probe_bytes + sum(extract_bytes)}
        meta["read"] = read
        ref_meta.write_text(json.dumps(meta), encoding="utf-8")
    if windows:
        duration = meta.get("durationMs") or max(s + l for s, l in spans)
        timeline = workdir / "reference.wav"
        audio.write_timeline([(s, l, w) for s, l, w in wavs], duration, timeline)
    else:
        timeline = wavs[0][2]
    meta = {**meta, "source": {**track.describe(), "kind": "audio"}}
    return {"kind": "audio", "timeline": timeline, "windows": wavs}, meta, read


def _assess(mode: str, windows, counts: list[int], checks: list[dict], has_match_rates: bool) -> list[str]:
    """Reasons not to trust a result: "cut", "fewCues", "lowMatch".

    counts: cues per sample window (reference cues, or subtitle cues with an
    audio reference).
    """
    issues = []
    residuals = [c["residualMs"] for c in checks if c["residualMs"] is not None]
    if len(residuals) >= 2 and max(residuals) - min(residuals) > WINDOW_SPREAD_WARNING_MS:
        issues.append("cut")
    if mode != "full" and windows and counts:
        if min(counts) < MIN_WINDOW_REFERENCE_CUES or sum(counts) < MIN_SAMPLE_REFERENCE_CUES:
            issues.append("fewCues")
    if has_match_rates:
        rates = [c["matchRate"] for c in checks if c["matchRate"] is not None]
        if not rates or min(rates) < 0.5:
            issues.append("lowMatch")
    elif not residuals:
        issues.append("lowMatch")
    return issues


def _wav_slice(source: Path, start_ms: int, length_ms: int, output: Path) -> Path:
    with wave.open(str(source), "rb") as reader:
        rate = reader.getframerate()
        reader.setpos(min(reader.getnframes(), start_ms * rate // 1000))
        data = reader.readframes(length_ms * rate // 1000)
        with wave.open(str(output), "wb") as writer:
            writer.setnchannels(reader.getnchannels())
            writer.setsampwidth(reader.getsampwidth())
            writer.setframerate(rate)
            writer.writeframes(data)
    return output


def _align(settings: Settings, request: SyncRequest, candidate: list[subs.Cue], reference: dict,
           meta: dict, workdir: Path, progress: Progress, label: str) -> tuple[dict, list[subs.Cue]]:
    windows = meta["windows"]
    is_audio = reference["kind"] == "audio"
    if not is_audio and len(reference["cues"]) < MIN_CUES:
        return {"issues": ["fewCues"], "referenceCues": len(reference["cues"])}, []
    progress(f"{label} : synchronisation avec alass")
    candidate_path = workdir / "candidate.srt"
    output_path = workdir / "output.srt"
    aligned = _for_alignment(candidate)
    subs.save_srt(aligned, candidate_path)
    if is_audio:
        reference_path = reference["timeline"]
        log.info("alignment: %d/%d candidate cues on audio", len(aligned), len(candidate))
    else:
        reference_aligned = _for_alignment(reference["cues"])
        reference_path = workdir / "reference.srt"
        subs.save_srt(reference_aligned, reference_path)
        log.info("alignment: %d/%d candidate cues, %d/%d reference cues (longer than %d s left out)",
                 len(aligned), len(candidate), len(reference_aligned), len(reference["cues"]),
                 MAX_ALIGN_CUE_MS // 1000)
    align.run_alass(settings, reference_path, candidate_path, output_path, split=request.mode == "full",
                    env=audio.alass_env(settings) if is_audio else None)
    after_raw = subs.parse_srt(subs.decode_bytes(output_path.read_bytes()), raw=True)
    if len(after_raw) != len(aligned):
        log.warning("alass returned %d cues for %d", len(after_raw), len(aligned))
    correction = align.measure(aligned, after_raw)
    if not is_audio and len(correction.segments) > 1:
        after_raw, moved = align.refine_borders(aligned, after_raw, reference_aligned, correction.ratio)
        if moved:
            log.info("cut borders: %d cue(s) moved to the other side of a cut", moved)
            correction = align.measure(aligned, after_raw)
    corrected = _apply(candidate, aligned, after_raw, correction.ratio)

    if windows:
        check_windows = [tuple(w) for w in windows]
    else:
        duration = meta.get("durationMs") or (corrected[-1].end if corrected else 0)
        check_request = dataclasses.replace(request, mode="samples", sample_minutes=max(request.sample_minutes_steps))
        check_windows = _plan_windows("samples", duration, check_request) or []
    progress(f"{label} : vérification par fenêtre")
    corrected_aligned = _for_alignment(corrected)
    if is_audio:
        if windows:
            check_wavs = [(s, l, w) for s, l, w in reference["windows"]]
        else:
            check_wavs = [(s, l, _wav_slice(reference["timeline"], s, l, workdir / f"slice_{n}.wav"))
                          for n, (s, l) in enumerate(check_windows, start=1)]
        checks = audio.window_check(settings, corrected_aligned, check_wavs, workdir)
        counts = [len(subs.cues_in_range(corrected_aligned, s, s + l)) for s, l in check_windows]
    else:
        checks = align.window_check(settings, reference_aligned, corrected_aligned, check_windows, workdir)
        counts = [len(subs.cues_in_range(reference["cues"], s, s + l)) for s, l in check_windows]
    issues = _assess(request.mode, windows, counts, checks, has_match_rates=not is_audio)
    result = {
        "windows": [{"startMs": w[0], "durationMs": w[1]} for w in windows] if windows else None,
        "referenceCues": None if is_audio else len(reference["cues"]),
        "windowCues": counts,
        "correction": correction.to_dict(),
        "checks": checks,
        "issues": issues,
    }
    log.info("%s: %s, issues %s", label, json.dumps(result["correction"]), issues)
    return result, corrected


def _signed_gaps(corrected: list[subs.Cue], reference: list[subs.Cue]) -> tuple[int | None, float | None]:
    """Median of corrected.start - reference.start (cues within 1 s) and the share within 300 ms."""
    starts = sorted(c.start for c in corrected)
    gaps = []
    for cue in reference:
        i = bisect.bisect_left(starts, cue.start)
        near = [starts[k] for k in (i - 1, i) if 0 <= k < len(starts)]
        if near:
            best = min(near, key=lambda s: abs(s - cue.start))
            if abs(best - cue.start) <= 1000:
                gaps.append(best - cue.start)
    if not reference:
        return None, None
    close = sum(1 for g in gaps if abs(g) <= 300) / len(reference)
    return (int(statistics.median(gaps)) if gaps else None), round(close, 3)


def _zones_stage(settings: Settings, request: SyncRequest, candidate: list[subs.Cue], reference: dict,
                 meta: dict, workdir: Path, progress: Progress) -> tuple[dict | None, list[subs.Cue]]:
    """Samples that disagree and no full analysis: one offset per zone, cuts located
    with extra windows within the read budget (see zones.py)."""
    label = "Extraits et localisation des coupures"
    progress(label, stage="zones")
    zone_dir = workdir / "zones"
    zone_dir.mkdir(exist_ok=True)
    probe = media.probe(settings, request.video.url, request.video.allow_file)
    track = media.choose_reference_track(probe.subtitles, request.exclude_reference_languages)
    if track is None:
        return None, []
    count = [0]

    def fetch(start_ms: int, length_ms: int):
        count[0] += 1
        folder = zone_dir / f"extra_{count[0]}"
        folder.mkdir(exist_ok=True)
        cues, reads = _extract_reference(settings, request, probe, track, [(start_ms, length_ms)], folder,
                                         lambda step, stage=None, eta_s=None: None, label)
        return cues, sum(stats.bytes for stats in reads)

    window_ms = round((request.sample_minutes or request.sample_minutes_steps[0]) * 60_000)
    # Read through the index, an extra window costs a few KiB: the byte budget
    # only applies to files that are not indexed.
    budget = (1 << 62) if _indexed(settings, request, track) is not None else settings.cut_search_max_bytes
    initial = [(s, l, subs.cues_in_range(reference["cues"], s, s + l)) for s, l in meta["windows"]]
    result = zones.correct_by_zones(settings, candidate, _for_alignment(candidate), initial, fetch,
                                    meta["durationMs"], window_ms, settings.cut_search_precision_s * 1000,
                                    budget, zone_dir,
                                    lambda step: progress(f"{label} : {step}"),
                                    settings.cut_search_max_shift_s * 1000)
    if result is None:
        return None, []
    checks = []
    for window in result.windows:
        residual, rate = _signed_gaps(result.corrected, window.cues)
        checks.append({"startMs": window.start_ms, "durationMs": window.length_ms, "referenceCues": len(window.cues),
                       "residualMs": residual, "matchRate": rate, "added": window.added})
    issues = []
    if result.unresolved:
        issues.append("cutImprecise")
    rates = [c["matchRate"] for c in checks if c["matchRate"] is not None and c["referenceCues"] >= zones.MIN_WINDOW_CUES]
    if not rates or min(rates) < 0.5:
        issues.append("lowMatch")
    main = max(result.segments, key=lambda segment: segment["cues"])
    stage = {
        "name": "zones",
        "label": label,
        "read": {"cached": False, "bytes": result.read_bytes},
        "windows": [{"startMs": w.start_ms, "durationMs": w.length_ms, "added": w.added} for w in result.windows],
        "referenceCues": len(reference["cues"]) + sum(len(w.cues) for w in result.windows if w.added),
        "windowCues": [len(w.cues) for w in result.windows],
        "correction": {"ratio": result.ratio, "ratioLabel": align.ratio_label(result.ratio),
                       "offsetMs": main["offset_ms"], "segments": result.segments, "splits": len(result.cuts)},
        "checks": checks,
        "issues": issues,
        "cuts": [{"atMs": cut.at_ms, "uncertaintyMs": cut.uncertainty_ms} for cut in result.cuts],
        "extraWindows": sum(1 for w in result.windows if w.added),
        "budgetExhausted": result.budget_exhausted,
    }
    log.info("zones: %s", json.dumps({k: stage[k] for k in ("correction", "cuts", "extraWindows", "budgetExhausted")}))
    return stage, result.corrected


def _index_report(request: SyncRequest) -> dict | None:
    state = request.index_state
    reader = state.get("reader")
    if reader is None and not state.get("disabled"):
        return None
    counters = reader.counters if reader is not None else mkvindex.ReadCounters()
    return {"requests": counters.requests, "bytes": counters.bytes, "retries": counters.retries,
            "requestMs": round(counters.request_s * 1000, 1) if counters.request_s is not None else None,
            "timingReads": state.get("timingReads", 0), "disabled": state.get("disabled")}


def _size(size_bytes: int | None) -> str:
    if not size_bytes:
        return "taille inconnue"
    if size_bytes >= 1e9:
        return f"{size_bytes / 1e9:.1f} Go".replace(".", ",")
    return f"{size_bytes / 1e6:.0f} Mo"


def run_sync(settings: Settings, request: SyncRequest, workdir: Path, reference_cache: Path,
             progress: Progress = lambda step, stage=None, eta_s=None: None,
             interim: Interim | None = None) -> tuple[dict, str]:
    """Run one synchronization. Returns (report, corrected SRT text).

    auto, text reference: progressive calibration (progressive.py), the scene
    being played first, each result handed to `interim` as it comes; the full
    analysis only when the zones stay unreliable (and the file is under
    auto_full_max_bytes, or its track is read through the index within
    auto_full_max_targeted_s). auto, audio reference: the full analysis (or
    samples over auto_full_max_bytes). samples: short windows, widened when
    needed, zones when they disagree. window and full: one analysis.
    """
    request.resolved(settings)
    started = time.monotonic()
    reference_cache.mkdir(parents=True, exist_ok=True)
    request.index_state["cache_dir"] = reference_cache
    try:
        return _run_sync(settings, request, workdir, reference_cache, progress, started, interim)
    finally:
        reader = request.index_state.get("reader")
        if reader is not None:
            reader.close()


def _run_sync(settings: Settings, request: SyncRequest, workdir: Path, reference_cache: Path,
              progress: Progress, started: float, interim: Interim | None) -> tuple[dict, str]:

    progress("Lecture du sous-titre")
    candidate = _prepare_candidate(settings, request, workdir)

    plan: list[tuple[str, SyncRequest, str]] = []
    probe = None
    audio_full_skipped = None
    if request.mode == "auto":
        progress("Analyse de la vidéo", stage="scene")
        # Meilleur FR syncs several candidates on one video: one probe for all.
        probe = request.index_state.get("probe") or media.probe(settings, request.video.url, request.video.allow_file)
        request.index_state["probe"] = probe
        track = None
        if request.reference_kind != "audio":
            track = media.choose_reference_track(probe.subtitles, request.exclude_reference_languages)
        if track is not None:
            return _run_progressive(settings, request, candidate, probe, track, workdir, reference_cache, progress,
                                    interim, started)
        # Audio samples are not reliable on real films (music and noise around 3
        # short windows mislead the voice detection): the full analysis directly.
        if not probe.audio:
            raise SyncError("Ni piste de sous-titres texte ni piste audio dans la vidéo.")
        if probe.size_bytes and probe.size_bytes > request.auto_full_max_bytes:
            audio_full_skipped = probe.size_bytes
            log.info("auto, audio reference: full analysis skipped, %s > %s bytes",
                     probe.size_bytes, request.auto_full_max_bytes)
        else:
            plan.append(("full", dataclasses.replace(request, mode="full"), "Analyse complète (repli audio)"))
    if not plan and request.mode in ("auto", "samples"):
        for minutes in request.sample_minutes_steps:
            plan.append((f"samples-{_format_minutes(minutes)}",
                         dataclasses.replace(request, mode="samples", sample_minutes=minutes),
                         _stage_label("samples", minutes, request)))
    elif not plan:
        plan.append((request.mode, request, _stage_label(request.mode, None, request)))

    stages: list[dict] = []
    best: tuple[dict, list[subs.Cue], dict] | None = None
    meta: dict = {}
    for index, (name, stage_request, label) in enumerate(plan):
        progress(f"{label}", stage=name)
        stage_dir = workdir / name
        stage_dir.mkdir(exist_ok=True)
        reference, meta, read = _reference(settings, stage_request, stage_dir, reference_cache, progress, label,
                                           probe if index == 0 else None)
        result, corrected = _align(settings, stage_request, candidate, reference, meta, stage_dir, progress, label)
        stages.append({"name": name, "label": label, "read": read, **result})
        if corrected:
            best = (stages[-1], corrected, meta)
        if not result["issues"]:
            break
        # Wider windows only help when the short ones hold too few cues. Windows
        # that disagree with enough cues each point to a cut: widening would read
        # more for nothing, auto goes straight to the full analysis.
        if "fewCues" not in result["issues"]:
            break
        if index + 1 < len(plan):
            log.info("%s not trustworthy (%s): widening", label, result["issues"])

    warnings: list[str] = []
    last = stages[-1]
    # Samples mode, windows that disagree: zones.
    if last["name"].startswith("samples") and "cut" in last["issues"] and meta.get("method") == "subtitles":
        zone_stage, zone_corrected = _zones_stage(settings, stage_request, candidate, reference, meta, workdir,
                                                  progress)
        if zone_stage is not None:
            stages.append(zone_stage)
            best = (zone_stage, zone_corrected, meta)
            advice = _full_advice(None, meta)
            if zone_stage["budgetExhausted"]:
                warnings.append(f"Coupures localisées à quelques minutes près seulement (budget de lecture de "
                                f"{_size(settings.cut_search_max_bytes)} atteint) : l'analyse complète est plus "
                                f"sûre ({advice}).")
            elif "cutImprecise" in zone_stage["issues"]:
                # Not the budget: some intervals have no usable cue (music, silence) to place the cut.
                warnings.append("Certaines coupures localisées à quelques minutes près seulement (passages sans "
                                f"répliques exploitables) : l'analyse complète est plus sûre ({advice}).")
    if audio_full_skipped:
        warnings.append("Repli audio : les extraits sont peu fiables, analyse complète conseillée "
                        f"(mode Complet, environ {_size(audio_full_skipped)} à lire).")

    if best is None:
        raise SyncError("La piste de référence contient trop peu de répliques dans les fenêtres analysées.")
    report, srt = _make_report(request, best, stages, warnings, started, audio_full_skipped)
    log.info("result: %s", json.dumps({k: report[k] for k in ("mode", "stage", "correction", "warnings")},
                                      ensure_ascii=False))
    return report, srt


def _quiet(step, stage=None, eta_s=None) -> None:
    pass


def _clock_s(ms: int) -> str:
    """Position for the toast: 1 h 05 or 12 min."""
    minutes = ms // 60_000
    return f"{minutes // 60} h {minutes % 60:02d}" if minutes >= 60 else f"{minutes} min"


def _requests(request: SyncRequest) -> int:
    reader = request.index_state.get("reader")
    return reader.counters.requests if reader is not None else 0


def _progressive_stage(engine: progressive.Engine, result: progressive.Result, issues: list[str]) -> dict:
    checks = []
    for window in result.windows:
        residual, rate = _signed_gaps(result.corrected, window.cues)
        checks.append({"startMs": window.start_ms, "durationMs": window.length_ms, "referenceCues": len(window.cues),
                       "residualMs": residual, "matchRate": rate, "added": True,
                       "trusted": window.offsets.get(result.ratio) is not None})
    main = max(result.segments, key=lambda segment: segment["cues"])
    return {
        "name": "zones",
        "label": "Calage progressif",
        "read": {"cached": False, "bytes": engine.read_bytes},
        "windows": [{"startMs": w.start_ms, "durationMs": w.length_ms} for w in result.windows],
        "referenceCues": sum(len(w.cues) for w in result.windows),
        "windowCues": [len(w.cues) for w in result.windows],
        "correction": {"ratio": result.ratio, "ratioLabel": align.ratio_label(result.ratio),
                       "offsetMs": main["offset_ms"], "segments": result.segments, "splits": len(result.cuts)},
        "checks": checks,
        "issues": issues,
        "cuts": [{"atMs": cut.at_ms, "uncertaintyMs": cut.uncertainty_ms} for cut in result.cuts],
        "windowsRead": len(result.windows),
        "budgetExhausted": engine.budget_exhausted,
    }


def _progressive(settings: Settings, request: SyncRequest, candidate: list[subs.Cue], probe: media.ProbeResult,
                 track: media.SubtitleTrack, meta: dict, workdir: Path, progress: Progress, interim: Interim | None,
                 started: float) -> tuple[progressive.Engine, progressive.Result | None, list[str], dict]:
    """Scene first, then the part to come, then the part already seen (see progressive.py).

    Each result is handed to `interim` when a cue moves by more than 50 ms: at
    once for the scene, after a seek, or when cues within interim_horizon_s
    after the player move; otherwise at most every interim_min_interval_s."""
    folder = workdir / "progressive"
    folder.mkdir(exist_ok=True)
    indexed = _indexed(settings, request, track)
    duration = probe.duration_ms or (max(c.end for c in candidate) + 600_000)
    reads = [0]

    shared = request.index_state

    def remember(start_ms: int, end_ms: int, cues: list[subs.Cue]) -> None:
        # What was read, in player time: Meilleur FR scores every candidate on it.
        shared.setdefault("covered", []).append((start_ms, end_ms))
        known = shared.setdefault("refCues", {})
        for cue in cues:
            known[(cue.start, cue.end, cue.text)] = cue

    def fetch(start_ms: int, end_ms: int):
        if indexed is not None and not shared.get("disabled"):
            result = _index_read(settings, request, indexed, start_ms + probe.start_ms, end_ms + probe.start_ms)
            if result is not None:
                cues = _to_player_time(result[0], probe.start_ms)
                remember(start_ms, end_ms, cues)
                return cues, result[1].bytes
        if shared.get("budget"):
            # Request budget spent: the zones stand with what was read (issue "budget").
            engine.budget_exhausted = True
            return None
        if shared.get("frozen"):
            # Meilleur FR, after the first candidate: no new read of the video.
            cues = [subs.Cue(c.start, c.end, c.text) for c in shared.get("refCues", {}).values()
                    if start_ms <= c.start < end_ms]
            return sorted(cues, key=lambda c: c.start), 0
        reads[0] += 1
        where = folder / f"read_{reads[0]}"
        where.mkdir()
        cues, stats = _extract_reference(settings, request, probe, track, [(start_ms, end_ms - start_ms)], where,
                                         _quiet, "")
        remember(start_ms, end_ms, cues)
        return cues, sum(s.bytes for s in stats)

    plan = progressive.Plan(
        window_ms=settings.progressive_window_s * 1000,
        spacing_ms=settings.progressive_spacing_s * 1000,
        precision_ms=settings.cut_search_precision_s * 1000,
        first_shift_ms=settings.first_max_shift_s * 1000,
        shift_ms=settings.cut_search_max_shift_s * 1000,
        # Read through the index, a window costs a few KiB: the byte budget only
        # applies to files that are not indexed.
        budget_bytes=(1 << 62) if indexed is not None else settings.cut_search_max_bytes,
    )
    engine = progressive.Engine(settings, candidate, _for_alignment(candidate), duration, fetch, folder, plan)
    position = request.position or progressive.Position(0, playing=False)
    timeline: dict = {"positionMs": position.current()[0], "indexed": indexed is not None}
    state = {"published": None, "at": 0.0, "pending": False}

    def publish(reason: str, force: bool = False) -> None:
        result = engine.result()
        if result is None:
            return
        changed = progressive.moved(state["published"], result.timings)
        if not changed:
            state["pending"] = False
            return
        p, _ = position.current()
        near = any(p - 30_000 <= start <= p + settings.interim_horizon_s * 1000 for start in changed)
        if not (force or near or time.monotonic() - state["at"] >= settings.interim_min_interval_s):
            state["pending"] = True
            return
        if "firstS" not in timeline:
            timeline.update(firstS=round(time.monotonic() - started, 1), firstRequests=_requests(request),
                            firstWindows=len(engine.windows))
        state.update(published=result.timings, at=time.monotonic(), pending=False)
        if interim is None:
            return
        stage = _progressive_stage(engine, result, [])
        report, srt = _make_report(request, (stage, result.corrected, meta), [stage], [], started, None)
        report.update(interim=reason, timeline=dict(timeline))
        log.info("interim (%s): %s", reason, summary(report))
        interim(report, srt, reason)

    seeks_seen = 0
    loop_started = time.monotonic()
    while True:
        p, seeks = position.current()
        seek = seeks != seeks_seen
        seeks_seen = seeks
        task = engine.next_task(p)
        if task is None or (not task.ahead and "aheadS" not in timeline):
            if "aheadS" not in timeline:
                timeline.update(aheadS=round(time.monotonic() - started, 1), aheadRequests=_requests(request),
                                aheadWindows=len(engine.windows))
                publish("ahead", force=state["pending"])
            if task is None:
                break
        done = len(engine.windows)
        rate = (time.monotonic() - loop_started) / done if done else None
        # Rough time left: windows still to read on both sides, at the pace so far.
        left = (duration / (plan.spacing_ms + plan.window_ms)) - done
        eta = round(max(0.0, left) * rate) if rate and left > 0 else None
        if task.kind == "scene":
            progress("Calage sur la nouvelle position" if seek and state["published"] else "Calage sur la scène en cours",
                     stage="scene")
        elif task.kind == "cut":
            progress(f"Localisation d'une coupure vers {_clock_s(task.start_ms)}",
                     stage="ahead" if task.ahead else "behind", eta_s=eta)
        elif task.ahead:
            progress(f"Partie à venir : extrait vers {_clock_s(task.start_ms)}", stage="ahead", eta_s=eta)
        else:
            progress(f"Partie déjà vue : extrait vers {_clock_s(task.start_ms)}", stage="behind", eta_s=eta)
        engine.run_task(task)
        engine.choose_ratio()
        if task.kind == "scene":
            publish("seek" if state["published"] is not None else "scene", force=True)
        else:
            publish("progress", force=state["published"] is None)
    result = engine.result()
    issues = engine.unreliable(result)
    timeline.update(windows=len(engine.windows), trusted=len(engine.trusted()), seeks=seeks_seen,
                    zonesS=round(time.monotonic() - started, 1), zonesRequests=_requests(request))
    log.info("progressive: %s, issues %s", json.dumps(timeline), issues)
    return engine, result, issues, timeline


def _run_progressive(settings: Settings, request: SyncRequest, candidate: list[subs.Cue], probe: media.ProbeResult,
                     track: media.SubtitleTrack, workdir: Path, reference_cache: Path, progress: Progress,
                     interim: Interim | None, started: float) -> tuple[dict, str]:
    log.info("reference track: %s, player at %s", track.describe(),
             request.position.current()[0] if request.position else None)
    meta = {"method": "subtitles", "source": track.describe(), "windows": None, "durationMs": probe.duration_ms,
            "sizeBytes": probe.size_bytes}
    engine, result, issues, timeline = _progressive(settings, request, candidate, probe, track, meta, workdir,
                                                    progress, interim, started)
    stages: list[dict] = []
    warnings: list[str] = []
    best = None
    if result is not None:
        stage = _progressive_stage(engine, result, issues)
        stages.append(stage)
        best = (stage, result.corrected, meta)
    auto_full = None
    if issues:
        auto_full = _auto_full_plan(settings, request, meta, reference_cache)
        reasons = {"cutImprecise": "coupures mal placées", "fewTrusted": "peu d'extraits fiables",
                   "noTrustedWindow": "aucun extrait fiable", "budget": "budget de lecture atteint"}
        why = ", ".join(reasons.get(issue, issue) for issue in issues)
        if auto_full["run"]:
            label = f"Analyse complète ({why})"
            progress(label, stage="full", eta_s=auto_full.get("estimateS"))
            full_request = dataclasses.replace(request, mode="full")
            stage_dir = workdir / "full"
            stage_dir.mkdir(exist_ok=True)
            reference, full_meta, read = _reference(settings, full_request, stage_dir, reference_cache, progress,
                                                    label, probe)
            full, corrected = _align(settings, full_request, candidate, reference, full_meta, stage_dir, progress,
                                     label)
            stages.append({"name": "full", "label": label, "read": read, **full})
            if corrected:
                best = (stages[-1], corrected, full_meta)
        elif best is not None:
            warnings.append(f"Zones peu fiables ({why}) : analyse complète conseillée (mode Complet, "
                            f"{_full_advice(auto_full, meta)}).")
            log.info("auto: full analysis skipped: %s", auto_full)
    if best is None:
        raise SyncError("Aucun extrait fiable : la piste de référence ne correspond pas au sous-titre "
                        "(essaie le mode Complet).")
    report, srt = _make_report(request, best, stages, warnings, started, None)
    timeline.update(totalS=round(time.monotonic() - started, 1), requests=_requests(request))
    report.update(autoFull=auto_full, timeline=timeline)
    log.info("result: %s", json.dumps({k: report[k] for k in ("mode", "stage", "correction", "warnings", "timeline")},
                                      ensure_ascii=False))
    return report, srt


def _auto_full_plan(settings: Settings, request: SyncRequest, meta: dict, reference_cache: Path) -> dict:
    """Whether auto goes on to the full analysis, and why.

    Under auto_full_max_bytes, always (as before). Over it, a reference track
    indexed in the Cues of a remote file is read block by block: the time, not
    the size, then decides, against auto_full_max_targeted_s. Torrents (local
    streaming server) keep the size rule: each targeted read fetches whole pieces.
    """
    full_request = dataclasses.replace(request, mode="full")
    if (reference_cache / f"{full_request.reference_key()}.srt").is_file():
        return {"run": True, "by": "cache"}
    size = meta.get("sizeBytes") or 0
    if size <= request.auto_full_max_bytes:
        return {"run": True, "by": "size", "sizeBytes": size}
    plan = {"run": False, "by": "size", "sizeBytes": size, "maxBytes": request.auto_full_max_bytes}
    if meta.get("method") != "subtitles" or _is_local(request.video.url):
        return plan
    probe = media.probe(settings, request.video.url, request.video.allow_file)
    track = media.choose_reference_track(probe.subtitles, request.exclude_reference_languages)
    indexed = _indexed(settings, request, track) if track is not None else None
    if indexed is None:
        return plan
    decision = _full_read_decision(settings, request, probe, indexed)
    if decision["method"] != "targeted":
        return plan
    plan.update(by="time", estimateS=decision["targetedS"], maxS=settings.auto_full_max_targeted_s,
                run=decision["targetedS"] < settings.auto_full_max_targeted_s)
    log.info("auto: targeted full read estimated at %.0f s (limit %d s): %s", decision["targetedS"],
             settings.auto_full_max_targeted_s, "run" if plan["run"] else "skip")
    return plan


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes >= 1 else f"{round(seconds)} s"


def _full_advice(auto_full: dict | None, meta: dict) -> str:
    """How long the full analysis would take, for the toast."""
    if auto_full and auto_full.get("by") == "time":
        return f"environ {_duration(auto_full['estimateS'])} en lecture ciblée"
    return f"environ {_size(meta.get('sizeBytes'))} à lire"


def _make_report(request: SyncRequest, best: tuple[dict, list[subs.Cue], dict], stages: list[dict],
                 warnings: list[str], started: float, audio_full_skipped: int | None) -> tuple[dict, str]:
    final, corrected, meta = best
    warnings = list(warnings)
    issues = final["issues"]
    # A framerate ratio is announced only if it explains the windows.
    ratio_trusted = final["name"] in ("full", "zones") or "cut" not in issues
    if final["name"] == "full":
        if "cut" in issues:
            warnings.append("Décalages différents selon les fenêtres : résultat à vérifier.")
    elif "cut" in issues and request.mode != "auto":
        warnings.append("Décalages différents selon les fenêtres : coupures probables, essaie l'analyse complète.")
    if meta["method"] == "audio" and final["name"] != "full" and not audio_full_skipped:
        warnings.append("Repli audio : résultat peu fiable dans ce mode, préfère l'analyse complète.")
    if "lowMatch" in issues and not any("confiance" in w for w in warnings):
        warnings.append("Correspondance faible sur une partie de la vidéo : résultat à vérifier.")
    report = {
        "version": VERSION,
        "mode": request.mode,
        "stage": final["name"],
        "stageLabel": final["label"],
        "method": meta["method"],
        "reference": meta["source"],
        "windows": final["windows"],
        "correction": final["correction"],
        "ratioTrusted": ratio_trusted,
        "cuts": final.get("cuts"),
        "extraWindows": final.get("extraWindows"),
        "windowsRead": final.get("windowsRead"),
        "checks": final["checks"],
        "warnings": warnings,
        "cues": len(corrected),
        "stages": [{k: v for k, v in stage.items() if k != "checks"} for stage in stages],
        "read": {"bytes": sum(stage["read"]["bytes"] for stage in stages),
                 "cached": all(stage["read"].get("cached") for stage in stages)},
        "sizeBytes": meta.get("sizeBytes"),
        "fullRead": request.index_state.get("fullRead"),
        "indexRead": _index_report(request),
        "elapsedS": round(time.monotonic() - started, 2),
    }
    return report, subs.write_srt(corrected)


def _clock(ms: int) -> str:
    minutes = round(ms / 60_000)
    return f"{minutes // 60} h {minutes % 60:02d}" if minutes >= 60 else f"{minutes} min"


def summary(report: dict) -> str:
    """One line in French for the toast."""
    if report.get("kind") == "best":
        return report["summary"]
    correction = report["correction"]
    if report["method"] == "subtitles":
        method = "sous-titres intégrés"
    else:
        reference = report.get("reference") or {}
        language = reference.get("language")
        name = (language if language and language != "und" else None) or reference.get("title") \
            or f"piste {reference.get('audioIndex', 0) + 1}"
        method = f"audio ({name})"
    parts = [method, report.get("stageLabel", "").lower() or report["mode"]]
    offset = correction["offsetMs"] / 1000
    parts.append(f"décalage {offset:+.2f} s".replace(".", ","))
    if not report.get("ratioTrusted", True):
        pass
    elif correction["ratioLabel"]:
        parts.append(f"framerate {correction['ratioLabel']}")
    elif abs(correction["ratio"] - 1) >= align.RATIO_TOLERANCE:
        parts.append(f"ratio {correction['ratio']:.4f}".replace(".", ","))
    if report.get("cuts"):
        cuts = report["cuts"]
        spread = max(cut["uncertaintyMs"] for cut in cuts)
        where = ", ".join(_clock(cut["atMs"]) for cut in cuts)
        parts.append(f"{len(cuts)} coupure(s) vers {where} (± {max(1, round(spread / 60_000))} min)")
        if report.get("extraWindows"):
            parts.append(f"{report['extraWindows']} extrait(s) en plus")
    if report.get("windowsRead"):
        parts.append(f"{report['windowsRead']} extrait(s) lus")
    elif correction["splits"]:
        offsets = ", ".join(f"{s['offset_ms'] / 1000:+.1f} s".replace(".", ",") for s in correction["segments"][:4])
        parts.append(f"{correction['splits']} coupure(s) ({offsets})")
    if report.get("stage") == "window":
        parts.append("coupures non détectables dans ce mode (début seul)")
    return " · ".join(parts)
