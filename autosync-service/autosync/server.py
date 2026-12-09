"""HTTP API for the Stremio web UI.

Security model:
- listens on 127.0.0.1 only;
- every request must carry an Origin from the allow list (preflight or not),
  and a Host header naming the loopback address (blocks DNS rebinding);
- the video URL must be http(s) and point at the streaming server or at the
  host of the stream the player knows;
- ffmpeg/ffprobe run with a network-only protocol whitelist, without a shell;
- request bodies, downloaded subtitles and the number of jobs are capped.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import best, thumbs, uilog
from .instancelock import acquire_instance_lock
from .config import API_VERSION, HOST, VERSION, Settings, load_settings
from .logs import setup_logging
from .pipeline import MODES, SyncError, SyncRequest, VideoSource, run_sync, summary
from .progressive import Position

log = logging.getLogger("autosync.server")

JOB_HISTORY = 100
KEY_PATTERN = re.compile(r"^[0-9a-f]{32}$")


class BadRequest(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Job:
    id: str
    result_key: str
    lock_key: str = ""  # key used to deduplicate identical running jobs
    status: str = "queued"  # queued, running, done, error
    step: str = "En attente"
    stage: str | None = None  # current analysis: scene, ahead, behind, samples-2, samples-4, window, full
    error: str | None = None
    report: dict | None = None
    created: float = field(default_factory=time.time)
    eta_until: float | None = None  # estimated end of the current analysis
    # Latest result to apply while the job goes on (pipeline.Interim), numbered.
    interim: dict | None = None
    interim_key: str | None = None
    interim_seq: int = 0
    interim_reason: str | None = None
    position: Position | None = None

    def to_dict(self, base_url: str) -> dict:
        data = {"jobId": self.id, "status": self.status, "step": self.step, "stage": self.stage}
        if self.status == "running" and self.eta_until is not None:
            data["etaS"] = max(0, round(self.eta_until - time.time()))
        if self.interim is not None and self.status == "running":
            data["interim"] = {
                "seq": self.interim_seq,
                "reason": self.interim_reason,
                "summary": summary(self.interim),
                "srtUrl": f"{base_url}/result/{self.interim_key}.srt",
                "report": self.interim,
            }
        if self.error:
            data["error"] = self.error
        if self.report is not None:
            data["result"] = {
                "summary": summary(self.report),
                "srtUrl": f"{base_url}/result/{self.result_key}.srt" if self.result_key else None,
                "report": self.report,
            }
        return data


def _host_port(url: str) -> tuple[str, int] | None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.hostname.lower(), port


def _is_loopback(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme not in ("http", "https"):
            raise BadRequest("Redirection refusée pour le sous-titre.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(title="Stremio autosync", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)
    allowed_origins = set(settings.allowed_origins)
    allowed_hosts = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}"}
    base_url = f"http://127.0.0.1:{settings.port}"
    results_dir = settings.data_path / "results"
    references_dir = settings.data_path / "references"
    results_dir.mkdir(parents=True, exist_ok=True)
    jobs: dict[str, Job] = {}
    active_by_key: dict[str, str] = {}
    semaphore = asyncio.Semaphore(settings.max_concurrent_jobs)
    opener = urllib.request.build_opener(_SafeRedirects)
    ui_rate = uilog.RateLimit()

    # ---- CORS, Origin and Host enforcement ---------------------------------

    def cors_headers(origin: str) -> dict:
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        origin = request.headers.get("origin", "").rstrip("/")
        host = request.headers.get("host", "").lower()
        if host not in allowed_hosts:
            log.warning("refused: host %r", host)
            return JSONResponse({"error": "Host refusé"}, status_code=403)
        if origin not in allowed_origins:
            log.warning("refused: origin %r on %s %s", origin, request.method, request.url.path)
            return JSONResponse({"error": "Origin refusée"}, status_code=403)
        if request.method == "OPTIONS":
            headers = cors_headers(origin)
            headers.update({
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type",
                "Access-Control-Max-Age": "600",
            })
            if request.headers.get("access-control-request-private-network", "").lower() == "true":
                headers["Access-Control-Allow-Private-Network"] = "true"
            return Response(status_code=204, headers=headers)
        response = await call_next(request)
        response.headers.update(cors_headers(origin))
        return response

    @app.exception_handler(BadRequest)
    async def bad_request(_request: Request, error: BadRequest):
        return JSONResponse({"error": str(error)}, status_code=error.status)

    # ---- validation ---------------------------------------------------------

    def validate_video(video: dict) -> VideoSource:
        url = video.get("url")
        if not isinstance(url, str) or len(url) > 8192:
            raise BadRequest("URL vidéo manquante.")
        target = _host_port(url)
        if target is None:
            raise BadRequest("URL vidéo refusée : http(s) uniquement.")
        allowed = {hp for hp in (_host_port(s) for s in settings.streaming_servers) if hp}
        server_url = video.get("streamingServerUrl")
        if isinstance(server_url, str):
            server = _host_port(server_url)
            if server and _is_loopback(server[0]):
                allowed.add(server)
        stream_url = video.get("streamUrl")
        if isinstance(stream_url, str):
            origin_host = _host_port(stream_url)
            if origin_host:
                allowed.add(origin_host)
        if target not in allowed:
            log.warning("refused video host %s (allowed %s)", target, sorted(allowed))
            raise BadRequest("URL vidéo refusée : hôte non autorisé.", 403)
        key = video.get("key")
        if not isinstance(key, str) or not key or len(key) > 1024:
            key = url.split("?")[0]
        return VideoSource(url=url, key="api:" + hashlib.sha256(key.encode()).hexdigest())

    def download_subtitle(url: str) -> bytes:
        if _host_port(url) is None:
            raise BadRequest("URL de sous-titre refusée : http(s) uniquement.")
        request = urllib.request.Request(url, headers={"User-Agent": "stremio-autosync", "Accept-Encoding": "gzip"})
        limit = settings.max_subtitle_bytes
        try:
            with opener.open(request, timeout=settings.timeout_download_s) as response:
                data = response.read(limit + 1)
                encoding = response.headers.get("Content-Encoding", "")
        except BadRequest:
            raise
        except Exception as error:  # noqa: BLE001 - reported to the user
            raise SyncError(f"Téléchargement du sous-titre impossible ({error}).") from error
        if len(data) > limit:
            raise SyncError("Sous-titre trop volumineux.")
        if encoding == "gzip" or data[:2] == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as unzipped:
                data = unzipped.read(limit + 1)
            if len(data) > limit:
                raise SyncError("Sous-titre trop volumineux.")
        return data

    def parse_options(payload: dict) -> dict:
        options = payload.get("options") or {}
        result: dict = {}
        if "sampleMinutes" in options:
            value = float(options["sampleMinutes"])
            if not 1 <= value <= 15:
                raise BadRequest("sampleMinutes hors limites (1 à 15).")
            result["sample_minutes"] = value
        if "samplePositions" in options:
            positions = [float(p) for p in options["samplePositions"]]
            if not 1 <= len(positions) <= 6 or any(not 0 <= p <= 1 for p in positions):
                raise BadRequest("samplePositions invalides.")
            result["sample_positions"] = positions
        if "windowMinutes" in options:
            value = float(options["windowMinutes"])
            if not 1 <= value <= 60:
                raise BadRequest("windowMinutes hors limites (1 à 60).")
            result["window_minutes"] = value
        return result

    def parse_audio(payload: dict) -> dict | None:
        """Audio track the player plays, for the audio fallback."""
        audio = payload.get("audio")
        if audio is None:
            return None
        if not isinstance(audio, dict):
            raise BadRequest("audio invalide.")
        result: dict = {}
        ordinal = audio.get("ordinal")
        if ordinal is not None:
            if not isinstance(ordinal, int) or isinstance(ordinal, bool) or not 0 <= ordinal < 64:
                raise BadRequest("audio.ordinal invalide.")
            result["ordinal"] = ordinal
        for key, limit in (("lang", 16), ("label", 200)):
            value = audio.get(key)
            if isinstance(value, str) and value:
                result[key] = value[:limit]
        return result or None

    def parse_position(value) -> tuple[int, bool] | None:
        """Player position {"ms": ..., "playing": ...}: where the auto mode starts."""
        if value is None:
            return None
        if not isinstance(value, dict):
            raise BadRequest("position invalide.")
        ms = value.get("ms")
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not 0 <= ms <= 48 * 3600 * 1000:
            raise BadRequest("position.ms invalide.")
        return int(ms), value.get("playing") is not False

    async def read_json(request: Request, limit: int | None = None) -> dict:
        limit = limit or settings.max_subtitle_bytes * 4 // 3 + 64 * 1024
        length = request.headers.get("content-length")
        if length and int(length) > limit:
            raise BadRequest("Requête trop volumineuse.", 413)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > limit:
                raise BadRequest("Requête trop volumineuse.", 413)
        try:
            payload = json.loads(body)
        except ValueError as error:
            raise BadRequest("JSON invalide.") from error
        if not isinstance(payload, dict):
            raise BadRequest("JSON invalide.")
        return payload

    # ---- Meilleur FR downloads ----------------------------------------------

    subtitles_dir = settings.data_path / "subtitles"
    download_lock = threading.Lock()
    last_download = [0.0]

    def prune_subtitles() -> None:
        """Candidate downloads are kept per video for best_cache_days."""
        if not subtitles_dir.is_dir():
            return
        limit = time.time() - settings.best_cache_days * 86400
        for folder in subtitles_dir.iterdir():
            try:
                if folder.is_dir() and folder.stat().st_mtime < limit:
                    shutil.rmtree(folder, ignore_errors=True)
            except OSError:
                pass

    def candidate_downloader(video: VideoSource) -> "callable":
        """download(url) for one search: cache per video, one download at a time,
        best_download_interval_s apart, best_max_download_bytes in all."""
        folder = subtitles_dir / hashlib.sha256(video.key.encode()).hexdigest()[:24]
        spent = [0]

        def download(url: str) -> bytes:
            path = folder / f"{hashlib.sha256(url.encode()).hexdigest()[:32]}.sub"
            if path.is_file():
                os.utime(folder, None)
                return path.read_bytes()
            if spent[0] >= settings.best_max_download_bytes:
                raise SyncError("Limite de téléchargement de sous-titres atteinte pour cette recherche.")
            with download_lock:
                wait = last_download[0] + settings.best_download_interval_s - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                try:
                    data = download_subtitle(url)
                finally:
                    last_download[0] = time.monotonic()
            spent[0] += len(data)
            folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return data

        return download

    def parse_candidates(value) -> list[best.Candidate]:
        if not isinstance(value, list) or not value:
            raise BadRequest("candidates manquant.")
        candidates = []
        for index, item in enumerate(value[:settings.best_max_candidates_cap]):
            if not isinstance(item, dict):
                raise BadRequest("candidat invalide.")
            url = item.get("url")
            if not isinstance(url, str) or len(url) > 4096 or _host_port(url) is None:
                raise BadRequest("URL de sous-titre refusée : http(s) uniquement.")
            text = {key: str(item.get(key) or "")[:200] for key in ("label", "origin", "lang")}
            candidates.append(best.Candidate(index=index, url=url, **text))
        return candidates

    # ---- jobs ---------------------------------------------------------------

    def prune_jobs() -> None:
        if len(jobs) <= JOB_HISTORY:
            return
        finished = sorted((j for j in jobs.values() if j.status in ("done", "error")), key=lambda j: j.created)
        for job in finished[: len(jobs) - JOB_HISTORY]:
            jobs.pop(job.id, None)

    async def execute(job: Job, request: SyncRequest, subtitle_url: str | None) -> None:
        job_log = logging.getLogger(f"autosync.job.{job.id[:8]}")
        interim_files: list[str] = []
        try:
            async with semaphore:
                job.status = "running"
                job_log.info("start: mode %s", request.mode)

                def progress(step: str, stage: str | None = None, eta_s: float | None = None) -> None:
                    job.step = step
                    if stage and stage != job.stage:
                        job.stage = stage
                        job.eta_until = None
                    if eta_s is not None:
                        job.eta_until = time.time() + eta_s
                    job_log.info("step: %s%s", step, f" (about {eta_s:.0f} s left)" if eta_s is not None else "")

                def interim(report: dict, srt: str, reason: str) -> None:
                    # Not a cache entry (no .json): only the final result is cached.
                    # The UI reads each one at once; the previous file goes.
                    seq = job.interim_seq + 1
                    key = hashlib.sha256(f"{job.id}:interim:{seq}".encode()).hexdigest()[:32]
                    (results_dir / f"{key}.srt").write_text(srt, encoding="utf-8", newline="\n")
                    previous = job.interim_key
                    job.interim_key, job.interim, job.interim_reason, job.interim_seq = key, report, reason, seq
                    if previous:
                        interim_files.append(previous)
                    job_log.info("interim %d (%s): %s", seq, reason, summary(report))

                if subtitle_url:
                    progress("Téléchargement du sous-titre")
                    request.subtitle = await asyncio.to_thread(download_subtitle, subtitle_url)
                    cached = load_cached(request.result_key())
                    if cached:
                        finish(job, cached, request.result_key())
                        return
                workdir = Path(tempfile.mkdtemp(prefix="autosync-"))
                try:
                    report, srt = await asyncio.to_thread(
                        run_sync, settings, request, workdir, references_dir, progress, interim)
                finally:
                    shutil.rmtree(workdir, ignore_errors=True)
                    if job.interim_key:
                        interim_files.append(job.interim_key)
                    for key in interim_files:
                        (results_dir / f"{key}.srt").unlink(missing_ok=True)
                key = request.result_key()
                (results_dir / f"{key}.srt").write_text(srt, encoding="utf-8", newline="\n")
                (results_dir / f"{key}.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
                finish(job, report, key)
        except (SyncError, BadRequest) as error:
            job.status, job.error, job.step = "error", str(error), "Échec"
            job_log.warning("failed: %s", error)
        except Exception as error:  # noqa: BLE001
            job.status, job.error, job.step = "error", f"Erreur interne : {error}", "Échec"
            job_log.exception("crashed")
        finally:
            active_by_key.pop(job.lock_key, None)

    def finish(job: Job, report: dict, key: str) -> None:
        job.result_key = key
        job.report = report
        job.status, job.step = "done", "Terminé"
        log.info("job %s done: %s", job.id[:8], summary(report))

    def load_cached(key: str) -> dict | None:
        srt, meta = results_dir / f"{key}.srt", results_dir / f"{key}.json"
        if srt.is_file() and meta.is_file():
            report = json.loads(meta.read_text(encoding="utf-8"))
            report["cached"] = True
            return report
        return None

    # ---- routes -------------------------------------------------------------

    @app.get("/health")
    async def health():
        return {
            "ok": not settings.check_binaries(),
            "version": VERSION,
            "apiVersion": API_VERSION,
            "missing": settings.check_binaries(),
            "defaultMode": settings.default_mode,
            "running": sum(1 for j in jobs.values() if j.status == "running"),
        }

    @app.post("/sync")
    async def sync(request: Request):
        payload = await read_json(request)
        mode = payload.get("mode") or settings.default_mode
        if mode not in MODES:
            raise BadRequest("Mode inconnu.")
        video = validate_video(payload.get("video") or {})
        subtitle = payload.get("subtitle") or {}
        body, body64, sub_url = subtitle.get("body"), subtitle.get("bodyBase64"), subtitle.get("url")
        if isinstance(body64, str) and body64:
            # Raw bytes of a dropped file: the charset is detected server side.
            if len(body64) > settings.max_subtitle_bytes * 4 // 3 + 4:
                raise BadRequest("Sous-titre trop volumineux.", 413)
            try:
                data = base64.b64decode(body64, validate=True)
            except ValueError as error:
                raise BadRequest("bodyBase64 invalide.") from error
            sub_url = None
        elif isinstance(body, str) and body:
            data = body.encode("utf-8")
            if len(data) > settings.max_subtitle_bytes:
                raise BadRequest("Sous-titre trop volumineux.", 413)
            sub_url = None
        elif isinstance(sub_url, str) and sub_url:
            if _host_port(sub_url) is None:
                raise BadRequest("URL de sous-titre refusée : http(s) uniquement.")
            data = b""
        else:
            raise BadRequest("Sous-titre manquant (url ou body).")

        sync_request = SyncRequest(video=video, subtitle=data, subtitle_name=str(subtitle.get("name") or "subtitle")[:200],
                                   mode=mode, audio=parse_audio(payload), **parse_options(payload))
        position = parse_position(payload.get("position"))
        if position is not None:
            sync_request.position = Position(*position)
        sync_request.resolved(settings)
        # Before the download, key on the URL; the real key is set once the bytes are known.
        first_key = sync_request.result_key() if data else hashlib.sha256(
            (sync_request.reference_key() + sub_url).encode()).hexdigest()[:32]

        if data:
            cached = load_cached(first_key)
            if cached:
                job = Job(id=uuid.uuid4().hex, result_key=first_key)
                finish(job, cached, first_key)
                jobs[job.id] = job
                return job.to_dict(base_url)
        if first_key in active_by_key and active_by_key[first_key] in jobs:
            running = jobs[active_by_key[first_key]]
            if position is not None and running.position is not None:
                running.position.update(*position)
            return running.to_dict(base_url)
        waiting = sum(1 for j in jobs.values() if j.status in ("queued", "running"))
        if waiting >= settings.max_queued_jobs:
            raise BadRequest("Trop de synchronisations en cours, réessaie plus tard.", 429)

        job = Job(id=uuid.uuid4().hex, result_key=first_key, lock_key=first_key, position=sync_request.position)
        jobs[job.id] = job
        active_by_key[first_key] = job.id
        prune_jobs()
        log.info("job %s queued: mode %s, video %s", job.id[:8], mode, urlsplit(video.url).hostname)
        asyncio.get_running_loop().create_task(execute(job, sync_request, sub_url))
        return job.to_dict(base_url)

    async def execute_best(job: Job, video: VideoSource, candidates: list[best.Candidate],
                           position: Position | None, audio: dict | None, trigger: str) -> None:
        job_log = logging.getLogger(f"autosync.job.{job.id[:8]}")
        try:
            async with semaphore:
                job.status = "running"
                job_log.info("best: %s, %d candidate(s)", trigger, len(candidates))

                def progress(step: str, stage: str | None = None, eta_s: float | None = None) -> None:
                    job.step = step
                    job_log.info("step: %s", step)

                await asyncio.to_thread(prune_subtitles)
                workdir = Path(tempfile.mkdtemp(prefix="autosync-best-"))
                try:
                    report, srt = await asyncio.to_thread(
                        best.run_best, settings, video, candidates, workdir, references_dir,
                        candidate_downloader(video), progress, position, audio, trigger)
                except best.Skipped as skipped:
                    report, srt = {"kind": "best", "trigger": trigger, "skipped": str(skipped),
                                   "summary": f"Meilleur FR automatique non lancé ({skipped})"}, None
                finally:
                    shutil.rmtree(workdir, ignore_errors=True)
                key = hashlib.sha256(f"{job.id}:best".encode()).hexdigest()[:32]
                if srt is not None:
                    (results_dir / f"{key}.srt").write_text(srt, encoding="utf-8", newline="\n")
                job.result_key = key if srt is not None else ""
                job.report = report
                job.status, job.step = "done", "Terminé"
                log.info("job %s done: %s", job.id[:8], report["summary"])
        except (SyncError, BadRequest) as error:
            job.status, job.error, job.step = "error", str(error), "Échec"
            job_log.warning("failed: %s", error)
        except Exception as error:  # noqa: BLE001
            job.status, job.error, job.step = "error", f"Erreur interne : {error}", "Échec"
            job_log.exception("crashed")
        finally:
            active_by_key.pop(job.lock_key, None)

    @app.post("/best")
    async def best_fr(request: Request):
        """Meilleur FR: sync the French candidates of the addons, keep the best."""
        payload = await read_json(request, 256 * 1024)
        video = validate_video(payload.get("video") or {})
        candidates = parse_candidates(payload.get("candidates"))
        wanted = payload.get("max")
        limit = settings.best_max_candidates
        if isinstance(wanted, int) and not isinstance(wanted, bool) and wanted > 0:
            limit = min(wanted, settings.best_max_candidates_cap)
        trigger = payload.get("trigger") if payload.get("trigger") in ("auto", "switch") else "click"
        position = parse_position(payload.get("position"))
        lock_key = "best:" + video.key
        if lock_key in active_by_key and active_by_key[lock_key] in jobs:
            return jobs[active_by_key[lock_key]].to_dict(base_url)
        waiting = sum(1 for j in jobs.values() if j.status in ("queued", "running"))
        if waiting >= settings.max_queued_jobs:
            raise BadRequest("Trop de synchronisations en cours, réessaie plus tard.", 429)
        job = Job(id=uuid.uuid4().hex, result_key="", lock_key=lock_key,
                  position=Position(*position) if position is not None else None)
        jobs[job.id] = job
        active_by_key[lock_key] = job.id
        prune_jobs()
        log.info("job %s queued: best FR (%s), %d candidate(s), video %s", job.id[:8], trigger,
                 len(candidates[:limit]), urlsplit(video.url).hostname)
        asyncio.get_running_loop().create_task(
            execute_best(job, video, candidates[:limit], job.position, parse_audio(payload), trigger))
        return job.to_dict(base_url)

    @app.get("/jobs/{job_id}")
    async def job_status(job_id: str):
        job = jobs.get(job_id)
        if job is None:
            raise BadRequest("Job inconnu.", 404)
        return job.to_dict(base_url)

    @app.post("/jobs/{job_id}/position")
    async def job_position(job_id: str, request: Request):
        """The player moved (seek, or simply playback): the next windows follow it."""
        job = jobs.get(job_id)
        if job is None:
            raise BadRequest("Job inconnu.", 404)
        payload = await read_json(request)
        position = parse_position(payload)
        if position is None:
            raise BadRequest("position manquante.")
        if job.position is not None and job.status in ("queued", "running"):
            if job.position.update(*position):
                log.info("job %s: seek to %d ms", job.id[:8], position[0])
        return {"ok": True}

    @app.post("/ui-log")
    async def ui_log(request: Request):
        """Sync events of the UI, written to the service log (see uilog.py)."""
        payload = await read_json(request, uilog.MAX_BODY_BYTES)
        return {"ok": True, "written": uilog.write_events(payload, ui_rate)}

    # ---- seek-bar thumbnails (thumbs.py) -------------------------------------

    thumb_service = thumbs.Thumbs(settings, references_dir, settings.data_path / "thumbs")
    THUMB_BODY = 16 * 1024

    def thumb_target(payload: dict) -> tuple[VideoSource, int] | dict:
        video = payload.get("video")
        if not isinstance(video, dict):
            raise BadRequest("Vidéo manquante.")
        source = validate_video(video)
        if thumbs.is_torrent(source.url) and payload.get("allowTorrent") is not True:
            return {"status": "disabled", "reason": "torrent"}
        budget = payload.get("budget")
        if not isinstance(budget, int) or isinstance(budget, bool) or budget <= 0:
            budget = settings.thumbs_budget_default
        return source, min(budget, settings.thumbs_budget_cap)

    def jobs_running() -> bool:
        return any(j.status == "running" for j in jobs.values())

    @app.post("/thumbs/prepare")
    async def thumbs_prepare(request: Request):
        """Index of the video ahead of the first hover (disk cache, else read now)."""
        target = thumb_target(await read_json(request, THUMB_BODY))
        if isinstance(target, dict):
            return target
        if jobs_running():
            return {"status": "busy", "reason": "synchro en cours"}
        source, budget = target
        return await asyncio.to_thread(thumb_service.prepare, source.key, source.url, budget)

    @app.post("/thumbs/frame")
    async def thumbs_frame(request: Request):
        """The thumbnail of a position: disk cache, else one key frame read and decoded."""
        payload = await read_json(request, THUMB_BODY)
        target = thumb_target(payload)
        if isinstance(target, dict):
            return target
        source, budget = target
        position = payload.get("positionMs")
        grid = payload.get("gridMs")
        token = payload.get("token")
        if not isinstance(position, (int, float)) or isinstance(position, bool) or not 0 <= position < 1e9:
            raise BadRequest("Position invalide.")
        if not isinstance(grid, int) or isinstance(grid, bool) or not 1000 <= grid <= 600_000:
            grid = 20_000
        if not isinstance(token, str) or not 0 < len(token) <= 64:
            raise BadRequest("Jeton invalide.")
        if jobs_running():
            # The sync has the connection: only what is already on disk.
            result = await asyncio.to_thread(thumb_service.cached, source.key, source.url, int(position), grid)
            return (result or thumbs.Result("busy", reason="synchro en cours")).to_dict()
        result = await asyncio.to_thread(thumb_service.frame, source.key, source.url, int(position), grid,
                                         budget, token)
        return result.to_dict()

    @app.post("/thumbs/cancel")
    async def thumbs_cancel(request: Request):
        payload = await read_json(request, THUMB_BODY)
        token = payload.get("token")
        thumb_service.cancel(token if isinstance(token, str) else None)
        return {"ok": True}

    @app.get("/result/{name}")
    async def result(name: str):
        key = name.removesuffix(".srt")
        if not KEY_PATTERN.match(key):
            raise BadRequest("Résultat inconnu.", 404)
        path = results_dir / f"{key}.srt"
        if not path.is_file():
            raise BadRequest("Résultat inconnu.", 404)
        return FileResponse(path, media_type="application/x-subrip; charset=utf-8")

    return app


# Exit code when another instance already runs (it holds data/service.lock).
ALREADY_RUNNING = 3
_instance_lock = None


def server_configs(settings: Settings, ui_root: str = "") -> list:
    """uvicorn configs of this process: the service, and the web UI when ui_root is set."""
    import uvicorn

    log.info("listening on http://%s:%d, origins %s", HOST, settings.port, settings.allowed_origins)
    configs = [uvicorn.Config(create_app(settings), host=HOST, port=settings.port, log_level="warning",
                              access_log=False, log_config=None)]
    if ui_root:
        # Same process, second listener: the web UI for the desktop shell.
        from .uiserver import create_ui_app
        ui_app = create_ui_app(ui_root, settings.ui_host, settings.ui_port)
        configs.append(uvicorn.Config(ui_app, host=HOST, port=settings.ui_port, log_level="warning",
                                      access_log=False, log_config=None))
        log.info("web UI on http://%s:%d for Host %s, from %s", HOST, settings.ui_port, settings.ui_host, ui_root)
    return configs


def main() -> None:
    import uvicorn

    global _instance_lock
    settings = load_settings()
    setup_logging(settings)
    _instance_lock, holder = acquire_instance_lock(settings.data_path / "service.lock")
    if _instance_lock is None:
        log.error("another instance is already running (pid %s, %s): not started", holder,
                  settings.data_path / "service.lock")
        raise SystemExit(ALREADY_RUNNING)
    missing = settings.check_binaries()
    if missing:
        log.error("missing binaries: %s", ", ".join(missing))
    configs = server_configs(settings, settings.ui_root)

    async def serve() -> None:
        servers = [uvicorn.Server(config) for config in configs]
        # A listener that cannot bind (port taken) ends the whole process.
        await asyncio.gather(*(server.serve() for server in servers))

    try:
        asyncio.run(serve())
    except SystemExit:
        log.error("a listener could not start (port %d or %d taken?): service stopped", settings.port,
                  settings.ui_port)
        raise


if __name__ == "__main__":
    main()
