"""Run every synthetic case in every mode and compare with expected.json.

python tests/run_cases.py [MEDIA_DIR] [VIDEO_NAME]
"""

from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync.config import load_settings  # noqa: E402
from autosync.media import probe  # noqa: E402
from autosync.subs import load_srt, parse_srt  # noqa: E402
from autosync import progressive  # noqa: E402
from autosync.progressive import Position  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource, run_sync, summary  # noqa: E402

OFFSET_TOLERANCE_MS = 120
RATIO_TOLERANCE = 0.0005


def _embedded_first_pts(settings, video_path: Path) -> int:
    import subprocess
    out = subprocess.run([settings.ffmpeg, "-v", "error", "-copyts", "-i", str(video_path), "-map", "0:s:2",
                          "-f", "srt", "-"], capture_output=True, check=True).stdout.decode()
    return parse_srt(out)[0].start


def _original_first(video_path: Path) -> int:
    return load_srt(video_path.parent / "track_eng.srt")[0].start


def main() -> int:
    media = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "test-media"
    video_name = sys.argv[2] if len(sys.argv) > 2 else "test.mkv"
    expected = json.loads((media / "expected.json").read_text(encoding="utf-8"))
    settings = load_settings()
    video_path = media / video_name
    video = VideoSource(url=str(video_path), key=f"test:{video_path.stat().st_mtime}", allow_file=True)
    # Players start their clock at 0 (pts minus the container start_time), and a
    # remux may shift every stream. The truth is the embedded English track in
    # player time, compared with the track_eng.srt the candidates come from.
    start_ms = probe(settings, str(video_path), allow_file=True).start_ms
    shift_ms = _embedded_first_pts(settings, video_path) - start_ms - _original_first(video_path)
    print(f"container start_time {start_ms} ms, embedded track shift {shift_ms} ms in player time")
    failures = 0
    for name, truth in expected.items():
        for mode in ("auto", "samples", "window", "full"):
            with tempfile.TemporaryDirectory() as workdir:
                request = SyncRequest(video=video, subtitle=(media / f"{name}.srt").read_bytes(), mode=mode)
                report, _ = run_sync(settings, request, Path(workdir), Path(workdir) / "refs")
            correction = report["correction"]
            problems = []
            if abs(correction["ratio"] - truth["ratio"]) > RATIO_TOLERANCE:
                problems.append(f"ratio {correction['ratio']} != {truth['ratio']:.6f}")
            main_offset = correction["offsetMs"]
            expected_offset = truth["offsetMs"] + shift_ms
            if "splitAtMs" in truth:
                if mode == "full":
                    if correction["splits"] < 1:
                        problems.append("cut not found")
                    # The first segment carries the starting offset.
                    main_offset = correction["segments"][0]["offset_ms"]
                    if report["warnings"]:
                        problems.append("full output still inconsistent")
                elif mode in ("samples", "auto"):
                    # Without the full analysis: correction by zones, the cut located
                    # with extra windows (see run_zone_cases.py for several cuts).
                    cuts = report.get("cuts") or []
                    if len(cuts) != 1 or abs(cuts[0]["atMs"] - truth["splitAtMs"]) > 60_000:
                        problems.append(f"cut not located: {cuts}")
                    else:
                        main_offset = correction["segments"][0]["offset_ms"]
                # window mode: the cut is after the window, nothing to detect.
            if abs(main_offset - expected_offset) > OFFSET_TOLERANCE_MS:
                problems.append(f"offset {main_offset} != {expected_offset}")
            stages = [stage["name"] for stage in report["stages"]]
            if mode == "auto" and stages != ["zones"]:
                # Progressive calibration; the full analysis only if its zones are unreliable.
                problems.append(f"stages {stages} != ['zones']")
            status = "OK  " if not problems else "FAIL"
            failures += bool(problems)
            print(f"{status} {name:10s} {mode:8s} {summary(report)} | warnings={len(report['warnings'])} "
                  f"| {'>'.join(stages)} | {report['read']['bytes'] / 1048576:.1f} MiB | {report['elapsedS']} s {'; '.join(problems)}")
    # auto without the index (ffmpeg windows): the same progressive calibration,
    # the player at 1 min; the scene result comes first, through `interim`.
    plain = dataclasses.replace(settings, index_read=False)
    interims = []
    with tempfile.TemporaryDirectory() as workdir:
        request = SyncRequest(video=video, subtitle=(media / "cut.srt").read_bytes(), mode="auto",
                              position=Position(60_000, playing=False))
        report, _ = run_sync(plain, request, Path(workdir), Path(workdir) / "refs",
                             interim=lambda temp, srt, reason: interims.append((reason, temp)))
    stages = [stage["name"] for stage in report["stages"]]
    reasons = [reason for reason, _ in interims]
    ok = stages == ["zones"] and len(report.get("cuts") or []) == 1 and reasons[:1] == ["scene"]         and report["timeline"]["firstS"] <= report["timeline"]["totalS"]
    failures += not ok
    print(f"{'OK  ' if ok else 'FAIL'} ffmpeg windows: {'>'.join(stages)} | interim {reasons} | "
          f"timeline {report['timeline']} | {report['warnings']}")

    # Zones still unreliable at the end: the full analysis runs when the time
    # guard allows it (indexed track, estimate under the limit), else a warning.
    original = progressive.Engine.unreliable
    progressive.Engine.unreliable = lambda self, result: ["cutImprecise"]
    try:
        for limit, expected in ((600, ["zones", "full"]), (0, ["zones"])):
            timed = dataclasses.replace(settings, auto_full_max_bytes=1_000_000, auto_full_max_targeted_s=limit)
            with tempfile.TemporaryDirectory() as workdir:
                request = SyncRequest(video=video, subtitle=(media / "cut.srt").read_bytes(), mode="auto")
                report, _ = run_sync(timed, request, Path(workdir), Path(workdir) / "refs")
            stages = [stage["name"] for stage in report["stages"]]
            plan = report.get("autoFull") or {}
            ok = stages == expected and plan.get("by") == "time" and (bool(limit) or bool(report["warnings"]))
            failures += not ok
            print(f"{'OK  ' if ok else 'FAIL'} unreliable zones, limit {limit} s: {'>'.join(stages)} | estimate "
                  f"{plan.get('estimateS')} s | {report['warnings']}")
    finally:
        progressive.Engine.unreliable = original
    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
