"""The favicon (issue #342): three rings in the wordmark's sage, on the page's plate.

What this file holds, and why:

- the two files under `ripple/static/` — the SVG every modern browser takes, the ICO
  for Safari before 26 and for anything that asks for `/favicon.ico` directly;
- the two `<link rel="icon">` lines in all three pages (dashboard, keys, glossary);
- the `/favicon.ico` route, so the default request is a 200 and not a JSON 404.

The ICO is parsed here with the standard library only (a 6-byte header and 16-byte
directory entries) — Pillow is a tool dependency of `tools/make_favicon.py`, not a test
one.
"""
from __future__ import annotations

import struct
from pathlib import Path

from ripple.dashboard import render_dashboard
from ripple.glossary_page import render_glossary_page
from ripple.keys_page import render_keys_page

from tests.support import host_config, make_config, stub_model_loaded

STATIC = Path(__file__).resolve().parent.parent / "ripple" / "static"

SVG_LINK = '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">'
ICO_LINK = '<link rel="icon" href="/static/favicon.ico" sizes="32x32">'


def _ico_sizes(data: bytes) -> list[int]:
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1), "not an ICO header"
    sizes = []
    for i in range(count):
        w, h = data[6 + i * 16], data[7 + i * 16]
        assert w == h, "an icon frame must be square"
        sizes.append(w or 256)
    return sorted(sizes)


def test_the_svg_is_the_ring_mark_in_the_wordmark_sage():
    svg = (STATIC / "favicon.svg").read_text(encoding="utf-8")
    assert "#9BBA7D" in svg, "the wordmark's sage is the one decorative tone"
    assert "#0b0d11" in svg, "the plate is the page background"
    assert svg.count("<circle") == 3, "a dot and two rings — the name"
    assert 'viewBox="0 0 32 32"' in svg


def test_the_ico_carries_the_three_sizes_a_tab_and_a_bookmark_use():
    assert _ico_sizes((STATIC / "favicon.ico").read_bytes()) == [16, 32, 48]


def test_all_three_pages_name_both_icons():
    for name, page in (("dashboard", render_dashboard()),
                       ("keys", render_keys_page()),
                       ("glossary", render_glossary_page("en"))):
        assert SVG_LINK in page, name
        assert ICO_LINK in page, name
        # FA-22: local only — a favicon from a CDN would be a request off the LAN.
        assert "/static/favicon.svg" in page and "/static/favicon.ico" in page, name


async def test_the_app_serves_both_files_and_the_default_path(
        stub_factory, ripple_factory):
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))

    svg = await harness.client.get("/static/favicon.svg")
    assert svg.status_code == 200
    assert "image/svg+xml" in svg.headers["content-type"]
    assert "#9BBA7D" in svg.text

    ico = await harness.client.get("/static/favicon.ico")
    assert ico.status_code == 200
    assert "icon" in ico.headers["content-type"]
    assert _ico_sizes(ico.content) == [16, 32, 48]

    default = await harness.client.get("/favicon.ico")
    assert default.status_code == 200
    assert default.headers["content-type"] == "image/x-icon"
    assert default.content == ico.content
