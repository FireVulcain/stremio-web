"""Run every synthetic case in every mode and compare with expected.json.

python tests/run_cases.py [MEDIA_DIR]
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync.config import load_settings  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource, run_sync, summary  # noqa: E402

OFFSET_TOLERANCE_MS = 120
RATIO_TOLERANCE = 0.0005


def main() -> int:
    media = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "test-media"
    expected = json.loads((media / "expected.json").read_text(encoding="utf-8"))
    settings = load_settings()
    video_path = media / "test.mkv"
    video = VideoSource(url=str(video_path), key=f"test:{video_path.stat().st_mtime}", allow_file=True)
    failures = 0
    for name, truth in expected.items():
        for mode in ("samples", "window", "full"):
            with tempfile.TemporaryDirectory() as workdir:
                request = SyncRequest(video=video, subtitle=(media / f"{name}.srt").read_bytes(), mode=mode)
                report, _ = run_sync(settings, request, Path(workdir), Path(workdir) / "refs")
            correction = report["correction"]
            problems = []
            if abs(correction["ratio"] - truth["ratio"]) > RATIO_TOLERANCE:
                problems.append(f"ratio {correction['ratio']} != {truth['ratio']:.6f}")
            main_offset = correction["offsetMs"]
            if "splitAtMs" in truth:
                if mode == "full":
                    if correction["splits"] < 1:
                        problems.append("cut not found")
                    # The first segment carries the starting offset.
                    main_offset = correction["segments"][0]["offset_ms"]
                    if report["warnings"]:
                        problems.append("full output still inconsistent")
                elif mode == "samples" and not report["warnings"]:
                    problems.append("cut not flagged")
                # window mode: the cut is after the window, nothing to detect.
            if abs(main_offset - truth["offsetMs"]) > OFFSET_TOLERANCE_MS:
                problems.append(f"offset {main_offset} != {truth['offsetMs']}")
            status = "OK  " if not problems else "FAIL"
            failures += bool(problems)
            print(f"{status} {name:10s} {mode:8s} {summary(report)} | warnings={len(report['warnings'])} "
                  f"| {report['elapsedS']} s {'; '.join(problems)}")
    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
