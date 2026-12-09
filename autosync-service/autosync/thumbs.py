"""Seek-bar thumbnails: one key frame read on demand, decoded locally.

Only for indexed files: Matroska with Cues (video track) and MP4 (H.264 or
HEVC sample tables). No index, no thumbnail: never a whole-file or ffmpeg read.

- The Matroska index is the one of the sync (mkvindex.read_index, same disk
  cache per video in data/references): read once for both.
- One range read per thumbnail through mkvindex.RangeReader: one persistent
  connection, the rate cap shared with the sync jobs, and no retry: a 429, a
  refusal or a cut stops the thumbnails of this video for a backoff (30 s,
  doubled up to 15 min, reset by a success).
- Matroska: the key frame size is unknown before it is read. The read is the
  smaller of 1.5 times the largest key frame seen (a bitrate guess first) and
  the distance to the next key frame in the Cues (a sure upper bound). A
  larger key frame costs a second read of exactly the rest. MP4: the sample
  tables give the exact size.
- One extraction at a time. A request that is not the latest one when its turn
  comes is dropped without any read (the cursor moved on).
- Positions on a grid (the UI's, 20 s by default), disk cache per video and
  grid position, oldest files removed first past thumbs_cache_max_bytes.
- Request budget per video (index included). Torrents through the streaming
  server only when the UI allows it.
- HDR (PQ or HLG, in the track or in the key frame itself) is tone mapped.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import ipaddress
import logging
import re
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import mkvindex, mp4index
from .config import Settings

log = logging.getLogger("autosync.thumbs")

EBML_MAGIC = b"\x1a\x45\xdf\xa3"
HDR_TRANSFERS = {16: "smpte2084", 18: "arib-std-b67"}
CLUSTER, TIMESTAMP = 0x1F43B675, 0xE7
MIN_GUESS, MAX_GUESS = 64 * 1024, 8 * 1024 * 1024
TORRENT_PATH = re.compile(r"^/[0-9a-fA-F]{40}/")
KEPT_VIDEOS = 3


@dataclass
class Result:
    status: str  # ok, cancelled, busy, unsupported, disabled, refused, budget, error
    image: bytes | None = None
    source: str | None = None  # cache or extracted
    position_ms: int | None = None
    keyframe_ms: int | None = None
    requests: int = 0
    bytes: int = 0
    ms: int = 0
    reason: str | None = None
    retry_in_s: float | None = None

    def to_dict(self) -> dict:
        data = {"status": self.status}
        if self.image is not None:
            data["image"] = "data:image/jpeg;base64," + base64.b64encode(self.image).decode()
        for name, value in (("source", self.source), ("positionMs", self.position_ms),
                            ("keyframeMs", self.keyframe_ms), ("reason", self.reason),
                            ("retryInS", self.retry_in_s)):
            if value is not None:
                data[name] = value
        if self.status == "ok" or self.requests:
            data.update(requests=self.requests, bytes=self.bytes, ms=self.ms)
        return data


@dataclass
class _Video:
    key: str
    url: str
    reader: mkvindex.RangeReader | None = None
    kind: str | None = None  # mkv or mp4
    mkv: mkvindex.MkvIndex | None = None
    mp4: mp4index.Mp4Index | None = None
    unsupported: str | None = None
    requests: int = 0
    refused_until: float = 0.0
    backoff_s: float = 0.0
    largest: int = 0
    cluster_header: int | None = None
    hdr: bool | None = None
    index_info: dict = field(default_factory=dict)


class _Counting:
    """Range reads of one video, the first 64 KiB kept (kind detection, then index)."""

    def __init__(self, reader):
        self.reader = reader
        self.counters = reader.counters
        self.head: bytes | None = None

    def read(self, start: int, length: int) -> bytes:
        if self.head is not None and start + length <= len(self.head):
            return self.head[start:start + length]
        data = self.reader.read(start, length)
        if start == 0 and self.head is None:
            self.head = data
        return data


def is_torrent(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    return loopback and bool(TORRENT_PATH.match(parts.path))


def _mask(text: str) -> str:
    return re.sub(r"https?://\S+", "<url>", text)[:200]


class Thumbs:
    def __init__(self, settings: Settings, references_dir: Path, cache_dir: Path):
        self.settings = settings
        self.reader_settings = dataclasses.replace(settings, index_max_retries=0)
        self.references_dir = references_dir
        self.cache_dir = cache_dir
        self.lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.videos: dict[str, _Video] = {}
        self.latest: str | None = None
        self.cache_bytes: int | None = None

    # ---- requests -------------------------------------------------------------------------

    def cancel(self, token: str | None = None) -> None:
        with self.state_lock:
            if token is None or self.latest == token:
                self.latest = None

    def prepare(self, key: str, url: str, budget: int) -> dict:
        """Index of the video (disk cache, else read now), ahead of the first hover."""
        video = self._video(key, url)
        started = time.monotonic()
        with self.lock:
            refusal = self._blocked(video, budget)
            if refusal is not None:
                return refusal.to_dict()
            before = video.requests, self._bytes(video)
            try:
                self._ensure_index(video)
            except (mkvindex.ReadRefused, OSError) as error:
                return self._refused(video, error).to_dict()
        if video.unsupported:
            return {"status": "unsupported", "reason": video.unsupported}
        return {"status": "ready", "kind": video.kind, **video.index_info,
                "requests": video.requests - before[0], "bytes": self._bytes(video) - before[1],
                "ms": round((time.monotonic() - started) * 1000)}

    def cached(self, key: str, url: str, position_ms: int, grid_ms: int) -> Result | None:
        """The thumbnail from the disk cache, or None."""
        started = time.monotonic()
        video = self._video(key, url)
        grid_ms = max(1000, grid_ms)
        position = max(0, round(position_ms / grid_ms) * grid_ms)
        path = self._cache_path(video, position, grid_ms)
        try:
            image = path.read_bytes()
            path.touch()
        except OSError:
            return None
        return Result("ok", image, "cache", position, ms=round((time.monotonic() - started) * 1000))

    def frame(self, key: str, url: str, position_ms: int, grid_ms: int, budget: int, token: str) -> Result:
        started = time.monotonic()
        hit = self.cached(key, url, position_ms, grid_ms)
        if hit is not None:
            return hit
        video = self._video(key, url)
        grid_ms = max(1000, grid_ms)
        position = max(0, round(position_ms / grid_ms) * grid_ms)
        cached = self._cache_path(video, position, grid_ms)
        with self.state_lock:
            self.latest = token
        if not self.lock.acquire(timeout=30):
            return Result("busy", position_ms=position, reason="extraction en cours")
        try:
            with self.state_lock:
                if self.latest != token:
                    return Result("cancelled", position_ms=position)
            refusal = self._blocked(video, budget)
            if refusal is not None:
                refusal.position_ms = position
                return refusal
            before = video.requests, self._bytes(video)
            try:
                self._ensure_index(video)
                if video.unsupported:
                    return Result("unsupported", position_ms=position, reason=video.unsupported)
                if video.requests >= budget:
                    return Result("budget", position_ms=position, reason=f"{video.requests} requêtes")
                frame, vf, keyframe_ms = self._read_frame(video, position)
            except (mkvindex.ReadRefused, OSError) as error:
                result = self._refused(video, error)
                result.position_ms = position
                return result
            except (ValueError, IndexError) as error:
                log.info("thumbnail at %d ms: unreadable key frame (%s)", position, error)
                return Result("error", position_ms=position, reason=str(error)[:200])
            video.backoff_s = 0.0
            try:
                image = self._decode(video, frame, vf)
            except RuntimeError as error:
                log.info("thumbnail at %d ms: %s", position, error)
                return Result("error", position_ms=position, reason=str(error)[:200])
            self._store(cached, image)
            result = Result("ok", image, "extracted", position, keyframe_ms, video.requests - before[0],
                            self._bytes(video) - before[1], round((time.monotonic() - started) * 1000))
            log.info("thumbnail at %d ms: key frame %d ms, %d requests, %d bytes, %d ms", position,
                     keyframe_ms, result.requests, result.bytes, result.ms)
            return result
        finally:
            self.lock.release()

    # ---- state ----------------------------------------------------------------------------

    def _video(self, key: str, url: str) -> _Video:
        with self.state_lock:
            video = self.videos.get(key)
            if video is None:
                video = self.videos[key] = _Video(key, url)
                for old in list(self.videos)[:-KEPT_VIDEOS]:
                    gone = self.videos.pop(old)
                    if gone.reader is not None:
                        gone.reader.close()
            elif video.url != url:
                # Same video, new link (debrid tokens change): new connection.
                if video.reader is not None:
                    video.reader.close()
                video.url, video.reader = url, None
            return video

    def _blocked(self, video: _Video, budget: int) -> Result | None:
        now = time.monotonic()
        if video.refused_until > now:
            return Result("refused", reason="pause après un refus du serveur",
                          retry_in_s=round(video.refused_until - now, 1))
        if video.unsupported:
            return Result("unsupported", reason=video.unsupported)
        if video.requests >= budget:
            return Result("budget", reason=f"{video.requests} requêtes")
        return None

    def _refused(self, video: _Video, error: Exception) -> Result:
        video.backoff_s = min(self.settings.thumbs_backoff_max_s,
                              video.backoff_s * 2 if video.backoff_s else self.settings.thumbs_backoff_s)
        video.refused_until = time.monotonic() + video.backoff_s
        if video.reader is not None:
            video.reader.close()
            video.reader = None
        reason = _mask(f"{type(error).__name__}: {error}")
        log.info("thumbnails paused %.0f s: %s", video.backoff_s, reason)
        return Result("refused", reason=reason, retry_in_s=video.backoff_s)

    def _reader(self, video: _Video):
        if video.reader is None:
            video.reader = mkvindex.RangeReader(self.reader_settings, video.url, capped=True)
        return video.reader

    def _bytes(self, video: _Video) -> int:
        return video.reader.counters.bytes if video.reader is not None else 0

    def _count(self, video: _Video, reader, call):
        before = reader.counters.requests
        try:
            return call()
        finally:
            video.requests += reader.counters.requests - before

    # ---- index ------------------------------------------------------------------------------

    def _index_paths(self, video: _Video) -> tuple[Path, Path, Path]:
        stem = hashlib.sha256(video.key.encode()).hexdigest()[:32]
        return (self.references_dir / f"{stem}.mkvindex.json", self.references_dir / f"{stem}.mp4index.json",
                self.references_dir / f"{stem}.noindex")

    def _ensure_index(self, video: _Video) -> None:
        if video.kind is not None or video.unsupported:
            return
        self.references_dir.mkdir(parents=True, exist_ok=True)
        mkv_path, mp4_path, none_path = self._index_paths(video)
        mkv = mkvindex.MkvIndex.load(mkv_path) if mkv_path.is_file() else None
        if mkv is not None:
            self._use_mkv(video, mkv, cached=True)
            return
        mp4 = mp4index.Mp4Index.load(mp4_path) if mp4_path.is_file() else None
        if mp4 is not None:
            self._use_mp4(video, mp4, cached=True)
            return
        if none_path.is_file():
            video.unsupported = none_path.read_text(encoding="utf-8", errors="replace")[:200] or "pas d'index"
            return
        reader = _Counting(self._reader(video))
        try:
            head = self._count(video, reader.reader, lambda: reader.read(0, 65536))
            if head[:4] == EBML_MAGIC:
                mkv = self._count(video, reader.reader,
                                  lambda: mkvindex.read_index(reader, self.settings.index_max_cues_bytes))
                mkv.save(mkv_path)
                self._use_mkv(video, mkv, cached=False)
            elif head[4:8] == b"ftyp":
                mp4 = self._count(video, reader.reader, lambda: mp4index.read_index(reader, None))
                mp4.save(mp4_path)
                self._use_mp4(video, mp4, cached=False)
            else:
                raise mkvindex.NotIndexed("ni Matroska ni MP4")
        except mkvindex.NotIndexed as error:
            video.unsupported = f"pas d'index ({error})"
            none_path.write_text(video.unsupported, encoding="utf-8")
            log.info("thumbnails: %s", video.unsupported)

    def _use_mkv(self, video: _Video, index: mkvindex.MkvIndex, cached: bool) -> None:
        if not index.video or not index.video.get("points"):
            video.unsupported = "pas d'images clés dans le sommaire (Cues)"
            return
        video.kind, video.mkv = "mkv", index
        points = index.video["points"]
        if index.video.get("transfer") in HDR_TRANSFERS:
            video.hdr = True
        elif index.video.get("streamTransfer"):
            video.hdr = index.video["streamTransfer"] in HDR_TRANSFERS.values()
        video.index_info = {"durationMs": index.video.get("durationMs"), "keyframes": len(points),
                            "cached": cached}
        log.info("thumbnails: Matroska index (%s), %d key frames, codec %s", "cache" if cached else "read",
                 len(points), index.video.get("codec"))

    def _use_mp4(self, video: _Video, index: mp4index.Mp4Index, cached: bool) -> None:
        video.kind, video.mp4 = "mp4", index
        if index.transfer:
            video.hdr = index.transfer in HDR_TRANSFERS.values()
        video.index_info = {"durationMs": index.duration_ms, "keyframes": len(index.points), "cached": cached}
        log.info("thumbnails: MP4 index (%s), %d key frames, codec %s", "cache" if cached else "read",
                 len(index.points), index.codec)

    # ---- key frame --------------------------------------------------------------------------

    def _read_frame(self, video: _Video, position_ms: int) -> tuple[tuple[str, bytes], str, int]:
        reader = self._reader(video)
        if video.kind == "mp4":
            index = video.mp4
            point = min(index.points, key=lambda p: abs(p[0] - position_ms))
            sample = self._count(video, reader, lambda: reader.read(point[1], point[2]))
            return (index.codec, index.annexb(sample)), self._filter(video, index.width, index.height), point[0]
        index = video.mkv
        points = index.video["points"]
        target = position_ms * 1e6 / index.scale
        i = min(range(len(points)), key=lambda n: abs(points[n][0] - target))
        block = self._mkv_block(video, reader, index, points, i)
        return ("matroska", self._mini_mkv(index, block)), \
            self._filter(video, index.video.get("width"), index.video.get("height")), \
            round(points[i][0] * index.scale / 1e6)

    def _guess(self, video: _Video, index: mkvindex.MkvIndex) -> int:
        if video.largest:
            return int(min(MAX_GUESS, max(MIN_GUESS, video.largest * 1.5 + 16384)))
        duration = index.video.get("durationMs")
        size = video.reader.size if video.reader is not None and getattr(video.reader, "size", None) else None
        if duration and size:
            return int(min(4 * 1024 * 1024, max(256 * 1024, size / (duration / 1000) * 0.25)))
        return 1024 * 1024

    def _mkv_block(self, video: _Video, reader, index: mkvindex.MkvIndex, points: list, i: int) -> bytes:
        _time, cluster, rel = points[i]
        bound = None
        if i + 1 < len(points):
            _t, next_cluster, next_rel = points[i + 1]
            if next_cluster == cluster and rel is not None and next_rel is not None and next_rel > rel:
                bound = next_rel - rel
            elif next_cluster > cluster:
                bound = next_cluster - cluster - (rel or 0)
        want = self._guess(video, index)
        if bound is not None and bound > 0:
            want = min(want, bound)
        start = index.segment_start + cluster
        number = index.video["number"]
        if rel is not None and video.cluster_header is not None:
            at = start + video.cluster_header + rel
            data = self._count(video, reader, lambda: reader.read(at, want))
            block = self._block_at(data, 0, number)
            if block is not None:
                return self._complete(video, reader, data, 0, block, at)
            video.cluster_header = None  # not where expected: read from the cluster start
        data = self._count(video, reader, lambda: reader.read(start, mkvindex.MAX_HEADER + (rel or 0) + want))
        eid, n = mkvindex._vint(data, 0, keep_marker=True)
        if eid != CLUSTER:
            raise ValueError(f"no cluster at the cue offset ({eid:x})")
        _size, m = mkvindex._vint(data, n)
        head = n + m
        if rel is not None:
            video.cluster_header = head
            block = self._block_at(data, head + rel, number)
            if block is None:
                raise ValueError("relative position not on a video block")
            return self._complete(video, reader, data, head + rel, block, start)
        pos = head
        while pos < len(data) - 16:
            found = self._block_at(data, pos, number)
            if found is not None and found[2]:
                return self._complete(video, reader, data, pos, found, start)
            eid, bn = mkvindex._vint(data, pos, keep_marker=True)
            size, bm = mkvindex._vint(data, pos + bn)
            pos += bn + bm + size
        raise ValueError("no key frame in the cluster read")

    @staticmethod
    def _block_at(data: bytes, pos: int, number: int) -> tuple[int, int, bool] | None:
        """(element ID, total size, key frame) when a block of track `number` starts at pos."""
        try:
            eid, n = mkvindex._vint(data, pos, keep_marker=True)
            size, m = mkvindex._vint(data, pos + n)
            body = pos + n + m
            if eid == mkvindex.BLOCKGROUP:
                inner, i = mkvindex._vint(data, body, keep_marker=True)
                if inner != mkvindex.BLOCK:
                    return None
                _s, j = mkvindex._vint(data, body + i)
                track, _ = mkvindex._vint(data, body + i + j)
                return (eid, n + m + size, True) if track == number else None
            if eid == mkvindex.SIMPLEBLOCK:
                track, k = mkvindex._vint(data, body)
                flags = data[body + k + 2]
                return (eid, n + m + size, bool(flags & 0x80)) if track == number else None
        except (ValueError, IndexError):
            return None
        return None

    def _complete(self, video: _Video, reader, data: bytes, pos: int, block: tuple, offset: int) -> bytes:
        total = block[1]
        video.largest = max(video.largest, total)
        out = data[pos:pos + total]
        if len(out) < total:
            missing_at = offset + len(data)
            out += self._count(video, reader, lambda: reader.read(missing_at, total - len(out)))
        return out

    @staticmethod
    def _mini_mkv(index: mkvindex.MkvIndex, block: bytes) -> bytes:
        def element(eid: int, payload: bytes) -> bytes:
            idb = eid.to_bytes((eid.bit_length() + 7) // 8, "big")
            return idb + (len(payload) | (1 << 56)).to_bytes(8, "big") + payload

        info = element(mkvindex.INFO, element(mkvindex.SCALE, index.scale.to_bytes(4, "big")))
        tracks = element(mkvindex.TRACKS, element(mkvindex.ENTRY, bytes.fromhex(index.video["entry"])))
        cluster = element(CLUSTER, element(TIMESTAMP, b"\0") + block)
        return bytes.fromhex(index.video["ebml"]) + element(mkvindex.SEGMENT, info + tracks + cluster)

    # ---- decode -----------------------------------------------------------------------------

    def _filter(self, video: _Video, width: int | None, height: int | None) -> str:
        out_w = self.settings.thumbs_width
        out_h = 2 * round(out_w * (height or 9) / (width or 16) / 2)
        if not video.hdr:
            return f"scale={out_w}:{out_h}"
        return (f"zscale=w={out_w}:h={out_h}:t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                "tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")

    def _decode(self, video: _Video, frame: tuple[str, bytes], vf: str) -> bytes:
        fmt, data = frame
        if video.hdr is None:
            transfer = self._transfer(fmt, data)
            video.hdr = transfer in HDR_TRANSFERS.values()
            if video.kind == "mkv":
                video.mkv.video["streamTransfer"] = transfer or ""
                video.mkv.save(self._index_paths(video)[0])
            elif video.mp4 is not None:
                video.mp4.transfer = transfer or ""
                video.mp4.save(self._index_paths(video)[1])
            if video.hdr:
                log.info("thumbnails: HDR in the stream (%s), tone mapping", transfer)
                index = video.mkv.video if video.kind == "mkv" else None
                vf = self._filter(video, index.get("width") if index else video.mp4.width,
                                  index.get("height") if index else video.mp4.height)
        proc = subprocess.run(
            [self.settings.ffmpeg, "-hide_banner", "-v", "error", "-protocol_whitelist", "pipe", "-f", fmt,
             "-i", "pipe:0", "-frames:v", "1", "-vf", vf, "-q:v", "5", "-f", "image2pipe", "-c:v", "mjpeg",
             "pipe:1"],
            input=data, capture_output=True, timeout=self.settings.thumbs_timeout_decode_s)
        if proc.returncode != 0 or not proc.stdout:
            raise RuntimeError("decode failed: " + proc.stderr.decode(errors="replace").strip()[-200:])
        return proc.stdout

    def _transfer(self, fmt: str, data: bytes) -> str | None:
        proc = subprocess.run(
            [self.settings.ffprobe, "-v", "error", "-protocol_whitelist", "pipe", "-f", fmt, "-i", "pipe:0",
             "-select_streams", "v:0", "-show_entries", "stream=color_transfer", "-of", "csv=p=0"],
            input=data, capture_output=True, timeout=self.settings.thumbs_timeout_decode_s)
        value = proc.stdout.decode(errors="replace").strip().strip(",").split(",")[0]
        return value or None

    # ---- disk cache -------------------------------------------------------------------------

    def _cache_path(self, video: _Video, position: int, grid_ms: int) -> Path:
        stem = hashlib.sha256(video.key.encode()).hexdigest()[:32]
        return self.cache_dir / stem / f"{grid_ms}-{position}.jpg"

    def _store(self, path: Path, image: bytes) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(image)
        except OSError as error:
            log.info("thumbnail cache not written: %s", error)
            return
        if self.cache_bytes is None:
            self.cache_bytes = sum(f.stat().st_size for f in self.cache_dir.rglob("*.jpg"))
        else:
            self.cache_bytes += len(image)
        if self.cache_bytes > self.settings.thumbs_cache_max_bytes:
            self.prune()

    def prune(self) -> None:
        files = sorted(self.cache_dir.rglob("*.jpg"), key=lambda f: f.stat().st_mtime)
        total = sum(f.stat().st_size for f in files)
        target = self.settings.thumbs_cache_max_bytes * 0.8
        for f in files:
            if total <= target:
                break
            try:
                size = f.stat().st_size
                f.unlink()
                total -= size
            except OSError:
                continue
        for folder in self.cache_dir.iterdir():
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        self.cache_bytes = total
        log.info("thumbnail cache pruned to %d bytes", total)
