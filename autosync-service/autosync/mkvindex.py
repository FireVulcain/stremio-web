"""Targeted read of a subtitle track through the Matroska Cues.

mkvmerge indexes every block of a subtitle track in the Cues (CueTrackPositions
with CueRelativePosition and CueDuration). With the Cues, the reference cues of
a window are a few small reads instead of the whole window of video: about
30 requests of 1 KiB for 2 minutes, where ffmpeg reads 1.2 GB on a 98 GB remux.

Reads go through RangeReader: one persistent connection, a request rate and a
byte rate cap, exponential backoff on errors, and ReadRefused when the server
says no, so that the caller falls back to ffmpeg. No user agent tricks, no
connection rotation: a refusal is final for the job.

Real-Debrid answers a multi-range request (bytes=a-b,c-d) with the whole file
(tested 2026-12-08): ranges are always sent one by one, and a response longer
than asked is cut short by closing the connection.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import struct
import threading
import time
import urllib.parse
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import subs
from .config import VERSION, Settings

log = logging.getLogger("autosync.mkvindex")

SEGMENT, SEEKHEAD, SEEK, SEEKID, SEEKPOS = 0x18538067, 0x114D9B74, 0x4DBB, 0x53AB, 0x53AC
INFO, SCALE = 0x1549A966, 0x2AD7B1
TRACKS, ENTRY, NUMBER, TYPE, CODEC = 0x1654AE6B, 0xAE, 0xD7, 0x83, 0x86
ENCODINGS, ENCODING, COMPRESSION, COMP_ALGO, COMP_SETTINGS = 0x6D80, 0x6240, 0x5034, 0x4254, 0x4255
ENC_SCOPE = 0x5032
CUES, POINT, TIME, POS, TRACK, CLUSTERPOS, RELPOS, CUEDUR = 0x1C53BB6B, 0xBB, 0xB3, 0xB7, 0xF7, 0xF1, 0xF0, 0xB2
SIMPLEBLOCK, BLOCKGROUP, BLOCK, BLOCKDUR = 0xA3, 0xA0, 0xA1, 0x9B
DURATION, VIDEO, PIXW, PIXH, COLOUR, TRANSFER = 0x4489, 0xE0, 0xB0, 0xBA, 0x55B0, 0x55BA

TEXT_CODECS = {"S_TEXT/UTF8": "subrip", "S_TEXT/ASS": "ass", "S_TEXT/SSA": "ass", "S_TEXT/WEBVTT": "webvtt",
               "S_TEXT/ASCII": "subrip"}
FFPROBE_CODECS = {"subrip": "subrip", "srt": "subrip", "ass": "ass", "ssa": "ass", "webvtt": "webvtt",
                  "text": "subrip"}
# 2: the video track (key frames, TrackEntry, EBML header) for the seek-bar
# thumbnails (thumbs.py). A format 1 cache is read again once.
INDEX_FORMAT = 2
BLOCK_READ = 1024
MAX_HEADER = 12  # cluster ID (4) + size (up to 8)
MIN_HEADER = 5
# A subtitle block is a few hundred bytes. A larger size means the byte scanned
# was not a block ID (a byte of the cluster size, for instance): never read it.
MAX_BLOCK_BYTES = 256 * 1024


class ReadRefused(Exception):
    """The server refuses targeted reads (status, repeated errors): use ffmpeg."""


class RequestBudget(ReadRefused):
    """index_max_requests_per_job reached on a remote file."""


class NotIndexed(Exception):
    """No usable Cues for this track (not Matroska, no Cues, track not indexed)."""


@dataclass
class ReadCounters:
    requests: int = 0
    bytes: int = 0
    seconds: float = 0.0
    retries: int = 0

    @property
    def request_s(self) -> float | None:
        return self.seconds / self.requests if self.requests else None


_SHARED_LOCK = threading.Lock()
_SHARED_LAST: dict[str, float] = {}


class RangeReader:
    """Byte ranges of one remote file over a single persistent connection."""

    def __init__(self, settings: Settings, url: str, capped: bool):
        self.settings = settings
        self.capped = capped
        self.counters = ReadCounters()
        self._conn: http.client.HTTPConnection | None = None
        self._last = 0.0
        self._url = url
        self._resolved = False
        self.size: int | None = None  # whole file, from Content-Range

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _connect(self) -> None:
        parts = urllib.parse.urlsplit(self._url)
        cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        self._conn = cls(parts.netloc, timeout=self.settings.index_timeout_s)
        self._path = parts.path + ("?" + parts.query if parts.query else "")
        self._host = parts.netloc

    def _throttle(self, size: int) -> None:
        """Rate cap, shared by every reader of the same host (sync jobs and
        thumbnails together never go over it)."""
        if not self.capped:
            return
        interval = max(1.0 / self.settings.index_max_requests_per_s, size / self.settings.index_max_bytes_per_s)
        host = urllib.parse.urlsplit(self._url).hostname or ""
        with _SHARED_LOCK:
            last = max(self._last, _SHARED_LAST.get(host, 0.0))
            start = max(time.monotonic(), last + interval)
            _SHARED_LAST[host] = start
        wait = start - time.monotonic()
        if wait > 0:
            time.sleep(wait)

    def read(self, start: int, length: int) -> bytes:
        if self.capped and self.counters.requests >= self.settings.index_max_requests_per_job:
            raise RequestBudget(f"request budget reached ({self.counters.requests} requests)")
        delay = self.settings.index_backoff_s
        for attempt in range(self.settings.index_max_retries + 1):
            self._throttle(length)
            started = time.monotonic()
            self._last = started
            try:
                return self._request(start, length, started)
            except ReadRefused:
                self.close()
                raise
            except (OSError, http.client.HTTPException, _Retry) as error:
                self.close()
                self.counters.retries += 1
                if attempt == self.settings.index_max_retries:
                    raise ReadRefused(f"{self._host}: {error}") from error
                wait = getattr(error, "retry_after", None) or delay
                log.info("range read %d+%d failed (%s), retry in %.1f s", start, length, error, wait)
                time.sleep(wait)
                delay *= 2
        raise ReadRefused("unreachable")

    def _request(self, start: int, length: int, started: float) -> bytes:
        for _ in range(5):  # redirects, followed once and then kept
            if self._conn is None:
                self._connect()
            self._conn.request("GET", self._path, headers={
                "Range": f"bytes={start}-{start + length - 1}",
                "User-Agent": f"autosync-service/{VERSION}",
            })
            resp = self._conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308) and not self._resolved:
                location = resp.getheader("Location") or ""
                resp.read()
                target = urllib.parse.urljoin(self._url, location)
                if urllib.parse.urlsplit(target).scheme not in ("http", "https"):
                    raise ReadRefused(f"redirect to {target.split(':')[0]}")
                self.close()
                self._url = target
                continue
            self._resolved = True
            if resp.status in (429, 500, 502, 503, 504):
                retry = _Retry(f"status {resp.status}")
                header = resp.getheader("Retry-After")
                retry.retry_after = float(header) if header and header.isdigit() else None
                raise retry
            if resp.status != 206:
                # 200 is the whole file: never read it. 403/416/...: a refusal.
                raise ReadRefused(f"status {resp.status} for a range request")
            match = re.match(r"bytes (\d+)-(\d+)/(\d+|\*)", resp.getheader("Content-Range") or "")
            if not match or int(match.group(1)) != start:
                raise ReadRefused(f"unexpected Content-Range {resp.getheader('Content-Range')}")
            if match.group(3).isdigit():
                self.size = int(match.group(3))
            data = resp.read(length)
            if resp.length:
                # The server sent more than asked: stop the transfer rather than read the rest.
                self.close()
            self.counters.requests += 1
            self.counters.bytes += len(data)
            self.counters.seconds += time.monotonic() - started
            return data
        raise ReadRefused("too many redirects")


class _Retry(Exception):
    retry_after: float | None = None


class FileReader:
    """Same interface on a local file (tests)."""

    def __init__(self, path: str):
        self._file = open(path, "rb")
        self.counters = ReadCounters()
        self.capped = False

    def read(self, start: int, length: int) -> bytes:
        started = time.monotonic()
        self._file.seek(start)
        data = self._file.read(length)
        self.counters.requests += 1
        self.counters.bytes += len(data)
        self.counters.seconds += time.monotonic() - started
        return data

    def close(self) -> None:
        self._file.close()


# --- EBML ---------------------------------------------------------------------

def _vint(buf: bytes, pos: int, keep_marker: bool = False) -> tuple[int, int]:
    first = buf[pos]
    length, mask = 1, 0x80
    while length <= 8 and not first & mask:
        mask >>= 1
        length += 1
    if length > 8:
        raise ValueError("bad EBML length")
    value = first if keep_marker else first & (mask - 1)
    for i in range(1, length):
        value = (value << 8) | buf[pos + i]
    return value, length


def _elements(buf: bytes, start: int = 0, end: int | None = None):
    pos, end = start, len(buf) if end is None else end
    while pos < end:
        eid, n = _vint(buf, pos, keep_marker=True)
        size, m = _vint(buf, pos + n)
        data = pos + n + m
        if size == (1 << (7 * m)) - 1:
            size = end - data
        yield eid, data, size
        pos = data + size


def _uint(buf: bytes, pos: int, size: int) -> int:
    return int.from_bytes(buf[pos:pos + size], "big")


def _read_element(reader, offset: int, limit: int) -> tuple[int, bytes]:
    head = reader.read(offset, 16)
    eid, n = _vint(head, 0, keep_marker=True)
    size, m = _vint(head, n)
    if size > limit:
        raise NotIndexed(f"element {eid:x} too large ({size} bytes)")
    return eid, reader.read(offset + n + m, size)


@dataclass
class TrackIndex:
    number: int
    codec: str  # subrip, ass or webvtt
    order: int  # rank among subtitle tracks (ffprobe 0:s:N)
    encoding: list = field(default_factory=list)  # ["zlib"] or ["strip", hex prefix]
    # (time in timestamp units, duration or None, cluster offset in the segment, relative position)
    points: list = field(default_factory=list)


@dataclass
class MkvIndex:
    format: int
    segment_start: int
    scale: int  # ns per timestamp unit
    tracks: list[TrackIndex]
    index_bytes: int
    index_requests: int
    # Video track for the thumbnails: {"number", "codec", "entry" (TrackEntry
    # payload, hex), "ebml" (EBML header, hex), "width", "height", "transfer",
    # "durationMs", "points": [[time, cluster offset, relative position or None]]}.
    video: dict | None = None

    def track_for(self, sub_index: int, codec: str) -> TrackIndex | None:
        for track in self.tracks:
            if track.order == sub_index:
                if FFPROBE_CODECS.get(codec) != track.codec or not track.points:
                    return None
                return track
        return None

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self)), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "MkvIndex | None":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("format") != INDEX_FORMAT:
                return None
            data["tracks"] = [TrackIndex(**t) for t in data["tracks"]]
            return cls(**data)
        except (OSError, ValueError, TypeError, KeyError):
            return None


def read_index(reader, max_cues_bytes: int) -> MkvIndex:
    """SeekHead, Info, Tracks and Cues of a Matroska file. Raises NotIndexed."""
    before = (reader.counters.requests, reader.counters.bytes)
    head = reader.read(0, 65536)
    try:
        eid, hdata, hsize = next(_elements(head))
        if eid != 0x1A45DFA3:
            raise NotIndexed("not an EBML file")
        seg_id, n = _vint(head, hdata + hsize, keep_marker=True)
        if seg_id != SEGMENT:
            raise NotIndexed("no Matroska segment")
        _, m = _vint(head, hdata + hsize + n)
        segment_start = hdata + hsize + n + m
        positions = {}
        for eid, data, size in _elements(head, segment_start, len(head)):
            if eid == SEEKHEAD:
                for sid, sdata, ssize in _elements(head, data, min(data + size, len(head))):
                    if sid == SEEK:
                        fields = {fid: (fd, fs) for fid, fd, fs in _elements(head, sdata, sdata + ssize)}
                        target = _uint(head, *fields[SEEKID])
                        positions[target] = segment_start + _uint(head, *fields[SEEKPOS])
                break
    except (IndexError, KeyError, ValueError, StopIteration) as error:
        raise NotIndexed(f"unreadable header: {error}") from error
    if CUES not in positions or TRACKS not in positions:
        raise NotIndexed("no Cues in the SeekHead")

    scale, duration = 1_000_000, None
    if INFO in positions:
        _, info = _read_element(reader, positions[INFO], 1 << 20)
        for eid, d, s in _elements(info):
            if eid == SCALE:
                scale = _uint(info, d, s)
            elif eid == DURATION and s in (4, 8):
                duration = struct.unpack(">f" if s == 4 else ">d", info[d:d + s])[0]

    _, tracks_buf = _read_element(reader, positions[TRACKS], 4 << 20)
    tracks: dict[int, TrackIndex] = {}
    video: dict | None = None
    order = 0
    for eid, d, s in _elements(tracks_buf):
        if eid != ENTRY:
            continue
        number, kind, codec, encoding = None, None, "", []
        for fid, fd, fs in _elements(tracks_buf, d, d + s):
            if fid == NUMBER:
                number = _uint(tracks_buf, fd, fs)
            elif fid == TYPE:
                kind = _uint(tracks_buf, fd, fs)
            elif fid == CODEC:
                codec = tracks_buf[fd:fd + fs].decode(errors="replace").rstrip("\0")
            elif fid == ENCODINGS:
                encoding = _encoding(tracks_buf, fd, fs)
        if kind == 1 and video is None:
            video = _video_entry(tracks_buf, d, s, number, codec)
            video["ebml"] = head[:hdata + hsize].hex()
            continue
        if kind != 0x11:
            continue
        if codec in TEXT_CODECS and encoding is not None:
            tracks[number] = TrackIndex(number, TEXT_CODECS[codec], order, encoding)
        order += 1

    _, cues = _read_element(reader, positions[CUES], max_cues_bytes)
    for eid, d, s in _elements(cues):
        if eid != POINT:
            continue
        cue_time = None
        for fid, fd, fs in _elements(cues, d, d + s):
            if fid == TIME:
                cue_time = _uint(cues, fd, fs)
            elif fid == POS and cue_time is not None:
                number = cluster = rel = duration = None
                for gid, gd, gs in _elements(cues, fd, fd + fs):
                    if gid == TRACK:
                        number = _uint(cues, gd, gs)
                    elif gid == CLUSTERPOS:
                        cluster = _uint(cues, gd, gs)
                    elif gid == RELPOS:
                        rel = _uint(cues, gd, gs)
                    elif gid == CUEDUR:
                        duration = _uint(cues, gd, gs)
                track = tracks.get(number)
                if track is not None and cluster is not None and rel is not None:
                    track.points.append([cue_time, duration, cluster, rel])
                elif video is not None and number == video["number"] and cluster is not None:
                    video["points"].append([cue_time, cluster, rel])
    for track in tracks.values():
        track.points.sort()
    if video is not None:
        video["points"].sort(key=lambda p: p[0])
        video["durationMs"] = int(duration * scale / 1e6) if duration else None
        if not video["points"]:
            video = None
    return MkvIndex(INDEX_FORMAT, segment_start, scale, sorted(tracks.values(), key=lambda t: t.order),
                    reader.counters.bytes - before[1], reader.counters.requests - before[0], video)


def _video_entry(buf: bytes, start: int, size: int, number: int | None, codec: str) -> dict:
    video = {"number": number, "codec": codec, "entry": buf[start:start + size].hex(), "width": None,
             "height": None, "transfer": None, "points": []}
    for fid, fd, fs in _elements(buf, start, start + size):
        if fid != VIDEO:
            continue
        for vid, vd, vs in _elements(buf, fd, fd + fs):
            if vid == PIXW:
                video["width"] = _uint(buf, vd, vs)
            elif vid == PIXH:
                video["height"] = _uint(buf, vd, vs)
            elif vid == COLOUR:
                for cid, cd, cs in _elements(buf, vd, vd + vs):
                    if cid == TRANSFER:
                        video["transfer"] = _uint(buf, cd, cs)
    return video


def _encoding(buf: bytes, start: int, size: int) -> list | None:
    """Content encoding of a track: [] (none), ["zlib"], ["strip", hex] or None (unsupported)."""
    result: list = []
    for eid, d, s in _elements(buf, start, start + size):
        if eid != ENCODING:
            continue
        algo, settings, scope = 0, b"", 1
        for fid, fd, fs in _elements(buf, d, d + s):
            if fid == ENC_SCOPE:
                scope = _uint(buf, fd, fs)
            elif fid == COMPRESSION:
                for cid, cd, cs in _elements(buf, fd, fd + fs):
                    if cid == COMP_ALGO:
                        algo = _uint(buf, cd, cs)
                    elif cid == COMP_SETTINGS:
                        settings = buf[cd:cd + cs]
            elif fid == 0x5035:  # encryption
                return None
        if not scope & 1:
            continue
        if algo == 0:
            result = ["zlib"]
        elif algo == 3:
            result = ["strip", settings.hex()]
        else:
            return None
    return result


# --- blocks -------------------------------------------------------------------

_ASS_TAGS = re.compile(r"\{[^}]*\}")


def _payload_text(track: TrackIndex, payload: bytes) -> str | None:
    if track.encoding[:1] == ["zlib"]:
        payload = zlib.decompress(payload)
    elif track.encoding[:1] == ["strip"]:
        payload = bytes.fromhex(track.encoding[1]) + payload
    text = subs.decode_bytes(payload) if payload else ""
    if track.codec == "ass":
        fields = text.split(",", 8)
        if len(fields) < 9:
            return None
        text = fields[8]
        if re.search(r"\\p[1-9]", text):
            return None  # vector drawing, not dialogue
        text = _ASS_TAGS.sub("", text).replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    return text.strip()


def _parse_block(buf: bytes, number: int) -> tuple[bytes, int | None] | None:
    """(payload, BlockDuration) of the SimpleBlock or BlockGroup at buf[0], or None."""
    eid, n = _vint(buf, 0, keep_marker=True)
    size, m = _vint(buf, n)
    body = buf[n + m:n + m + size]
    if len(body) < size:
        return None
    duration = None
    if eid == BLOCKGROUP:
        block = None
        for gid, gd, gs in _elements(body):
            if gid == BLOCK:
                block = body[gd:gd + gs]
            elif gid == BLOCKDUR:
                duration = _uint(body, gd, gs)
        if block is None:
            return None
        body = block
    elif eid != SIMPLEBLOCK:
        return None
    track, k = _vint(body, 0)
    if track != number or body[k + 2] & 0x06:  # other track, or laced
        return None
    return body[k + 3:], duration


TIMING_TEXT = "-"


def timings(index: MkvIndex, track: TrackIndex, start_ms: int | None, end_ms: int | None) -> list[subs.Cue] | None:
    """Cues of the track with a start in [start_ms, end_ms) (container time), from the
    index alone: start and CueDuration of every block, text left out. Alignment
    only uses the timings, so no block needs to be read. None when a point has no
    duration (then the blocks are read: read_cues)."""
    if any(point[1] is None for point in track.points):
        return None
    unit_ms = index.scale / 1_000_000
    cues = []
    for time, duration, _, _ in track.points:
        start = round(time * unit_ms)
        if (start_ms is None or start >= start_ms) and (end_ms is None or start < end_ms) and duration > 0:
            cues.append(subs.Cue(start, start + round(duration * unit_ms), TIMING_TEXT))
    return cues


def read_cues(reader, index: MkvIndex, track: TrackIndex, start_ms: int | None, end_ms: int | None,
              coalesce_bytes: int, on_read=None) -> list[subs.Cue]:
    """Cues of the track with a start in [start_ms, end_ms) (container time), read block by block."""
    unit_ms = index.scale / 1_000_000
    points = [p for p in track.points
              if (start_ms is None or p[0] * unit_ms >= start_ms) and (end_ms is None or p[0] * unit_ms < end_ms)]
    # Block positions are known up to the cluster header size (5 to 12 bytes):
    # each read starts at the smallest one and finds the block in the first bytes.
    reads: list[tuple[int, int, list]] = []
    for point in points:
        offset = index.segment_start + point[2] + MIN_HEADER + point[3]
        if reads and offset - (reads[-1][0] + reads[-1][1]) <= coalesce_bytes:
            first, _, members = reads[-1]
            reads[-1] = (first, offset + BLOCK_READ - first, members + [(point, offset)])
        else:
            reads.append((offset, BLOCK_READ, [(point, offset)]))
    cues = []
    for done, (first, length, members) in enumerate(reads, start=1):
        data = reader.read(first, length)
        if on_read is not None:
            on_read(done, len(reads))
        for point, offset in members:
            cue = _cue_at(reader, data, offset - first, offset, index, track, point, unit_ms)
            if cue is not None:
                cues.append(cue)
    return cues


def _cue_at(reader, data: bytes, at: int, offset: int, index: MkvIndex, track: TrackIndex, point: list,
            unit_ms: float) -> subs.Cue | None:
    for shift in range(MAX_HEADER - MIN_HEADER + 1):
        pos = at + shift
        if pos >= len(data) or data[pos] not in (SIMPLEBLOCK, BLOCKGROUP):
            continue
        try:
            size, m = _vint(data, pos + 1)
            need = 1 + m + size
            if need > MAX_BLOCK_BYTES:
                continue
            buf = data[pos:pos + need]
            if len(buf) < need:
                buf = reader.read(offset + shift, need)
            parsed = _parse_block(buf, track.number)
        except (IndexError, ValueError):
            continue
        if parsed is None:
            continue
        payload, block_duration = parsed
        text = _payload_text(track, payload)
        if not text:
            return None
        start = round(point[0] * unit_ms)
        duration = point[1] if point[1] is not None else block_duration
        end = start + (round(duration * unit_ms) if duration else 2000)
        return subs.Cue(start, end, text)
    log.info("no block of track %d at offset %d", track.number, offset)
    return None


def estimate(points: int, coalesced: int, request_s: float, capped: bool, settings: Settings) -> float:
    """Seconds for a targeted read of `coalesced` requests."""
    per_request = request_s
    if capped:
        per_request = max(per_request, 1.0 / settings.index_max_requests_per_s)
    return coalesced * per_request


def count_reads(index: MkvIndex, track: TrackIndex, coalesce_bytes: int) -> int:
    count, last = 0, None
    for point in track.points:
        offset = index.segment_start + point[2] + MIN_HEADER + point[3]
        if last is None or offset - last > coalesce_bytes:
            count += 1
        last = offset + BLOCK_READ
    return count
