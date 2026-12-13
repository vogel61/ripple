"""The reason vocabulary is a promise, and this file keeps it (issue #266).

§5.4 of the manual says the History tab's `reason` chip carries a token and the
tooltip repeats the sentence from the page's catalog (`reason.<token>`). The
column held `delta_non_positive`, which had no catalog entry and no table row —
the chip was a bare token and the prose still claimed the missing entries were
known. Nothing failed, because no test connected the three places that have to
agree:

1. the declared vocabulary (`ripple/reasons.py`),
2. the sixteen catalogs (`ripple/static/i18n/*.json`),
3. the §5.4 table (`docs/manual-en.md`).

The tests below connect them in both directions, so a token cannot be declared
without a sentence and a row, a catalog cannot carry an id nobody declares, and a
new `reason=` literal at an emit shape cannot slip in undeclared. Tokens that
live only in log lines are listed in `LOG_ONLY_REASONS` and are checked to be
exactly that — log-only, never declared.
"""

from __future__ import annotations

import ast
import json
import pathlib
import re

import pytest

from ripple.reasons import (
    DECLARED_REASONS,
    LOG_ONLY_REASONS,
    MIGRATION_REASONS,
    REASON_SENTENCES,
    REASON_TOKENS,
    REFUSAL_REASONS,
    ROUTING_REASONS,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
I18N = ROOT / "ripple" / "static" / "i18n"
MANUAL = ROOT / "docs" / "manual-en.md"
RIPPLE = ROOT / "ripple"

#: A token, not a sentence: `delta_non_positive`, never "no oMLX key".
TOKEN = re.compile(r"^[a-z][a-z0-9_]*$")

#: The calls that can put a reason into the decision ring, the request log or a
#: placement decision. `hosts.note_preload(reason=…)` and the start-up messages
#: in `init.py` speak a different, free-form language and are not tokens.
EMIT_CALLEES = {"Decision", "MigrationDecision", "RebindPlan", "decision",
                "log_request"}

#: English number words for the sentence that counts the table. Kept small on
#: purpose: a vocabulary outside this range should make a human rewrite the
#: sentence, not extend a table.
NUMBER_WORDS = {
    30: "thirty", 31: "thirty-one", 32: "thirty-two", 33: "thirty-three",
    34: "thirty-four", 35: "thirty-five", 36: "thirty-six", 37: "thirty-seven",
    38: "thirty-eight", 39: "thirty-nine", 40: "forty",
}


# -- the declared vocabulary -------------------------------------------------
def test_the_three_domains_are_non_empty_and_unique():
    """A domain is a tuple of `(token, sentence)` pairs, and no token repeats.

    The domains are how the manual groups the table (why here, why moved or not,
    why refused), so an empty one would mean the grouping lost a meaning.
    """
    for name, domain in (("routing", ROUTING_REASONS),
                         ("migration", MIGRATION_REASONS),
                         ("refusal", REFUSAL_REASONS)):
        assert domain, name
        for token, sentence in domain:
            assert TOKEN.match(token), (name, token)
            assert sentence.strip(), (name, token)
    assert len(REASON_TOKENS) == len(set(REASON_TOKENS))
    assert len(DECLARED_REASONS) == len(REASON_TOKENS)
    assert set(REASON_SENTENCES) == set(REASON_TOKENS)


def test_log_only_tokens_are_not_declared():
    """The two lists are a partition, not an overlap: a token is either in the
    column (declared, with a sentence and a row) or in the log lines only."""
    assert LOG_ONLY_REASONS
    assert LOG_ONLY_REASONS & set(REASON_TOKENS) == set()
    assert all(TOKEN.match(t) for t in LOG_ONLY_REASONS)


# -- the catalogs ------------------------------------------------------------
def test_every_declared_token_has_a_sentence_in_all_sixteen_catalogs():
    """The chip's tooltip is `reason.<token>` in the operator's language.

    Walked over the directory, not over `("en", "de")`: a catalog that lands
    without the new id fails here instead of showing the token to its reader.
    """
    paths = sorted(I18N.glob("*.json"))
    assert len(paths) == 16, [p.name for p in paths]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        for token in REASON_TOKENS:
            key = "reason." + token
            assert key in cat, (path.name, key)
            assert cat[key].strip(), (path.name, key)


def test_the_english_catalog_repeats_the_declared_sentence():
    """`ripple/reasons.py` and `en.json` are two copies of the same 33
    sentences, and the page reads the catalog while the tests read the module.
    A sentence edited in one place only would make the table and the tooltip
    disagree about the same token."""
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    assert {t: en["reason." + t] for t in REASON_TOKENS} == REASON_SENTENCES


def test_the_german_catalog_translates_every_reason():
    """`de.json` is a translation, not a copy: every reason sentence differs
    from the English one. The other fourteen catalogs may carry the English
    sentence as a placeholder; German may not."""
    en = json.loads((I18N / "en.json").read_text(encoding="utf-8"))
    de = json.loads((I18N / "de.json").read_text(encoding="utf-8"))
    assert [t for t in REASON_TOKENS
            if de["reason." + t] == en["reason." + t]] == []


def test_every_reason_id_in_a_catalog_is_declared():
    """No dead entries: an id nobody can emit is a sentence nobody can read.
    This is the direction that catches a catalog entry left behind when a token
    is renamed or retired."""
    dead = {}
    for path in sorted(I18N.glob("*.json")):
        cat = json.loads(path.read_text(encoding="utf-8"))
        extra = sorted(k[len("reason."):] for k in cat
                       if k.startswith("reason.") and k[len("reason."):] not in REASON_TOKENS)
        if extra:
            dead[path.name] = extra
    assert dead == {}


# -- the manual --------------------------------------------------------------
def _section(number: str) -> str:
    text = MANUAL.read_text(encoding="utf-8")
    start = text.index("### " + number)
    end = text.find("\n### ", start + 1)
    assert end > start, number
    return text[start:end]


def _table_tokens(section: str) -> list[str]:
    """The first cell of every table row that starts with a code span."""
    rows = []
    for line in section.splitlines():
        found = re.match(r"\| `([^`]+)` \|", line)
        if found:
            rows.append(found[1])
    return rows


def test_the_history_table_names_exactly_the_declared_tokens():
    """Every declared token has a row, and every row names a declared token.

    Equality, not one direction: a row for a token nobody emits is as wrong as
    a token without a row, and #266 was the second kind (`delta_non_positive`).
    """
    rows = _table_tokens(_section("5.4"))
    assert len(rows) == len(set(rows)), rows
    assert set(rows) == set(REASON_TOKENS), {
        "missing": sorted(set(REASON_TOKENS) - set(rows)),
        "not declared": sorted(set(rows) - set(REASON_TOKENS)),
    }


def test_the_table_counts_itself():
    """The prose said "twenty-six" over a table of 27, and #266 added one more
    row. The number is part of the promise, so it is read and compared."""
    section = _section("5.4")
    found = re.search(r"The table names the\s+([a-z-]+)\s+tokens", section)
    assert found, "the sentence that counts the table is gone"
    assert found[1] == NUMBER_WORDS.get(len(REASON_TOKENS)), (
        found[1], len(REASON_TOKENS), NUMBER_WORDS.get(len(REASON_TOKENS)))


def test_the_manual_no_longer_claims_missing_catalog_entries():
    """The two sentences that admitted bare tokens are false now — every token
    has a sentence — and a manual that says otherwise sends the operator
    looking for a bug that is not there."""
    text = MANUAL.read_text(encoding="utf-8")
    assert "have no entry yet" not in text
    assert "appear as bare tokens" not in text
    assert "The catalog translates twenty-two" not in text


# -- the code ----------------------------------------------------------------
def _callee(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _constants(node: ast.expr | None) -> list[str]:
    """Every string literal a value can evaluate to at this point."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _constants(node.body) + _constants(node.orelse)
    return []


def _assigned_reason(node: ast.Assign | ast.AnnAssign) -> list[str]:
    """The literals an assignment puts into a name called `reason`.

    Covers `reason = "fallback"`, the conditional
    `reason = decision.reason if … else "error"`, and the tuple form
    `reason, detail = "batch_no_rebind", …` that `_price_move` returns into.
    """
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    value = node.value
    if value is None:
        return []
    out: list[str] = []
    for target in targets:
        if isinstance(target, ast.Name) and target.id == "reason":
            out += _constants(value)
        elif (isinstance(target, (ast.Tuple, ast.List))
              and isinstance(value, (ast.Tuple, ast.List))):
            names = [e.id if isinstance(e, ast.Name) else None for e in target.elts]
            if "reason" in names:
                index = names.index("reason")
                if index < len(value.elts):
                    out += _constants(value.elts[index])
    return out


def _reason_literals() -> dict[str, set[str]]:
    """Every token-shaped reason literal at an emit shape, with where it sits.

    Three shapes, because the code writes a reason three ways: a keyword
    argument (`Decision(host=None, reason="model_locked")`), an assignment
    (`reason = "fallback"`), and a returned tuple (`return ("no_headroom", …)`
    from `_price_move`). A reason that is computed — `reason = decision.reason`
    — is not a literal and cannot be checked here; its source is.

    The keyword shape is scanned everywhere; the two statement shapes only in
    `proxy.py` and `placement.py`. Those are the modules that write the
    decision, and `reason` is a common variable name elsewhere (`config.py`
    returns `("hosts", …)` tuples, `service.py` says `"job"`), where a bare word
    is not a routing token.
    """
    found: dict[str, set[str]] = {}
    for path in sorted(RIPPLE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        routing = path.name in ("proxy.py", "placement.py")
        for node in ast.walk(tree):
            literals: list[str] = []
            if isinstance(node, ast.Call) and _callee(node) in EMIT_CALLEES:
                for keyword in node.keywords:
                    if keyword.arg == "reason":
                        literals += _constants(keyword.value)
            elif routing and isinstance(node, (ast.Assign, ast.AnnAssign)):
                literals += _assigned_reason(node)
            elif (routing and isinstance(node, ast.Return)
                  and isinstance(node.value, ast.Tuple) and node.value.elts):
                literals += _constants(node.value.elts[0])
            for literal in literals:
                if TOKEN.match(literal):
                    found.setdefault(literal, set()).add(
                        f"{path.name}:{node.lineno}")
    return found


def test_every_reason_literal_at_an_emit_shape_is_declared_or_log_only():
    """The tripwire. A new `reason="…"` in the request path must be declared —
    and then the catalog and §5.4 tests above force its sentence and its row —
    or put on `LOG_ONLY_REASONS` on purpose. Silence is not an option."""
    found = _reason_literals()
    # The scan must have seen the shapes it claims to see; a broken walker that
    # finds nothing would pass every assertion below for the wrong reason.
    assert {"thread", "delta_non_positive", "model_locked", "no_headroom",
            "batch_no_rebind"} <= set(found), sorted(found)
    undeclared = {token: sorted(where) for token, where in found.items()
                  if token not in REASON_SENTENCES and token not in LOG_ONLY_REASONS}
    assert undeclared == {}
