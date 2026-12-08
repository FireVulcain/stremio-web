"""Audio fallback cases on test_audio.mkv (see make_audio_media.py).

The video has no text subtitle track: the reference is the audio track the
player plays. Track 1 (kor) is on time, track 0 (rus, default) is a voice-over
1.5 s late. Audio alignment is less precise than a text reference (voice
activity onsets): the tolerance is 250 ms.

The AAC priming gives the container a negative start_time (-64 ms here).
Players show the video from start_time, so speech placed at t in the source
WAV is heard at t - start_time: the expected offsets move by the same amount,
as for test.mkv in the subtitle cases.

python tests/run_audio_cases.py [MEDIA_DIR]
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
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
    start = subprocess.run([settings.ffprobe, "-v", "error", "-show_entries", "format=start_time", "-of", "csv=p=0",
                            str(video_path)], capture_output=True, text=True, check=True).stdout.strip()
    start_shift_ms = -round(float(start) * 1000)
    print(f"start_time {start} s: expected offsets {start_shift_ms:+d} ms")
    video = VideoSource(url=str(video_path), key=f"audio-test:{video_path.stat().st_mtime}", allow_file=True)
    failures = 0
    with tempfile.TemporaryDirectory() as cache_dir:
        cache = Path(cache_dir)
        # Audio: auto goes straight to the full analysis; samples are only run when
        # asked (with a warning) or when the file is over the auto size limit.
        cases = [(name, mode, 1, False) for name in expected for mode in ("auto", "full")]
        cases += [("offset", "samples", 0, False), ("offset", "samples", None, False), ("offset", "auto", 1, True)]
        for name, mode, ordinal, over_limit in cases:
            truth = expected[name]
            audio = None if ordinal is None else {"ordinal": ordinal, "lang": ["rus", "kor"][ordinal]}
            request = SyncRequest(video=video, subtitle=(media / f"{name}.srt").read_bytes(), mode=mode, audio=audio)
            with tempfile.TemporaryDirectory() as workdir:
                run_settings = dataclasses.replace(settings, auto_full_max_bytes=1_000) if over_limit else settings
                report, _ = run_sync(run_settings, request, Path(workdir), cache)
            correction = report["correction"]
            problems = []
            # Track 0 (and the default track, which is track 0) speaks 1.5 s late.
            late = (VOICE_OVER_DELAY_MS if ordinal in (0, None) else 0) + start_shift_ms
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
            error = main_offset - (truth["offsetMs"] + late)
            if abs(error) > TOLERANCE_MS:
                problems.append(f"offset {main_offset} != {truth['offsetMs'] + late}")
            stages = ">".join(stage["name"] for stage in report["stages"])
            want_stages = "samples-2" if mode == "samples" or over_limit else "full"
            if stages != want_stages:
                problems.append(f"stages {stages} != {want_stages}")
            audio_warning = any(w.startswith("Repli audio") for w in report["warnings"])
            if audio_warning != (want_stages != "full"):
                problems.append(f"warnings {report['warnings']}")
            failures += bool(problems)
            print(f"{'OK  ' if not problems else 'FAIL'} {name:10s} {mode + ('>8Go' if over_limit else ''):8s} a:{ordinal} {summary(report)} | {stages}"
                  f" | erreur {error:+d} ms | {report['elapsedS']} s {'; '.join(problems)}")
    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
