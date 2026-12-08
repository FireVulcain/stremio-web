"""Replay the progressive calibration (auto mode) without the video.

The reference track comes from reference-full.srt (the whole track, as the
targeted read gives it). Each read costs what it would cost on a debrid link:
one request per cue at the rate cap (4 per second), plus the probe and a cold
index read, so the times printed are estimates of the real ones; the
computing time (alass) is real.

For each start position: time to the first calibration, time until the part
to come is calibrated, total time, requests; then the result against the full
analysis read through the index (result-full-targeted.srt): around the
position at the first calibration, on the part to come once it is done, and
everywhere at the end. An optional seek replays a jump during the job.

python tests/replay_progressive.py [CASE] [--positions 30,90,150] [--seek 40:120]
  --seek AFTER:TO  after AFTER reads, the player jumps to TO minutes.
"""

from __future__ import annotations

import argparse
import bisect
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync import media, pipeline, progressive, subs  # noqa: E402
from autosync.config import load_settings  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource  # noqa: E402
from replay_cases import within  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent / "data" / "real-tests"
REQUEST_S = 0.25  # 4 requests per second
PROBE_S = 0.5
INDEX_S = 2.6  # cold index read of test 1 (2,5 MB in 7 requests), measured


def gaps_to_full(corrected: list[subs.Cue], full: list[subs.Cue], low: int, high: int) -> list[int]:
    by_text: dict[str, list[int]] = {}
    for cue in full:
        by_text.setdefault(cue.text, []).append(cue.start)
    gaps = []
    for cue in corrected:
        same = by_text.get(cue.text)
        if same:
            start = same.pop(0)
            if low <= start < high:
                gaps.append(abs(cue.start - start))
    return gaps


def describe(gaps: list[int]) -> str:
    if not gaps:
        return "aucune réplique comparable"
    gaps = sorted(gaps)
    return (f"{len(gaps)} répliques, écart médian {statistics.median(gaps):.0f} ms, P90 {gaps[int(0.9 * len(gaps))]} ms,"
            f" <= 300 ms {sum(g <= 300 for g in gaps) / len(gaps):.0%}, > 750 ms {sum(g > 750 for g in gaps)}")


def run(settings, folder: Path, position_min: float, seek: tuple[int, float] | None, verbose: bool = False) -> dict:
    case = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    candidate_bytes = (folder / "candidate.srt").read_bytes()
    reference = subs.load_srt(folder / "reference-full.srt")
    full = subs.load_srt(folder / "result-full-targeted.srt")
    starts = [cue.start for cue in reference]
    duration = case["durationMs"]
    clock = {"reads": 0.0, "requests": 0, "calls": 0}
    position = progressive.Position(round(position_min * 60_000), playing=True)

    def fake_index_read(settings, request, indexed, start_ms, end_ms, on_read=None):
        lo, hi = bisect.bisect_left(starts, start_ms), bisect.bisect_left(starts, end_ms)
        cues = [subs.Cue(c.start, c.end, c.text) for c in reference[lo:hi]]
        clock["reads"] += len(cues) * REQUEST_S
        clock["requests"] += len(cues)
        clock["calls"] += 1
        if seek and clock["calls"] == seek[0]:
            position.update(round(seek[1] * 60_000), True)
        return cues, media.ReadStats(len(cues) * 1024, len(cues))

    pipeline._indexed = lambda settings, request, track: ("replay", None, None)
    pipeline._index_read = fake_index_read
    pipeline._requests = lambda request: clock["requests"]
    probe = SimpleNamespace(duration_ms=duration, start_ms=0, size_bytes=case.get("sizeBytes"), subtitles=[],
                            audio=[], read=media.ReadStats())
    track = SimpleNamespace(describe=lambda: {"codec": "subrip", "language": "eng"})
    request = SyncRequest(video=VideoSource(url="replay", key=folder.name), subtitle=candidate_bytes, mode="auto",
                          position=position)
    request.resolved(settings)
    events = []
    started = time.monotonic()

    def interim(report, srt, reason):
        events.append({"reason": reason, "at": time.monotonic() - started + clock["reads"] + PROBE_S + INDEX_S,
                       "requests": clock["requests"], "cues": subs.parse_srt(srt), "position": position.current()[0]})

    with tempfile.TemporaryDirectory() as tmp:
        candidate = pipeline._prepare_candidate(settings, request, Path(tmp))
        meta = {"method": "subtitles", "source": track.describe(), "windows": None, "durationMs": duration,
                "sizeBytes": probe.size_bytes}
        engine, result, issues, timeline = pipeline._progressive(settings, request, candidate, probe, track, meta,
                                                                 Path(tmp), lambda *a, **k: None, interim, started)
    total = time.monotonic() - started + clock["reads"] + PROBE_S + INDEX_S
    p = round(position_min * 60_000)
    print(f"-- départ à {position_min:g} min{f', saut à {seek[1]:g} min après {seek[0]} lectures' if seek else ''}")
    if not events:
        print("   aucun calage publié")
        return {}
    first = events[0]
    print(f"   premier calage : {first['at']:.1f} s estimées, {first['requests']} requêtes")
    print(f"     autour de la position (-1/+2 min) : {describe(gaps_to_full(first['cues'], full, p - 60_000, p + 120_000))}")
    ahead = next((e for e in events if e["reason"] == "ahead"), events[-1])
    ahead_at = timeline.get("aheadS")
    print(f"   partie à venir calée : {ahead['at']:.1f} s estimées (dernier calage publié avant la partie vue),"
          f" {ahead['requests']} requêtes, {len(events)} calage(s) publiés en tout")
    print(f"     partie à venir : {describe(gaps_to_full(ahead['cues'], full, p, duration))}")
    for event in events:
        if event["reason"] == "seek":
            q = event["position"]
            print(f"   calage après le saut ({q / 60000:.0f} min) : {event['at']:.1f} s, autour : "
                  f"{describe(gaps_to_full(event['cues'], full, q - 60_000, q + 120_000))}")
    print(f"   fin des zones : {total:.1f} s estimées, {clock['requests']} requêtes, {len(engine.windows)} extraits"
          f" ({len(engine.trusted())} fiables), ratio {engine.ratio:.6f}, problèmes {issues or 'aucun'}"
          f"{f' (à venir fini au temps réel {ahead_at} s)' if ahead_at else ''}")
    if verbose:
        for w in engine.windows:
            print(f"     extrait {w.start_ms / 60000:6.1f}-{w.end_ms / 60000:6.1f} min, {len(w.cues):3d} répliques,"
                  f" décalage {w.offsets.get(engine.ratio)}, correspondance {w.match.get(engine.ratio)}")
    if result is not None:
        print(f"     partout : {describe(gaps_to_full(result.corrected, full, 0, duration))}")
        ref_starts = sorted(starts)
        edges = case.get("compareRegionsMin") or [0, 10_000]
        parts = []
        for low, high in zip(edges, edges[1:]):
            mine = [c for c in result.corrected if low * 60_000 <= c.start < high * 60_000]
            theirs = [c for c in full if low * 60_000 <= c.start < high * 60_000]
            parts.append(f"{low}-{high} min {within(mine, ref_starts):.0%}/{within(theirs, ref_starts):.0%}")
        print(f"     à moins de 750 ms d'une réplique de référence (ce mode/complet) : {', '.join(parts)},"
              f" total {within(result.corrected, ref_starts):.0%}/{within(full, ref_starts):.0%}")
        for cut in result.cuts:
            print(f"     coupure vers {cut.at_ms / 60000:.2f} min ± {cut.uncertainty_ms / 1000:.0f} s, confirmée {engine._locate(cut.left, cut.right)[2]}, "
                  f"{engine.at_risk(cut.left, cut.right, cut.at_ms, cut.uncertainty_ms)} réplique(s) en jeu")
        print("     zones : " + ", ".join(f"{s['offset_ms'] / 1000:+.1f} s jusqu'à {s['end_ms'] / 60000:.0f} min"
                                       for s in result.segments))
    return {"first": first["at"], "requests": clock["requests"], "total": total}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("case", nargs="?", default="eye-test-1-fr-other-release")
    parser.add_argument("--positions", default="30,90,150")
    parser.add_argument("--seek", help="AFTER:TO, after AFTER reads the player jumps to TO minutes")
    parser.add_argument("--windows", action="store_true", help="liste les extraits lus")
    args = parser.parse_args()
    settings = load_settings()
    seek = None
    if args.seek:
        after, to = args.seek.split(":")
        seek = (int(after), float(to))
    folder = ROOT / args.case
    slow = []
    for position in (float(p) for p in args.positions.split(",")):
        outcome = run(settings, folder, position, seek, args.windows)
        if not outcome or outcome["first"] >= 10:
            slow.append(position)
    print("premier calage sous 10 s partout" if not slow else f"premier calage lent ou absent à {slow} min")
    return 1 if slow else 0


if __name__ == "__main__":
    sys.exit(main())
