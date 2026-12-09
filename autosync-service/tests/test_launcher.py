"""Launcher pieces that run without starting anything: shell environment,
name resolution check, and the web UI update (fingerprint, attestation,
archive, versions), with a fake release."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from autosync import launcher, uiupdate


def make_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buffer.getvalue()


class ShellEnvironmentTests(unittest.TestCase):
    def test_only_our_webview2_flag_and_no_no_cors(self) -> None:
        env = launcher.shell_environment({
            "PATH": r"C:\Windows",
            "NO_CORS": "1",
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--remote-debugging-port=9222",
            "WebView2_User_Data_Folder": r"C:\x",
            "__PYVENV_LAUNCHER__": r"C:\venv\Scripts\pythonw.exe",
        })
        self.assertEqual(env["PATH"], r"C:\Windows")
        self.assertEqual(env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"],
                         "--unsafely-treat-insecure-origin-as-secure=http://local.strem.io")
        self.assertNotIn("NO_CORS", env)
        self.assertNotIn("WebView2_User_Data_Folder", env)
        self.assertNotIn("__PYVENV_LAUNCHER__", env)
        self.assertFalse(any("remote-debugging" in value for value in env.values()))

    def test_resolution_must_be_loopback_only(self) -> None:
        self.assertTrue(launcher.resolution_ok({"127.0.0.1"}))
        self.assertFalse(launcher.resolution_ok(set()))
        self.assertFalse(launcher.resolution_ok({"127.0.0.1", "::1"}))
        self.assertFalse(launcher.resolution_ok({"93.184.216.34"}))


class FakeRelease:
    def __init__(self, version: str = "5.0.0-autosync.20261208.7", index: bytes = b"<html>ui</html>") -> None:
        self.zip = make_zip({"index.html": index, "scripts/main.js": b"js"})
        self.info = {"version": version, "sha256": hashlib.sha256(self.zip).hexdigest(), "serviceApiVersion": 2}
        self.files = {"webui.zip": self.zip, "attestation.sigstore.json": b"{}"}
        self.verified: list[str] = []
        self.refuse: str | None = None

    def fetch(self, url: str, dest: Path, max_bytes: int) -> None:
        name = url.rsplit("/", 1)[1]
        if name == "version.json":
            dest.write_text(json.dumps(self.info), encoding="utf-8")
            return
        if name not in self.files:
            raise uiupdate.VerificationError(f"{name} absent de la release")
        dest.write_bytes(self.files[name])

    def verify(self, gh, file: Path, bundle: Path) -> None:
        if file.name == self.refuse:
            raise uiupdate.VerificationError(f"attestation refusée pour {file.name}")
        self.verified.append(file.name)
        return {"workflow": uiupdate.SIGNER_WORKFLOW + "@refs/heads/autosync", "commit": "c" * 40,
                "trigger": "workflow_dispatch", "run": "https://github.com/x/actions/runs/1/attempts/1"}


class UpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.webui = Path(self.temp.name) / "webui"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_update(self, release: FakeRelease) -> uiupdate.UpdateResult:
        return uiupdate.update(self.webui, "gh", fetch=release.fetch, verify=release.verify)

    def test_new_version_is_verified_installed_and_current(self) -> None:
        release = FakeRelease()
        with self.assertLogs("autosync.launcher", "INFO") as logs:
            result = self.run_update(release)
        self.assertEqual(result.status, "updated")
        lines = " | ".join(logs.output)
        self.assertIn(f"SHA-256 OK ({release.info['sha256']})", lines)
        self.assertIn("attestation OK for webui.zip: workflow FireVulcain/stremio-web/.github/workflows/"
                      "autosync-release.yml@refs/heads/autosync, commit " + "c" * 40, lines)
        self.assertIn("attestation OK for version.json", lines)
        self.assertEqual(release.verified, ["webui.zip", "version.json"])
        root = uiupdate.current_root(self.webui)
        self.assertEqual(root, self.webui / release.info["version"])
        self.assertEqual((root / "index.html").read_bytes(), b"<html>ui</html>")
        self.assertEqual(uiupdate.ui_api_version(root), 2)
        loaded = uiupdate.loaded_description(root)
        self.assertIn("SHA-256 OK", loaded)
        self.assertIn("commit " + "c" * 40, loaded)
        self.assertEqual(self.run_update(release).status, "up-to-date")
        self.assertEqual([path.name for path in self.webui.iterdir() if path.name.startswith(".tmp")], [])

    def test_wrong_fingerprint_keeps_the_installed_version(self) -> None:
        self.run_update(FakeRelease("1.0.0"))
        bad = FakeRelease("2.0.0")
        bad.info["sha256"] = "0" * 64
        with self.assertLogs("autosync.launcher", "INFO") as logs:
            result = self.run_update(bad)
        self.assertEqual(result.status, "verification-failed")
        self.assertIn("SHA-256", result.detail)
        self.assertTrue(any("SHA-256 KO" in line for line in logs.output))
        self.assertEqual(uiupdate.current_version(self.webui), "1.0.0")
        self.assertFalse((self.webui / "2.0.0").exists())

    def test_refused_or_missing_attestation_keeps_the_installed_version(self) -> None:
        self.run_update(FakeRelease("1.0.0"))
        refused = FakeRelease("2.0.0")
        refused.refuse = "webui.zip"
        with self.assertLogs("autosync.launcher", "INFO") as logs:
            self.assertEqual(self.run_update(refused).status, "verification-failed")
        self.assertTrue(any("attestation KO for webui.zip" in line for line in logs.output))
        missing = FakeRelease("3.0.0")
        del missing.files["attestation.sigstore.json"]
        self.assertEqual(self.run_update(missing).status, "verification-failed")
        self.assertEqual(uiupdate.current_version(self.webui), "1.0.0")

    def test_network_error_is_not_a_verification_failure(self) -> None:
        def offline(url, dest, max_bytes):
            raise uiupdate.NetworkError("version.json : getaddrinfo failed")

        result = uiupdate.update(self.webui, "gh", fetch=offline, verify=FakeRelease().verify)
        self.assertEqual(result.status, "network-error")
        self.assertIsNone(result.version)

    def test_bad_version_names_are_refused(self) -> None:
        for version in ("../evil", "a/b", "", "x" * 200, "C:"):
            release = FakeRelease(version)
            self.assertEqual(self.run_update(release).status, "verification-failed", version)

    def test_two_versions_are_kept(self) -> None:
        for number in range(1, 5):
            self.run_update(FakeRelease(f"{number}.0.0"))
        kept = sorted(path.name for path in self.webui.iterdir() if path.is_dir())
        self.assertEqual(kept, ["3.0.0", "4.0.0"])
        self.assertEqual(uiupdate.current_version(self.webui), "4.0.0")

    def test_background_update_never_removes_the_served_version(self) -> None:
        # Launcher started on 1.0.0; 2.0.0 and 3.0.0 arrive while it is served.
        self.run_update(FakeRelease("1.0.0"))
        for number in (2, 3):
            result = uiupdate.update(self.webui, "gh", fetch=FakeRelease(f"{number}.0.0").fetch,
                                     verify=FakeRelease().verify, protect="1.0.0")
            self.assertEqual(result.status, "updated")
            self.assertIn("sha256", result.timings)
            self.assertIn("attestation webui.zip", result.timings)
        kept = sorted(path.name for path in self.webui.iterdir() if path.is_dir())
        self.assertEqual(kept, ["1.0.0", "2.0.0", "3.0.0"])
        self.assertEqual(uiupdate.current_version(self.webui), "3.0.0")
        self.assertTrue((self.webui / "1.0.0" / "index.html").is_file())


class AttestationOutputTests(unittest.TestCase):
    def test_identity_from_gh_json(self) -> None:
        output = json.dumps([{"verificationResult": {"signature": {"certificate": {
            "buildSignerURI": "https://github.com/FireVulcain/stremio-web/.github/workflows/autosync-release.yml"
                              "@refs/heads/autosync",
            "sourceRepositoryDigest": "7effaf2e96f92d731484e38fef5dff6a83450243",
            "sourceRepositoryRef": "refs/heads/autosync",
            "buildTrigger": "workflow_dispatch",
            "runInvocationURI": "https://github.com/FireVulcain/stremio-web/actions/runs/48050476129/attempts/1",
        }}}}]).encode()
        identity = uiupdate.attested_identity(output)
        self.assertEqual(identity["commit"], "7effaf2e96f92d731484e38fef5dff6a83450243")
        self.assertTrue(identity["workflow"].endswith("autosync-release.yml@refs/heads/autosync"))
        self.assertEqual(uiupdate.attested_identity(b"not json"), {})


class ArchiveTests(unittest.TestCase):
    def extract(self, files: dict[str, bytes]) -> Path:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        archive = Path(temp.name) / "webui.zip"
        archive.write_bytes(make_zip(files))
        dest = Path(temp.name) / "out"
        uiupdate.safe_extract(archive, dest)
        return dest

    def test_traversal_and_absolute_paths_are_refused(self) -> None:
        for name in ("../evil.txt", "a/../../evil.txt", "/abs.txt", "C:/win.txt", "..\\evil.txt"):
            with self.assertRaises(uiupdate.VerificationError, msg=name):
                self.extract({"index.html": b"ok", name: b"x"})

    def test_index_is_required(self) -> None:
        with self.assertRaises(uiupdate.VerificationError):
            self.extract({"other.html": b"x"})

    def test_good_archive(self) -> None:
        dest = self.extract({"index.html": b"ok", "styles/main.css": b"css"})
        self.assertEqual((dest / "styles" / "main.css").read_bytes(), b"css")


if __name__ == "__main__":
    unittest.main()
