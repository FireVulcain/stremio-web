"""Key frames of an MP4 video track, from its sample tables (moov read once).

For the seek-bar thumbnails (thumbs.py): the moov gives the exact offset and
size of every sync sample, so a thumbnail is one range read of exactly the key
frame, decoded locally (Annex B with the parameter sets of avcC or hvcC).
H.264 and HEVC only. Reads go through mkvindex.RangeReader (rate cap, refusal).
"""

from __future__ import annotations

import json
import struct
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .mkvindex import NotIndexed

FORMAT = 1
MAX_MOOV_BYTES = 64 * 1024 * 1024
MAX_TOP_BOXES = 64


@dataclass
class Mp4Index:
    format: int
    codec: str  # "h264" or "hevc" (ffmpeg raw input format)
    length_size: int
    params: list[str]  # parameter set NAL units, hex
    timescale: int
    width: int | None
    height: int | None
    duration_ms: int | None
    # [time in ms, offset, size] of each key frame, by time.
    points: list = field(default_factory=list)
    transfer: str | None = None
    index_bytes: int = 0
    index_requests: int = 0

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self)), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "Mp4Index | None":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("format") != FORMAT:
                return None
            return cls(**data)
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def annexb(self, sample: bytes) -> bytes:
        out = bytearray()
        for nal in self.params:
            out += b"\0\0\0\1" + bytes.fromhex(nal)
        pos, n = 0, self.length_size
        while pos + n <= len(sample):
            size = int.from_bytes(sample[pos:pos + n], "big")
            out += b"\0\0\0\1" + sample[pos + n:pos + n + size]
            pos += n + size
        return bytes(out)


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


def _find(buf: bytes, start: int, end: int, path: list[str]):
    for kind, d, e in _boxes(buf, start, end):
        if kind == path[0]:
            return (d, e) if len(path) == 1 else _find(buf, d, e, path[1:])
    return None


def read_index(reader, size_bytes: int | None) -> Mp4Index:
    """The moov of an MP4, wherever it is (start or end). Raises NotIndexed."""
    before = (reader.counters.requests, reader.counters.bytes)
    head = reader.read(0, 65536)
    if head[4:8] != b"ftyp":
        raise NotIndexed("not an MP4")
    pos, moov = 0, None
    for _ in range(MAX_TOP_BOXES):
        box = head[pos:pos + 16] if pos + 16 <= len(head) else reader.read(pos, 16)
        if len(box) < 8:
            break
        size, kind = struct.unpack(">I4s", box[:8])
        if size == 1:
            size = struct.unpack(">Q", box[8:16])[0]
        elif size == 0 or size < 8:
            break
        if kind == b"moov":
            if size > MAX_MOOV_BYTES:
                raise NotIndexed(f"moov too large ({size} bytes)")
            moov = head[pos:pos + size] if pos + size <= len(head) else reader.read(pos, size)
            break
        pos += size
        if size_bytes and pos >= size_bytes:
            break
    if moov is None:
        raise NotIndexed("no moov")
    try:
        index = _parse(moov)
    except (KeyError, IndexError, struct.error, ValueError) as error:
        raise NotIndexed(f"unreadable moov: {error}") from error
    index.index_requests = reader.counters.requests - before[0]
    index.index_bytes = reader.counters.bytes - before[1]
    return index


def _parse(m: bytes) -> Mp4Index:
    for kind, d, e in _boxes(m, 8):
        if kind != "trak":
            continue
        hdlr = _find(m, d, e, ["mdia", "hdlr"])
        if hdlr is None or m[hdlr[0] + 8:hdlr[0] + 12] != b"vide":
            continue
        return _video(m, d, e)
    raise NotIndexed("no video track")


def _video(m: bytes, d: int, e: int) -> Mp4Index:
    mdhd = _find(m, d, e, ["mdia", "mdhd"])
    version = m[mdhd[0]]
    if version == 1:
        timescale, duration = struct.unpack(">IQ", m[mdhd[0] + 20:mdhd[0] + 32])
    else:
        timescale, duration = struct.unpack(">II", m[mdhd[0] + 12:mdhd[0] + 20])
    stbl = _find(m, d, e, ["mdia", "minf", "stbl"])
    boxes = {kind: (cd, ce) for kind, cd, ce in _boxes(m, *stbl)}
    sd, _ = boxes["stsd"]
    entry = sd + 8
    esize, fmt = struct.unpack(">I4s", m[entry:entry + 8])
    width, height = struct.unpack(">HH", m[entry + 32:entry + 36])
    params: list[bytes] = []
    codec, length_size = None, 4
    for kind, cd, _ce in _boxes(m, entry + 86, entry + esize):
        if kind == "avcC":
            codec, length_size = "h264", (m[cd + 4] & 3) + 1
            pos = cd + 6
            for count_at in ("sps", "pps"):
                count = (m[cd + 5] & 0x1F) if count_at == "sps" else m[pos]
                if count_at == "pps":
                    pos += 1
                for _ in range(count):
                    n = struct.unpack(">H", m[pos:pos + 2])[0]
                    params.append(m[pos + 2:pos + 2 + n])
                    pos += 2 + n
        elif kind == "hvcC":
            codec, length_size = "hevc", (m[cd + 21] & 3) + 1
            pos = cd + 23
            for _ in range(m[cd + 22]):
                count = struct.unpack(">H", m[pos + 1:pos + 3])[0]
                pos += 3
                for _ in range(count):
                    n = struct.unpack(">H", m[pos:pos + 2])[0]
                    params.append(m[pos + 2:pos + 2 + n])
                    pos += 2 + n
    if codec is None or not params:
        raise NotIndexed(f"unsupported video codec {fmt.decode('latin-1')}")

    def table(kind: str, fmt_: str):
        cd, _ = boxes[kind]
        count = struct.unpack(">I", m[cd + 4:cd + 8])[0]
        width_ = struct.calcsize(fmt_)
        return [struct.unpack(fmt_, m[cd + 8 + i * width_:cd + 8 + (i + 1) * width_]) for i in range(count)]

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
            times.append(t)
            t += delta
    offsets, sample = [0] * count, 0
    for i, (first, per_chunk, _desc) in enumerate(stsc):
        last = stsc[i + 1][0] - 1 if i + 1 < len(stsc) else len(chunks)
        for chunk in range(first, last + 1):
            pos = chunks[chunk - 1]
            for _ in range(per_chunk):
                if sample >= count:
                    break
                offsets[sample] = pos
                pos += sizes[sample]
                sample += 1
    keys = sync if sync is not None else range(1, count + 1)
    points = [[round(times[n - 1] * 1000 / timescale), offsets[n - 1], sizes[n - 1]]
              for n in keys if 0 < n <= min(count, len(times))]
    if not points:
        raise NotIndexed("no key frame")
    return Mp4Index(FORMAT, codec, length_size, [p.hex() for p in params], timescale, width or None,
                    height or None, round(duration * 1000 / timescale) if timescale else None, points)
