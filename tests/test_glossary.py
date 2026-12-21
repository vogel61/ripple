"""The glossary (issue #226): one file, two readers, one button.

The operator asked for three things that only work together, so the tests are
grouped the same way:

* **The button** — in the header, left of the language selector, labelled from
  the catalog, so a language switch redraws it without a reload. A button that
  sits in the wrong place or keeps the English word while the page speaks German
  is the failure this issue exists to avoid.
* **The page** — `GET /glossary` answers 200, carries every term from
  `docs/glossary.json`, and every cross-reference it prints is an anchor that
  exists. A `see` target that is not a term is a link to nowhere.
* **One source** — the manual's §10 and the JSON are the same entries, and
  `tools/pdf_manual.py` generates the section from the JSON before pandoc runs.
  Two hand-kept copies would drift within a release; this file is what notices.
* **The translations** (#241) — one `docs/glossary.<lang>.json` per language,
  keyed by the English term, with every entry, the catalog's own word as the
  head, and every backticked token intact. A language or an entry that is
  missing is named on the page, never silently served as English.

The shell tests read `render_dashboard()` as text, the way `tests/test_dashboard.py`
does: the layout is CSS, and the DOM stub has no layout engine.
"""

from __future__ import annotations

import html
import json
import pathlib
import re
import sys

import pytest
from fastapi.testclient import TestClient

from ripple.dashboard import render_dashboard
from ripple.glossary_page import (languages, load_entries, load_translation,
                                  pick_language, render_glossary_page, slug,
                                  translation_path)
from ripple.proxy import Ripple

from tests.support import closed_port, host_config, make_config

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
I18N = ROOT / "ripple" / "static" / "i18n"
MANUAL = DOCS / "manual-en.md"
GLOSSARY = DOCS / "glossary.json"

sys.path.insert(0, str(ROOT))


# -- the data ---------------------------------------------------------------
@pytest.fixture(scope="module")
def entries() -> list[dict]:
    return load_entries()


@pytest.fixture(scope="module")
def page() -> str:
    return render_dashboard()


@pytest.fixture(scope="module")
def client():
    """The real app: the route is what the operator clicks, not a helper.

    No `with` — the lifespan starts the fleet and the probes, and nothing here
    touches a node. `/glossary` reads a file and writes nothing.
    """
    cfg = make_config([host_config("alpha", "http://127.0.0.1:%d" % closed_port())])
    return TestClient(Ripple(cfg).app)


def manual_entries() -> list[tuple[str, str]]:
    """§10's `(term, body)` pairs as the manual writes them, whitespace normalised."""
    text = MANUAL.read_text(encoding="utf-8")
    start = text.index("## 10. Glossary")
    end = text.index("\n---\n", start)
    found = []
    for paragraph in text[start:end].split("\n\n"):
        match = re.match(r"\*\*(.+?)\.\*\*\s+(.*)\Z", paragraph, re.S)
        if match:
            found.append((match.group(1), " ".join(match.group(2).split())))
    return found


def test_the_resident_size_entry_names_the_plan_its_sources_and_the_gap(entries):
    """Issue #320: the glossary word for the planned resident bytes.

    The definition is oMLX's own admission number, the three sources are named,
    and `size_uncertain` is the expert-offload/hy4 gap where the full estimate
    stays the value.
    """
    entry = next(e for e in entries if e["term"] == "resident_size")
    body = entry["body"]
    assert "plans to hold resident" in body
    assert "admission compares" in body
    for source in ("`runtime`", "`offload`", "`estimate`"):
        assert source in body, source
    assert "`size_uncertain`" in body
    assert "expert offload on a family without a table" in body
    assert "hy4 Engram" in body
    assert "full estimate" in body


def test_the_manual_section_and_the_json_are_the_same_entries(entries):
    """The manual's §10 is the JSON, word for word.

    Whitespace is normalised because the manual wraps at 78 columns and the JSON
    keeps one line per body — the same sentence, two shapes. Everything else has
    to match: a term renamed in one place, a paragraph edited in the other, or an
    entry that exists in only one of them fails here.
    """
    assert manual_entries() == [(entry["term"], " ".join(entry["body"].split()))
                                for entry in entries]


def test_every_cross_reference_is_itself_a_term(entries):
    """A `see` target that is not a term is a link to nowhere."""
    terms = {entry["term"] for entry in entries}
    for entry in entries:
        for target in entry["see"]:
            assert target in terms, (entry["term"], target)
        assert entry["see"], entry["term"]          # an entry with no neighbour is suspect


def test_the_glossary_has_one_file_and_the_manual_uses_it():
    """`docs/glossary.json` is the only copy — a second one is the drift.

    The PDF tool reads the same path, so this asserts the pairing rather than
    trusting that two constants were typed the same.
    """
    from tools import pdf_manual

    assert pdf_manual.GLOSSARY == GLOSSARY
    assert GLOSSARY.is_file()
    assert json.loads(GLOSSARY.read_text(encoding="utf-8")), "an empty glossary"


# -- the page ---------------------------------------------------------------
def test_the_page_answers_200_and_carries_every_term(client, entries):
    """Acceptance 1: `curl /glossary` is 200 and names every term."""
    response = client.get("/glossary")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    for entry in entries:
        assert entry["term"] in body, entry["term"]
    # one `<h2>` per term, in the manual's order
    assert re.findall(r'<h2 id="[^"]+">([^<]+)</h2>', body) == [e["term"] for e in entries]


def test_every_cross_reference_on_the_page_is_an_anchor_that_exists(client, entries):
    """The `see` list is rendered as links; each has to land on its term."""
    body = client.get("/glossary").text
    anchors = set(re.findall(r'<h2 id="([^"]+)"', body))
    targets = set(re.findall(r'<li><a href="#([^"]+)"', body))
    assert targets, "the page renders no cross-references at all"
    assert targets <= anchors, sorted(targets - anchors)
    # the slug is stable: `Series (tachograph)` → `series-tachograph`
    assert slug("Series (tachograph)") == "series-tachograph"
    assert {slug(e["term"]) for e in entries} == anchors


def test_the_page_speaks_the_language_it_is_asked_for(client):
    """The heading, the note and the entries come from the language's sources.

    `?lang=` is what the header's button carries (the dashboard's choice lives in
    `localStorage`, which the server cannot see); `Accept-Language` is the answer
    for a browser that arrives without one. Since #241 the entries follow the
    language too — the English body of an entry must not stand under a German
    heading.
    """
    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    de_glossary = json.loads((DOCS / "glossary.de.json").read_text(encoding="utf-8"))
    english = load_entries()

    german = client.get("/glossary?lang=de").text
    assert de["glossary.title"] in german and de["glossary.note"] in german
    assert en["glossary.note"] not in german
    assert '<html lang="de">' in german
    assert de_glossary["entries"]["Fleet"]["body"] in german
    assert english[0]["body"] not in german

    english_page = client.get("/glossary?lang=en").text
    assert en["glossary.note"] in english_page and '<html lang="en">' in english_page
    assert english[0]["body"] in english_page

    # the header the browser sends, for a request that carries no `?lang=`
    header = client.get("/glossary", headers={"Accept-Language": "de-AT,de;q=0.9,en;q=0.5"})
    assert de["glossary.title"] in header.text
    # and an unsupported language is English, not an empty page
    assert en["glossary.note"] in client.get("/glossary?lang=ja").text


def test_the_page_links_back_to_the_dashboard(client):
    """The operator came from the card; the page has to lead back to it."""
    body = client.get("/glossary").text
    assert '<a class="gloss" href="/">← dashboard</a>' in body


def test_pick_language_prefers_the_query_and_understands_region_tags():
    assert pick_language("de-AT", "en-GB") == "de"
    assert pick_language(None, "fr-CH, fr;q=0.9") == "fr"
    assert pick_language("xx", None) == "en"
    assert set(languages()) == {path.stem for path in I18N.glob("*.json")}


# -- the button -------------------------------------------------------------
def test_the_header_has_the_button_immediately_before_the_language_selector(page):
    """Acceptance 2, the placement: left of `#langSel`, inside the masthead.

    The button is a link, not a script: it works with JavaScript off, and the
    only thing the script adds is the language in the `href`.
    """
    head = page[:page.index("</header>")]
    button = head.index('id="glossLink"')
    selector = head.index('id="langSel"')
    assert button < selector, "the button is not left of the language selector"
    assert 'href="/glossary"' in head
    assert 'data-i18n="app.glossary"' in head
    assert 'data-i18n-aria="app.glossary"' in head      # a label, not just a word
    # The tag itself, not the comment above it (which names what is *not* here).
    tag = head[head.rindex("<a", 0, button):head.index(">", button) + 1]
    assert 'target="_blank"' not in tag                  # the page has a way back
    assert "noopener" not in tag


def test_the_button_is_styled_like_the_language_selector():
    """One control group: same type size, same border, same hover."""
    css = (ROOT / "ripple" / "static" / "dashboard.css").read_text(encoding="utf-8")
    gloss = re.search(r"\n  \.gloss\{([^}]*)\}", css)
    select = re.search(r"\n  \.lang select\{([^}]*)\}", css)
    assert gloss and select, "the style rules are gone"
    for token in ("font-size:var(--t-xs)", "border:1px solid var(--line-2)",
                  "border-radius:6px", "background:var(--surface-2)"):
        assert token in gloss.group(1), token
        assert token in select.group(1), token
    assert ".gloss:hover" in css and ".lang select:hover" in css
    # and the page reuses the dashboard's style sheet rather than a second one
    assert "/static/dashboard.css" in render_glossary_page("en")


def test_the_button_label_follows_the_catalog(tmp_path):
    """Acceptance 2, the label: it changes with the language, without a reload.

    Measured on the real `dashboard.js` under the DOM stub of `tests/test_i18n.py`
    (`fillShell()` is what redraws the header on a switch), not on the catalog
    alone — a `data-i18n` that no longer matches the script's fill would pass the
    catalog check and leave the button English.
    """
    from tests.test_i18n import _run

    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    assert de["app.glossary"] != en["app.glossary"]

    german = _run(tmp_path, languages=["de-AT"])
    assert german["shell"]["glossary"] == de["app.glossary"]
    assert german["after_switch"]["shell_glossary"] == en["app.glossary"]
    english = _run(tmp_path, languages=["en-GB"])
    assert english["shell"]["glossary"] == en["app.glossary"]
    assert english["after_switch"]["shell_glossary"] == de["app.glossary"]


# -- the catalogs -----------------------------------------------------------
def test_every_catalog_carries_the_glossary_label():
    """Acceptance 3: 16 catalogs, one label each, the English word in brackets.

    The rule is the operator's: a reader who has just picked a language sees, in
    the same moment, how to learn the vocabulary — so the language's own word
    comes first and `(Glossary)` follows it. English is the exception, because
    there the word *is* English.
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [path.name for path in paths]
    for path in paths:
        catalog = json.loads(path.read_text(encoding="utf-8"))
        label = catalog["app.glossary"]
        assert label.strip(), path.name
        assert catalog["glossary.title"].strip(), path.name
        assert catalog["glossary.note"].strip(), path.name
        if path.stem == "en":
            assert label == "Glossary", label
        else:
            assert label.endswith(" (Glossary)"), (path.name, label)
            assert label != " (Glossary)", path.name


def test_the_label_is_not_an_english_copy_in_german_and_three_others():
    """Spot checks on the four labels the issue names, so a copy-paste fails."""
    labels = {code: json.loads((I18N / ("%s.json" % code)).read_text(encoding="utf-8"))
              ["app.glossary"] for code in ("de", "tr", "fr", "it", "ru", "zh")}
    assert labels["de"] == "Glossar (Glossary)"
    assert labels["tr"] == "Sözlük (Glossary)"
    assert labels["fr"] == "Glossaire (Glossary)"
    assert labels["it"] == "Glossario (Glossary)"
    assert labels["ru"] == "Глоссарий (Glossary)"
    assert labels["zh"] == "术语表 (Glossary)"


# -- the manual -------------------------------------------------------------
def test_the_pdf_tool_generates_the_section_from_the_json(entries):
    """Acceptance 4: the manual's §10 is produced, not typed twice.

    `splice_glossary()` is what the build runs before pandoc; this asserts the
    block it produces is the section the manual holds (whitespace normalised, as
    the manual wraps and the JSON does not), and that the heading and the intro
    line — the chapter's own prose — survive.
    """
    from tools import pdf_manual

    markdown = MANUAL.read_text(encoding="utf-8")
    spliced = pdf_manual.splice_glossary(markdown, entries)
    assert " ".join(spliced.split()) == " ".join(markdown.split())
    assert "## 10. Glossary" in spliced
    assert "The words the dashboard uses, one meaning each" in spliced
    assert "---" in spliced.split("## 10. Glossary")[1]

    block = pdf_manual.glossary_markdown(entries)
    assert block.strip(), "an empty §10 would delete the glossary from the manual"
    for entry in entries:
        assert entry["term"] in block


def test_the_pdf_tool_refuses_an_empty_glossary():
    """The assert has teeth: an empty JSON must stop the build, not print §10 empty."""
    from tools import pdf_manual

    with pytest.raises(AssertionError):
        pdf_manual.glossary_markdown([])


def test_a_manual_without_the_heading_stops_the_build():
    """Guessing where §10 ends is how half a chapter gets deleted."""
    from tools import pdf_manual

    with pytest.raises(SystemExit):
        pdf_manual.splice_glossary("# RIPPLE — no glossary here\n")


def same_word(head: str, label: str) -> bool:
    """The head is the catalog's word — or its singular, which is the head's form.

    A glossary entry names one thing; a column header counts many. `Nodo` against
    `Nodos`, `Richiesta` against `Richieste`, `Düğüm` against `Düğümler` are the
    same vocabulary in two grammatical numbers, and demanding the plural would
    make the glossary read wrong without preventing any drift. Two *different*
    words for one concept — the drift this table exists to catch — share almost
    nothing, so the rule is: equal after case folding, or equal up to the last
    two characters.
    """
    a, b = head.casefold().strip(), label.casefold().strip()
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    if not short:
        return False
    lcp = 0
    for x, y in zip(short, long_):
        if x != y:
            break
        lcp += 1
    return lcp >= max(2, len(short) - 2)


# -- the translations (#241) ------------------------------------------------
#: Every entry whose head is a word the dashboard already prints, and the
#: catalog id that word comes from. The mapping is the contract: a translation
#: must not invent a word for a label the page already has, and it must not
#: drift from the label when the label changes. Entries without a dashboard
#: label are absent on purpose — there is no id to hold them to.
HEAD_IDS = {
    "Fleet": "sec.fleet",
    "Node": "dist.th_node",
    "Site": "nodes.site",
    "Cluster": "fleet.cluster",
    "Snapshot": "app.snapshot",
    "RTT": "nodes.rtt",
    "Request": "kpi.requests",
    "Error": "kpi.errors",
    "Thread": "sec.threads",
    "Inflight": "fleet.inflight",
    "Embedding": "models.type_embedding",
    "Reranker": "models.type_reranker",
    "Rebind": "kpi.rebind",
    "Curve": "fleet.curve",
    "Calibration": "sec.calib",
    "Prefill": "load.prefill",
    "Decode": "load.decode",
    # `Uptime` has no label of its own since #265: the strip's `Uptime` cell is
    # gone and the footer prints the runtime as `up N min`, not as the word.
    # Absent on purpose, like every entry the page has no label for.
}

#: The languages this issue delivers as proof that the mechanism carries prose.
PROOF_LANGUAGES = ("de", "fr")


def translation_files() -> list[pathlib.Path]:
    """Every `docs/glossary.<lang>.json`, discovered rather than listed."""
    return sorted(DOCS.glob("glossary.*.json"))


def test_every_translation_file_is_complete(entries):
    """All 50 entries or none — a half-translated language is the failure.

    The key is the English term, so a missing entry is a missing key and not an
    empty body; an entry in only one direction fails here.
    """
    paths = translation_files()
    assert {path.name for path in paths} >= {"glossary.de.json", "glossary.fr.json"}
    for path in paths:
        code = path.name.split(".")[1]
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["lang"] == code, path.name
        assert payload["source"] == "docs/glossary.json", path.name
        got = payload["entries"]
        assert set(got) == {entry["term"] for entry in entries}, path.name
        assert len(got) == 50, (path.name, len(got))
        for key, value in got.items():
            assert set(value) == {"term", "body"}, (path.name, key)
            assert value["term"].strip() and value["body"].strip(), (path.name, key)


def test_every_head_is_the_word_the_catalog_already_uses():
    """Rule 1: the head is not a translation, it is the dashboard's word.

    Read from `ripple/static/i18n/<lang>.json`, the same file the page loads, so
    a catalog edit that renames a label fails here instead of leaving the
    glossary with a word the rest of the page no longer says.
    """
    for path in translation_files():
        code = path.name.split(".")[1]
        catalog = json.loads((I18N / ("%s.json" % code)).read_text(encoding="utf-8"))
        got = json.loads(path.read_text(encoding="utf-8"))["entries"]
        for term, key in HEAD_IDS.items():
            assert key in catalog, (code, key)
            assert same_word(got[term]["term"], catalog[key]), (
                code, term, got[term]["term"], catalog[key])


def test_every_backticked_token_survives_translation(entries):
    """Rule 2: identifiers, paths, flags and formulas are not prose.

    Set equality per entry: a dropped token, an invented one, or a translated
    one all fail. The English body is the template, not the other language.
    """
    for path in translation_files():
        got = json.loads(path.read_text(encoding="utf-8"))["entries"]
        for entry in entries:
            want = set(re.findall(r"`([^`]+)`", entry["body"]))
            have = set(re.findall(r"`([^`]+)`", got[entry["term"]]["body"]))
            assert have == want, (path.name, entry["term"], sorted(want - have), sorted(have - want))


def test_the_page_prints_every_cross_reference_in_its_own_language(entries):
    """`see` stays English; the page prints the target's translated head.

    Every link must also land on the anchor that exists — the anchor is the
    English slug, so switching language never moves a link.
    """
    for code in PROOF_LANGUAGES:
        translated = json.loads((DOCS / ("glossary.%s.json" % code)).read_text(encoding="utf-8"))
        body = render_glossary_page(code)
        anchors = set(re.findall(r'<h2 id="([^"]+)"', body))
        for entry in entries:
            for target in entry["see"]:
                head = translated["entries"][target]["term"]
                link = '<li><a href="#%s">%s</a></li>' % (slug(target), html.escape(head, quote=False))
                assert link in body, (code, entry["term"], target)
                assert slug(target) in anchors, (code, target)


def test_the_page_renders_the_translated_entry_and_its_see_list():
    """The German Fleet entry, as the server hands it to the browser."""
    body = render_glossary_page("de")
    assert '<h2 id="fleet">Flotte</h2>' in body
    assert '<li><a href="#node">Knoten</a></li>' in body
    assert "Alle Knoten, die eine RIPPLE-Instanz kennt" in body
    assert 'class="untranslated-mark"' not in body
    assert "50 Einträge" in body


def test_a_language_without_a_file_is_named_not_served_as_english(monkeypatch):
    """A language with no file: 50 of 50 are named, and every entry is marked.

    The absence is simulated, not borrowed from a language that happens to be
    untranslated: this test used `it` until `it` was translated, and would then
    have asserted the opposite of what its name says. Serving the English page
    under `<html lang="it">` is the silent failure the marker exists to prevent.
    """
    from ripple import glossary_page

    monkeypatch.setattr(glossary_page, "translation_path", lambda lang: None)
    body = render_glossary_page("it")
    catalog = json.loads((I18N / "it.json").read_text(encoding="utf-8"))
    assert catalog["glossary.untranslated"].format(n=50, total=50) in body
    assert body.count('class="untranslated-mark"') == 50
    assert 'untranslated-note"' in body


def test_one_missing_entry_is_counted_and_marked(monkeypatch, entries):
    """A short file is not a broken page: the one gap is named, the rest renders."""
    translated = json.loads((DOCS / "glossary.de.json").read_text(encoding="utf-8"))["entries"]
    translated = {key: value for key, value in translated.items() if key != "Slot"}
    monkeypatch.setattr("ripple.glossary_page.load_translation",
                        lambda lang: translated if lang == "de" else None)

    body = render_glossary_page("de")
    catalog = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    assert catalog["glossary.untranslated"].format(n=1, total=50) in body
    assert body.count('class="untranslated-mark"') == 1
    # the gap keeps the English text, marked — it is not dropped and not invented
    assert "The place a conversation keeps on one node" in body


def test_a_translation_with_an_invented_term_is_refused(tmp_path, monkeypatch):
    """A key that is not an English term would hide the entry it meant to translate."""
    payload = json.loads((DOCS / "glossary.de.json").read_text(encoding="utf-8"))
    payload["entries"]["Nonsense"] = {"term": "Unsinn", "body": "kein Eintrag"}
    path = tmp_path / "glossary.de.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("ripple.glossary_page.translation_path",
                        lambda lang: path if lang == "de" else None)
    with pytest.raises(ValueError):
        load_translation("de")


def test_the_english_page_is_the_source_unchanged(entries):
    """English is not a translation: no file, no marker, the JSON's own heads."""
    assert translation_path("en") is None
    body = render_glossary_page("en")
    assert 'class="untranslated-mark"' not in body and 'untranslated-note"' not in body
    assert "50 entries" in body
    assert re.findall(r'<h2 id="[^"]+">([^<]+)</h2>', body) == [entry["term"] for entry in entries]
