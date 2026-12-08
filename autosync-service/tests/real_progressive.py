"""Progressive calibration (auto mode) on a real stream, timed.

Runs the auto mode in this process, as the service would, the player at
--position minutes and playing (the position moves on in real time). Prints
the time to the first calibration, the time until the part to come is
calibrated, the total time and the number of requests, then the error of the
first and last results against a ground truth (--truth: the same subtitle in
sync, cue by cue) or against the reference track (--reference: share of cues
within 750 ms of a reference cue).

python tests/real_progressive.py URL CANDIDATE --position 30 [--truth T.srt]
    [--reference R.srt] [--exclude-lang rus] [--cold] [--seek AFTER_S:TO_MIN]
    [--log]

--cold: empty cache folder (the Matroska index is read again, as the first time).
--seek AFTER_S:TO_MIN: AFTER_S seconds into the job, the player jumps to TO_MIN.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import logging
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync import subs  # noqa: E402
from autosync.config import load_settings  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource, run_sync, summary  # noqa: E402
from autosync.progressive import Position  # noqa: E402


def truth_errors(truth: list[subs.Cue], cues: list[subs.Cue], low: int, high: int) -> str:
    by_text: dict[str, list[int]] = {}
    for cue in truth:
        by_text.setdefault(cue.text, []).append(cue.start)
    gaps = []
    for cue in cues:
        same = by_text.get(cue.text)
        if same:
            start = same.pop(0)
            if low <= start < high:
                gaps.append(abs(cue.start - start))
    if not gaps:
        return "aucune réplique comparable"
    gaps.sort()
    return (f"{len(gaps)} répliques, écart médian {statistics.median(gaps):.0f} ms, max {gaps[-1]} ms,"
            f" <= 300 ms {sum(g <= 300 for g in gaps) / len(gaps):.0%}")


def near_reference(reference: list[int], cues: list[subs.Cue], low: int, high: int) -> str:
    part = [c for c in cues if low <= c.start < high]
    near = 0
    for cue in part:
        i = bisect.bisect_left(reference, cue.start)
        near += any(0 <= k < len(reference) and abs(reference[k] - cue.start) <= 750 for k in (i - 1, i))
    return f"{near / len(part):.0%} de {len(part)} répliques à moins de 750 ms d'une réplique de référence" if part else "-"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("candidate")
    parser.add_argument("--position", type=float, default=0.0, help="minutes")
    parser.add_argument("--truth")
    parser.add_argument("--reference")
    parser.add_argument("--exclude-lang")
    parser.add_argument("--cold", action="store_true")
    parser.add_argument("--seek")
    parser.add_argument("--cache", help="dossier de cache (défaut : temporaire si --cold, sinon data/bench-cache)")
    parser.add_argument("--log", action="store_true")
    args = parser.parse_args()
    if args.log:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = load_settings()
    url = Path(args.url).read_text().strip() if Path(args.url).is_file() else args.url
    video = VideoSource(url=url, key=f"bench:{hashlib.sha256(url.split('?')[0].encode()).hexdigest()[:16]}")
    position = Position(round(args.position * 60_000), playing=True)
    request = SyncRequest(video=video, subtitle=Path(args.candidate).read_bytes(), subtitle_name=Path(args.candidate).name,
                          mode="auto", position=position,
                          exclude_reference_languages=[args.exclude_lang] if args.exclude_lang else None)
    events = []
    started = time.monotonic()

    def interim(report, srt, reason):
        events.append((reason, time.monotonic() - started, report["timeline"].get("firstRequests"),
                       position.current()[0], subs.parse_srt(srt)))
        print(f"  {time.monotonic() - started:6.1f} s  {reason:8s} {summary(report)}", flush=True)

    def progress(step, stage=None, eta_s=None):
        if args.log:
            return
        print(f"  {time.monotonic() - started:6.1f} s  · {step}{f' (reste ~{eta_s:.0f} s)' if eta_s else ''}", flush=True)

    if args.seek:
        after, to = args.seek.split(":")
        timer = threading.Timer(float(after), lambda: position.update(round(float(to) * 60_000), True))
        timer.daemon = True
        timer.start()
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "refs" if args.cold else Path(args.cache or settings.data_path / "bench-cache")
        report, srt = run_sync(settings, request, Path(tmp), cache, progress, interim)
    total = time.monotonic() - started
    timeline = report["timeline"]
    print(f"résultat : {summary(report)}")
    print(f"premier calage {timeline.get('firstS')} s ({timeline.get('firstRequests')} requêtes), partie à venir "
          f"{timeline.get('aheadS')} s ({timeline.get('aheadRequests')} requêtes), zones {timeline.get('zonesS')} s, "
          f"total {total:.1f} s, {timeline.get('requests')} requêtes, étapes {[s['name'] for s in report['stages']]}, "
          f"index {report.get('indexRead')}")
    final = subs.parse_srt(srt)
    p = round(args.position * 60_000)
    if events:
        first = events[0][4]
        if args.truth:
            truth = subs.load_srt(Path(args.truth))
            print(f"  premier calage, -1/+2 min autour de la position : {truth_errors(truth, first, p - 60_000, p + 120_000)}")
            print(f"  résultat final, partout : {truth_errors(truth, final, 0, 10 ** 9)}")
        if args.reference:
            reference = sorted(c.start for c in subs.load_srt(Path(args.reference)))
            print(f"  premier calage, -1/+2 min : {near_reference(reference, first, p - 60_000, p + 120_000)}")
            print(f"  résultat final, partout : {near_reference(reference, final, 0, 10 ** 9)}")
    out = Path(tempfile.gettempdir()) / "real_progressive_last.json"
    out.write_text(json.dumps({"timeline": timeline, "summary": summary(report), "warnings": report["warnings"],
                               "events": [(e[0], round(e[1], 1), e[2], e[3]) for e in events]}, ensure_ascii=False),
                   encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
