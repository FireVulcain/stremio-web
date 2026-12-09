"""Seek-bar thumbnails (autosync/thumbs.py) against local files served over HTTP.

python tests/run_thumb_cases.py [MEDIA_DIR]

1. Matroska: index read once (and saved where the sync reads it, with its
   subtitle tracks), one request per thumbnail, read size bounded by the next
   key frame, cache hit without any request, JPEG of the asked width.
2. MP4 (H.264): exact key frame read, one request.
3. No index (MPEG-TS): no thumbnail, no read past the first one, remembered.
4. Request budget per video.
5. A request superseded while waiting is dropped without any read.
6. A 429 stops at once (no retry), then a pause without requests.
7. HDR (PQ in the stream, not in the track): tone mapped.
8. Disk cache past its size: oldest files removed.
9. Torrent links of the streaming server are recognised.
"""

from __future__ import annotations

import dataclasses
import http.server
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync import mkvindex, thumbs  # noqa: E402
from autosync.config import load_settings  # noqa: E402


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    files: dict[str, bytes] = {}
    behaviour = "ok"
    requests: list[tuple[str, int, int]] = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        cls = type(self)
        data = cls.files.get(self.path.split("?")[0])
        match = re.match(r"bytes=(\d+)-(\d*)$", self.headers.get("Range", ""))
        if data is None or not match:
            self.send_response(404 if data is None else 200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start = int(match.group(1))
        end = min(int(match.group(2)) if match.group(2) else len(data) - 1, len(data) - 1)
        cls.requests.append((self.path, start, end - start + 1))
        if cls.behaviour == "429":
            self.send_response(429)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = data[start:end + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


def main() -> int:
    media = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "test-media"
    base = load_settings()
    failures = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        failures += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {name} {detail}")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        ts = tmp / "test.ts"
        subprocess.run([base.ffmpeg, "-v", "error", "-i", str(media / "test.mp4"), "-t", "20", "-c", "copy",
                        str(ts)], check=True)
        hdr = tmp / "hdr.mkv"
        subprocess.run([base.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=6",
                        "-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-x265-params",
                        "log-level=error:keyint=24:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
                        str(hdr)], check=True)
        Handler.files = {"/test.mkv": (media / "test.mkv").read_bytes(), "/test.mp4": (media / "test.mp4").read_bytes(),
                         "/test.ts": ts.read_bytes(), "/hdr.mkv": hdr.read_bytes()}
        server = http.server.ThreadingHTTPServer(("127.0.0.2", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.2:{server.server_address[1]}"
        settings = dataclasses.replace(base, index_max_requests_per_s=50.0, index_max_bytes_per_s=50_000_000)
        refs, cache = tmp / "references", tmp / "thumbs"
        service = thumbs.Thumbs(settings, refs, cache)

        # 1. Matroska.
        Handler.requests = []
        ready = service.prepare("k-mkv", f"{url}/test.mkv", 300)
        check("mkv: index read", ready["status"] == "ready" and ready["kind"] == "mkv" and ready["keyframes"] > 100,
              str({k: ready.get(k) for k in ("status", "keyframes", "requests", "bytes")}))
        shared = mkvindex.MkvIndex.load(next(refs.glob("*.mkvindex.json")))
        check("mkv: index shared with the sync (subtitle tracks and video)",
              shared is not None and len(shared.tracks) >= 2 and shared.video is not None)
        rows = []
        for i, position in enumerate((300_000, 900_000, 1_500_000, 2_100_000)):
            Handler.requests = []
            result = service.frame("k-mkv", f"{url}/test.mkv", position + 3_000, 20_000, 300, f"t{i}")
            rows.append((result, list(Handler.requests)))
        index = service.videos["k-mkv"].mkv
        points = index.video["points"]

        def bound(keyframe_ms: int) -> int:
            target = keyframe_ms * 1e6 / index.scale
            i = min(range(len(points)), key=lambda n: abs(points[n][0] - target))
            nxt = points[i + 1]
            return nxt[2] - points[i][2] if nxt[1] == points[i][1] else nxt[1] - points[i][1]

        check("mkv: thumbnails extracted", all(r.status == "ok" and r.source == "extracted" for r, _ in rows),
              str([(r.status, r.requests, r.bytes) for r, _ in rows]))
        check("mkv: one request each after the first", all(r.requests == 1 for r, _ in rows[1:]))
        check("mkv: position on the grid", rows[0][0].position_ms == 300_000, str(rows[0][0].position_ms))
        check("mkv: read bounded by the next key frame",
              all(reqs[-1][2] <= bound(r.keyframe_ms) + mkvindex.MAX_HEADER for r, reqs in rows[1:]),
              str([(reqs[-1][2], bound(r.keyframe_ms)) for r, reqs in rows[1:]]))
        image = rows[1][0].image
        width = int.from_bytes(image[image.find(b"\xff\xc0") + 7:image.find(b"\xff\xc0") + 9], "big")
        check("mkv: JPEG of the asked width", image[:2] == b"\xff\xd8" and width == settings.thumbs_width, str(width))
        Handler.requests = []
        again = service.frame("k-mkv", f"{url}/test.mkv", 905_000, 20_000, 300, "t9")
        check("mkv: cache hit, no request", again.status == "ok" and again.source == "cache" and not Handler.requests)
        fresh = thumbs.Thumbs(settings, refs, cache)
        Handler.requests = []
        warm = fresh.prepare("k-mkv", f"{url}/test.mkv", 300)
        check("mkv: index from the disk cache after a restart", warm["status"] == "ready" and warm["cached"]
              and not Handler.requests)

        # 2. MP4.
        Handler.requests = []
        ready = service.prepare("k-mp4", f"{url}/test.mp4", 300)
        result = service.frame("k-mp4", f"{url}/test.mp4", 1_200_000, 20_000, 300, "m1")
        sizes = {p[0]: p[2] for p in service.videos["k-mp4"].mp4.points}
        check("mp4: index then exact key frame read", ready["status"] == "ready" and result.status == "ok"
              and result.requests == 1 and result.bytes == sizes[result.keyframe_ms],
              str((ready.get("keyframes"), result.requests, result.bytes)))

        # 3. No index.
        Handler.requests = []
        first = service.prepare("k-ts", f"{url}/test.ts", 300)
        after = len(Handler.requests)
        second = service.frame("k-ts", f"{url}/test.ts", 5_000, 20_000, 300, "s1")
        check("no index: no thumbnail, one read only", first["status"] == "unsupported" and after == 1
              and second.status == "unsupported" and len(Handler.requests) == 1, str(first))

        # 4. Budget.
        service.videos["k-mkv"].requests = 299
        Handler.requests = []
        over = [service.frame("k-mkv", f"{url}/test.mkv", 60_000 * n + 41_000, 20_000, 300, f"b{n}")
                for n in range(3)]
        check("budget: stops at the budget", [r.status for r in over] == ["ok", "budget", "budget"]
              and len(Handler.requests) == 1, str([r.status for r in over]))

        # 5. Superseded request.
        service.lock.acquire()
        box = {}
        worker = threading.Thread(target=lambda: box.update(old=service.frame(
            "k-mp4", f"{url}/test.mp4", 400_000, 20_000, 300, "old")))
        worker.start()
        time.sleep(0.3)
        service.latest = "new"
        Handler.requests = []
        service.lock.release()
        worker.join()
        check("superseded request dropped without a read", box["old"].status == "cancelled" and not Handler.requests)

        # 6. 429.
        Handler.behaviour, Handler.requests = "429", []
        refused = service.frame("k-mp4", f"{url}/test.mp4", 2_400_000, 20_000, 300, "r1")
        count = len(Handler.requests)
        paused = service.frame("k-mp4", f"{url}/test.mp4", 2_600_000, 20_000, 300, "r2")
        check("429: stops at once, then pauses", refused.status == "refused" and count == 1
              and paused.status == "refused" and len(Handler.requests) == 1 and paused.retry_in_s > 0,
              str((refused.reason, refused.retry_in_s, count)))
        Handler.behaviour = "ok"

        # 7. HDR.
        result = service.frame("k-hdr", f"{url}/hdr.mkv", 3_000, 1_000, 300, "h1")
        check("hdr: PQ found in the key frame, tone mapped", result.status == "ok"
              and service.videos["k-hdr"].hdr is True, str((result.status, result.reason)))

        # 8. Cache size.
        small = thumbs.Thumbs(dataclasses.replace(settings, thumbs_cache_max_bytes=20_000), refs, tmp / "small")
        for n in range(8):
            small.frame("k-mkv", f"{url}/test.mkv", 100_000 + n * 200_000, 20_000, 300, f"c{n}")
        total = sum(f.stat().st_size for f in (tmp / "small").rglob("*.jpg"))
        check("cache: oldest removed past the size", total <= 20_000, f"{total} bytes")

        # 9. Torrents.
        check("torrent links recognised", thumbs.is_torrent("http://127.0.0.1:11470/" + "a" * 40 + "/0")
              and not thumbs.is_torrent("http://127.0.0.1:11470/proxy/d=x/file.mkv")
              and not thumbs.is_torrent("https://host.example/" + "a" * 40 + "/0"))
        server.shutdown()

    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
