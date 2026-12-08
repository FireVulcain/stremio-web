"""Audio fallback cases on test_audio.mkv (see make_audio_media.py).

The video has no text subtitle track: the reference is the audio track the
player plays. Track 1 (kor) is on time, track 0 (rus, default) is a voice-over
1.5 s late. Audio alignment is less precise than a text reference (voice
activity onsets, AAC priming): the tolerance is 250 ms.

python tests/run_audio_cases.py [MEDIA_DIR]
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync.config import load_settings  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource, run_sync, summary  # noqa: E402

TOLERANCE_MS = 250
RATIO_TOLERANCE = 0.0005
VOICE_OVER_DELAY_MS = 1500


def main() -> int:
    media = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "data" / "test-media"
    expected = json.loads((media / "expected.json").read_text(encoding="utf-8"))
    settings = load_settings()
    video_path = media / "test_audio.mkv"
    video = VideoSource(url=str(video_path), key=f"audio-test:{video_path.stat().st_mtime}", allow_file=True)
    failures = 0
    with tempfile.TemporaryDirectory() as cache_dir:
        cache = Path(cache_dir)
        cases = [(name, mode, 1) for name in expected for mode in ("auto", "full")]
        cases += [("offset", "samples", 0), ("offset", "samples", None)]
        for name, mode, ordinal in cases:
            truth = expected[name]
            audio = None if ordinal is None else {"ordinal": ordinal, "lang": ["rus", "kor"][ordinal]}
            request = SyncRequest(video=video, subtitle=(media / f"{name}.srt").read_bytes(), mode=mode, audio=audio)
            with tempfile.TemporaryDirectory() as workdir:
                report, _ = run_sync(settings, request, Path(workdir), cache)
            correction = report["correction"]
            problems = []
            # Track 0 (and the default track, which is track 0) speaks 1.5 s late.
            late = VOICE_OVER_DELAY_MS if ordinal in (0, None) else 0
            want_index = 0 if ordinal in (0, None) else 1
            if report["method"] != "audio" or report["reference"].get("audioIndex") != want_index:
                problems.append(f"reference {report['reference']}")
            if abs(correction["ratio"] - truth["ratio"]) > RATIO_TOLERANCE:
                problems.append(f"ratio {correction['ratio']} != {truth['ratio']:.6f}")
            main_offset = correction["offsetMs"]
            if "splitAtMs" in truth:
                if correction["splits"] < 1:
                    problems.append("cut not found")
                main_offset = correction["segments"][0]["offset_ms"] if correction["segments"] else main_offset
            if abs(main_offset - (truth["offsetMs"] + late)) > TOLERANCE_MS:
                problems.append(f"offset {main_offset} != {truth['offsetMs'] + late}")
            stages = ">".join(stage["name"] for stage in report["stages"])
            failures += bool(problems)
            print(f"{'OK  ' if not problems else 'FAIL'} {name:10s} {mode:8s} a:{ordinal} {summary(report)} | {stages}"
                  f" | {report['elapsedS']} s {'; '.join(problems)}")
    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
