"""Seek-bar thumbnails, proof of concept (no UI): what one thumbnail costs.

Two ways to get the frame at a position, measured thumbnail by thumbnail:

- ffmpeg: one ffmpeg per thumbnail, `-ss` before `-i`, key frames only
  (`-skip_frame nokey`), the way a naive extractor would do it. Requests and
  bytes come from ffmpeg's own HTTP log (requests counted, never printed) and
  its AVIO statistics.
- index (Matroska only): the Cues of the video track give the cluster of the
  key frame nearest to the position. One range read (two when the key frame is
  larger than guessed) through RangeReader (one persistent connection, rate
  cap, backoff, refusal kept), then the key frame alone is wrapped in a tiny
  local Matroska file (original EBML header and video TrackEntry, one cluster)
  and decoded by ffmpeg from disk.

The redirect of an addon link (Torrentio and the like) is followed once, at
the start: nothing goes back to the addon per thumbnail.

python tests/thumb_poc.py --stream-json FILE --name SLUG [--modes index,ffmpeg]
  [--count 10] [--width 240] [--format jpg|webp] [--gap-s 1.5]

FILE is the output of `node tests/current_stream.mjs` (its "url" is used), so
the link never appears on a command line. Writes data/thumb-poc/SLUG/
(thumbnails, report.json, report.md). No URL in the reports.
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync import mkvindex as mk  # noqa: E402
from autosync.config import VERSION, load_settings  # noqa: E402
from autosync.media import NETWORK_PROTOCOLS  # noqa: E402

DURATION, VIDEO, PIXW, PIXH = 0x4489, 0xE0, 0xB0, 0xBA
COLOUR, TRANSFER = 0x55B0, 0x55BA
CLUSTER, TIMESTAMP = 0x1F43B675, 0xE7
HDR_TRANSFERS = {16: "smpte2084", 18: "arib-std-b67"}
MIB = 1048576


def resolve(url: str) -> tuple[str, dict]:
    """Follow the redirects of an addon link once. Returns the final URL and what happened."""
    hops, started = [], time.monotonic()
    for _ in range(5):
        parts = urllib.parse.urlsplit(url)
        cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = cls(parts.netloc, timeout=20)
        conn.request("GET", parts.path + ("?" + parts.query if parts.query else ""),
                     headers={"Range": "bytes=0-0", "User-Agent": f"autosync-service/{VERSION}"})
        resp = conn.getresponse()
        resp.read(1)
        hops.append({"host": parts.netloc, "status": resp.status})
        location = resp.getheader("Location")
        size = re.match(r"bytes 0-0/(\d+)", resp.getheader("Content-Range") or "")
        conn.close()
        if resp.status in (301, 302, 303, 307, 308) and location:
            url = urllib.parse.urljoin(url, location)
            continue
        return url, {"hops": hops, "seconds": round(time.monotonic() - started, 3),
                     "sizeBytes": int(size.group(1)) if size else None}
    raise SystemExit("too many redirects")


# --- Matroska video index ----------------------------------------------------------

class VideoIndex:
    def __init__(self, reader):
        before = (reader.counters.requests, reader.counters.bytes, time.monotonic())
        head = reader.read(0, 65536)
        eid, hdata, hsize = next(mk._elements(head))
        if eid != 0x1A45DFA3:
            raise mk.NotIndexed("not an EBML file")
        self.ebml_header = head[:hdata + hsize]
        seg_id, n = mk._vint(head, hdata + hsize, keep_marker=True)
        if seg_id != mk.SEGMENT:
            raise mk.NotIndexed("no Matroska segment")
        _, m = mk._vint(head, hdata + hsize + n)
        self.segment_start = hdata + hsize + n + m
        positions = {}
        for eid, data, size in mk._elements(head, self.segment_start, len(head)):
            if eid == mk.SEEKHEAD:
                for sid, sdata, ssize in mk._elements(head, data, min(data + size, len(head))):
                    if sid == mk.SEEK:
                        fields = {fid: (fd, fs) for fid, fd, fs in mk._elements(head, sdata, sdata + ssize)}
                        positions[mk._uint(head, *fields[mk.SEEKID])] = \
                            self.segment_start + mk._uint(head, *fields[mk.SEEKPOS])
                break
        if mk.CUES not in positions or mk.TRACKS not in positions:
            raise mk.NotIndexed("no Cues in the SeekHead")
        self.scale, duration = 1_000_000, None
        _, info = mk._read_element(reader, positions[mk.INFO], 1 << 20)
        for eid, d, s in mk._elements(info):
            if eid == mk.SCALE:
                self.scale = mk._uint(info, d, s)
            elif eid == DURATION:
                duration = struct.unpack(">f" if s == 4 else ">d", info[d:d + s])[0]
        self.duration_ms = int(duration * self.scale / 1e6) if duration else None
        _, tracks = mk._read_element(reader, positions[mk.TRACKS], 4 << 20)
        self.track = None
        for eid, d, s in mk._elements(tracks):
            if eid != mk.ENTRY:
                continue
            fields = {fid: (fd, fs) for fid, fd, fs in mk._elements(tracks, d, d + s)}
            if mk.TYPE in fields and mk._uint(tracks, *fields[mk.TYPE]) == 1:
                start = d - self._header_len(tracks, d)
                self.entry = tracks[start:d + s]
                self.track = mk._uint(tracks, *fields[mk.NUMBER])
                self.codec = tracks[fields[mk.CODEC][0]:sum(fields[mk.CODEC])].decode(errors="replace")
                self.width = self.height = None
                self.transfer = None
                if VIDEO in fields:
                    vd, vs = fields[VIDEO]
                    for fid, fd, fs in mk._elements(tracks, vd, vd + vs):
                        if fid == PIXW:
                            self.width = mk._uint(tracks, fd, fs)
                        elif fid == PIXH:
                            self.height = mk._uint(tracks, fd, fs)
                        elif fid == COLOUR:
                            for cid, cd, cs in mk._elements(tracks, fd, fd + fs):
                                if cid == TRANSFER:
                                    self.transfer = mk._uint(tracks, cd, cs)
                break
        if self.track is None:
            raise mk.NotIndexed("no video track")
        _, cues = mk._read_element(reader, positions[mk.CUES], 64 << 20)
        self.cues_bytes = len(cues)
        self.points = []  # (time, cluster offset in the segment, relative position or None)
        for eid, d, s in mk._elements(cues):
            if eid != mk.POINT:
                continue
            cue_time = None
            for fid, fd, fs in mk._elements(cues, d, d + s):
                if fid == mk.TIME:
                    cue_time = mk._uint(cues, fd, fs)
                elif fid == mk.POS and cue_time is not None:
                    fields = {gid: (gd, gs) for gid, gd, gs in mk._elements(cues, fd, fd + fs)}
                    if mk.TRACK in fields and mk._uint(cues, *fields[mk.TRACK]) == self.track:
                        rel = mk._uint(cues, *fields[mk.RELPOS]) if mk.RELPOS in fields else None
                        self.points.append((cue_time, mk._uint(cues, *fields[mk.CLUSTERPOS]), rel))
        self.points.sort()
        if not self.points:
            raise mk.NotIndexed("video track not in the Cues")
        self.requests = reader.counters.requests - before[0]
        self.bytes = reader.counters.bytes - before[1]
        self.seconds = time.monotonic() - before[2]

    @staticmethod
    def _header_len(buf: bytes, data: int) -> int:
        # Walk back from the data start: ID (1 byte for TrackEntry) + size vint.
        for back in range(2, 11):
            try:
                eid, n = mk._vint(buf, data - back, keep_marker=True)
                size, m = mk._vint(buf, data - back + n)
            except (ValueError, IndexError):
                continue
            if eid == mk.ENTRY and n + m == back:
                return back
        raise ValueError("TrackEntry header not found")

    def nearest(self, ms: int) -> tuple[int, int, int | None]:
        target = ms * 1e6 / self.scale
        best = min(self.points, key=lambda p: abs(p[0] - target))
        return best

    def hdr(self) -> bool:
        return self.transfer in HDR_TRANSFERS


def read_keyframe(reader, index: VideoIndex, point, guess: int) -> tuple[bytes, int, dict]:
    """The key frame block of a cue point: (block element bytes, cluster timestamp, stats)."""
    _, cluster, rel = point
    offset = index.segment_start + cluster
    first = reader.read(offset, guess)
    reads = 1
    eid, n = mk._vint(first, 0, keep_marker=True)
    if eid != CLUSTER:
        raise ValueError(f"no cluster at the cue offset ({eid:x})")
    _, m = mk._vint(first, n)
    data = n + m
    cluster_ts = 0
    pos = data
    block_at = data + rel if rel is not None else None
    while True:
        bid, bn = mk._vint(first, pos, keep_marker=True)
        bsize, bm = mk._vint(first, pos + bn)
        if bid == TIMESTAMP:
            cluster_ts = mk._uint(first, pos + bn + bm, bsize)
        if (block_at is not None and pos == block_at) or (block_at is None and bid in (mk.SIMPLEBLOCK, mk.BLOCKGROUP)):
            break
        if block_at is not None and pos > block_at:
            raise ValueError("relative position not on an element")
        pos += bn + bm + bsize
    end = pos + bn + bm + bsize
    block = first[pos:min(end, len(first))]
    if end > len(first):
        block += reader.read(offset + len(first), end - len(first))
        reads += 1
    return block, cluster_ts, {"reads": reads, "blockBytes": end - pos, "guess": guess}


def mini_mkv(index: VideoIndex, block: bytes) -> bytes:
    def element(eid: int, payload: bytes) -> bytes:
        idb = eid.to_bytes((eid.bit_length() + 7) // 8, "big")
        return idb + (len(payload) | (1 << 56)).to_bytes(8, "big") + payload

    info = element(mk.INFO, element(mk.SCALE, index.scale.to_bytes(4, "big")))
    tracks = element(mk.TRACKS, index.entry)
    cluster = element(CLUSTER, element(TIMESTAMP, b"\0") + block)
    return index.ebml_header + element(mk.SEGMENT, info + tracks + cluster)


def video_filter(width: int, src_w: int | None, src_h: int | None, hdr: bool) -> str:
    height = 2 * round(width * (src_h or 9) / (src_w or 16) / 2)
    if not hdr:
        return f"scale={width}:{height}"
    return (f"zscale=w={width}:h={height}:t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
            "tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def encode_args(fmt: str) -> list[str]:
    return ["-c:v", "libwebp", "-quality", "70"] if fmt == "webp" else ["-q:v", "5"]


def stream_transfer(ffprobe: str, data: bytes) -> str | None:
    """color_transfer of the key frame itself (remuxes often leave it out of the track)."""
    with tempfile.TemporaryDirectory() as tmp:
        tiny = Path(tmp) / "k.mkv"
        tiny.write_bytes(data)
        proc = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v:0",
                               "-show_entries", "stream=color_transfer", "-of", "csv=p=0", str(tiny)],
                              capture_output=True, text=True, errors="replace")
    return proc.stdout.strip().strip(",").split(",")[0] or None


def decode_local(ffmpeg: str, data: bytes, vf: str, out: Path, fmt: str) -> float:
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        tiny = Path(tmp) / "k.mkv"
        tiny.write_bytes(data)
        proc = subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-protocol_whitelist", "file",
                               "-i", str(tiny), "-frames:v", "1", "-vf", vf, *encode_args(fmt), "-y", str(out)],
                              capture_output=True, text=True, errors="replace")
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"decode failed: {proc.stderr.strip()[-300:]}")
    return time.monotonic() - started


# --- MP4 sample tables ----------------------------------------------------------------

def _boxes(buf: bytes, start: int = 0, end: int | None = None):
    pos, end = start, len(buf) if end is None else end
    while pos + 8 <= end:
        size, kind = struct.unpack(">I4s", buf[pos:pos + 8])
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", buf[pos + 8:pos + 16])[0], 16
        elif size == 0:
            size = end - pos
        if size < head:
            raise ValueError("bad box size")
        yield kind.decode("latin-1"), pos + head, pos + size
        pos += size


class Mp4Index:
    """Video sync samples of an MP4 (moov read once): exact offset and size of each key frame."""

    def __init__(self, reader, size_bytes: int | None):
        before = (reader.counters.requests, reader.counters.bytes, time.monotonic())
        head = reader.read(0, 65536)
        if head[4:8] != b"ftyp":
            raise mk.NotIndexed("not an MP4")
        pos, moov = 0, None
        while moov is None:
            chunk = head if pos < len(head) - 16 else reader.read(pos, 16)
            base = 0 if chunk is head else pos
            size, kind = struct.unpack(">I4s", chunk[pos - base:pos - base + 8])
            if size == 1:
                size = struct.unpack(">Q", chunk[pos - base + 8:pos - base + 16])[0]
            elif size == 0:
                raise mk.NotIndexed("box to end of file before moov")
            if kind == b"moov":
                moov = head[pos:pos + size] if pos + size <= len(head) else reader.read(pos, size)
            pos += size
            if size_bytes and pos >= size_bytes and moov is None:
                raise mk.NotIndexed("no moov")
        self.moov_bytes = len(moov)
        for kind, d, e in _boxes(moov, 8):
            if kind == "trak" and self._video(moov, d, e):
                break
        else:
            raise mk.NotIndexed("no video track")
        self.requests = reader.counters.requests - before[0]
        self.bytes = reader.counters.bytes - before[1]
        self.seconds = time.monotonic() - before[2]

    @staticmethod
    def _find(buf: bytes, d: int, e: int, path: list[str]):
        for kind, cd, ce in _boxes(buf, d, e):
            if kind == path[0]:
                return (cd, ce) if len(path) == 1 else Mp4Index._find(buf, cd, ce, path[1:])
        return None

    def _video(self, m: bytes, d: int, e: int) -> bool:
        hdlr = self._find(m, d, e, ["mdia", "hdlr"])
        if hdlr is None or m[hdlr[0] + 8:hdlr[0] + 12] != b"vide":
            return False
        mdhd = self._find(m, d, e, ["mdia", "mdhd"])
        version = m[mdhd[0]]
        self.timescale = struct.unpack(">I", m[mdhd[0] + (20 if version == 1 else 12):][:4])[0]
        stbl = self._find(m, d, e, ["mdia", "minf", "stbl"])
        boxes = {kind: (cd, ce) for kind, cd, ce in _boxes(m, *stbl)}
        sd, _ = boxes["stsd"]
        entry = sd + 8
        esize, fmt = struct.unpack(">I4s", m[entry:entry + 8])
        self.codec = fmt.decode("latin-1")
        self.width, self.height = struct.unpack(">HH", m[entry + 32:entry + 36])
        params, self.length_size = [], 4
        for kind, cd, ce in _boxes(m, entry + 86, entry + esize):
            if kind == "avcC":
                self.format = "h264"
                self.length_size = (m[cd + 4] & 3) + 1
                pos, count = cd + 6, m[cd + 5] & 0x1F
                for _ in range(count):
                    n = struct.unpack(">H", m[pos:pos + 2])[0]
                    params.append(m[pos + 2:pos + 2 + n]); pos += 2 + n
                count = m[pos]; pos += 1
                for _ in range(count):
                    n = struct.unpack(">H", m[pos:pos + 2])[0]
                    params.append(m[pos + 2:pos + 2 + n]); pos += 2 + n
            elif kind == "hvcC":
                self.format = "hevc"
                self.length_size = (m[cd + 21] & 3) + 1
                pos, arrays = cd + 23, m[cd + 22]
                for _ in range(arrays):
                    count = struct.unpack(">H", m[pos + 1:pos + 3])[0]; pos += 3
                    for _ in range(count):
                        n = struct.unpack(">H", m[pos:pos + 2])[0]
                        params.append(m[pos + 2:pos + 2 + n]); pos += 2 + n
        if not params:
            raise mk.NotIndexed(f"unsupported video codec {self.codec}")
        self.params = params

        def table(kind: str, fmt: str, offset: int = 8):
            cd, _ = boxes[kind]
            count = struct.unpack(">I", m[cd + 4:cd + 8])[0]
            width = struct.calcsize(fmt)
            return [struct.unpack(fmt, m[cd + offset + i * width:cd + offset + (i + 1) * width]) for i in range(count)]

        stts = table("stts", ">II")
        sync = [n for (n,) in table("stss", ">I")] if "stss" in boxes else None
        stsc = table("stsc", ">III")
        chunks = [o for (o,) in (table("stco", ">I") if "stco" in boxes else table("co64", ">Q"))]
        cd, _ = boxes["stsz"]
        fixed, count = struct.unpack(">II", m[cd + 4:cd + 12])
        sizes = [fixed] * count if fixed else list(struct.unpack(f">{count}I", m[cd + 12:cd + 12 + 4 * count]))
        times, t = [], 0
        for n, delta in stts:
            for _ in range(n):
                times.append(t); t += delta
        offsets, sample = [0] * count, 0
        for i, (first, per_chunk, _) in enumerate(stsc):
            last = stsc[i + 1][0] - 1 if i + 1 < len(stsc) else len(chunks)
            for chunk in range(first, last + 1):
                pos = chunks[chunk - 1]
                for _ in range(per_chunk):
                    if sample >= count:
                        break
                    offsets[sample] = pos; pos += sizes[sample]; sample += 1
        keys = sync if sync is not None else range(1, count + 1)
        self.points = [(times[n - 1], offsets[n - 1], sizes[n - 1]) for n in keys if n <= count]
        self.transfer = None
        return True

    def nearest(self, ms: int):
        target = ms * self.timescale / 1000
        return min(self.points, key=lambda p: abs(p[0] - target))

    def annexb(self, sample: bytes) -> bytes:
        out = bytearray()
        for nal in self.params:
            out += b"\0\0\0\1" + nal
        pos, n = 0, self.length_size
        while pos + n <= len(sample):
            size = int.from_bytes(sample[pos:pos + n], "big")
            out += b"\0\0\0\1" + sample[pos + n:pos + n + size]
            pos += n + size
        return bytes(out)


def decode_annexb(ffmpeg: str, data: bytes, fmt_in: str, vf: str, out: Path, fmt: str) -> float:
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / f"k.{fmt_in}"
        raw.write_bytes(data)
        proc = subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-protocol_whitelist", "file", "-f", fmt_in,
                               "-i", str(raw), "-frames:v", "1", "-vf", vf, *encode_args(fmt), "-y", str(out)],
                              capture_output=True, text=True, errors="replace")
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"decode failed: {proc.stderr.strip()[-300:]}")
    return time.monotonic() - started


# --- ffmpeg per thumbnail ------------------------------------------------------------

def ffmpeg_thumb(ffmpeg: str, url: str, ms: int, vf: str, out: Path, fmt: str) -> dict:
    args = [ffmpeg, "-hide_banner", "-v", "debug", "-protocol_whitelist", NETWORK_PROTOCOLS,
            "-rw_timeout", "20000000", "-skip_frame", "nokey", "-ss", f"{ms / 1000:.3f}", "-i", url,
            "-map", "0:v:0", "-frames:v", "1", "-vf", vf, *encode_args(fmt), "-y", str(out)]
    started = time.monotonic()
    proc = subprocess.run(args, capture_output=True, text=True, errors="replace")
    seconds = time.monotonic() - started
    err = proc.stderr
    stats = [int(b) for b in re.findall(r"Statistics: (\d+) bytes read", err)]
    statuses = re.findall(r"HTTP error (\d+)|Server returned (\d+)", err)
    failure = None
    if proc.returncode != 0 or not out.exists():
        lines = [line for line in err.splitlines() if "rror" in line]
        failure = re.sub(r"https?://\S+", "<url>", (lines[-1] if lines else "exit %d" % proc.returncode))[:200]
    return {
        "requests": len(re.findall(r"request: GET ", err)),
        "bytes": max(stats) if stats else None,
        "seeks": sum(int(s) for s in re.findall(r"bytes read, (\d+) seeks", err)),
        "seconds": round(seconds, 3),
        "httpErrors": [a or b for a, b in statuses],
        "error": failure,
    }


# --- run --------------------------------------------------------------------------------

def positions(duration_ms: int, count: int) -> list[int]:
    # Spread over the film, never on the very first or last seconds, not on a round grid.
    return [int(duration_ms * (0.04 + 0.92 * (i + 0.37) / count)) for i in range(count)]


def probe_duration(ffprobe: str, url: str) -> tuple[int | None, dict]:
    started = time.monotonic()
    proc = subprocess.run([ffprobe, "-v", "debug", "-protocol_whitelist", NETWORK_PROTOCOLS,
                           "-show_entries", "format=duration:stream=width,height,color_transfer,codec_name",
                           "-select_streams", "v:0", "-of", "json", url],
                          capture_output=True, text=True, errors="replace")
    stats = [int(b) for b in re.findall(r"Statistics: (\d+) bytes read", proc.stderr)]
    info = json.loads(proc.stdout or "{}")
    stream = (info.get("streams") or [{}])[0]
    duration = float(info.get("format", {}).get("duration", 0) or 0)
    return (int(duration * 1000) or None), {
        "requests": len(re.findall(r"request: GET ", proc.stderr)), "bytes": max(stats) if stats else None,
        "seconds": round(time.monotonic() - started, 3), "width": stream.get("width"),
        "height": stream.get("height"), "transfer": stream.get("color_transfer"), "codec": stream.get("codec_name")}


def summarize(rows: list[dict], key: str) -> dict:
    values = [r[key] for r in rows if r.get(key) is not None]
    if not values:
        return {}
    return {"min": min(values), "median": statistics.median(values), "max": max(values), "total": sum(values)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stream-json", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--modes", default="index,ffmpeg")
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--width", type=int, default=240)
    parser.add_argument("--format", default="jpg", choices=["jpg", "webp"])
    parser.add_argument("--gap-s", type=float, default=1.5)
    args = parser.parse_args()

    settings = load_settings()
    stream = json.loads(Path(args.stream_json).read_text(encoding="utf-8"))
    source = stream.get("url") or stream.get("streamingUrl")
    if not source or urllib.parse.urlsplit(source).scheme not in ("http", "https"):
        raise SystemExit("no http(s) url in the stream file")
    out_dir = Path(__file__).resolve().parent.parent / "data" / "thumb-poc" / args.name
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"name": args.name, "title": stream.get("title"), "stream": stream.get("name"),
                    "width": args.width, "format": args.format, "modes": {}}
    url, report["resolve"] = resolve(source)
    host = urllib.parse.urlsplit(url).netloc
    report["host"] = re.sub(r"^[^.]+\.", "*.", host)
    print(f"resolved: {report['resolve']}")

    modes = args.modes.split(",")
    index = None
    duration_ms = None
    if "index" in modes:
        reader = mk.RangeReader(settings, url, capped=True)
        try:
            index = VideoIndex(reader)
            duration_ms = index.duration_ms
            report["index"] = {"requests": index.requests, "bytes": index.bytes, "seconds": round(index.seconds, 3),
                               "cuesBytes": index.cues_bytes, "videoPoints": len(index.points),
                               "codec": index.codec, "width": index.width, "height": index.height,
                               "hdr": index.hdr(), "relativePositions": sum(p[2] is not None for p in index.points),
                               "medianSpacingS": round(statistics.median(
                                   [(b[0] - a[0]) * index.scale / 1e9 for a, b in zip(index.points, index.points[1:])]
                               ), 2) if len(index.points) > 1 else None}
            print(f"index: {report['index']}")
        except (mk.NotIndexed, ValueError, KeyError, StopIteration) as error:
            report["index"] = {"error": str(error) or type(error).__name__}
            print(f"not indexed: {error}")
            reader.close()
            index = None
    mp4 = None
    if "index" in modes and index is None:
        reader = mk.RangeReader(settings, url, capped=True)
        try:
            mp4 = Mp4Index(reader, report["resolve"].get("sizeBytes"))
            report["index"] = {"kind": "mp4", "requests": mp4.requests, "bytes": mp4.bytes,
                               "seconds": round(mp4.seconds, 3), "moovBytes": mp4.moov_bytes,
                               "videoPoints": len(mp4.points), "codec": mp4.codec, "width": mp4.width,
                               "height": mp4.height, "medianSpacingS": round(statistics.median(
                                   [(b[0] - a[0]) / mp4.timescale for a, b in zip(mp4.points, mp4.points[1:])]), 2)
                               if len(mp4.points) > 1 else None}
            print(f"mp4 index: {report['index']}")
        except (mk.NotIndexed, ValueError, KeyError, StopIteration, struct.error) as error:
            report["mp4"] = {"error": str(error) or type(error).__name__}
            print(f"mp4 not indexed: {error}")
            reader.close()
            mp4 = None
    probe = None
    if duration_ms is None:
        duration_ms, probe = probe_duration(settings.ffprobe, url)
        report["probe"] = probe
        print(f"probe: {probe}")
    if not duration_ms:
        raise SystemExit("unknown duration")
    report["durationMs"] = duration_ms
    report["sizeBytes"] = report["resolve"].get("sizeBytes")
    if index is not None:
        src_w, src_h, hdr = index.width, index.height, index.hdr()
    else:
        src_w, src_h = probe.get("width"), probe.get("height")
        hdr = probe.get("transfer") in HDR_TRANSFERS.values()
    vf = video_filter(args.width, src_w, src_h, hdr)
    report["hdrTonemap"] = hdr
    marks = positions(duration_ms, args.count)

    if index is not None:
        rows = []
        bitrate = (report["sizeBytes"] or 0) / (duration_ms / 1000) if report["sizeBytes"] else 2 * MIB
        guess = int(min(4 * MIB, max(256 * 1024, bitrate * 0.25)))
        largest = 0
        for i, ms in enumerate(marks):
            point = index.nearest(ms)
            before = (reader.counters.requests, reader.counters.bytes, reader.counters.retries)
            started = time.monotonic()
            row = {"positionMs": ms, "keyframeMs": int(point[0] * index.scale / 1e6)}
            try:
                block, _, stats = read_keyframe(reader, index, point, guess)
                net = time.monotonic() - started
                out = out_dir / f"index-{i:02d}.{args.format}"
                tiny = mini_mkv(index, block)
                if i == 0 and not hdr:
                    transfer = stream_transfer(settings.ffprobe, tiny)
                    report["streamTransfer"] = transfer
                    if transfer in HDR_TRANSFERS.values():
                        hdr = True
                        vf = video_filter(args.width, src_w, src_h, True)
                        report["hdrTonemap"] = True
                        print(f"HDR in the stream ({transfer}): tone mapping on")
                decode = decode_local(settings.ffmpeg, tiny, vf, out, args.format)
                row.update(stats, requests=reader.counters.requests - before[0],
                           bytes=reader.counters.bytes - before[1], retries=reader.counters.retries - before[2],
                           networkS=round(net, 3), decodeS=round(decode, 3),
                           seconds=round(time.monotonic() - started, 3), imageBytes=out.stat().st_size)
                # Next guess: 1.5 times the largest key frame seen, plus the cluster head.
                largest = max(largest, stats["blockBytes"])
                guess = int(min(8 * MIB, max(64 * 1024, largest * 1.5 + 16384)))
            except mk.ReadRefused as error:
                row.update(error=re.sub(r"https?://\S+", "<url>", str(error)), seconds=round(time.monotonic() - started, 3))
                rows.append(row)
                print(f"index {i}: refused {row['error']}")
                break
            except (ValueError, RuntimeError) as error:
                row.update(error=str(error)[:300], seconds=round(time.monotonic() - started, 3))
            rows.append(row)
            print(f"index {i}: {row}")
            time.sleep(args.gap_s)
        reader.close()
        report["modes"]["index"] = {"rows": rows, **{k: summarize(rows, k) for k in
                                                       ("requests", "bytes", "seconds", "networkS", "decodeS")}}

    if mp4 is not None:
        rows = []
        for i, ms in enumerate(marks):
            at, offset, size = mp4.nearest(ms)
            before = (reader.counters.requests, reader.counters.bytes, reader.counters.retries)
            started = time.monotonic()
            row = {"positionMs": ms, "keyframeMs": int(at * 1000 / mp4.timescale), "blockBytes": size}
            try:
                sample = reader.read(offset, size)
                net = time.monotonic() - started
                out = out_dir / f"index-{i:02d}.{args.format}"
                decode = decode_annexb(settings.ffmpeg, mp4.annexb(sample), mp4.format, vf, out, args.format)
                row.update(requests=reader.counters.requests - before[0], bytes=reader.counters.bytes - before[1],
                           retries=reader.counters.retries - before[2], networkS=round(net, 3),
                           decodeS=round(decode, 3), seconds=round(time.monotonic() - started, 3),
                           imageBytes=out.stat().st_size)
            except mk.ReadRefused as error:
                row.update(error=re.sub(r"https?://\S+", "<url>", str(error)))
                rows.append(row)
                print(f"index {i}: refused {row['error']}")
                break
            except (ValueError, RuntimeError) as error:
                row.update(error=str(error)[:300])
            rows.append(row)
            print(f"index {i}: {row}")
            time.sleep(args.gap_s)
        reader.close()
        report["modes"]["index"] = {"rows": rows, **{k: summarize(rows, k) for k in
                                                       ("requests", "bytes", "seconds", "networkS", "decodeS")}}

    if "ffmpeg" in modes:
        rows = []
        for i, ms in enumerate(marks):
            out = out_dir / f"ffmpeg-{i:02d}.{args.format}"
            row = {"positionMs": ms, **ffmpeg_thumb(settings.ffmpeg, url, ms, vf, out, args.format)}
            if out.exists():
                row["imageBytes"] = out.stat().st_size
            rows.append(row)
            print(f"ffmpeg {i}: {row}")
            if row["httpErrors"] and any(code in ("429", "403", "503") for code in row["httpErrors"]):
                print("server refusal: stop")
                break
            time.sleep(args.gap_s)
        report["modes"]["ffmpeg"] = {"rows": rows, **{k: summarize(rows, k) for k in ("requests", "bytes", "seconds")}}

    (out_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"written {out_dir / 'report.json'}")


if __name__ == "__main__":
    main()
