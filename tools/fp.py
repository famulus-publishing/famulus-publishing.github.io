#!/usr/bin/env python3
"""fp — the tool of Famulus Publishing (a brand of OpenScienceTechnology GmbH).

    fp.py check                         the repository against its rules (exit 1 on a defect)
    fp.py status [--json]               every submission with the state the checker computes now
    fp.py catalog                       writes catalog.json (read by famulus-reference and the Conductor)
    fp.py submit <source-folder> --series S [--sub X] --id ID [--title T] [--main FILE]
    fp.py zenodo-metadata <id>          the deposit metadata (JSON) for the Zenodo draft, with the reading address and a
                                        reserved DOI; creating the draft and uploading are the owner's steps
    fp.py reserve <id> --zenodo-record N --doi D   records the DOI reserved in the Zenodo draft, before typesetting
    fp.py gate <id>                     may this submission be published? (exit 0 yes, 1 no, with the reasons)
    fp.py publish <id> [--zenodo-record N]   sets veroeffentlicht; refuses what the gate refuses
    fp.py site <out> [--api URL]        the reading edition from Zenodo: every published issue is fetched from its
                                        record, checked (Zenodo md5, certificate sha256, METIS mark) and placed
                                        byte for byte; runs on GitHub Actions in the edition repository (edition/pages.yml)
    fp.py context <id|fr:address>       a context pack (citation, address, state, text) for the Conductor
    fp.py export <dir>                  the public edition repository (famulus-publishing.github.io): tools, checker,
                                        series registers and the *published* submissions only; the house repository
                                        with every submission stays private (owner, 16 Dec 2026: "two repositories")

Rules (POLICY.md): only what the independent checker fc_check calls *certified* is published; the certification state
is never written by hand; the certificate binds the page and the PDF byte for byte, so the reserved DOI, the METIS
mark, the counter and the check script are in the page before it is certified, and the reading edition is exactly the certified, archived bytes; Zenodo never counts
(HTML there is text/plain), the reading edition does; no model is author (tools/urheber.py).
Standard library + PyYAML only. No model is called.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from urllib.parse import urlparse
from dataclasses import dataclass, field
from pathlib import Path

import yaml

import os  # noqa: E402

ROOT = Path(os.environ.get("FP_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(Path(__file__).resolve().parent))
import urheber  # noqa: E402

PIXEL = re.compile(r"<img[^>]*https://vg\d{2}\.met\.vgwort\.de/na/([0-9a-f]{32})[^>]*>", re.I)
COUNTER = "famulus-counter/api/hit"
VERIFY = "/_famulus/verify.js"       # the reader's check (site/verify.js); part of the stamp
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
NS = "publishing"


def house() -> dict:
    return yaml.safe_load((ROOT / "house.yaml").read_text(encoding="utf-8"))


@dataclass
class Sub:
    folder: Path
    data: dict
    series: str
    sub: str | None
    problems: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.data["id"]

    @property
    def published(self) -> bool:
        return self.data.get("state") == "veroeffentlicht"   # owner, 15 Dec 2026: no publication without certificate

    def fr(self) -> str:
        """fr:publishing/<series>[/<sub>]/<number> for a published issue, …/<id> for every other submission."""
        last = str(self.data["number"]) if self.published and self.data.get("number") else self.id
        return "fr:" + "/".join(x for x in (NS, self.series, self.sub, last) if x)

    def fr_id(self) -> str:
        return "fr:" + "/".join(x for x in (NS, self.series, self.sub, self.id) if x)

    def address(self, h: dict) -> str | None:
        """The reading address an issue will have. Fixed with its number, before the mark is assigned and the page
        certified (the mark is bound to the address); None while the submission has no number."""
        if self.data.get("reading_url"):
            return self.data["reading_url"]
        if not self.data.get("number"):
            return None
        path = h["reading_edition"]["path"].format(series=self.series, sub=self.sub or "", number=self.data["number"])
        return h["reading_edition"]["base"].rstrip("/") + re.sub(r"/+", "/", path)

    def url(self, h: dict) -> str | None:
        """The reading edition, only for a published issue: a submission is not on the reading edition."""
        return self.address(h) if self.published else None


def series_meta() -> dict[str, dict]:
    out = {}
    for f in sorted((ROOT / "series").glob("*/series.yaml")):
        d = yaml.safe_load(f.read_text(encoding="utf-8"))
        d["subs"] = {g.parent.name: yaml.safe_load(g.read_text(encoding="utf-8"))
                     for g in sorted(f.parent.glob("*/series.yaml"))}
        out[f.parent.name] = d
    return out


def submissions() -> list[Sub]:
    out = []
    for f in sorted((ROOT / "series").rglob("submission.yaml")):
        rel = f.parent.relative_to(ROOT / "series").parts
        series, sub = rel[0], (rel[1] if len(rel) == 3 else None)
        out.append(Sub(f.parent, yaml.safe_load(f.read_text(encoding="utf-8")), series, sub))
    return out


def find(key: str) -> Sub:
    for s in submissions():
        if key in (s.id, s.fr(), s.fr_id()) or key == f"{s.series}/{s.sub}/{s.id}" or key == f"{s.series}/{s.id}":
            return s
    raise SystemExit(f"no submission {key!r}")


def save(s: Sub) -> None:
    head = ("# A submission to Famulus Publishing. Written by tools/fp.py and tools/importieren.py; the certification state\n"
            "# is never written here (fc_check computes it from certificate/).\n")
    (s.folder / "submission.yaml").write_text(head + yaml.safe_dump(s.data, allow_unicode=True, sort_keys=False,
                                                                     width=110), encoding="utf-8")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ── the certificate: asked of the independent checker, in its own process ───────────────────────────────────────────

def checker(h: dict | None = None) -> Path:
    h = h or house()
    return (ROOT / h["certificate"]["checker"]).resolve()


def certificate(s: Sub) -> dict:
    folder = s.folder / (s.data.get("certificate") or {}).get("folder", "certificate/")
    if not (folder / "manifest.json").is_file():
        return {"state": "absent", "detail": "no certificate folder yet"}
    p = subprocess.run([sys.executable, str(checker()), str(folder), "--json"], capture_output=True, text=True)
    try:
        r = json.loads(p.stdout)
    except json.JSONDecodeError:
        return {"state": "error", "detail": (p.stderr or p.stdout)[-400:]}
    not_passed = [c for c, v in (r.get("conditions") or {}).items()
                  if (v.get("result") if isinstance(v, dict) else v) != "passed"]
    return {"state": r.get("state"), "exit": p.returncode, "code": r.get("code"), "held": r.get("held"),
            "manifest_sha": r.get("manifest_sha"), "not_passed": not_passed}


def manifest(s: Sub) -> dict:
    folder = s.folder / (s.data.get("certificate") or {}).get("folder", "certificate/")
    return json.loads((folder / "manifest.json").read_text(encoding="utf-8"))


def metis(page: str) -> list[str]:
    """What keeps a page from being counted: exactly one VG Wort mark and the house's own counter."""
    marks = set(PIXEL.findall(page))
    out = []
    if not marks:
        out.append("no VG Wort mark in the page: METIS would not count it")
    elif len(marks) > 1:
        out.append(f"{len(marks)} different VG Wort marks in one page (one text = one mark)")
    if COUNTER not in page:
        out.append("the house's own counter (beacon) is missing")
    if not re.search(r'<meta\s+name="referrer"\s+content="no-referrer-when-downgrade"', page):
        out.append('meta referrer is not "no-referrer-when-downgrade" (VG Wort needs the full address)')
    return out


def stamp(page: str, doi: str | None) -> list[str]:
    """What the publisher's stamp must have put into the page before certification: the counting (METIS mark,
    counter, referrer), the reader's check script and the reserved DOI."""
    out = metis(page)
    if VERIFY not in page:
        out.append(f"the reader's check script ({VERIFY}) is not in the page")
    if not doi:
        out.append("no DOI reserved (fp reserve, before typesetting)")
    elif doi not in page:
        out.append(f"the reserved DOI {doi} is not in the page")
    return out


def authorship(s: Sub) -> list[str]:
    """No model as author: the authors of the submission and the heads/sentences of its source."""
    out = [f"author {a.get('name')!r} is a model" for a in s.data.get("authors") or []
           if urheber.MODELL.search(str(a.get("name", "")))]
    out += [f"author {a.get('name')!r} without ORCID" for a in s.data.get("authors") or [] if not a.get("orcid")]
    main = s.folder / "source" / (s.data.get("source") or {}).get("main", "")
    if main.is_file():               # the head of the text itself (P9); sentences of the body go to the reader review
        out += [f"{Path(f.datei).relative_to(s.folder)}:{f.zeile}: kopf: {f.text[:160]}"
                for f in urheber.scan_file(main) if f.art == "kopf"]
    return out


def gate(s: Sub) -> list[str]:
    """Every reason this submission may not be published now. Empty = it may."""
    out = []
    if s.data.get("state") in ("zurueckgezogen", "abgelehnt"):
        out.append(f"state is {s.data['state']}")
    c = certificate(s)
    if c["state"] != "certified" or c.get("exit") != 0:
        out.append(f"not certified: the checker says {c['state']}"
                   + (f" ({c.get('code')})" if c.get("code") else "") + (f" — {c['detail']}" if c.get("detail") else ""))
        return out + authorship(s)
    man = manifest(s)
    cert = s.folder / (s.data.get("certificate") or {}).get("folder", "certificate/")
    page_rel = (man.get("editions") or {}).get("page")
    page = (cert / page_rel).resolve() if page_rel else None
    if not page or not page.is_file():
        out.append("the certified page edition is missing")
    else:
        if sha(page.read_bytes()) != man["files"].get(page_rel):
            out.append("the page is not the certified page (sha256 differs)")
        out += stamp(page.read_text(encoding="utf-8", errors="replace"), (s.data.get("zenodo") or {}).get("doi"))
    if not s.data.get("number"):
        out.append("no number in its series")
    out += authorship(s)
    return out


# ── commands ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def cmd_check() -> int:
    h, meta, subs, bad, gaps = house(), series_meta(), submissions(), [], []
    seen_ids, seen_numbers = {}, {}
    for s in subs:
        d = s.data
        where = f"{s.series}/{s.sub or '-'}/{s.id}"
        if s.folder.name != s.id:
            bad.append(f"{where}: folder name and id differ")
        if not SLUG.match(s.id):
            bad.append(f"{where}: id is not a slug")
        if s.series not in meta:
            bad.append(f"{where}: series {s.series} has no series.yaml")
        elif s.sub and s.sub not in meta[s.series]["subs"]:
            bad.append(f"{where}: sub-series {s.sub} has no series.yaml")
        if s.sub and s.id in meta.get(s.series, {}).get("subs", {}):
            bad.append(f"{where}: id equals a sub-series name (address would be ambiguous)")
        if d.get("state") not in h["states"]:
            bad.append(f"{where}: unknown state {d.get('state')!r}")
        key = (s.series, s.sub, s.id)
        if s.id in seen_ids and seen_ids[s.id] != key:
            gaps.append(f"{where}: the same paper is also registered at {'/'.join(x or '-' for x in seen_ids[s.id])} "
                        "— one paper belongs to one series (owner decides which)")
        seen_ids[s.id] = key
        if d.get("number") is not None:
            nk = (s.series, s.sub if meta.get(s.series, {}).get("numbering") == "per sub-series" else None, d["number"])
            if nk in seen_numbers:
                bad.append(f"{where}: number {d['number']} already given to {seen_numbers[nk]}")
            seen_numbers[nk] = s.id
        for p in [f"source/{k}" for k in (d.get("source") or {}).get("files", {})]:
            f = s.folder / p
            if not f.is_file():
                bad.append(f"{where}: {p} missing")
            elif sha(f.read_bytes()) != d["source"]["files"][p.removeprefix("source/")]:
                bad.append(f"{where}: {p} differs from its hash (a submitted version is fixed; a change is a new version)")
        for a in authorship(s):
            (bad if "is a model" in a or ": kopf:" in a else gaps).append(f"{where}: {a}")
        if d.get("state") == "veroeffentlicht" and gate(s):
            bad.append(f"{where}: published but the gate refuses it: {'; '.join(gate(s))}")
        if d.get("state") == "vor_regel":
            gaps.append(f"{where}: published before the rule and not certified — certify or withdraw (owner)")
        if (d.get("source") or {}).get("gap"):
            gaps.append(f"{where}: {d['source']['gap']}")
    for b in bad:
        print("DEFECT", b)
    for g in gaps:
        print("GAP   ", g)
    print(f"{len(subs)} submissions, {len(bad)} defects, {len(gaps)} gaps")
    return 1 if bad else 0


def status_rows() -> list[dict]:
    h, rows = house(), []
    for s in submissions():
        c = certificate(s)
        rows.append({"fr": s.fr(), "id": s.id, "series": s.series, "sub": s.sub, "number": s.data.get("number"),
                     "title": s.data.get("title"), "state": s.data.get("state"), "certificate": c["state"],
                     "url": s.url(h), "doi": (s.data.get("zenodo") or {}).get("doi")})
    return rows


def cmd_status(as_json: bool) -> int:
    rows = status_rows()
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for r in rows:
        print(f"{r['state']:<15} {r['certificate']:<10} {r['fr']:<55} {r['title'][:60]}")
    return 0


def citation(s: Sub, h: dict, meta: dict) -> str:
    names = "; ".join(a["name"] for a in s.data.get("authors") or [])
    sm = meta.get(s.series, {})
    title_series = (sm.get("subs", {}).get(s.sub, {}) or {}).get("title") if s.sub else sm.get("title")
    title_series = title_series or sm.get("title") or s.series
    no = f", No. {s.data['number']}" if s.data.get("number") and s.published else ""
    year = str(s.data.get("date") or (s.data.get("history") or [{}])[0].get("date", ""))[:4]
    url = s.url(h)
    doi = (s.data.get("zenodo") or {}).get("doi") if s.published else None   # a reserved DOI resolves only once published
    state = "" if s.published else " (submitted, not published)"
    return (f"{names} ({year}). {s.data.get('title')}. {title_series}{no}. {h['brand']}, {h['publisher']['name']}."
            + (f" https://doi.org/{doi}" if doi else (f" {url}" if url else "")) + state)


def catalog(published_only: bool = False) -> dict:
    """published_only: the public catalogue (reading edition, edition repository) names no unpublished submission."""
    h, meta = house(), series_meta()
    out = {"format": "famulus-publishing-catalog/1", "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "brand": h["brand"], "publisher": h["publisher"]["name"], "namespace": NS, "licence": h["licence"]["name"],
           "series": [], "submissions": []}
    for slug, m in meta.items():
        out["series"].append({"fr_id": f"fr:{NS}/{slug}", "slug": slug, "title": m.get("title"),
                              "description": m.get("description"), "issn": (m.get("issn") or {}).get("number"),
                              "issn_state": (m.get("issn") or {}).get("state"), "zenodo_community": m.get("zenodo_community"),
                              "subs": [{"fr_id": f"fr:{NS}/{slug}/{k}", "slug": k, "title": v.get("title"),
                                        "hold": v.get("hold")} for k, v in m["subs"].items()]})
    for s in submissions():
        if published_only and not s.published:
            continue
        c = certificate(s)
        main = s.folder / "source" / (s.data.get("source") or {}).get("main", "")
        out["submissions"].append({
            "fr_id": s.fr(), "fr_by_id": s.fr_id(), "id": s.id, "series": s.series, "sub": s.sub,
            "number": s.data.get("number"), "title": s.data.get("title"), "authors": s.data.get("authors"),
            "language": s.data.get("language"), "version": s.data.get("version"), "state": s.data.get("state"),
            "certificate": c["state"], "citable": s.data.get("state") == "veroeffentlicht" and c["state"] == "certified",
            "url": s.url(h), "doi": (s.data.get("zenodo") or {}).get("doi"),
            "zenodo_record": (s.data.get("zenodo") or {}).get("record"),
            "citation": citation(s, h, meta),
            "text": str(main.relative_to(ROOT)) if main.is_file() else None,
            "folder": str(s.folder.relative_to(ROOT))})
    return out


def cmd_catalog() -> int:
    c = catalog()
    (ROOT / "catalog.json").write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"catalog.json: {len(c['series'])} series, {len(c['submissions'])} submissions")
    return 0


def cmd_submit(argv: list[str]) -> int:
    import importieren  # noqa: PLC0415

    src = Path(argv[0]).resolve()
    opt = {argv[i].lstrip("-"): argv[i + 1] for i in range(1, len(argv) - 1, 2)}
    series, sid = opt["series"], opt["id"]
    if not SLUG.match(sid):
        raise SystemExit("id must be a slug")
    folder = ROOT / "series" / series / opt.get("sub", "") / sid
    if (folder / "submission.yaml").exists():
        raise SystemExit(f"{sid} exists; a new version is submitted with a new id or --version (not built yet)")
    main = src / opt["main"] if "main" in opt else next(iter(sorted(src.glob("*.qmd")) + sorted(src.glob("*.fam"))))
    snap = importieren.snapshot(src, main, folder / "source", False)
    fm = importieren.front(main)
    authors = fm.get("author") or fm.get("authors") or [importieren.OWNER]
    authors = [a if isinstance(a, dict) else {"name": a} for a in (authors if isinstance(authors, list) else [authors])]
    authors = [{"name": (a.get("name") if isinstance(a.get("name"), str) else importieren.OWNER["name"]),
                "orcid": a.get("orcid"), "affiliation": a.get("affiliation") or a.get("affiliations")} for a in authors]
    today = dt.date.today().isoformat()
    s = Sub(folder, {"id": sid, "series": series, "sub": opt.get("sub"), "number": None,
                     "title": opt.get("title") or " ".join(str(fm.get("title", sid)).split()), "authors": authors,
                     "language": fm.get("lang", "en"), "version": opt.get("version", "1.0"), "state": "eingereicht",
                     "history": [{"date": today, "state": "eingereicht", "by": "fp submit", "note": f"from {src}"}],
                     "source": {"origin": str(main), "main": main.relative_to(src).as_posix(), "files": snap["files"],
                                "omitted": snap["omitted"]},
                     "certificate": {"folder": "certificate/"}, "edition": {"page": None, "print": None},
                     "reading_url": None, "zenodo": {"record": None, "doi": None}, "metis": None},
            series, opt.get("sub"))
    save(s)
    print(f"submitted {s.fr_id()} ({len(snap['files'])} files, {len(snap['omitted'])} omitted)")
    for a in authorship(s):
        print("NOTE", a)
    return 0


def cmd_gate(key: str) -> int:
    s = find(key)
    reasons = gate(s)
    if reasons:
        print(f"{s.fr_id()}: may NOT be published")
        for r in reasons:
            print("  -", r)
        return 1
    print(f"{s.fr_id()}: may be published (certified, page is the certified page, counted)")
    return 0


def cmd_reserve(key: str, record: str, doi: str) -> int:
    """Record the DOI reserved in the Zenodo draft (prereserve_doi). Comes before typesetting: the page and the PDF
    print the DOI, and the certificate binds them byte for byte."""
    s = find(key)
    if not s.data.get("number"):
        print(f"refused: {s.fr_id()} has no number in its series; the reading address and the mark need it first")
        return 1
    if s.data.get("state") in ("veroeffentlicht", "zurueckgezogen", "abgelehnt"):
        print(f"refused: {s.fr_id()} is {s.data['state']}")
        return 1
    s.data["zenodo"] = {"record": int(record), "doi": doi}
    s.data.setdefault("history", []).append({"date": dt.date.today().isoformat(), "state": s.data.get("state"),
                                             "by": "fp reserve", "note": f"DOI {doi} reserved in Zenodo draft {record}"})
    save(s)
    print(f"reserved {doi} for {s.fr_id()} (Zenodo draft {record}); typeset and stamp with it, then certify")
    return 0


def cmd_publish(key: str, record: str | None) -> int:
    s = find(key)
    reasons = gate(s)
    z = s.data.get("zenodo") or {}
    if record and z.get("record") and int(record) != int(z["record"]):
        reasons.append(f"Zenodo record {record} is not the draft {z['record']} whose DOI the page prints")
    if reasons:
        print(f"refused: {s.fr_id()} may not be published")
        for r in reasons:
            print("  -", r)
        return 1
    c = certificate(s)
    s.data["state"] = "veroeffentlicht"
    s.data.setdefault("history", []).append({"date": dt.date.today().isoformat(), "state": "veroeffentlicht",
                                             "by": "fp publish", "note": f"certified (manifest {c['manifest_sha'][:12]}), "
                                                                         f"Zenodo record {z['record']}, {z['doi']}"})
    save(s)
    print(f"published {s.fr()} — Zenodo {z['record']}; the reading edition follows from `fp site`")
    return 0


def zenodo_metadata(s: Sub) -> dict:
    h, meta = house(), series_meta()
    sm = meta[s.series]
    sub_title = sm["subs"].get(s.sub, {}).get("title") if s.sub else None
    url = s.address(h)
    if not url:
        raise SystemExit(f"refused: {s.fr_id()} has no number in its series, so no reading address yet")
    return {"metadata": {
        "upload_type": "publication", "publication_type": "workingpaper" if s.series != "lectures" else "other",
        "title": s.data["title"],
        "creators": [{"name": ", ".join(reversed(a["name"].rsplit(" ", 1))), "orcid": a.get("orcid"),
                      "affiliation": (a.get("affiliation") or "").split(";")[0] or None} for a in s.data["authors"]],
        "description": (f"<p>Reading edition (counted): <a href=\"{url}\">{url}</a></p>"
                        f"<p>{sub_title or sm['title']}, No. {s.data.get('number')}. Published by {h['brand']}, "
                        f"a brand of {h['publisher']['name']}, under the Famulus Certificate {h['certificate']['version']} "
                        f"({h['certificate']['spec']}); the certificate folder is part of this record.</p>"
                        "<p>Use of AI tools: see the authorship record (AU) and the AI declaration of the certificate. "
                        "No model is an author of this text.</p>"),
        "access_right": "open", "license": "cc-by-nc-nd-4.0", "publisher": h["publisher"]["name"],
        "communities": [{"identifier": sm["zenodo_community"]}],
        "related_identifiers": [{"identifier": url, "relation": "isIdenticalTo", "resource_type": "publication"}],
        "journal_title": sm["title"], "journal_volume": sub_title, "journal_issue": str(s.data.get("number") or ""),
        "language": {"en": "eng", "de": "deu"}.get(s.data.get("language"), "eng"),
        "version": s.data.get("version"),
        "keywords": ["Famulus", "Famulus Certificate", sm["title"]] + ([sub_title] if sub_title else []),
        "prereserve_doi": True},
        # manifest.json also on its own, so the reader's browser can compare the page with it (Zenodo: CORS *)
        "files": ["index.html", "issue.pdf", "manifest.json", "certificate.zip", "source.zip"]}


def fetch(url: str, accept: str = "application/json") -> bytes:
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "famulus-publishing-site/1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def zenodo_files(rec: dict) -> dict[str, dict]:
    """The files of a record in either API form (legacy list or InvenioRDM entries)."""
    f = rec.get("files")
    if isinstance(f, dict):
        f = list((f.get("entries") or {}).values())
    return {x["key"]: {"md5": str(x.get("checksum", "")).removeprefix("md5:"), "size": x.get("size"),
                       "url": (x.get("links") or {}).get("self") or (x.get("links") or {}).get("content")}
            for x in f or []}


def place_from_zenodo(s: Sub, api: str, out: Path, h: dict) -> dict:
    """Fetch the record of a published issue, check it, place its page byte for byte. Fail closed."""
    rec_id = (s.data.get("zenodo") or {}).get("record")
    res = {"fr": s.fr(), "record": rec_id, "placed": False, "problems": []}
    if not rec_id:
        res["problems"].append("no Zenodo record")
        return res
    try:
        rec = json.loads(fetch(f"{api.rstrip('/')}/records/{rec_id}"))
    except Exception as e:  # noqa: BLE001
        res["problems"].append(f"record not readable: {e}")
        return res
    files = zenodo_files(rec)
    man = manifest(s)
    page_rel = man["editions"]["page"]
    want = {"index.html": man["files"][page_rel]}
    pdf_rel = (man.get("editions") or {}).get("print")
    if pdf_rel and pdf_rel in man["files"]:
        want["issue.pdf"] = man["files"][pdf_rel]
    url = s.address(h)
    if not url:
        res["problems"].append("no reading address")
        return res
    if "manifest.json" not in files:
        res["problems"].append("manifest.json not in the Zenodo record")
    else:
        zman = fetch(files["manifest.json"]["url"], "*/*")
        cert = s.folder / (s.data.get("certificate") or {}).get("folder", "certificate/")
        if sha(zman) != sha((cert / "manifest.json").read_bytes()):
            res["problems"].append("manifest.json on Zenodo is not the certificate's manifest")
    target = out / url.split("://", 1)[1].split("/", 1)[1]
    got = {}
    for name, cert_sha in want.items():
        if name not in files:
            res["problems"].append(f"{name} not in the Zenodo record")
            continue
        data = fetch(files[name]["url"], "*/*")
        if hashlib.md5(data).hexdigest() != files[name]["md5"]:  # noqa: S324 (Zenodo's own checksum)
            res["problems"].append(f"{name}: md5 differs from Zenodo's checksum")
        elif sha(data) != cert_sha:
            res["problems"].append(f"{name}: not the certified file (sha256 differs from the certificate)")
        else:
            got[name] = data
    if "index.html" in got:
        res["problems"] += stamp(got["index.html"].decode("utf-8", "replace"), (s.data.get("zenodo") or {}).get("doi"))
    if res["problems"]:
        return res
    target.mkdir(parents=True, exist_ok=True)
    for name, data in got.items():
        (target / name).write_bytes(data)          # byte for byte: the counted page is the archived, certified page
    (target / "record.json").write_text(json.dumps({
        "fr": s.fr(), "zenodo": rec_id, "doi": rec.get("doi"), "conceptdoi": rec.get("conceptdoi"),
        "latest": (rec.get("links") or {}).get("latest"), "sha256": {k: sha(v) for k, v in got.items()},
        "certificate_manifest": man.get("files", {}).get(page_rel), "page_in_manifest": page_rel,
        "manifest_url": files["manifest.json"]["url"]}, indent=1), encoding="utf-8")
    res.update(placed=True, path=str(target.relative_to(out)), doi=rec.get("doi"))
    return res


def index_page(title: str, rows: list[tuple[str, str, str]], h: dict) -> str:
    items = "\n".join(f'<li><a href="{html.escape(u)}">{html.escape(t)}</a> <span>{html.escape(n)}</span></li>'
                      for u, t, n in rows) or "<li>No issue is published yet.</li>"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<meta name="referrer" content="no-referrer-when-downgrade"><title>{html.escape(title)}</title>'
            '<style>body{font:17px/1.55 Georgia,serif;max-width:46rem;margin:3rem auto;padding:0 16px;color:#1b1b1b}'
            'h1{color:#002147;font-weight:normal}a{color:#002147}li{margin:.5rem 0}span{color:#7a6a2a;font-size:.85em}'
            f'footer{{border-top:2px solid #c8a22a;margin-top:3rem;padding-top:.6rem;font-size:13px}}</style></head><body>'
            f'<h1>{html.escape(title)}</h1><ul>{items}</ul><footer>{html.escape(h["brand"])} · '
            f'{html.escape(h["publisher"]["relation"])} · Only certified issues are published (Famulus Certificate '
            f'{html.escape(h["certificate"]["version"])}). Version of record: Zenodo.</footer>'
            '<script src="/_famulus/verify.js" defer></script></body></html>\n')


def not_found_page(h: dict) -> str:
    """GitHub Pages answers every unknown path with 404.html. Under /fr/ it is the static rerouter of fr: addresses
    (site/fr-route.js with the table site/fr/routes.json, written by famulus_reference.static_routes): the browser
    goes on to the reader of the object, as the resolver's ?open does. Elsewhere it says that the page does not exist."""
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<meta name="robots" content="noindex"><title>fr: address</title>'
            '<style>body{font:17px/1.55 Georgia,serif;max-width:46rem;margin:3rem auto;padding:0 16px;color:#1b1b1b}'
            'h1{color:#002147;font-weight:normal}a{color:#002147}</style></head><body>'
            '<h1 id="fr-head">This page does not exist</h1><p id="fr-route">'
            f'<a href="/">{html.escape(h["brand"])}</a></p>'
            '<script>if(location.pathname.indexOf("/fr/")===0){document.getElementById("fr-head").textContent='
            '"Resolving the fr: address";document.getElementById("fr-route").textContent="One moment.";}</script>'
            '<script src="/_famulus/fr-route.js"></script></body></html>\n')


def fr_table(out: Path, placed: list[tuple["Sub", str]], h: dict) -> int:
    """The rerouter's table with the house's own addresses added: each placed issue's fr: address → its reading page."""
    src = CODE / "site" / "fr" / "routes.json"
    t = json.loads(src.read_text(encoding="utf-8")) if src.is_file() else {"format": "famulus-fr-routes/1",
                                                                           "documents": {}, "resolver": None}
    base = h["reading_edition"]["base"].rstrip("/")
    t["publishing"] = {s.fr()[3:]: f"{base}/{path}/" for s, path in placed}
    (out / "fr").mkdir(exist_ok=True)
    (out / "fr" / "routes.json").write_text(json.dumps(t, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    shutil.copy2(CODE / "site" / "fr-route.js", out / "_famulus" / "fr-route.js")
    (out / "404.html").write_text(not_found_page(h), encoding="utf-8")
    return sum(len(v) for v in (t.get("documents") or {}).values())


def cmd_site(out: Path, api: str) -> int:
    h, meta = house(), series_meta()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    results, by_series, placed_subs = [], {}, []
    for s in submissions():
        if s.data.get("state") != "veroeffentlicht":
            continue
        reasons = gate(s)                        # checked again here: the site never shows what the gate refuses
        if reasons:
            results.append({"fr": s.fr(), "placed": False, "problems": reasons})
            continue
        r = place_from_zenodo(s, api, out, h)
        results.append(r)
        if r["placed"]:
            placed_subs.append((s, r["path"]))
            by_series.setdefault(s.series, []).append(("/" + r["path"], s.data["title"], f"No. {s.data['number']}"))
    pub = out                                   # the edition is the root of publishing.lettre.ai
    (pub / "CNAME").write_text(urlparse(h["reading_edition"]["base"]).netloc + "\n", encoding="utf-8")
    (pub / "_famulus").mkdir(exist_ok=True)
    shutil.copy2(Path(__file__).resolve().parents[1] / "site" / "verify.js", pub / "_famulus" / "verify.js")
    n_docs = fr_table(pub, placed_subs, h)
    (pub / "index.html").write_text(index_page(h["brand"], [(f"/{k}/", m["title"], "")
                                                             for k, m in meta.items()], h), encoding="utf-8")
    for k, m in meta.items():
        (pub / k).mkdir(exist_ok=True)
        (pub / k / "index.html").write_text(index_page(m["title"], by_series.get(k, []), h), encoding="utf-8")
    (pub / "catalog.json").write_text(json.dumps(catalog(published_only=True), ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    (out / "site-report.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    placed = sum(r["placed"] for r in results)
    for r in results:
        print(("placed " if r["placed"] else "NOT    ") + r["fr"] + ("" if r["placed"] else ": " + "; ".join(r["problems"])))
    print(f"{placed} of {len(results)} published issues placed from Zenodo into {out}; fr: rerouter with "
          f"{n_docs} document addresses and {len(placed_subs)} issue addresses")
    return 0 if placed == len(results) else 1


def cmd_context(key: str) -> int:
    s = find(key)
    h, meta = house(), series_meta()
    c = certificate(s)
    main = s.folder / "source" / (s.data.get("source") or {}).get("main", "")
    text = main.read_text(encoding="utf-8", errors="replace") if main.is_file() else "(no source text in the repository)"
    state = ("published and certified: citable" if s.data.get("state") == "veroeffentlicht" and c["state"] == "certified"
             else f"state {s.data.get('state')}, certificate {c['state']}: cite only as a submitted, uncertified text")
    print(f"# {s.data.get('title')}\n\n- Address: `{s.fr()}` (also `{s.fr_id()}`)\n- Cite as: {citation(s, h, meta)}\n"
          f"- Standing: {state}\n- Reading edition (counted): {s.url(h) or 'none'}\n\n---\n\n{text}")
    return 0


# What the public edition repository holds. Everything else (submissions not published, reviews, the policy drafts,
# the house catalogue) stays in the private house repository.
CODE = Path(__file__).resolve().parents[1]     # the tool's own repository (code); ROOT holds the data
PUBLIC = ["tools/fp.py", "tools/urheber.py", "checker", "site", "tests/conftest.py", "tests/test_fp.py",
          "tests/test_browser.py", "tests/vectors", "edition"]
# Keys of a series register that are public; plans (`planned`), holds and the house's own paths stay private.
SERIES_PUBLIC = ["slug", "title", "description", "issn", "zenodo_community", "numbering", "series"]
EDITION = CODE / "edition"                     # README and workflow of the public repository


def cmd_export(out: Path) -> int:
    """Mirror the public part into <out> (a clone of the edition repository): everything but .git is replaced."""
    out.mkdir(parents=True, exist_ok=True)
    for p in out.iterdir():
        if p.name != ".git":
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    ign = shutil.ignore_patterns("__pycache__", ".pytest_cache")
    for rel in PUBLIC:
        src, dst = CODE / rel, out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst, ignore=ign) if src.is_dir() else shutil.copy2(src, dst)
    shutil.copy2(EDITION / "README.md", out / "README.md")
    shutil.copy2(CODE / ".gitignore", out / ".gitignore")
    shutil.copy2(ROOT / "house.yaml", out / "house.yaml")
    (out / ".github" / "workflows").mkdir(parents=True)
    shutil.copy2(EDITION / "pages.yml", out / ".github" / "workflows" / "pages.yml")
    for f in sorted((ROOT / "series").rglob("series.yaml")):
        d = out / f.relative_to(ROOT)
        d.parent.mkdir(parents=True, exist_ok=True)
        reg = yaml.safe_load(f.read_text(encoding="utf-8"))
        d.write_text("# Series register of Famulus Publishing, public part (written by fp export).\n"
                     + yaml.safe_dump({k: reg[k] for k in SERIES_PUBLIC if k in reg}, allow_unicode=True,
                                      sort_keys=False, width=110), encoding="utf-8")
    n = 0
    for s in submissions():
        if s.published:                          # published = on Zenodo with sources and certificate: public already
            shutil.copytree(s.folder, out / s.folder.relative_to(ROOT), ignore=ign)
            n += 1
    leaked = [s.fr() for s in submissions() if not s.published and (out / s.folder.relative_to(ROOT)).exists()]
    if leaked:                                   # never: an unpublished submission in the public repository
        raise SystemExit("unpublished in the export: " + ", ".join(leaked))
    print(f"public edition repository written to {out}: {n} published submissions, "
          f"{len(list((out / 'series').rglob('series.yaml')))} series registers")
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "check":
        return cmd_check()
    if cmd == "status":
        return cmd_status("--json" in rest)
    if cmd == "catalog":
        return cmd_catalog()
    if cmd == "submit":
        return cmd_submit(rest)
    if cmd == "gate":
        return cmd_gate(rest[0])
    if cmd in ("publish", "reserve"):
        opt = {rest[i].lstrip("-"): rest[i + 1] for i in range(1, len(rest) - 1, 2)}
        if cmd == "reserve":
            return cmd_reserve(rest[0], opt["zenodo-record"], opt["doi"])
        return cmd_publish(rest[0], opt.get("zenodo-record"))
    if cmd == "zenodo-metadata":
        print(json.dumps(zenodo_metadata(find(rest[0])), ensure_ascii=False, indent=1))
        return 0
    if cmd == "site":
        api = rest[rest.index("--api") + 1] if "--api" in rest else house()["zenodo"]["api"]
        return cmd_site(Path(rest[0]).resolve(), api)
    if cmd == "context":
        return cmd_context(rest[0])
    if cmd == "export":
        return cmd_export(Path(rest[0]).resolve())
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
