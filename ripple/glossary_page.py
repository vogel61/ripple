"""The glossary page at `/glossary` (issue #226; translated in issue #241).

The operator asked for a word they can reach from the header, next to the
language selector, because the manual is English and a first-time reader needs
the vocabulary in the same moment they pick their language. The page is served
by RIPPLE, not linked off-site: a link to a file that may not exist on the
operator's disk is a promise the page cannot keep.

**English stays the source.** The entries live in `docs/glossary.json`; this
page renders that file, and `tools/pdf_manual.py` generates §10 of the manual
from it, so the page and the printed manual cannot drift. A translation lives
beside it in `docs/glossary.<lang>.json` — keyed by the English `term`, one file
per language — and the page renders it when the request asks for that language.
`see` is not translated: the English words are the graph, and every reference is
printed as the *target entry's* term in the same language, so the link and the
heading it lands on always say the same word.

**A missing translation is named, not hidden.** If a language has no file, or a
file is short one entry, that entry keeps the English text and carries a marker,
and one sentence above the list gives the number. Silently serving English under
a German heading is the failure this page exists to avoid.

**No build step, no CDN** (FA-22): one style sheet, `/static/dashboard.css`,
plus a handful of rules for the entries in this file. The heading, the note, the
missing-translation sentence and the footer count come from the message
catalog, in the language the request asks for (`?lang=de`, then
`Accept-Language`).
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

from .dashboard import _asset_version

#: The one English file both consumers read. In a checkout it is next to the
#: manual; a wheel carries it as a data file (`pyproject.toml`, `share/ripple`),
#: because `docs/` is not part of the import package and a page that 500s after
#: `pip install` would be worse than no page.
ENTRIES_NAME = "glossary.json"
TRANSLATION_NAME = "glossary.%s.json"
DATA_FILE = ("share", "ripple")

CATALOG_DIR = Path(__file__).with_name("static") / "i18n"

#: The file a translation names as its origin. Checked on load, so a translation
#: cannot quietly claim a different source.
SOURCE_NAME = "docs/glossary.json"


# ── the data ────────────────────────────────────────────────────────────────

def _candidates(name: str) -> tuple[Path, ...]:
    """`docs/<name>` in a checkout, `share/ripple/<name>` in a wheel."""
    return (Path(__file__).resolve().parent.parent / "docs" / name,
            Path(sys.prefix).joinpath(*DATA_FILE, name))


def glossary_path() -> Path:
    """`docs/glossary.json` in a checkout, the installed data file in a wheel."""
    for candidate in _candidates(ENTRIES_NAME):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "%s not found — looked in %s" % (ENTRIES_NAME,
                                         ", ".join(str(p) for p in _candidates(ENTRIES_NAME))))


def translation_path(lang: str) -> Path | None:
    """`docs/glossary.<lang>.json`, or `None` when the language has no file.

    `en` is never a translation: English is the source, and a file for it would
    be a second copy of the source.
    """
    if lang == "en":
        return None
    for candidate in _candidates(TRANSLATION_NAME % lang):
        if candidate.is_file():
            return candidate
    return None


def load_entries() -> list[dict]:
    """The entries, in the manual's order: `{"term", "body", "see"}`.

    Validated on the way out: a `see` target that is not itself a term is a
    link to nowhere, and a page that renders it is a page with a dead anchor.
    """
    entries = json.loads(glossary_path().read_text(encoding="utf-8"))
    terms = {entry["term"] for entry in entries}
    for entry in entries:
        for key in ("term", "body", "see"):
            if key not in entry:
                raise ValueError("%s: entry without %r: %r" % (ENTRIES_NAME, key, entry))
        for target in entry["see"]:
            if target not in terms:
                raise ValueError("%s: %r refers to %r, which is not a term"
                                 % (ENTRIES_NAME, entry["term"], target))
    return entries


def load_translation(lang: str) -> dict[str, dict] | None:
    """The translated entries of `lang`, or `None` when there is no file.

    The keys are the English terms — that is what makes a missing entry visible
    as a missing key rather than as an empty string. An unknown key is an error:
    a term invented in a translation would be rendered nowhere and would hide
    the entry it was meant to translate.
    """
    path = translation_path(lang)
    if path is None:
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("%s: not a JSON object" % path.name)
    if payload.get("lang") != lang:
        raise ValueError("%s: lang is %r, not %r" % (path.name, payload.get("lang"), lang))
    if payload.get("source") != SOURCE_NAME:
        raise ValueError("%s: source is %r, not %r"
                         % (path.name, payload.get("source"), SOURCE_NAME))
    entries = payload.get("entries")
    if not isinstance(entries, dict):
        raise ValueError("%s: entries is not an object" % path.name)

    terms = {entry["term"] for entry in load_entries()}
    unknown = sorted(set(entries) - terms)
    if unknown:
        raise ValueError("%s: %r is not a term of %s" % (path.name, unknown[0], ENTRIES_NAME))
    for key, value in entries.items():
        if not isinstance(value, dict):
            raise ValueError("%s: entry %r is not an object" % (path.name, key))
        for field in ("term", "body"):
            text = value.get(field)
            if not isinstance(text, str) or not text.strip():
                raise ValueError("%s: entry %r has no %s" % (path.name, key, field))
    return entries


def slug(term: str) -> str:
    """The anchor of a term: `Series (tachograph)` → `series-tachograph`.

    Built from the English term even on a translated page: the anchor is the
    entry's identity, and a language switch must not move a link.
    """
    return re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")


# ── the language ────────────────────────────────────────────────────────────

def languages() -> tuple[str, ...]:
    """Every catalog on disk — the same walk `tests/test_i18n.py` does."""
    return tuple(sorted(path.stem for path in CATALOG_DIR.glob("*.json")))


def pick_language(*candidates: str | None) -> str:
    """The first supported language among `?lang=`, then `Accept-Language`.

    `de-AT` counts as `de`, and a candidate nobody translated is skipped rather
    than rendering an empty page — the same rule as `dashboard.js`, one layer
    further down. English is the fallback, because the entries are English.
    """
    supported = languages()
    for raw in candidates:
        for part in str(raw or "").split(","):
            code = part.split(";")[0].strip().lower().replace("_", "-")
            if not code:
                continue
            base = code.split("-")[0]
            if base in supported:
                return base
    return "en"


def catalog(lang: str) -> dict:
    """The messages of one language, English for anything it does not carry."""
    def read(code: str) -> dict:
        path = CATALOG_DIR / ("%s.json" % code)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    messages = read("en")
    if lang != "en":
        messages = dict(messages, **read(lang))
    return messages


def _say(messages: dict, key: str, **fields) -> str:
    """One catalog sentence with its placeholders filled, or "" if absent."""
    text = messages.get(key, "")
    try:
        return text.format(**fields)
    except (KeyError, IndexError, ValueError):
        return text


# ── the page ────────────────────────────────────────────────────────────────

def _inline(text: str) -> str:
    """The body as HTML: `code` and **bold** survive, the rest is escaped.

    The bodies are the manual's prose, so they carry the manual's Markdown. Two
    forms are enough for them — a backticked name (`spill_threshold`) and a
    bold cross-reference (`**Slot**`) — and neither may be lost, or the page
    would show the punctuation instead of the emphasis.
    """
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    return out


def render_glossary_page(lang: str = "en") -> str:
    """The whole page: the catalog's heading and note, then every entry."""
    entries = load_entries()
    messages = catalog(lang)
    translated = load_translation(lang) or {}
    title = messages.get("glossary.title", "Glossary")
    note = messages.get("glossary.note", "")
    version = _asset_version()

    def head_of(term: str) -> str:
        """The term as this language prints it — translated, or English."""
        return translated[term]["term"] if term in translated else term

    def body_of(entry: dict) -> str:
        return translated[entry["term"]]["body"] if entry["term"] in translated else entry["body"]

    missing = set() if lang == "en" else {
        entry["term"] for entry in entries if entry["term"] not in translated}
    hint = ""
    if missing:
        sentence = _say(messages, "glossary.untranslated",
                        n=len(missing), total=len(entries))
        hint = '    <p class="hint gnote untranslated-note">%s</p>\n' % html.escape(
            sentence, quote=False)

    mark = messages.get("glossary.untranslated_mark", "not translated")
    blocks = []
    for entry in entries:
        see = "".join(
            '<li><a href="#%s">%s</a></li>' % (slug(target),
                                               html.escape(head_of(target), quote=False))
            for target in entry["see"])
        marker = ""
        if entry["term"] in missing:
            marker = ' <span class="untranslated-mark">%s</span>' % html.escape(
                mark, quote=False)
        blocks.append(
            '    <section class="gentry">\n'
            '      <h2 id="%s">%s%s</h2>\n'
            '      <p>%s</p>\n'
            '      <ul class="see">%s</ul>\n'
            '    </section>' % (slug(entry["term"]),
                                 html.escape(head_of(entry["term"]), quote=False),
                                 marker, _inline(body_of(entry)), see))
    body = "\n".join(blocks)
    count = _say(messages, "glossary.count", n=len(entries)) or "%d terms" % len(entries)

    return """<!DOCTYPE html>
<html lang="%(lang)s">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RIPPLE — %(title)s</title>
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="icon" href="/static/favicon.ico" sizes="32x32">
<link rel="stylesheet" href="/static/dashboard.css?v=%(version)s">
<style>
  /* Nur was diese Seite braucht: die Tokens, der Kopf und der Fuss kommen aus
     dashboard.css, damit die Seite neben der Karte wie dieselbe Seite aussieht. */
  .gentry{margin-top:var(--s5);max-width:78ch}
  .gentry h2{margin:0;font-size:var(--t-l);font-weight:600;color:var(--fg);
             letter-spacing:-.005em;scroll-margin-top:var(--s5)}
  .gentry p{margin:6px 0 0;color:var(--fg-2);font-size:var(--t-s);line-height:1.55}
  .gentry code{font-family:ui-monospace,Menlo,monospace;font-size:var(--t-xs);
               color:var(--fg);background:var(--surface-2);border:1px solid var(--line-2);
               border-radius:4px;padding:0 4px}
  .gentry strong{color:var(--fg);font-weight:600}
  .untranslated-mark{font-size:var(--t-xs);font-weight:400;color:var(--fg-3);
                     border:1px solid var(--line-2);border-radius:4px;
                     padding:1px 5px;vertical-align:middle;white-space:nowrap}
  .untranslated-note{color:var(--fg-3)}
  .see{display:flex;flex-wrap:wrap;gap:0 var(--s4);margin:6px 0 0;padding:0;
       list-style:none;font-size:var(--t-xs)}
  .see li::before{content:"→ ";color:var(--fg-3)}
  .see a{color:var(--accent);text-decoration:none;border-bottom:1px dotted var(--accent-dim)}
  .see a:hover{color:var(--fg);border-bottom-color:var(--fg-3)}
  .gnote{margin:0 0 var(--s2);max-width:78ch}
</style>
</head>
<body>
<div class="wrap">

  <header class="masthead">
    <div>
      <h1>RIPPLE</h1>
      <p class="tagline">%(title)s</p>
    </div>
    <div class="snapshot">
      <a class="gloss" href="/">← dashboard</a>
    </div>
  </header>

  <main>
    <p class="hint gnote">%(note)s</p>
%(hint)s%(body)s
  </main>

  <footer>
    <span>%(count)s · <code>docs/glossary.json</code></span>
    <span><a href="/">← dashboard</a></span>
  </footer>
</div>
</body>
</html>
""" % {"lang": lang, "title": html.escape(title, quote=False),
       "note": html.escape(note, quote=False), "version": version,
       "hint": hint, "body": body, "count": html.escape(count, quote=False)}
