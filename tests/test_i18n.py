"""The page's languages (issue #17): catalog, lookup, fallback, selector, numbers.

The page is hand-written JavaScript with no build step, so the honest units are:

- the catalogs (`ripple/static/i18n/en.json`, `de.json`): flat `id → text`, the
  same key set in both, and every id the page asks for is in them;
- the shell (`ripple/dashboard.py`): it carries ids, not words — one HTML, no
  per-language copy;
- the behaviour, executed for real: `HARNESS` runs `dashboard.js` under a DOM
  stub with a given `navigator.languages` and a given `localStorage`, and hands
  back what the page rendered. That is how "first start in English", "the choice
  survives a reload" and "1.234,5 against 1,234.5" are measured instead of
  eyeballed.

The German words live in `de.json`; the code and the tests name ids. That is
why the last group checks the two source files against a list of German words:
a German label typed into `dashboard.js` would be invisible to a translator and
would win over the catalog.
"""

from __future__ import annotations

import html.parser
import json
import pathlib
import re
import shutil
import subprocess

import pytest

from ripple.dashboard import render_dashboard
from ripple.reasons import REASON_TOKENS

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATIC = ROOT / "ripple" / "static"
I18N = STATIC / "i18n"
NODE = shutil.which("node")

LANGS = ("en", "de")

# The reason vocabulary is declared once, in `ripple/reasons.py` (issue #266) —
# a reason token is data, its sentence is a catalog entry. A new token needs a
# new id there, and the declaration is what the History column promises.

# German words that must not appear in the code. Not a heuristic over every
# word — a list of the labels the page actually had before this issue, so a
# forgotten string is caught where it would be typed.
GERMAN = (
    "Wartung", "Speicher", "geladen", "verfügbar", "Anfrage", "Knoten", "Modell",
    "belegt", "Zustand", "Schlüssel", "Fenster", "Regel", "Spalte", "Betrieb",
    "Kalibrierung", "Replikation", "Parameter", "Flotte", "Verteilung",
    "Momentaufnahme", "übrig", "geschätzt", "Grenze", "Reserve", "Treffer",
    "verdrängt", "Proben", "Messung", "Zeichen", "Dauer", "Grund", "Einträge",
    "Züge", "gesperrt", "verbergen", "aufheben", "beenden", "prüfen",
    "übernommen", "kopierbar", "verweigert", "Zeile", "Sperre", "verdrängen",
    "Sprache", "lädt", "nicht", "kein",
)


# The shape words of `legend.note`, one row per catalog: the droplet of
# `draining`, the hollow triangle of `disabled`, the word for the fill (the two
# triangles differ by it, not by the silhouette), and the five-shape list of #17
# that must be gone. `test_every_catalog_names_all_seven_shapes_in_the_legend_note`
# walks this table against the directory.
LEGEND_SHAPES = {
    "cs": ("kapka", "prázdný trojúhelník", "výplň", "kruh, půlkruh, trojúhelník, prázdný čtverec, kříž"),
    "de": ("Tropfen", "hohles Dreieck", "Füllung", "Kreis, halber Kreis, Dreieck, offenes Quadrat, Kreuz"),
    "el": ("σταγόνα", "κοίλο τρίγωνο", "γέμισμα", "κύκλος, μισός κύκλος, τρίγωνο, ανοιχτό τετράγωνο, σταυρός"),
    "en": ("droplet", "hollow triangle", "fill", "circle, half circle, triangle, open square, cross"),
    "es": ("gota", "triángulo hueco", "relleno", "círculo, semicírculo, triángulo, cuadrado abierto, cruz"),
    "fr": ("goutte", "triangle évidé", "remplissage", "cercle, demi-cercle, triangle, carré ouvert, croix"),
    "hr": ("kap", "šuplji trokut", "ispunu", "krug, polukrug, trokut, otvoreni kvadrat, križ"),
    "hu": ("csepp", "üreges háromszög", "kitöltés", "kör, félkör, háromszög, nyitott négyzet, kereszt"),
    "it": ("goccia", "triangolo vuoto", "riempimento", "cerchio, semicerchio, triangolo, quadrato aperto, croce"),
    "pl": ("kropla", "pusty trójkąt", "wypełnienie", "koło, półkole, trójkąt, otwarty kwadrat, krzyżyk"),
    "pt": ("gota", "triângulo vazado", "preenchimento", "círculo, semicírculo, triângulo, quadrado aberto, cruz"),
    "ru": ("капля", "полый треугольник", "заливка", "круг, полукруг, треугольник, открытый квадрат, крест"),
    "sk": ("kvapka", "dutý trojuholník", "výplň", "kruh, polkruh, trojuholník, otvorený štvorec, krížik"),
    "sl": ("kaplja", "votel trikotnik", "polnilo", "krog, polkrog, trikotnik, odprt kvadrat, križ"),
    "tr": ("damla", "içi boş üçgen", "dolgu", "daire, yarım daire, üçgen, açık kare, çarpı"),
    "zh": ("水滴", "空心三角", "填充", "圆、半圆、三角、空心方、叉"),
}


# -- the catalogs -----------------------------------------------------------
@pytest.fixture(scope="module")
def en() -> dict:
    return json.loads((I18N / "en.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def de() -> dict:
    return json.loads((I18N / "de.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def js() -> str:
    return (STATIC / "dashboard.js").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def page() -> str:
    return render_dashboard()


@pytest.fixture(scope="module")
def css() -> str:
    return (STATIC / "dashboard.css").read_text(encoding="utf-8")


def test_the_catalogs_are_flat_id_to_text(en, de):
    """`id → text`, nothing nested: a flat file is what makes "same key set"
    and "no empty string" checkable in one line."""
    for name, cat in (("en", en), ("de", de)):
        assert isinstance(cat, dict) and cat, name
        for key, text in cat.items():
            assert isinstance(key, str) and key, name
            assert "." in key, (name, key)          # `area.name`, not a sentence
            assert isinstance(text, str) and text.strip(), (name, key)


def test_the_two_catalogs_have_the_same_keys(en, de):
    """Parity in both directions: no missing translation, no orphan key."""
    assert sorted(set(en) - set(de)) == []          # nothing untranslated
    assert sorted(set(de) - set(en)) == []          # nothing invented


def test_every_catalog_on_disk_is_wired_complete_and_not_a_copy(en, js, page):
    """A language is a file plus two lists, and the three must agree.

    Adding a catalog is three edits (`i18n/<code>.json`, `LANGS` in
    `dashboard.js`, an `<option>` in `dashboard.py`) and it is easy to forget
    one. A file nobody offers is dead weight; an option whose file is missing
    is a 404 in the operator's browser. This test walks the directory instead of
    a hardcoded list, so the next language is covered the moment it lands.
    """
    codes = sorted(p.stem for p in I18N.glob("*.json"))
    assert "en" in codes and "de" in codes, codes
    for code in codes:
        cat = json.loads((I18N / f"{code}.json").read_text(encoding="utf-8"))
        # 1. the same key set as the source, in both directions
        assert sorted(set(cat) - set(en)) == [], (code, sorted(set(cat) - set(en))[:5])
        assert sorted(set(en) - set(cat)) == [], (code, sorted(set(en) - set(cat))[:5])
        # 2. no empty string and no placeholder lost or renamed
        for key, text in cat.items():
            assert isinstance(text, str) and text.strip(), (code, key)
            want = sorted(re.findall(r"\{\w+\}", en[key]))
            got = sorted(re.findall(r"\{\w+\}", text))
            assert got == want, (code, key, want, got)
            # What is in backticks is a name or a formula and stays
            # untouched (`deficit`, `max_inflight`, `placement.imbalance()`,
            # `gain ≥ cost × factor`). #144 introduced prose in backticks here
            # for the first time; without this line every child translates it
            # differently and the tooltip shows something else per language.
            assert sorted(re.findall(r"`([^`]+)`", text)) == \
                sorted(re.findall(r"`([^`]+)`", en[key])), (code, key)
        # 3. wired in both lists
        assert re.search(r"code:\s*'" + code + r"'", js), f"{code} missing in LANGS"
        assert f'<option value="{code}"' in page, f"{code} missing in the selector"
        # 4. a translated catalog, not an English copy (German has its own test)
        if code != "en":
            differing = sum(1 for k, v in cat.items() if v != en[k])
            assert differing >= 0.6 * len(en), (code, differing, len(en))


def test_the_english_parameter_help_is_the_schema_text_word_for_word(en):
    """#144: `en.json` and `FIELD_HELP` are two copies of the same 30 sentences.

    The page asks the catalog first and the text from `/config` second, so the two
    copies must not drift: an English edit that lands in only one of them would
    make the tooltip say different things depending on whether the id is present.
    Every other catalog is free to translate; this test only guards the source.
    """
    from ripple.config import FIELD_HELP

    ids = {k[len("params.help."):]: v for k, v in en.items() if k.startswith("params.help.")}
    assert ids == FIELD_HELP
    assert len(FIELD_HELP) == 31


def test_every_catalog_names_all_seven_shapes_in_the_legend_note():
    """The note under the legend is a promise, and #70 broke it silently.

    It said "every state has its own shape" and then listed five, because there
    were five. #70 added `draining` and `disabled`, #79 gave them a droplet and a
    hollow triangle and corrected `docs/install*.md` and `docs/manual-en.md` —
    but not the catalogs, so the page kept telling the operator about five shapes
    for seven states. The list must name seven, in legend order, and it must
    speak about the *fill* as well: `degraded` and `disabled` share the triangle
    silhouette, so "its own shape" alone would be a contradiction.

    One row per language — a new catalog without its shapes fails here rather
    than shipping a sentence nobody can check. The last element is the old
    five-shape enumeration; it must be gone.
    """
    codes = sorted(p.stem for p in I18N.glob("*.json"))
    assert set(codes) == set(LEGEND_SHAPES), sorted(set(codes) ^ set(LEGEND_SHAPES))
    for code in codes:
        cat = json.loads((I18N / f"{code}.json").read_text(encoding="utf-8"))
        note = cat["legend.note"]
        droplet, hollow, fill, five = LEGEND_SHAPES[code]
        # the two shapes #79 added
        assert droplet in note, (code, "no droplet", note)
        assert hollow in note, (code, "no hollow triangle", note)
        assert note.index(droplet) < note.index(hollow), (code, "droplet after hollow triangle")
        # the promise covers the fill, not just the outline
        assert fill in note, (code, "no word for the fill", note)
        # seven items, not five
        body = note.split("—")[-1].split(".")[0].split("。")[0]
        items = [i.strip(" —") for i in re.split(r"[,、]", body) if i.strip(" —")]
        assert len(items) == 7, (code, items)
        # and the five-shape sentence of #17 is not lying there any more
        assert five not in note, (code, "old five-shape list still present", five)


def test_the_english_catalog_is_the_original(en):
    """`en.json` is the source of truth, so it is English: a German umlaut in it
    would mean the original was typed in German and never translated."""
    assert [k for k, v in en.items() if re.search(r"[äöüßÄÖÜ]", v)] == []


def test_every_catalog_has_the_resident_size_ids(en, de):
    """Issue #320: the resident plan, its source and its uncertainty.

    All 16 catalogs carry the four ids; the fourteen untranslated catalogs
    carry the English sentence until the translation wave, and German is real
    German for the three prose ids (the runtime line is the operator's own
    wording, `{v} GB resident`).
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    ids = ("models.size_resident_offload", "models.size_resident_runtime",
           "tip.size_resident", "tip.size_uncertain")
    for path in paths:
        catalog = json.loads(path.read_text(encoding="utf-8"))
        for key in ids:
            assert key in catalog, (path.name, key)
            assert catalog[key].strip(), (path.name, key)
        if path.stem not in ("en", "de"):
            # #350: the translation wave reached all fourteen; the three prose
            # ids are no longer the English placeholder. The runtime line
            # (`{v} GB resident`) stays English where the catalog uses the
            # loanword (de and tr do).
            for key in ("models.size_resident_offload", "tip.size_resident",
                        "tip.size_uncertain"):
                assert catalog[key] != en[key], (path.name, key)
    assert de["models.size_resident_offload"] != en["models.size_resident_offload"]
    assert "SSD-Offload" in de["models.size_resident_offload"]
    assert de["tip.size_resident"] != en["tip.size_resident"]
    assert de["tip.size_uncertain"] != en["tip.size_uncertain"]


def test_every_catalog_has_the_load_hint_period_id(en, de):
    """Issue #344: the 2.1 hint names the period — "… · Zeitraum: 7 Tage".

    All 16 catalogs carry the id with its `{period}` placeholder; German is
    German and English is the source. The split ids of #331 are gone from the
    catalogs with the line (the server payload `threads.split` stays, the page
    has no consumer any more); `test_no_catalog_entry_is_dead_weight` would
    fail on any leftover.
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        catalog = json.loads(path.read_text(encoding="utf-8"))
        assert "sec.load.hint_period" in catalog, path.name
        assert catalog["sec.load.hint_period"].strip(), path.name
        assert "{period}" in catalog["sec.load.hint_period"], path.name
        for key in ("dist.split", "dist.split_host", "dist.split_src_estimated",
                    "dist.split_src_calibration", "dist.split_src_operator",
                    "dist.split_src_weight", "tip.split"):
            assert key not in catalog, (path.name, key)
    assert de["sec.load.hint_period"] == "Zeitraum: {period}"
    assert en["sec.load.hint_period"] == "period: {period}"


def test_every_catalog_has_the_now_legend_id():
    """#345: the §2 legend says what the grey band means; #350: all sixteen
    catalogs translate it — the placeholder of #345 is gone."""
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    assert en["sec.dist.now_legend"] == "grey background = momentary values"
    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    assert de["sec.dist.now_legend"] == "graue Fläche = Momentanwerte"
    for path in sorted(I18N.glob("*.json")):
        cat = json.loads(path.read_text(encoding="utf-8"))
        assert "sec.dist.now_legend" in cat, path.name
        if path.stem not in ("en", "de"):
            # #350: translated in every catalog — no English placeholder left
            assert cat["sec.dist.now_legend"] != en["sec.dist.now_legend"], path.name
        # the id sits next to the other §2 hint, not appended at the end
        keys = list(cat)
        assert keys.index("sec.dist.now_legend") == keys.index("sec.dist.hint") + 1, path.name


def test_the_german_catalog_is_not_a_copy_of_the_english_one(en, de):
    """A translation pass that copied the English would pass every parity test.

    Parameter names and state tokens stay identical on purpose (`weight → share`,
    `disabled`), so the assertion is a share of differing sentences plus three
    spot checks on prose that must be German.
    """
    differing = [k for k in en if en[k] != de[k]]
    assert len(differing) >= 0.6 * len(en), (len(differing), len(en))
    for key in ("sec.fleet", "key.help", "fleet.used_pct", "tip.used"):
        assert en[key] != de[key], key


def test_every_id_the_script_asks_for_is_in_the_catalog(js, en, de):
    """A missing id falls back to English — but a *used* id that is missing in
    English too would render as the id, so the literal ids are checked."""
    literals = {i for i in re.findall(r"\bt\('([a-z][a-z0-9_.]+)'", js)
                if not i.endswith(".")}          # `t('tip.' + key)` is a family
    literals |= {"tip." + k for k in re.findall(r"\bT\('([a-z][a-z0-9_]+)'", js)}
    literals |= set(re.findall(r"'((?:maint\.preset|models\.policy)_[a-z0-9_]+)'", js))
    assert literals, "the scan found no ids — the pattern is wrong"
    assert sorted(literals - set(en)) == []
    assert sorted(literals - set(de)) == []


def test_every_tip_key_has_exactly_one_catalog_entry(js, en):
    """`T(key, …)` builds `tip.<key>` from the source table; the two sides must
    cover each other, or a tooltip silently loses its label."""
    found = re.search(r"const SRC = \{(.*?)\n\};", js, re.S)
    assert found, "the source table is gone"
    src = found[1]
    keys = set(re.findall(r"^\s{2}([a-z_][a-z0-9_]*):", src, re.M))
    assert len(keys) > 50, "the source table did not parse"
    tips = {k for k in en if k.startswith("tip.")}
    assert sorted({"tip." + k for k in keys} ^ tips) == []


def test_the_policy_select_shows_a_word_and_sends_the_token(js, en, de):
    """`disabled` is what the endpoint stores; the label is a catalog entry. It
    used to be the token itself, which is how the German page ended up with an
    English word in it."""
    assert "['disabled', 'models.policy_disabled']" in js
    assert "['hidden', 'models.policy_hidden']" in js
    assert en["models.policy_disabled"] == "disabled"      # the same word …
    assert de["models.policy_disabled"] == "deaktiviert"   # … and not here


def test_every_reason_token_has_a_sentence(en, de):
    for token in REASON_TOKENS:
        assert "reason." + token in en, token
        assert "reason." + token in de, token


# The ids step 8 of the utility-models plan names (#193). `reason.utility`
# predates the step — it landed with the reason tuple — but it belongs to the
# same contract, so the directory walk covers it too. #202 (D5b) weighs the
# block by work as well, so the work-keyed header and its two notes joined the
# family: `{n}` in `dist.note_work_key` is checked by the placeholder parity
# walk above, not twice here.
UTILITY_IDS = ("models.type_embedding", "models.type_reranker",
               "dist.th_share_requests", "dist.note_requests_key",
               "dist.th_share_work", "dist.note_work_key",
               "dist.note_no_work", "reason.utility")


def test_every_catalog_has_the_utility_ids():
    """The #193 ids, the #202 work-keyed trio, plus the reason token.

    Walked over the directory, not over a list: the next catalog that lands
    without the type chip, the request-keyed header or the work-keyed header
    fails here instead of rendering an id. Sixteen files is the contract
    (`test_a_measurement_age…` asserts the same number for its own ids).
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        for key in UTILITY_IDS:
            assert key in cat, (path.name, key)
            assert cat[key].strip(), (path.name, key)


def test_every_catalog_has_the_glossary_ids():
    """Issue #226: the header's button and the page it opens, in all 16 catalogs.

    `app.glossary` is the button; `glossary.title` and `glossary.note` are the
    heading and the one explanatory line of `/glossary`. The key-parity test
    above would catch a missing one *if* `en.json` carries it — this test says
    the three are a contract of their own, and it names the file that is short
    rather than printing two sorted lists to diff by eye.

    The label's shape is part of the contract: the language's own word, then
    `(Glossary)`, so a reader who has just picked their language sees the
    English word in the same moment. English is the exception — there the word
    is English.
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [path.name for path in paths]
    for path in paths:
        catalog = json.loads(path.read_text(encoding="utf-8"))
        for key in ("app.glossary", "glossary.title", "glossary.note"):
            assert key in catalog, (path.name, key)
            assert catalog[key].strip(), (path.name, key)
        if path.stem == "en":
            assert catalog["app.glossary"] == "Glossary", path.name
        else:
            assert catalog["app.glossary"].endswith(" (Glossary)"), path.name


def test_the_utility_type_words_are_translated(en, de):
    """A chip that says `embedding` in German is not a translation.

    The same rule as the rest of the catalogs (#17): the German word has to
    differ from the English one. `Einbettung`/`Rerank` are the words the reason
    sentence already uses, so the page speaks one language about the class.
    """
    for key in ("models.type_embedding", "models.type_reranker"):
        assert de[key] != en[key], key
        assert de[key].strip() and en[key].strip(), key


def test_a_measurement_age_has_one_id_per_unit():
    """A measurement's age is read in its unit (issue #80).

    The ids are the contract: `fleet.ago` (the number in seconds) must not
    come back — it was wider than the cell in seven of the 16 languages and
    read as "86,400 s ago" instead of "1 d ago". Four units, one placeholder,
    in every catalog on disk: the test walks the directory, not a list one
    forgets with the next catalog.
    """
    ids = ("fleet.ago_s", "fleet.ago_min", "fleet.ago_h", "fleet.ago_d")
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        assert "fleet.ago" not in cat, path.name
        for i in ids:
            assert i in cat, (path.name, i)
            assert "{v}" in cat[i], (path.name, i)


def test_every_catalog_has_the_hardware_ids():
    """Issue hw-card: the machine's line on the fleet card, in all 16 catalogs.

    Four labels with a `{v}` for the value and two tooltips. The id is the
    contract, not the wording: `dashboard.js` asks for these six, and a catalog
    without one renders the id or English on a translated page. The three
    numbered ids must keep their placeholder — the page fills the number, the
    catalog only says what it is.
    """
    ids = ("fleet.hw_chip", "fleet.hw_gpu", "fleet.hw_ram", "fleet.hw_rate",
           "fleet.hw_tip", "fleet.hw_id_tip",
           "fleet.hw_cache", "fleet.hw_cache_off", "fleet.hw_cache_ssd",
           "fleet.hw_cache_tip")
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        for key in ids:
            assert key in cat, (path.name, key)
            assert cat[key].strip(), (path.name, key)
        for key in ("fleet.hw_gpu", "fleet.hw_ram", "fleet.hw_rate", "fleet.hw_cache"):
            assert "{v}" in cat[key], (path.name, key)
        for placeholder in ("{size}", "{dir}"):
            assert placeholder in cat["fleet.hw_cache_ssd"], (path.name, placeholder)

    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    # The German page says "Laderate" where the English one says "load" — a
    # copied sentence would pass every parity test above.
    assert de["fleet.hw_rate"] != en["fleet.hw_rate"]
    assert de["fleet.hw_gpu"] != en["fleet.hw_gpu"]
    assert de["fleet.hw_cache_off"] != en["fleet.hw_cache_off"]
    assert de["fleet.hw_cache_tip"] != en["fleet.hw_cache_tip"]


def test_a_refused_admin_key_has_its_own_sentence_in_every_catalog():
    """#156: a rotated admin key must not read as the generic failure.

    The server marks the refusal with `step: "admin"`; the page maps that step to
    `nodes.err.admin`. The id has to exist in all 16 catalogs (the equal-key-set
    test would fail anyway) and it has to say *where* the current key is: a
    sentence that only repeats "refused" would leave the operator where the
    generic one did. The backticked name is the contract — `auth.admin_key` is
    the field, and every language carries it unchanged.
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        assert "nodes.err.admin" in cat, path.name
        text = cat["nodes.err.admin"]
        assert "`auth.admin_key`" in text, (path.name, text)
        assert "`config.yaml`" in text, (path.name, text)
        # not the generic sentence wearing a new id
        assert text != cat["nodes.err.other"], path.name


def test_no_catalog_entry_is_dead_weight(js, page, en):
    """Every id is reachable: a literal in the script, an attribute in the
    shell, or one of the four families the script builds at runtime."""
    quoted = set(re.findall(r"'([a-z][a-z0-9_.]+)'", js))
    shell = set(re.findall(r'data-i18n(?:-html|-aria)?="([^"]+)"', page))
    # `params.help.<pfad>` appears as a literal nowhere in the script: the page
    # builds the id from the row's path (#144). That exactly the schema's 29
    # paths are in there and none invented is checked by
    # `test_the_english_parameter_help_is_the_schema_text_word_for_word`.
    # `glossary.` belongs to the page under `/glossary` (#226): it is rendered by
    # the server (`ripple/glossary_page.py`), not by `dashboard.js`, so there is
    # no literal in the script file that this test could see.
    families = ("tip.", "state.", "reason.", "phase.", "params.help.", "glossary.")
    unused = sorted(k for k in en
                    if k not in quoted and k not in shell
                    and not k.startswith(families))
    assert unused == []


# -- the shell --------------------------------------------------------------
def test_the_shell_carries_ids_instead_of_words(page):
    """One HTML, no per-language copy: every visible label is an attribute."""
    ids = re.findall(r'data-i18n(?:-html|-aria)?="([^"]+)"', page)
    assert len(ids) >= 40, len(ids)
    for required in ("app.title", "app.snapshot", "sec.fleet", "sec.models",
                     "sec.dist", "sec.threads", "sec.log", "sec.ops", "sec.maint",
                     "sec.policy", "sec.calib", "sec.repl", "sec.params",
                     "foot.source", "foot.readonly", "conn.connecting",
                     "panel.maint.idle", "panel.policy.idle", "panel.calib.idle",
                     "panel.repl.idle", "lang.label"):
        assert required in ids, required


def test_every_shell_id_exists_in_both_catalogs(page, en, de):
    ids = set(re.findall(r'data-i18n(?:-html|-aria)?="([^"]+)"', page))
    assert sorted(ids - set(en)) == []
    assert sorted(ids - set(de)) == []


def test_the_shell_keeps_the_words_out_of_the_markup(page, de):
    """The German title of the page is in `de.json`, not in the HTML — that is
    the whole point of the attribute."""
    assert de["app.title"] not in page
    assert de["sec.fleet"] not in page


class _Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.found = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in ("meta", "link", "br", "img", "input", "hr"):
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()

    def handle_data(self, data):
        if data.strip():
            self.found.append((self.stack[-1] if self.stack else "?", data.strip()))


# What may be text in the shell: the wordmark (a name), the two language names
# (the language's own name is never translated), the em dash of an empty value,
# the section numbers, the FA-22 badge, the three endpoint paths — and `All`,
# the boot label of the two "all" options in the log's filter bar (#101). Those
# two carry `data-i18n="log.filter_all"` and are replaced by the catalog at
# boot; the word is the fallback for the moment before the script runs.
STRUCTURAL = re.compile(
    r"^(RIPPLE|\U0001F1E9\U0001F1EA Deutsch|\U0001F1EC\U0001F1E7 English|\U0001F1F9\U0001F1F7 Türkçe|\U0001F1EB\U0001F1F7 Français|\U0001F1EE\U0001F1F9 Italiano|\U0001F1EA\U0001F1F8 Español|\U0001F1F5\U0001F1F9 Português|\U0001F1F7\U0001F1FA Русский|\U0001F1E8\U0001F1F3 中文|\U0001F1F5\U0001F1F1 Polski|\U0001F1ED\U0001F1FA Magyar|\U0001F1E8\U0001F1FF Čeština|\U0001F1F8\U0001F1F0 Slovenčina|\U0001F1F8\U0001F1EE Slovenščina|\U0001F1ED\U0001F1F7 Hrvatski|\U0001F1EC\U0001F1F7 Ελληνικά|All|—|·|\+|"
    r"/healthz|/stats|/config|FA-22 ·|\d+(\.\d+)?)$"
)


def test_the_shell_has_no_prose_of_its_own(page):
    """Every word in the shell is either a name, a number or an attribute. This
    is what makes one HTML serve both languages — and it is a stronger rule
    than "no German in the shell", which an English label would pass."""
    reader = _Text()
    reader.feed(page)
    stray = [(tag, text) for tag, text in reader.found
             if not STRUCTURAL.match(text)]
    assert stray == []


def test_the_selector_sits_in_the_masthead_with_flag_and_own_name(page, css):
    """Top right, flag + the language's own name; the flag is the emoji the
    system font provides, because FA-22 forbids an icon set."""
    head = page[:page.index("</header>")]
    assert 'id="langSel"' in head
    assert '<option value="de"' in head and '<option value="en"' in head
    # 🇩🇪 and 🇬🇧 — regional indicator pairs, no image, no icon font
    assert "\U0001F1E9\U0001F1EA Deutsch" in head
    assert "\U0001F1EC\U0001F1E7 English" in head
    assert ".lang" in css and ".lang select" in css


# -- the behaviour, executed ------------------------------------------------
HARNESS = r"""
/* Runs `dashboard.js` under a DOM stub with a given browser language and a given
 * `localStorage`, and prints what it rendered. Called by tests/test_i18n.py.
 *
 * Why a second harness next to `dashboard_dom_stub.js`: that one measures the
 * layout, this one measures the language — it has to be able to set
 * `navigator.languages` and `localStorage['ripple_lang']`, and to read back what
 * `fillShell()` wrote into the shell's `data-i18n` elements.
 *
 * Usage: node <this file> <dashboard.js> <i18n-dir> <json>
 *   json: {"languages": ["en-GB"], "stored": "de"|null, "shell": true}
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsPath = process.argv[2];
const i18nDir = process.argv[3];
const opts = JSON.parse(process.argv[4] || '{}');

const elements = new Map();
function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [],
              textContent: '', innerHTML: ''};
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {};
  el.removeChild = () => {};
  el.replaceChild = () => {};
  el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
  el.getAttribute = k => (k in el.attributes ? el.attributes[k] : null);
  el.removeAttribute = k => { delete el.attributes[k]; };
  el.addEventListener = () => {};
  el.classList = {add() {}, remove() {}};
  return el;
}

/* The shell's nodes, so `fillShell()` has something to fill. */
const shell = {};
function shellNode(attr, id) {
  const el = makeEl('span');
  el.attributes[attr] = id;
  (shell[attr] = shell[attr] || []).push(el);
  return el;
}

const document = {
  documentElement: makeEl('html'),
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll(sel) {
    const m = /^\[([a-z0-9-]+)\]$/.exec(sel);
    return m && shell[m[1]] ? shell[m[1]] : [];
  },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

const store = new Map();
if (opts.stored) store.set('ripple_lang', opts.stored);
const localStorage = {
  getItem: k => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: k => store.delete(k),
};

const warnings = [];
const consoleStub = {
  warn: (...a) => warnings.push(a.join(' ')),
  log: () => {}, error: (...a) => warnings.push(a.join(' ')),
};

/* FA-22: the page may read `/static/` and nothing else. Anything else is an
 * error here, so an accidental CDN would fail the test, not the operator. */
function fetchStub(url) {
  if (!String(url).startsWith('/static/i18n/')) {
    return Promise.reject(new Error('unexpected fetch: ' + url));
  }
  const file = path.join(i18nDir, String(url).replace(/^\/static\/i18n\//, ''));
  if (!fs.existsSync(file)) return Promise.reject(new Error('404 ' + url));
  const body = JSON.parse(fs.readFileSync(file, 'utf8'));
  return Promise.resolve({ok: true, status: 200, json: async () => body,
                          text: async () => JSON.stringify(body)});
}

class FrozenDate extends Date {
  constructor(...args) { if (args.length) { super(...args); } else { super(1763000000000); } }
  static now() { return 1763000000000; }
}

const sandbox = {
  Date: FrozenDate,
  document,
  localStorage,
  /* `languages` is what a modern browser sends; `language` alone is the old
   * shape and the one the issue's acceptance line names. */
  navigator: {languages: opts.languages || [],
              language: opts.language || (opts.languages || [])[0]},
  window: {confirm: () => false, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: () => 0,
  clearTimeout: () => {},
  console: consoleStub,
};
sandbox.globalThis = sandbox;

if (opts.shell) {
  shellNode('data-i18n', 'sec.fleet');
  shellNode('data-i18n', 'app.snapshot');
  shellNode('data-i18n-html', 'app.snap_src');
  shellNode('data-i18n-aria', 'lang.label');
  shellNode('data-i18n', 'state.loading');       /* a state sentence, not a shell id */
  /* The glossary button (#226): a shell node like the others, so a language
   * switch that leaves it English is visible here. */
  shellNode('data-i18n', 'app.glossary');
}

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;

  const out = {
    lang: api.lang,
    stored: localStorage.getItem('ripple_lang'),
    warnings: warnings.slice(),
    t_fleet: api.t('sec.fleet'),
    t_state: api.t('state.loading'),
    t_param: api.t('fleet.estimated', {v: '453,6'}),
    t_missing: api.t('no.such.message'),
    nf: [api.nf(1234.5, 1), api.nf(1234567.25, 2), api.nf(0.5, 1)],
    clock: api.clock(new Date(1763000000000)),
    html_lang: document.documentElement.getAttribute('lang'),
    shell: {
      sec_fleet: shell['data-i18n'][0].textContent,
      app_snapshot: shell['data-i18n'][1].textContent,
      app_snap_src: shell['data-i18n-html'][0].innerHTML,
      lang_aria: shell['data-i18n-aria'][0].getAttribute('aria-label'),
      state_sentence: shell['data-i18n'][2].textContent,
      glossary: shell['data-i18n'][3].textContent,
    },
    warnings_after_missing: warnings.length,
  };

  /* The same miss twice must not log twice. */
  api.t('no.such.message');
  out.warnings_after_second_miss = warnings.length;

  /* Switching in the GUI: the choice is stored and the whole page follows —
     including the shell's `data-i18n` nodes, which are not part of `render()`. */
  const other = api.lang === 'de' ? 'en' : 'de';
  api.chooseLang(other);
  out.after_switch = {lang: api.lang, stored: localStorage.getItem('ripple_lang'),
                      t_fleet: api.t('sec.fleet'), nf: api.nf(1234.5, 1),
                      clock: api.clock(new Date(1763000000000)),
                      html_lang: document.documentElement.getAttribute('lang'),
                      shell_sec_fleet: shell['data-i18n'][0].textContent,
                      shell_glossary: shell['data-i18n'][3].textContent};

  /* A key the German catalog lacks: English is the fallback, once. */
  api.chooseLang('de');
  delete api.catalogs.de['sec.fleet'];
  out.fallback = api.t('sec.fleet');
  out.warnings_after_fallback = warnings.length;

  /* An unsupported code is not a language, it is English. */
  /* `ja` steht hier, weil fr und it seit dem 16.11. echte Kataloge sind und
     als Gegenbeispiel nicht mehr taugen. */
  api.chooseLang('ja');
  out.after_unsupported = {lang: api.lang, stored: localStorage.getItem('ripple_lang')};
  out.warnings_all = warnings.slice();

  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def _run(tmp_path, *, languages=(), stored=None, shell=True, language=None) -> dict:
    """The real `dashboard.js` in a stub browser with the given language."""
    if NODE is None:
        pytest.skip("node is not installed — the language measurement needs it")
    harness = tmp_path / "i18n_harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    opts = json.dumps({"languages": list(languages), "stored": stored,
                       "shell": shell, "language": language})
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"),
                           str(I18N), opts],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def german(tmp_path_factory) -> dict:
    return _run(tmp_path_factory.mktemp("i18n-de"), languages=["de-AT"])


@pytest.fixture(scope="module")
def english(tmp_path_factory) -> dict:
    return _run(tmp_path_factory.mktemp("i18n-en"), languages=["en-GB"])


def test_first_start_follows_the_browser_language(german, english):
    """`de-AT` → German, `en-GB` → English; no stored choice in either run."""
    assert german["lang"] == "de" and german["stored"] is None
    assert english["lang"] == "en" and english["stored"] is None
    assert german["t_fleet"] == "Flotte"
    assert english["t_fleet"] == "Fleet"


def test_an_unsupported_language_falls_back_to_english(tmp_path):
    """`ja-JP` is not supported tonight — the page is English, not empty."""
    run = _run(tmp_path, languages=["ja-JP", "ko-KR"])
    assert run["lang"] == "en"
    assert run["t_fleet"] == "Fleet"


def test_navigator_language_alone_is_enough(tmp_path):
    """A browser that only sends `navigator.language` (no list) must still land
    in the right language — that is the shape the issue's acceptance names."""
    assert _run(tmp_path, language="de-AT")["lang"] == "de"
    assert _run(tmp_path, language="en-GB")["lang"] == "en"
    assert _run(tmp_path, language="ja-JP")["lang"] == "en"


def test_the_first_supported_entry_of_navigator_languages_wins(tmp_path):
    """A browser that prefers an unsupported language and accepts English next
    gets English, not the fallback because of the first entry."""
    run = _run(tmp_path, languages=["ja-JP", "de-CH", "en-US"])
    assert run["lang"] == "de"


def test_the_gui_choice_survives_a_reload(tmp_path):
    """`localStorage['ripple_lang']` beats the browser language — that is what
    "persistent until changed again" means, measured by starting over."""
    run = _run(tmp_path, languages=["en-GB"], stored="de")
    assert run["lang"] == "de"
    assert run["t_fleet"] == "Flotte"
    run = _run(tmp_path, languages=["de-AT"], stored="en")
    assert run["lang"] == "en"
    assert run["t_fleet"] == "Fleet"


def test_the_selector_switches_the_whole_page_and_stores_the_choice(german):
    """One call, no reload: the language, the numbers, the shell's nodes and the
    `<html lang>` all follow, and the choice is in localStorage."""
    after = german["after_switch"]
    assert after["lang"] == "en"
    assert after["stored"] == "en"
    assert after["t_fleet"] == "Fleet"
    assert after["shell_sec_fleet"] == "Fleet"        # not part of render()
    assert after["html_lang"] == "en"
    assert after["nf"] == "1,234.5"


def test_switching_back_works_the_same_way(english):
    after = english["after_switch"]
    assert after["lang"] == "de" and after["stored"] == "de"
    assert after["t_fleet"] == "Flotte"
    assert after["nf"] == "1.234,5"


def test_an_unsupported_choice_is_english_and_stored_as_such(english):
    """Defensive: the selector only offers supported languages, but a hand-edited
    `localStorage` value must not leave the page in no language at all."""
    assert english["after_unsupported"] == {"lang": "en", "stored": "en"}


# -- numbers and dates ------------------------------------------------------
def test_the_same_payload_reads_german_and_english(german, english):
    """The acceptance figure: `1.234,5` in German, `1,234.5` in English — one
    payload, two languages, no hardcoded locale left."""
    assert german["nf"] == ["1.234,5", "1.234.567,25", "0,5"]
    assert english["nf"] == ["1,234.5", "1,234,567.25", "0.5"]


def test_a_placeholder_carries_the_number_in_the_language(german, english):
    assert german["t_param"] == "geschätzt 453,6 GB"
    assert english["t_param"] == "estimated 453,6 GB"   # the value is the caller's


def test_the_snapshot_time_follows_the_language(german, english):
    """`Intl.DateTimeFormat`, not a fixed format: the German clock is 24-hour,
    the English one carries AM/PM — the same instant, two renderings."""
    assert re.fullmatch(r"\d{2}:\d{2}:\d{2}", german["clock"])
    assert re.fullmatch(r"\d{2}:\d{2}:\d{2}\s?(AM|PM)", english["clock"])
    assert german["clock"] != english["clock"]
    assert german["clock"].startswith("03:13:20")       # the frozen instant


# -- fallback ---------------------------------------------------------------
def test_a_missing_id_falls_back_to_english_and_is_logged_once(german):
    """Never an empty string: an id nobody translated shows the English text and
    says so — once, not on every tick."""
    assert german["fallback"] == "Fleet"
    assert german["warnings_after_fallback"] == german["warnings_after_missing"] + 1
    assert any("sec.fleet" in w and "English" in w for w in german["warnings_all"])


def test_an_unknown_id_is_the_id_and_never_an_empty_string(german):
    assert german["t_missing"] == "no.such.message"
    assert german["warnings_after_missing"] == 1
    assert german["warnings_after_second_miss"] == 1     # logged once


# -- the shell is filled ----------------------------------------------------
def test_the_shell_is_filled_from_the_catalog(german, de):
    """The three attributes, filled at boot: text, HTML and aria-label."""
    shell = german["shell"]
    assert shell["sec_fleet"] == de["sec.fleet"]
    assert shell["app_snapshot"] == de["app.snapshot"]
    assert "<code>/healthz</code>" in shell["app_snap_src"]
    assert shell["lang_aria"] == de["lang.label"]


# -- nothing German left in the code ---------------------------------------
def _strip_comments(source: str, html: bool = False) -> str:
    """Comments are German by convention (and the CSS too); code is not."""
    if html:
        source = re.sub(r"<!--.*?-->", "", source, flags=re.S)
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    source = re.sub(r"//[^\n]*", "", source)
    source = re.sub(r"#[^\n]*", "", source)
    return source


def test_no_german_label_is_hardcoded_in_the_script(js):
    """The known-words check: a label typed into `dashboard.js` would be
    invisible to a translator and would win over the catalog."""
    code = _strip_comments(js)
    hits = [w for w in GERMAN if w in code]
    assert hits == []


def test_no_german_label_is_hardcoded_in_the_shell(page):
    """Same rule for `dashboard.py` — including its docstring, which is English
    and names the sections by id rather than by their German titles."""
    code = _strip_comments(page, html=True)
    hits = [w for w in GERMAN if w in code]
    assert hits == []


# -- FA-22: nothing from the network ---------------------------------------
def test_the_page_fetches_nothing_but_its_own_static_files(js, css):
    """The catalogs ship with the page: the only fetch targets are the three
    endpoints and `/static/i18n/`. No CDN bundle, no XHR, no websocket."""
    assert "XMLHttpRequest" not in js
    assert "new WebSocket" not in js and "EventSource" not in js
    for target in re.findall(r"fetch\('([^']+)'", js):
        assert target in ("/healthz", "/stats", "/config", "/static/i18n/"), target
    assert "fetch('/static/i18n/' + l.code + '.json')" in js
    assert "http://" not in js and "https://" not in js
    assert "http://" not in css and "https://" not in css


def test_every_catalog_has_the_utility_budget_help():
    """Issue #193: the second admission cap needs its label and its sentence.

    The id is the contract, not the wording: `params.help.hosts.*.max_inflight_utility`
    is what `helpOf()` asks for, and the backticked `max_inflight` is the field
    the sentence compares itself to in every language. German must actually say
    it in German — a copied English sentence would pass every parity test.
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        assert "params.max_utility" in cat, path.name
        assert "params.help.hosts.*.max_inflight_utility" in cat, path.name
        text = cat["params.help.hosts.*.max_inflight_utility"]
        assert "`max_inflight`" in text, (path.name, text)
        assert text.endswith(".") or text.endswith("。"), (path.name, text)

    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    assert de["params.help.hosts.*.max_inflight_utility"] != \
        en["params.help.hosts.*.max_inflight_utility"]
    assert de["params.max_utility"] != en["params.max_utility"]


# -- the measurement window (#283) ------------------------------------------
def test_the_window_banner_is_a_catalog_id_in_every_catalog(js):
    """`banner.quiet` is one sentence the page asks for, not prose in the script.

    Two ids, not one: the reason is optional, and a single sentence with an empty
    `{reason}` would end every window without a note in a dangling `Reason: .`.
    The placeholder sets are compared here rather than eyeballed — a translator
    who drops `{refused}` would ship a banner that never says how many clients
    were turned away, which is the number the operator opened the page for.
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        for key in ("banner.quiet", "banner.quiet_reason"):
            assert key in cat, (path.name, key)
        assert set(re.findall(r"\{(\w+)\}", cat["banner.quiet"])) == {
            "until", "left", "keys", "refused"}, path.name
        assert set(re.findall(r"\{(\w+)\}", cat["banner.quiet_reason"])) == {
            "reason"}, path.name
    # the script asks for both ids — an id nobody reads is dead weight
    assert "t('banner.quiet'," in js and "t('banner.quiet_reason'," in js
    # and German is German: the translation wave carried the other fourteen too.
    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    assert de["banner.quiet"] != en["banner.quiet"]
    assert "Messfenster" in de["banner.quiet"]


# -- the calibration offer (#292) -------------------------------------------
def test_the_calibration_banner_is_a_catalog_id_in_every_catalog(js):
    """Three ids, one sentence each, in all sixteen catalogs.

    `banner.calibration` names the pairs and the size of the one measurement,
    `banner.calibration_consequence` is the sentence the issue quotes verbatim —
    the same one `ripple doctor` prints — and `banner.calibration_decline` is the
    button. The placeholder sets are compared, not eyeballed: a translator who
    drops `{pairs}` ships a banner that never says which model is unpriceable.
    """
    from ripple.prefill_tour import CALIBRATION_CONSEQUENCE

    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        for key in ("banner.calibration", "banner.calibration_consequence",
                    "banner.calibration_decline"):
            assert key in cat, (path.name, key)
        assert set(re.findall(r"\{(\w+)\}", cat["banner.calibration"])) == {
            "pairs", "tokens"}, path.name
        # #316: the command that runs the tour stays English in every catalog
        assert "`ripple calibrate --prefill`" in cat["banner.calibration"], path.name
        assert set(re.findall(r"\{(\w+)\}", cat["banner.calibration_decline"])) == {
            "pair"}, path.name
    assert "t('banner.calibration'," in js
    assert "t('banner.calibration_consequence')" in js
    assert "t('banner.calibration_decline'," in js

    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    # one sentence, two places: the catalog the tooltip reads and the string the
    # doctor line prints. A copy that drifted would be two answers to one question.
    assert en["banner.calibration_consequence"] == CALIBRATION_CONSEQUENCE


def test_the_german_calibration_sentences_are_german():
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    for key in ("banner.calibration", "banner.calibration_consequence",
                "banner.calibration_decline"):
        assert de[key] != en[key], key
    assert "Kalibrierung" in de["banner.calibration_consequence"]
    assert "Prefill-Preis" in de["banner.calibration"]


def test_the_other_fourteen_catalogs_translate_the_banner_sentences():
    """The translation wave is done: the four ids differ from the English source."""
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    for path in sorted(I18N.glob("*.json")):
        if path.stem in ("en", "de"):
            continue
        cat = json.loads(path.read_text(encoding="utf-8"))
        for key in ("banner.calibration", "banner.calibration_consequence",
                    "banner.calibration_decline", "banner.utility_rates"):
            assert cat[key] != en[key], (path.name, key)
            assert cat[key].strip(), (path.name, key)


def test_the_other_fourteen_catalogs_translate_the_capacity_tooltip():
    """#309: every catalog names the series total the Σ cell sums."""
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    assert "hosts[].series[].total" in en["tip.load_capacity"]
    assert "delivered" in en["tip.load_capacity"]
    for path in sorted(I18N.glob("*.json")):
        if path.stem == "en":
            continue
        cat = json.loads(path.read_text(encoding="utf-8"))
        text = cat["tip.load_capacity"]
        assert text != en["tip.load_capacity"], path.name
        assert "hosts[].series[].total" in text, path.name
        assert text.startswith("Σ tok/s —"), path.name
        assert "tok/s" in text and "n = 0" in text, path.name


# -- the utility rate notice (#300) -----------------------------------------
def test_the_utility_rate_banner_is_a_catalog_id_in_every_catalog(js):
    """One id, two placeholders, all sixteen catalogs; German is German."""
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        assert "banner.utility_rates" in cat, path.name
        assert set(re.findall(r"\{(\w+)\}", cat["banner.utility_rates"])) == {
            "pairs", "minutes"}, path.name
    assert "t('banner.utility_rates'," in js
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    assert de["banner.utility_rates"] != en["banner.utility_rates"]
    assert "Nutzmodell" in de["banner.utility_rates"]
