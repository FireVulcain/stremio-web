"""Web UI update from the fork's "latest" release (launcher).

The release holds webui.zip, version.json (version, sha256 of the zip,
serviceApiVersion) and attestation.sigstore.json, the provenance bundle made by
.github/workflows/autosync-release.yml. A new version is installed only when:

1. its SHA-256 matches version.json;
2. `gh attestation verify` accepts webui.zip and version.json with the bundle,
   for this repository and this workflow (no GitHub account needed);
3. the archive holds no absolute path, no `..`, no link, and an index.html.

It goes to webui/<version>/, then webui/current.txt names it. The two latest
versions are kept. Any failure keeps the installed version: a network error is
only logged, a verification failure is also notified (see launcher.py).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable

log = logging.getLogger("autosync.launcher")

REPO = "FireVulcain/stremio-web"
SIGNER_WORKFLOW = f"{REPO}/.github/workflows/autosync-release.yml"
RELEASE_URL = f"https://github.com/{REPO}/releases/download/latest/"
KEEP_VERSIONS = 2
VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,79}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
MAX_SIZES = {"version.json": 64 * 1024, "attestation.sigstore.json": 1024 * 1024, "webui.zip": 200 * 1024 * 1024}
MAX_UNZIPPED_BYTES = 500 * 1024 * 1024
MAX_ENTRIES = 20000
TIMEOUT_S = 20


class NetworkError(Exception):
    """Offline, or the release could not be read: logged only."""


class VerificationError(Exception):
    """Fingerprint, attestation or archive refused: logged and notified."""


@dataclass
class UpdateResult:
    status: str  # up-to-date, updated, network-error, verification-failed
    version: str | None
    detail: str = ""
    # Duration of each step in ms (version.json, download, sha256, attestation, install).
    timings: dict[str, int] = field(default_factory=dict)


def http_fetch(url: str, dest: Path, max_bytes: int, timeout_s: float = TIMEOUT_S) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "stremio-autosync-launcher"})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response, dest.open("wb") as out:
            total = 0
            while True:
                chunk = response.read(1 << 16)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise VerificationError(f"{dest.name} : plus de {max_bytes} octets")
                out.write(chunk)
    except urllib.error.HTTPError as error:
        if error.code == 404 and dest.name != "version.json":
            raise VerificationError(f"{dest.name} absent de la release") from error
        raise NetworkError(f"{dest.name} : HTTP {error.code}") from error
    except (urllib.error.URLError, OSError) as error:
        raise NetworkError(f"{dest.name} : {getattr(error, 'reason', error)}") from error


def read_version(path: Path) -> dict:
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise VerificationError(f"version.json illisible : {error}") from error
    if not isinstance(info, dict) or not isinstance(info.get("version"), str) or not VERSION.match(info["version"]):
        raise VerificationError("version.json : version absente ou invalide")
    if not isinstance(info.get("sha256"), str) or not SHA256.match(info["sha256"]):
        raise VerificationError("version.json : sha256 absent ou invalide")
    return info


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def attested_identity(output: bytes) -> dict:
    """Who signed, from `gh attestation verify --format json`: workflow, commit, run."""
    try:
        certificate = json.loads(output.decode("utf-8"))[0]["verificationResult"]["signature"]["certificate"]
    except (ValueError, LookupError, TypeError, UnicodeDecodeError):
        return {}
    return {
        "workflow": certificate.get("buildSignerURI"),
        "commit": certificate.get("sourceRepositoryDigest"),
        "ref": certificate.get("sourceRepositoryRef"),
        "trigger": certificate.get("buildTrigger"),
        "run": certificate.get("runInvocationURI"),
    }


def gh_verify(gh: str | None, file: Path, bundle: Path) -> dict:
    """Checks the attestation of file; returns the attested identity (attested_identity)."""
    if not gh:
        raise VerificationError("gh (GitHub CLI) introuvable : attestation impossible à vérifier")
    args = [gh, "attestation", "verify", str(file), "--bundle", str(bundle), "--repo", REPO,
            "--signer-workflow", SIGNER_WORKFLOW, "--format", "json"]
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=120,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise VerificationError(f"gh attestation verify : {error}") from error
    if result.returncode != 0:
        tail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-2:]
        raise VerificationError(f"attestation refusée pour {file.name} : {' | '.join(tail)}")
    return attested_identity(result.stdout)


def describe_identity(identity: dict) -> str:
    return (f"workflow {identity.get('workflow') or '?'}, commit {identity.get('commit') or '?'}, "
            f"trigger {identity.get('trigger') or '?'}, run {identity.get('run') or '?'}")


def safe_extract(archive: Path, dest: Path) -> None:
    """Extracts the zip into dest (which must not exist), refusing unsafe entries."""
    dest.mkdir(parents=True)
    root = dest.resolve()
    try:
        with zipfile.ZipFile(archive) as zf:
            entries = zf.infolist()
            if len(entries) > MAX_ENTRIES:
                raise VerificationError(f"archive : plus de {MAX_ENTRIES} fichiers")
            if sum(entry.file_size for entry in entries) > MAX_UNZIPPED_BYTES:
                raise VerificationError("archive : trop volumineuse une fois extraite")
            for entry in entries:
                name = entry.filename.replace("\\", "/")
                parts = PurePosixPath(name).parts
                if (name.startswith("/") or ":" in name or ".." in parts or not parts
                        or stat.S_ISLNK(entry.external_attr >> 16)):
                    raise VerificationError(f"archive : chemin refusé {entry.filename!r}")
                target = (root / Path(*parts)).resolve()
                if root not in target.parents and target != root:
                    raise VerificationError(f"archive : chemin refusé {entry.filename!r}")
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(entry) as source, target.open("wb") as out:
                    shutil.copyfileobj(source, out)
    except zipfile.BadZipFile as error:
        raise VerificationError(f"archive invalide : {error}") from error
    if not (dest / "index.html").is_file():
        raise VerificationError("archive : pas d'index.html")


def current_version(webui: Path) -> str | None:
    try:
        version = (webui / "current.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if VERSION.match(version) and (webui / version / "index.html").is_file():
        return version
    return None


def current_root(webui: Path) -> Path | None:
    version = current_version(webui)
    return webui / version if version else None


def set_current(webui: Path, version: str) -> None:
    temp = webui / f"current.{uuid.uuid4().hex}.tmp"
    temp.write_text(version + "\n", encoding="utf-8")
    os.replace(temp, webui / "current.txt")


def prune(webui: Path, keep: int = KEEP_VERSIONS, protect: str | None = None) -> None:
    """Keeps the current version and the most recent others (keep in all), and
    never removes `protect` (the version being served)."""
    current = current_version(webui)
    others = sorted((path for path in webui.iterdir()
                     if path.is_dir() and VERSION.match(path.name) and path.name not in (current, protect)),
                    key=lambda path: path.stat().st_mtime, reverse=True)
    for path in others[keep - 1 if current else keep:]:
        shutil.rmtree(path, ignore_errors=True)
    for leftover in webui.glob(".tmp-*"):
        shutil.rmtree(leftover, ignore_errors=True)


def update(webui: Path, gh: str | None,
           fetch: Callable[[str, Path, int], None] = http_fetch,
           verify: Callable[[str | None, Path, Path], dict | None] = gh_verify,
           base_url: str = RELEASE_URL, protect: str | None = None) -> UpdateResult:
    """Installs the release's version if it is new and verified. protect: the
    version being served right now (background update), never removed."""
    webui.mkdir(parents=True, exist_ok=True)
    installed = current_version(webui)
    work = webui / f".tmp-{uuid.uuid4().hex}"
    work.mkdir()
    timings: dict[str, int] = {}
    clock = [time.monotonic()]

    def lap(name: str) -> None:
        now = time.monotonic()
        timings[name] = round((now - clock[0]) * 1000)
        clock[0] = now

    def result(status: str, version: str | None, detail: str = "") -> UpdateResult:
        return UpdateResult(status, version, detail, timings)

    try:
        fetch(base_url + "version.json", work / "version.json", MAX_SIZES["version.json"])
        info = read_version(work / "version.json")
        lap("version.json")
        version = info["version"]
        if version == installed:
            return result("up-to-date", installed)
        for name in ("webui.zip", "attestation.sigstore.json"):
            fetch(base_url + name, work / name, MAX_SIZES[name])
        lap("download")
        log.info("web UI %s found in the release (commit %s, built %s)", version, info.get("commit", "?"),
                 info.get("builtAt", "?"))
        digest = sha256_file(work / "webui.zip")
        lap("sha256")
        if digest != info["sha256"]:
            log.error("web UI %s: SHA-256 KO: webui.zip is %s, version.json says %s", version, digest, info["sha256"])
            raise VerificationError(f"empreinte SHA-256 de webui.zip inattendue ({digest}, attendue {info['sha256']})")
        log.info("web UI %s: SHA-256 OK (%s)", version, digest)
        attested = {}
        for name in ("webui.zip", "version.json"):
            try:
                attested[name] = verify(gh, work / name, work / "attestation.sigstore.json") or {}
                lap(f"attestation {name}")
            except VerificationError as error:
                log.error("web UI %s: attestation KO for %s: %s", version, name, error)
                raise
            log.info("web UI %s: attestation OK for %s: %s", version, name, describe_identity(attested[name]))
        extracted = work / "ui"
        safe_extract(work / "webui.zip", extracted)
        shutil.copyfile(work / "version.json", extracted / "version.json")
        record = {"sha256": digest, "attestation": attested["webui.zip"],
                  "verifiedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        (extracted / "verified.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        target = webui / version
        if target.exists():
            if version == protect:
                raise VerificationError(f"la version {version} est servie mais n'est pas la version courante")
            shutil.rmtree(target)
        os.replace(extracted, target)
        set_current(webui, version)
        prune(webui, protect=protect)
        lap("install")
        return result("updated", version, f"remplace {installed or 'aucune'}")
    except NetworkError as error:
        return result("network-error", installed, str(error))
    except VerificationError as error:
        return result("verification-failed", installed, str(error))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def loaded_description(root: Path) -> str:
    """The UI about to be served: version, commit, and how it was verified at install."""
    try:
        info = json.loads((root / "version.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    text = f"web UI loaded: {root.name}, commit {info.get('commit', '?')}, built {info.get('builtAt', '?')}"
    try:
        record = json.loads((root / "verified.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return text + "; no verification record (installed by an older launcher)"
    return (text + f"; verified at install {record.get('verifiedAt', '?')}: SHA-256 OK ({record.get('sha256', '?')}), "
            f"attestation OK ({describe_identity(record.get('attestation') or {})})")


def ui_api_version(root: Path) -> int | None:
    """API version of the service the UI needs, from its version.json (newer releases)."""
    try:
        value = json.loads((root / "version.json").read_text(encoding="utf-8")).get("serviceApiVersion")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, int) else None
