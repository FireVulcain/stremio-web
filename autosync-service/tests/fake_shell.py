"""Stands in for stremio-shell-ng.exe in tests/test_launcher_e2e.py.

Usage: fake_shell.py <report.json> <exit|wait> <ui_port> <service_port> --webui-url=...
Writes what it received (environment, UI and service answers, the PID of a
grandchild it starts), then exits or waits to be killed.
"""

import json
import os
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


grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
report = {
    "pid": os.getpid(),
    "grandchild": grandchild.pid,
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
