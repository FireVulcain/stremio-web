"""Replay real cases from the reference cache, without the video.

Each case is a folder of data/real-tests/ with a case.json, the candidate
subtitle (candidate.srt) and the reference the service extracted for it:

  kind "subtitles-samples": reference.srt holds the cues of the embedded text
    track inside the sample windows. The candidate is aligned as in the
    samples stage; when the windows disagree, it is corrected by zones as the
    service does without a full analysis. Extra windows cannot be read without
    the video, so the cuts are only placed between the sample windows. Then
    compared window by window with the reference and with the offsets
    measured by hand for each window (expectedWindowOffsetsMs).
  kind "audio-full": reference.wav is the whole audio track (8 kHz mono). The
    candidate is aligned as in the full analysis, then its cue starts are
    compared with the sound onsets (end of silences found by ffmpeg
    silencedetect). Human timed subtitles sit about 80 ms before these onsets
    (measured on small-town-s01e04: rus ASS against the Korean audio).

For every case the script also checks that no cue is lost, sent past the end
of the video or squeezed to 0.

python tests/replay_cases.py [CASE ...]
"""

from __future__ import annotations

import bisect
import json
import re
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync import pipeline, subs, zones  # noqa: E402
from autosync.config import load_settings  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent / "data" / "real-tests"
MATCH_MS = 1500
ONSET_MS = 600


def start_gaps(cues: list[subs.Cue], reference: list[subs.Cue], start: int, end: int) -> list[int]:
    """cue.start - reference.start for each reference cue in [start, end) with a candidate near it."""
    starts = [c.start for c in cues]
    gaps = []
    for ref in reference:
        if not start <= ref.start < end:
            continue
        i = bisect.bisect_left(starts, ref.start)
        near = [starts[k] for k in (i - 1, i) if 0 <= k < len(starts)]
        if near:
            best = min(near, key=lambda s: abs(s - ref.start))
            if abs(best - ref.start) <= MATCH_MS:
                gaps.append(best - ref.start)
    return gaps


def onsets(settings, wav: Path) -> list[int]:
    run = subprocess.run([settings.ffmpeg, "-hide_banner", "-nostats", "-i", str(wav), "-af",
                          "silencedetect=noise=-35dB:d=0.15", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace")
    return sorted(round(float(m) * 1000) for m in re.findall(r"silence_end: ([\d.]+)", run.stderr))


def onset_gaps(cues: list[subs.Cue], points: list[int]) -> list[int]:
    gaps = []
    for cue in cues:
        i = bisect.bisect_left(points, cue.start)
        near = [points[k] for k in (i - 1, i) if 0 <= k < len(points)]
        if near:
            best = min(near, key=lambda p: abs(p - cue.start))
            if abs(best - cue.start) <= ONSET_MS:
                gaps.append(cue.start - best)
    return gaps


def coverage(candidate: list[subs.Cue], corrected: list[subs.Cue], duration_ms: int) -> list[str]:
    problems = []
    if len(corrected) != len(candidate):
        problems.append(f"{len(candidate) - len(corrected)} cue(s) lost")
    beyond = sum(c.start >= duration_ms for c in corrected)
    if beyond:
        problems.append(f"{beyond} cue(s) after the end of the video")
    squeezed = sum(c.start == 0 for c in corrected) - sum(c.start == 0 for c in candidate)
    if squeezed > 0:
        problems.append(f"{squeezed} cue(s) moved to 0")
    return problems


def replay(settings, folder: Path) -> bool:
    case = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    candidate_bytes = (folder / "candidate.srt").read_bytes()
    candidate = subs.parse_srt(subs.decode_bytes(candidate_bytes))
    duration = case["durationMs"]
    print(f"== {folder.name}: {case.get('note', '')}")
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        if case["kind"] == "subtitles-samples":
            request = SyncRequest(video=VideoSource(url="replay", key=folder.name), subtitle=candidate_bytes,
                                  mode="samples")
            request.resolved(settings)
            reference_cues = subs.load_srt(folder / "reference.srt")
            reference = {"kind": "subtitles", "cues": reference_cues}
            meta = {"windows": case["windows"], "durationMs": duration}
        else:
            request = SyncRequest(video=VideoSource(url="replay", key=folder.name), subtitle=candidate_bytes,
                                  mode="full")
            request.resolved(settings)
            wav = folder / "reference.wav"
            reference = {"kind": "audio", "timeline": wav, "windows": [(0, None, wav)]}
            meta = {"windows": None, "durationMs": duration}
        result, corrected = pipeline._align(settings, request, candidate, reference, meta, workdir,
                                            lambda step, stage=None, eta_s=None: None, case["kind"])
        if case["kind"] == "subtitles-samples" and "cut" in result["issues"]:
            initial = [(s, l, subs.cues_in_range(reference_cues, s, s + l)) for s, l in case["windows"]]
            # With the whole reference track saved (reference-full.srt), extra
            # windows are real ones, as the targeted read would give them.
            full_path = folder / "reference-full.srt"
            full_reference = subs.load_srt(full_path) if full_path.is_file() else None

            def fetch(start: int, length: int):
                if full_reference is None:
                    return None
                return subs.cues_in_range(full_reference, start - pipeline.MAX_ALIGN_CUE_MS, start + length), 0

            zoned = zones.correct_by_zones(settings, candidate, pipeline._for_alignment(candidate), initial,
                                           fetch, duration,
                                           round(request.sample_minutes_steps[0] * 60_000),
                                           settings.cut_search_precision_s * 1000, settings.cut_search_max_bytes,
                                           workdir, max_shift_ms=settings.cut_search_max_shift_s * 1000)
            if zoned is not None:
                corrected = zoned.corrected
                result = {"issues": ["cutImprecise"] if zoned.unresolved else [],
                          "correction": {"ratio": zoned.ratio, "offsetMs": zoned.segments[0]["offset_ms"],
                                         "splits": len(zoned.cuts)}}
                print(f"zones: ratio {zoned.ratio:.6f} ({'explique les extraits' if zoned.ratio_explains_all else 'non retenu'}),"
                      f" {sum(w.added for w in zoned.windows)} extrait(s) en plus")
                print("zones: " + ", ".join(f"{seg['offset_ms'] / 1000:+.3f} s jusqu'à {seg['end_ms'] / 60000:.0f} min"
                                            for seg in zoned.segments)
                      + " | coupures vers " + ", ".join(f"{c.at_ms / 60000:.0f} min (± {c.uncertainty_ms / 60000:.0f})"
                                                       for c in zoned.cuts))
    correction = result["correction"]
    print(f"correction: ratio {correction['ratio']}, offset {correction['offsetMs']} ms, "
          f"{correction['splits']} cut(s); issues {result['issues']}")
    problems = coverage(candidate, corrected, duration)
    print(f"last cue at {corrected[-1].start / 60000:.1f} min of {duration / 60000:.1f} min: "
          + ("; ".join(problems) if problems else "every cue kept, inside the video"))
    if case["kind"] == "subtitles-samples":
        expected = case.get("expectedWindowOffsetsMs") or [None] * len(case["windows"])
        for n, ((start, length), want) in enumerate(zip(case["windows"], expected), start=1):
            gaps = start_gaps(corrected, reference_cues, start, start + length)
            count = sum(start <= c.start < start + length for c in reference_cues)
            got = f"median {statistics.median(gaps):+.0f} ms over {len(gaps)}/{count}" if gaps else f"no match (0/{count})"
            print(f"  window {n} at {start / 60000:.1f} min: corrected - reference start {got}"
                  + (f" (offset that fits this window: {want / 1000:+.3f} s)" if want is not None else ""))
    else:
        points = onsets(settings, folder / "reference.wav")
        gaps = onset_gaps(corrected, points)
        q = statistics.quantiles(gaps, n=4)
        print(f"  cue start - sound onset: median {statistics.median(gaps):+.0f} ms "
              f"(quartiles {q[0]:+.0f} / {q[2]:+.0f}), {len(gaps)}/{len(corrected)} cues near an onset")
        print("  checks: " + ", ".join(f"{c['startMs'] / 60000:.0f} min {c['residualMs']:+d} ms"
                                       for c in result["checks"] if c["residualMs"] is not None))
    if (folder / "result-full-targeted.srt").is_file() and (folder / "reference-full.srt").is_file():
        compare_full(folder, corrected, case)
    return not problems


def within(cues: list[subs.Cue], reference_starts: list[int], tolerance_ms: int = 750) -> float:
    """Share of cues that start within tolerance_ms of a reference cue."""
    near = 0
    for cue in cues:
        i = bisect.bisect_left(reference_starts, cue.start)
        near += any(0 <= k < len(reference_starts) and abs(reference_starts[k] - cue.start) <= tolerance_ms
                    for k in (i - 1, i))
    return near / len(cues) if cues else 0.0


def compare_full(folder: Path, corrected: list[subs.Cue], case: dict) -> None:
    """Compare with the full analysis read through the index (same candidate, same video)."""
    full = subs.load_srt(folder / "result-full-targeted.srt")
    starts = sorted(c.start for c in subs.load_srt(folder / "reference-full.srt"))
    edges = case.get("compareRegionsMin") or [0, 10_000]
    print("  vs complet ciblé, répliques à moins de 750 ms d'une réplique de référence :")
    for low, high in zip(edges, edges[1:]):
        def part(cues):
            return [c for c in cues if low * 60_000 <= c.start < high * 60_000]
        print(f"    {low}-{high} min : ce mode {within(part(corrected), starts):.0%}"
              f" ({len(part(corrected))}), complet ciblé {within(part(full), starts):.0%} ({len(part(full))})")
    print(f"    total : ce mode {within(corrected, starts):.0%}, complet ciblé {within(full, starts):.0%}")
    by_text: dict[str, list[int]] = {}
    for cue in full:
        by_text.setdefault(cue.text, []).append(cue.start)
    gaps = []
    for cue in corrected:
        same = by_text.get(cue.text)
        if same:
            gaps.append(abs(cue.start - same.pop(0)))
    if gaps:
        gaps.sort()
        print(f"    écart au complet ciblé : médiane {statistics.median(gaps):.0f} ms, P90 {gaps[int(0.9 * len(gaps))]} ms,"
              f" > 750 ms {sum(g > 750 for g in gaps)}/{len(gaps)}")


def main() -> int:
    settings = load_settings()
    names = sys.argv[1:] or sorted(p.name for p in ROOT.iterdir() if (p / "case.json").is_file())
    failures = sum(not replay(settings, ROOT / name) for name in names)
    print("all passed" if failures == 0 else f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
