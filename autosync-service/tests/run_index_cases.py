"""Targeted read through the Matroska Cues (mkvindex.py) on test.mkv.

1. Every text track read through the index gives the same cues as ffmpeg
   (times exactly; ASS text without ffmpeg's font tags).
2. RangeReader against a local HTTP server that misbehaves on purpose:
   - honest server: reads succeed, one connection;
   - 429 twice then fine: retried with backoff;
   - 403 to the targeted reads only: ReadRefused, and a sync falls back to
     ffmpeg (which the server still serves) with the same result;
   - Range ignored (200, whole file): ReadRefused without reading the body;
   - more bytes than asked: only the asked bytes are kept, the connection is closed.
3. The request rate cap holds.

python tests/run_index_cases.py [MEDIA_DIR]
"""

from __future__ import annotations

import dataclasses
import http.server
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync import media, mkvindex, subs  # noqa: E402
from autosync.config import load_settings  # noqa: E402
from autosync.progressive import Position  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource, run_sync, summary  # noqa: E402

TAGS = re.compile(r"</?font[^>]*>")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    behaviour = "ok"
    data = b""
    failures_left = 0
    connections = set()
    requests = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        cls = type(self)
        cls.connections.add(self.client_address)
        cls.requests += 1
        if cls.behaviour == "429" and cls.failures_left > 0:
            cls.failures_left -= 1
            self.send_response(429)
            self.send_header("Retry-After", "1")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        targeted = self.headers.get("User-Agent", "").startswith("autosync-service")
        if cls.behaviour == "403" and targeted:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if cls.behaviour == "no-range" and targeted:
            self.send_response(200)
            self.send_header("Content-Length", str(len(cls.data)))
            self.end_headers()
            try:
                self.wfile.write(cls.data)
            except OSError:
                pass
            return
        match = re.match(r"bytes=(\d+)-(\d*)$", self.headers.get("Range", ""))
        start = int(match.group(1)) if match else 0
        end = int(match.group(2)) if match and match.group(2) else len(cls.data) - 1
        if cls.behaviour == "too-long" and targeted:
            end = min(len(cls.data) - 1, end + 1_000_000)
        end = min(end, len(cls.data) - 1)
        body = cls.data[start:end + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(cls.data)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


def serve(data: bytes):
    Handler.data = data
    server = http.server.ThreadingHTTPServer(("127.0.0.2", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> int:
    media_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "test-media"
    settings = load_settings()
    source = str(media_dir / "test.mkv")
    failures = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        failures += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {name} {detail}")

    # 1. Same cues as ffmpeg.
    reader = mkvindex.FileReader(source)
    index = mkvindex.read_index(reader, settings.index_max_cues_bytes)
    probe = media.probe(settings, source, True)
    for track in probe.subtitles:
        entry = index.track_for(track.sub_index, track.codec)
        if entry is None:
            check(f"track {track.sub_index} indexed", False)
            continue
        cues = mkvindex.read_cues(reader, index, entry, None, None, settings.index_coalesce_bytes)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ffmpeg.srt"
            media.extract_subtitle_window(settings, source, track, out, None, None, probe.start_ms, True)
            reference = subs.load_srt(out)
        same = len(cues) == len(reference) and all(
            (a.start, a.end, a.text) == (b.start, b.end, TAGS.sub("", b.text).strip()) for a, b in zip(cues, reference))
        check(f"track {track.sub_index} ({track.codec}) same cues as ffmpeg", same, f"{len(cues)} cues")
        # Timings from the index alone (no block read): the same starts and ends.
        timed = mkvindex.timings(index, entry, None, None)
        check(f"track {track.sub_index} timings from the index alone", timed is not None and
              [(c.start, c.end) for c in timed] == [(c.start, c.end) for c in cues],
              f"{len(timed or [])} cues")
        window = mkvindex.timings(index, entry, 60_000, 120_000)
        check(f"track {track.sub_index} timings of one window", window is not None and
              [(c.start, c.end) for c in window] == [(c.start, c.end) for c in cues if 60_000 <= c.start < 120_000])

    # A byte of the cluster header that looks like a block ID followed by a huge
    # size must not trigger a huge read (seen on a real file: 218 MiB for one window).
    entry = next(t for t in index.tracks if t.points)
    point = entry.points[0]
    offset = index.segment_start + point[2] + mkvindex.MIN_HEADER + point[3]
    real = reader.read(offset, mkvindex.BLOCK_READ)
    shift = next(i for i in range(8) if real[i] in (0xA0, 0xA3))
    # Two bytes before the real block: a block ID and the first byte of an 8-byte size.
    fake = bytes([0xA3, 0x01]) + real[shift:]
    sizes = []

    class Recording:
        def read(self, start, length):
            sizes.append(length)
            return reader.read(start, length)

    unit_ms = index.scale / 1_000_000
    cue = mkvindex._cue_at(Recording(), fake, 0, offset + shift - 2, index, entry, point, unit_ms)
    check("false block ID before the block: no huge read", cue is not None and all(
        size <= mkvindex.MAX_BLOCK_BYTES for size in sizes), f"reads {sizes}, cue {cue and cue.text[:20]!r}")
    reader.close()

    # 2. Misbehaving servers. 127.0.0.2 is not "local" for the pipeline (only
    # 127.0.0.1, localhost and ::1 are), so the rules for remote servers apply.
    data = Path(source).read_bytes()
    server = serve(data)
    url = f"http://127.0.0.2:{server.server_address[1]}/test.mkv"
    fast = dataclasses.replace(settings, index_backoff_s=0.2, index_max_requests_per_s=50.0,
                               index_max_bytes_per_s=100_000_000)

    Handler.behaviour, Handler.connections, Handler.requests = "ok", set(), 0
    reader = mkvindex.RangeReader(fast, url, capped=True)
    for i in range(10):
        assert reader.read(i * 1000, 512) == data[i * 1000:i * 1000 + 512]
    reader.close()
    check("honest server: one connection", len(Handler.connections) == 1, f"{len(Handler.connections)} connection(s)")

    Handler.behaviour, Handler.failures_left = "429", 2
    reader = mkvindex.RangeReader(fast, url, capped=True)
    started = time.monotonic()
    ok = reader.read(0, 16) == data[:16]
    check("429 twice: retried after Retry-After", ok and reader.counters.retries == 2,
          f"{reader.counters.retries} retries, {time.monotonic() - started:.1f} s")
    reader.close()

    Handler.behaviour, Handler.requests = "no-range", 0
    reader = mkvindex.RangeReader(fast, url, capped=True)
    try:
        reader.read(0, 16)
        check("Range ignored: refused", False)
    except mkvindex.ReadRefused as error:
        check("Range ignored: refused, body not read", reader.counters.bytes == 0, str(error))
    reader.close()

    Handler.behaviour = "too-long"
    reader = mkvindex.RangeReader(fast, url, capped=True)
    chunk = reader.read(5000, 100)
    check("longer answer: asked bytes only", chunk == data[5000:5100], f"{len(chunk)} bytes kept")
    reader.close()

    Handler.behaviour, Handler.requests = "ok", 0
    capped = dataclasses.replace(fast, index_max_requests_per_s=5.0)
    reader = mkvindex.RangeReader(capped, url, capped=True)
    started = time.monotonic()
    for i in range(6):
        reader.read(i * 100, 16)
    elapsed = time.monotonic() - started
    check("rate cap 5 requests/s", elapsed >= 0.95, f"6 requests in {elapsed:.2f} s")
    reader.close()

    # 3. A refusing server: the sync falls back to ffmpeg and gives the same result.
    candidate = (media_dir / "offset.srt").read_bytes()
    results = {}
    blocks = dataclasses.replace(fast, index_timings_only=False)
    for behaviour in ("ok", "403"):
        Handler.behaviour = behaviour
        with tempfile.TemporaryDirectory() as tmp:
            request = SyncRequest(video=VideoSource(url=url, key=f"index-{behaviour}"), subtitle=candidate,
                                  mode="samples")
            report, _ = run_sync(blocks, request, Path(tmp), Path(tmp) / "refs")
        results[behaviour] = report
        print(f"     {behaviour}: {summary(report)} | index {report['indexRead']} | "
              f"read {report['stages'][0]['read'].get('method')}")
    same = results["ok"]["correction"]["offsetMs"] == results["403"]["correction"]["offsetMs"]
    check("403: fallback to ffmpeg, same offset", same and results["403"]["indexRead"]["disabled"] is not None
          and results["ok"]["stages"][0]["read"]["method"] == "index")
    # 4. Timings only: the index read (a few requests), then no request per cue.
    Handler.behaviour, Handler.requests = "ok", 0
    with tempfile.TemporaryDirectory() as tmp:
        request = SyncRequest(video=VideoSource(url=url, key="index-timings"), subtitle=candidate, mode="samples")
        report, _ = run_sync(fast, request, Path(tmp), Path(tmp) / "refs")
    index_read = report["indexRead"]
    check("timings only: same offset, index requests only",
          report["correction"]["offsetMs"] == results["ok"]["correction"]["offsetMs"]
          and index_read["timingReads"] > 0 and index_read["requests"] < results["ok"]["indexRead"]["requests"]
          and report["stages"][0]["read"]["method"] == "index", f"{index_read}")
    # 5. Block reads kept in the cache: a second sync on the same video asks nothing.
    with tempfile.TemporaryDirectory() as tmp:
        counts = []
        for _ in range(2):
            request = SyncRequest(video=VideoSource(url=url, key="index-blocks-cache"), subtitle=candidate,
                                  mode="samples")
            report, _ = run_sync(blocks, request, Path(tmp), Path(tmp) / "refs")
            counts.append((report["indexRead"]["requests"], report["stages"][0]["read"].get("method"),
                           report["correction"]["offsetMs"]))
            # Forget the reference and the result, keep the index and the blocks.
            for path in (Path(tmp) / "refs").glob("*"):
                if not path.name.endswith((".blocks.json", ".mkvindex.json")):
                    path.unlink()
    check("block cache: second sync without requests", counts[0][0] > 0 and counts[1][0] == 0 and counts[1][1] == "index"
          and counts[0][2] == counts[1][2], f"{counts}")

    # 6. Request budget: the job stops reading blocks, no ffmpeg, a result anyway.
    tight = dataclasses.replace(blocks, index_max_requests_per_job=12)
    with tempfile.TemporaryDirectory() as tmp:
        request = SyncRequest(video=VideoSource(url=url, key="index-budget"), subtitle=candidate, mode="auto",
                              position=Position(600_000, playing=False))
        report, _ = run_sync(tight, request, Path(tmp), Path(tmp) / "refs")
    index_read = report["indexRead"]
    check("request budget: at most the budget, stops there", index_read["requests"] <= 12
          and "budget" in (index_read["disabled"] or ""), f"{index_read} | {summary(report)}")
    server.shutdown()
    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
