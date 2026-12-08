"""Ground truth test on a real film, read from its stream URL.

The film must be a MULTI release with a complete (non forced) French text track
and an English text track. The French track is the ground truth: it is in sync
with the video by construction. Degraded copies of it are synced with the
French track excluded from the reference choice (so the reference is the
English track), and the result is compared with the truth, cue by cue.

python tests/real_film.py URL [--name SLUG] [--modes samples,window,full] [--truth-lang fre]

Get URL from the player with: node tests/current_stream.mjs
Writes data/real-tests/SLUG/{truth.srt, variants/*.srt, results/*, report.md, report.json}.

Volume read is what ffmpeg/ffprobe read from the input (libavformat AVIO
statistics). For a debrid or direct HTTP link it is what crossed the network.
For a torrent served by the streaming server, the server downloads pieces on
its own schedule: the real network volume can be higher.
"""

from __future__ import annotations

import argparse
import logging
import hashlib
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autosync import media  # noqa: E402
from autosync.config import load_settings  # noqa: E402
from autosync.pipeline import SyncRequest, VideoSource, _to_player_time, run_sync, summary  # noqa: E402
from autosync.subs import Cue, load_srt, parse_srt, save_srt  # noqa: E402

MIB = 1048576
FPS_23976 = 24000 / 1001


def variants(truth: list[Cue], duration_ms: int) -> dict[str, tuple[list[Cue], str]]:
    cut_at = int(duration_ms * 0.45)
    first, second = int(duration_ms * 0.3), int(duration_ms * 0.7)

    def make(transform) -> list[Cue]:
        return [Cue(round(transform(c.start)), round(transform(c.end)), c.text) for c in truth]

    return {
        "offset": (make(lambda t: t + 2500), "+2,5 s"),
        "fps25": (make(lambda t: t * FPS_23976 / 25 + 1000), "25/23,976, +1 s"),
        "fps24": (make(lambda t: t * FPS_23976 / 24 - 700), "24/23,976, -0,7 s"),
        "cut": (make(lambda t: t + 1500 + (5000 if t >= cut_at else 0)),
                f"+1,5 s puis +6,5 s après {cut_at // 60000} min"),
        # Two cuts, the second large (a release with other scenes, as in eye test 1).
        "cuts2": (make(lambda t: t + 1500 + (5000 if t >= first else 0) + (30000 if t >= second else 0)),
                  f"+1,5 s, +6,5 s après {first // 60000} min, +36,5 s après {second // 60000} min"),
        # A real framerate change plus a cut: the ratio must still be found.
        "fps25cut": (make(lambda t: t * FPS_23976 / 25 + 1000 + (8000 if t >= cut_at else 0)),
                     f"25/23,976, +1 s puis +9 s après {cut_at // 60000} min"),
    }


def errors(truth: list[Cue], corrected: list[Cue]) -> dict:
    if len(truth) == len(corrected):
        deltas = [c.start - t.start for t, c in zip(truth, corrected)]
    else:
        # Pair by text, in order, when alass dropped degenerate cues.
        by_text: dict[str, list[int]] = {}
        for cue in corrected:
            by_text.setdefault(cue.text, []).append(cue.start)
        deltas = []
        for cue in truth:
            starts = by_text.get(cue.text)
            if starts:
                deltas.append(starts.pop(0) - cue.start)
    absolute = sorted(abs(d) for d in deltas)
    n = len(absolute)
    return {
        "pairs": n,
        "medianAbsMs": int(statistics.median(absolute)) if n else None,
        "p90AbsMs": absolute[int(n * 0.9)] if n else None,
        "maxAbsMs": absolute[-1] if n else None,
        "signedMedianMs": int(statistics.median(deltas)) if n else None,
        "within100": round(sum(a <= 100 for a in absolute) / n, 3) if n else None,
        "within300": round(sum(a <= 300 for a in absolute) / n, 3) if n else None,
    }


def open_seek_bytes(settings, url: str, start_s: float) -> int:
    """Bytes read to open the file, seek to start_s and read a single packet.

    Same open (header, stream info) and seek as the extraction, without the
    window itself.
    """
    args = [settings.ffprobe, "-v", "verbose", "-protocol_whitelist", media.NETWORK_PROTOCOLS,
            "-read_intervals", f"{start_s:.3f}%+#1", "-show_entries", "packet=pts_time", "-of", "json", url]
    return media.read_stats(media.run(args, settings.timeout_probe_s, f"ffprobe open+seek {start_s:.0f} s")).bytes


def format_size(size) -> str:
    return f"{size / MIB:.1f}" if size is not None else "?"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--name", help="dossier de sortie (défaut : hash de l'URL)")
    parser.add_argument("--modes", default="auto,samples,samples4,window,full")
    parser.add_argument("--truth-lang", default="fre")
    parser.add_argument("--variants", help="variantes à lancer, séparées par des virgules (défaut : toutes)")
    parser.add_argument("--audio-only", action="store_true", help="référence audio même s'il y a une piste texte")
    parser.add_argument("--audio-track", type=int, help="rang de la piste audio (0 = première)")
    parser.add_argument("--log", action="store_true", help="journal du service sur la sortie d'erreur")
    args = parser.parse_args()
    if args.log:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    settings = load_settings()
    modes = [m for m in args.modes.split(",") if m]
    slug = args.name or hashlib.sha256(args.url.encode()).hexdigest()[:12]
    out = settings.data_path / "real-tests" / slug
    (out / "variants").mkdir(parents=True, exist_ok=True)
    (out / "results").mkdir(parents=True, exist_ok=True)
    report: dict = {"name": slug, "runs": []}

    # 1. Probe and pick the ground truth track.
    probe = media.probe(settings, args.url)
    size_result = media.run([settings.ffprobe, "-v", "error", "-protocol_whitelist", media.NETWORK_PROTOCOLS,
                             "-show_entries", "format=size,bit_rate", "-of", "json", args.url],
                            settings.timeout_probe_s, "ffprobe size")
    fmt = json.loads(size_result.stdout or b"{}").get("format", {})
    file_size = int(fmt["size"]) if fmt.get("size") else None
    truth_langs = media.expand_languages([args.truth_lang])
    truth_tracks = [t for t in probe.subtitles if t.is_text and t.language in truth_langs and not t.forced]
    report["file"] = {"sizeBytes": file_size, "durationMs": probe.duration_ms, "startMs": probe.start_ms,
                      "tracks": [t.describe() | {"hi": t.hearing_impaired} for t in probe.subtitles]}
    print(f"file {format_size(file_size)} MiB, {probe.duration_ms / 60000:.1f} min, start {probe.start_ms} ms")
    for track in probe.subtitles:
        print(f"  track {track.index}: {track.codec} {track.language or '?'} '{track.title}'"
              f"{' forced' if track.forced else ''}{' SDH' if track.hearing_impaired else ''}")
    if not truth_tracks:
        print("No complete French text track: cannot build the ground truth.")
        return 2
    reference_choice = media.choose_reference_track(probe.subtitles, [args.truth_lang])
    if reference_choice is None:
        print("No other text track to use as reference.")
        return 2
    print(f"reference (French excluded): track {reference_choice.index} {reference_choice.language}")

    # 2. Extract the whole truth track once (a full read of the file).
    truth_path = out / "truth.srt"
    if truth_path.is_file():
        truth = load_srt(truth_path)
        print(f"truth: {len(truth)} cues (cached)")
    else:
        candidates = sorted(truth_tracks, key=lambda t: (t.hearing_impaired, t.sub_index))
        track = candidates[0]
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "truth_pts.srt"
            stats = media.extract_subtitle_window(settings, args.url, track, raw, None, None, probe.start_ms)
            truth = _to_player_time(load_srt(raw), probe.start_ms)
        save_srt(truth, truth_path)
        report["truthExtraction"] = {"track": track.describe(), "bytes": stats.bytes,
                                     "seconds": round(time.monotonic() - started, 1)}
        print(f"truth: track {track.index}, {len(truth)} cues, read {stats.bytes / MIB:.1f} MiB"
              f" in {time.monotonic() - started:.0f} s")
    report["truthCues"] = len(truth)
    report["truthLang"] = args.truth_lang

    # 3. Sync every variant in every mode, the truth language excluded from the reference.
    # "samples4" is the samples mode with fixed 4 min windows, to compare with the adaptive one.
    video = VideoSource(url=args.url, key=f"real:{hashlib.sha256(args.url.encode()).hexdigest()[:16]}")
    reference_cache = out / "references"
    stage_reads: dict[str, dict] = report.setdefault("stageReads", {})
    for name, (cues, description) in variants(truth, probe.duration_ms or truth[-1].end).items():
        if args.variants and name not in args.variants.split(","):
            continue
        path = out / "variants" / f"{name}.srt"
        save_srt(cues, path)
        for mode in modes:
            request = SyncRequest(video=video, subtitle=path.read_bytes(), subtitle_name=path.name,
                                  mode="samples" if mode == "samples4" else mode,
                                  sample_minutes=4.0 if mode == "samples4" else None,
                                  exclude_reference_languages=[args.truth_lang],
                                  reference_kind="audio" if args.audio_only else None,
                                  audio={"ordinal": args.audio_track} if args.audio_track is not None else None)
            with tempfile.TemporaryDirectory() as tmp:
                started = time.monotonic()
                temporary = []
                result, srt = run_sync(settings, request, Path(tmp), reference_cache,
                                       interim=lambda report, _srt, reason: temporary.append(
                                           f"{reason} {report['timeline'].get('firstS')} s: {summary(report)}"))
                elapsed = time.monotonic() - started
            (out / "results" / f"{name}.{mode}.srt").write_text(srt, encoding="utf-8")
            measured = errors(truth, parse_srt(srt))
            for stage in result["stages"]:
                if stage["read"].get("cached"):
                    stage["read"] = stage["read"].get("firstRead") or stage["read"]
                if stage["read"].get("extractBytes") is not None and stage["name"] not in stage_reads:
                    windows = [(w["startMs"], w["durationMs"]) for w in stage["windows"] or []]
                    seek = sum(open_seek_bytes(settings, args.url, (w[0] + probe.start_ms) / 1000) for w in windows)
                    stage_reads[stage["name"]] = {**stage["read"], "openSeekBytes": seek, "windows": windows}
            stages = [stage["name"] for stage in result["stages"]]
            cost = sum(stage_reads.get(stage, {}).get("bytes", 0) for stage in stages)
            # Zones read extra windows each time (not cached): count what this run read.
            cost += sum(stage["read"].get("bytes", 0) for stage in result["stages"] if stage["name"] == "zones")
            run = {"variant": name, "degradation": description, "mode": mode, "stages": stages,
                   "readBytes": cost, "summary": summary(result), "warnings": result["warnings"],
                   "error": measured, "seconds": round(elapsed, 1),
                   "indexRead": result.get("indexRead"), "fullRead": result.get("fullRead"),
                   "autoFull": result.get("autoFull"), "interim": temporary,
                   "timeline": result.get("timeline"),
                   "readMethods": {stage["name"]: stage["read"].get("method") for stage in result["stages"]}}
            report["runs"].append(run)
            print(f"{name:7s} {mode:8s} median {measured['medianAbsMs']} ms, max {measured['maxAbsMs']} ms,"
                  f" <=300 ms {measured['within300']:.0%} | {'>'.join(stages)} {cost / MIB:.0f} MiB"
                  f" | {run['summary']}{' | ' + ' '.join(result['warnings']) if result['warnings'] else ''}")

    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    write_markdown(report, out / "report.md")
    print(f"report: {out / 'report.md'}")
    return 0


def write_markdown(report: dict, path: Path) -> None:
    file = report["file"]
    lines = [f"# {report['name']}", "",
             f"Fichier : {format_size(file['sizeBytes'])} Mio, {file['durationMs'] / 60000:.1f} min, "
             f"vérité terrain : {report['truthCues']} répliques ({report['truthLang']}).", ""]
    if "truthExtraction" in report:
        t = report["truthExtraction"]
        lines += [f"Extraction de la vérité terrain : {t['bytes'] / MIB:.1f} Mio lus en {t['seconds']} s.", ""]
    lines += ["## Volume lu par étape", "",
              "Coût de chaque étape la première fois qu'elle lit la vidéo (ensuite, la référence est en cache).", "",
              "| Étape | Probe (Mio) | Ouverture + seek (Mio) | Lecture (Mio) | Total (Mio) |",
              "|---|---|---|---|---|"]
    for stage, read in report["stageReads"].items():
        extract = sum(read["extractBytes"])
        lines.append(f"| {stage} | {read['probeBytes'] / MIB:.2f} | {read['openSeekBytes'] / MIB:.1f} | "
                     f"{(extract - read['openSeekBytes']) / MIB:.1f} | {read['bytes'] / MIB:.1f} |")
    lines += ["", "## Erreur résiduelle par rapport à la vérité terrain", "",
              "| Variante | Mode | Étapes | Lu (Mio) | Médiane (ms) | P90 (ms) | Max (ms) | <= 300 ms | Toast |",
              "|---|---|---|---|---|---|---|---|---|"]
    for run in report["runs"]:
        e = run["error"]
        toast = run["summary"] + ("".join(f" ({w})" for w in run["warnings"]))
        lines.append(f"| {run['variant']} ({run['degradation']}) | {run['mode']} | {' > '.join(run['stages'])} | "
                     f"{run['readBytes'] / MIB:.0f} | {e['medianAbsMs']} | "
                     f"{e['p90AbsMs']} | {e['maxAbsMs']} | {e['within300']:.0%} | {toast} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
