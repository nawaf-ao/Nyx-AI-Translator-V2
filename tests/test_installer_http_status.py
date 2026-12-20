"""Windows installer must retry a transient HTTP error but not a missing artifact."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name != "nt", reason="Windows installer diagnostics")
def test_installer_records_actual_package_version():
    from nyx_ai_translator.core import VERSION
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
         ". (Join-Path $env:NYX_SOURCE 'windows-install-common.ps1'); Get-NyxPackageVersion $env:NYX_SOURCE"],
        env={**os.environ, "NYX_SOURCE": str(ROOT)}, capture_output=True, text=True, timeout=30, check=True,
    )
    assert proc.stdout.strip() == VERSION
    script = (ROOT / "install-windows-full.ps1").read_text(encoding="utf-8")
    assert script.count("version = $PackageVersion") == 3


@pytest.mark.skipif(os.name != "nt" or not shutil.which("curl.exe"), reason="Windows installer transport")
@pytest.mark.parametrize("first,correct_hash,requests,success", [(404, True, 1, False), (503, True, 2, True), (200, False, 1, False)])
def test_verified_installer_download(tmp_path, first, correct_hash, requests, success):
    body = b"nyx installer transport fixture"
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status = first if not received else (404 if first == 404 else 200)
            received.append(status)
            payload = body if status == 200 else b""
            self.send_response(status)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        dest = tmp_path / "artifact.zip"
        try:
            cmd = ("$ErrorActionPreference='Stop'; . $env:NYX_CASE_SCRIPT; "
                   "Invoke-NyxDownloadFile -Uri $env:NYX_CASE_URI -Destination $env:NYX_CASE_FILE "
                   "-ExpectedSha256 $env:NYX_CASE_HASH -DisplayName 'fixture'")
            env = {k: v for k, v in os.environ.items() if k.lower() != "psmodulepath"}
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                env={**env, "NO_PROXY": "127.0.0.1", "NYX_CASE_SCRIPT": str(ROOT / "windows-install-common.ps1"),
                     "NYX_CASE_URI": f"http://127.0.0.1:{server.server_port}/fixture", "NYX_CASE_FILE": str(dest),
                     "NYX_CASE_HASH": hashlib.sha256(body if correct_hash else b"wrong").hexdigest()},
                capture_output=True, timeout=45,
            )
        finally:
            server.shutdown()
            worker.join()
    if (proc.returncode == 0) != success or (not correct_hash and dest.exists()):
        pytest.fail(proc.stderr.decode(errors="replace"))
    assert len(received) == requests
    assert (proc.returncode == 0) == success
    if success:
        assert dest.read_bytes() == body
    if not correct_hash:
        assert not dest.exists()
