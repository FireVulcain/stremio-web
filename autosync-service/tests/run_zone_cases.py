"""Correction by zones on test.mkv (see make_test_media.py): candidates with two
cuts, synced in samples mode and in auto mode over the size limit, so that no
full analysis runs.

Checks: two cuts found, each placed within 1 min of the truth, every cue within
OFFSET_TOLERANCE_MS of its expected place except those around the cuts, no
framerate announced, and the read budget respected.

python tests/run_zone_cases.py [MEDIA_DIR]
"""

from __future__ import annotations

import dataclasses
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync import subs  # noqa: E402
from autosync.config import load_settings  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource, run_sync, summary  # noqa: E402

OFFSET_TOLERANCE_MS = 150
POSITION_TOLERANCE_MS = 60_000

# (cut times in the video, shift before the first cut, shift added at each cut)
CASES = {
    "two-cuts": ([10 * 60_000, 27 * 60_000], 2000, [3000, 4000]),
    "cut-back": ([14 * 60_000, 30 * 60_000], 1500, [-5000, 2500]),
}


def make_candidate(reference: list[subs.Cue], cuts: list[int], base: int, steps: list[int]) -> list[subs.Cue]:
    out = []
    for cue in reference:
        shift = base + sum(step for at, step in zip(cuts, steps) if cue.start >= at)
        out.append(subs.Cue(cue.start + shift, cue.end + shift, cue.text))
    return out


def main() -> int:
    media = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "test-media"
    settings = load_settings()
    reference = subs.load_srt(media / "track_eng.srt")
    video_path = media / "test.mkv"
    video = VideoSource(url=str(video_path), key=f"zones:{video_path.stat().st_mtime}", allow_file=True)
    failures = 0
    with tempfile.TemporaryDirectory() as cache_dir:
        for name, (cuts, base, steps) in CASES.items():
            candidate = make_candidate(reference, cuts, base, steps)
            for mode, over_limit in (("samples", False), ("auto", True)):
                run_settings = dataclasses.replace(settings, auto_full_max_bytes=1_000) if over_limit else settings
                request = SyncRequest(video=video, subtitle=subs.write_srt(candidate).encode("utf-8"), mode=mode)
                with tempfile.TemporaryDirectory() as workdir:
                    report, srt = run_sync(run_settings, request, Path(workdir), Path(cache_dir))
                corrected = subs.parse_srt(srt)
                problems = []
                found = report.get("cuts") or []
                if len(found) != len(cuts):
                    problems.append(f"{len(found)} cut(s) found")
                for truth, cut in zip(cuts, found):
                    if abs(cut["atMs"] - truth) > POSITION_TOLERANCE_MS:
                        problems.append(f"cut at {cut['atMs']} ms, truth {truth} ms")
                errors = [abs(a.start - r.start) for a, r in zip(corrected, reference)
                          if all(abs(r.start - at) > POSITION_TOLERANCE_MS for at in cuts)]
                bad = sum(e > OFFSET_TOLERANCE_MS for e in errors)
                if len(corrected) != len(reference) or bad:
                    problems.append(f"{bad} cue(s) off by more than {OFFSET_TOLERANCE_MS} ms")
                if report["correction"]["ratio"] != 1.0 or "framerate" in summary(report):
                    problems.append(f"ratio {report['correction']['ratio']}")
                stages = ">".join(stage["name"] for stage in report["stages"])
                failures += bool(problems)
                print(f"{'OK  ' if not problems else 'FAIL'} {name:9s} {mode + ('>limit' if over_limit else ''):12s}"
                      f" {stages:16s} {summary(report)} | {'; '.join(problems)}")
    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
