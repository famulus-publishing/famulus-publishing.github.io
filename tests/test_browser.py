"""The reader's check (site/verify.js) in a real browser: the edition is built from a local Zenodo stand-in that
answers with Access-Control-Allow-Origin: * (as zenodo.org does for records and file downloads), served over HTTP and
opened in headless Chrome. The page as built is reported as the certified page; the same page changed on the server
is reported as different. Skipped where Chrome is not installed (the GitHub runner)."""
from __future__ import annotations

import functools
import http.server
import re
import subprocess
import threading
from pathlib import Path

import pytest

from test_fp import Zenodo, certified_page, deposit, run, submission

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


class CorsZenodo(Zenodo):
    def __init__(self, files):
        super().__init__(files)
        handler = self.srv.RequestHandlerClass
        end = handler.end_headers

        def end_headers(h):
            h.send_header("Access-Control-Allow-Origin", "*")
            end(h)
        handler.end_headers = end_headers


@pytest.mark.skipif(not CHROME.exists(), reason="no Chrome on this machine")
def test_verify_js_in_the_browser(house, tmp_path):
    folder = submission(house, "good", certified_page())
    assert run(house, "publish", "good").returncode == 0
    z = CorsZenodo(deposit(folder))
    srv = None
    try:
        assert run(house, "site", str(tmp_path / "site"), "--api", z.base + "/api").returncode == 0
        quiet = type("Q", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None})
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(quiet, directory=str(tmp_path / "site")))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/platform/1/"

        def notes() -> list[str]:
            dom = subprocess.run([str(CHROME), "--headless=new", "--disable-gpu", "--no-first-run",
                                  f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=8000",
                                  "--dump-dom", url], capture_output=True, text=True, timeout=90).stdout
            return re.findall(r'class="famulus-verify"[^>]*>([^<]*)<', dom)

        assert any("byte for byte the page certified in the manifest archived on Zenodo" in n for n in notes())
        page = tmp_path / "site/platform/1/index.html"
        page.write_bytes(page.read_bytes().replace(b"</body>", b"<p>changed on the server</p></body>"))
        assert any("differs from the page certified in the manifest on Zenodo" in n for n in notes())
    finally:
        z.close()
        if srv:
            srv.shutdown()
