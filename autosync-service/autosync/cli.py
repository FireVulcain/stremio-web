"""Command line: synchronize a subtitle file against a local video or a URL.

python -m autosync.cli VIDEO SUBTITLE [-o OUT.srt] [--mode samples|window|full]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import tempfile
from pathlib import Path

from .config import load_settings
from .logs import setup_logging
from .pipeline import SyncError, SyncRequest, VideoSource, run_sync, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autosync", description="Synchronise un sous-titre avec ffmpeg + alass.")
    parser.add_argument("video", help="fichier vidéo local ou URL http(s)")
    parser.add_argument("subtitle", type=Path, help="sous-titre à corriger (srt, ass, vtt)")
    parser.add_argument("-o", "--output", type=Path, help="fichier SRT corrigé (défaut : <sous-titre>.sync.srt)")
    parser.add_argument("--mode", choices=["auto", "samples", "window", "full"], default=None)
    parser.add_argument("--sample-minutes", type=float)
    parser.add_argument("--sample-positions", help="ex. 0.05,0.48,0.85")
    parser.add_argument("--window-minutes", type=float)
    parser.add_argument("--exclude-ref-lang", help="langues à ne jamais prendre comme référence, ex. fre (tests)")
    parser.add_argument("--audio-track", type=int, help="rang de la piste audio jouée (0 = première), pour le repli audio")
    parser.add_argument("--audio-only", action="store_true", help="ignore les pistes de sous-titres texte (tests)")
    parser.add_argument("--no-cache", action="store_true", help="ignore le cache de référence")
    parser.add_argument("--json", action="store_true", help="affiche le rapport complet en JSON")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    settings = load_settings()
    setup_logging(settings, logging.DEBUG if args.verbose else logging.INFO)
    missing = settings.check_binaries()
    if missing:
        print(f"Binaires introuvables : {', '.join(missing)}", file=sys.stderr)
        return 2

    is_url = args.video.startswith(("http://", "https://"))
    if is_url:
        key = hashlib.sha256(args.video.split("?")[0].encode()).hexdigest()
        video = VideoSource(url=args.video, key=f"url:{key}")
    else:
        path = Path(args.video).resolve()
        if not path.is_file():
            print(f"Vidéo introuvable : {path}", file=sys.stderr)
            return 2
        stat = path.stat()
        video = VideoSource(url=str(path), key=f"file:{path}:{stat.st_size}:{int(stat.st_mtime)}", allow_file=True)

    request = SyncRequest(
        video=video,
        subtitle=args.subtitle.read_bytes(),
        subtitle_name=args.subtitle.name,
        mode=args.mode or settings.default_mode,
        sample_minutes=args.sample_minutes,
        sample_positions=[float(p) for p in args.sample_positions.split(",")] if args.sample_positions else None,
        window_minutes=args.window_minutes,
        exclude_reference_languages=args.exclude_ref_lang.split(",") if args.exclude_ref_lang else None,
        audio={"ordinal": args.audio_track} if args.audio_track is not None else None,
        reference_kind="audio" if args.audio_only else None,
    )
    output = args.output or args.subtitle.with_suffix(".sync.srt")
    reference_cache = settings.data_path / "references"
    with tempfile.TemporaryDirectory(prefix="autosync-") as workdir:
        if args.no_cache:
            reference_cache = Path(workdir) / "references"
        try:
            report, srt = run_sync(settings, request, Path(workdir), reference_cache,
                                   progress=lambda step, stage=None, eta_s=None: logging.getLogger("autosync").info("étape : %s%s", step, f" (reste environ {eta_s:.0f} s)" if eta_s else ""))
        except SyncError as error:
            print(f"Échec : {error}", file=sys.stderr)
            return 1
    output.write_text(srt, encoding="utf-8", newline="\n")
    print(summary(report))
    print(f"Écrit : {output}")
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
