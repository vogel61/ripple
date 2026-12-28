# The pictures in docs/images — generated, do not edit

Every file in this directory comes out of one run of
`tools/mockup_snapshot.py`. The run starts a throwaway instance on a free
port, answers `/healthz`, `/stats` and `/config` from the test fleet in
`tools/mockup_fleet.py` (documentation addresses, node-a/node-b/node-c,
invented model names), renders the tabs in headless Chrome and writes the
pictures and this file. Nothing here was cut, scaled or retouched by hand;
a picture that looks wrong is a bug in the tool or in the style sheet.

| | |
|---|---|
| **Command** | `./.venv/bin/python tools/mockup_snapshot.py --manual-crops --screenshot docs/images/readme-fleet.png` |
| **Commit** | `8092fe9` |
| **Date** | 2026-12-28T21:56:49+01:00 |
| **Files** | 22 |

| file | pixels | bytes | shows | state |
|---|---|---|---|---|
| `dashboard-fleet-de.png` | 1440 × 1500 | 292360 | the Fleet tab, German, for install-de.md | admin |
| `dashboard-fleet.png` | 1440 × 1500 | 282002 | the Fleet tab, for install.md | admin |
| `dashboard-models-de.png` | 1440 × 1000 | 175941 | the Models tab, German, for install-de.md | admin |
| `dashboard-models.png` | 1440 × 1000 | 174850 | the Models tab, for install.md | admin |
| `manual-fleet-card.png` | 1408 × 1170 | 150034 | one node card: memory bar and metrics | admin |
| `manual-fleet.png` | 1440 × 1500 | 281811 | the Fleet tab: legend, two cards, §2 with the fleet block | admin |
| `manual-history.png` | 1440 × 1000 | 250417 | the History tab: filters, rows, footer | admin |
| `manual-keys.png` | 1440 × 500 | 70526 | the key page (/keys) | read-only |
| `manual-load.png` | 2808 × 1652 | 263007 | the load block: three tables and the fleet counters | admin |
| `manual-models.png` | 1440 × 1000 | 174758 | the Models tab: rows, fold, policy fields | admin |
| `manual-node-drain-timeout.png` | 2800 × 416 | 76190 | the deadline passing | admin |
| `manual-node-drain.png` | 2800 × 356 | 59086 | the drain dialog | admin |
| `manual-nodes-scan.png` | 2800 × 228 | 65445 | a sweep over a documentation range | admin |
| `manual-nodes.png` | 1440 × 1000 | 189983 | the Nodes tab, with a preview | admin |
| `manual-ops.png` | 1440 × 1000 | 203486 | the Operations tab with a maintenance window set | admin |
| `manual-params.png` | 2808 × 3236 | 692234 | the parameter table: node stripes, global rows | admin |
| `manual-restart.png` | 2808 × 438 | 114996 | the restart block (6.6) | admin |
| `manual-tabs.png` | 2792 × 130 | 11950 | the tab bar, six numbered tabs | admin |
| `manual-thread-busy.png` | 1420 × 268 | 28847 | one thread with a request in flight | admin |
| `manual-threads.png` | 1440 × 1000 | 150276 | the Threads tab: six conversations | admin |
| `manual-tooltip.png` | 672 × 454 | 79373 | a tooltip: definition and source | admin |
| `readme-fleet.png` | 2880 × 5690 | 1088774 | the Fleet tab, full height (the README picture) | read-only |

`state` is the tab's admin mode in that picture. `admin` means the demo
key was in `sessionStorage` when it was taken, so the masthead chip says
`admin` and the operator blocks drew live; `read-only` is the state a
fresh tab has — the chip says `read-only` and the write controls are
inert. Most pictures are `admin` because they are about the operator
blocks; the README picture and `/keys` are not.

Detail crops are clipped from the rectangle of the panel they show
(`getBoundingClientRect`, plus a few pixels of air) and rendered at 2×;
full views are the 1440 × 1000 viewport at 1×. `readme-fleet.png` is the
whole Fleet tab at 2×, the picture the README carries.
