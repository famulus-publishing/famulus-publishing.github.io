"""Tests of the publication process of Famulus Publishing, end to end on a temporary house:

submission with a number → DOI reserved in the Zenodo draft (fp reserve) → page stamped with DOI, METIS mark, counter,
referrer and the reader's check script → certified → gate → publish → Zenodo record (a local server with the API form
of zenodo.org) → `fp site` places the page byte for byte, after comparing it with Zenodo's md5, the certificate's
sha256 and the manifest deposited on Zenodo. Seven tests run against that local server; the others check the gate,
the metadata, the context pack and the scanner. Every case the gate and the site must refuse has a test below.

The certificate used is the checker's own test vector 01-certified (a synthetic issue by "Max Muster"), with the page
given a test mark and the counter; its manifest hash is recomputed for the changed page, which the checker then
accepts — exactly as a real producer would certify the stamped page.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
FP = REPO / "tools" / "fp.py"
CHECKER = REPO / "checker" / "fc_check.py"
VECTOR_ROOT = (REPO / "../famulus-certificate/checker").resolve()
VECTORS = REPO / "tests" / "vectors"    # copies of the checker's vectors 01 and 02 (synthetic issue, "Max Muster")
MARK = "0123456789abcdef0123456789abcdef"
RECORD, DOI = 4242, "10.5281/zenodo.4242"
REFERRER = '<meta name="referrer" content="no-referrer-when-downgrade">'
PIXEL = (f'<img src="https://vg08.met.vgwort.de/na/{MARK}" width="1" height="1" alt="" '
         'referrerpolicy="no-referrer-when-downgrade">')
COUNTER = '<script>navigator.sendBeacon("https://famulus.lettre.ai/famulus-counter/api/hit","{}")</script>'
VERIFY = '<script src="/_famulus/verify.js" defer></script>'
DOI_LINE = f'<p class="doi">doi:{DOI}</p>'


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(FP), *args], capture_output=True, text=True,
                          env={**os.environ, "FP_ROOT": str(root)})


def stamp(html: str, marks: int = 1, without: tuple[str, ...] = ()) -> str:
    """The page as the publisher's stamp leaves it: referrer meta in the head; DOI, mark(s), counter and check script
    before </body>. `without` leaves parts out, to test that the gate notices."""
    parts = {"referrer": REFERRER, "doi": DOI_LINE, "pixel": PIXEL, "counter": COUNTER, "verify": VERIFY}
    if marks == 2:
        parts["pixel"] = PIXEL + PIXEL.replace(MARK, "f" * 32)
    if marks == 0:
        without = (*without, "pixel")
    p = {k: ("" if k in without else v) for k, v in parts.items()}
    if "<head>" not in html:
        html = html.replace("<html>", "<html><head><meta charset=\"utf-8\"></head>", 1)
    body = p["doi"] + p["pixel"] + p["counter"] + p["verify"]
    return html.replace("</head>", p["referrer"] + "</head>").replace("</body>", body + "</body>")


def certify(folder: Path, page_html: str) -> None:
    """Put a page into a copy of the certified vector and recompute its manifest hash (what a producer does)."""
    src = VECTORS / "01-certified"
    for f in src.rglob("*"):
        if f.is_file():
            t = folder / f.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)
    (folder / "index.html").write_text(page_html, encoding="utf-8")
    man = json.loads((folder / "certificate/manifest.json").read_text())
    man["files"]["../index.html"] = hashlib.sha256((folder / "index.html").read_bytes()).hexdigest()
    (folder / "certificate/manifest.json").write_text(json.dumps(man, indent=1))


@pytest.fixture()
def house(tmp_path: Path) -> Path:
    root = tmp_path / "house"
    (root / "series/platform").mkdir(parents=True)
    h = yaml.safe_load((REPO / "house.yaml").read_text())
    h["certificate"]["checker"] = str(CHECKER)
    (root / "house.yaml").write_text(yaml.safe_dump(h, allow_unicode=True))
    (root / "series/platform/series.yaml").write_text(yaml.safe_dump(
        {"slug": "platform", "title": "Famulus Platform", "zenodo_community": "famulus-platform",
         "planned": [{"id": "secret", "title": "Not yet submitted"}],
         "numbering": "per series", "issn": {"state": "entwurf", "number": None}}))
    return root


def submission(root: Path, sid: str, page: str | None, authors=None, state="eingereicht", number=1,
               reserved=True) -> Path:
    folder = root / "series/platform" / sid
    (folder / "source").mkdir(parents=True)
    (folder / "source/paper.qmd").write_text("---\ntitle: Test\nauthor: Max Muster\n---\n\nText.\n")
    sha = hashlib.sha256((folder / "source/paper.qmd").read_bytes()).hexdigest()
    if page is not None:
        certify(folder, page)
    (folder / "submission.yaml").write_text(yaml.safe_dump({
        "id": sid, "series": "platform", "sub": None, "number": number, "title": "Test issue",
        "authors": authors or [{"name": "Max Muster", "orcid": "0000-0000-0000-0000"}], "language": "en",
        "version": "1.0", "state": state, "history": [{"date": "2026-12-15", "state": state, "by": "test"}],
        "source": {"main": "paper.qmd", "files": {"paper.qmd": sha}},
        "certificate": {"folder": "certificate/"}, "reading_url": None,
        "zenodo": {"record": RECORD, "doi": DOI} if reserved else {"record": None, "doi": None}},
        allow_unicode=True))
    return folder


def raw_page() -> str:
    return (VECTORS / "01-certified/index.html").read_text(encoding="utf-8")


def certified_page() -> str:
    return stamp(raw_page())


def deposit(folder: Path, **change: bytes) -> dict[str, bytes]:
    """The files of the Zenodo record as the owner deposits them; `change` replaces one of them."""
    files = {"index.html": (folder / "index.html").read_bytes(), "issue.pdf": (folder / "issue.pdf").read_bytes(),
             "manifest.json": (folder / "certificate/manifest.json").read_bytes()}
    files.update(change)
    return files


def site(house: Path, tmp_path: Path, files: dict[str, bytes], **kw) -> subprocess.CompletedProcess:
    z = Zenodo(files, **kw)
    try:
        return run(house, "site", str(tmp_path / "site"), "--api", z.base + "/api")
    finally:
        z.close()


class Zenodo:
    """A local server answering /records/<id> and /files/<name> in the form of zenodo.org's API."""

    def __init__(self, files: dict[str, bytes], md5_override: dict[str, str] | None = None):
        self.files, self.md5 = files, md5_override or {}
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: D401
                pass

            def do_GET(self):  # noqa: N802
                if self.path.startswith("/api/records/"):
                    rid = self.path.split("/")[3]
                    rec = {"id": int(rid), "doi": f"10.5281/zenodo.{rid}", "conceptdoi": "10.5281/zenodo.1",
                           "links": {"latest": f"{outer.base}/api/records/{rid}/versions/latest"},
                           "files": [{"key": k, "size": len(v),
                                      "checksum": "md5:" + outer.md5.get(k, hashlib.md5(v).hexdigest()),  # noqa: S324
                                      "links": {"self": f"{outer.base}/files/{k}"}} for k, v in outer.files.items()]}
                    body, ctype = json.dumps(rec).encode(), "application/json"
                elif self.path.startswith("/files/"):
                    body, ctype = outer.files[self.path.split("/")[2]], "text/plain"   # as Zenodo: never text/html
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


# ── the process ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_uncertified_is_refused(house):
    submission(house, "draft", None)
    r = run(house, "gate", "draft")
    assert r.returncode == 1 and "not certified" in r.stdout
    r = run(house, "publish", "draft")
    assert r.returncode == 1 and "refused" in r.stdout
    assert yaml.safe_load((house / "series/platform/draft/submission.yaml").read_text())["state"] == "eingereicht"


def test_pending_certificate_is_refused(house):
    folder = submission(house, "pending", None)
    shutil.copytree(VECTORS / "02-unsigned-item", folder, dirs_exist_ok=True)
    r = run(house, "gate", "pending")
    assert r.returncode == 1 and "pending" in r.stdout


@pytest.mark.parametrize("without, message", [
    (("pixel",), "no VG Wort mark"),
    (("counter",), "own counter"),
    (("referrer",), "meta referrer"),
    (("verify",), "check script"),
    (("doi",), "reserved DOI 10.5281/zenodo.4242 is not in the page"),
])
def test_a_page_without_a_part_of_the_stamp_is_refused(house, without, message):
    submission(house, "part", stamp(raw_page(), without=without))
    r = run(house, "gate", "part")
    assert r.returncode == 1 and message in r.stdout, r.stdout


def test_two_marks_are_refused(house):
    submission(house, "twomarks", stamp(raw_page(), marks=2))
    r = run(house, "gate", "twomarks")
    assert r.returncode == 1 and "2 different VG Wort marks" in r.stdout


def test_no_reserved_doi_is_refused(house):
    submission(house, "nodoi", certified_page(), reserved=False)
    r = run(house, "gate", "nodoi")
    assert r.returncode == 1 and "no DOI reserved" in r.stdout


@pytest.mark.parametrize("kw, message", [
    ({"authors": [{"name": "Claude Opus 5.5", "orcid": "x"}]}, "is a model"),
    ({"authors": [{"name": "Max Muster"}]}, "without ORCID"),
    ({"number": None}, "no number"),
    ({"state": "zurueckgezogen"}, "state is zurueckgezogen"),
    ({"state": "abgelehnt"}, "state is abgelehnt"),
])
def test_gate_refuses(house, kw, message):
    submission(house, "x", certified_page(), **kw)
    r = run(house, "gate", "x")
    assert r.returncode == 1 and message in r.stdout, r.stdout


def test_model_in_the_head_of_the_source_is_refused(house):
    folder = submission(house, "head", certified_page())
    (folder / "source/paper.qmd").write_text("---\ntitle: Test\nauthor: Claude Opus 5.5\n---\n\nText.\n")
    r = run(house, "gate", "head")
    assert r.returncode == 1 and "kopf" in r.stdout


def test_reserve_comes_before_typesetting(house):
    folder = submission(house, "res", None, reserved=False)
    r = run(house, "reserve", "res", "--zenodo-record", "77", "--doi", "10.5281/zenodo.77")
    assert r.returncode == 0, r.stdout
    d = yaml.safe_load((folder / "submission.yaml").read_text())
    assert d["zenodo"] == {"record": 77, "doi": "10.5281/zenodo.77"} and d["state"] == "eingereicht"
    submission(house, "nonum", None, reserved=False, number=None)
    assert run(house, "reserve", "nonum", "--zenodo-record", "78", "--doi", "10.5281/zenodo.78").returncode == 1


def test_zenodo_metadata_before_publication_names_the_reading_address(house):
    """The draft's metadata are made before typesetting, so before fp publish: the address is already fixed."""
    submission(house, "meta", None, reserved=False)
    m = json.loads(run(house, "zenodo-metadata", "meta").stdout)
    md = m["metadata"]
    assert md["related_identifiers"][0]["identifier"] == "https://publishing.lettre.ai/platform/1/"
    assert "None" not in md["description"] and md["prereserve_doi"] is True
    assert md["publisher"] == "OpenScienceTechnology GmbH" and md["license"] == "cc-by-nc-nd-4.0"
    assert "No model is an author" in md["description"] and "manifest.json" in m["files"]
    submission(house, "meta2", None, reserved=False, number=None)
    assert run(house, "zenodo-metadata", "meta2").returncode != 0


def test_publish_must_use_the_reserved_record(house):
    submission(house, "other", certified_page())
    r = run(house, "publish", "other", "--zenodo-record", "999")
    assert r.returncode == 1 and "not the draft 4242" in r.stdout


def test_certified_publish_and_site_from_zenodo(house, tmp_path):
    folder = submission(house, "good", certified_page())
    assert run(house, "gate", "good").returncode == 0
    r = run(house, "publish", "good")
    assert r.returncode == 0, r.stdout + r.stderr
    assert yaml.safe_load((folder / "submission.yaml").read_text())["state"] == "veroeffentlicht"
    page = (folder / "index.html").read_bytes()
    submission(house, "draft", None, number=2)                   # submitted only: never named on the public site
    r = site(house, tmp_path, deposit(folder))
    assert r.returncode == 0, r.stdout + r.stderr
    out = tmp_path / "site"
    placed = out / "platform/1/index.html"
    assert placed.read_bytes() == page                       # byte for byte the certified page
    assert (placed.parent / "issue.pdf").read_bytes() == (folder / "issue.pdf").read_bytes()
    rec = json.loads((placed.parent / "record.json").read_text())
    assert rec["sha256"]["index.html"] == rec["certificate_manifest"] and rec["manifest_url"].endswith("/manifest.json")
    assert (out / "_famulus/verify.js").is_file()
    assert "Test issue" in (out / "platform/index.html").read_text()
    cat = json.loads((out / "catalog.json").read_text())
    s = next(x for x in cat["submissions"] if x["id"] == "good")
    assert s["fr_id"] == "fr:publishing/platform/1" and s["citable"] and s["certificate"] == "certified"
    assert DOI in s["citation"]
    assert [x["id"] for x in cat["submissions"]] == ["good"]
    # the fr: rerouter: GitHub Pages answers /fr/<address> with 404.html, which loads the table and the script
    assert "/_famulus/fr-route.js" in (out / "404.html").read_text() and (out / "_famulus/fr-route.js").is_file()
    table = json.loads((out / "fr/routes.json").read_text())
    assert table["publishing"] == {"publishing/platform/1": "https://publishing.lettre.ai/platform/1/"}
    if shutil.which("node"):
        js = ("const {route}=require(process.argv[1]);const t=JSON.parse(require('fs').readFileSync(process.argv[2]));"
              "t.documents={kepler:{doc:['https://famulus.lettre.ai/kepler/?doc=doc',1,10]}};"
              "console.log(JSON.stringify([route('fr:publishing/platform/1',t),route('kepler/doc/3/p02',t),"
              "route('kepler/doc/11',t),route('lexicon/x',t)]))")
        r = subprocess.run(["node", "-e", js, str(out / "_famulus/fr-route.js"), str(out / "fr/routes.json")],
                           capture_output=True, text=True)
        got = json.loads(r.stdout)
        assert got[0] == {"url": "https://publishing.lettre.ai/platform/1/"}
        assert got[1] == {"url": "https://famulus.lettre.ai/kepler/?doc=doc&p=4&el=p02"}
        assert "10 pages" in got[2]["gap"]
        assert got[3] == {"url": table["resolver"] + "/fr/lexicon/x?open"} if table.get("resolver") else "gap" in got[3]


@pytest.mark.parametrize("change, kw, message", [
    ("page", {}, "not the certified file"),
    ("pdf", {}, "issue.pdf: not the certified file"),
    ("manifest", {}, "manifest.json on Zenodo is not the certificate's manifest"),
    ("nomanifest", {}, "manifest.json not in the Zenodo record"),
    (None, {"md5_override": {"index.html": "0" * 32}}, "md5 differs"),
])
def test_what_zenodo_serves_wrongly_is_not_placed(house, tmp_path, change, kw, message):
    folder = submission(house, "z", certified_page())
    assert run(house, "publish", "z").returncode == 0
    files = deposit(folder)
    if change == "page":
        files["index.html"] = files["index.html"].replace(b"</body>", b"<p>added</p></body>")
    elif change == "pdf":
        files["issue.pdf"] = files["issue.pdf"] + b"%changed"
    elif change == "manifest":
        files["manifest.json"] = files["manifest.json"] + b" "
    elif change == "nomanifest":
        del files["manifest.json"]
    r = site(house, tmp_path, files, **kw)
    assert r.returncode == 1 and message in r.stdout, r.stdout
    assert not (tmp_path / "site/platform/1/index.html").exists()
    assert (tmp_path / "site/index.html").is_file()      # the rest of the edition is still built


def test_published_then_broken_certificate_is_not_shown(house, tmp_path):
    folder = submission(house, "broken", certified_page())
    assert run(house, "publish", "broken").returncode == 0
    files = deposit(folder)
    (folder / "certificate/claims.json").write_text("[]")     # the record changes after publication
    r = run(house, "check")
    assert r.returncode == 1 and "published but the gate refuses it" in r.stdout
    r = site(house, tmp_path, files)
    assert r.returncode == 1 and not (tmp_path / "site/platform/1/index.html").exists()
    report = json.loads((tmp_path / "site/site-report.json").read_text())
    assert report[0]["placed"] is False


def test_export_holds_published_issues_only(house, tmp_path):
    """The public edition repository: the published issue with its sources and certificate, never a submission."""
    submission(house, "good", certified_page())
    assert run(house, "publish", "good").returncode == 0
    submission(house, "draft", None, number=2)
    out = tmp_path / "edition"
    (out / ".git").mkdir(parents=True)
    (out / "stale.txt").write_text("from an earlier export")
    r = run(house, "export", str(out))
    assert r.returncode == 0, r.stdout + r.stderr
    assert (out / "series/platform/good/certificate/manifest.json").is_file()
    assert (out / "series/platform/good/source/paper.qmd").is_file()
    assert not (out / "series/platform/draft").exists()          # submitted, not published: stays private
    assert not (out / "stale.txt").exists() and (out / ".git").is_dir()
    assert (out / ".github/workflows/pages.yml").is_file() and (out / "site/verify.js").is_file()
    assert (out / "house.yaml").is_file() and (out / "series/platform/series.yaml").is_file()
    assert not any(p.name == "__pycache__" for p in out.rglob("*"))
    assert "planned" not in (out / "series/platform/series.yaml").read_text()
    r = run(out, "check")                                        # the export stands on its own
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 submissions, 0 defects" in r.stdout


def test_context_pack_for_the_conductor(house):
    submission(house, "ctx", None, reserved=False)
    r = run(house, "context", "fr:publishing/platform/ctx")
    assert r.returncode == 0
    assert "fr:publishing/platform/ctx" in r.stdout and "cite only as a submitted, uncertified text" in r.stdout
    assert "Text." in r.stdout and "Reading edition (counted): none" in r.stdout


# ── the authorship scanner ─────────────────────────────────────────────────────────────────────────────────────────

def test_scanner_finds_model_authorship_and_passes_the_rule(tmp_path):
    sys.path.insert(0, str(REPO / "tools"))
    import urheber

    f = tmp_path / "a.qmd"
    f.write_text("---\ntitle: X\nauthor: Claude Opus 5.5\n---\n\nClaude Opus 5.5 drafted the text. "
                 "Claude is never author of a text. The OCR engine kimi read the page.\n")
    found = urheber.scan_file(f)
    kinds = [(x.art, x.regel) for x in found]
    assert ("kopf", False) in kinds                     # the head
    assert any(x.art == "satz" and not x.regel and "drafted" in x.text for x in found)
    assert any(x.regel for x in found)                  # the rule itself is marked
    assert not any("read the page" in x.text for x in found)


def test_checker_copy_is_the_checker():
    """The repository carries a copy of fc_check so the GitHub workflow can run it; it must be the checker itself."""
    original = REPO.parent / "famulus-certificate/checker/fc_check.py"
    if not original.is_file():
        pytest.skip("the original checker is not on this machine (GitHub runner)")
    assert (REPO / "checker/fc_check.py").read_bytes() == original.read_bytes()


def test_the_mark_must_be_the_one_the_metis_record_assigns_to_the_address(house, tmp_path):
    """17 Dec 2026: the stamp's mark is bound to the reading address in the METIS record (public codes)."""
    import re as _re
    folder = submission(house, "good", certified_page())
    mark = _re.search(r"met\.vgwort\.de/na/([0-9a-f]{32})", (folder / "index.html").read_text()).group(1)
    rec = tmp_path / "public_markers.json"
    h = yaml.safe_load((house / "house.yaml").read_text())
    h["metis"]["record"] = str(rec)
    (house / "house.yaml").write_text(yaml.safe_dump(h, allow_unicode=True))
    address = h["reading_edition"]["base"] + "/platform/1/"
    rec.write_text(json.dumps({"markers": [{"url": address, "public": "0" * 32}]}))
    r = run(house, "gate", "good")
    assert r.returncode == 1 and "not the one the METIS record assigns" in r.stdout
    rec.write_text(json.dumps({"markers": []}))
    assert "assigns no mark" in run(house, "gate", "good").stdout
    rec.write_text(json.dumps({"markers": [{"url": address, "public": mark}]}))
    assert run(house, "gate", "good").returncode == 0


@pytest.mark.skipif(not (REPO.parents[1] / "platform/shared/famulus_publisher.py").is_file(),
                    reason="the platform's stamp lives on the owner's machine")
def test_stamp_puts_the_address_mark_counter_and_check_into_the_typeset_page(house, tmp_path):
    folder = submission(house, "good", None, number=1)                     # numbered, DOI reserved
    raw = raw_page().replace("</body>", DOI_LINE + "</body>")             # typeset with the DOI, not yet stamped
    if "</head>" not in raw:
        raw = raw.replace("<html>", '<html><head><meta charset="utf-8"></head>', 1)
    (folder / "index.html").write_text(raw, encoding="utf-8")
    h = yaml.safe_load((house / "house.yaml").read_text())
    rec = tmp_path / "public_markers.json"
    h["metis"]["record"] = str(rec)
    (house / "house.yaml").write_text(yaml.safe_dump(h, allow_unicode=True))
    address = h["reading_edition"]["base"] + "/platform/1/"
    rec.write_text(json.dumps({"markers": []}))
    r = run(house, "stamp", "good")
    assert r.returncode == 1 and "assigns no mark" in r.stdout
    rec.write_text(json.dumps({"markers": [{"url": address, "public": MARK, "domain": "vg08.met.vgwort.de",
                                            "authors": ["Max Muster"]}]}))
    r = run(house, "stamp", "good")
    assert r.returncode == 0, r.stdout + r.stderr
    page = (folder / "index.html").read_text()
    assert f"vg08.met.vgwort.de/na/{MARK}" in page and "famulus-counter/api/hit" in page and VERIFY in page
    assert 'content="no-referrer-when-downgrade"' in page and 'href="https://famulus.lettre.ai/impressum/"' in page
    assert run(house, "stamp", "good").returncode == 0 and (folder / "index.html").read_text() == page   # idempotent
