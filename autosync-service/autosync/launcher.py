"""Launcher of Stremio with subtitle sync, for Windows (see launcher/README.md).

One Python process does everything, started on demand by the Start menu
shortcut (pythonw, no console):

1. joins a Job Object (KILL_ON_JOB_CLOSE): the shell, its streaming server,
   ffmpeg and alass all end with this process, even when it is killed;
2. single instance: the lock of the service (data/service.lock);
3. a Stremio shell already open: proposes to close it (Yes/No);
4. local.strem.io must resolve to 127.0.0.1 only;
5. ports 80 and 11488 must be free, or a message names the process holding them;
6. the installed, verified web UI (the update runs first only when none is);
7. in this same process: the service on 127.0.0.1:11488 and the web UI on
   127.0.0.1:80 (Host local.strem.io); the web framework is imported in a
   thread from the start, while steps 1 to 6 run;
8. /health answers, then the official shell on http://local.strem.io/, with
   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS for that process only, no NO_CORS;
9. with the shell open: compatibility, binaries, environment and autostart
   checks, then the web UI update in the background (applied at the next start);
10. waits for the real end of the shell (not its window: it can stay in the
    notification area); when the shell closed to install its own update, waits
    for that installer and starts the updated shell again;
11. stops the listeners and exits.

Each startup step logs its duration (`startup <step>: <n> ms`).

Install folder (--home, %LOCALAPPDATA%\\StremioAutosync by default): config.json,
data\\, logs\\ (rotating), webui\\, bin\\alass-cli.exe.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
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
# The shell's own update ("Install now"): it downloads StremioSetup-v<version>_x64.exe,
# starts it and exits. Inno Setup goes on in a child, StremioSetup-v<version>_x64.tmp.
INSTALLER_PREFIX = "stremiosetup"
UI_URL = "http://local.strem.io/"
SHELL_BROWSER_ARGS = "--unsafely-treat-insecure-origin-as-secure=http://local.strem.io"
EXIT_OK, EXIT_ERROR, EXIT_CANCELLED, EXIT_ALREADY_RUNNING = 0, 1, 2, 3


class StartupClock:
    """Duration of each startup step, in the log: `startup <step>: <n> ms`."""

    def __init__(self, before_ms: float = 0.0) -> None:
        # before_ms: time spent before main() (Python start, imports).
        self.origin = time.monotonic() - before_ms / 1000

    def since_origin_ms(self) -> int:
        return round((time.monotonic() - self.origin) * 1000)

    @contextlib.contextmanager
    def step(self, name: str):
        start = time.monotonic()
        try:
            yield
        finally:
            log.info("startup %s: %d ms", name, round((time.monotonic() - start) * 1000))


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
        import asyncio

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
                 update_ui: bool = True, clock: StartupClock | None = None) -> None:
        self.clock = clock or StartupClock()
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

    def update_web_ui(self, serving: str | None = None) -> None:
        """serving: the version the UI server uses (background update after the
        shell started). A new version then applies at the next start."""
        from . import uiupdate
        gh = self.options.get("gh") or _which("gh")
        started = time.monotonic()
        result = uiupdate.update(self.webui, gh, protect=serving)
        log.info("web UI update%s: %d ms", " (background)" if serving else "",
                 round((time.monotonic() - started) * 1000))
        if result.timings:
            log.info("web UI update steps: %s", ", ".join(f"{name} {ms} ms" for name, ms in result.timings.items()))
        if result.status == "up-to-date":
            log.info("web UI %s is up to date", result.version)
        elif result.status == "updated":
            log.info("web UI updated to %s (%s)", result.version, result.detail)
            if serving:
                log.info("web UI %s applies at the next start (%s served until then)", result.version, serving)
                self.notify("Stremio Autosync", f"Nouvelle version prête ({result.version}). "
                            "Elle s'appliquera au prochain lancement.")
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

    def wait_health(self, timeout_s: float = 10.0) -> bool:
        """GET /health as the UI does (Origin of the UI): True once it answers 200."""
        import urllib.request

        origin = f"http://{self.settings.ui_host}"
        request = urllib.request.Request(f"http://{HOST}:{self.settings.port}/health", headers={"Origin": origin})
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                with urllib.request.urlopen(request, timeout=2) as response:
                    if response.status == 200:
                        return True
            except OSError as error:
                last = error
            if time.monotonic() > deadline:
                log.error("/health did not answer: %s", last)
                return False
            time.sleep(0.02)

    def shell_command(self) -> list[str] | None:
        shell = self.options.get("shell") or str(default_shell())
        command = shell if isinstance(shell, list) else [shell]
        if not Path(command[0]).is_file():
            self.tell(f"Coquille Stremio introuvable : {command[0]}\n\nInstalle Stremio (stremio.com) ou indique "
                      f"son chemin dans {self.home / 'config.json'} (clé « shell »).")
            return None
        return [*command, f"--webui-url={UI_URL}"]

    def watch_first_page(self, shell_at: float) -> None:
        """Logs when the shell asks for the UI page (its WebView2 is up)."""
        from . import uiserver

        def first_page() -> None:
            log.info("startup shell asked for the UI: %d ms after the shell started, %d ms since the shortcut",
                     round((time.monotonic() - shell_at) * 1000), self.clock.since_origin_ms())

        uiserver.first_page_hook = first_page

    def start_shell(self, command: list[str]) -> subprocess.Popen:
        log.info("starting the shell: %s", " ".join(command))
        return subprocess.Popen(command, env=shell_environment(dict(os.environ)),
                                cwd=str(Path(command[0]).parent), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def job_processes(self, matches) -> list:
        """The processes of the job whose lowercase name matches."""
        from . import winsys
        members = set(self.job.process_ids())
        return [process for process in winsys.processes()
                if process.pid in members and matches(process.name.lower())]

    def wait_shell(self, shell: subprocess.Popen) -> bool:
        """Waits for the end of the shell. True when it closed to install its
        own update, now finished: the shell has to be started again."""
        from . import winsys
        code = shell.wait()
        log.info("shell pid %d exited with code %s", shell.pid, code)
        if self.job is None:
            return False
        name = self.options.get("shell_process", SHELL_NAME).lower()
        while True:
            # The installer is in the job: stopping now would kill it halfway.
            if self.wait_installer():
                # It opens Stremio by itself, on the official UI: ours replaces it.
                for process in self.job_processes(lambda other: other == name):
                    log.info("closing the shell opened by the installer: pid %d", process.pid)
                    winsys.kill_tree(process.pid)
                return True
            # The shell may hand over to another process of its own (restart):
            # follow it while one is left in the job.
            left = self.job_processes(lambda other: other == name)
            if not left:
                return False
            log.info("shell goes on as pid %d", left[0].pid)
            winsys.wait_exit(left[0].pid)

    def wait_installer(self) -> bool:
        """Waits for the installer started by the shell. False when there is none."""
        from . import winsys
        started = time.monotonic()
        seen = False
        while running := self.job_processes(lambda other: other.startswith(INSTALLER_PREFIX)):
            if not seen:
                log.info("Stremio is installing its update, waiting for it: %s",
                         ", ".join(f"{process.name} (pid {process.pid})" for process in running))
                seen = True
            winsys.wait_exit(running[0].pid)
        if seen:
            log.info("Stremio update finished after %d s", round(time.monotonic() - started))
        return seen

    def after_shell(self, ui_root: Path) -> threading.Thread | None:
        """What the shell does not need to start: compatibility, binaries,
        environment and autostart checks, then the web UI update in the
        background (applied at the next start)."""
        with self.clock.step("checks after the shell"):
            self.check_api(ui_root)
            missing = self.settings.check_binaries()
            if missing:
                log.error("missing binaries: %s", ", ".join(missing))
            if self.options.get("check_global_environment", True):
                self.check_global_environment()
            if self.options.get("check_autostart", True):
                self.check_autostart()
        if not self.update_ui:
            return None
        thread = threading.Thread(target=self._background_update, args=(ui_root.name,), name="ui-update",
                                  daemon=True)
        thread.start()
        return thread

    def _background_update(self, serving: str) -> None:
        try:
            self.update_web_ui(serving=serving)
        except Exception:
            log.exception("web UI update crashed; keeping %s", serving)

    def run(self, update_only: bool = False) -> int:
        from . import winsys
        from .instancelock import acquire_instance_lock

        log.info("launcher, service %s (API %d), home %s", VERSION, API_VERSION, self.home)
        step = self.clock.step
        with step("job object"):
            self.join_job()
        with step("instance lock"):
            lock, holder = acquire_instance_lock(self.settings.data_path / "service.lock")
        if lock is None:
            self.tell(f"Stremio Autosync est déjà lancé (PID {holder}).", warning=True)
            return EXIT_ALREADY_RUNNING
        if update_only:
            self.update_web_ui()
            return EXIT_OK if uiupdate_root(self.webui) else EXIT_ERROR

        # Only what the shell needs before it starts: no other shell running,
        # local.strem.io and the ports, an installed UI, the listeners and
        # /health. The rest runs after the shell started (after_shell).
        if self.options.get("check_running_shell", True):
            with step("check running shell"):
                if not self.close_running_shell():
                    return EXIT_CANCELLED
        with step("check local.strem.io and ports"):
            if not self.check_resolution() or not self.check_ports():
                return EXIT_ERROR
        ui_root = uiupdate_root(self.webui)
        if ui_root is None and self.update_ui:
            # First start: nothing to serve yet, the update has to run first.
            log.info("no web UI installed: installing it before the shell")
            with step("web UI first install"):
                self.update_web_ui()
            ui_root = uiupdate_root(self.webui)
        if ui_root is None:
            self.tell("Aucune interface installée et la mise à jour a échoué. Vérifie la connexion, puis "
                      f"relance. Détails : {Path(self.settings.log_dir) / 'service.log'}")
            return EXIT_ERROR
        command = self.shell_command()
        if command is None:
            return EXIT_ERROR

        with step("imports of the service (started at launch)"):
            servers = Servers(self.settings, ui_root)
        with step("service and UI listening"):
            started = servers.start()
        if not started:
            log.error("listeners did not start: %r", servers.error)
            self.tell("Le service ou le serveur d'interface n'a pas démarré (ports "
                      f"{self.settings.port} et {self.settings.ui_port}). Détails : "
                      f"{Path(self.settings.log_dir) / 'service.log'}")
            return EXIT_ERROR
        update = None
        try:
            with step("/health"):
                self.wait_health()
            with step("shell process created"):
                shell = self.start_shell(command)
            shell_at = time.monotonic()
            log.info("startup total to the shell: %d ms since the shortcut", self.clock.since_origin_ms())
            self.watch_first_page(shell_at)
            update = self.after_shell(ui_root)
            while self.wait_shell(shell):
                command = self.shell_command()  # tells the user when the update left no shell
                if command is None:
                    return EXIT_ERROR
                shell = self.start_shell(command)
        finally:
            servers.stop()
            if update is not None and update.is_alive():
                log.info("waiting for the web UI update to finish (60 s at most)")
                update.join(60)
                if update.is_alive():
                    log.warning("web UI update still running at exit: it starts again next time")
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


def _preload() -> None:
    try:
        importlib.import_module("autosync.server")
    except Exception:  # the same import fails again, with its error, in Servers
        pass


def startup_origin() -> tuple[StartupClock, str]:
    """Clock started at the shortcut: the venv's pythonw starts the base
    interpreter as a child, so the parent process was created first."""
    try:
        from . import winsys
        own = winsys.process_age_ms()
        me = os.getpid()
        parent = next((process.parent for process in winsys.processes() if process.pid == me), None)
        parent_age = winsys.process_age_ms(parent) if parent else None
    except (ImportError, OSError):
        return StartupClock(), "process age unknown"
    if own is None:
        return StartupClock(), "process age unknown"
    # A parent older than a few seconds is not the venv launcher (a console, the tests).
    if parent_age is not None and own <= parent_age < own + 5000:
        return StartupClock(parent_age), f"{own:.0f} ms in this process (imports), {parent_age:.0f} ms since the venv launcher"
    return StartupClock(own), f"{own:.0f} ms in this process (imports), no venv launcher"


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
    clock, before = startup_origin()
    # The web framework takes most of the startup: import it while the checks run.
    threading.Thread(target=_preload, name="preload", daemon=True).start()
    home = args.home.resolve()
    home.mkdir(parents=True, exist_ok=True)
    settings = launcher_settings(home)
    setup_logging(settings)
    log.info("startup python: %s", before)
    launcher = Launcher(home, settings, read_options(home), interactive=not args.quiet,
                        update_ui=not args.no_update, clock=clock)
    try:
        return launcher.run(update_only=args.update_ui)
    except Exception:
        log.exception("launcher crashed")
        launcher.tell(f"Erreur inattendue. Détails : {Path(settings.log_dir) / 'service.log'}")
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
