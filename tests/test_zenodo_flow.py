"""The whole way of an issue through the house against a local stand-in for Zenodo's deposit API (17 Dec 2026):
number → Zenodo draft with reserved DOI → certified page → gate → upload → Zenodo publishes → fp publish → reading
edition from the record; then a new version: revise → new-version draft (new DOI, same concept) → certificate →
publish --revision → the reading address serves the new version, the old one keeps its record and its folder.

The stand-in follows the documented legacy deposit API of zenodo.org (deposit/depositions, bucket PUT, actions/publish,
actions/newversion). Against zenodo.org itself the commands run first with the owner's token on sandbox.zenodo.org.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import threading

import yaml

from test_fp import DOI, RECORD, certified_page, certify, house, run, submission  # noqa: F401 (fixture)


class Deposit:
    """deposit/depositions, buckets, publish, newversion — and /records/<id> for `fp site`, as zenodo.org answers."""

    def __init__(self):
        self.deps: dict[int, dict] = {}
        self.next = RECORD                            # the first draft gets 4242: the vector page prints its DOI
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

            def _body(self):
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def _auth(self):
                if self.headers.get("Authorization") != "Bearer test-token":
                    self._send(401, {"message": "no token"})
                    return False
                return True

            def do_POST(self):  # noqa: N802
                if not self._auth():
                    return
                p = self.path.split("?")[0].strip("/").split("/")
                if p[:3] == ["api", "deposit", "depositions"] and len(p) == 3:
                    meta = json.loads(self._body())["metadata"]
                    self._send(201, outer.new(meta))
                elif p[-2:] == ["actions", "publish"]:
                    d = outer.deps[int(p[3])]
                    d["submitted"], d["doi"] = True, d["metadata"]["prereserve_doi"]["doi"]
                    self._send(202, outer.view(d))
                elif p[-2:] == ["actions", "newversion"]:
                    old = outer.deps[int(p[3])]
                    d = outer.new(dict(old["metadata"]), files=dict(old["files"]), concept=old["concept"])
                    self._send(201, {**outer.view(old), "links": {**outer.view(old)["links"],
                                                                  "latest_draft": f"{outer.base}/api/deposit/depositions/{d['id']}"}})
                else:
                    self._send(404, {})

            def do_GET(self):  # noqa: N802
                p = self.path.split("?")[0].strip("/").split("/")
                if p[:3] == ["api", "deposit", "depositions"] and self._auth():
                    self._send(200, outer.view(outer.deps[int(p[3])]))
                elif p[:2] == ["api", "records"]:
                    d = outer.deps[int(p[2])]
                    if not d.get("submitted"):
                        return self._send(404, {})
                    self._send(200, {"id": d["id"], "doi": d["doi"], "conceptdoi": f"10.5281/zenodo.{d['concept']}",
                                     "links": {"latest": f"{outer.base}/api/records/{outer.latest(d['concept'])}"},
                                     "files": [{"key": k, "size": len(v), "checksum": "md5:" + hashlib.md5(v).hexdigest(),  # noqa: S324
                                                "links": {"self": f"{outer.base}/files/{d['id']}/{k}"}}
                                               for k, v in d["files"].items()]})
                elif p[0] == "files":
                    self._send(200, outer.deps[int(p[1])]["files"][p[2]], "text/plain")   # never text/html, as Zenodo
                else:
                    self._send(404, {})

            def do_PUT(self):  # noqa: N802
                if not self._auth():
                    return
                p = self.path.strip("/").split("/")
                if p[0] == "bucket":
                    d = outer.deps[int(p[1])]
                    if d.get("submitted"):
                        return self._send(400, {"message": "published records are not changed"})
                    data = self._body()
                    d["files"][p[2]] = data
                    self._send(201, {"key": p[2], "checksum": "md5:" + hashlib.md5(data).hexdigest()})  # noqa: S324
                elif p[:3] == ["api", "deposit", "depositions"]:
                    d = outer.deps[int(p[3])]
                    keep = d["metadata"]["prereserve_doi"]
                    d["metadata"] = {**json.loads(self._body())["metadata"], "prereserve_doi": keep}
                    self._send(200, outer.view(d))
                else:
                    self._send(404, {})

            def do_DELETE(self):  # noqa: N802
                if not self._auth():
                    return
                p = self.path.strip("/").split("/")
                outer.deps[int(p[1])]["files"].pop(p[2], None)
                self._send(204, b"")

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def new(self, meta, files=None, concept=None):
        rid = self.next
        self.next += 1
        meta = {**meta, "prereserve_doi": {"doi": f"10.5281/zenodo.{rid}", "recid": rid}}
        d = {"id": rid, "metadata": meta, "files": files or {}, "concept": concept or rid}
        self.deps[rid] = d
        return self.view(d)

    def view(self, d):
        return {"id": d["id"], "metadata": d["metadata"], "doi": d.get("doi"), "submitted": bool(d.get("submitted")),
                "links": {"bucket": f"{self.base}/bucket/{d['id']}"},
                "files": [{"filename": k, "checksum": hashlib.md5(v).hexdigest(),  # noqa: S324
                           "links": {"self": f"{self.base}/files-api/{d['id']}/{k}"}} for k, v in d["files"].items()]}

    def latest(self, concept):
        return max(d["id"] for d in self.deps.values() if d["concept"] == concept and d.get("submitted"))

    def close(self):
        self.srv.shutdown()


def fp(root, *args):
    import os
    import subprocess
    import sys

    from test_fp import FP
    return subprocess.run([sys.executable, str(FP), *args], capture_output=True, text=True,
                          env={**os.environ, "FP_ROOT": str(root), "ZENODO_TOKEN": "test-token"})


def test_an_issue_from_number_to_a_new_version(house, tmp_path):
    z = Deposit()
    api = z.base + "/api"
    try:
        folder = submission(house, "good", None, number=None, reserved=False)
        # 1. the owner numbers the submission: the reading address is fixed
        r = fp(house, "number", "good")
        assert r.returncode == 0 and "platform/1/" in r.stdout, r.stdout + r.stderr
        assert fp(house, "number", "good").returncode == 1                     # a number is given once
        # 2. Zenodo draft with a reserved DOI, recorded as by `fp reserve`
        r = fp(house, "zenodo", "draft", "good", "--api", api)
        assert r.returncode == 0, r.stdout + r.stderr
        data = yaml.safe_load((folder / "submission.yaml").read_text())
        assert data["zenodo"] == {"record": RECORD, "doi": DOI}
        meta = z.deps[RECORD]["metadata"]
        assert meta["related_identifiers"][0]["identifier"].endswith("/platform/1/") and meta["prereserve_doi"]
        # 3. upload before the certificate is refused: the gate comes first
        assert fp(house, "zenodo", "upload", "good", "--api", api).returncode == 1
        # 4. typesetting with the DOI, the stamp and the certificate (the producer's part; here the test vector)
        certify(folder, certified_page())
        assert run(house, "gate", "good").returncode == 0
        r = fp(house, "zenodo", "upload", "good", "--api", api)
        assert r.returncode == 0 and "index.html" in r.stdout and "certificate.zip" in r.stdout, r.stdout + r.stderr
        assert z.deps[RECORD]["files"]["index.html"] == (folder / "index.html").read_bytes()
        # 5. Zenodo publishes, fp publish follows
        r = fp(house, "zenodo", "publish", "good", "--api", api)
        assert r.returncode == 0, r.stdout + r.stderr
        assert yaml.safe_load((folder / "submission.yaml").read_text())["state"] == "veroeffentlicht"
        r = run(house, "site", str(tmp_path / "site1"), "--api", api)
        assert r.returncode == 0, r.stdout + r.stderr
        assert (tmp_path / "site1/platform/1/index.html").read_bytes() == (folder / "index.html").read_bytes()

        # 6. a new version: prepared beside the published one, which stays on the reading edition
        src = tmp_path / "v2"
        src.mkdir()
        (src / "paper.qmd").write_text("---\ntitle: Test\nauthor: Max Muster\n---\n\nText, revised.\n")
        r = fp(house, "revise", "good", str(src))
        assert r.returncode == 0 and "1.1" in r.stdout, r.stdout + r.stderr
        r = run(house, "site", str(tmp_path / "site2"), "--api", api)
        assert (tmp_path / "site2/platform/1/index.html").is_file()            # 1.0 is still read and counted
        r = fp(house, "zenodo", "draft", "good", "--revision", "--api", api)
        assert r.returncode == 0, r.stdout + r.stderr
        new_doi = "10.5281/zenodo.4243"
        data = yaml.safe_load((folder / "submission.yaml").read_text())
        assert data["revision"]["zenodo"] == {"record": 4243, "doi": new_doi} and data["zenodo"]["doi"] == DOI
        assert z.deps[4243]["files"] == {} and z.deps[4243]["concept"] == RECORD   # new version, empty, same concept
        assert fp(house, "publish", "good", "--revision").returncode == 1         # not certified yet
        certify(folder / "revision", certified_page().replace(DOI, new_doi))
        assert run(house, "gate", "good", "--revision").returncode == 0
        assert fp(house, "zenodo", "upload", "good", "--revision", "--api", api).returncode == 0
        r = fp(house, "zenodo", "publish", "good", "--revision", "--api", api)
        assert r.returncode == 0 and "version 1.1" in r.stdout, r.stdout + r.stderr
        data = yaml.safe_load((folder / "submission.yaml").read_text())
        assert data["version"] == "1.1" and data["zenodo"]["doi"] == new_doi and "revision" not in data
        assert data["versions"] == [{"version": "1.0", "zenodo": {"record": RECORD, "doi": DOI}, "folder": "versions/1.0/"}]
        assert (folder / "versions/1.0/index.html").is_file() and not (folder / "revision").exists()
        r = run(house, "site", str(tmp_path / "site3"), "--api", api)
        assert r.returncode == 0, r.stdout + r.stderr
        page = (tmp_path / "site3/platform/1/index.html").read_text()
        assert new_doi in page and DOI not in page                               # the address serves the new version
        assert z.deps[RECORD]["files"]["index.html"] == (folder / "versions/1.0/index.html").read_bytes()
    finally:
        z.close()


def test_no_token_no_zenodo_step(house):
    import os
    import subprocess
    import sys

    from test_fp import FP
    submission(house, "good", None, number=1, reserved=False)
    env = {k: v for k, v in os.environ.items() if k != "ZENODO_TOKEN"}
    r = subprocess.run([sys.executable, str(FP), "zenodo", "draft", "good", "--api", "http://127.0.0.1:9/api"],
                       capture_output=True, text=True, env={**env, "FP_ROOT": str(house), "PATH": "/nonexistent"})
    assert r.returncode != 0 and "Zenodo token" in (r.stdout + r.stderr)
