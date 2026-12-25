"""The launcher end to end on Windows, with a fake shell (tests/fake_shell.py):

- the shell gets the WebView2 flag only, no NO_CORS, and finds the UI and the
  service up in the launcher process;
- when the shell exits, the launcher stops: no port left open, no process left
  (a grandchild of the shell included);
- when the launcher is killed, the Job Object ends the shell and its children;
- when the shell exits to install its update, the installer runs to its end,
  the shell it opens is replaced by ours, and the services stay up meanwhile;
- a port already taken stops the launcher before anything starts.

Ports are free ones picked at random, so the real service (11488) and UI (80)
can keep running. The same checks on 80 and 11488 are in launcher/README.md.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent.parent
FAKE_SHELL = Path(__file__).resolve().parent / "fake_shell.py"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class LauncherEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        from autosync import winsys

        self.winsys = winsys
        try:
            addresses = {info[4][0] for info in socket.getaddrinfo("local.strem.io", 80)}
        except OSError:
            addresses = set()
        if addresses != {"127.0.0.1"}:
            self.skipTest("local.strem.io does not resolve to 127.0.0.1 here")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.report = self.home / "report.json"
        self.port, self.ui_port = free_port(), free_port()
        ui = self.home / "webui" / "test"
        ui.mkdir(parents=True)
        (ui / "index.html").write_text("<html>test</html>", encoding="utf-8")
        (self.home / "webui" / "current.txt").write_text("test\n", encoding="utf-8")

    def configure(self, mode: str) -> None:
        config = {
            "port": self.port,
            "ui_port": self.ui_port,
            "shell": [sys.executable, str(FAKE_SHELL), str(self.report), mode, str(self.ui_port), str(self.port)],
            "shell_process": "fake-shell-not-a-process.exe",
            "check_running_shell": False,
            "check_autostart": False,
            "check_global_environment": False,
        }
        (self.home / "config.json").write_text(json.dumps(config), encoding="utf-8")

    def start(self) -> subprocess.Popen:
        env = {**os.environ, "NO_CORS": "1", "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--remote-debugging-port=9222"}
        return subprocess.Popen([sys.executable, "-m", "autosync.launcher", "--home", str(self.home), "--no-update",
                                 "--quiet"], cwd=str(SERVICE_DIR), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def wait_report(self, process: subprocess.Popen, timeout_s: float = 60) -> dict:
        deadline = time.monotonic() + timeout_s
        while not self.report.exists():
            if process.poll() is not None or time.monotonic() > deadline:
                self.fail(f"no report from the fake shell; log:\n{self.log()}")
            time.sleep(0.1)
        return json.loads(self.report.read_text(encoding="utf-8"))

    def log(self) -> str:
        path = self.home / "logs" / "service.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def assert_ports_closed(self) -> None:
        still = self.winsys.wait_ports_closed("127.0.0.1", [self.port, self.ui_port], 10)
        self.assertEqual(still, [], f"ports still open; log:\n{self.log()}")

    def test_shell_exit_stops_everything(self) -> None:
        self.configure("exit")
        process = self.start()
        report = self.wait_report(process)
        self.assertEqual(process.wait(60), 0, self.log())
        self.assertEqual(report["webview2"], "--unsafely-treat-insecure-origin-as-secure=http://local.strem.io")
        self.assertFalse(report["noCors"])
        self.assertEqual(report["args"], ["--webui-url=http://local.strem.io/"])
        self.assertEqual(report["ui"], 200)
        self.assertEqual(report["uiOtherHost"], 403)
        self.assertEqual(report["health"], 200)
        self.assert_ports_closed()
        self.assertTrue(self.winsys.wait_exit(report["grandchild"], 10), "grandchild of the shell still running")
        self.assertIn("launcher stopped", self.log())
        # Startup timings in the log, and nothing optional before the shell.
        log = self.log()
        for step in ("startup python:", "startup check local.strem.io and ports:", "startup /health:",
                     "startup total to the shell:", "startup shell asked for the UI:"):
            self.assertIn(step, log)
        self.assertLess(log.index("startup total to the shell"), log.index("startup checks after the shell"))

    def test_killed_launcher_ends_the_shell_and_its_children(self) -> None:
        self.configure("wait")
        process = self.start()
        report = self.wait_report(process)
        pid = int((self.home / "data" / "service.lock").read_bytes()[:32].decode().strip())
        # The launcher alone (no /T): the job must end the rest.
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        self.assertTrue(self.winsys.wait_exit(report["pid"], 10), "shell still running")
        self.assertTrue(self.winsys.wait_exit(report["grandchild"], 10), "grandchild of the shell still running")
        process.wait(30)
        self.assert_ports_closed()

    def test_shell_update_runs_to_its_end_then_our_shell_starts_again(self) -> None:
        self.configure("update")
        process = self.start()
        self.assertEqual(process.wait(90), 0, self.log())
        log = self.log()
        self.assertTrue((self.home / "installed.txt").exists(), f"installer killed before its end; log:\n{log}")
        self.assertIn("Stremio is installing its update", log)
        self.assertIn("closing the shell opened by the installer", log)
        self.assertEqual(log.count("starting the shell:"), 2)
        # Written by the second run of the shell: same UI address and flag, services still up.
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertTrue(report["afterUpdate"])
        self.assertEqual(report["args"], ["--webui-url=http://local.strem.io/"])
        self.assertEqual(report["webview2"], "--unsafely-treat-insecure-origin-as-secure=http://local.strem.io")
        self.assertEqual((report["ui"], report["health"]), (200, 200))
        self.assertEqual(self.winsys.processes_named("fake-shell-not-a-process.exe"), [])
        self.assert_ports_closed()

    def test_taken_port_stops_before_anything_starts(self) -> None:
        self.configure("exit")
        with socket.socket() as blocker:
            blocker.bind(("127.0.0.1", self.ui_port))
            blocker.listen()
            process = self.start()
            self.assertEqual(process.wait(60), 1)
        self.assertFalse(self.report.exists())
        self.assertIn(f"port {self.ui_port}", self.log())
        self.assertIn(f"PID {os.getpid()}", self.log())


if __name__ == "__main__":
    unittest.main()
