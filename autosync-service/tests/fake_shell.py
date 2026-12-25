"""Stands in for stremio-shell-ng.exe in tests/test_launcher_e2e.py.

Usage: fake_shell.py <report.json> <exit|wait|update> <ui_port> <service_port> --webui-url=...
Writes what it received (environment, UI and service answers, the PID of a
grandchild it starts), then exits or waits to be killed.

update: the first run starts a fake installer and exits at once, as the real
shell does. The installer (copies of cmd.exe, for the process names) takes a
few seconds, writes installed.txt, opens a "shell" and ends. The second run
reports and exits.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

report_path, mode, ui_port, service_port = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])


def status(url: str, headers: dict) -> int:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0


home = os.path.dirname(report_path)
installer = os.path.join(home, "StremioSetup-test.exe")
after_update = os.path.exists(installer)
if mode == "update" and not after_update:
    opened = os.path.join(home, "fake-shell-not-a-process.exe")
    for copy in (installer, opened):
        shutil.copyfile(os.environ["COMSPEC"], copy)
    script = os.path.join(home, "install.cmd")
    with open(script, "w", encoding="ascii") as handle:
        handle.write("@ping -n 4 127.0.0.1 >nul\n@echo done> installed.txt\n"
                     "@start \"\" /b .\\fake-shell-not-a-process.exe /c ping -n 600 127.0.0.1\n")
    subprocess.Popen([installer, "/c", ".\\install.cmd"], cwd=home, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
    sys.exit(0)

grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
report = {
    "pid": os.getpid(),
    "grandchild": grandchild.pid,
    "afterUpdate": after_update,
    "args": sys.argv[5:],
    "webview2": os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"),
    "noCors": "NO_CORS" in os.environ,
    "ui": status(f"http://127.0.0.1:{ui_port}/", {"Host": "local.strem.io" if ui_port == 80 else f"local.strem.io:{ui_port}"}),
    "uiOtherHost": status(f"http://127.0.0.1:{ui_port}/", {"Host": "evil.example"}),
    "health": status(f"http://127.0.0.1:{service_port}/health", {"Origin": "http://local.strem.io"}),
}
temp = report_path + ".tmp"
with open(temp, "w", encoding="utf-8") as handle:
    json.dump(report, handle)
os.replace(temp, report_path)
if mode == "wait":
    time.sleep(600)
