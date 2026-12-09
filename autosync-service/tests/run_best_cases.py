"""Meilleur FR (autosync/best.py) on the synthetic video.

Serves data/test-media over HTTP (Range support, like a debrid host) and runs
the search with several candidate sets:

1. offset, framerate and cut versions: the offset one wins (same match after
   correction, simplest correction);
2. the exact track second: kept as it is (no correction), the search stops
   there (the third candidate is never downloaded);
3. a forced track (few cues) and a copy cut at half the film: both lose to a
   complete version that needs a framerate ratio;
4. automatic trigger on the MP4 (no Matroska index): skipped, nothing downloaded;
5. click on the MP4 (ffmpeg reads): the second candidate reads nothing more
   from the video than the first one did;
6. a second search on the same video: every candidate comes from the cache.

python tests/run_best_cases.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autosync import best, pipeline, subs  # noqa: E402
from autosync.config import load_settings  # noqa: E402
from autosync.pipeline import SyncError, VideoSource  # noqa: E402
from autosync.progressive import Position  # noqa: E402
from serve_media import RangeHandler  # noqa: E402

MEDIA = Path(__file__).resolve().parent.parent / "data" / "test-media"


class QuietHandler(RangeHandler):
    requests: list[str] = []

    def log_message(self, fmt, *args):
        QuietHandler.requests.append(self.path)


def main() -> int:
    settings = load_settings()
    failures = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        failures += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {name} {detail}", flush=True)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        served = root / "media"
        served.mkdir()
        for name in ("test.mkv", "test.mp4", "test_audio.mkv", "offset.srt", "framerate.srt", "cut.srt", "fps24.srt",
                     "track_eng.srt", "track_eng_forced.srt"):
            shutil.copy(MEDIA / name, served / name)
        half = subs.load_srt(MEDIA / "offset.srt")
        subs.save_srt(half[:len(half) // 2], served / "offset_half.srt")
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=os.path.abspath(served)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        cache_root = root / "cache"
        downloads: list[str] = []

        def downloader(video_key: str):
            folder = cache_root / "subtitles" / video_key.replace(":", "_")

            def download(url: str) -> bytes:
                path = folder / Path(url).name
                if path.is_file():
                    return path.read_bytes()
                downloads.append(Path(url).name)
                import urllib.request
                data = urllib.request.urlopen(url, timeout=10).read()
                folder.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                return data
            return download

        def search(video: str, names: list[str], trigger: str = "click"):
            key = f"best-test:{video}"
            candidates = [best.Candidate(index=i, url=f"{base}/{name}", label=name, origin="OpenSubtitles v3" if i == 0
                                         else "Addon", lang="fre") for i, name in enumerate(names)]
            work = Path(tempfile.mkdtemp(dir=root, prefix=f"work-{trigger}-"))
            return best.run_best(settings, VideoSource(url=f"{base}/{video}", key=key), candidates, work,
                                 cache_root / "refs", downloader(key), lambda *a, **k: None,
                                 Position(600_000, playing=False), None, trigger)

        def show(report: dict) -> str:
            rows = [f"{c['label']}: {c.get('error') or f'score {c['score']:.2f} match {c['match']:.2f} cover {c['coverage']:.2f} simple {c['simplicity']} already {c['already']}'}"
                    for c in report["candidates"]]
            return report["summary"] + " | " + " ; ".join(rows)

        def winner(report: dict) -> str:
            return next(c["label"] for c in report["candidates"] if c["index"] == report["winner"])

        # 1. Simplest correction wins among equally good ones.
        report, srt = search("test.mkv", ["cut.srt", "framerate.srt", "offset.srt"])
        check("offset beats framerate and cut", winner(report) == "offset.srt" and srt is not None
              and report["requests"] <= 7, show(report))
        corrected = subs.parse_srt(srt)
        truth = subs.load_srt(MEDIA / "track_eng.srt")
        starts = sorted(c.start for c in truth)
        close = sum(best._near(starts, c.start, 300) for c in corrected) / len(corrected)
        check("winner delivered corrected", close > 0.9, f"{close:.0%} within 300 ms of the truth")

        # 2. Already on the reference: kept as is, the search stops.
        downloads.clear()
        report, srt = search("test.mkv", ["fps24.srt", "track_eng.srt", "framerate.srt"])
        check("exact track kept as is, search stops", winner(report) == "track_eng.srt" and srt is None
              and report["keepOriginal"] and report["tested"] == 2 and "framerate.srt" not in downloads,
              f"{show(report)} | downloaded {downloads}")

        # 3. Forced and truncated candidates lose to a complete one.
        report, srt = search("test.mkv", ["track_eng_forced.srt", "offset_half.srt", "fps24.srt"])
        forced = next(c for c in report["candidates"] if c["label"] == "track_eng_forced.srt")
        check("forced and truncated lose", winner(report) == "fps24.srt" and (forced.get("error") or forced["forced"]),
              show(report))

        # 4. Automatic trigger without a Matroska index: skipped, nothing downloaded.
        downloads.clear()
        try:
            search("test.mp4", ["offset.srt", "fps24.srt"], trigger="auto")
            check("auto on MP4 skipped", False, "not skipped")
        except best.Skipped as skipped:
            check("auto on MP4 skipped, nothing downloaded", not downloads, f"{skipped}, downloaded {downloads}")

        # 5. Click on the MP4: the video is read for the first candidate only.
        reads = []
        original = pipeline._extract_reference

        def counting(*args, **kwargs):
            reads.append(len(downloads))
            return original(*args, **kwargs)
        pipeline._extract_reference = counting
        downloads.clear()
        try:
            report, srt = search("test.mp4", ["framerate.srt", "offset.srt"])
            after_first = [r for r in reads if r >= 2]
            check("ffmpeg path: no video read for the second candidate", not after_first and reads,
                  f"{len(reads)} read(s) during the first, {len(after_first)} after | {show(report)}")
        except SyncError as error:
            check("ffmpeg path", False, str(error))
        finally:
            pipeline._extract_reference = original

        # 6b. After a change of source ("switch"): runs like a click without an
        # index (the MP4 above), but not in the audio fallback.
        downloads.clear()
        try:
            search("test_audio.mkv", ["offset.srt", "fps24.srt"], trigger="switch")
            check("switch in audio fallback skipped", False, "not skipped")
        except best.Skipped as skipped:
            check("switch in audio fallback skipped, nothing downloaded", "audio" in str(skipped) and not downloads,
                  f"{skipped}, downloaded {downloads}")
        report, _ = search("test.mp4", ["framerate.srt", "offset.srt"], trigger="switch")
        check("switch without index runs like a click", report.get("trigger") == "switch" and report["tested"] >= 1,
              show(report))

        # 6. Same search again: candidates from the cache.
        downloads.clear()
        report, _ = search("test.mkv", ["cut.srt", "framerate.srt", "offset.srt"])
        check("second search: no download", not downloads and winner(report) == "offset.srt", f"downloaded {downloads}")
        server.shutdown()
    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
