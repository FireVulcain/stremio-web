"""Build a synthetic MKV and candidate subtitles with known errors.

The MKV holds three subtitle tracks: a forced English track (few cues, must be
skipped), a German ASS track, and the regular English SRT track (the expected
reference). Candidates are derived from the English track with:
  offset.srt     constant offset of +3.2 s
  framerate.srt  timed for a 25 fps release (ratio 23.976/25) plus +1.5 s
  cut.srt        +2 s, then +8 s after 22 min (a scene missing in the video)
  fps24.srt      timed for a 24 fps release (ratio 1001/1000), +0.8 s
  fps2997.srt    timed for a 30 fps release on 29.97 (same 1001/1000 ratio), -0.6 s
  fps2524.srt    timed for a 25 fps release on 24 fps (ratio 25/24), +1.2 s
A 1001/1000 ratio is almost invisible in one window but drifts by about 7 s
over a two-hour film: the samples mode must still catch it.

python tests/make_test_media.py [OUTPUT_DIR] [--minutes 40]
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync.config import load_settings  # noqa: E402
from autosync.subs import Cue, save_srt  # noqa: E402

WORDS = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore".split()


def make_reference(duration_ms: int, rng: random.Random) -> list[Cue]:
    cues = []
    t = 4000
    while t < duration_ms - 10_000:
        # Dialogue comes in bursts separated by longer silences.
        if rng.random() < 0.08:
            t += rng.randint(15_000, 60_000)
        length = rng.randint(900, 4500)
        text = " ".join(rng.choice(WORDS) for _ in range(rng.randint(2, 9)))
        cues.append(Cue(t, t + length, text))
        t += length + rng.randint(150, 3500)
    return [cue for cue in cues if cue.end < duration_ms]


def derive(reference: list[Cue], transform, rng: random.Random) -> list[Cue]:
    out = []
    for cue in reference:
        if rng.random() < 0.08:  # missing line
            continue
        jitter = rng.randint(-60, 60)
        start = transform(cue.start) + jitter
        end = transform(cue.end) + jitter
        out.append(Cue(int(start), int(end), "fr " + cue.text))
        if rng.random() < 0.04:  # extra line
            out.append(Cue(int(end) + 200, int(end) + 1400, "ligne en plus"))
    return sorted(out, key=lambda cue: cue.start)


def write_ass(cues: list[Cue], path: Path) -> None:
    def t(ms: int) -> str:
        h, rest = divmod(ms, 3_600_000)
        m, rest = divmod(rest, 60_000)
        s, rest = divmod(rest, 1000)
        return f"{h}:{m:02d}:{s:02d}.{rest // 10:02d}"
    lines = [
        "[Script Info]", "ScriptType: v4.00+", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    lines += [f"Dialogue: 0,{t(c.start)},{t(c.end)},Default,,0,0,0,,{c.text}" for c in cues]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", nargs="?", type=Path,
                        default=Path(__file__).resolve().parent.parent / "data" / "test-media")
    parser.add_argument("--minutes", type=float, default=40)
    args = parser.parse_args()
    out: Path = args.output
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(1234)
    duration_ms = int(args.minutes * 60_000)

    reference = make_reference(duration_ms, rng)
    forced = reference[::40]
    save_srt(reference, out / "track_eng.srt")
    save_srt(forced, out / "track_eng_forced.srt")
    write_ass(derive(reference, lambda t: t, rng), out / "track_ger.ass")

    cut_at = 22 * 60_000
    candidates = {
        "offset": (lambda t: t + 3200, {"offsetMs": -3200, "ratio": 1.0}),
        "framerate": (lambda t: t * (24000 / 1001) / 25 + 1500, {"offsetMs": round(-1500 * 25 / (24000 / 1001)), "ratio": 25 / (24000 / 1001)}),
        "cut": (lambda t: t + 2000 + (6000 if t > cut_at else 0), {"offsetMs": -2000, "ratio": 1.0, "splitAtMs": cut_at}),
    }
    # Appended after the original cases so their files stay byte-identical.
    for name, slope, shift in (("fps24", (24000 / 1001) / 24, 800),
                               ("fps2997", (30000 / 1001) / 30, -600),
                               ("fps2524", 24 / 25, 1200)):
        candidates[name] = (lambda t, slope=slope, shift=shift: t * slope + shift,
                            {"offsetMs": round(-shift / slope), "ratio": 1 / slope})
    expected = {}
    for name, (transform, truth) in candidates.items():
        save_srt(derive(reference, transform, rng), out / f"{name}.srt")
        expected[name] = truth
    (out / "expected.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")

    settings = load_settings()
    seconds = duration_ms / 1000
    video = out / "test.mkv"
    cmd = [
        settings.ffmpeg, "-hide_banner", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=24000/1001:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=8000:duration={seconds}",
        "-i", str(out / "track_eng_forced.srt"),
        "-i", str(out / "track_ger.ass"),
        "-i", str(out / "track_eng.srt"),
        "-map", "0:v", "-map", "1:a", "-map", "2", "-map", "3", "-map", "4",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "45", "-g", "48",
        "-c:a", "aac", "-b:a", "16k",
        "-c:s:0", "srt", "-c:s:1", "ass", "-c:s:2", "srt",
        "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=English Forced", "-disposition:s:0", "forced",
        "-metadata:s:s:1", "language=ger", "-metadata:s:s:1", "title=Deutsch",
        "-metadata:s:s:2", "language=eng", "-metadata:s:s:2", "title=English",
        str(video),
    ]
    subprocess.run(cmd, check=True)
    print(f"{len(reference)} reference cues, video {video} ({video.stat().st_size // 1024} KiB)")


if __name__ == "__main__":
    main()
