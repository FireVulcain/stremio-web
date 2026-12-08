"""Launcher of Stremio with subtitle sync, for Windows (see launcher/README.md).

One Python process does everything, started on demand by the Start menu
shortcut (pythonw, no console):

1. joins a Job Object (KILL_ON_JOB_CLOSE): the shell, its streaming server,
   ffmpeg and alass all end with this process, even when it is killed;
2. single instance: the lock of the service (data/service.lock);
3. a Stremio shell already open: proposes to close it (Yes/No);
4. the official Stremio started with Windows: proposes to disable it;
5. local.strem.io must resolve to 127.0.0.1 only;
6. ports 80 and 11488 must be free, or a message names the process holding them;
7. web UI update from the release (uiupdate.py), never fatal;
8. in this same process: the service on 127.0.0.1:11488 and the web UI on
   127.0.0.1:80 (Host local.strem.io);
9. the official shell on http://local.strem.io/, with
   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS for that process only, no NO_CORS;
10. waits for the real end of the shell (not its window: it can stay in the
    notification area), then stops the listeners and exits.

Install folder (--home, %LOCALAPPDATA%\\StremioAutosync by default): config.json,
data\\, logs\\ (rotating), webui\\, bin\\alass-cli.exe.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import API_VERSION, HOST, VERSION, Settings, load_settings
from .logs import setup_logging

log = logging.getLogger("autosync.launcher")

APP = "Stremio Autosync"
SHELL_NAME = "stremio-shell-ng.exe"
UI_URL = "http://local.strem.io/"
SHELL_BROWSER_ARGS = "--unsafely-treat-insecure-origin-as-secure=http://local.strem.io"
EXIT_OK, EXIT_ERROR, EXIT_CANCELLED, EXIT_ALREADY_RUNNING = 0, 1, 2, 3


def default_home() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "StremioAutosync"


def default_shell() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Stremio" / SHELL_NAME


def shell_environment(base: dict[str, str]) -> dict[str, str]:
    """Environment of the shell: the WebView2 flag for http://local.strem.io and
    nothing else from WEBVIEW2_* (no inherited debug port), no NO_CORS."""
    env = {key: value for key, value in base.items()
           if key.upper() != "NO_CORS" and not key.upper().startswith("WEBVIEW2_")
           and key.upper() != "__PYVENV_LAUNCHER__"}
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = SHELL_BROWSER_ARGS
    return env


def resolution_ok(addresses: set[str]) -> bool:
    return addresses == {"127.0.0.1"}


def resolve(host: str) -> set[str]:
    try:
        return {info[4][0] for info in socket.getaddrinfo(host, 80, proto=socket.IPPROTO_TCP)}
    except OSError:
        return set()


def read_options(home: Path) -> dict:
    """Launcher keys of config.json (shell, gh, ...); the service keys go to Settings."""
    path = home / "config.json"
    if not path.is_file():
        return {}
    options = json.loads(path.read_text(encoding="utf-8-sig"))
    return options if isinstance(options, dict) else {}


def launcher_settings(home: Path) -> Settings:
    settings = load_settings(home / "config.json")
    settings.data_dir = str(home / "data")
    settings.log_dir = str(home / "logs")
    alass = home / "bin" / "alass-cli.exe"
    if alass.is_file() and not os.environ.get("AUTOSYNC_ALASS"):
        settings.alass = str(alass)
    return settings


class Servers:
    """The service and the web UI, served by a thread of this process."""

    def __init__(self, settings: Settings, ui_root: Path) -> None:
        import uvicorn

        from .server import server_configs

        self.servers = [uvicorn.Server(config) for config in server_configs(settings, str(ui_root))]
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, name="servers", daemon=True)

    def _run(self) -> None:
        async def serve() -> None:
            await asyncio.gather(*(server.serve() for server in self.servers))

        try:
            asyncio.run(serve())
        except BaseException as error:  # uvicorn exits with SystemExit when a port cannot be bound
            self.error = error

    def start(self, timeout_s: float = 30.0) -> bool:
        self.thread.start()
        deadline = time.monotonic() + timeout_s
        while not all(server.started for server in self.servers):
            if not self.thread.is_alive() or time.monotonic() > deadline:
                self.stop()
                return False
            time.sleep(0.05)
        return True

    def stop(self, timeout_s: float = 15.0) -> None:
        for server in self.servers:
            server.should_exit = True
        if self.thread.is_alive():
            self.thread.join(timeout_s)


class Launcher:
    def __init__(self, home: Path, settings: Settings, options: dict, interactive: bool = True,
                 update_ui: bool = True) -> None:
        self.home = home
        self.settings = settings
        self.options = options
        self.interactive = interactive
        self.update_ui = update_ui
        self.webui = home / "webui"
        self.state_path = home / "launcher-state.json"
        self.job = None

    # --- messages ---------------------------------------------------------

    def tell(self, text: str, warning: bool = False) -> None:
        (log.warning if warning else log.error)("message: %s", text.replace("\n", " "))
        if self.interactive:
            from . import winsys
            winsys.message(text, APP, winsys.MB_ICONWARNING if warning else winsys.MB_ICONERROR)

    def ask(self, text: str) -> bool:
        if not self.interactive:
            log.warning("question (answered no, not interactive): %s", text.replace("\n", " "))
            return False
        from . import winsys
        answer = winsys.ask(text, APP)
        log.info("question: %s -> %s", text.replace("\n", " "), "yes" if answer else "no")
        return answer

    def notify(self, title: str, text: str) -> None:
        if not self.interactive:
            return
        from . import winsys
        threading.Thread(target=winsys.notify, args=(title, text), name="notify", daemon=True).start()

    def load_state(self) -> dict:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_state(self, state: dict) -> None:
        self.state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")

    # --- steps ------------------------------------------------------------

    def join_job(self) -> None:
        from . import winsys
        try:
            self.job = winsys.Job()
            self.job.add_current_process()
            log.info("job object: KILL_ON_JOB_CLOSE")
        except OSError as error:
            self.job = None
            log.error("job object unavailable (%s): children may outlive the launcher", error)

    def check_global_environment(self) -> None:
        from . import winsys
        for name, value in winsys.global_environment(("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "NO_CORS")).items():
            log.warning("global variable %s=%r: it applies to every program, not only the shell", name, value)
            if "remote-debugging" in value.lower():
                self.tell(f"La variable d'environnement globale {name} ouvre un port de débogage pour toutes les "
                          "applications WebView2 :\n" + value + "\n\nSupprime-la (Paramètres > Système > "
                          "Informations système > Paramètres système avancés > Variables d'environnement). "
                          "Le launcher ne la transmet pas à Stremio.", warning=True)

    def close_running_shell(self) -> bool:
        from . import winsys
        name = self.options.get("shell_process", SHELL_NAME)
        running = winsys.processes_named(name)
        if not running:
            return True
        pids = ", ".join(str(process.pid) for process in running)
        log.info("shell already running: pid %s", pids)
        if not self.ask("Stremio est déjà ouvert, sans la synchro auto.\n\nLe fermer et le relancer avec la "
                        "synchro auto ?\n\nNon : rien n'est lancé."):
            return False
        for process in running:
            winsys.kill_tree(process.pid)
        still = winsys.processes_named(name)
        if still:
            self.tell("Stremio n'a pas pu être fermé (PID " + ", ".join(str(p.pid) for p in still) +
                      "). Ferme-le depuis la zone de notification, puis relance.")
            return False
        log.info("shell closed: pid %s", pids)
        return True

    def check_autostart(self) -> None:
        from . import winsys
        state = self.load_state()
        kept = set(state.get("autostartKept", []))
        for entry in winsys.stremio_autostart(exclude=("autosync",)):
            if entry.label in kept:
                log.info("official Stremio starts with Windows (%s), kept by the user", entry.label)
                continue
            log.warning("official Stremio starts with Windows: %s: %s", entry.label, entry.command)
            text = (f"Le Stremio officiel se lance au démarrage de Windows ({entry.label}).\n\n"
                    "Il ouvre Stremio sans la synchro auto, et le launcher devra alors le fermer.")
            if entry.scope == "user" and self.ask(text + "\n\nDésactiver ce démarrage automatique ?\n"
                                                  "(Réversible : Gestionnaire des tâches, onglet Applications "
                                                  "de démarrage.)"):
                winsys.disable_autostart(entry)
                log.info("autostart disabled: %s", entry.label)
                continue
            if entry.scope != "user":
                self.tell(text + "\n\nCette entrée est commune à tous les utilisateurs : désactive-la dans le "
                          "Gestionnaire des tâches, onglet Applications de démarrage.", warning=True)
            kept.add(entry.label)
            state["autostartKept"] = sorted(kept)
            self.save_state(state)

    def check_resolution(self) -> bool:
        addresses = resolve(self.settings.ui_host)
        if resolution_ok(addresses):
            return True
        found = ", ".join(sorted(addresses)) or "aucune adresse"
        self.tell(f"{self.settings.ui_host} doit pointer vers 127.0.0.1 seulement (trouvé : {found}).\n\n"
                  f"Ajoute la ligne « 127.0.0.1 {self.settings.ui_host} » au fichier "
                  r"C:\Windows\System32\drivers\etc\hosts (en administrateur), puis relance.")
        return False

    def check_ports(self) -> bool:
        from . import winsys
        taken = [(port, winsys.port_owner(port)) for port in (self.settings.ui_port, self.settings.port)
                 if not winsys.port_free(HOST, port)]
        if not taken:
            return True
        lines = "\n".join(f"- port {port} : {owner}" for port, owner in taken)
        self.tell(f"Ports déjà utilisés :\n{lines}\n\nFerme ce programme puis relance Stremio Autosync.")
        return False

    def update_web_ui(self) -> None:
        from . import uiupdate
        gh = self.options.get("gh") or _which("gh")
        result = uiupdate.update(self.webui, gh)
        if result.status == "up-to-date":
            log.info("web UI %s is up to date", result.version)
        elif result.status == "updated":
            log.info("web UI updated to %s (%s)", result.version, result.detail)
        elif result.status == "network-error":
            log.warning("web UI update skipped (network): %s; keeping %s", result.detail, result.version)
        else:
            log.error("web UI update refused: %s; keeping %s", result.detail, result.version)
            self.notify("Mise à jour de Stremio Autosync refusée",
                        f"{result.detail}. La version installée ({result.version or 'aucune'}) reste utilisée.")

    def check_api(self, ui_root: Path) -> None:
        from . import uiupdate
        log.info("%s", uiupdate.loaded_description(ui_root))
        needed = uiupdate.ui_api_version(ui_root)
        log.info("web UI %s needs service API %s; service API %d", ui_root.name,
                 needed if needed is not None else "?", API_VERSION)
        if needed is not None and needed != API_VERSION:
            log.error("web UI and service are incompatible (API %d needed, %d here): run update-service.ps1",
                      needed, API_VERSION)

    def shell_command(self) -> list[str] | None:
        shell = self.options.get("shell") or str(default_shell())
        command = shell if isinstance(shell, list) else [shell]
        if not Path(command[0]).is_file():
            self.tell(f"Coquille Stremio introuvable : {command[0]}\n\nInstalle Stremio (stremio.com) ou indique "
                      f"son chemin dans {self.home / 'config.json'} (clé « shell »).")
            return None
        return [*command, f"--webui-url={UI_URL}"]

    def wait_shell(self, shell: subprocess.Popen) -> None:
        from . import winsys
        code = shell.wait()
        log.info("shell pid %d exited with code %s", shell.pid, code)
        if self.job is None:
            return
        # The shell may hand over to another process of its own (restart): follow
        # it while one is left in the job.
        name = self.options.get("shell_process", SHELL_NAME).lower()
        while True:
            members = set(self.job.process_ids())
            left = [process for process in winsys.processes()
                    if process.pid in members and process.name.lower() == name]
            if not left:
                return
            log.info("shell goes on as pid %d", left[0].pid)
            winsys.wait_exit(left[0].pid)

    def run(self, update_only: bool = False) -> int:
        from . import winsys
        from .server import acquire_instance_lock

        log.info("launcher, service %s (API %d), home %s", VERSION, API_VERSION, self.home)
        self.join_job()
        lock, holder = acquire_instance_lock(self.settings.data_path / "service.lock")
        if lock is None:
            self.tell(f"Stremio Autosync est déjà lancé (PID {holder}).", warning=True)
            return EXIT_ALREADY_RUNNING
        if update_only:
            self.update_web_ui()
            return EXIT_OK if uiupdate_root(self.webui) else EXIT_ERROR

        if self.options.get("check_global_environment", True):
            self.check_global_environment()
        if self.options.get("check_running_shell", True) and not self.close_running_shell():
            return EXIT_CANCELLED
        if self.options.get("check_autostart", True):
            self.check_autostart()
        if not self.check_resolution() or not self.check_ports():
            return EXIT_ERROR
        missing = self.settings.check_binaries()
        if missing:
            log.error("missing binaries: %s", ", ".join(missing))
        if self.update_ui:
            self.update_web_ui()
        ui_root = uiupdate_root(self.webui)
        if ui_root is None:
            self.tell("Aucune interface installée et la mise à jour a échoué. Vérifie la connexion, puis "
                      f"relance. Détails : {Path(self.settings.log_dir) / 'service.log'}")
            return EXIT_ERROR
        self.check_api(ui_root)
        command = self.shell_command()
        if command is None:
            return EXIT_ERROR

        servers = Servers(self.settings, ui_root)
        if not servers.start():
            log.error("listeners did not start: %r", servers.error)
            self.tell("Le service ou le serveur d'interface n'a pas démarré (ports "
                      f"{self.settings.port} et {self.settings.ui_port}). Détails : "
                      f"{Path(self.settings.log_dir) / 'service.log'}")
            return EXIT_ERROR
        try:
            log.info("starting the shell: %s", " ".join(command))
            shell = subprocess.Popen(command, env=shell_environment(dict(os.environ)), cwd=str(Path(command[0]).parent),
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.wait_shell(shell)
        finally:
            servers.stop()
            still = winsys.wait_ports_closed(HOST, [self.settings.port, self.settings.ui_port], 5.0)
            if still:
                log.error("ports still open after stop: %s", still)
            if self.job is not None:
                others = [pid for pid in self.job.process_ids() if pid != os.getpid()]
                if others:
                    log.info("ending %d leftover process(es) of the job: %s", len(others), others)
            log.info("launcher stopped")
            lock.close()
        return EXIT_OK


def uiupdate_root(webui: Path) -> Path | None:
    from . import uiupdate
    return uiupdate.current_root(webui)


def _which(name: str) -> str | None:
    import shutil
    found = shutil.which(name)
    if found:
        return found
    for candidate in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GitHub CLI" / "gh.exe",
                      Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "GitHub CLI" / "gh.exe"):
        if name == "gh" and candidate.is_file():
            return str(candidate)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m autosync.launcher", description=__doc__.split("\n")[0])
    parser.add_argument("--home", type=Path, default=default_home(), help="install folder")
    parser.add_argument("--update-ui", action="store_true", help="only install or update the web UI, then exit")
    parser.add_argument("--no-update", action="store_true", help="skip the web UI update")
    parser.add_argument("--quiet", action="store_true", help="no message box nor notification (tests)")
    args = parser.parse_args(argv)
    if sys.stdout is None or sys.stderr is None:  # pythonw: no console
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if sys.platform != "win32":
        print("Le launcher est pour Windows seulement.", file=sys.stderr)
        return EXIT_ERROR
    home = args.home.resolve()
    home.mkdir(parents=True, exist_ok=True)
    settings = launcher_settings(home)
    setup_logging(settings)
    launcher = Launcher(home, settings, read_options(home), interactive=not args.quiet,
                        update_ui=not args.no_update)
    try:
        return launcher.run(update_only=args.update_ui)
    except Exception:
        log.exception("launcher crashed")
        launcher.tell(f"Erreur inattendue. Détails : {Path(settings.log_dir) / 'service.log'}")
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
