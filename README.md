# RIPPLE

**R**outer **I**nference **P**olicy **P**roxy for **L**LM **E**ngines —
thread-based placement with residency protection in front of several **oMLX**
instances. It distributes requests, weighted, over the nodes and delegates only
when that makes sense.

![RIPPLE dashboard, fleet tab: seven-state legend, two nodes (one draining, one in maintenance), memory and load per node, distribution and load history](docs/images/readme-fleet.png)

The dashboard as it looks when it runs — six tabs, no installation required:
[`docs/dashboard-mockup.html`](docs/dashboard-mockup.html) is a snapshot of the
built page, generated from a running instance.

```
Client (opencode, Hermes, ...)
   │
   ▼
RIPPLE :8010  — sticky threads, weights 3:2, spillover
   │
   ├──► oMLX alpha :8000   weight 3
   └──► oMLX beta  :8000   weight 2
```

Full specification: [`docs/requirements.md`](docs/requirements.md).
Measured evaluation of the Olla proxy (why this is a custom build):
[`docs/olla-evaluation.md`](docs/olla-evaluation.md).
Competitive analysis — LiteLLM, the open-source field and the commercial
options, with the requirement matrix:
[`docs/competitive-analysis.md`](docs/competitive-analysis.md).
Measurements — what one node can do and what the fleet did:
[`docs/measurements.md`](docs/measurements.md).
Putting it into operation, including how to switch a client over:
[`docs/commissioning.md`](docs/commissioning.md).
Where the nodes stand, and why a site is a location and not a link:
[`docs/sites.md`](docs/sites.md).
The operator's manual — every panel and every control, with a chapter of its own
for the optimizer: [`docs/manual-en.md`](docs/manual-en.md).
Why a second Mac only helps when the work above RIPPLE is parallel:
[`docs/manual-en.md`](docs/manual-en.md) §9.

State: `ripple init`, `ripple discover`, `ripple doctor`, `ripple calibrate` and
`ripple quiet` exist, the distribution builds as `ripple-proxy`, and the suite
has 2,648 tests — 2,648 passed, 0 skipped, 437.63 s (`python -m pytest -q`,
22.12.2026; a snapshot with a date on it, not a target).
Start with [`docs/install.md`](docs/install.md) (English, the primary document)
or [`docs/install-de.md`](docs/install-de.md) (German).

## How does this compare to what already exists?

Four things are hard, and nothing in the field combines them: a conversation that
stays on one node, a weighted share that holds at *any* sample size (3:2 at five
threads as well as at fifty), knowledge of which model is **loaded** where, and a
refusal instead of an eviction.

The closest candidates each fail on a different axis. LiteLLM routes requests
between interchangeable deployments and has no concept of a resident model; SMG
has the best thread keys in the field and no residency; LocalAI wrote the only
eviction ladder worth copying and cannot front oMLX at all; Olla was measured
against these two machines and cannot express 3:2. For everything *around*
placement — keys, budgets, spend, a hundred providers — LiteLLM is the better
tool, and if you rent capacity the problem this project solves does not exist.

The full comparison, with sources, list prices and the requirement matrix:
[`docs/competitive-analysis.md`](docs/competitive-analysis.md) — as of
Nov 20th, 2026.

## Why not the oMLX cluster?

The cluster mode (JACCL/TB5) **splits one model** across machines — sensible only
for models that do not fit into a single machine. It does not distribute
requests. This project does the opposite: every model stays whole on one node,
the load is distributed.

## Routing: thread placement, not request distribution

The unit of placement is the **thread** (a conversation). It is bound to a node
on its first request and stays there — every follow-up turn, every tool round.
The 3:2 split arises because **new** threads go to the node that is furthest
below its target share:

```
deficit(node) = target_share(node) × (active_threads + 1) − threads_on_node
```

With 5 active threads that yields exactly 3 on alpha and 2 on beta, with 10
exactly 6 / 4. A thread releases its slot after `affinity.ttl_seconds`
(default 1800) without a request; short single requests (vision, classification)
hold a slot only for the duration of the answer.

Placement decides where a **new** conversation goes. An existing thread can also be
**moved** — when the fleet is faster with it somewhere else — and that decision is
the optimizer's: relative load picks the source, a measured `Δtotal` picks the
destination, and "move nothing" is a possible verdict. It is not a rule of thumb and
not "spread it evenly"; the manual gives it a chapter of its own
([`docs/manual-en.md`](docs/manual-en.md) §4).

Before placement, filters apply — each with a veto, each moving on to the next
candidate instead of aborting:

1. **Model filter** — only nodes that offer the model (`/v1/models`).
2. **Residency** (`prefer_resident`) — prefers nodes that already hold the
   model. Loading a 400 GB model cold costs 60–70 s.
3. **Slots** — `threads_on_node < max_threads`, and `inflight < max_inflight`.
4. **Eviction guard** — where a forecast exists, the node is refused if loading the
   model would evict a model that a running thread holds (or that is pinned). If no
   node can take the request without evicting, the answer is HTTP 503 naming the
   conflict. **Where no forecast exists** — the node reports no `residency`, the guard
   is off, or `resident_size` is unknown — the load is allowed **unchecked**, and
   oMLX's own LRU decides what goes. See *Protected and unprotected loads* below.

Capacity comes before the deficit rule: no new thread goes to a node with
`inflight >= spill_threshold` while another candidate still has room. If every
candidate is full, the request goes to the node with the largest relative
headroom `(inflight+1)/weight`.

Recognising that a request belongs to a known thread: header `X-Session-Id`,
otherwise a fingerprint over model + first user message (the system prompt is
**excluded** — it carries timestamps), otherwise a prefix similarity measure
that survives a compressed conversation.

## Protected and unprotected loads

RIPPLE starts two loads itself — a calibration, and the preload of a locked or pinned
model as soon as its node is healthy (`docs/manual-en.md` §1). Otherwise it only places
a request, and oMLX loads the model if it is not resident. Two kinds of load follow from
that, and only one of them is checked.

| | Protected | Unprotected |
|---|---|---|
| When | the node reports `residency` and `ceiling_bytes`, and `resident_size` is known for every loaded model | any of those is missing, or the eviction guard is off for that host |
| What RIPPLE knows | `sum(loaded) + new <= hard_threshold × ceiling` — or exactly which idle models would go | nothing; no arithmetic is done |
| What it does | refuses the host if a locked, pinned or running model would go (503 `model_locked` / `conflict`); otherwise allows it, or allows it after an idle eviction (`evict_idle`) | allows it |
| What you see | `x-ripple-reason: cold_load` or `evict_idle`, and the note on the request log line | `x-ripple-reason: cold_load` — **the same token**; the note `no_eviction_forecast`, `size_unknown` or `no_ceiling` appears only in `decision=` on the log line |

The 503 is therefore a statement about a forecast RIPPLE could make, not a promise that
no load ever evicts anything. When the guard is off, the protection is off with it —
visibly in `/healthz` (`guard_enabled` per host, `capabilities.eviction_guard` for the
fleet), but not in the response the client gets.

## What the weighting cannot do

- Models only one node offers (e.g. a large model that only alpha has) go 100 % there. 3:2 only
  applies to models **both** nodes offer.
- The smaller node pays a cold load whenever a spill lands on it and the model is not
  resident — 60–70 s for a 400 GB model. `warmup` is accepted but inert, warning at
  startup; a locked or pinned model is preloaded as soon as its node is healthy
  (`docs/manual-en.md` §1). Keep the model warm on the smaller node with a periodic
  request, or accept the load.
- The eviction guard needs `resident_size` and `final_ceiling` from the
  backend. Without them (adapter without `residency`) the guard switches itself
  **off visibly** — `eviction_guard: false` in `/healthz` and a banner in the
  dashboard. That flag is the fleet's AND, while `guard_enabled` is per host: a node
  whose guard is off still takes requests, and the load it allows is unchecked.

## Installation

```bash
git clone <repo-url>
cd ripple
./install.sh                           # finds python3, makes .venv, installs, offers init
# or double-click Install.command in the Finder
python3 -m venv .venv                  # Python >= 3.9 is enough (3.9.6 tested)
./.venv/bin/python -m pip install .    # `pip install .`, not `-e` — see below
./.venv/bin/ripple init                # port, nodes, oMLX key → config.yaml
./.venv/bin/ripple doctor              # says what is missing, ends in a real request
```

What success looks like:

- `ripple doctor` ends with `Result: OK — warnings only, nothing is broken.`
  (exit 0; with no warnings it says `Result: OK — nothing to fix.`). A `WARN`
  line is something to know, not a failure — e.g. `prefill` until the tour or
  the estimator has priced every pair, `utility` for an embedding or reranker
  without a prefill rate.
- `ripple init` runs the prefill tour by default: one cold 16 000-token prompt
  per (node, chat model) pair whose model two or more nodes offer, about a
  minute, written as `pp_tps` with `source: calibration`; `--no-tour` skips it.
- `ripple --config config.yaml` then answers on the configured port (default
  8010), and `/healthz` shows the nodes healthy.
- `ripple quiet [open|close|status]` is the measurement window (#281, #283):
  `open --minutes 30 --key NAME [--key … | --all] [--reason TEXT]` serves only
  the listed client keys for that long, `close` ends it, bare `ripple quiet`
  prints the status (`--base-url URL` points at another instance; exit codes
  `0` closed, `3` open, `2` usage error, also any failure). While it is open,
  other clients get `503` with `x-ripple-reason: quiet_window` and
  `Retry-After`; the admin routes, `/healthz`, the dashboard and loopback stay
  served. It lives in `placement.quiet_file` (`~/.ripple/quiet.yaml`), is
  bounded by `placement.quiet_max_minutes` (240), is carried in
  `/healthz → quiet`, and `POST/GET/DELETE /admin/quiet` open, read and close
  it.

`pip install -e .` needs `pip install -U pip setuptools` first on a bare
`python3 -m venv` (pip 21.2.4 / setuptools 58 on Apple's 3.9.6); `pip install .`
works as it is.

The full walkthrough — the init conversation, `doctor`, switching a client over,
the dashboard, key handling and the failures that actually happen — is
[`docs/install.md`](docs/install.md) — English, the source for translations —
and [`docs/install-de.md`](docs/install-de.md) in German.

If you are an agent: read [`AGENTS.md`](AGENTS.md) before your first edit; the
install walkthrough is [`docs/install.md`](docs/install.md) §3–4.

## Start

```bash
./.venv/bin/ripple --config config.yaml
# or double-click deploy/start-ripple.command
```

Then point the clients at `http://<host>:8010/v1` instead of `:8000`.

Validate without accepting requests (probes both upstreams, verifies the
`node_id` and prints the routing table):

```bash
./.venv/bin/python -m ripple --config config.yaml --check
```

Check at runtime:

```bash
curl -s localhost:8010/healthz | python3 -m json.tool
curl -s localhost:8010/stats   | python3 -m json.tool
open http://localhost:8010/            # read-only dashboard, reloads every 2 s
```

`/healthz` shows per host: health, offered models, loaded models, `inflight`,
`max_inflight` with `max_inflight_source` (`config` / `node` / `default`),
`scheduler.embedding_batch_size`, `identity_seen` (the `owner_hash` from
`/admin/api/device-info`) and `hardware`, weight, occupied thread slots, target
share, RTT and capabilities; fleet-wide it carries `quiet`, `calibration`
(unpriced chat pairs, `utility`, `utility_minutes`, `declined`) and
`threads.load_keys` (rates, `source`, `estimates`, `estimator`). The dashboard
shows an informational banner for unpriced utility pairs (no button, nothing is
sent). `/stats` shows requests, errors, affinity hits, spillover, fallbacks and
measured tok/s.

## Endpoints

| Path | Purpose |
|---|---|
| `POST /v1/chat/completions` | main path, with and without `stream: true` |
| `POST /v1/completions`, `POST /v1/embeddings` | passed through, same routing |
| `GET /v1/models` | merged model list of all healthy hosts |
| `GET /healthz` | fleet, models, threads, capabilities (FA-13) |
| `GET /stats` | counters and the last 200 routing decisions |
| `GET /config` | the effective configuration, secrets reduced to `set`/`none` |
| `GET /` | read-only dashboard, no CDN, no build step |
| `POST /reinit` | re-resolve all host addresses (after a site change) |
| `POST/GET/DELETE /admin/quiet` | measurement window: open, read, close (`ripple quiet`) |
| `GET /admin/load_keys`, `POST/DELETE /admin/nodes/{name}/load_keys` | read, set or clear `pp_tps`, `tg_tps` and the measured `pp_curve` (admin key) |

Every proxied response carries `X-Ripple-Host` and `X-Ripple-Reason`
(`new_thread`, `thread`, `ephemeral`, `cold_load`, `evict_idle`, `model_pinned`,
`fallback`, `quiet_window` — the `503` while a measurement window is open, with
`Retry-After`).

## Configuration

See `config.example.yaml` (commented). Short version:

| Field | Meaning |
|---|---|
| `listen_host` / `listen_port` | address of the balancer (default `0.0.0.0:8010`) |
| `hosts[].name` | stable identity — key for slots, affinity and logs |
| `hosts[].node_id` | declared cluster id from the optional `GET /api/cluster/node_id`; the machine identity is the `owner_hash` from `/admin/api/device-info` (`hosts[].identity_seen` in `/healthz`). Outside cluster mode a declared id that cannot be verified (the route answers `404` with the cluster feature off) no longer removes the host |
| `hosts[].addresses[]` | probing order, one address is used at a time |
| `hosts[].weight` | target share (3:2) |
| `hosts[].models[]` | allow-list: this host may serve only these models |
| `hosts[].api_key` | key sent upstream (`${VAR}` is expanded) |
| `hosts[].max_inflight` | optional override of the admission cap; `ripple init` does not write it. Unset (`None`) follows the node's `scheduler.max_concurrent_requests` from `/admin/api/global-settings`, then the default 8 |
| `hosts[].max_inflight_utility` | budget for embeddings and reranks alone; unset follows the `max_inflight` in effect |
| `hosts[].max_threads` | thread slots on this host |
| `hosts[].spill_threshold` | from how many concurrent requests the host counts as full |
| `hosts[].hard_threshold` | oMLX `memory.hard_threshold` — the admission target |
| `affinity.ttl_seconds` | how long a thread keeps its slot while idle |
| `affinity.header` | header carrying the session id (default `X-Session-Id`) |
| `placement.binding_strategy` | `deficit` (default), `consistent_hash`, `least_threads` |
| `discovery.interval_seconds` | how often models/residency are re-read |
| `placement.quiet_file` / `placement.quiet_max_minutes` | measurement-window store (default `~/.ripple/quiet.yaml`) and its upper bound in minutes (240) |
| `placement.curve_file` | the measured decode curve (default `~/.ripple/curve.json`) |
| `warmup` | accepted and **inert** (FA-16 not implemented); a non-empty list warns at startup; locked or pinned models are preloaded (`docs/manual-en.md` §1) |

The runtime overlay (`~/.ripple/runtime.yaml`) also carries the load keys:
`load_keys.<host>.models.<model>.pp_tps` / `.tg_tps` and a measured prefill
**size curve** `load_keys.<host>.models.<model>.pp_curve` — 2k / 8k / 24k / 64k
cold prompts from `tools/prefill_bench.py` (`--push URL` posts it to
`POST /admin/nodes/{name}/load_keys`), interpolated linearly at the thread's
`prompt_tokens`, clamped below the smallest measured size and held constant
above the largest (a dip repaired by a running maximum); the decision log names
the source (`pp_source=curve`, `pp=curve`). A pair without a curve falls back to
the scalar `pp_tps` (model level wins over node level), `placement.rebind.default_pp_tps`,
the ledger's `cold_pp_tps` and an 8 000-token probe.

## Tests

```bash
./.venv/bin/python -m pytest -q
```

The tests start stub upstreams (no real model, no oMLX needed) and check the
distribution, affinity, prefix similarity after compression, spillover, the
model filter, streaming, retry before the first byte, the eviction guard, the
address fallback and the capability reporting.

## As a service (launchd)

```bash
cp deploy/ai.ripple.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/ai.ripple.plist
```

Adjust the paths in the plist (project directory, python, config). Details in
`deploy/README.md`.

## Emergency operation

If the balancer itself is down, the node is still reachable directly on `:8000`.
That is the documented fallback (RB-1) — one line in the client configuration.

## Licence

MIT — see `LICENSE`.
