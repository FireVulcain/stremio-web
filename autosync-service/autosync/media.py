"""ffprobe and ffmpeg wrappers.

Every call uses an argument list (never a shell) and a protocol whitelist.
Remote inputs only get network protocols; local files are only reachable from
the CLI, which passes allow_file=True.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings

log = logging.getLogger("autosync.media")

NETWORK_PROTOCOLS = "http,https,tcp,tls,crypto"
TEXT_SUBTITLE_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
IMAGE_SUBTITLE_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}
ENGLISH = {"eng", "en", "english"}
# Codes that name the same language in container tags (ISO 639-1, 639-2/B and /T).
LANGUAGE_GROUPS = [
    {"fr", "fre", "fra", "french"},
    {"en", "eng", "english"},
    {"es", "spa", "spanish"},
    {"de", "ger", "deu", "german"},
    {"it", "ita", "italian"},
    {"pt", "por", "portuguese"},
]
# Printed by libavformat at verbose level when an input is closed.
_AVIO_STATS = re.compile(rb"Statistics: (\d+) bytes read, (\d+) seeks")


def expand_languages(codes) -> set[str]:
    wanted = {code.strip().lower() for code in codes or [] if code.strip()}
    for group in LANGUAGE_GROUPS:
        if wanted & group:
            wanted |= group
    return wanted


@dataclass
class ReadStats:
    """Bytes actually read from the input by ffmpeg/ffprobe (AVIO statistics)."""
    bytes: int = 0
    seeks: int = 0

    def add(self, other: "ReadStats") -> "ReadStats":
        self.bytes += other.bytes
        self.seeks += other.seeks
        return self


def read_stats(result: subprocess.CompletedProcess) -> ReadStats:
    stats = ReadStats()
    for match in _AVIO_STATS.finditer(result.stderr or b""):
        stats.bytes += int(match.group(1))
        stats.seeks += int(match.group(2))
    return stats


class MediaError(RuntimeError):
    pass


@dataclass
class SubtitleTrack:
    index: int  # absolute stream index in the container
    sub_index: int  # index among subtitle streams (for -map 0:s:N)
    codec: str
    language: str
    title: str
    forced: bool
    hearing_impaired: bool

    @property
    def is_text(self) -> bool:
        return self.codec in TEXT_SUBTITLE_CODECS

    def describe(self) -> dict:
        return {
            "index": self.index,
            "codec": self.codec,
            "language": self.language or None,
            "title": self.title or None,
            "forced": self.forced,
        }


@dataclass
class AudioTrack:
    index: int  # absolute stream index in the container
    audio_index: int  # index among audio streams (0:a:N), same order as the player's list
    codec: str
    language: str
    title: str
    default: bool
    channels: int | None

    def describe(self) -> dict:
        return {"index": self.index, "audioIndex": self.audio_index, "codec": self.codec,
                "language": self.language or None, "title": self.title or None}


@dataclass
class ProbeResult:
    duration_ms: int | None
    start_ms: int
    subtitles: list[SubtitleTrack]
    has_audio: bool
    read: ReadStats
    size_bytes: int | None = None
    audio: list[AudioTrack] = field(default_factory=list)


def _input_args(source: str, allow_file: bool) -> list[str]:
    protocols = NETWORK_PROTOCOLS + (",file" if allow_file else "")
    args = ["-protocol_whitelist", protocols]
    if source.startswith(("http://", "https://")):
        args += [
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_on_network_error", "1",
            "-reconnect_delay_max", "5",
            "-rw_timeout", "20000000",
        ]
    return args


def run(args: list[str], timeout: int, what: str, env: dict | None = None) -> subprocess.CompletedProcess:
    started = time.monotonic()
    log.debug("run %s: %s", what, " ".join(args))
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            shell=False,
            env={**os.environ, **env} if env else None,
            # Under pythonw (launcher) a console tool would open a window.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as error:
        raise MediaError(f"{what}: timeout after {timeout} s") from error
    elapsed = time.monotonic() - started
    if result.returncode != 0:
        lines = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
        tail = [line for line in lines if "Statistics:" not in line][-3:]
        raise MediaError(f"{what}: exit code {result.returncode}: {' | '.join(tail)}")
    log.info("%s done in %.1f s", what, elapsed)
    return result


def probe(settings: Settings, source: str, allow_file: bool = False) -> ProbeResult:
    args = [settings.ffprobe, "-v", "verbose", *_input_args(source, allow_file),
            "-show_streams", "-show_format", "-of", "json", source]
    result = run(args, settings.timeout_probe_s, "ffprobe")
    data = json.loads(result.stdout or b"{}")
    duration = data.get("format", {}).get("duration")
    start_time = data.get("format", {}).get("start_time")
    subtitles: list[SubtitleTrack] = []
    audio: list[AudioTrack] = []
    for stream in data.get("streams", []):
        kind = stream.get("codec_type")
        tags = {key.lower(): value for key, value in (stream.get("tags") or {}).items()}
        disposition = stream.get("disposition") or {}
        if kind == "audio":
            audio.append(AudioTrack(
                index=stream["index"],
                audio_index=len(audio),
                codec=(stream.get("codec_name") or "").lower(),
                language=(tags.get("language") or "").lower(),
                title=tags.get("title", ""),
                default=bool(disposition.get("default")),
                channels=stream.get("channels"),
            ))
        if kind != "subtitle":
            continue
        title = tags.get("title", "")
        lowered = title.lower()
        subtitles.append(SubtitleTrack(
            index=stream["index"],
            sub_index=len(subtitles),
            codec=(stream.get("codec_name") or "").lower(),
            language=(tags.get("language") or "").lower(),
            title=title,
            forced=bool(disposition.get("forced")) or "forced" in lowered,
            hearing_impaired=bool(disposition.get("hearing_impaired")) or "sdh" in lowered or "cc" == lowered.strip(),
        ))
    return ProbeResult(
        duration_ms=int(float(duration) * 1000) if duration else None,
        start_ms=int(round(float(start_time) * 1000)) if start_time else 0,
        subtitles=subtitles,
        has_audio=bool(audio),
        read=read_stats(result),
        audio=audio,
        size_bytes=int(data["format"]["size"]) if data.get("format", {}).get("size") else None,
    )


def choose_reference_track(tracks: list[SubtitleTrack], exclude_languages=None) -> SubtitleTrack | None:
    """English first, regular before SDH, forced tracks last; text tracks only.

    exclude_languages drops tracks in those languages (tests use it to keep the
    ground truth track out of the reference choice).
    """
    excluded = expand_languages(exclude_languages)
    text_tracks = [track for track in tracks if track.is_text and track.language not in excluded]
    if not text_tracks:
        return None

    def rank(track: SubtitleTrack) -> tuple:
        return (
            track.forced,
            track.language not in ENGLISH,
            track.hearing_impaired,
            track.sub_index,
        )

    return sorted(text_tracks, key=rank)[0]


def extract_subtitle_window(settings: Settings, source: str, track: SubtitleTrack, output: Path,
                            start_ms: int | None, duration_ms: int | None, start_time_ms: int = 0,
                            allow_file: bool = False) -> ReadStats:
    """Extract one subtitle track to SRT, in absolute container time (pts).

    - -ss before -i seeks with the container index (fast, partial read).
    - -copyts keeps absolute timestamps. Without it, MP4 subtitles come back
      relative to the keyframe ffmpeg landed on, not to -ss (off by up to the
      keyframe interval).
    - -to after -i (output option, absolute with -copyts) stops the read at the
      end of the window. A -t before -i does not stop it when only a subtitle
      stream is mapped: the whole rest of the file would be read.
    The caller converts pts to player time (minus the container start_time).
    Returns what ffmpeg read from the input.
    """
    args = [settings.ffmpeg, "-hide_banner", "-nostdin", "-v", "verbose", "-y", *_input_args(source, allow_file)]
    if start_ms is not None and start_ms > 0:
        args += ["-ss", f"{(start_ms + start_time_ms) / 1000:.3f}"]
    args += ["-copyts", "-i", source, "-map", f"0:{track.index}"]
    if duration_ms is not None:
        args += ["-to", f"{((start_ms or 0) + start_time_ms + duration_ms) / 1000:.3f}"]
    args += ["-c:s", "srt", "-f", "srt", str(output)]
    timeout = settings.timeout_full_s if duration_ms is None else settings.timeout_window_s
    stats = read_stats(run(args, timeout, f"ffmpeg subtitle track {track.index} window {start_ms}+{duration_ms}"))
    log.info("read %.1f MiB, %d seeks", stats.bytes / 1048576, stats.seeks)
    return stats


AUDIO_RATE = 8000  # alass resamples to 8 kHz for its voice activity detection anyway


def choose_audio_track(tracks: list[AudioTrack], wanted: dict | None) -> AudioTrack | None:
    """The audio track the player plays.

    wanted comes from the page: {"ordinal": N, "lang": ..., "label": ...}, where N
    is the position in the player's audio list (container order for mpv). The
    language is checked when both sides have one; on a mismatch the first track
    in that language wins. Without a choice: the default track, else the first.
    """
    if not tracks:
        return None
    wanted = wanted or {}
    ordinal = wanted.get("ordinal")
    lang = expand_languages([wanted.get("lang") or ""])
    if isinstance(ordinal, int) and 0 <= ordinal < len(tracks):
        track = tracks[ordinal]
        if not lang or not track.language or track.language in lang:
            return track
    if lang:
        for track in tracks:
            if track.language in lang:
                return track
    return next((track for track in tracks if track.default), tracks[0])


def extract_audio_window(settings: Settings, source: str, track: AudioTrack, output: Path,
                         start_ms: int | None, duration_ms: int | None, allow_file: bool = False) -> ReadStats:
    """Decode one audio track to 8 kHz mono WAV, in player time.

    -ss before -i is accurate when decoding and relative to the container
    start_time, so the WAV starts at player time start_ms. aresample with
    first_pts=0 pads with silence when the audio track starts late, and keeps
    gaps in the stream as silence.
    """
    args = [settings.ffmpeg, "-hide_banner", "-nostdin", "-v", "verbose", "-y", *_input_args(source, allow_file)]
    if start_ms is not None and start_ms > 0:
        args += ["-ss", f"{start_ms / 1000:.3f}"]
    args += ["-i", source, "-map", f"0:a:{track.audio_index}", "-vn", "-sn", "-dn",
             "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", str(AUDIO_RATE)]
    if duration_ms is not None:
        args += ["-t", f"{duration_ms / 1000:.3f}"]
    args += ["-c:a", "pcm_s16le", "-f", "wav", str(output)]
    timeout = settings.timeout_full_s if duration_ms is None else settings.timeout_window_s
    stats = read_stats(run(args, timeout, f"ffmpeg audio track {track.index} window {start_ms}+{duration_ms}"))
    log.info("read %.1f MiB, %d seeks", stats.bytes / 1048576, stats.seeks)
    return stats


def convert_to_srt(settings: Settings, source: Path, output: Path) -> None:
    """Convert a local ASS/SSA/VTT/MicroDVD file to SRT with ffmpeg."""
    args = [settings.ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y",
            "-protocol_whitelist", "file", "-sub_charenc", "UTF-8",
            "-i", str(source), "-c:s", "srt", "-f", "srt", str(output)]
    run(args, settings.timeout_probe_s, f"ffmpeg convert {source.suffix} to srt")
