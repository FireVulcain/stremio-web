"""Subtitle helpers: decoding, SRT parsing and writing, format detection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from charset_normalizer import from_bytes

_TIME = r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
_TIMING_LINE = re.compile(rf"^\s*{_TIME}\s*-->\s*{_TIME}")


@dataclass
class Cue:
    start: int  # milliseconds
    end: int
    text: str


def decode_bytes(data: bytes) -> str:
    """Decode subtitle bytes: BOM and UTF-8 first, then charset detection."""
    for bom, encoding in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(bom):
            return data[len(bom):].decode(encoding, errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    best = from_bytes(data).best()
    if best is not None:
        return str(best)
    return data.decode("cp1252", errors="replace")


def detect_format(text: str) -> str:
    head = text.lstrip()[:2000]
    if head.startswith("WEBVTT"):
        return "vtt"
    if "[Script Info]" in head or "[V4+ Styles]" in head or "[V4 Styles]" in head or "[Events]" in head:
        return "ass"
    if _TIMING_LINE.search(head.replace("\r", "")) or re.search(rf"{_TIME}\s*-->", head):
        return "srt"
    if re.match(r"^\{\d+\}\{\d+\}", head):
        return "microdvd"
    return "unknown"


def _to_ms(h: str, m: str, s: str, frac: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(frac.ljust(3, "0")[:3])


def parse_srt(text: str, raw: bool = False) -> list[Cue]:
    """Parse SRT. raw=True keeps file order and empty cues (to pair alass input and output)."""
    cues: list[Cue] = []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines):
        match = _TIMING_LINE.match(lines[i])
        if not match:
            i += 1
            continue
        g = match.groups()
        start, end = _to_ms(*g[0:4]), _to_ms(*g[4:8])
        i += 1
        body: list[str] = []
        while i < len(lines) and lines[i].strip() != "":
            # A timing line without a blank line before it starts a new cue.
            if _TIMING_LINE.match(lines[i]) and body and body[-1].strip().isdigit():
                body.pop()
                break
            body.append(lines[i])
            i += 1
        if raw or end > start:
            cues.append(Cue(start, end, "\n".join(body).strip()))
    if not raw:
        cues.sort(key=lambda cue: (cue.start, cue.end))
    return cues


def format_time(ms: int) -> str:
    ms = max(0, int(round(ms)))
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, rest = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{rest:03d}"


def write_srt(cues: list[Cue]) -> str:
    out = []
    for index, cue in enumerate(cues, start=1):
        out.append(f"{index}\n{format_time(cue.start)} --> {format_time(cue.end)}\n{cue.text}\n")
    return "\n".join(out)


def save_srt(cues: list[Cue], path: Path) -> None:
    path.write_text(write_srt(cues), encoding="utf-8", newline="\n")


def load_srt(path: Path) -> list[Cue]:
    return parse_srt(decode_bytes(path.read_bytes()))


def cues_in_range(cues: list[Cue], start_ms: int, end_ms: int) -> list[Cue]:
    return [cue for cue in cues if cue.start >= start_ms and cue.start < end_ms]
