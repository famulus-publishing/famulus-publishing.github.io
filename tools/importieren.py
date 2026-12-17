"""Take the papers of the four series registers into the repository as submissions (once; rerun = only what is new).

    python3 tools/importieren.py [--dry]

Reads publication/famulus-lettre/series.yaml (Famulus Expertise and its sub-series), famulus-fundamentals,
famulus-platform and famulus-lectures. For every issue it writes series/<series>[/<sub>]/<id>/submission.yaml and a
snapshot of the source in source/ (text, bibliography, figures; build outputs and archives are left out; a file over
the size limit is listed with its hash as `omitted`, never silently dropped). Nothing is certified by importing: the
state is what the register says, mapped to the house states (published → vor_regel, everything else → eingereicht).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import shutil
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parents[1]
PUB = HERE.parent
PAPERS = PUB / "arxiv" / "papers"
OWNER = {"name": "Gerd Graßhoff", "orcid": "0000-0002-4450-357X",
         "affiliation": "Humboldt-Universität zu Berlin; Forschungsinstitut des Deutschen Museums, München"}
SKIP_DIRS = {"_site", "_build", "_freeze", "_archive", "archive", "node_modules", ".git", ".quarto", "leser",
             "revisionen", "revision", "backup", "backups", "_famulus", "__pycache__", "_laeufe", "_stamp-preview",
             "sicherung", "konsultation", "_tabellen", "out", "lektor", "lektorat", ".famulus"}
KEEP = {".qmd", ".md", ".fam", ".bib", ".yaml", ".yml", ".csl", ".json", ".png", ".jpg", ".jpeg", ".svg", ".gif",
        ".webp", ".csv", ".tsv", ".typ", ".lua", ".txt"}
MAX_FILE = 4 * 1024 * 1024
MAX_TOTAL = 40 * 1024 * 1024
SUB = {"sonnenuhren": "sundials"}           # folder name in the house: English, as the sub-series title says


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def snapshot(src_dir: Path, main: Path, dst: Path, dry: bool) -> dict:
    files, omitted, total = {}, [], 0
    stem = main.stem
    cand = []
    for f in sorted(src_dir.rglob("*")):
        rel = f.relative_to(src_dir)
        if not f.is_file() or set(rel.parts[:-1]) & SKIP_DIRS or f.name.startswith("."):
            continue
        if f.suffix not in KEEP:
            continue
        if f.suffix == ".typ" and f.with_suffix(".qmd").exists():     # build output of the qmd
            continue
        if f.parent == src_dir and f.stem == stem and f.suffix in {".html", ".pdf", ".tex"}:
            continue
        cand.append((rel, f))
    # the main source first, then the rest by size: what does not fit is listed, never dropped silently
    cand.sort(key=lambda x: (x[1] != main, x[1].stat().st_size))
    for rel, f in cand:
        size = f.stat().st_size
        if size > MAX_FILE or total + size > MAX_TOTAL:
            omitted.append({"path": rel.as_posix(), "bytes": size, "sha256": sha(f),
                            "reason": "over the size limit of the snapshot; stays at the origin"})
            continue
        total += size
        files[rel.as_posix()] = sha(f)
        if not dry:
            t = dst / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)
    return {"files": files, "omitted": omitted, "bytes": total}


def front(p: Path) -> dict:
    t = p.read_text(encoding="utf-8", errors="replace")
    if t.startswith("---\n"):
        end = t.find("\n---", 4)
        try:
            return yaml.safe_load(t[4:end]) or {}
        except yaml.YAMLError:
            return {}
    return {}


def title_of(fm: dict, row: dict) -> str:
    t = row.get("title") or fm.get("title") or row.get("id")
    return " ".join(str(t).split())


def write(folder: Path, sub: dict, dry: bool) -> None:
    if dry:
        return
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "submission.yaml").write_text(
        "# A submission to Famulus Publishing. Written by tools/fp.py and tools/importieren.py; the certification state\n"
        "# is never written here (fc_check computes it from certificate/).\n"
        + yaml.safe_dump(sub, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")


def submission(series: str, subs: str | None, row: dict, main: Path, url: str | None, register: str) -> dict:
    fm = front(main) if main.suffix in {".qmd", ".fam", ".md"} and main.exists() else {}
    published = row.get("status") in ("published", "revised", "veroeffentlicht")
    today = dt.date.today().isoformat()
    return {
        "id": row["id"], "series": series, "sub": subs, "number": row.get("number"),
        "title": title_of(fm, row), "authors": [OWNER],
        "language": row.get("lang") or fm.get("lang") or "en",
        "version": str(row.get("version") or "1.0"),
        "date": str(row["date"]) if row.get("date") else None,
        "state": "vor_regel" if published else "eingereicht",
        "history": [{"date": today, "state": "vor_regel" if published else "eingereicht", "by": "tools/importieren.py",
                     "note": f"taken over from {register} (status there: {row.get('status')})"}],
        "source": {"origin": str(main.relative_to(PUB.parent)) if main.exists() else None, "main": main.name},
        "certificate": {"folder": "certificate/"},
        "edition": {"page": None, "print": None},
        "reading_url": url if published else None,
        "zenodo": {"record": None, "doi": row.get("doi")},
        "arxiv_id": row.get("arxiv_id"),
        "metis": row.get("metis"),
    }


def main(argv: list[str]) -> int:
    dry = "--dry" in argv
    n, total, gaps = 0, 0, []
    jobs = []
    lettre = yaml.safe_load((PUB / "famulus-lettre/series.yaml").read_text())
    for s in lettre["series"]:
        land = s["landing"]
        for row in s.get("issues") or []:
            proj = PUB / "famulus-lettre" / row["project"]
            main_f = next(iter(sorted(proj.glob("*.fam"))), proj / "missing.fam")
            url = f"https://famulus.lettre.ai/{land}/lettre/{row['number']}/"
            jobs.append(("expertise", SUB.get(land, land), row, proj, main_f, url, "famulus-lettre/series.yaml"))
    for ser in ("fundamentals", "platform"):
        reg = yaml.safe_load((PUB / f"famulus-{ser}/series.yaml").read_text())
        for row in reg["issues"]:
            if row.get("paper"):
                main_f = PAPERS / row["paper"]
            else:
                main_f = PUB.parent / row.get("source", "missing")
            url = f"{reg['url'].rstrip('/')}/{row['number']}/"
            jobs.append((ser, None, row, main_f.parent, main_f, url, f"famulus-{ser}/series.yaml"))
    lec = yaml.safe_load((PUB / "famulus-lectures/series.yaml").read_text())
    for row in lec["issues"]:
        d = PUB / "famulus-lectures/issues" / str(row["number"])
        main_f = next(iter(sorted(d.rglob("manuskript.qmd"))), d / "missing.qmd")
        jobs.append(("lectures", None, row, d, main_f, f"{lec['url'].rstrip('/')}/{row['number']}/",
                     "famulus-lectures/series.yaml"))
    for ser, subs, row, src_dir, main_f, url, register in jobs:
        folder = HERE / "series" / ser / (subs or "") / row["id"]
        if (folder / "submission.yaml").exists():
            continue
        sub = submission(ser, subs, row, main_f, url, register)
        if not main_f.exists():
            gaps.append(f"{ser}/{subs or '-'}/{row['id']}: no source file found ({main_f})")
            sub["source"]["gap"] = "no source file found at the origin"
        else:
            snap = snapshot(src_dir, main_f, folder / "source", dry)
            sub["source"].update(files=snap["files"], omitted=snap["omitted"])
            total += snap["bytes"]
        write(folder, sub, dry)
        n += 1
    print(f"{n} submissions {'would be ' if dry else ''}written, snapshot {total / 1e6:.1f} MB")
    for g in gaps:
        print("GAP", g)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
