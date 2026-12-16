"""Find where a text makes a language model its author (HARD RULE "no model is an author", publication rule P9).

A model is a helper without judgment of its own: it formulates, compiles texts and implements the author's
argumentative and inferential specifications. It is never author, co-author or Verfasser, and the head of a text names
no model; how a text came about is stated by its certificate (FC 1.0: AU, AI declaration).

This scanner is mechanical and calls no model. It finds two kinds of places:

* ``kopf``: a head field (author/authors/autor, thanks, byline, note, drafted_by, verfasst_von …) that names a model;
* ``satz``: a sentence in which a model name and a word of authorship stand together ("Claude drafted the text",
  "von Gemini verfasst", "co-authored with GPT").

A hit is a candidate. Whether it attributes authorship (and how to restate it) is judged by a reader; the scanner
never decides it. A sentence that *states the rule* ("a model is never author") is a hit, too, and is marked
``regel`` so the reader can pass it quickly.

    python3 tools/urheber.py <file-or-folder> ... [--json]
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

MODELL = re.compile(
    r"\b(claude(?:[- ](?:opus|sonnet|haiku|fable))?|anthropic|gemini(?:[- ]\d(?:\.\d)?)?(?:[- ](?:neon|hydrogen|carbon|"
    r"flash|pro))?|deepseek|kimi|chat-?gpt|gpt-?\d[\w.-]*|openai|opus \d(?:\.\d)?|sonnet \d(?:\.\d)?|qwen\d?|llama ?\d?|"
    r"mistral|inkling|copilot|cursor agent|codex)\b",
    re.I)
URHEBER = re.compile(
    r"\b(draft(?:ed|s)?|wrote|writ(?:ten|es)|author(?:ed|s|ship)?(?![’']s)|co-?author(?:ed|s)?|compos(?:ed|es)|ghost-?writ\w*|"
    r"verfass\w*|verfasser\w*|urheber\w*|geschrieben|schrieb|entw(?:orfen|arf)|mitautor\w*|autor(?:in|en|schaft)?|"
    # owner, 15 Dec 2026: no program appears as an actor in the making of a text — it neither drafts nor formulates
    r"formulat(?:ed|es|ing)?|formulier\w*|compil(?:ed|es)\s+(?:the\s+)?text)\b",
    re.I)
REGEL = re.compile(
    r"\b(never|nie|kein(?:e|en)?|no|not|nicht)\b[^.]{0,60}\b(author|autor|verfasser|co-?author|mitautor)", re.I)
KOPFFELD = re.compile(r"^(author|authors|autor|autoren|thanks|byline|note|drafted_by|written_by|verfasst_von|"
                      r"verfasser|urheber|ghostwriter|co_authors?)$", re.I)
TEXT = {".qmd", ".md", ".fam", ".typ", ".tex", ".yaml", ".yml", ".txt", ".html", ".rst"}
SKIP_DIRS = {"_site", "_build", "_freeze", "_archive", "archive", "node_modules", ".git", ".quarto", "leser",
             "revisionen", "backup", "backups", "_famulus", "__pycache__", "out"}
SATZ = re.compile(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ„\"“(*])|\n\s*\n")


@dataclass
class Fund:
    datei: str
    zeile: int
    art: str        # kopf | satz
    regel: bool     # the sentence states the rule rather than breaking it (reader confirms)
    text: str


def _front(text: str) -> tuple[str, int]:
    """The YAML front matter of a qmd/md/fam file and the line where the body starts."""
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end > 0:
            return text[4:end], text[:end + 4].count("\n") + 1
    return "", 0


def _kopf(path: Path, text: str) -> list[Fund]:
    out: list[Fund] = []
    front, _ = _front(text) if path.suffix in {".qmd", ".md", ".fam"} else (text if path.suffix in {".yaml", ".yml"}
                                                                             else "", 0)
    if not front:
        return out
    key_stack: list[tuple[int, str]] = []
    for nr, line in enumerate(front.splitlines(), start=2 if path.suffix != ".yaml" else 1):
        m = re.match(r"^(\s*)(?:-\s+)?([A-Za-z_][\w-]*)\s*:(.*)$", line)
        if m:
            ind, key, rest = len(m.group(1)), m.group(2), m.group(3)
            key_stack = [(i, k) for i, k in key_stack if i < ind] + [(ind, key)]
            keys = [k for _, k in key_stack]
            if any(KOPFFELD.match(k) for k in keys) and MODELL.search(rest):
                out.append(Fund(str(path), nr, "kopf", False, line.strip()[:300]))
        elif line.strip().startswith("- ") and any(KOPFFELD.match(k) for _, k in key_stack) and MODELL.search(line):
            out.append(Fund(str(path), nr, "kopf", False, line.strip()[:300]))
    return out


def _teile(text: str) -> list[str]:
    """Sentences; a run without a sentence break (a YAML block, a table) is cut into its lines, never skipped."""
    out = []
    for teil in SATZ.split(text):
        out += teil.splitlines() if len(teil) > 1200 else [teil]
    return out


def _saetze(path: Path, text: str) -> list[Fund]:
    out: list[Fund] = []
    pos = 0
    for teil in _teile(text):
        start = text.find(teil, pos)
        pos = max(pos, start)
        s = " ".join(teil.split())
        if not MODELL.search(s) or not URHEBER.search(s):
            continue
        # a model name only inside a model id or a path (gemini-4-neon-high in a config row) is still a hit: the reader
        # passes it; but code fences and URLs are left out
        if s.startswith(("```", "http")):
            continue
        out.append(Fund(str(path), text.count("\n", 0, max(start, 0)) + 1, "satz", bool(REGEL.search(s)), s[:400]))
    return out


def scan_file(path: Path) -> list[Fund]:
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    found = _kopf(path, text)
    kopf_zeilen = {f.zeile for f in found}
    found += [f for f in _saetze(path, text) if f.zeile not in kopf_zeilen]
    return found


def files(roots: list[Path]) -> list[Path]:
    out: list[Path] = []
    for root in roots:
        if root.is_file():
            out.append(root)
            continue
        for f in sorted(root.rglob("*")):
            if f.is_file() and f.suffix in TEXT and not (set(f.relative_to(root).parts[:-1]) & SKIP_DIRS):
                # a .typ beside a .qmd of the same stem is the qmd's build output
                if f.suffix == ".typ" and f.with_suffix(".qmd").exists():
                    continue
                if ".vor-" in f.name or f.name.endswith((".bak", ".orig")):
                    continue
                out.append(f)
    return out


def scan(roots: list[Path]) -> list[Fund]:
    return [x for f in files(roots) for x in scan_file(f)]


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    roots = [Path(a) for a in argv if not a.startswith("--")]
    found = scan(roots)
    if as_json:
        print(json.dumps([asdict(f) for f in found], ensure_ascii=False, indent=1))
    else:
        for f in found:
            print(f"{f.datei}:{f.zeile}: [{f.art}{' · regel' if f.regel else ''}] {f.text}")
        print(f"{len(found)} Stellen in {len({f.datei for f in found})} Dateien", file=sys.stderr)
    return 1 if any(not f.regel for f in found) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
