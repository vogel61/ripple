# RIPPLE — Operator's Manual

*Router Inference Policy Proxy for LLM Engines · for the person who runs it, not the person who wrote it*

---

**About the screenshots and the examples.** Every picture was taken from a running
RIPPLE dashboard with two nodes, six conversations and one machine that is only
ever previewed on the Nodes tab. The fleet is a test fleet: the addresses are
documentation addresses (`192.0.2.0/24`, `198.51.100.0/24`), the node names are
`node-a`, `node-b` and `node-c`, the node ids are invented, and the model names
in the pictures are invented as well. Nothing in the pictures is taken from a
production installation. The model names, sizes and rates in the running text are
examples too, but not all of them are invented: the ones from a real installation
— `DeepSeek-V4.1-Flash-1017-oQ4e-mtp` in §3.2, §5.6.3 and §7.1 is one — are
printed as they were, and the names in the two scenarios of §9 are made up. None
of them says anything about what your fleet runs or what RIPPLE supports. Your
own page will show your own numbers in the same places.

---

## 1. What RIPPLE is — and what it is not

RIPPLE is a window in front of your oMLX nodes, not a part of them. It accepts
OpenAI-compatible requests, decides which machine should answer each one, forwards
it there, and shows you what happened; it never patches or configures a model, and
it changes nothing in the oMLX installation. Most loads it only *causes*: a request
placed on a node that does not hold the model makes oMLX load it, and RIPPLE
supervises that load without starting it. Two loads it does start itself, both of
them because you asked for something and both of them named on the page: a
**calibration** (§6.3) loads the models it measures and unloads what it had to move
out of the way, and a **locked or pinned** model is preloaded as soon as its node
is healthy (§5.2.2) — the lock is a promise of residency, so RIPPLE pays it
without waiting for a request, displacing an idle unlocked model if that is what
it takes, but never a model that is serving. Nothing else asks oMLX to load or
unload anything. RIPPLE is not the only door, though: oMLX has an admin API of its
own — its web UI, its menubar, a script with the main key — and a load or unload
started there never passes through RIPPLE at all. RIPPLE only watches that happen,
and the page says so while it runs (§5.2.1). What it does own is *routing state* — which
conversation lives where, which (node, model) pair is switched off, which machine
is in maintenance — and it keeps that state in its own files under `~/.ripple/`,
never in oMLX's settings. If RIPPLE is stopped, the nodes keep serving on their own
ports and a client can be pointed straight at one of them; that is the emergency
path, and it is one line of configuration. The reason the distinction matters is
that everything you can do from the dashboard is reversible by definition: no click
on this page can leave a model missing, a setting changed, or a machine in a state
you cannot undo.

## 2. Installing in five lines

```bash
git clone <repository> ripple && cd ripple
python3 -m venv .venv && ./.venv/bin/pip install .
./.venv/bin/ripple init                     # writes config.yaml and the key store
./.venv/bin/ripple doctor --config config.yaml
./.venv/bin/ripple --config config.yaml     # the dashboard: http://127.0.0.1:8010/
```

That is the whole path for a single node on the same machine. The details —
Python floor, `uv`, the launchd agent, the key store, what lives where — are in
[`install.md`](install.md); this manual does not repeat them. Read that once
during installation and come back here to run the thing.

## 3. First start

### 3.1 `ripple init` — what the six questions mean

`init` asks, writes two files, and finishes by sending one real request through
the configuration it just wrote. Every question has a default in brackets;
pressing Enter takes it.

| Question | What it decides | Default |
|---|---|---|
| **Port** | Where the proxy listens. If the port is taken, `init` names the process holding it and offers the next free one. A port outside 8010–8099 is accepted but named with its consequence (the dashboard, `ripple doctor` and `ripple start` follow it) and confirmed once, default no — the range is documented, not enforced, and a typo like `8199` for `8099` should not pass as a decision. | `8010` |
| **Use these nodes?** | Whether the discovered addresses become the fleet. Without `--host`, `init` probes exactly one address, `http://127.0.0.1:8000`; a network sweep is a separate command (`ripple discover --scan …`). | yes |
| **Name, weight, models** (per node) | The name is the stable key for thread slots, affinity and every log line — pick something you will recognise. A node typed at the address question gets a suggestion (`local` for loopback, otherwise `node-…` from its `node_id`), and an empty answer keeps it. The weight is the target share of new threads: `3` and `2` mean 60 % / 40 %. The question takes whole numbers 1–20 and asks again on anything else — `abc`, `1.5`, `0` and `21` each get their own sentence instead of being silently replaced by the default; the configuration file itself accepts any positive float, so a hand-edited `1.5` stays valid. An empty answer takes every model the node offers — the whole offered list, utility engines (`markitdown`, `embedding`) included — and `init` names the non-chat models it included, with their type; answer `all` to keep the list empty and open for models added later — *everything this node offers*, now and in the future — and a written list is the node's seed (`hosts.<n>.models`), written exactly as typed, that freezes today's fleet — anything it does not name stays `not approved` (§5.2.4). The type is the node's own declaration and not always what an operator would call a chat model — a speculative-decoding draft model (`…-drafter`) is declared `llm`; name it out or hide it with the policy (§6.2). | `local`, `1`, empty |
| **Site name and networks** | Where the machine stands — a room, a building, a city — and the networks (CIDR) that belong to it. The site is checked against the address a node is actually reached through, by `doctor` and on the fleet card. A blank name means *no site*, and nothing is checked. | `local`, derived from the default route |
| **Scan the networks?** | Offered right after the networks, default **no** (a sweep is traffic on someone else's network). `y` sweeps every CIDR for oMLX on port 8000 and asks each node it finds name, weight and models; a node already in the fleet is skipped by `node_id`. |
| **The oMLX key** (per node) | Asked **before** the node list (issue #180), so the discovery line can carry the model count it actually read; taken from `$OMLX_API_KEY`, from `~/.omlx/api_key.txt` if it is there, or typed (not echoed). The first answer is the fleet default: every further node is asked `same oMLX key as node 1?`, because a fleet of clones is the normal case. A node that answers `401` with the key it was given is asked once more for its own — machines each with their own `~/.omlx/api_key.txt` are just as normal — and a key that differs is written as `hosts.<name>.api_key_file` — the value itself goes to `~/.ripple/secrets.yaml` (mode 0600), so the configuration can be shared without the keys in it (`ripple doctor` says `OK secrets` when that holds). An empty answer is valid and means read-only: the node then answers `401` on its model list, and RIPPLE can route but not see what the node carries. | the key if found |
| **The RIPPLE admin key** | Empty generates a 32-hex key, which `init` prints once (the dashboard's operator panels ask for exactly that key, so it has to be in your hand at the end of the install). A key you type is used exactly as given and never echoed — only its length is reported, and a short one is a legitimate choice, not an error. | generated |

What it writes: `config.yaml` (mode `0600`, containing the admin key) and
`~/.ripple/keys.yaml` (the client keys, mode `0600`). Two keys come out of it and
they are not interchangeable:

- the **client key** — printed exactly once, at the end. It is what Hermes,
  opencode or `curl` send as `Authorization: Bearer …`. Copy it now; afterwards
  only its masked form is ever shown.
- the **admin key** — asked for, or generated when you press Enter, and printed
  exactly once when it is generated (a key you typed is never echoed back). It
  unlocks the write controls on the dashboard and the `/keys` page, and it is
  also in `auth.admin_key`.

An existing `config.yaml` or key store is never overwritten: `init` refuses, names
the path, and points at `--force`.

### 3.2 `ripple doctor` — what green means

`doctor` runs a fixed list of checks against the configuration *and* the machines,
and prints one line per check with `OK`, `WARN`, `FAIL` or `SKIP`.

| Verdict | Meaning | Exit code |
|---|---|---|
| `OK` | checked, and fine | 0 |
| `WARN` | working, with a limitation you should know about — a node without admin rights, a site that does not match the address, a node that answers but reports itself unhealthy | 0 |
| `FAIL` | something is wrong and must be fixed — a port held by another process, a `node_id` that contradicts the configuration | 1 |
| `SKIP` | the check could not run, usually because no proxy was listening yet | 0 |

**Green means checked, not guessed.** The line that decides whether the
installation is usable is the last one: `completion` sends a real chat request
through the proxy. A report that is green everywhere except `completion` still
means nothing works.

Before the proxy runs, `dashboard` and `completion` are skipped, and so is `site`
while no node declares a location. `prefill` and `utility` also `SKIP` when no
service is running — the configuration names models without typing them, and
doctor will not guess whether a model is an embedding or a chat model — while
`quiet` reads its file without a service. Against a running proxy they run, and
the `port` line says so:

```
OK   python     3.13.9 (requires >= 3.9)
OK   config     /Users/you/ripple/config.yaml — 1 host(s), no warnings
SKIP rebind     one enabled node — a move needs a destination, so there is nothing to price
SKIP curve      one enabled node — a move needs a destination
SKIP prefill    one enabled node — a move needs a destination, so no pair has a price to lose
SKIP utility    one enabled node — a share needs a second provider, so no utility rate is missing
OK   quiet      no measurement window open
OK   secrets    no credential in this file — it can be pasted as it is; the keys are named by `*_key_file` references
OK   seed       every node names its models in `hosts[].models` — a model that list does not name is not permitted (default-deny)
OK   policy     the store and `hosts[].models` agree — no rule contradicts the seed
SKIP plist      no launchd job installed (ai.ripple.plist does not exist); `ripple -perm` installs one
OK   port       port 8010 is already serving RIPPLE 0.6.1
OK   node       node-a: http://192.0.2.10:8000 answered in 2.4 ms
OK   identity   node-a: node_id matches the config
OK   admin      node-a: admin rights (HTTP 200 on /admin/api/activity)
OK   offload    node-a: offload metadata absent — the admin list carries no offload fields (older oMLX)
OK   resident   node-a: no model runs offload without a published size
OK   site       node-a: 192.0.2.10 is inside hub (192.0.2.0/24)
OK   keys       /Users/you/.ripple/keys.yaml — 1 key(s), mode 0600, admin key set
OK   dashboard  http://127.0.0.1:8010: /healthz 200, dashboard page 7.3 kB, 1/1 node(s) healthy
OK   completion DeepSeek-V4.1-Flash-1017-oQ4e-mtp answered in 3661 ms via node-a
```

**The feature checks.** `rebind` names which enabled nodes carry a configured
`pp_tps` and which will be probed on first need; it is `OK` either way and never a
gate. `curve` reports how many concurrency levels are known per node, read from
`placement.curve_file` (§4.2). It is `SKIP` when `placement.rebind.enabled` is
false, or when fewer than two enabled nodes could receive a thread — a move needs
a destination — and it is `SKIP` as well when no model is declared on two enabled
nodes. Otherwise it is `OK` and names the levels per node, and it is `WARN` only
when the **file** is damaged: a `curve.json` that cannot be read is refused with a
sentence and left exactly as it was found. A level that is missing is not a
warning, because a missing level is interpolated, saturated or clamped rather
than refused. A fleet that was just installed therefore reports few levels or
none and still moves threads; `ripple calibrate --curve` (§6.3) is how you give
it measured points, and it is optional. `prefill` (renamed from `calibration`
in #295) is the offer the
dashboard banner makes: it names the chat `(node, model)` pairs on two enabled
nodes that have no prefill price, and is `WARN` for them, `OK` when every pair is
priced; the WARN names the command that runs the tour, `ripple calibrate
--prefill`. It reads the model type from the running service
(`/healthz → models[].type`), because the configuration names models without
typing them; with no service it `SKIP`s and says why, and so does `utility`,
which names utility models (embeddings, rerankers) without a prefill price — the
tour never visits them, so the estimator is their only author (§6.3), and the line
names the way out: `POST /admin/nodes/{name}/load_keys` with `model` and `pp_tps`. `quiet`
reports an open measurement window with its remaining time, read from
`placement.quiet_file` without needing a service (§6.1). `seed` warns when a node
has no `hosts[].models` seed (it would permit every model it offers), and
`policy` warns when the model-policy store contradicts that seed; the store wins
per pair. `secrets` checks that `config.yaml` carries no literal credential, and
`plist` checks the launchd job for an oMLX key it no longer needs. `offload`
warns when a node's admin model list (`GET /admin/api/models`) is unreadable —
offload metadata unknown, with `hosts[].api_key` as the way out — and
`resident` warns per model whose offload is active but oMLX publishes no
offloaded size (jundot/omlx#6669), naming host, model and the full estimate in
GB that the forecast uses (#320).

**The identity line and the machine.** The `identity` line checks the declared
`node_id` against the cluster id the node reports. The machine's own identity is
the `owner_hash` from `/admin/api/device-info` (`/healthz → hosts[].identity_seen`):
a hardware fingerprint that survives a rename, an address change and a cluster
route that is switched off. A declared `node_id` that can no longer be verified
(the cluster route answers 404) no longer removes the host from the fleet; a
wrong one still does. A shared hash is a fleet warning, and calibration entries
are keyed by `owner_hash` (see §6.3).

**The completion probe chooses a chat model.** `completion` sends one real chat
request through the proxy, and since #301 it picks the model from
`/healthz → models[]` rather than `models[0]`: a chat model some node holds now
(`routable`) first — no load at all — else a locked chat model that is not
`blocked`, else the first non-blocked chat model `/v1/models` names. Utility
models (embedding, reranker) are never candidates. A fleet with no chat model, or
one where every chat model is `blocked`, gets a sentence saying so instead of an
unrelated `503`.

`--json` prints the same report as data. The full check list, and what each one
asks, is in [`install.md`](install.md) §4.

## 4. The optimizer — moving one conversation, and what a move costs

**The idea.** Every thread — every conversation — holds its prefix cache on exactly
one node. That is what the cache is: the prompt the node has already read, kept warm
on that machine and nowhere else. Two things follow, and they pull in opposite
directions. **Move the thread** and the destination has to read the whole prompt
again before the next token appears — one full re-prefill, `prompt_tokens / pp_tps`
seconds, paid by the next turn. **Leave it** and the node carries one more long
stream on top of the ones already running there, and every stream on that node
decodes slower than it would alone. The optimizer's whole job is to decide which of
the two is cheaper — and it decides with measurements: the per-stream decode rate at
each concurrency level, per node and per model, as the fleet actually ran them. No
rule of thumb, no "spread it evenly".

### 4.1 The criterion: relative load picks the source, Δtotal picks the destination

Two questions, two different numbers.

**Where does a thread come from?** From the node with the highest **relative load** —
`1 − rate_now / rate_alone`, the fraction of its single-stream speed that is being
lost to sharing right now. `0 %` means the node still answers one stream as fast as
it would alone; `—` means nothing has been measured yet. A tie goes to fleet order,
so two scans of the same fleet decide the same way. A node that has never run the
model in question — no measurement at all, not merely a missing level — cannot be
scored and is not a source.

**Where does it go?** Not "the other one" — the node with the highest **Δtotal**:

```
[(m+1)·rate_dst(m+1) + (n−1)·rate_src(n−1)] − [m·rate_dst(m) + n·rate_src(n)]
```

with `n` the source's streams including the one that would leave, and `m` the
destination's before it arrives. Both sides are the fleet's **aggregate** decode
rate, before and after one thread moves, so batching is inside the number. The
destination is wherever that difference is largest, which is not the same as the
least loaded node. `Δtotal ≤ 0` is a decision too: the move does not happen, and the
reason names the number (`delta_non_positive`).

**Why an uneven distribution can be the optimum.** Every reader's first instinct is
"spread the threads evenly". The measurement says otherwise, because the aggregate is
not the per-stream rate. On the reference fleet (`docs/concurrency.md`, 400-token
prompt, 500 completion tokens, measured directly against each oMLX):

| concurrent | M5 per stream | M5 aggregate | M3 per stream | M3 aggregate |
|---|---|---|---|---|
| 1 | 62.5 tok/s | 62.5 | 27.8 | 27.8 |
| 3 | 20.6 | 61 | 21.7 | 64 |
| 6 | 16.9 | 99 | 11.9 | 70 |

Per-stream decode collapses with every extra stream, while the aggregate **rises** —
62.5 to 99 tok/s on the M5 at six streams. A node whose streams have slowed down
badly is therefore not automatically overloaded: it is producing more tokens per
second than it would with one stream. That is exactly why the criterion is the
difference of two aggregates and not the difference of two loads, and why the optimum
can be lopsided: the fleet is faster when one machine batches several streams and the
other carries one. Only when the marginal stream costs more in total than it adds —
where the aggregate stops growing — does moving it pay.

**And then the guards.** Δtotal is necessary, not sufficient. The move must also pay
off for the thread that moves: `gain = assumed_completion_tokens ×
(1/rate_src(n) − 1/rate_dst(m+1))` — the seconds its *next* answer wins — has to be at
least `placement.rebind.min_gain_seconds`, and at least `cost ×
placement.rebind.safety_factor`. The gain is measured over `assumed_completion_tokens`
and not over the whole conversation: it is what the next 400 tokens buy (the default).
A conversation that runs much longer than that is a different number, and the one knob
to look at when the optimizer seems too quiet.

### 4.2 What it has to know: `rate_h(n)`, per node and per model

The decision rests on one function: `rate_h(n)`, the per-stream decode rate at `n`
concurrent streams, for **one node and one model**. It is not a constant and not a
config value; it is measured from the traffic that actually ran. Since #218 a lookup
always answers, and the answer says how it was obtained.

- **Where it comes from.** The tachograph (`#83`): every probe tick takes a 5-second
  bucket of `(n, rate)` per node and model into a ring of 720 buckets — one hour.
  `/healthz` serves the last 900 s as `hosts[].series`, which stays **per model** —
  the curve prices moves from it — while the card reads the node aggregate
  `hosts[].series_node`.
- **What counts as a point.** Only *clean* buckets: `n ≥ 1` (a bucket in which nothing
  ran has no per-stream rate) and an integer `n` (a 5-second window that held one idle
  and one busy tick averages 1.5 — an artefact of the bucket width, not a concurrency
  level the node ever ran at). A level exists once **at least 3 clean buckets** agree
  on it: one bucket is an anecdote, and the optimizer must not divide by an anecdote.
- **The per-request sample channel (#332).** Beside the 5 s buckets, every completed
  request files one `(n_during_decode, rate)` sample: `rate` is
  `completion_tokens / generation_duration` from oMLX's usage, and `n_during_decode`
  is the mean number of in-flight `tg` streams over **that request's** decode interval
  — the time integral of the tg count (plus the `pp` requests past their prefill
  estimate, the non-streaming promotion of #211) divided by the interval's length. A
  streamed request marks the interval at its first token; a non-streamed one uses
  `generation_duration`, else its prefill deadline. The mean is rounded to the integer
  level the curve is keyed by (at least 1: a request that decoded is itself one
  stream). These samples are the curve's primary source — `curve()` and the flush
  read them first, and the ring's EMA buckets are only the fallback for a level no
  request sample covers. That is what keeps a still-fresh `n = 1` EMA from being
  filed under `n = 6` after a concurrency jump, and why one completed request is
  already a measurement at its own level (no three buckets needed).
- **How long that takes.** Three 5-second buckets at the same concurrency — about 15
  seconds of decode per node and model **per level**. A level the fleet never ran is
  simply absent from the measurement, and that is all it is: the lookup fills it
  (below), so an unmeasured level no longer makes a move unevaluable.
- **Where it survives.** Since #210 the ring is not the only copy. Every level the ring
  can price is also written to `~/.ripple/curve.json` (`placement.curve_file`), keyed
  node → model → level — the node key is its verified `node_id` where it has one, its
  configured name otherwise — with one point per level: `rate`, `samples`,
  `measured_at`, `last_sample_at` and `source` (`live` for a point the ring produced,
  `calibration` for one a sweep did). `HostRuntime.curve(model)` merges the two: the
  live ring wins per level, the file fills the levels the ring has none for, and the
  decision reads the merge unchanged. A level still needs its three clean buckets *in
  the ring*; a level only the file knows needs none, because it was measured once
  already. Live traffic keeps the stored points current — the mean over the window and
  its sample count, at most once a minute per node and model — so the file ages with
  the machine instead of freezing at the day it was written. Since #330 the flush is
  **incremental**: it submits only the 5 s buckets that arrived since the last flush
  (the same bucket is never counted twice), and a live level's mean is a **bounded
  rolling window** of at most `SAMPLE_CAP` (720) buckets instead of an average over all
  samples ever. `measured_at` is the moment the store wrote the point; `last_sample_at`
  is the newest sample window behind it — the two differ when a stable level is left
  alone. The write is atomic and `0600`; a missing file is an empty curve, and a corrupt
  one is refused with a sentence and left exactly as it was found. Since #218 the file
  is a **cold-start seed and the history** of what was measured, not a condition for
  moving a thread.
- **A sweep can produce it, and it is optional.** The decode half of a calibration
  (§6.3, `what=curve`) streams a fixed prompt at `n = 1 … placement.curve.levels` and
  stores `source: calibration` points. That is the answer for a level the fleet does
  not reach on its own — a fifth concurrent stream on a fleet that rarely runs four —
  and it is what turns an interpolated price into a measured one. Nothing requires it:
  the lookup below answers with or without it.
- **Nothing is missing: the total curve.** The table is no longer read level by level.
  Aggregate throughput `T(k) = k · rate(k)` is first made non-decreasing by
  **sample-weighted PAV** (pool adjacent violators, #330): a measurement cannot show a
  fleet producing fewer tokens per second because one more stream joined, so a dip is
  noise — but where the old running maximum let one upward outlier lift every higher
  level for ever, PAV pools a violating block into its weighted mean, weighted by the
  samples behind each level. The operator's own M3 reads 47, 67, 47, 53 tok/s aggregate
  for `k = 1 … 4`, which PAV repairs to 47, 56, 56, 56; a single high reading backed by
  a few buckets no longer drags level 8. Between two measured levels `T` is interpolated
  linearly. Above the highest measured level it is held constant — bandwidth-bound
  decode saturates — so `rate(k) = T(k_max)/k`; below the lowest it is clamped to
  `rate(k_min)`. Every lookup therefore returns a number, and the number says what it
  is: **measured**, **interpolated**, **saturated** or **clamped**. Before #218 a level
  nobody had measured at exactly the stream count a move would be priced at made the
  move unevaluable (`no_curve`), which on a working fleet meant never.
- **Effective concurrency.** A move is priced at the streams that are **running**, not
  the threads that are bound: `max(inflight, ceil(weighted_slots), 1)`. Seven bound
  conversations of which two are streaming price a move at `n = 2`. The consequence is
  worth knowing: an idle thread on an idle host is worth almost nothing to move, and
  stays where it is.
- **A price is needed as well, and it is now always obtainable.** The price of a move
  is `prompt_tokens / pp_tps(destination, prompt_tokens)`, so it needs the destination's
  cold-prefill rate **at the prompt's own size**. Five sources, in this order: the
  measured **prefill size curve** of that (host, model) — 2k / 8k / 24k / 64k cold
  prompts from `tools/prefill_bench.py`, stored as
  `load_keys.<host>.models.<model>.pp_curve` — interpolated linearly at the thread's
  `prompt_tokens`, clamped to the smallest measured rate below the smallest size,
  held constant above the largest, and a dip repaired by a running maximum of the
  rate; the persisted scalar `pp_tps`; the configured
  `placement.rebind.default_pp_tps`; the node's own last cold prompt, which the ledger
  already records (`cold_pp_tps`); and one background probe — 8 000 prompt tokens,
  `max_tokens: 1`, a few seconds of GPU, once per host and model per
  `placement.migrate.probe_cooldown_seconds` (900 s), and only for a model the node
  already has resident. The probe runs only when none of the earlier sources prices
  the pair (a curve counts as a price), and it is asked only when the node's decode
  curve can price the move at all: a node that has measured nothing is refused for
  `no_curve` before its prefill rate is ever read, so no request is spent on it — its
  curve comes from the traffic `choose()` sends there. The probe's prompt is sized
  from the measured `prompt_tokens / words` ratio — the first guess is
  `PP_PROBE_TOKENS_PER_WORD`, the floor below which the fixed cost of the request
  shows is 5 000 tokens, and the target is `PP_PROBE_TOKENS = 8000` — and the
  `pp_probe` log line names the size it measured (`prompt_tokens=…`, with `words=`
  beside it); the decision names the source it used (`pp=curve`,
  `pp=calibration`, …). While the probe is in flight the decision says `measuring`,
  and the next turn has the number.
- **And the thread's size.** A thread whose prompt size was never recorded is not moved
  (`price_unknown`): a price of 0 would look free.

**Nothing asks for a calibration.** There is no readiness verdict any more: `/healthz`
carries no `migration` object, the fleet page shows no banner, and `ripple doctor`
does not tell you to sweep (§3.2). What `doctor` reports is how many levels are known
per node, and it warns only when the curve **file** is damaged — never because a level
is missing. A move that meets a level nobody measured is priced from the total curve
above; a node whose prefill rate nobody measured is probed. `ripple calibrate --curve`
(§6.3) still exists and is still worth running after an install, because it makes the
first minutes better: it replaces interpolation with measurement.

**Where the scalar comes from.** The persisted `pp_tps` of a (node, model) pair is not
typed by hand alone: the prefill tour writes it for a chat model (§6.3,
`source: calibration`), the estimator writes it for the rest (`source: estimated`), and
a number the operator set is never overwritten. The two load keys `pp` and `tg` —
which share each produces, and how a pair without a rate falls back to the weight —
are in `docs/load-keys.md`.

### 4.3 What you see

**Two lines in block 1.** On each node card in the Fleet tab (§5.1) the `thread slots`
cell has two lines:

```
3 / 8
target 60 %
```

The first line is the slots in use against `max_threads` — how many conversations hold
a slot on this node right now. The second is the **target share** from the node's weight
(`3` and `2` mean 60 % / 40 %): an intention, not a measurement, and a property of the
node rather than of a model.

The **relative load** is the other half of the comparison and it is **not on the card** —
it is the cell's tooltip, in a sentence of its own:

```
Load 16 % — it is losing 16 % of its single-stream speed right now; 0 % means it runs at full speed.
```

That number is not a percentage of capacity: it is the share of the node's **own
single-stream rate** that is gone right now (`1 − current rate / solo rate`, from
`/healthz → hosts[].relative_load`). `0 %` means the node still answers at the speed one
stream alone would get; the figure rises as the streams it carries share the machine, so
a node at its target with a load near 100 % has nothing left for the streams it carries.
Read the two together: the target is the intention, the load is the reality; a node well
below its target with a low load is doing its share comfortably. When the load was never
measured the sentence says so — `Load not measured` — because without a measurement
nothing is being said about the machine, and `0 %` would say something. The two figures
used to stand side by side in the sub-label, and they read as target-versus-actual of one
quantity although they are two; `#224` moved the load into the sentence, where it is
explained where it is read. The reasoning is in `docs/dashboard-design.md`.

**One log line per move.** A move is an event, not noise, so it is logged at `warning`:

```
rebind thread=<key> src=<node> dst=<node> delta_total=<+tok/s> gain_seconds=<s> cost_seconds=<s> pp_rate=<tok/s> pp_source=<source> model=<model>
```

Read it left to right: which thread moved, from which node to which, what the fleet's
aggregate decode rate gained (`delta_total`, tok/s), what the thread's next answer gains
(`gain_seconds`), what the re-prefill costs (`cost_seconds`), the prefill rate the
move was priced with (`pp_rate`) and where that rate came from (`pp_source`: `curve`,
`calibration`, `estimated`, `operator`, `ledger` or `default`), and for which model.
`delta_total`, the two seconds and the price are the numbers the decision was made on
— if a move looks wrong, this line is the whole argument for it.

**Skips are quieter.** A scan that decides *not* to move logs at `debug`, one line per
scan: `optimizer_skip reason=… delta_total=… detail=…`. At the default log level you
will not see it; raise the level when you want to know why nothing happens.

The table below describes those log lines, not the History tab's `reason` column
(§5.4). The two vocabularies overlap — `delta_non_positive` is both — but a skip
reason is not automatically a column token, and the column has its own table.

| reason | what it means |
|---|---|
| `ok` | a move was made — the `rebind` line above |
| `delta_non_positive` | the move was evaluated and the fleet total would not rise; `delta_total` carries the number |
| `measuring` | the destination's cold-prefill rate is being probed; the decision is repeated on the next turn, with the number |
| `price_unknown` | the thread's prompt size was never recorded, so the move cannot be priced |
| `cost_exceeds_ttl` | the re-prefill would outlast the slot's remaining TTL |
| `min_gain` | the thread's next answer would gain less than `min_gain_seconds` |
| `cost_not_repaid` | the gain does not beat the cost by `safety_factor` |
| `cooldown` | this thread moved inside `per_thread_cooldown_seconds` |
| `budget` | the hourly move budget is used up — the optimizer's or rebind's |
| `batch_no_rebind` | the only idle threads are batch threads; their TTL is too short to amortise a prefill |
| `no_target` | nothing is idle anywhere |
| `disabled` | `placement.optimizer.enabled` or `placement.rebind.enabled` is false |

**In the thread list.** The moved thread keeps its key, its model and its turn count;
what changes is the **host** column (§5.3). It also shows up freshly idle — `0 s idle`
— and its remaining-slot countdown starts again at the full TTL, because the move
stamps the thread as seen now. The fleet's `rebind` counter (§5.1; glossary
**Rebind**) goes up by one — for the period that counter answers for, not for the
life of the process.

### 4.4 The knobs

All under `placement` in `config.yaml`; a change needs a restart.

| key | default | what the value does |
|---|---|---|
| `optimizer.enabled` | `true` | `false` starts no scan task at all — one `info` line at start-up, and the fleet never moves a thread on its own. The per-request guards have their own switch (`rebind.enabled`); both must be on for a move. |
| `optimizer.interval_seconds` | `30` | The scan period. One scan moves at most **one** thread, so this is also the fastest possible pace of moves. It must be greater than 0 — the configuration is refused otherwise, because a zero interval is a busy loop, not a schedule; the loop floors it at 1 s. |
| `optimizer.max_moves_per_hour` | `4` | The optimizer's own budget; `0` means no limit. It sits **on top of** `rebind.max_per_hour` (also `4`), which counts every deliberate move including the optimizer's — so the effective ceiling is whichever runs out first. |
| `rebind.min_gain_seconds` | `2.0` | The floor for `gain_seconds`: a move must buy at least this much for the thread's next answer or it is churn. Raising it makes the optimizer quieter, not smarter. |
| `rebind.safety_factor` | `1.5` | The gain must exceed the prefill cost by this factor. `1.0` would accept a move that only breaks even; the margin is the point, because the cost is paid in full and the gain is an estimate. |
| `rebind.per_thread_cooldown_seconds` | `600` | After a move the thread is out of the candidate list for this long — a flap guard: a thread that just paid its prefill must not pay it again ten seconds later. |
| `rebind.default_pp_tps` | `0.0` | A fallback price for nodes without their own `pp_tps` or size curve. `0` means **not measured**, not infinitely fast — but it is no longer fatal: a node with no configured rate is priced from its measured size curve if present, else its own last cold prompt, and failing that from a background probe (§4.2), so `0` costs a `measuring` turn on the first move, not the feature. Set the key to give a new node a price from its first request. |
| `migrate.probe_cooldown_seconds` | `900` | The cooldown between two prefill probes for the same host and model. One probe is 8 000 prompt tokens with `max_tokens: 1` (a few seconds of GPU), and it runs only for a model the node already has resident and only when no size curve or persisted rate prices the pair; this key is how often the number may be refreshed. Lowering it reacts faster to a change in the machine and costs more GPU time. |
| `curve.levels` | `4` | The range a decode sweep measures: `n = 1 … levels` and no further. It is no longer a floor the optimizer expects on every candidate host — a stream count above it is priced from the saturated total curve (§4.2) — but a level above it can only be *measured* if the sweep is asked for it, so raise it on a node that really runs more streams than this. The rest of the sweep's shape (`samples_per_level`, `prompt_tokens`, `max_tokens`) is in §6.3. |
| `max_tokens_default` | `0` | The ceiling RIPPLE writes into a request that names none. `0` sends nothing and leaves the decision to the node — which is the default, because most clients never name one and oMLX reads a missing `max_tokens` as the model's whole context window: substituting a value would cut the answers of the majority. Set it (e.g. `16384`) when a client that hangs up *invisibly* (a dead NAT, no FIN) must not be able to decode for an hour; the ordinary hang-up is already handled by the watcher below. A client that sets its own value keeps it, and a value above the model's context length is answered `400`. |

**A client that hangs up takes its generation with it.** RIPPLE races every upstream
send against the client connection; when the client goes away the upstream request is
cancelled, the node aborts the generation, and the slot is free at once. The request
log says so (`status=499 note=client_gone after 0.6s`) instead of recording a
completion nobody received. Before `#212` a client with a 120 s timeout could leave a
node decoding for an hour.

Two more conditions are not knobs but explain most skips: the destination must already
have the model **loaded** (a cold load on top of a prefill never pays), and the cost
must fit in the slot's remaining TTL. Both follow the same rule — the move has to be
repaid by the conversation that is still there.

### 4.5 Where it does not help

- **One client, one thread.** A thread is the unit: all of its streams move together.
  A single agent with one conversation cannot be spread over the fleet, and with two
  threads in the whole fleet any 3 : 2 weighting is arithmetically meaningless. The
  optimizer will correctly decide to move nothing.
- **A very long context.** The price of a move is the *whole* prompt, and a thread with
  hundreds of turns of history is a prefill the next answer rarely repays — the cache
  is worth more where it is. The candidate list is ordered cheapest-first for this
  reason: the small conversations move, the big ones stay.
- **A node that has never run the model** is invisible — not a source, not a
  destination: there is no measurement to score and no cold prompt to price. A node
  that is merely missing a *level* is not invisible; that is what the total curve is
  for (§4.2), and a node with no configured `pp_tps` is probed rather than skipped.
- **A fleet with no idle thread** has nothing to move (`no_target`). The optimizer only
  ever moves threads that are not working: it never interrupts a request to rebalance,
  and it never runs in the request path.
- **It does not make a single request faster.** It changes who shares a machine. If one
  node is slow for a reason that is not concurrency — a cold model, a busy disk, a WAN
  link — no placement decision fixes it.
- **A prompt no node has room to prefill.** A prompt whose prefill would push a node
  past its admission target is not placed there: oMLX's own prefill guard would evict a
  resident model to find the transient, a locked one included (§6.2). The request is
  refused with 503 `prefill_headroom` (§5.4) when no node has the headroom — moving the
  thread would only move the same prefill to another node.

## 5. The dashboard

Open `http://<host>:8010/`. One page, no CDN, no build step, refreshed every two
seconds; the time in the masthead is the moment of the last pull, not a clock
that keeps running. The open tab is the URL hash (`#fleet`, `#models`,
`#threads`, `#history`, `#ops`, `#nodes`), so a reload and a language switch both
land where you were. The language selector in the masthead carries sixteen
catalogs; the choice is stored in the browser (`localStorage['ripple_lang']`).

**The Glossar button.** Immediately left of the language selector sits a button
labelled in the page's own language — `Glossar (Glossary)` in German,
`Glossary` in English — and it opens `/glossary` in the same tab, with a link
back to the card. The page carries the vocabulary of §10: one entry per term,
the prose in English, the cross-references as links. Its heading and the one
line above the entries follow the language the button carried; the button is a
link, so it works with JavaScript off. The page and §10 of this manual are the
same file (`docs/glossary.json`) — a term added there is on the page and on the
paper in the same build, which is why the section below is generated rather
than typed twice.

**A fix reaches the page on a plain reload.** The stylesheet and the script are
linked as `/static/dashboard.css?v=<mtime>` and `/static/dashboard.js?v=<mtime>`
— the mtime of each file, not a release number. With the mtime in the URL every
edit is a new URL, and a reload is enough. Since #345 the server also sends
`Cache-Control: no-cache` on `/static` (`_RevalidatingStaticFiles` in
`ripple/proxy.py`): before that `StaticFiles` sent `ETag` and `Last-Modified`
but no `Cache-Control`, so a normal reload could show yesterday's CSS while the
server already served today's, and the i18n catalog — fetched without a version
query (`/static/i18n/de.json`) — could stay stale after a deploy and make the
page print raw ids. `no-cache` means revalidate before use, and the `ETag` makes
that a cheap `304`.

Six tabs, in the order the page numbers them:

![The tab bar](images/manual-tabs.png)

| Tab | Answers |
|---|---|
| **1 Fleet** | What are the machines doing right now, and how is the work split? |
| **3 Models** | Which model is loaded where, how big is it, and what is switched off? |
| **4 Threads** | Who holds a slot, on which node, and for how much longer? |
| **5 History** | Why did the last requests land where they landed? |
| **6 Operations** | The six operator actions, and the parameters in force. |
| **7 Nodes** | Which machines serve the fleet — add one by address, take one out with a drain. |

**The update hint (issue #123).** Once a day — and once right after the start,
in the background, after the page is already answering — RIPPLE asks the public
GitHub releases API whether a newer release exists. If one does, the line under
the masthead's tagline says so in the page's language and names the command:
`ripple update`. It is a link to the release page and nothing more: RIPPLE
downloads and installs nothing, and the command it names runs the test suite
before it restarts anything. The interval is `update.interval_hours` (24 by
default); a fleet that runs for weeks therefore hears about a release published
after its start, without a restart.

The hint only ever points forward. A checkout that is *newer* than the last
public release — the normal state of the internal forge branch — reads `current`
and shows nothing, and a check that cannot answer (no internet, a timeout, no
release published yet) is a silent `unknown`: no warning in the log, no line in
the header. A pre-release counts as older than its final, so an operator running
`0.3.0rc1` is told when `0.3.0` lands. `update.check: false` in `config.yaml`
turns the request off entirely, for a machine that has no internet and should not
spend a timeout on it every start. The result is in `GET /healthz` → `update`
(`state`, `latest`, `url`, `checked_at`), next to `version`.

The last tab is the only one that changes the fleet itself rather than something
inside it, which is why it sits at the end and has a number of its own instead of
being a seventh block in Operations (§5.6).

Everything that writes — calibration, maintenance, model policy, the padlock,
replication, restart, and the node tab — sits behind the admin key. Enter it once
on `http://<host>:8010/keys`;
it stays in that browser tab (`sessionStorage`), is sent as a bearer token on each
call, never appears in the URL and is never rendered into the page. Without it the
controls are greyed out and say why.

**The admin chip in the masthead (issue #130).** Next to the language selector
there is a small chip that says which tab you are looking at: `read-only` with an
open shackle and a muted tone, `checking…` while an answer is on its way, `admin`
with a closed shackle in the accent colour. Click it and a single password field
opens under it; `Enter` sends, `Escape` closes without writing anything. The page
does not trust the string it is about to store: it sends the key to
`GET /admin/models` first and only writes it to `sessionStorage` after a `200`.
A `401` keeps the field open and says so (`key rejected — check it against
auth.admin_key in config.yaml`), and the key never reaches the storage — a wrong
key must not be able to look like a working one on the next reload. Any other
refusal is shown in the server's own words. Once the key is accepted the
operator blocks are redrawn immediately, without a reload; `sign out` next to the
chip clears the key and makes them inert again. The tooltip on the chip names
where the key lives: `sessionStorage`, this tab only — never `localStorage`, so
closing the tab is a sign-out. A key you entered on `/keys` is checked the same
way at start-up, with the one request the page already makes for the padlock
warnings; if that request does not answer `200`, the key is dropped instead of
being claimed.

**The pictures in this manual show the tab in admin mode.** They were taken with
the key in the tab, because what most of them are about is the operator blocks
working; a fresh tab is `read-only` until someone enters the key, and
`docs/images/MANIFEST.md` names the state of every picture (`admin` or
`read-only`) next to its size.

### 5.1 The Fleet tab

![Fleet tab](images/manual-fleet.png)

**The legend** at the top names the seven node states — `healthy`, `loading`,
`degraded`, `maintenance`, `down`, and the two an operator can put a node into:
`draining` and `disabled`. The state is carried by colour *and* shape — a filled
circle, a half circle, a filled triangle, an open square, a white droplet, a
cross and a grey hollow triangle — one shape per state, so it survives greyscale
and red-green colour blindness. The last two are the operator's: `draining` is a
white drop, because the node is still there and only running out; `disabled` is
the outline of the `degraded` triangle in grey, because it is the same node,
only switched off deliberately and with a way back.

**The banners above the cards.** Since #218 there is no readiness verdict to wait
for — the page used to print `Thread migration cannot fire: …` whenever the curve
was missing a level, but the curve is now interpolated, saturated or clamped
(§4.2), a missing prefill rate is probed, and the reason a move did not happen is
in the request log (`measuring` for the one turn a probe takes). What the page does
print above the cards is the state that needs saying: `banner.no_guard` when a
backend delivers no residency or capacity signals, `banner.no_identity` when the
address would have to count as identity, `banner.quiet` (with `banner.quiet_reason`)
while a measurement window is open (§6.1), `banner.calibration` for the unpriced
chat pairs with one `Decline <pair>` button per pair (§6.3), and the informational
`banner.utility_rates` for unpriced utility models — no button, nothing is sent.
The calibration banner's tooltip quotes the consequence sentence; warnings and
foreign-load notes join the same strip.

**One card per node.** Reading a card from the top:

- the **name**, the **state chip**, `role · site` — `ENTRY · HUB` on node-a,
  `WORKER · LAB` on node-b — and the **origin chip**, `from config.yaml` or
  `added at the page` (see below);
- the **address in use** (not the first one in the file: the one that actually
  answered), how many addresses are configured, and how often the node has
  switched between them;
- the **machine line** under the head: the first eight characters of the node's
  `node_id`, chip and variant, GPU cores, memory, the load rate
  `1 ÷ load_seconds_per_gb` in GB/s (one decimal, `—` when missing or
  non-positive), and the cache (`Cache 15 GB`, `Cache off`, `—`; the SSD cache
  size and directory in its tooltip). Its source is `/healthz → hosts[].hardware`
  (`chip`, `variant`, `chip_name`, `gpu_cores`, `memory_gb`,
  `load_seconds_per_gb`, `load_rate_gbs`, `owner_hash`, `cache` with `enabled`,
  `hot_cache_max_size_gb`, `ssd_cache_max_size_gb`, `ssd_cache_dir`), refreshed
  every 600 s; a missing value is `—`, never `0`. The payload's `owner_hash` is
  the machine identity (`/healthz → hosts[].identity_seen`), not shown on the
  card: a changed hash under an unchanged name is the trace a hardware swap
  leaves;
- the **memory bar** — see below;
- a **loading line** while a model is being loaded, with the model, its size and
  an estimate of the remaining time;
- six **metrics** of equal width: `inflight` against `max_inflight` — the cap
  **in effect**, resolved in one place: a written `hosts[].max_inflight` wins,
  else the node's own `scheduler.max_concurrent_requests`, else RIPPLE's default
  8; `/healthz → hosts[].max_inflight_source` says which (`config`, `node`,
  `default`), and `hosts[].scheduler` carries `max_concurrent_requests` and
  `embedding_batch_size` beside the hardware. A `spill_threshold` above the node's
  cap is reported once in the log and never rewritten — the host counts as full
  at the cap. The cell's tooltip names the threshold from which new threads spill
  to another node. Also `thread slots` against
  `max_threads` — with the node's target share on the second line of that cell and its
  **relative load** in the cell's sentence, the number the optimizer decides on (§4.3) — `curve`,
  the concurrency levels this node has a measured decode rate for (`1–4`, `1, 3`, or
  `—` for none), which is where the lookup starts; a level that is not there is
  interpolated, saturated or clamped, never a refusal (§4.2) —
  `RTT` in milliseconds, `tok/s` — the node's throughput, the sum over every model it
  ran in the last bucket, with the age of that bucket and, where it applies, the word
  `held` or `incomplete` — and
  `cache` as a full-width row beneath them: the prompt tokens the last request
  found in the cache against that request's prompt, with the share that was
  cached, and the sample count and the last request's prefill and decode rates in
  the tooltip;
- a **footer** with the node's oMLX version — the only value there in the full
  foreground tone, because it is the one that says which build the node runs —
  whether the eviction guard is on, how many models it offers, how many of those
  are loaded and routable, and its request and error counters;
- the **maintenance row** — the three window buttons, disabled until the page is
  unlocked.

**The tok/s series** under the metrics is the node's throughput over the window
named at its right edge — one line, the sum over the models the node ran, in 5-second
buckets. The plot is 46 px high and carries no y-axis — a scale there would be smaller
than its label — so the pointer does the reading. Its zero is the card's separator
line directly below: the plot has no padding of its own, so a rate of 0 sits on
that rule instead of floating 9 px above it. The rate cell above shows the last
bucket of the same series. The
pointer snaps to the bucket under it, draws a 1-px crosshair at that x, and the
single legend mark at the top takes the number of that bucket; only the card under
the pointer shows a readout, the others
keep their legend. The probe runs every
10 s into 5-s buckets, so every second bucket is empty by construction and the
line draws across it: a bucket without a sample of its own reads as the value of
the segment that crosses it, marked with a leading `~`, and only a run of two
empty buckets — a lost tick, an absent node — reads `—`, exactly where the line
breaks. The same `~` marks a bucket whose total is not fully measured: a rate
carried over while a generation runs, or a model that ran without one. A finger
has nothing to hover, so there the block's `aria-label` carries
the last value instead. A node without samples keeps its frame and
says `no samples yet` in the area, so the card does not change height.

**Distribution** answers the question the weights are for: per model, one block
with one row per node, showing the target share, the actual share, the difference,
and the model's rates. Since #343 the **period selector sits at the head of this
block**, since #344 under the §2 heading rather than above it, and sticks under
the tab bar from here to the end of the load block — one choice, one span, for
this block and 2.1 together; 2.1 has no selector of its own any more, its
captions keep naming the span. One rate column per block is **now** — the
newest 5 s bucket — and the header says so: the word `now` stays in the head,
and the column carries a neutral grey band over header and cells so a live value
is told from a period value at a glance. The band means momentary values, and
the legend says so in the §2 block head beside the hint — a small chip that
itself carries the band (`grey background = momentary values`,
`sec.dist.now_legend`), and since #349 the same chip sits in the §3 (Models)
block head beside its hint, because that table draws the band too. The columns beside it are the selected
period: `⌀ tok/s`, the decode rate of one request over the span (completion
tokens over the seconds the node spent generating, a dash below 30 s of
generation), and the requests column, from the same ledger the load block reads
(`load.hosts[].models`) rather than from the 900 s window. In the model blocks
the per-request rate of the newest bucket is no longer a column of its own: it
sits in the tooltip of the `tok/s` cell (`÷ n`). The fleet row keeps both live
numbers — `tok/s now` and `per request ÷ n` — and gains `⌀ tok/s` over the
period; its requests column follows the period as well. The actual share, the
target and the difference are now-values as well (target share, share of bound
slots) and carry the same neutral now band since #344 — header and cells, outer
edges only; the period columns are `⌀ tok/s` and requests alone. The grey
comparison band with the bracket from #277 is gone since #344: next to the
neutral now band its grey read as a second `now`, and the three headers carry
the group. On a wide container the fleet row also gets wider numeric columns:
at 900 px of block width and more the seven numeric columns take 72–112 px
instead of 58–95 px, which leaves the bar 583 px at 1440 px instead of 735 px;
the model blocks keep their narrower tiers. Below 568 px of block width the two
rate columns do not fit — six tracks already take 320 px — so each row carries
both numbers in a line of its own under the node name, with the labels of the
columns they replace. Not in a tooltip: on a phone there is no hover, and the
hidden cells cannot be tapped at all.
The actual share is **that model's own**: its slots against its own,
not the fleet's, so a model that runs on one node only reads 100 % there and 0 %
on the other. For a decode-keyed chat model the target is that model's decode
share (`models[].hosts[].target_share`, from `threads.target_share_tg`), and the
column's sub-label says `decode share`; a non-decode model — an embedding or a
reranker — has no per-model target and falls back to the node's weight ratio,
the same 60/40 in every block, with the sub-label `node weight`. What used to sit in every
block, the balance of all bound slots across the fleet, stands once above them — as
a block of its own with one row per node and the same labelled columns as a model
block, because two percentages in a fixed order name no node and read like a
slot calculation. The actual share is measured in one of three keys, and the column
header says which one is in force. A model that holds conversation slots is
measured in **thread share**. A model that holds none — an embedding or a
reranker by design, or a chat model with no bound thread in the window — is
measured in **request share**: its requests in the selected period
(`load.hosts[].models[].requests`; the 900 s window `hosts[].requests_by_model` on
a server that names no period), because 0 of 0 slots is not a measurement.
The third key is **work share**, for an embedding or a reranker: the tokens the
nodes themselves reported for that model in the same 900 s window
(`hosts[].work_by_model`), which the note under the block names in tokens
(`12 480 tokens`). It is off by default; `dashboard.utility_share: work` turns it
on, and it is the honest number here because fifty one-document reranks are not
fifty fifty-document reranks. A model without work data in the window falls back
to the request key, and the block says so. For a decode-keyed chat model the
target share stays the decode share in all three cases; for a utility model,
which has no decode share, it stays the weight's quotient — so the difference
still means what it says: the target asks for 60/40 (or the measured decode
ratio), the traffic may run 75/25. The note underneath names the currency the bar
and the difference are measured in — thread slots, requests or tokens — and says
why when a block has no share to show.

**`dashboard.utility_share`** in `config.yaml` decides which of those keys the
block speaks: `requests` (the default) or `work`. It is the page's own switch —
the page reads it from `GET /config`, next to the rest of the dashboard summary
— and it changes nothing about where a request goes; a restart applies it. Any
other value is refused at load: RIPPLE names the file and the key and the
process does not start, because a silently ignored switch would leave you
reading a number in a currency you did not choose.

**What earns a row.** A model is listed when it holds a thread, or served a
request in the selected period, or is loaded and routable on at least one node —
`loaded && dispatch` on that node's entry. The third case is why a resident
model keeps its block while it is idle: 0 slots, 0 requests, `—` for the actual
share and the difference, and `no warm thread` where the bar would be. A
slotless model that did serve requests keeps its block on the request key
instead, so its bar and its difference are real numbers. Entries oMLX keeps for
itself (`dispatch: false`) and models that are not loaded get no row at all. A
node row inside a block follows the same rule from the other side: it appears
when the node would dispatch the model, or held a thread or a request there.
At 30 days this brings back a model that has been idle for weeks — one period,
one row set, here and in the model table of 2.1.

**Hide models without traffic.** The same bar carries a toggle — `hide models
without traffic`, off by default and remembered in the browser. On, a model block
folds into one line at the foot of the block, `+2 models without traffic in the
period`, when it served no request in the selected period, holds no bound thread
and is not loading; clicking that line expands them again for this view. A model
that holds a slot is never folded, and the fleet row never is. Off is the default
on purpose: a resident model called every fifty minutes would blink out after
fifteen minutes (#107). A server that names no period has no bar and no toggle.

![The load block: the three tables and the fleet row](images/manual-load.png)

**Load per host** is the ledger: five *exclusive* states per node — idle,
loading, prefill, mixed, decode — drawn as one bar whose width is the sampled
time, plus the work behind it (requests, prompt and completion tokens in
millions). The bar's percentages divide by `sampled_seconds`, the time the node
was actually observed; the five states cover about 99.9 % of it, the rest is
lost ticks (0.1–2.5 %). **Hide idle** takes the idle state out of the sum: the
percentages then divide by the sum of the states shown, so the bars always add
up to 100 % (until #344 they divided by `sampled_seconds − idle` and summed to
97.5–99.7 %). The hint above the bar names the selected period since #344
(`… sampled every 10 s · period: 7 days`); a server without `load.period` keeps
the plain hint. The period selector stands under the §2 heading at the head of
the Distribution block and sticks there for this block too: its five spans —
`15 min`, `24 h`, `7 days`, `30 days` or `since reset`, the default and the
ledger's own span — answer for all three tables here and for the period columns
above. The choice is remembered in the browser and sent to the service as
`?period=`, so the tables, both total rows and the distribution always answer
for the same span. Under the bar stands the nodes' own count from their SQLite
database — a second book beside the ledger, never added to it, and comparable
only when the block answers for **7 days** or **30 days** *and* the ledger's own
history reaches back to the window's start. The node knows
`today`, `7d` and `30d` and nothing else, and `today` begins at midnight rather
than at the block's window, so for `15 min`, `24 h` and `since reset` the row
says that instead of printing a number. A ledger younger than the window is the
third case: the row then names how much of the span the block really covers
(`2.9 h of 7 d`) and says that the difference to the node's count is missing
history, not traffic past RIPPLE (the picture stands on `7 d`, that case). Where
the two can be read together the gap is expected: the node
counts every request that reached it, including the ones RIPPLE refused before
choosing a node — in the database, never in the ledger. The sum row at the
bottom is set off by a 1-px axis across the full row
width, 9 px above it and 11 px below the row above — not by a frame: a ring in a
neutral grey groups with the segments instead of separating from them, while the
hairline sits in the gap and costs no layout. The row itself is one lightness
step brighter than the bars it sums, not taller: a taller bar would be the only
tall element in the block and would take the first glance away from the nodes.
`Reset` zeroes the ledger and needs the admin key. It asks first, in a sentence
that names the requests, the prompt and completion tokens and the window they
were recorded over — and says that the buckets behind `15 min`, `24 h`,
`7 days` and `30 days` go with them; cancelling leaves the block as it was.

The section carries **three** tables — per node, per API token, per model — and
is titled after all three (`Loads (hosts, API, models)`) since #240. Before
that it was called *Load per host*, which was the name of the first table: the
token table (#208) stood under a heading that did not mention it. Each table now
has its own caption above it. Under them stands a fourth block, the fleet's own
counters — eight cells, not a table, because the fleet is not a dimension like a
node, a key or a model: there is one fleet, so there is nothing to group by.

**Load per API token** sits under that table and answers the other question: who
caused the work. It carries the same three columns — requests, prompt tokens,
completion tokens — over the same period, and the same `Reset` zeroes it: one
row per client key, plus one row named `no key` for the requests that arrived on
the loopback address without one. Without that row the token rows would add up
to less than the host total and nothing on the page would say why. There is no
bar chart beside it, and that is the point: idle, loading, prefill and decode are
states of a node over time, and a node does not load a 453 GB model for a token —
it loads it because someone needs it first, and those two minutes belong to
nobody. The table answers for the selected period and reaches no further back
than the ledger's last reset: neither the ledger nor the request log ever carried
a key, and oMLX itself sees one fleet key. The rows always sum to the host total
above them — that is the invariant the tests hold.

**Load per model** is the third table and answers the question neither of the
other two does: which model carries the load. One row per model, sorted by tokens
descending, with three columns:

- `RQ` — requests for that model in the selected period, from the ledger
  (`load.models[]`), summed over the nodes.
- `Tokens` — prompt **plus** completion tokens of the same model, in `Mtok`. The
  ledger counts the split per model; the table keeps one column because its
  question is which model carries the load. The header names the sum (`PTK+CTK`)
  and the cell's tooltip carries both halves with their numbers
  (`PTK 4.671,59 + CTK 30,13 = 4.701,72 Mtok`) — the same two halves the two
  tables above show as `PTK` and `CTK`.
- `Σ tok/s` — the model's **capacity**: the sum of the per-node `tok/s now` of
  the hosts that offer it — `hosts[].series[].total` in the current 5 s bucket,
  the same number the distribution block prints, i.e. n · per-thread. Since
  #345 the column carries the same neutral now band over header and cells — it
  is the sum in the current 5 s bucket, a momentary value like `tok/s now` in
  the distribution. It answers what the fleet delivers for this model in
  parallel, not one stream
  per node added up: a host without a sample in that bucket is unknown, not 0,
  and does not enter the sum; a node with n = 0 contributes 0.0; a model no host
  has measured shows a dash — never `0`. The total row shows a dash as well,
  because capacity is a property of one model and two models share the same
  machines. `tg_tps` stays where it is — the model cell's `tok/s` and the
  distribution's `÷ n` — as the rate one thread gets on a node, good for
  calibration and not a capacity marker. The rate the period actually delivered
  sits in the cell's tooltip beside it — `Σ completion_tokens / Σ
  generation_seconds`, a dash below 30 s of generation, with the sample it was
  taken from (`from 151 requests, 85 min of generation`): what the cluster can
  do and what it did are two numbers, and the distance between them is the
  explanation, not an error. Until #274 the column was `⌀ tok/s`, the quotient
  of the sums, and read 47.3 for DeepSeek while the cards beside it measured
  76.3 and 26.3; #274 then summed `tg_tps` (one stream per node) until #309
  replaced the definition with the distribution's `tok/s now`.

The table answers for the same period as the two above it since #259. Before
that it summed the 900 s window (`hosts[].requests_by_model`,
`hosts[].tokens_by_model`) while they showed the ledger since the last reset —
three tables, two spans, and a tooltip that claimed they were the same window.
The total row is the service's own sum (`load.models_total`), like `keys_total`
above; it carries no capacity, because capacity belongs to one model and two
models share the same machines. Its tooltip holds the delivered rate of the
period — the quotient of the sums (Σ completion / Σ generation over the rows),
not the sum of the row rates, since a model that generated twice as long would
otherwise weigh twice.

There is no bar beside it, for the reason the token table has none: idle,
loading, prefill and decode are states of a **node** over time, and splitting a
node's idle seconds among the models it ran would be an invented number. A model
that answered nothing in the period has no row at all — absent, not zero, the
same rule the distribution follows. The rows add up to the ledger: their tokens
are the same work as the fleet's `prompt_tokens + completion_tokens`.

**The fleet's own counters** are the fourth block: eight numbers under the three
tables, four to a row on a wide screen, for the same selected period, each with
its own label and tooltip. They are the counters that belong to the process
rather than to a node — requests and errors of the period, the `503`s and `507`s
inside those errors (§8), and what the thread cache did: hits, new threads,
evictions and rebinds. They sat as a strip at the end of §1 until #265 and read
`/stats`, which counts for the life of the process: beside cards that answer for
a window they read as that window's numbers, and two of the cells said "since the
start". The block answers for the period the selector names, and its caption
names it too. It is a band of cells and not a fourth table: eight columns would
need more width than the page has in the widest of the sixteen languages, while
a cell lets its label wrap — the measurement is in `docs/dashboard-design.md`.

Two of the eight are not counted a second time: `requests` and `errors` are the
ledger's own numbers, copied from the total row of the node table, so the page
cannot show two sums of the same thing. The `503` and `507` tiles say `of which`
for the opposite reason: both are counted **inside** `errors` — every answer of
status 400 or above increments it — so the two are a subset and never a third
number to add. Three tiles side by side read like a sum, which is why the label
and `tip.fleet_errors` say it in words. The other six come from the ledger's
fleet row — a sampler reads the process counters on every probe tick and charges
the difference to the period, so a `15 min` view counts the last fifteen minutes,
not the life of the process. `rebind` counts both kinds of move: the one the
optimizer made (§4) and the one a request made for itself; the reason in the
History says which.

The uptime is deliberately **not** one of them: it is the runtime of the process,
not of the window — a ledger reset does not touch it — and it already stands in
the footer as `up N min`. Beside eight period numbers it would be the one value
that does not answer the question the block asks.

A period reaches back only as far as the data does. The ledger starts with the
installation (and again at every reset); when the selected span begins before
that, the caption of each table says `data since <date>` — a 30-day view on a
three-day-old installation is young, not broken.

#### The two memory numbers

![A node card, memory bar and metrics](images/manual-fleet-card.png)

The card shows **two** memory sizes, and they are never mixed:

- the big number — `41.9 GB of 64.0 GB`, `65.5 % used`, `22.1 GB headroom` — is
  `used_bytes_measured`: the sum of what each resident model reports as its
  `actual_size` after loading. A profile of a model (`X:agent`, `X:think-1m`)
  counts once, on its source model: oMLX repeats the source's size on the
  profile's row, so adding the row would charge one engine several times. It is
  the only number that was **measured**.
- the line underneath — `estimated 46.8 GB` — is `used_bytes`: oMLX's own
  estimate for the resident weights (`engine_pool.current_model_memory`). It is
  what the eviction guard, admission and placement decide on, which is why it
  stays visible next to the measurement instead of being hidden.

The bar draws both: the solid part is the measured size, the hatched part is the
difference up to the estimate, and the marker at 95 % is the admission target
(`hard_threshold`). When the estimate crosses that marker, the bar turns and the
guard starts refusing new work — even though the measured number may still look
comfortable. That is not a bug: the guard has to decide before the machine runs
out, and the estimate is the conservative side.

Beside that refusal sits an optional, softer marker: `memory_pressure`, a per-host
float that is off unless you set it. When it is set, a new cold load marks a host
as crowded once `(used_bytes + estimated_size) / ceiling_bytes` reaches the value
— the node's own estimate of what is resident, plus the model about to be loaded,
against that node's ceiling. A marked host loses to a roomier one when the two are
otherwise equally good, and still takes the load when no roomier one is left: a
preference, never a refusal. It refuses no request, adds no 503, and leaves the
guard's vetoes, the locks, the pinned models and the utility budget (§5.5) as they
were. It applies to new cold loads only — a warm thread stays where it is. It is
not a second marker on the bar; that one stays `hard_threshold`. And `used_bytes`
is an estimate, not a measurement: no wired pages, no compressor, nothing the
desktop is using, so a host below the marker is not a host that cannot run out of
memory. It is routing policy, not a machine fact: the parameter table sets it
like a host's weight (§5.5), so a change takes effect without a restart. The row
shows the value in force (`0.75`, or `off` when none is set) and opens an empty
field where the value is `off`: **an empty field means off**, not *leave it
alone*, so clearing it switches the preference off and the row's reset control
brings the `config.yaml` value back. A value set at the page survives a restart
in the runtime overlay over `config.yaml`; the file itself is never rewritten.

A host can read as crowded while its model list is empty, and the estimate is what
outlives the model there: `used_bytes` is the engine's own pool counter, and the
engine gives an unloaded model's pages back late, so the figure holds its old value
for minutes after the model has left the list. The `memory_pressure` mark keeps
steering new loads away from that host for as long as the estimate says the bytes are
there — which is the conservative side it exists for, because the pages may still be
resident; it reads the estimate, never the model list.

#### `ENTRY`, `WORKER`, and the location

`ENTRY` and `WORKER` are the node's role, written as documentation next to the
state. `ENTRY` marks the machine RIPPLE treats as its primary node — the one it
asks when no node's model list could be read at all; `WORKER` marks the others.
The role does not change how work is split: the **weight** does that (`3` and `2`
mean a 60 % / 40 % target for new conversations).

The part after the dot is the **site** — the location the machine stands in
(`hub`, `lab`), as declared in the `sites:` block of the configuration. Routing
does not read it. What does read it is `ripple doctor` and this card: if the
address a node is actually reached through does not lie inside the declared
site's networks, the card shows a warning naming both. That is how a machine that
was moved — or reached over a bridge that hands out a different network — becomes
visible instead of silently claimed.

#### `from config.yaml` and `added at the page`

The chip after `role · site` answers a question that is easy to get wrong a week
later: **where does this node come from?** There are two sources, and they behave
differently on purpose.

- `from config.yaml` — the machine is written in the file by hand. That file is
  the baseline: RIPPLE reads it, never writes back into it, and a click on the
  page must not be able to make a hand-written machine disappear. Such a node can
  be **disabled**, never removed; the `Remove` button in the Nodes tab is off for
  it and its tooltip says `declared in config.yaml — disable it instead`.
- `added at the page` — the machine lives in the **runtime overlay**,
  `~/.ripple/runtime.yaml`, which the Nodes tab writes (§5.6). It exists nowhere
  else, so it can be removed again, and the overlay is merged over the
  configuration at start-up.

A node that is in both keeps the **machine's** description from `config.yaml` —
addresses, `node_id`, backend, key — and takes only the **operator's** decisions
from the overlay: `enabled`, `weight` and `site`. That asymmetry is the whole
point of the rule: an address or a `node_id` is a fact about a machine, and a
second copy of it in a file the page writes would be a second truth. If you want
a different address, edit `config.yaml`; if you want a different weight, a
different site or the node switched off, the page is the right place and the
change survives a restart.

The chip is also the fastest way to find the node you added yesterday and forgot
about: the overlay is a file of its own, and a node in it has no line in
`config.yaml` to look at.

#### A cluster is one card

When oMLX runs **one model across two Macs** — one deployment, one engine, two
machines — RIPPLE shows the pair as one card, because it is one oMLX node: one
model, one slot account, one verdict, one capacity. The card is the card above,
with two additions in its head:

- a **`cluster` chip** after the state chip, carrying `×N` — `×2` for a
  deployment over both Macs;
- a **`?`** beside the chip, and in its tooltip the machines behind that number,
  one line each:

    ```
    http://127.0.0.1:8000 · 11111111 · ok
    http://192.0.2.9:8000 · 22222222 · ok
    ```

Address, the first eight characters of the `node_id` that answered, and the
verdict of the last probe: `ok` or `unreachable`. A member that answers with an
id the configuration does not name carries `identity ✗` after its verdict — it
is there, and it is not the machine you declared; nothing is routed to it, and
that line is the only place the difference is visible. A member's own error
follows in parentheses.

**The card keeps every number it had.** Memory bar, inflight, slots, RTT, tok/s,
cache, the footer, the maintenance row: all of it belongs to the one node and
means exactly what it meant on a single machine. What a cluster does **not** do
is add them up. The capacity is the **serving member's** — the machine that
carries the deployment, the one reporting `distributed: true`, or the declared
coordinator while nothing is loaded — never the sum of two ceilings. `×2` is
context, not capacity: a model that fits on one Mac does not fit twice as well
because there are two.

**`world_size` is the deployment's own number**, and oMLX reports it only once
the deployment is loaded. Until then `/healthz → hosts[].world_size` is `null`
and the chip falls back to the number of declared members, so a cluster that has
been declared and not yet activated reads as `×2` — two machines, one node, no
model across them yet — and its tooltip says *one model across 2 machines; only
the coordinator serves it* from the declaration rather than from oMLX. The
number is never a sum over the members: it is either oMLX's report or the
declaration's.

The state on the card is the probe of the machine that **serves**. A worker that
is unreachable is a line in the `?` tooltip, not a second card and not a second
state — it has nothing to serve, so its absence cannot take the deployment down,
and it is the first thing to look at when a load on the coordinator fails.

#### `draining` and `disabled`

Two states exist that oMLX knows nothing about; both are RIPPLE's own, and both
are reversible.

- **`draining`** — the node is on its way out. It accepts no new work, the
  requests it has already accepted finish, and the state lasts exactly as long as
  something is still in flight. It is not a window with a duration: it ends when
  the last request ends. The maintenance row on the card says the same thing in
  words, `draining (n)`, and turns into `drained — safe to update` when `n`
  reaches zero.
- **`disabled`** — the node is out of the fleet until someone puts it back. It
  keeps its name, its place on the page and its slot account, but nothing is
  dispatched to it, its share of new threads is `0 %` (the weight stays as the
  wish for the day it comes back), and its models do not count towards the
  fleet's capacity. A disabled node is not a removed node: nothing was forgotten,
  and `POST /admin/nodes/{name}/disable` is undone by enabling it again.

Neither state changes anything on the machine. A node in maintenance, a node that
is draining and a node that is disabled all keep running their oMLX exactly as
before — what changes is only whether RIPPLE sends work there.

#### Where the numbers come from

![A tooltip: definition and source](images/manual-tooltip.png)

Every number on the page has a tooltip, and every tooltip ends with its source.
Hover any value and you get the definition plus the exact field it was read from —
`/healthz → hosts[].used_bytes_measured`, `/stats → by_host[].requests`, and so
on. Two consequences are worth knowing:

- you can always tell a **measurement** from an **estimate**, and a number RIPPLE
  counted from one a node reported;
- when a number looks wrong, the tooltip tells you which endpoint to `curl`
  before you believe the page.

The numbers on the page are read-only: it fetches `/healthz`, `/stats` and
`/config` every two seconds and patches the DOM, and no displayed value is edited
in place. A **parameter** you want different is edited in `config.yaml` and needs a
restart, because a weight that changed under a running conversation would move it
away from its cache. What the page *can* change is operator state — a maintenance
window, the model policy, the padlock, a calibration, a replication, the key list,
a node — and only with the admin key (entered once on `/keys`); every such block
says what it writes before it writes it (§5.6, §6).

### 5.2 The Models tab

![Models tab](images/manual-models.png)

One row per **(model, node)** pair — the same model appears once for every node
that offers it. The columns:

**A cluster is one node here too.** The model appears once for a cluster, not
once per machine: the row's node is the cluster's name, and `Loaded`, `tok/s`,
`Req`, `Threads` and `Size` are the deployment's — one engine, one load, one
rate, one size. A member that a payload lists as its own host of the model is
folded into the cluster's row (the row that carries the resident weight wins),
so a deployment cannot read as two nodes serving the same model twice. What the
worker would report for itself is not a second row and not a second rate: it is
not a node the model is served from.

| Column | Meaning |
|---|---|
| **Model** | The model id, spanning its rows. A padlock sits above it (§5.2.1) and a level glyph stands before it — the padlock says whether RIPPLE may take the memory away, the glyph says how many nodes hold the model. A **type chip** on the model row says what the model is — `llm`, `embedding`, `reranker` — in the node's own word. There is no chip when no node labelled it; the value is `""`, not a guess at `llm`. |
| **Node** | The node and the model policy field (`in service` / `disabled` / `hidden` / `not approved`, §6.2) — one control, four target states, and the only control in the row. A sentence in the cell says what this node does with the model right now — `serving here` while a request is running, `resident here` while the weights sit in memory, `listed but not loaded` (the first request pays a load), `not loadable: …` with the reason, `not approved` when neither a rule nor the seed names the model for this node, `paused` when you disabled it, `hidden` when you hid it. Those are different sentences on purpose: one names the memory, one names RIPPLE's missing approval, two name your own decision. |
| **Loaded** | A filled dot when the model is resident on that node. It blinks orange during prefill and green while tokens stream, so you can see what a node is doing *now* without reading the log. |
| **Req** | Requests in flight for *this model on this node*, not for the node as a whole. |
| **Threads** | Conversation slots this model holds on this node. A utility model (`embedding` or `reranker`) holds none, so the cell is `—`, not `0`: `0` would read as "no thread right now", `—` says the model has no conversation slot by design. |
| **tok/s** | The rate oMLX reports for *this model on this node*, smoothed by RIPPLE — and a dash until the first request has measured one. The calibrated capacity from `config.yaml` is a property of the *machine*, not of the model, so it lives in the tooltip (labelled as such) and never in the cell. A falling number under parallel load is normal; "not measured yet" and "measured zero" are different facts and look different. This is the one column that changes second by second, which is why it stands right behind the three momentary columns — `Loaded`, `Req`, `Threads` — and is the only column set in bold. |
| **PP** | The prefill price and the warm latency of this (model, node) pair, two lines under the header `PP` and sub-label `price · warm TTFT`. The price is `PP {v} tok/s · calibrated` (the prefill tour's cold measurement), `PP cold {v} tok/s · measured` (the estimator's p90 over cold minutes), `PP {v} tok/s · set` (a value from the operator or `config.yaml`), or `—`; its tooltip names the source, and names the measured prefill size curve when one exists. The second line is the warm time to first token (`TTFT warm {v} s`, the median `prompt_eval_duration` over minutes whose prompt came mostly from the prefix cache), or `TTFT warm —` when no warm minute exists; `/healthz → threads.warm_pp` carries it. |
| **Size** | `estimated / measured` in GB, per node — the same two bases as the memory bar. When the node publishes a planned resident size that differs from the full checkpoint estimate (`resident_size`, see the glossary), a second line adds it with its source: `230.1 GB with SSD offload` for `offload` or `79.5 GB resident` for `runtime`. A `?` beside the estimate marks `size_uncertain`: offload is active but oMLX publishes no byte figure, so the shown estimate is the full checkpoint and the forecast uses that full estimate. |
| **Context** | The model's context window in tokens. |

`Loaded`, `Req` and `Threads` are momentary state and stand next to each other in
one neutral grey band (since #343) — header and cells, outer edges only. A row
of an unloaded model — `dim`, or `off` for a disabled one — carries no band
(since #345): `now` is not defined there, and the header and the rows of loaded
models keep it. `tok/s`
follows them but stays outside the band: `tg_tps` is an average over the life of
the process, not a value of the moment. Then come the prefill price and warm
latency, and last the two static sizes and the context: read left to right, a row
says what is loaded and running now, how fast, at what prefill price and warm
latency, and how big.

**The glyph before the name: seven levels.** The glyph is not a status of the node, it is a count across the fleet: how many nodes
hold these weights, and whether RIPPLE would give one up. `resident n/m` in its tooltip
is the same number in words — `n` nodes resident, of `m` that may carry the model at all.

| Shape | Levels | What you may conclude |
|---|---|---|
| **hub with three arrows** (`load-balancer`), green | `resilient`, `redundant` | two or more nodes hold it; either one can serve it without a load |
| **route** (two endpoints), green | `pinned`, `single` | one way to the model — you can use it now; that node is a single point of failure |
| **struck-through route, solid**, red | `blocked` | nothing resident **and** no node could load it: a request cannot be served until the fleet makes room |
| **struck-through route, dashed**, amber | `cold` | nothing resident, but a node could load it: the first request pays that load |

Four shapes carry seven words; the word itself is in the tooltip. Colour answers one
question and shape answers the other: green means the weights are **loaded now**, amber
that a load would come first, red that no load is possible — while the shape says how many
nodes hold them (hub for two or more, the route for one, a struck route for none). A green
route is therefore the ordinary case: servable at once, and not redundant. The route is
the way from the requester to the node that serves it, which is why `route-off` can mean
"no way in" for both levels without a copy. The pair `n/m` is what
makes the difference between the last two rows visible: both are `n = 0`, and only the
`m` and the answer to "could a node load it" tell a wait from a refusal.

| Level | Condition | What it promises |
|---|---|---|
| `resilient` | `n ≥ 2`, locked | RIPPLE will not unload either copy — the model survives the loss of a node without a load |
| `redundant` | `n ≥ 2`, unlocked | either node can serve it, but a memory-hungry neighbour may take one copy |
| `pinned` | `n = 1`, locked | one copy, protected by RIPPLE; the node is a single point of failure |
| `single` | `n = 1`, unlocked | one copy and nothing protects it |
| `cold` | `n = 0`, a node could load it | the first request pays that load |
| `blocked` | `n = 0`, no node could load it | nothing resident and no way in; the request fails until room is made |

`resilient` and `pinned` are promises about **RIPPLE's own unloads**, and about nothing
else. Two things outside RIPPLE take copies away regardless: oMLX' prefill guard, when a
very large prompt needs the memory (§5.2.1), and an operator loading a model through
oMLX' own API. The lock itself is described in §5.2.1.

A level is never stored. It is computed on every read from what the fleet reports: how many
nodes are resident, how many may carry the model, whether RIPPLE holds a lock on it, and
whether any of those nodes could load it now. `m = 0` (no node may carry it) is the case with no glyph at all: the model has no
row for that node, because it is not offered there.

**A row that will not happen is grey, never amber.** The level describes the
model across the fleet; a row describes one node. A model starts life in
**`not approved`**, and that is the row RIPPLE draws in the darkest grey — never
in amber. Amber is the colour of `cold`, the one level that means "a load would
happen"; "not approved" means the opposite, that nothing will happen. A row that
is merely not loaded keeps the lighter dimming, and `disabled` and `hidden` are
decisions about an approved model, so they keep it too: of the two dimmings,
"not approved" is the quieter one. What the four states do, and where they come
from, is §5.2.4.

**The dot does not wait for the end.** A dot says what a node is doing *now*.
`pp` means the request is between dispatch and its first token. A non-streaming
request has no first token to wait for, so it leaves `pp` on an estimate:
`prompt_tokens / pp_tps`, the node's measured cold prefill rate
(`hosts[].pp_tps`, or `placement.rebind.default_pp_tps`), and 30 s when neither
is measured. A long non-streaming generation therefore turns green while it is
still running, instead of staying orange until it ends. For such a request `tg`
means the estimated prefill is over, not that a first token was seen.

Models that are not loaded anywhere are dimmed and collapsed behind one row
(`available, not loaded · n models`), because they cost disk, not memory. The
list is fed by `/healthz`, so a model that no node currently offers has no row —
and a policy rule for such a model is listed in the Operations tab instead (§6.2).

**Four things this tab says at once, and they are not the same thing.** Whether a
model is *approved* for a node at all (the policy field — four states, §5.2.4),
whether it may be *unloaded* (the padlock), whether the weights are *resident
now* (the dot), and how many nodes hold it (the glyph). The table shows each of
them in its own place, and none of them implies another. The full matrix is in
`docs/model-policy.md` (*The four statements about a model*); the two you operate
from this tab are the padlock and the policy field. The type chip is not a fifth
statement in that list: it says what kind of work the model does, not what may
happen to it.

#### 5.2.1 The padlock

One padlock per **model** row, in the Model column, never one per node row: the
lock belongs to the model, not to a machine, so a second icon next to a node would
claim a per-node lock that does not exist (`ripple/static/dashboard.js:1553`).

| what you see | what it means | what to do |
|---|---|---|
| padlock **open**, grey | the model is not protected: RIPPLE may unload it when another request needs the memory | click it to lock |
| padlock **closed**, red, model name in the load tone | locked, and the memory is protected wherever the model is resident | hover for the sentence: which nodes hold it, or that it refuses nothing |
| padlock **closed** and the row is collapsed under `available, not loaded` | `locked, not resident` — the promise is set but nothing is resident to protect | nothing; the model is loaded at the next start or maintenance-window end (§5.2.2) |
| padlock **closed**, dashed outline, `!` in the body | `locked, cannot be resident` — the lock is stored, but no node could hold the model right now: not enough memory anywhere, or every node that lists it refuses it | hover for the numbers: the tooltip names the node and the reason. Then unlock what blocks the model, or lock it on a node where it fits |
| padlock closed, tooltip "not loaded anywhere right now — the lock refuses nothing" while the model **is** loaded on a node | the model is locked but no node would route to it — `disabled` or `hidden` there, or `not approved`. Nothing can be refused on its behalf | read the policy field next to it: this lock costs memory and protects nothing |
| padlock closed, greyed out, its own tooltip, no policy field | an oMLX **builtin** (MarkItDown): resident without weights, routed to by nothing, always locked and never releasable | nothing — the lock is derived from what the node reports, not from a setting |

The third state is **not** a refusal. The lock is written as before; it just
cannot be paid right now, and RIPPLE says so instead of pretending the promise is
in force. The padlock stays closed — the lock is set, that is not in doubt — but
its outline is dashed and a `!` sits in the body, so the warning is not carried by
colour alone. The tooltip names the node and the reason with the numbers
(`lock.warn_tip`): how many GB the model needs against how many are free, or which
locked model would have to be evicted to make room. Nothing is evicted, unlocked
or re-pinned on its own to resolve it. The answer to the click says `lock saved`
and adds that the model cannot be resident anywhere (`lock.warn_saved`), so you
know the write landed and what it is worth. The feasibility is the preload's own
forecast (§5.2.2) — one calculation, not a second one — so the warning and a
failed preload cannot tell different stories. What is left for you: unlock what
blocks the model, or lock it on a node where it fits.

Open is deliberately **not** green: an unlocked model is the unprotected state,
not a good one, and green would read as "all well" (`ripple/static/dashboard.css:558`).
Without the admin key the padlock is visible but does nothing — the tooltip says
so, because the reason is more useful than a dead control.

A lock is a statement about the model, so it can be set on a model that is cold,
on one a node does not currently list, and on one that no node routes to
(`ripple/proxy.py:1852`). The one thing that cannot be locked is a builtin: it
always is, and the write answers `409 lock_builtin`.

**A lock is a veto against RIPPLE's own unloads, and against nothing else.** It
does not make the model immortal on the node, and it is worth knowing exactly how
far it reaches:

* it does **not** stop oMLX' prefill guard. When a prefill needs the room, the
  node throws out the largest idle model it holds — locked or not. The lock is
  RIPPLE's state; the guard is the node's, and the node does not read RIPPLE's
  files. What the lock does is keep RIPPLE from being the one that evicts it: a
  request that would only fit by unloading a locked model is answered `503
  model_locked` instead (`docs/model-policy.md`, *The refusal*), and a preload
  never displaces one that is serving (§5.2.2);
* it does **not** stop a load through oMLX' own admin API. The web UI, the
  menubar and a script with the main key all reach the node directly; RIPPLE is
  not in that path and cannot be. Such a load never asks the lock for permission,
  and the unload it causes is not a RIPPLE unload either. Recorded on 10.12.2026:
  three admin calls on alpha, none of them RIPPLE's — and the locks RIPPLE
  held on the embedding and reranker models were paid for by oMLX without RIPPLE
  having a word in it.

What RIPPLE does about that second case is say it out loud: while a load runs that
RIPPLE did not start, a banner sits over the cards with the model, its size and
the node, and the sentence that RIPPLE did not start it (`hosts[].load.foreign`).
It is not a warning and not a button — nothing is wrong with the load, and there
is nothing on this page to undo; the operator only has to be able to see it. A
model that such a load displaced is marked on its row as taken away by the node
itself, not by RIPPLE.

#### 5.2.2 `locked, not resident`, and the preload

A lock promises residency, so RIPPLE delivers it: a locked or pinned model is
loaded as soon as one of its nodes becomes healthy — at start-up, when a node
comes back, and at the end of a maintenance window — on every node where it is
`in service` (the preload pass in `ripple/hosts.py`). You will see
three things while this happens:

* the node card shows the ordinary loading line with `source: preload` and a
  remaining time, as for a load a request caused;
* if the load displaces an idle unlocked model, the Fleet tab says `preload of …
  displaced …`, and the displaced model carries `▼ evicted by the preload of …`
  in its node cell. That eviction is intended: the lock wins. A model that is
  **serving a request** is never displaced; the preload refuses with `… is
  serving a request` and waits for the next healthy transition;
* if the model does not fit at all, the Fleet tab says `preload of … failed: does
  not fit: … GB needed, … GB free; … is locked and cannot be evicted` — or names
  a pinned model, or one that is serving. It is not retried — the next attempt is
  the next time the node becomes healthy.

That third bullet's forecast is the same one the padlock quotes (§5.2.1): if the
preload would fail, the padlock says so before you click, with the same numbers.

Locking a cold model does **not** load it on the spot. That is deliberate: the
click must not start a 400 GB load in the middle of the afternoon. The promise is
paid at the next healthy transition or at the next restart. A model pinned in
oMLX is preloaded by the same pass, without a lock: the pin is oMLX's own "keep
it resident", and RIPPLE reads it from the node's model list.

#### 5.2.3 Two intents, two places

"The model must not be routed" and "the model must not be on this machine" are
different wishes and they belong in different places. Writing both into one field
is how a model later goes missing with nobody able to say why:

| you mean | where it goes | what you see afterwards |
|---|---|---|
| it is on this node's disk and I do not want it routed | the policy field: `disabled` (paused, still offered) or `hidden` (paused and not offered) | the model stays on the node's disk, no request goes there, and the change is one selection you can take back |
| it should not exist on this machine at all | oMLX — remove it from the model directory | the node stops listing it; RIPPLE has no route that deletes weights and will only observe the result |

Both are per host and reversible; deleting from oMLX is neither. RIPPLE's own
write routes touch only `~/.ripple/models.yaml` (the state and the lock), so
nothing you do on this page can move a model off a disk — and nothing you do in
oMLX can quietly change a routing rule.

#### 5.2.4 Four states, one control

One **(model, node)** pair has exactly **one** state, and the field in the node
cell is the only control that writes it. It has four target values:

| State | RIPPLE routes here | In `/v1/models` | Meaning |
|---|---|---|---|
| `in service` | yes | yes | approved and in use |
| `disabled` | no | yes — as long as another node offers the model | paused; the weights stay on the node |
| `hidden` | no | no — once **every** node that offers it hides it | approved, but not offered to clients |
| `not approved` | no | no | not admitted — **where every newly discovered model starts** |

**Why a starting state and not a second list.** Until #257 a model needed two
things to be routable: an entry on the node's allow-list **and** a policy that
did not switch it off. Two mechanisms that AND together need two controls, and
the page had them: a select and a button, eleven buttons on one screen, and the
button only existed in one of the two states — it forced you to put a model *in
service* first and take it off the list afterwards. The protection itself never
needed the second list. It needed a **starting state**: a model that no rule and
no seed names is `not approved`, so a freshly pulled 400 GB model cannot become
routable just because oMLX starts listing it. That is the incident of
2026-12-10 — a 453.6 GB model was discovered and evicted a locked one — closed
by a default instead of by a second list to keep in sync.

**Where the state comes from — one place.** Two sources, in this order:

| Source | What it is | Who writes it |
|---|---|---|
| the **store** | a rule per (node, model) in `~/.ripple/models.yaml` | you, through this field; it wins over the seed |
| the **seed** | `config.yaml → hosts.<n>.models` — the list the node was deployed with | the deployment, in version control, reproducible |

The seed is the deployment record; the store is your override, and it wins per
pair. A node **without** a seed approves everything it offers — the
backward-compatible reading of an installation that never wrote a list — and
`ripple doctor` says so, because that node has no protection against a model
appearing on its own. `/healthz → models[].hosts[]` reports both facts:
`policy` (one of the four words above) and `policy_source` (`store` or `seed`),
plus `permitted`, which is `policy == in_service` and nothing else.

The write is one call per change — `POST
/admin/nodes/{name}/models/{model}?level=<state>` — and the row follows on the
next tick. The two states that take a model out of `/v1/models` (`hidden` and
`not approved`) are client-visible: Hermes and opencode lose it from their list,
which is why the page asks before it sets one. Without the admin key the field is
visible and inert — the sentence above the table says why, the same rule as the
padlock (§5.2.1). A builtin gets no field: it is in no list and has no state.
Its node rows carry no policy level either (#346) — both read the same builtin
sentence and neither is dimmed, because the operator has no field to change and
the level means nothing for a builtin.
The sentence in the cell names the state that is in force, and the tooltip names
the field it read: `policy` and `policy_source`.

### 5.3 The Threads tab

![Threads tab](images/manual-threads.png)

The unit of placement is the **thread** — one conversation — not the request. A
thread is what holds a slot on a node and keeps the prefix cache warm; the tab is
the registry of them. Above 1100 px the list stands in two columns; below that it
is one, because at 1100 px the key still has 205 px and at 1060 px three of four
keys truncate. One line per thread:

- the **key** — `sid:…` when the client sent `X-Session-Id`, `fp:…` when RIPPLE
  recognised the conversation from its first message;
- `kind · source` — `interactive`, `batch` or `one-shot`, and whether the id is
  the client's or a fingerprint;
- the **client key** the thread arrived with, or `no key` when the caller had
  none (loopback, or authentication switched off);
- the **model** — in green while a request is running on this thread;
- the **host** it is bound to, its **turn count**, the **context size** of its
  last prompt (`ctx 70.3k`), and either `working` or how long it has been idle.
  The context figure is the one the migration decision prices the prefill with
  (`prompt_tokens / pp_tps`): the whole request — system prompt, history, tool
  schema — estimated at 4 characters per token. The tooltip spells the number
  out and adds the node's own count (`usage.last.prompt_tokens`) when there is
  one (#347);
- the **remaining time** until the slot is released — 30 minutes by default,
  counted down every second;
- a **delete** button that gives the slot back immediately instead of waiting for
  the countdown.

![One thread with a request in flight](images/manual-thread-busy.png)

The line above shows a thread with a request in flight: the model name is green,
and `delete` is off — pulling the slot out from under a running request is exactly
what the reservation exists to prevent. Deleting an idle thread costs at most a
re-prefill if the conversation comes back.

### 5.4 The History tab

![History tab](images/manual-history.png)

The last 200 routing decisions, newest first — one line per request, and the
answer to "why did *that* one go *there*". Eight columns: the time (local), the
model, the **thread** key, the node, the **reason** (a token, see the table
below), the prompt length in characters, the duration in milliseconds with a bar
relative to the longest row on screen, and the status, with a dot that is green,
amber from 400 and red from 500.

**The thread column** is the short form of the key the decision was taken for:
`sid:` comes off, the family marker stays whole (`gwk_`, `local-`), the id is cut
to eight characters, and a `#<fp8>` suffix survives untouched, because it is what
tells two work units of one conversation apart; a key without a marker is cut to
twelve. The full key is in the cell's `title` and in its tooltip; `—` stands for a
request that held no thread.

**Three filters** sit above the table and narrow the rows, not the buffer. `sid`
is a substring of the raw key, case-insensitive — `gwk` and `sid:gwk` both work.
`reason` and `host` are exact, and both are dropdowns filled from the values the
buffer actually holds, sorted, with `all` first. A value that leaves the buffer
while it is selected stays in its dropdown as an option of its own, so the select
keeps saying which filter is in force; an empty result keeps the head, one row
saying so and the footer, so the panel does not jump on every keystroke.

The footer describes the rows that survived the filter, not the buffer: how many
they are — labelled `entries in the ring buffer`, which is the same thing only
while no filter is set — with the buffer's total behind them as `of 200`, the
median and the 90th percentile of their durations, how many ended with an error
status, and the oldest and the newest of them, in that order.

The reason is a token and the chip carries it unchanged; the tooltip repeats the
same sentence from the page's catalog (`reason.<token>`). The table names the
thirty-four tokens that can stand in that column, in the order an operator meets
them: why the request is here, why a thread moved or did not, why it failed, why
it landed on the second-best node. Every one of them has a catalog entry in all
sixteen languages; a catalog that has not been translated yet carries the English
sentence, so the chip always has a tooltip.

| Reason | What it means |
|---|---|
| `thread` | This conversation already has a thread on this node — the prefix cache stays valid, nothing is reloaded. |
| `new_thread` | A new conversation; the node was chosen by current load and residency. |
| `one_shot` | A request that deliberately holds no thread — slots and slot eviction do not apply to it. |
| `ephemeral` | A short one-off request: no slot, no cache, only load decides. |
| `utility` | An embedding or rerank call: no thread, no slot, the node is chosen by load and residency alone. |
| `moved` | The thread was moved: the prefill pays for itself over the turns that remain. |
| `rebind` | The sweep moved the thread to smooth the distribution. |
| `no_headroom` | The node cannot hold the model: it already sits at its memory admission target, so a load there would evict another model and reload it later. |
| `no_repayment` | The prefill would cost more than the remaining turns save. |
| `delta_non_positive` | The move would not raise the fleet's total throughput (`Δtotal ≤ 0`), so the thread stayed where it was. |
| `cost_exceeds_ttl` | The prefill would take longer than the thread's slot has left. |
| `gain_below_band` | The gain clears the cost but not the cost times the safety factor plus the measured noise band. |
| `cooldown` | The thread moved recently; a move back inside the cooldown is priced higher. |
| `pinned` | The conversation has spent its moves inside the window. |
| `budget` | The fleet's hourly move budget is spent. |
| `batch_no_rebind` | A batch thread is not moved: its TTL is too short to repay a prefill. |
| `fallback` | The first node failed; the request was retried on the other one. |
| `model_gone` | The node the thread was bound to no longer holds the model; the turn went to the node that does. |
| `no_candidate` | No further node left for a retry. |
| `no_healthy_host` | No healthy node offers this model. |
| `unknown_model` | No node knows this model. |
| `model_list_unavailable` | A node's model list could not be read, so whether it carries the model is unknown — usually its admin key. |
| `slot_evict` | All slots were held by idle threads — the oldest gave up its place. |
| `cold_load` | The model had to be loaded on this node before it could answer. |
| `evict_idle` | An idle model was unloaded to make room, then this model was loaded. |
| `resident` | The model was already loaded on this node. |
| `conflict` | No node could take the request without evicting a running thread. |
| `model_locked` | A model the operator locked would have been evicted; the request was refused with 503 instead. |
| `prefill_headroom` | The prompt's prefill needs more headroom than any node has left: oMLX would have evicted a resident model to find it, so the request was refused with 503 instead. |
| `model_pinned` | Only this node offers the model, so the request had to land here. Not the same as a *locked* model — a locked model produces a 503 `model_locked`, not this token. |
| `degraded_host` | The preferred node was degraded; the request went to the healthy one. |
| `model_disabled` | The operator switched the model off on every node that offers it; the request was refused. |
| `model_hidden` | The model is hidden on every node that offers it; the request was refused. |
| `error` | No placement decision was reached: the request failed before a node could be chosen. |

### 5.5 The Operations tab

![Operations tab](images/manual-ops.png)

Six blocks, all behind the admin key, all of them routing state rather than a
second control plane. The first four are described one by one in chapter 6; the
last two show the configuration in force and the one action that needs it:

- **6.5 Parameters** — the configuration actually in force, one row per setting,
  read from `/config`. This is the page that answers "which value is it really
  using?" — defaults applied, `${VAR}` expanded, secrets reduced to `set` or
  `none`. Each row shows the value in effect, where it comes from
  (`config.yaml` or *set at the page*) and a reset control once it has been set
  at the page. **Routing policy can be set here**: a host's weight, spill
  threshold, memory pressure mark and residency preference, the thread lifetimes
  and the match threshold, the rebind bounds. Those
  values live in `~/.ripple/runtime.yaml`, an overlay over `config.yaml`, and they
  survive a restart — `config.yaml` is never rewritten. The same block carries
  each host's utility budget: `hosts[].max_inflight_utility` is the hard cap for
  embeddings and reranks alone, separate from `max_inflight`, so a bulk ingest
  fills its own budget instead of the one a conversation waits on. Empty follows
  the cap in effect for that host — the node's own
  `scheduler.max_concurrent_requests` at runtime when the file names no
  `max_inflight`. A value above a written `max_inflight` is refused when the file
  is loaded (the cross-field check runs only when the file names that cap); when
  neither the file nor the node names a number, `/config` reports `null` and the
  page prints `—`, and the utility budget follows the node's cap at runtime.
  `/healthz → hosts[].max_inflight_source` says where the cap came from
  (`config`, `node` or `default`), and `hosts[].scheduler` reports the node's
  `max_concurrent_requests` and `embedding_batch_size`. A weight change asks first: it
  applies to new threads only, and the question names how many running threads
  keep their host until they end, because a weight that shifts under a running
  thread pulls the conversation away from its prefix cache. **Identity,
  transport and limits cannot be set here**: `listen`, the log level and file,
  the session header and every identity field of a host are restart-bound, so the
  row shows that reason instead of an input rather than pretending a field could
  do it. One row is worth reading twice:
  `default_pp_tps: 0` under `placement.rebind` does **not** mean *infinitely
  fast*. 0 means *not measured* — it prices no move by itself — so a node without a
  configured `pp_tps` is priced from its measured size curve if present, else its own
  last cold prompt, and failing that from a background probe (§4.2), and the decision
  says `measuring` for the one turn the probe takes. The page shows the rate per node
  for exactly that reason.

  ![The parameter table, one row per setting](images/manual-params.png)

  The 6 px stripe in the scope column is a node: `global`, `placement`,
  `affinity`, `discovery` and `proxy` rows carry an empty slot of the same width,
  so every label starts on the same line — the stripe marks a value that belongs
  to one machine, not to the fleet.

  Every parameter name carries its own explanation: hover it, or tap it on a
  phone, and the sentence says what the setting does and what a change costs. The
  sentence is not written in the page — it sits next to the field in the config
  schema (`FIELD_HELP` in `ripple/config.py`), is served as `help` by
  `GET /config`, and a test holds every path that may be set at the page to an
  entry, so a new parameter cannot arrive without one. Four rows stay
  without a tooltip because they are not settings: the path of the configuration
  file, the `loading` line that sums four settings, and the two measured prefill
  rates.
- **6.6 Restart** — see §6.5.

![The restart block](images/manual-restart.png)

### 5.6 The Nodes tab

![The Nodes tab, with a preview](images/manual-nodes.png)

The sixth tab (the page numbers it `7`) is the only place where the **fleet
itself** changes. Everything else on the page acts on a node that is already in
the fleet: it puts it into maintenance, switches a model off on it, calibrates
it, copies a model onto it. This tab adds a machine to the fleet or takes one
out of it.

That is also why adding a node is not a maintenance step, although the two look
alike at a glance:

- maintenance assumes the machine is **already in the fleet**, and that its name
  is already the key for its thread slots, its affinity and every log line that
  mentions it. When you add a node, that name does not exist yet — there is
  nothing to put into maintenance.
- adding a node changes the **arithmetic of the whole fleet**: its weight enters
  the total, so every other node's target share drops. Maintenance changes
  nothing about the shares; it removes one machine from the pool for a while.
- the input is not a number the page already knows, but an **address that has to
  be read first**. Reading it is a step of its own, and it is the step that
  decides whether the rest happens at all.

The tab has three blocks — `7.1` add by address, `7.2` find in the network,
`7.3` remove a node — and all three are behind the admin key.

#### 5.6.1 Add by address

**What it does.** Two steps, and the order is the point: *read, then write*.
`Preview` sends `POST /admin/nodes?dry_run=true` with the address **and the
node's own oMLX key**, if you entered one. The proxy resolves the address, asks
the machine for its identity and its model list, measures the round trip and
derives the site the address falls into. **Nothing is written** — not the fleet,
not `config.yaml`, not the overlay.

**The key field belongs to the node, not to the fleet.** A node is a standalone
machine and inherits nothing from `defaults`, so the key the page asks for here is
the one *that* machine's oMLX accepts on `/v1/models` — the same key `ripple init`
took for the first node, and the one that sits in `~/.omlx/api_key.txt` on the
node. Without it the probe answers 401 and the node arrives with no models at
all: no residency, no placement by name, and the whole fleet loses the model
intersection (FA-18). Leaving the field empty stays a valid answer and means a
**read-only node**: the preview says `no key — read-only node`, the confirmation
repeats it, and the add answers *added read-only* with the reason instead of a
bare "0 models". That is the right choice for a node you only want to see, not to
route to.

**What the preview shows.** Four measured facts and one derived one:

| Field | What it is |
|---|---|
| `node_id` | The identity the machine reports about itself. It is what makes a node a node and not an address: the same machine reached through another address is recognised by it, and a second declaration of it is refused instead of becoming a second slot account. |
| **Models** | What the node offers, the first twelve by name and the count. `model list unreadable` is not a refusal: the node answered, but its list could not be read — usually because the key is missing or wrong for *this* node. The add still works; placement just cannot use the node by model name until the list is readable. |
| **Memory** | `used / ceiling` in GB, as the machine reports it. |
| **Round trip** | The measured latency of the probe, in milliseconds. |
| **Site** | The location the address derives into, e.g. `Hub`. A location, not a routing rule: a node outside every declared site can still be added, and the preview says so instead of refusing. |

**The machine's own identity.** The preview's `node_id` is the cluster id the
node reports; the machine identity RIPPLE keeps is the `owner_hash` from
`/admin/api/device-info`, served as `/healthz → hosts[].identity_seen`. It
survives a rename, an address change and a cluster feature that is switched off.
A declared `node_id` that can no longer be verified no longer takes the host out
of the fleet — a wrong one still does; a shared hash across two hosts is a fleet
warning.

**What it does not do.** It does not write, not even a placeholder: if you close
the tab after a preview, nothing has happened anywhere. It does not reserve the
node, does not touch its oMLX, does not change a target share and does not make
the machine part of the fleet. It also does not decide the name: the four fields
under the preview — name, weight, site, role — are **your** decisions, pre-filled
with the measured defaults (the name the node reports, weight `1`, the derived
site, role `worker`). Only the confirmation writes them.

**The confirmation.** `Add node` asks once, naming exactly what it is about to
do — `Add node-c (http://192.0.2.30:8000) to the fleet? weight 1 · site hub ·
role worker` — and then writes. The node lands in the overlay
(`~/.ripple/runtime.yaml`), appears on the fleet card with `added at the page`
(§5.1), and from that moment takes part in placement like any other node. Its
weight enters the total, so the other nodes' target shares drop accordingly.

**What can go wrong.** The preview names the step that failed, and keeps the
server's own sentence as a tooltip:

- *The address did not answer* — wrong address, wrong port, or nothing listening
  (`step: resolve`).
- *Something answered, but not this node* — the address belongs to a machine
  whose identity contradicts what the fleet already knows (`step: node_id`). This
  is the check that catches a reused address: an IP that once belonged to
  `node-a` and now answers as something else must not silently inherit its slot
  account.
- *The node answered; its model list could not be read* — the add is possible,
  but placement cannot use it by name yet (`step: models`).
- *The admin key was refused* — the tab still holds the previous key, usually
  because `ripple init --force` rotated `auth.admin_key` in the meantime
  (`step: admin`, `code: admin_key_refused`). The sentence says where the current
  key is: `config.yaml`, `auth.admin_key`.
- A node that is already in the fleet is refused as a duplicate, whether it was
  matched by address or by `node_id`.

#### 5.6.2 Find in the network

`7.2` is the sweep of `ripple discover --scan`, over a CIDR and a port. It asks
every address in the range for its identity and lists what answered: address,
name, `node_id`, model count, latency, derived site. A candidate that is already
in the fleet is marked (`already in the fleet: node-a`) and its `Preview` button
is off — two declarations of one machine would be two slot accounts for it.

`Preview` on a candidate is not a second way to add: it fills the address field
and runs the same preview as `7.1`, so there is exactly one path into the fleet.

A sweep is **traffic on the network**: it runs only when you press the button,
only with the admin key, and only over the range you name. A `/24` is 254
probes; this is not a background job that keeps scanning.

![A sweep over a documentation range](images/manual-nodes-scan.png)

#### 5.6.3 Removing a node, and the drain

The list at the bottom is the fleet as the page knows it: name, state, address,
origin, `inflight`, and a `Remove` button. The button is off for a node that
`config.yaml` declares — the file is the baseline (§5.1) — and off while a drain
is running on that node.

`Remove` opens the **drain dialog**, not a yes/no question. It names what is
still running:

- `2 request(s) in flight`, or `nothing in flight`;
- which models those requests are on (`DeepSeek-V4.1-Flash-1017-oQ4e-mtp ×2`),
  read from RIPPLE's own bookkeeping (`/healthz → models[].hosts[].inflight`), so
  asking costs the node nothing;
- the deadline: `waits up to 120 s for them` — `fleet.drain_seconds`, 120 seconds
  by default.

![The drain dialog](images/manual-node-drain.png)

**`Remove with drain`** then does three things in this order: it takes the node
out of the pool at once, so no new work is dispatched to it; it waits until
`inflight` reaches zero, polling up to the deadline; and only then does it delete
the node from the overlay, releasing its thread slots and reporting how long it
waited and how many slots it released. A conversation that was bound to it is a
cold prefill elsewhere on its next request — the drain protects the requests that
are running, not the cache behind them.

**What happens when the deadline passes** — and this is the part worth reading
twice: **nothing is removed.** The call answers `409` with the code
`drain_timeout`, the requests still running and the models they are on; the node
stays in the fleet and in the overlay, but it is **disabled**, so it receives no
new work and cannot be forgotten in a half-removed state. The dialog stays open
with the fresh numbers, and the page prints the sentence that says it plainly:

![The deadline passing](images/manual-node-drain-timeout.png)

From there the honest options are: wait for the long generation to end and remove
the node again, or accept the state it is in — it is out of the pool, its name and
its counters are still there, and `POST /admin/nodes/{name}/enable` brings it back
with one call (there is no button for that on the page). `Disable instead` in the
dialog is the same decision taken deliberately, without waiting out the clock:
useful when you already know that the request in flight will take longer than the
deadline.

**What it costs.** The fleet's capacity minus one machine, from the moment you
confirm — the same cost as a maintenance window, except that the machine does not
come back by itself. A drain also cannot be undone by pressing `Keep` after a
timeout: by then the node is disabled, and `Keep` only closes the dialog.

## 6. Operating

The six controls below — plus the Nodes tab (§5.6), which changes the fleet
rather than a node inside it — are the only things on the page that change
anything. Each is described as: what it does, what it costs, and what can go
wrong.

The page numbers its Operations blocks 6.1–6.6, with **Parameters** as `6.5`;
that pushes the restart control to `6.6` there, while this chapter has restart as
§6.5 and Keys as §6.6. A reference to `6.6` on the page therefore means the
restart element described in §6.5 here.

§6.7 is the exception: a cluster is not a control on the page but a
configuration, and it is here because what RIPPLE verifies about it belongs next
to the other operator promises.

### 6.1 Maintenance — take a node out of rotation, gently

**What it does.** Marks a node as `maintenance` for 30 minutes, 60 minutes, or
without an end. From that moment it accepts no new work; running requests finish.
The state is RIPPLE's own (`~/.ripple/maintenance.yaml`), persists across a
restart, and ends by itself when the window expires. The same control ends it
early.

**What it costs.** The whole fleet's capacity minus one machine, for the duration
of the window. Threads bound to that node keep their slot until they are rebound
or expire, so the target share you see will lag behind reality for a while.

**What can go wrong.** A window without an end is easy to forget: the node stays
out of rotation until someone ends it, and nothing turns red — the card says
`maintenance`, which is a state, not an error. Use it when you want to be sure
nothing new arrives (an oMLX update, a reboot), and give it a duration when you
are not sure you will come back to it. The card distinguishes `draining (n)` from
`drained — safe to update`: only the second one means the machine is really idle.
`draining` is the same word and the same fact as in a removal (§5.6.3) — work is
still running — but a maintenance window ends by itself, while a node that has
been removed or disabled does not come back on its own.

#### The measurement window — quiet

**What it does.** Serves only the listed client keys for a bounded time, so a
benchmark's own requests are not mixed with another operator's work. While the
window is open a request whose client key is not listed is refused at once with
`503`, `x-ripple-reason: quiet_window` and `Retry-After` in remaining seconds; a
listed key is served normally. The window ends by itself: it is an end timestamp
in `placement.quiet_file` (`~/.ripple/quiet.yaml`, issue #281), the check is
`now < until` on each request, and an unreadable or expired file means "no
window", never "window forever". `DELETE /admin/quiet` ends it early.

**The interface.** `GET /admin/quiet` returns the window as `/healthz → quiet`
carries it; `POST /admin/quiet` takes `{minutes, keys, reason, by?}` and answers
the effective end time; `DELETE /admin/quiet` closes it. `POST` is refused with
`quiet_window_invalid` for `minutes` above `placement.quiet_max_minutes` (240),
an empty key list, a key name the key store does not know, or an instance with
`auth.enabled: false`. The refusal body is
`{"error":{"code":"quiet_window","reason":"quiet_window","until":…,"retry_after":…}}`
with headers `x-ripple-reason: quiet_window`, `Retry-After` and
`Cache-Control: no-store`. `/admin/*`, `/healthz`, the dashboard, `/v1/models`
and loopback traffic are never affected, so the window cannot lock the operator
out of his own instance. `/healthz → quiet` carries `open`, `until`,
`seconds_left`, `minutes_left`, `keys`, `reason`, `since`, `by` and `refused`.

**From the terminal and on the page.** `ripple quiet [open|close|status]` does the
same from a shell: `--minutes` (default 30), repeatable `--key`, `--all`,
`--reason` and `--base-url`; the bare command prints the status. The dashboard
shows `banner.quiet` with a countdown from `seconds_left`, the served keys, the
refused count and `banner.quiet_reason` when a reason was given; `ripple doctor`
reports an open window with its remaining time in the `quiet` line (§3.2), read
from the file even when no proxy is running.

**What it costs.** Every client whose key is not listed is refused for the
duration of the window; the work of the listed keys is the only work the fleet
serves. A forgotten window cannot outlive its end timestamp, but a window opened
with a long duration still holds everyone else off until then.

### 6.2 Model policy — four states, one control

**One state, four values.** A **(model, node)** pair has exactly one state, and
there is exactly one control that writes it: the field in the node cell (§5.2.4).
The four values are `in service` (approved and routed), `disabled` (not routed,
still in `/v1/models`), `hidden` (not routed, not offered) and `not approved` —
the state every newly discovered model starts in. `not approved` is the
protection: a model that no rule and no seed names cannot be routed, so a model
that appears on a node on its own stays out until you approve it. That is the
453.6 GB incident of 2026-12-10, closed by a starting state instead of by a
second list (§5.2.4).

Until #257 this was two mechanisms that AND together — an allow-list **and** this
policy — with a select and a button per row, and the button forced the order
"first *in service*, then take it off the list". There is no second list any
more: `hosts[].models` in `config.yaml` is the **seed** (what the node was
deployed with), `~/.ripple/models.yaml` is the **store** (your override, which
wins per pair), and anything neither names is `not approved`. A node without a
seed approves everything it offers, and `ripple doctor` says so. A row that is
`not approved` is grey in the table, never amber: nothing will happen there.

**What it does.** Switches a **(model, node)** pair's state without touching oMLX.
The four states, and what each does to routing and to the model list:

| State | Dispatch to this node | Appears in `/v1/models` | Client-visible |
|---|---|---|---|
| `in service` | yes | yes | — |
| `disabled` | no | yes — as long as another node still offers the model | no |
| `hidden` | no | no — once **every** node that offers it hides it | yes |
| `not approved` | no | no | yes |

`hidden` and `not approved` both take the model out of `/v1/models`, and both are
why the page asks before it sets one: Hermes and opencode lose the model from
their lists the moment the last node stops offering it, and their next request
for it fails as "unknown model". `disabled` is the quiet one — the model stays
listed and moves to another node.

This `disabled` is the **model's** state on one node, not the node's: a node can
be `disabled` as well (§5.1), and the two are independent — a disabled node takes
its whole model list out of the pool, a disabled model takes one model off one
node.

**What it costs.** `disabled` costs nothing visible: the model stays in the list
and moves to the other node. `hidden` and `not approved` are **client-visible**:
Hermes and opencode lose the model from their lists the moment the last node
stops offering it, and their next request for it fails as "unknown model". That
is why the page asks before it sets one.

**What can go wrong.** A rule can outlive the model it names — after the node's
seed changes or after an oMLX update, the node no longer offers it, and the rule
would have no row in the table (the table is fed by `/healthz`). Block **6.2**
lists exactly those rules beside the table and lets you undo them; that is the
only place they are visible. A missing or corrupt policy file means "no rule" —
which for a seeded model is the seed's state and for an unseeded one is
`not approved`: the expensive direction is deliberately the one that cannot
happen.

**Not to be confused with the lock.** The state decides *where a model may be
routed*; the padlock in the Models tab decides *whether it may be unloaded*
(§5.2.1). The lock is not a state and the state is not a lock: `disabled` +
locked is the drain pattern — stop sending new threads, keep the model warm — and
it is a legitimate combination, not a contradiction. Which of the four statements
you are changing, and what each combination does, is in `docs/model-policy.md`.

**The prefill guard — the one eviction the lock cannot stop (#327).** The lock is
a veto on RIPPLE's unloads and placement; it is not a veto on oMLX's own prefill
guard. Measured 2026-12-10 on alpha: a 213,270-token prompt needed 13.97 GB of
reserve (`predicted`), the node sat at 446.48 GB (`current`) of a 459.84 GB
`target`, and oMLX evicted the RIPPLE-locked DeepSeek to find the room; the model
came back 79.7 s later. RIPPLE therefore forecasts the prefill before it
dispatches: `headroom = target − Σ resident_size(loaded engines)` against
`reserve = prompt_tokens × 70,335 B` — the 13.97 GiB / 213,270 tokens the incident
measured. A host with `headroom < reserve` is out of the candidate set for that
request (oMLX would have to evict a resident model, a locked one included), the
request goes to a host with room, and only when no host has room is it refused
with 503 and the reason `prefill_headroom` (§5.4). A 200 k prompt stays
legitimate: it is refused only when no node can take it without an eviction. A
thread already bound to such a host is not moved onto a cold node for it: it goes
to a host that holds the model with room, else the same 503. Where the node does
not report the inputs (`guard_enabled: false`, no ceiling) there is no forecast
and nothing changes. The forecast is the same arithmetic as FA-18's, applied to
the prompt instead of to a load; the docstring of `placement.prefill_headroom()`
carries the details.

**What the numbers are — and are not.** `target` is RIPPLE's admission line
(`hard_threshold × ceiling_bytes`). oMLX's own prefill peak target is
`min(scheduler ceiling × tier headroom, abort cap)` — `0.97 × (ceiling −
hot-cache reservation)` on the `aggressive` tier — and neither the tier's factor
nor the hot-cache reservation is published by any endpoint. On alpha the two
lines sit 0.5 GB apart in 460 (`0.95 ×` today's 519.24 GB ceiling = 459.36
against the 459.84 the log printed), so the admission target is the observable
equivalent. `reserve`
is linear in the prompt because that is the only form the node's numbers support:
oMLX's own predictor prices `per_token × chunk`
(`Scheduler._predicted_chunk_transient`), with a model-specific `per_token`
(static profile or measured EWMA) and the chunk capped at `prefill_step_size`,
and no endpoint publishes either. The linear reserve reproduces the measured
incident; for prompts shorter than the one measured it is a lower bound, so a
node with only a few GB of headroom can still be surprised by a medium prompt.
Re-measure the constant when the fleet's models change.

### 6.3 Calibration — measure what a node can do

**What it does.** Loads the node's own models one after another and times how long
each load takes. The samples (model size → seconds) are stored per node in the
calibration file, and the curve through them answers "how long will this load
take" — that is what the loading line on the fleet card shows as remaining time,
and how long RIPPLE keeps its probes off a node that is busy loading. An
uncalibrated node falls back to two measurements taken on a reference machine,
which is why the first estimate on a new node can be visibly off.

**None of it is required.** RIPPLE routes and moves threads without a calibration
file, and since #218 there is no readiness check that asks for one: a move's price
comes from the total curve (§4.2), which interpolates between measured levels and
saturates above them, and from a prefill rate that is configured, remembered from the
node's own cold prompt, or probed. What a calibration buys is a *measured* point where
there would otherwise be an estimate — which is why it is worth running after an
install, and why it is described as making the first minutes better rather than as a
requirement. `ripple doctor` reports how many levels are known per node and warns only
when the file is damaged, never because a level is missing (§3.2).

**What it costs.** Minutes per node, and memory churn on it: every model is loaded
and unloaded in turn. The node must hold **no active thread** — the `Calibrate`
button is off while any slot on that node is taken, and a locked model that is
resident on it refuses the run entirely, because both would take memory away from
something that is running (`ripple/calibration_api.py:645`).

**What can go wrong.** A calibration on a busy node measures the load, not the
machine: the stored rate is then too low and every estimate afterwards is based on
it. Calibrate when the fleet is quiet, and re-calibrate after a hardware or oMLX
change — the number is a property of the machine and the disk it loads from, and
it does not update itself.

**The second half: the decode sweep (issue #210).** The same job can also measure the
curve the optimizer prices a move with (§4.2), and `what` says which half runs:
`POST /admin/nodes/{name}/calibrate?what=load|curve|both`. `load` is the default, so
every button and script written before #210 keeps its behaviour; `curve` runs the
sweep alone; `both` runs the load calibration and then the sweep under one job. An
unknown value is refused with the three names instead of falling back to `load` — a
typo must not start a full load calibration. The sweep loads and unloads nothing: it
measures what is already resident, so a model that is not loaded is not a candidate,
and a locked model is a good one — the lock exists to keep a model from being evicted,
and a sweep evicts nothing (#213). The lock guard applies to the load half.

**How to start it.** `ripple calibrate --curve` (or `--load`, `--both`, `--node NAME` to
limit it, `--force` for a node that still holds a thread) runs the job on the instance the
configuration names, prints one line per finished level and exits non-zero when a job
failed; Ctrl-C cancels the sweep and leaves the file untouched. The two endpoints above
are what it calls. Nothing runs it for you, and nothing needs it to have run — it is the
command you reach for when you want measured levels instead of interpolated ones.

**What it measures.** For each resident model the tour's `has_prefill`
classifier accepts (`llm` or `vlm`, an empty type counts as chat, a `markitdown`
converter is excluded — issue #303), the levels `n = 1 …`
`placement.curve.levels` (default 4). At each level it sends `n` concurrent streaming
requests of `placement.curve.prompt_tokens` (default 512) prompt tokens asking for
`placement.curve.max_tokens` (default 128) of completion, `samples_per_level` times
(default 2), and stores the mean of the per-stream decode rates as `rate_h(n)` with
`source: calibration`. The fixed sizes are the point: a rate measured on a 512-token
prompt is not the one a 32k-token conversation sees, and points taken at different
sizes are not one curve.

**What it costs.** The node leaves the pool for the run — an in-memory maintenance
window, so the operator's own traffic cannot add a stream to a level and leave the
rate describing neither the level nor the traffic. The GPU time is real:
`samples_per_level × n` streams per level, each decoding `max_tokens`. Memory does
not change: nothing is loaded or unloaded, which is why the sweep is cheap compared
with the load half.

**Progress and cancelling.** The job carries a `curve` block: one row per level with
its `state` (`pending`, `running`, `done`, `skipped`), the measured `rate` and its
sample count, `current` over `total` for a progress bar, and `results` per model so a
second model does not erase the first one's points.
`POST /admin/nodes/{name}/calibrate/cancel` stops a sweep and answers once the job has
settled; a load calibration cannot be cancelled that way, because it unloads models
and has to put them back. A cancelled run writes nothing. The points are buffered in
memory and written once at the end, so a cancel, a crash, a level without a sample or
a model that leaves the node mid-run leaves the curve file exactly as it was found —
the store never holds half a level.

**Where the result appears.** `GET /admin/nodes/{name}/calibration` carries a `curve`
block: the persisted points per model and level, straight from the store and labelled
with their `source` (`calibration` for a sweep, `live` for a point a host tick wrote).
That is the file, not the merged curve the optimizer reads — the ring's fresher levels
are added on top of it in memory (§4.2).

#### The prefill tour, the estimator, and the load keys

**The prefill tour prices chat models.** `ripple calibrate --prefill` sends one cold
prompt of 16 000 tokens to every (node, chat model that at least two nodes offer), one
node at a time, and writes what it measures as that node's price for that model —
`load_keys.<host>.models.<model>.pp_tps`, with `source: calibration`. It is the last
step of `ripple init` (skipped with `--no-tour`) and is bounded by a deadline of 600 s.
A model that is not resident is skipped unless `--allow-load` says otherwise: a tour
never costs a load nobody asked for. Utility models — embedding, rerank — are **not**
visited by design: a rebind moves a thread and these have none, so a prefill price for
them would price nothing (the tour accepts the engine types `llm` and `vlm`). The log
line says so; `docs/install.md` describes the tour and its flags in full.

**The estimator prices an embedding from its traffic.** A model the tour does not
visit is priced by the estimator (`ripple/estimator.py`, `placement.estimator`): every
300 s it reads the ledger's last 24 h and, per (node, model), takes the p90 of the
per-minute rates over the **pure-prefill minutes** — an embedding or a rerank has no
`completion_tokens`, so its minute counts as cold (issue #298) — and writes `pp_tps`
with `source: estimated`. Fewer than `min_minutes` (5) usable minutes gives no value at
all. A single run may move an existing rate by at most ×2 (`STEP_LIMIT = 2.0`); a
value clamped that way is counted in `threads.load_keys.estimator.limited`, and the
raw value it was computed from is in `estimates.<model>.<host>.<currency>.measured`.
The estimator never overwrites a rate the operator or a calibration wrote: those
are counted as skipped (`no_sample`, `operator`, `calibration`, `unchanged`), and
`/healthz → threads.load_keys.estimates` and `.estimator` say what it last produced
and whether it is running at all.

**What that means for the share.** `placement.choose()` picks a load key by request
class: `pp` for a utility request (embedding, rerank), `tg` for a chat turn. A node's
share in that currency is `rate_i / Σ rate`; a node with no rate for the (host, model)
pair keeps the share its **weight** says (`weight_i / Σ weight`), and the measured
nodes divide the remainder in their measured ratio. So until the estimator has five
cold minutes for an embedding — or the operator sets a rate — that embedding is
distributed by the weights. The keys, their storage and the `/healthz` fields are in
`docs/load-keys.md`.

**The operator sets a rate directly.** `POST /admin/nodes/{name}/load_keys` with
`{"model": "<id>", "pp_tps": <tok/s>}` writes an operator rate for that (node, model)
pair — `source: operator` in `~/.ripple/runtime.yaml`, never overwritten by the
estimator. `GET /admin/load_keys` shows every rate and the shares it produces;
`DELETE /admin/nodes/{name}/load_keys?model=<id>` hands the pair back to the estimator.
The page has no control for it on purpose: the two numbers are measurements. For a
utility model that is the way out the banner and `ripple doctor` name — one call per
node, and the share follows the rates on the next placement.

**The offer at runtime.** A chat pair without a price is not silent: `/healthz →
calibration` carries the offer (`pairs`, `declined`, `consequence`, `tokens`,
`utility`, `utility_minutes`), and the dashboard shows `banner.calibration` naming
the pairs and the command that runs the tour (`ripple calibrate --prefill`), with
one `Decline <pair>` button per pair. Declining POSTs to
`/admin/calibration/decline` (`{host, model}`) and records the pair in
`~/.ripple/runtime.yaml` as `calibration_declined`; the banner stops asking, the
price stays missing, and `ripple doctor` keeps naming it. `DELETE
/admin/calibration/decline?host=…&model=…` clears the decline and the offer
returns. The tour itself is available at `POST /admin/prefill-tour` (query
`nodes` or `node` repeatable, `allow_load=1`, `deadline` in seconds, `dry_run=1`;
`202` starts it, `409` while one is already running) and `GET
/admin/prefill-tour` (progress and the last summary); `ripple calibrate
--prefill` is the CLI over the same route. A utility model (embedding, reranker)
is never visited by the tour: its unpriced pairs are named by `/healthz →
calibration.utility`, `ripple doctor`'s `utility` line and the informational
`banner.utility_rates` — no button, nothing is sent, and both name the way out:
`POST /admin/nodes/{name}/load_keys` with `model` and `pp_tps`; until the estimator
has `min_minutes` cold minutes of its traffic its share falls back to the weight.

### 6.4 Replication — copy one model to another node

**What it does.** Copies one model's files from one node to the other over SSH,
reloads the target so oMLX sees it, and writes the source's per-model settings
back onto the copy. It writes to another machine's filesystem — every other
write path on the page (calibration, maintenance, model policy, parameters,
restart, the node list) stays on this host.

**What it costs.** The target leaves the pool for the duration of the reload, so
its capacity is gone while it re-reads its model directories. A large model is a
long copy — bounded at six hours by default — and it needs free space of at least
the model's size times 1.05 on the target.

**What can go wrong.** A copy that is interrupted leaves files behind that oMLX
may or may not see; the job reports what it wrote and what it did not. Settings
that cannot be replicated are named rather than silently dropped: three keys are
excluded by design, and any other mismatch — including a value that is `null` on
one side and set on the other — ends in `state: failed` with the differing keys,
never in a green job. The panel asks before it starts and shows the plan (size,
free space, destination path) first. The runbook is
[`replication.md`](replication.md).

### 6.5 Restart — end the process and let the supervisor start it again

**What it does.** Ends the RIPPLE process; `launchd` starts it again about a
second later. The page waits for the service to answer and then shows the new
`build.commit` in the footer, which is how you know the build you deployed is
really the one running.

**What it costs.** Every request in flight is cut — including the one that is
streaming into your own editor, because the operator's session runs through this
same service. Thread bindings are lost and rebuilt on first contact, which means
one cold prefill per active conversation.

**What can go wrong.** With work in flight the control asks a second time and the
endpoint answers `409` with the count and the nodes (`Repeat with force=1 to
restart anyway`); that is the drain warning, enforced. And the process may only
end itself when it is really supervised: if `launchd` does not own the PID, the
control is disabled and says so — a restart there would be a stop. The state
comes from `/healthz → restart`, so the reason is readable before anyone unlocks
the page.

### 6.6 Keys — who may call, and with which models

![The key page](images/manual-keys.png)

`http://<host>:8010/keys`. The **admin key** (`config.yaml` → `auth.admin_key`) opens
`/admin/*` and this page; `init` printed it once, and here it is only ever masked.
A **client key** is created on this page, opens `/v1/*`, and is shown exactly once.

**What it does.** One row per caller — name, masked secret, kind, model list,
created, state — with `rotate`, `disable`/`enable`, `revoke` and a form for a new
key. The store is `~/.ripple/keys.yaml` (`auth.keys_file`), mode `0600`, written
atomically, so a crash mid-save cannot empty it; an admin key in `config.yaml` wins
over the one in the file.

**The secret appears once**, after `create` and after `rotate`; then only the mask
`rip-L4…HJGx` remains — six and four characters of 36, enough to match a row to a
client, not enough to use it. `rotate` keeps name, kind and models and kills the
old value at once; `disable` keeps row and secret and answers `401` like a wrong
key; `revoke` deletes the row — the answer to a leak, since a disabled row keeps
the secret in the file. An idle key costs nothing; a rotation costs one client
update.

**The model list is per key.** Empty means all; otherwise `/v1/models` lists only
those and anything else answers `404 model_not_found`, not `403` — the model is not
there *for this key*. **The kind** decides what the traffic may occupy:
`interactive` keeps the global TTL (30 min) and a slot; `batch` gets
`affinity.batch_ttl_seconds` (120 s) and gives its slot up first; `one-shot` binds
no thread and takes no slot at all.

**A running thread is not interrupted.** The key is checked per request at the
start (`ripple/proxy.py:2089` → `_authenticate`, `ripple/proxy.py:2497`, disabled
rejected at `ripple/keys.py:394`), never mid-stream; `disable` flips the flag and
saves (`ripple/keys.py:501`) and touches no thread. The request in flight finishes,
its thread keeps the slot until the TTL, and every new request gets `401`; to free
the slot now, delete the thread (§5.3).

**What can go wrong.** The admin key lives in the tab (`sessionStorage`), goes out
as a bearer on every write and never in the URL; five wrong ones a minute per
address earn a `429`. A refused key is reported as a refused key — the notice
names the key and where the current one is (`config.yaml` → `auth.admin_key`), and
a key rotated by `ripple init --force` is the usual cause. A corrupt `keys.yaml`
stops the process at startup instead of starting with zero keys — which looks like
every client losing access at once. And `/keys` itself is open: without the admin
key it shows an empty table.

### 6.7 A cluster — one model over two Macs

**What it is.** oMLX can run one model as a deployment over both Macs: the
engine is split into ranks, the Thunderbolt link carries the collectives, and
one model is served — by the coordinator. For RIPPLE that pair is **one node**:
one card, one model row, one slot account, one capacity (§5.1, §5.2). Nothing on
this page creates a deployment; oMLX does that, in its own Cluster panel, and
RIPPLE's job is to show the result honestly.

**How to declare it.** On the host that represents the pair:

```yaml
hosts:
- name: willendorf-cluster
  cluster: true                    # a declaration — RIPPLE verifies it
  node_id: 11111111-…              # the coordinator: the member that serves
  addresses:
  - address: http://127.0.0.1:8000
    node_id: 11111111-…            # what this machine answers with
  - address: http://192.0.2.9:8000
    node_id: 22222222-…            # …and this one
  models:
  - <the model the deployment runs>
```

`cluster: true` needs at least two addresses and a `node_id`; a per-address
`node_id` is refused outside a cluster; an unknown key on a host is an error at
start-up instead of a line the parser drops. `ripple --config … --check` prints
what it made of the file. The second Mac answers with its **own** `node_id` —
that is the difference to a single machine with several addresses, where one id
is the only truth.

**What RIPPLE verifies, and what it takes on your word.**

- the **declaration** is yours: how many machines, which address, which
  `node_id`. oMLX publishes no member list — rank, peers and the coordinator's
  address live behind its admin key (`/admin/api/cluster/runtime`), and RIPPLE
  does not ask for that key. Exact membership is therefore not verified, only
  declared.
- the **confirmation** is the node's: `distributed: true` on a model means *this
  member is the coordinator of a deployment*, and `cluster.world_size` says over
  how many machines. RIPPLE reads both from `/v1/models/status` on every probe
  and sends the host's traffic to the member that reports the deployment. A
  member that answers with an id no declaration covers is `identity ✗` and is
  never a routing or preload target.
- the card can therefore be wrong about **who** the members are — you typed it —
  but not about **whether** a deployment runs: that is oMLX's own field.

**What it costs.** Nothing while no deployment runs: a declared cluster with
whole models loaded behaves like any other host. While a deployment runs the
pair serves one model — the second Mac's memory belongs to that model and is not
free for another one — and the ceiling the eviction guard prices against is the
coordinator's, never the sum of both.

**What it buys, and what it does not.** A model that fits on neither Mac can be
served at all — that is the reason to run a deployment, and it is capacity, not
speed. Measured on these two Macs, the pair runs at the slower member's rate:
1 178–1 296 tok/s prefill against 3 897–3 988 on the M5 serving the whole model
alone (`docs/measurements.md`, *A cluster against the fleet*). Two Macs across
Thunderbolt are not a faster Mac; they are a bigger one, slower than its fast
half.

**What can go wrong.** The expensive one: a member's own `:8000` server would
load the **whole** checkpoint if a request reached it, so a client pointed at
the second Mac's port gets a second copy of a 200 GB model instead of a share of
the deployment. Point clients at RIPPLE, never at a member. Two smaller ones: a
deployment that has not been loaded yet has `world_size: null` and reads as N
machines with nothing across them — a state, not a fault; and a preload of a
distributed model is refused with `cluster: <model> runs as a deployment over 2
machines; RIPPLE cannot load it`, because activation is oMLX's and a request is
not a way to start a deployment.

### 6.8 The split line — removed in #344

Until #344 the fleet block of the dashboard carried one line for the **dominant
model** — the one holding the most bound threads — with the numbers of the
split per node, all read from `threads.split` and none of them recomputed on
the page: the active target share with its source, the static weight share, the
actual share of bound slots, the 24 h work, the live per-thread decode rate and
the warm TTFT. The line duplicated the `Ziel`, `Ist` and `Abweichung` columns
and the period columns beside it, and carried hard-wired 24 h numbers; it is
gone from the page since #344. The server still serves `threads.split` (tested,
no consumer on the page), and the page draws no line even when a payload
carries it.

## 7. Using RIPPLE as a client

### 7.1 The OpenAI-compatible surface

Point the client's base URL at `http://<host>:8010/v1` and its key at a **client
key** (not the admin key). Served paths: `POST /v1/chat/completions`,
`POST /v1/completions`, `POST /v1/embeddings`, `POST /v1/rerank`, and
`GET /v1/models`. Streaming works; there is no read timeout on the proxy, so a
long generation is allowed to finish. Anything that speaks the OpenAI API needs
nothing else, and clients that read `OPENAI_BASE_URL` need not even be
configured.

```bash
curl -s http://192.0.2.10:8010/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $RIPPLE_KEY" \
  -H "X-Session-Id: my-conversation" \
  -d '{"model":"DeepSeek-V4.1-Flash-1017-oQ4e-mtp",
       "messages":[{"role":"user","content":"Hello"}],"max_tokens":128}'
```

The key is scoped: it carries a list of models, and `/v1/models` shows a client
only what its key may call. A model outside that list answers `404`, not `403` —
deliberately, so a key cannot be used to enumerate what else exists. Each
`/v1/models` row also carries `type` — such as `llm`, `embedding` or `reranker`,
or `""` when the node did not say — so a client can tell what a model is without
calling it.

**Rerank.** `POST /v1/rerank` speaks the Cohere/Jina shape: `query` (the string
to score against), `documents` (the list of strings), `top_n` (how many results
to return) and `return_documents` (whether the answer repeats the text). RIPPLE
forwards the body unchanged and passes the node's answer back unchanged:

```json
{"results": [{"index": 0, "relevance_score": 0.93,
              "document": {"text": "the first document"}}]}
```

`results` is the node's ranking; `document` is present when the node includes it.
There is no bare `/rerank` alias — a client that defaults to that path changes
its base URL or its path once.

**Utility requests.** An embeddings or rerank call is a utility request: it is
not a conversation. It holds no thread and no conversation slot, so it does not
appear in `threads_new` and does not take a slot a chat request is waiting for;
RIPPLE places it by load and residency alone, and admits it against the host's
utility budget (`hosts[].max_inflight_utility`, §5.5; it follows the cap in
effect when unset) rather than the chat budget. The placement deficit counts
both kinds of work as load on the same GPU — `max(weighted_slots + ephemeral,
inflight + inflight_utility)` — so a chat turn is placed away from a node that
is embedding and vice versa. A model the node labels `embedding` or
`reranker` is utility on any path, so a chat-shaped call to such a model gets the
same treatment. The response carries `x-ripple-reason: utility` and no
`x-ripple-thread`, and `/stats` counts the call in `requests_utility`. Nothing is
registered before the request is forwarded, so a utility call the node rejects
leaves no thread behind.

### 7.2 `X-Session-Id`, and why threads exist

The placement unit is the conversation, not the request. A conversation that keeps
landing on the same node keeps its prefix cache, and a cache hit is the difference
between a request that starts answering immediately and one that re-prefills tens
of thousands of tokens. Utility calls — embeddings and reranks — are the
exception: they have no conversation and hold no slot (§7.1).

Send `X-Session-Id` — any stable string per conversation — and RIPPLE never has to
guess: the id *is* the thread, and an agent that sets its own id is never moved to
the wrong node. Without the header RIPPLE recognises the conversation by a
fingerprint of the model plus the first user message (the system prompt is
excluded, because it carries timestamps), and after that by prefix similarity,
which survives a compressed conversation.

A thread holds its node's slot for 30 minutes after its last request
(`affinity.ttl_seconds`), and a slot is what keeps the cache warm. Short
single-message requests below the minimum prompt size hold no slot at all — they
are `ephemeral` and only load decides where they go. If you want a conversation to
end early, delete its line in the Threads tab; if you want it to stay, keep using
the same id.

### 7.3 What the response headers say

Every answer carries two headers, and a third when a slot is involved:

```
x-ripple-host: node-a
x-ripple-reason: thread
x-ripple-thread: sid:8f14e45f
```

`x-ripple-host` is the node that answered. `x-ripple-reason` is a short token from
the same vocabulary as the History tab: `resident`, `cold_load`, `evict_idle`,
`thread`, `new_thread`, `rebind`, `moved`, `fallback`, `model_gone`, `one_shot`,
`ephemeral`, `slot_evict`, `model_pinned`, `degraded_host`, `utility`. All of
them have a sentence in the dashboard catalog (`reason.<token>`) and a row in the
table in §5.4. One refusal token is outside that vocabulary: `quiet_window` is
carried by the `503` of an open measurement window (§6.1), beside `Retry-After`;
it is not a History reason and has no `reason.<token>` sentence.
`model_gone` is the one fallback that is not a failure: the bound node lost the
model's weights while another node held them, so the thread moved instead of
paying a cold load (§9.2).
`x-ripple-thread` names the slot the request used. Together they answer "where
did this go, and why" without opening the dashboard — which is what makes them
useful in a client's log. A utility request is the case with no third header: it
holds no slot, so there is no thread to name.

### 7.4 The request log

A request writes one line to the `ripple.request` log when it ends:

```
model=<model> host=<host> reason=<reason> client=<address> key=<key> thread=<label> thread_source=<sid|fp|sid+fp> prompt_chars=<n> prompt_tokens=<n> duration_ms=<ms> status=<code>
```

It names the model, the node, the reason token (§5.4), the client address, the
key's name — never its value — the thread and how it was found, the prompt size
in characters and in tokens, the duration and the status. `note=` carries the
proxy's remark (`stream`, a retry) and `decision=` the placement layer's note.

A long request has no line until it ends. To make it visible while it runs, a
request whose `max_tokens` is 8192 or more writes a second line at dispatch:

```
request_start model=<model> host=<host> prompt_tokens=<n> max_tokens=<m> key=<key> client=<ip> agent=<user-agent>
```

`agent` is the first 40 characters of the client's `User-Agent`. Smaller
requests write no `request_start` line.

### 7.5 Putting LiteLLM in front

**What it is for.** If keys, spend attribution or provider breadth become
requirements, LiteLLM is the gateway for them — and RIPPLE stays the placement
layer behind it. The division only works when RIPPLE is the **one** deployment
LiteLLM sees: LiteLLM then has nothing to choose between, and its request-level
routing cannot move a thread. [`comparisons/litellm.md`](comparisons/litellm.md)
§9 says why; this section is the configuration that was run, and what it did.

**The config.** LiteLLM 1.115.0, started with
`litellm --config litellm.yaml --port 4000`:

```yaml
model_list:
- model_name: DeepSeek-V4.1-Flash-1017-oQ4e-mtp        # what the client asks for
  litellm_params:
    model: openai/DeepSeek-V4.1-Flash-1017-oQ4e-mtp   # `openai/` = OpenAI-compatible
    api_base: http://127.0.0.1:8010/v1
    api_key: os.environ/RIPPLE_KEY                    # a RIPPLE client key
- model_name: Qwen3-Coder-Next-oQ4e
  litellm_params:
    model: openai/Qwen3-Coder-Next-oQ4e
    api_base: http://127.0.0.1:8010/v1
    api_key: os.environ/RIPPLE_KEY

router_settings:
  timeout: 600              # one attempt, seconds
  stream_timeout: 600       # one read on a live stream, seconds
  disable_cooldowns: true   # a RIPPLE 503 is a placement answer, not a dead node
  num_retries: 0            # RIPPLE retries the other node itself

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
  background_health_checks: false
  forward_client_headers_to_llm_api: true
```

One `model_list` entry per model RIPPLE serves, one deployment, always the same
`api_base`. Do not add a second entry "for failover": two deployments for one
model give LiteLLM a choice, and that choice is what this arrangement exists to
take away. Both variables must be in the environment: `RIPPLE_KEY` holds a
RIPPLE client key, `LITELLM_MASTER_KEY` the key LiteLLM requires from its own
clients — the client never sees the RIPPLE key.

**Timeout.** `router_settings.timeout` bounds one attempt, `stream_timeout` one
read on a stream; left out, LiteLLM uses `litellm_settings.request_timeout`,
6000 s. A cold load of a 400 GB model takes minutes, so 600 s is the floor here,
and the value in force rides on every response as `x-litellm-timeout` — measured
`600.0` with this config, `6000.0` without it.

**Cooldowns.** LiteLLM cools a deployment down on any 5xx. RIPPLE's 503 for
`conflict`, `model_locked`, `no_candidate` or `no_healthy_host` is a placement
verdict — the next request may be fine — and the operator wants RIPPLE asked
again, not LiteLLM deciding. `disable_cooldowns: true` switches the cooldown off
entirely; `allowed_fails` (default 3) and `cooldown_time` (default 5 s) are the
two-sided alternative if a cooldown is wanted. With a single deployment a
cooldown has nothing to route around: in the measured run every later request
still reached RIPPLE.

**Health checks.** `background_health_checks` is off by default and stays off
here. Turned on, every cycle sends a real completion (`max_tokens: 16`) to every
model; RIPPLE treats it as ephemeral, but it can cold-load a model — the cost
the comparison flags. If they are wanted, `health_check_interval` belongs in
`general_settings` (LiteLLM refuses it under `router_settings` with a
`ValueError` at start-up), and 3600 is a saner interval than 300 on a fleet of
resident models.

**Session header.** `forward_client_headers_to_llm_api: true` lets `X-Session-Id`
through: LiteLLM forwards the client's `x-*` headers and replaces
`Authorization` with the deployment key. Without it every conversation arrives
as a fingerprint thread (§7.2) — still sticky, but an agent that sets its own id
loses it.

**Retries.** `num_retries: 0` is the fifth knob and the easy one to miss:
LiteLLM's default is 2, and with it one client request became three RIPPLE
requests in the measured run. RIPPLE's own `proxy.retry_other_node` already
retries the other node before the first byte, so LiteLLM's retry only multiplies
the work — and against a `conflict` it can never help.

**What the measured run showed.** 23.12.2026, LiteLLM 1.115.0, RIPPLE at
`427aa95`, two stub oMLX nodes behind a throwaway RIPPLE on `:8011`, the config
above:

- **(a)** One chat completion with `X-Session-Id: rig-session-1` answered `200`
  in 0.12 s; RIPPLE's `/stats` showed `requests_total: 1`, `threads_new: 1` and
  the thread `sid:rig-session-1` on host `A` with `source: header`. A streamed
  request behaved the same way: `200`, four SSE chunks and `[DONE]`, thread
  `sid:rig-stream-1` on `A`.
- RIPPLE's headers reach the client, prefixed:
  `llm_provider-x-ripple-host: A`, `llm_provider-x-ripple-reason: new_thread`,
  `llm_provider-x-ripple-thread: sid:rig-session-1`, next to
  `x-litellm-model-name: openai/…` and `x-litellm-attempted-retries: 0`.
- **(b)** A request RIPPLE refused (`503 conflict`: a pinned model would have
  been evicted) came back from LiteLLM as **503** in 0.08 s, with RIPPLE's
  reason inside LiteLLM's envelope: `"type":"internal_server_error"`,
  `"code":"503"`, `"provider_specific_fields":{"reason":"conflict"}`, and the
  message `litellm.ServiceUnavailableError: … no host can take
  'Qwen3-Coder-Next-oQ4e' without evicting a running thread …`. RIPPLE saw
  exactly one request, and the next client request 23 ms later reached RIPPLE
  again — no cooldown. With LiteLLM's defaults (no `router_settings`) the same
  call took 4.2–5.0 s and reached RIPPLE **three** times (default
  `num_retries: 2`).
- **(c)** `X-Session-Id` arrives: the thread is `sid:…` with `source: header`.
  The same request without the header opened a fingerprint thread
  (`source: new`).

Not exercised in that run: a stream that outlives `stream_timeout`, and
`background_health_checks: true`.

## 8. Troubleshooting

Every entry below is: symptom, cause, what to do. The dashboard is the first place
to look in all of them; the numbers there carry their source in the tooltip, so
the same answer can always be confirmed with `curl` against `/healthz` or
`/stats`.

### A model is missing from `/v1/models`

**Symptom.** The client lists fewer models than the nodes offer, or a model it used
yesterday is gone.

**Cause.** Three candidates, in this order: the client's **key does not list the
model** (a key sees only what it may call); the model is **`hidden`** on every node
that offers it (§6.2); or no node's **model list could be read** — a node without
an admin key answers `401` on its own model list, and RIPPLE then knows nothing
about what it carries.

**What to do.** Check the key's model list on the `/keys` page first — that is the
common case. Then the Models tab: a model that is offered but not routable is
visible there, with its policy field. If neither explains it, run
`ripple doctor` — the `admin` line names the node that cannot be read, and the
`node` line names one that is down.

### `401 invalid api key`

**Symptom.** Every request answers `401` with `{"error": {"code":
"invalid_api_key"}}`.

**Cause.** The token is not a client key, or it is the **admin** key: the two are
different secrets and the proxy only accepts client keys on `/v1`. With
`auth.allow_loopback: true`, requests from the same machine are accepted without a
key — so a `401` from `localhost` means the key was sent but is wrong, not that
authentication is off.

**What to do.** Use the client key from `init` (or one created on the `/keys`
page). If it is lost, rotate it there with the admin key — the new value is shown
once. `auth_failures` in `/stats` counts the refusals; the log line names the path
and the origin, never the token.

### `503` and `507` — what they mean

**Symptom.** A request comes back `503` or `507`, or the fleet counters show one
of the two, and the number alone does not say what happened.

**Cause.** A `503` has five causes, and they look identical from the client:

- **No healthy node offers the model.** Every node that lists it is down,
  disabled, in maintenance or otherwise out of the pool, so the request never
  reached a node (`no_candidate`, `no_healthy_host`).
- **The node answered `no_slot`.** It had no free thread slot; RIPPLE passes the
  node's `503` through.
- **The model is locked and would have been evicted.** The request would only
  have fit by unloading a locked model, so RIPPLE refused it (`model_locked`).
- **A node's model list could not be read.** RIPPLE cannot tell whether that
  node carries the model (`model_list_unavailable` — the entry below).
- **A measurement window is open and the client key is not listed.** The window
  refuses at once with `503`, `x-ripple-reason: quiet_window` and `Retry-After`
  in remaining seconds (§6.1).

Three further tokens answer `503` and stand in the reason table of §5.4:
`conflict` (no node could take the request without evicting a running thread),
`model_disabled` and `model_hidden` (the operator switched the model off on
every node that offers it). From the client they are the same refusal.

A `507` has one cause: a node refused the load for memory — the model would not
fit under its ceiling, or the load failed for want of memory. RIPPLE passes that
answer through and counts it.

**Both are inside `errors`.** Every answer with status `400` or above increments
`errors`, a `503` and a `507` included, so `errors` is always at least their sum.
The two tiles in the fleet counters say `of which 503` and `of which 507` for
that reason; the rest of `errors` is the other 4xx/5xx answers. That nesting is
also why a single `503` no longer says which of its causes it was.

**What to do.** Read the reason. RIPPLE's own refusal carries `error.reason` in
the body; an answer passed through from a node carries the routing reason in
`x-ripple-reason` and the node's own text in the body. For `no_slot`, wait or
move the thread; for `model_locked`, unlock the model (§5.2.1) or accept the
wait; for `model_list_unavailable`, fix that node's admin key — `ripple doctor`
names it; for no candidate, bring a node back into the pool; for `quiet_window`,
wait for `Retry-After` or use a listed client key — the window ends by itself. A
`507` is a memory problem on the node: free memory there or use a smaller model —
a retry does not help until the node can hold the load.

### `503 model_list_unavailable`

**Symptom.** A request fails with `503` and the message says a node's model list is
unreadable.

**Cause.** RIPPLE cannot tell whether the node carries the model, because reading
the node's list failed — usually a missing or wrong oMLX admin key on that node, or
a node that has just restarted. It answers `503` rather than `404` on purpose: a
`404` would tell the client the model does not exist, which is a permanent answer
to a problem that will be fixed in a minute.

**What to do.** Fix the key for that node (`ripple doctor` names it on the `admin`
line), then retry — placement re-reads the list on its own. Nothing needs to be
restarted for this; a `503` here is a "not yet", not a "never".

### A request that looks like a hang — the cold load

**Symptom.** The first request for a model takes minutes, or the client times out
while nothing seems to happen.

**Cause.** The model was not resident on the chosen node, so oMLX is loading it. That
happens on two paths and both look the same from the client: `cold_load` (nothing had to
be evicted, or nothing could be forecast) and `evict_idle` (an idle model was unloaded
first — the normal case on a node that holds one big resident model). `/stats` counts
both in `cold_load`: the counter is incremented from the placement tier, before the
reason is read. `evict_idle` is the **subset** of those loads — the ones that first had
to make room — so it is counted in addition and never exceeds `cold_load`. A load that
evicted an idle model therefore moves both counters.

**What the client sees.** Nothing at all: the connection stays open, no headers are sent,
and the proxy has no read timeout — deliberately, because a long generation must be
allowed to finish. The first byte is the answer, 65–135 s later. A client with its own
60 s timeout gives up while the load continues; the retry lands on the same node and
queues behind the same load.

**What it costs.** The whole model, whatever the request size: a 485-token prompt can
pull 453 GB. There is no minimum prompt size and no exemption for one-shot requests.
The fleet card shows a loading line with the model, its size and an estimated remaining
time — an estimate from the node's calibration, which can be short.

**Was it checked?** If the node reports `residency` and a memory ceiling, RIPPLE
forecast the load and refused it when a locked, pinned or running model would have been
evicted (503 `model_locked` / `conflict`). If it reports neither — or the guard is off —
the load was allowed **unchecked**, and oMLX evicted by its own LRU. The response token
is `cold_load` in both cases; the request log line carries the difference in `decision=`
(`no_eviction_forecast`, `size_unknown`, `no_ceiling`).

**What to do.** Wait, and watch the loading line rather than retrying: a retry does
not speed the load up and may put a second request on the same node. If the
estimate is far off, calibrate that node (§6.3) — the ETA comes from the measured
load rate. If a load fails outright, the node answers `507` and RIPPLE passes it
through and counts it; that is a node-side problem (memory or disk), not a routing
one.

### Restart refused, or a drain that does not finish

**Symptom.** The restart button answers `409` with a count of requests in flight,
or a node in maintenance stays `draining (n)` for a long time.

**Cause.** Both are the same fact: work is still running. The restart refuses to
cut it without an explicit second confirmation, and a maintenance window waits for
the requests it already accepted. A single long generation — an agent turn with a
large context — can hold `inflight` above zero for minutes.

**What to do.** For the restart: wait for `inflight` to reach 0, or repeat with
`force=1` if you accept cutting the stream that is running (including your own).
For the drain: check the Threads tab — a thread with a request in flight keeps the
node busy; if it is stuck, the History tab shows the request that is not returning,
and the node's own log is the next place to look. `drained — safe to update` is
the line you are waiting for.

### A node will not leave the fleet

**Symptom.** The `Remove` button in the Nodes tab is off for a node, or a removal
answers `409` with `drain_timeout` and the node is still listed.

**Cause.** Two different things, and the button's tooltip tells them apart. If it
says `declared in config.yaml — disable it instead`, the node is part of the
hand-written baseline: the file is the truth for that machine, and a page click
must not be able to delete it — the server refuses with `config_host` and names
the disable call. Otherwise the deadline passed: the node was taken out of the
pool, the running requests did not finish within `fleet.drain_seconds`, and
nothing was removed — the node stays in the fleet and in the overlay, **disabled**.

**What to do.** For a `config.yaml` node, disable it (§5.1): it leaves the pool,
keeps its entry, and the decision survives a restart. For a deadline, wait until
the long generation is done and remove it again, or leave it disabled and bring it
back with `POST /admin/nodes/{name}/enable` when the machine is ready. A
`drain_timeout` is not a fault on the machine: it says a request was still
running, which is exactly what the deadline exists to report.

### A node was updated, and the version does not change

**Symptom.** You updated oMLX on a node and restarted it. The node is `healthy`
and serves models, but the fleet card and `/healthz → hosts[].version` still name
the old engine (`0.8.0rc1` while the node runs `0.8.0`).

**Cause.** The version is read from `/api/status` (the cluster probe
`/api/cluster/node_id` is the fallback — it answers 404 while the cluster feature
is switched off), and RIPPLE reads it
when a node is *resolved* — at start, on `--reinit`, when a node is added, and
after the flap guard declared it `down`. A clean restart for an update is far too
short for that: the node is back within seconds, the probes never fail enough
times to call it `down`, and the version stayed the one of the process that was
already gone. The same applied to the capability set.

**What to do.** Nothing, on a current build: every transition into `healthy`
re-reads what the node can tell us — version, model list with `loaded` and size,
capabilities, memory ceiling and usage — so the new version appears within one
`discovery.interval_seconds`, without restarting RIPPLE. The change is one line
in the log with both values:

```
version host=beta old=0.8.0rc1 new=0.8.0
```

If the version still does not follow, the node is not making a transition: it
never stopped answering `healthy`, so from RIPPLE's point of view nothing
happened. Check `last_seen` and `rtt_ms` in `/healthz` — an unchanged version
next to an unchanged `last_seen` means the probe loop is not running. That is
what `ripple … reinit` is for; it re-resolves and reads everything again.

## 9. The RIPPLE philosophy, or how to use it efficiently

**Two Macs behind RIPPLE give one user nothing unless the work above RIPPLE is
parallel.** RIPPLE places *threads*: one conversation is one thread, a thread
lives on one node, and it keeps its prefix cache there. A day that produces one
conversation at a time therefore produces one machine's throughput, however many
machines stand behind the proxy. That is the architecture and not a gap in it —
and an installation whose operator was never told so looks broken for a reason
that has nothing to do with the proxy.

**What the fleet multiplies.** Throughput, not the speed of one answer. One
thread runs at 62.5 tok/s on the M5 and 27.8 on the M3 (400-token prompt, 500
completion tokens, `docs/concurrency.md`). A second thread on the other node runs
at the same time: 90.3 tok/s across the fleet. Two machines are not two machines
added, though, because a node batches: six streams on the M5 give 99 tok/s
aggregate against 62.5 for one. Placement decides which machine a conversation
shares; the number of conversations decides whether there is anything to place.

### 9.1 Two ways to use RIPPLE

**A team.** One or more departments, several people, one fleet. The parallelism
is the people: five people typing at once are five threads. Nothing needs to be
configured for this — each person points a client at `http://<host>:8010/v1` with
their own key, and a new conversation goes to the node furthest below its target
share (the deficit rule, §4.1 and §9.2).

**One user with a cluster.** One person, one harness, several Macs. Here the
parallelism has to be *produced*, because the person is one. The fleet is only as
parallel as the work the harness cuts: an agent that works one issue at a time
uses one node, and the second Mac answers nothing.

**The decision question: how many threads does your day produce at the same
time?** Not in total — simultaneously, and independent of each other.

| threads at once | what the fleet delivers | where the number comes from |
|---|---|---|
| 1 | 62.5 tok/s; the M3 adds 0 | `docs/concurrency.md`, one stream on the M5 |
| 2, one per node | 90.3 tok/s = 62.5 + 27.8 | the two measured single-stream rates, summed |
| 6 on one node | 99 tok/s — batching, not placement | same table, six-stream row on the M5 |

If the answer is *one*, the second machine is a failover and a second opinion,
and §9.3 is the whole story. If it is *several*, §9.4 is about your harness, not
about RIPPLE — and that is where the time goes.

### 9.2 What RIPPLE balances — threads, not streams

**The unit is the conversation, and it is indivisible.** A thread is bound to a
node on its first request and keeps its prefix cache there: the prompt the node
has already read, warm on that machine and nowhere else (§4).

**The bound node is not a promise.** If the node loses the model's weights while
a thread is bound to it — an unload in the oMLX UI, a restart there — the next
turn is not admitted into a cold load as long as another node holds the model:
the thread is rebound to that node and the reason is `model_gone` (#250). On a
fleet where no node holds the model, the bound node loads it and the reason stays
`thread`: a cold start is then the honest answer.

**Why it is not balanced per stream.** A move costs a full re-prefill of the
prompt on the receiving node — `prompt_tokens / pp_tps(dst, prompt_tokens)`, read
from the measured size curve at the prompt's own size (§4.2): 32.8 s for a 135 k
context on the M5 and 118 s on the M3, against 34.3 s and 126 s measured cold.
What it buys is one answer at another node's decode rate. The turn
after that belongs to the same conversation, so either the thread stays where it
moved and pays once, or it moves back and pays again. Splitting a conversation
across nodes per turn is a way to pay a prefill per turn.

**Since #95 (merged), the arriving turn is priced.** Before a bound thread's turn
is dispatched, `placement.decide_migration` weighs stay against move with the
sweep's own arithmetic:

```
cost          = prompt_tokens / pp_tps(dst, prompt_tokens)  seconds of prefill (size curve)
gain_per_turn = 400 × (1/rate_src(n) − 1/rate_dst(m+1))     seconds per answer
benefit       = turns_left × gain_per_turn
threshold     = (cost × 1.5 + band) × 2.0 if moving back, else cost × 1.5 + band
```

and the turn moves only if `benefit > threshold` **and** `Δtotal > 0` (§4.1).
Three hysteresis mechanisms carry the numbers. The **band** is the interquartile
range of the last five `Δtotal` scans — measured, not configured, because no
constant is right for every model pair; with fewer than five samples it reports
`band=unavailable` and falls back to `min_gain_seconds`. The **return factor**
(2.0) raises the bar for a move back to the host the thread just left. The
**pin** (`max_moves_per_thread: 2` inside `window_seconds: 3600`) stops a
conversation that has spent its moves: for the rest of the window every arriving
turn stays, and the reason is `pinned`.

**So a conversation can move — when the move amortises.** `turns_left` is the
weakest number in the decision, and the one that makes the shape of the
conversation matter: it is bounded by the turns that already happened, so a
two-turn exchange almost never repays a prefill and a long conversation on a node
that got slow often does. Measured with the real `decide_migration` in the trace
harness (`tests/test_migrate_acceptance.py`; 20 turns, curves pp 800 tok/s and tg
40 / 28 tok/s — round numbers, not this fleet):

| trace | moves | wall clock |
|---|---|---|
| `equal_curves`, migration on | 0 | 202.500 s — exactly the stay baseline |
| `one_slow_node` | 1 (turn 2, to `m5-alpha`) | 209.786 s against 288.214 s with `migrate.enabled: false` — 78.43 s, 27 % |
| `flapping_fleet`, band 0 / return 1.0 | 10 | 199.2 s |
| `flapping_fleet`, measured band, return 2.0 | 4 | 196.0 s (staying: 200.2 s) |

**Two limits, in the same breath.** A node that has just started answers from the
persisted curve (#210), and a level nobody measured is no longer a wall: the lookup
interpolates between measured levels, holds the aggregate constant above the highest
one and clamps below the lowest (§4.2), and the prefill price comes from the
configuration, the node's own last cold prompt, or a probe. What is left is the
quality of the estimate rather than the possibility of the move — a fleet that has
never decoded under traffic has one measured point at best, and a decode sweep (§6.3)
is what puts real measurements there. The one wait left is `measuring`: a single turn
while the destination's prefill rate is probed, quiet by design — the header still
says `x-ripple-reason: thread`, and the obstacle rides in the request log's
`decision=migrate measuring …` field, because a probe in flight is not a fact about
the turn. And in a fleet with exactly one slow node, after the one
legitimate move every setting of band and return factor is without effect: the
only other host is the slow one, so `Δtotal` stays negative for ever. The
acceptance table in `tests/test_migrate_acceptance.py` records that as its row 3a
— `one_slow_node` with band 0 and `return_factor` 1.0 produces the same single
move and the same 209.786 s.

### 9.3 Scenario A: a team

**Nothing to configure.** A key per person or per department (§6.6), a client
that sends `X-Session-Id` or none (the fingerprint works, §7.2), and the weights.
Placement, affinity and the TTL do the rest.

**A worked example.** Five people, one conversation each, open at the same time:
five threads, target shares 60 / 40 from the 3 : 2 weights, so three on alpha
and two on beta. Ten conversations give six and four. Against
`max_threads: 20` per host that is 15 % and 10 % of the slots — a team of this
size never touches the ceiling.

**What the operator sees.** The Distribution block, per model, one row per node:
target share, actual share, and the difference. Thread slots on each card, `3 / 20`
with `target 60 %` underneath — the relative load is in that cell's tooltip, as a
percentage of the node's own single-stream speed (§4.3). In the fleet block, thread
hits as a share of all requests — in a team that number is high, and that is the
cache working:
people come back to their conversation, and their conversation is where they left
it.

**The limits.**

- **`max_threads: 20` per host**, 40 slots fleet-wide. A conversation that pauses
  loses its slot and its cache; a new one takes the slot of an idle thread.
- **`affinity.ttl_seconds: 1800`** — 30 idle minutes, then the next turn
  re-prefills.
- **The node's admission cap**, 6 per host in this example, 12 requests in
  flight fleet-wide. `max_inflight` in the file is an override and is no longer
  written by `init`; without it the cap comes from the node's own
  `scheduler.max_concurrent_requests` (else RIPPLE's default 8), and
  `hosts[].max_inflight_source` says which. That, not the 40 slots, is the
  ceiling on simultaneous work. From `spill_threshold` (4 on the M5, 3 on the
  M3) new threads stop going to that node and spill to the other.
- **`batch_ttl_seconds: 120`**, and batch threads are never moved
  (`batch_no_rebind`): two minutes cannot amortise a prefill.

### 9.4 Scenario B: one user, a cluster

> If your tokens are already rippling across your cluster, this chapter is for you.
>
> One Mac queues. Two Macs ripple.

**The rule: parallelise by independent unit of work, never by turn.** A turn is
not a work unit; it is one step of one conversation, and every step after the
first carries the context of the ones before it. Split by turn and each turn
lands where that context is not cached, so each one pays a prefill of a growing
prompt — 11 s at 40 k on the M5, 41 s on the M3 — to save a decode the other node
may not even do faster.

**Why splitting the work is free, measured.** A spawned unit shares 8 tokens with
the main turn: 0 blocks of 8192, `match_ratio ≈ 0.0001` (2 758 prefix probes,
requirements §6.3). oMLX reuses in 8192-token blocks, so a shared prefix shorter
than one block buys nothing — the child's context was never cached on the parent's
node to begin with. Giving the child its own thread destroys no cache; it pays one
cold prefill of its own context, which it paid before as well.

**What that looked like, before and after #92.** Four spawns of one session, at
the same time: **one** thread, `turns=272`, `active=3`, all three streams on
beta while alpha — weight 3, same model resident — sat at `inflight 0`. The
fleet delivered the M3's aggregate and the M5's 62.5 tok/s single-stream capacity
went unused. After #92 the same shape gives **four** threads on **two** hosts:
`sid:test4`, `#afafa107` and `#5c8fb4aa` on alpha, `#7fdb7237` on beta.

**How to cut, in practice.** One file per child. Four children on four files are
four threads, placed by deficit, and both hosts work at once. The cut is the hard
part and it is not RIPPLE's: an orchestrator that spawns children against the same
file produces four threads that collide on the same bytes (§9.6).

**`delegation.max_concurrent_children`.** In Hermes, the number of children in
flight is one setting, global to the harness and not per node. Set it to the
number of independent work units you can name before you start, not to the number
of machines: eight children are eight concurrent requests against the node's
admission cap (`max_inflight`, 6 per host in this example; the node's own number
unless the file overrides it), and past twelve concurrent requests the fleet has
no `inflight` left at all. The number to grow is the number of units, not the number of Macs — a ninth
machine behind a harness that runs one child at a time adds nothing.

### 9.5 The three regimes

| regime | what it holds | what a move costs | what it means for utilization |
|---|---|---|---|
| **ephemeral** | no slot, no thread, no cache | nothing to move | placed by deficit alone, so it is the one class that is spread evenly; a workload of short calls uses both nodes and still answers one call at a time |
| **thread** | a slot on one node for 1800 s after the last request | one full re-prefill, paid only if the remaining turns repay it | the node is chosen at the conversation boundary and then defended; balance is decided per conversation, not per request |
| **pinned** | the same slot, after 2 moves inside 3600 s | none — no move is evaluated | zero: the thread cannot be rebalanced for the rest of the window, and the fleet waits for the window or the TTL |

**Ephemeral** is the short single-message request below `affinity.min_prompt_tokens`
(8192), and the one-shot key that never binds at all. `x-ripple-reason: ephemeral`;
it holds nothing, so nothing is lost by placing it anywhere. Two hundred of them a
minute is parallelism. Two of them is not.

**Thread** is the normal case and the one #95 acts on: a conversation with a home,
a cache, and a price on every arriving turn. A move shows as
`x-ripple-reason: moved` and as a `migrate thread=… from=… to=…` line at `warning`.

**Pinned** is the same thread after it has spent its moves. Not an error state and
no operator action: the guard that keeps a conversation from paying prefills in a
loop. Note the near-namesake — `model_pinned` is not a pin and not a lock: it is the
reason a request had to go to the one node that offers the model. A model locked
against eviction (§5.2.1) produces `model_locked` and a 503 instead.

**Why two users with identical hardware report different experiences.** The first
runs one long conversation with tool calls: one thread, one node, and after two
moves a pin. The second runs four independent units at a time: four threads, both
nodes busy, and the optimizer has something to price. Same Macs, same weights,
same config file. The difference is the shape of the day.

### 9.6 What to watch, and two anti-patterns

**Two numbers per node, on the Fleet card.** `thread slots` — `3 / 20` — is how
many conversations call this node home. `inflight` — `2 / 6` — is how many are
working right now. A node with slots occupied and `inflight 0` is holding caches
and doing nothing; a node at `inflight 6` is the bottleneck. Balanced means both
cards show work, not that both show the same number. The second line of the slots
cell is the pair to read on a lopsided fleet: a target share well above the
relative load is a node that should have more conversations and does not.

**Anti-pattern (a): one long conversation, expecting a cluster.** One session, one
issue, hundreds of turns. It is one thread. #95 prices every arriving turn and
declines, because the benefit is bounded by the turns that already happened while
the cost is the whole prompt — and the sweep orders candidates cheapest-first for
the same reason (§4.5). The second Mac contributes 0 tok/s, correctly. Nothing on
the proxy fixes this; the cut has to happen above it.

**Anti-pattern (b): twenty spawns on one file.** Twenty children on one file are
twenty threads: RIPPLE will place them, both hosts will run hot, and the work is
one unit's worth of change, serialised again at merge time. Four children on one
file are not parallelism either. The rule that makes the fleet pay is **one file,
or one module, per child, and no two children in the same file**. If two units
must touch the same file, run them one after the other: serialising costs one
turn's decode time, parallelising costs the merge.

**What the installation is worth.** Not the number of Macs behind it. The number
of independent things the person in front of it has running at the same time.

## 10. Glossary

The words the dashboard uses, one meaning each: the fleet card, its tooltips and
this manual in one vocabulary, so that a number on a card can be read without
knowing how RIPPLE is built. Where two words sit close together, the entry says
what separates them. The page at `/glossary` follows the language chosen in the
dashboard and translates the entries; this manual and its PDF stay English.

**Fleet.** All nodes one RIPPLE instance knows about, with their weights,
sites and state. The unit the dashboard shows and the unit placement reasons
about.

**Node.** One oMLX installation behind RIPPLE, identified by a stable name,
reachable through one or more addresses. The machine identity is the
`owner_hash` from `/admin/api/device-info` (`/healthz →
hosts[].identity_seen`); the cluster id is `node_id` and can be `None` when
the cluster route is 404. A node is where a model is actually loaded and where
the tokens are actually produced.

**Site.** The place a node stands, named in `config.yaml`
(`sites[].networks`): the card prints it beside the role, and RIPPLE checks it
against the networks of the address it actually reaches the machine through —
a contradiction shows as `declared x, reached in y` and as one line in `ripple
doctor`. A location, not a routing rule: placement never reads it, so a node
in the wrong site is a wrong label, not a wrong decision.

**Cluster.** One oMLX deployment that runs a single model across more than one
machine: the engine is split into ranks, the Macs serve it together, and one
coordinator answers while the others feed it. In RIPPLE a cluster is **one
node** — one card, one model row, one capacity — declared with `cluster: true`
and one address per machine. The configuration says how many machines and
which; the node confirms what it can: `distributed: true` on the model and its
`world_size` (§6.7). Not the same word as in §9.4, where "a cluster" means
several independent Macs behind one RIPPLE: those are separate nodes with
separate models, and a cluster deployment is what replaces them while it runs.

**Snapshot.** The moment the numbers on the page belong to — the word and the
clock in the header, filled from the last pull of `/healthz` and `/stats`. The
word sounds frozen and the values are not: the page is never reloaded, it
replaces every value every two seconds, so a snapshot is the newest one and
not a copy you can hold still.

**RTT.** Round-trip time: how many milliseconds a probe took to answer,
`hosts[].rtt_ms` — the `/health` call RIPPLE makes to decide whether the node
is there at all. It is a property of the wire and of this moment, not of the
machine's speed; a node reached over a WAN shows it here first, long before
anything about its tokens is known.

**Request.** One call to the API — one prompt, one answer, one row in the
History table. Three counters carry the word and they count different things.
`requests total` is incremented at the top of the handler, before any node is
chosen: it counts **incoming** requests, once each — a request that fails on
one node and is retried on a second counts once, and a request that never
reached a node at all (a 503 with no host available) still counts. `6
requests` in a card's footer is incremented inside the per-node attempt, so it
is an **attempt** count: a request retried counts twice, once per node it was
sent to. `RQ` in the ledger counts the calls a node **answered**, added when
the answer is recorded. It is not a thread: a thread is the conversation, a
request is one turn of it, one thread carries hundreds of requests, and a
one-off request carries no thread at all. `RQ` and `inflight` still answer
different questions: what the node has answered since its counter began, and
what is running right now.

**Token.** One unit of text as the model counts it — a word, a piece of a word
or a punctuation mark; prompts, answers and context lengths are counted in
tokens, never in characters, and `tok/s` is tokens per second. It is also the
word for the credential a client sends (`API key`), which is why the ledger's
table is called *Load per API token*: there it means the caller, not the text.

**RQ, PTK, CTK, PP, TG.** The abbreviations over the work in **Load per
host**: `RQ` requests — counted by RIPPLE itself, one per answered call — and
`PTK` prompt tokens and `CTK` completion tokens, which the node reports from
its own usage figures; the two token columns are in millions (`Mtok`). `PP`
and `TG` are the trap: in the ledger's table they are **seconds** — the time
the node spent prefilling and generating, summed from oMLX's own
`prompt_eval_duration` and `generation_duration` — while on the card the same
two letters print the **rates** in tok/s (`prefill 812 tok/s · decode 61
tok/s`). Same letters, two quantities; the column header carries the unit, not
the letter. PTK is what the node read, CTK what it wrote.

**Error.** A request that did not come back as an answer. The card's `n
errors` (`hosts[].errors_total`) counts the ones the node never answered — it
was down, unreachable or refused the connection — while the ledger's `errors`
column counts those too and adds every answer the node returned with a 4xx or
5xx, so the two numbers differ by the refusals the node itself sent. A request
that never reached the node is an error and not a request; one the node
answered with an error is both.

**Thread.** One conversation, the unit of placement and of the prefix cache. A
thread holds a slot on exactly one node until it is rebound, deleted, its TTL
expires, or it is evicted. Eviction is the fourth ending and the only one
nobody asked for: when a new conversation arrives and the node has no free
slot, RIPPLE drops the least recently used idle thread to make room, counted
in the fleet block in the `Threads new` column, beside `… evicted` — the
alternative was measured before eviction existed: 24 finished threads,
`inflight 0`, and every new conversation refused with `503 no_slot`. The cost
is at most one re-prefill if that conversation comes back. Identified by the
client's `X-Session-Id` (`sid:…`) or by a fingerprint of its first message
(`fp:…`).

**Thread hit.** A request that arrived with a session id RIPPLE already knows
and found its thread — the fleet block's `Thread hits`, counted at the moment
the thread is found. It is not a cache hit: nothing is checked about whether
the prefix is still warm, and a thread that was just moved to another node, or
whose cache the node dropped, still counts as a hit. A high number says the
conversations stayed together, not that the prefill was skipped.

**Slot.** The place a conversation keeps on one node: while its thread holds a
slot there, the prefix cache stays valid and the next request skips the
prefill. The `thread slots` cell is the slots bound right now against the
slots the node may hold — `3 / 20`, where the second number is `max_threads`.
A slot is not `inflight`: a slot is held by an idle conversation too, until
its TTL runs out, the thread is rebound or it is deleted, while `inflight`
counts only what is running this second. So `3 / 20` beside `inflight 0 / 6`
is an ordinary state — three conversations keep caches here, none of them is
answering.

**Slot states (working, idle, silent).** The three words under the `thread
slots` cell, counting the slots a node holds: *working* means a request of
that conversation is running right now, *idle* means the slot is held while
nothing runs, and *silent* means nothing has run for fifteen minutes
(`THREAD_SILENT_SECONDS`, 900 s). They are not a partition: a silent thread is
idle as well, so `2 working · 5 idle · of those 3 silent` is one split with a
warning inside it, and the tooltip's `of those` is what keeps the third number
from being read as a fourth bucket — a silent thread still holds its slot and
its cache until its TTL runs out or someone deletes it, and only the same
conversation can wake it.

**Inflight.** The requests running on this node at this moment — the left
number of the `inflight` cell, against `max_inflight` on the right. It can be
0 while slots are bound (see **Slot**) and 0 while the curve still shows 1–4
(see **Series**): a running count says nothing about what the node did before.
`max_inflight` is the cap in effect on simultaneous work — a written
`hosts[].max_inflight` wins, else the node's
`scheduler.max_concurrent_requests`, else RIPPLE's default 8; `/healthz →
hosts[].max_inflight_source` says which (`config`, `node`, `default`).
`spill_threshold` is the lower number from which new work prefers another
node; a threshold above the node's cap is reported once and never rewritten.

**Ephemeral.** A short one-off request — under `affinity.min_prompt_tokens`
(8192) or sent with a one-shot key — that holds no thread, no slot and no
cache: nothing is lost by placing it anywhere, so load alone decides
(`x-ripple-reason: ephemeral`). It still counts as load on its node for
`affinity.ephemeral_window_seconds` (60 s) after it finished, so a burst of
short calls is not immediately forgotten by placement.

**Embedding.** A model that turns text into a vector instead of answering in
words — a utility model, so a call to it holds no thread and no slot and is
placed by load and residency alone, against the node's utility budget. Its
work is counted in tokens, not in conversation slots, because there is no
conversation to hold one. The placement deficit counts utility work beside
chat work on the same GPU — `max(weighted_slots + ephemeral, inflight +
inflight_utility)` — so a chat turn is placed away from a node that is
embedding and vice versa.

**Reranker.** A model that scores a list of documents against a query and
hands them back in order — utility like an embedding, no thread, no slot,
admitted against `max_inflight_utility`. Fifty one-document reranks are not
fifty fifty-document reranks, which is why the Distribution block measures it
in tokens when work share is on rather than counting calls. The placement
deficit counts utility work beside chat work on the same GPU, so a chat turn
is placed away from a node that is reranking and vice versa.

**Share, target share.** The part of the fleet's budget a node or a model
*should* carry, printed in the slots cell as `target 60 %`. On the card it is
the node's weight ratio — weights `3` and `2` mean 60 % and 40 % — an
intention, not a measurement. In the Distribution a decode-keyed chat model's
block carries that model's own decode share (`models[].hosts[].target_share`,
from `threads.target_share_tg`) and the column's sub-label says `decode
share`; a non-decode model — an embedding or a reranker — has no per-model
target and falls back to the node's weight ratio, the same 60/40 in every
block, with the sub-label `node weight`. What a block measures against it is
that model's own share of its slots (`Ist %`, from `threads.model_share`); the
fleet's own split — every bound slot on the node, whatever model it holds —
stands once above the blocks. The header names the currency the share is
measured in, because the column beside it counts **requests** — two different
quantities that read like a contradiction: three slots on each of two nodes is
50 %, while the same window may hold 116 requests on one and 6 on the other.
And it is not the `relative load` the same cell's tooltip carries: the target
is where the node ought to be, the relative load is what the traffic costs it
right now.

**Relative load.** The share of its own single-stream speed a node is losing
right now — `1 − current rate / solo rate`, printed as a percentage in the
slots cell's sentence, `Load 16 %`. `0 %` means it still runs at its solo
speed, and a `—` means *not measured*, which is not the same as 0. It is not
the target share: the target is the share the node should carry, the relative
load is the speed it is losing at this moment.

**Spill.** `spill_threshold` — the number of running requests from which a
node counts as full and new work prefers the other one; the inflight cell's
tooltip names it (`spills from 4`). It sits below `max_inflight` on purpose:
the cap is what the node can still take, the spill threshold is where RIPPLE
stops filling it.

**Rebind.** A thread taken from one node and bound to another, counted in the
fleet block's `rebind` cell (`threads_rebound`). One counter, two events, and
both are rebinds: the sweep's priced move, which evens out the distribution
and logs `rebind thread=… src=… dst=…`, and an arriving request that is
re-homed before its dispatch, logged `migrate thread=… from=… to=…` and
recorded in the History with reason `moved`. What separates them is who pays:
the sweep moves an idle thread for the fleet's balance, the arriving turn
moves itself because the prefill pays for itself over the turns that remain.
The counter does not tell the two apart — the reason in the History does.

**Sweep.** The periodic pass behind `placement.optimizer` (issue #80): every
`interval_seconds` (30 s) it asks which node carries the highest relative load
and whether moving one idle thread would raise the fleet's **total**
throughput, and it moves at most `max_moves_per_hour` (4) threads an hour. It
is not the per-request rebind decision — the sweep scans the fleet, the rebind
guards each single move — but a move the sweep makes is counted in the same
`rebind` cell. A node whose concurrency curve has never been measured is
skipped (`no_curve`), so a fresh install moves nothing.

**Curve.** The decode rate a node has measured at the concurrency levels it
has a point for — the `curve` cell's list, e.g. `1–6, 8` on one node and `1–5,
7, 8` on another, with the age of that measurement under it. A level counts
when it has at least `CURVE_MIN_BUCKETS` (3) clean 5-second buckets or a dated
point in the curve store that survives a restart; a level the series knows
only from a stale EMA is dropped (issue #211), because "carried over from a
request that ended an hour ago" is not a measurement. Calibration measures a
handful of levels and live traffic adds more up to `max_inflight`, so the list
differs per node and per model — a level nobody measured is estimated from its
neighbours. Above the **highest measured** level the *total* is held constant,
`r(k) = T(k_max)/k` — not the rate — and below the lowest the rate is clamped;
nothing anywhere saturates at 4. It says how fast the node delivers *at that
load*, not how loaded it is now. Placement reads it to decide whether moving a
conversation here is worth it, and it is written to `~/.ripple/curve.json`, so
it survives a restart. The same word is used for the **prefill size curve**,
`load_keys.<host>.models.<model>.pp_curve`: cold prefill rates at 2k / 8k /
24k / 64k tokens from `tools/prefill_bench.py`, interpolated at the prompt's
own size, clamped below the smallest, held constant above the largest and a
dip repaired by a running maximum of the rate. The `curve` cell on the card is
the decode curve.

**Calibration.** A measurement run on one node, started with its `Calibrate`
button or `ripple calibrate`: the *load* half loads the node's own models one
after another and times each, and the *decode* half streams a fixed prompt at
1, 2, 3 and 4 parallel requests and fills the curve with measured points. What
the load half yields is **seconds**: every sample is a size in gigabytes and
the time it took, and a load nobody measured is read off those points
piecewise-linearly between them — which is the remaining time on a loading
line. Nothing is tuned and nothing is statistical. It does not calibrate
memory: no part of the run measures or corrects how many gigabytes a model
occupies, and the size on the card comes from the node's own report, not from
here. It needs the node quiet: the button is off while a request runs there, a
script needs `--force` for a node that still holds a thread, and a model that
is locked and resident refuses the load half (the sweep evicts nothing, so it
does not care). Since #291 `ripple calibrate --prefill` is a third kind: the
prefill tour sends one cold 16 000-token prompt to every chat pair on two
enabled nodes and writes `pp_tps` with `source: calibration` (utility models
are skipped by design). A model the tour does not visit is priced by the
estimator from its own cold minutes (`source: estimated`); the offer, its
decline and the tour endpoints are in §6.3.

**Node total.** The throughput the fleet card shows for a node: the sum of the
rates of every model the node ran in the measured bucket, `n · rate` per
model, added up. Throughput is additive across models — two models decoding 60
and 30 tok/s mean the machine produced 90 tokens per second — and that is the
statement *how busy is this node* asks for. The `n` in `n · rate` is the
streams in the bucket, a mean over its samples, so it can be fractional and is
comparable to `inflight` rather than identical to it. It is not a measure of
load: a token from a 400 GB model and a token from a 9B one are not the same
amount of machine work, and when traffic moves from the small model to the big
one the sum falls while the machine works harder. Load is `inflight` against
the admission limit. There is no per-request counterpart at node level,
because `total / n` across different models describes none of them; the
per-request rate lives in the distribution tab, per model. Three states, and
`partial` in the payload is true for the last two: measured; **held**, the
last measured rate carried over while a generation runs, an estimate and not a
lower bound; and **unvollständig** (`unrated_n > 0`), a model ran that has no
rate yet, so the sum covers only the rated models. Two ages: the bucket age,
since the last sample of any kind, and the rate age, when the rate behind a
positive total was actually measured — it can be minutes old while the node is
busy. A node with no sample at all says `no measurement since the restart`; a
node that is working without a rate says `working, rate unknown`.

**Series (tachograph).** The line under a card's metrics: the **Node total**
in 5-second buckets over the window named at its right edge (15 minutes), fed
by the 10-second probe and held in memory. One line, not two — the per-request
rate left the chart for the distribution tab, where the model it belongs to
has a name. A bucket without a rate is a gap, not a zero: the chart never
interpolates. Four states, four looks: no sample (no point), nothing ran
(`0.0`, a point at zero), ran without a rate (no point), measured (a point,
marked `~` when the rate was held). `hosts[].series` stays per model — the
concurrency curve prices moves from it — while the card reads
`hosts[].series_node`; the `per_thread` key inside a series entry is
historical naming, and what it holds is a per-request rate, so the page must
not call it per thread. It is not `inflight`, the cell beside it: that one is
the node's count **now** and includes requests that never produce a rate,
while every point here belongs to one past bucket. It is not the `curve`
either: the series is live and starts empty with the process, while the curve
is a measurement that outlives a restart — which is why a card can show `1–4
parallel` in `curve`, `no measurement since the restart` under the series and
`inflight 0` with no slot bound at the same time.

**Ceiling.** The memory a node may use at all: the right-hand number of the
`41.9 GB of 64.0 GB` line over the memory bar, as the node reports it in its
own `/health`. Nothing is loaded beyond it. It is not the `hard threshold`:
the ceiling is the absolute wall in GB, the hard threshold is the share of it
from which the guard refuses.

**Guard.** Whether the node refuses a cold load that would push memory past
the hard threshold — `Guard on` or `Guard off` in the card's footer. On, such
a load is answered with `507` instead of an eviction; off, it is allowed
unchecked and oMLX's own LRU decides what makes room.

**Hard threshold.** The share of the ceiling from which the guard refuses a
load — `0.95`, i.e. 95 %, the dashed marker in the memory bar, printed as
`limit 95 % (estimated)`. The guard compares it with the *estimate*
(`used_bytes`), not with the measurement, so the marker applies to the hatched
estimate stretch of the bar rather than to the solid fill.

**resident_size.** `resident_size` — the bytes oMLX plans to hold resident for
this model on this node under the node's current runtime settings, the number
its own admission compares against the ceiling. `/healthz → models[].hosts[]`
carries it with `size_source`: `runtime` (a loaded model's own
`resident_estimated_size` from `/v1/models/status`), `offload` (the
SSD-offload table bytes from `/admin/api/models`, e.g. DeepSeek V4.1 Engram or
Qwen4 PLE) or `estimate` (the full `estimated_size` when no offloaded plan is
published). `size_uncertain` is true when offload is active but oMLX publishes
no byte figure for it — MoE expert offload on a family without a table, or hy4
Engram — so the value is the full estimate and the load forecast uses that
full estimate. oMLX's own admission compares `resident_size` against its
ceiling; `estimated_size` remains the full checkpoint.

**Prefix cache.** The KV state of a conversation's prompt that a node keeps
after answering, so the thread's next request reuses it instead of paying the
prefill again — the reason a thread is worth keeping in place. The `cache` row
shows the tokens of the last answer that came from it against that request's
prompt (`689 / 694`); `0` means the prefix was cold, `—` that the node
reported nothing.

**Prefill.** The phase in which the node reads the prompt and builds the KV
cache, before the first token appears. It is the expensive part of a cold
start, and the reason a thread is worth keeping in place: a cached prefix
skips it.

**Decode.** The phase in which the node produces tokens one at a time — the
`tok/s` number on the cards. Prefill and decode are the two phases the dot
next to a loaded model blinks for.

**Capacity (Σ tok/s).** The **capacity of the cluster for this model** in the
load block's model table: the sum of the per-node `tok/s now` of the hosts
that offer it — `hosts[].series[].total` in the current 5 s bucket, the same
number the distribution block prints (n · per-thread). It is what the fleet
delivers for this model in parallel, not the sum of the per-node decode EMA
(`tg_tps`, one stream per node) and not what one stream averaged across all
nodes and all concurrency. A host without a sample in that bucket is unknown,
not 0, and does not enter the sum; a node with n = 0 contributes 0.0; a model
no host has measured reads `—`, and so does the total row, because capacity is
a property of one model and two models share the same machines. The rate the
period actually delivered — `Σ completion_tokens / Σ generation_seconds`, and
`—` below 30 s of generation — sits in the cell's tooltip beside the capacity,
with the sample it was taken from: what the cluster can do and what it did are
two numbers, and the distance between them is the explanation, not an error.
It is not the **Node total** (a node's aggregate throughput in one 5 s
bucket); it is the sum of the per-model rates the distribution block prints
per node, which carry `now` because they are the newest bucket.

**Ledger.** The per-node record of what each machine *did* since the last
reset: idle, loading, prefill, mixed and decode as exclusive seconds, plus
requests and tokens. The per-`(host, model)` minute/hour buckets also carry
`stream_seconds` (Σ n · dt from the probe tick), so `stream_seconds /
sampled_seconds` is the mean number of streams in that slot — the denominator
of the time-based split (issue #146). The five states add up to
`sampled_seconds` — the time the node was actually observed in that window,
each ten-second tick charged to the state seen at its start — and that is the
denominator of every percentage in the load rows: a state's share is its
seconds divided by `sampled_seconds`, not by the window's wall clock (see
**Window, since**). Time a host spends in an operator-declared maintenance
window is booked as `maintenance_seconds` instead of a state and counted in
`sampled_seconds`, so the five states plus `maintenance_seconds` add up to
`sampled_seconds`; a host that stops answering is charged nothing after its
last answer (issue #330). It lives in `/stats → host_stats` and `/healthz →
load`, is persisted in `~/.ripple/host_stats.json`, and is the table *Load per
host* — the first of the three in the **Loads (hosts, API, models)** section.
It counts the node's work, not RIPPLE's decisions.

**Uptime.** The runtime of the RIPPLE process since its last start
(`uptime_seconds`), printed in the footer and cleared only by a restart — not
by a ledger reset: **Window, since** is the stretch the ledger covers, and
`POST /admin/stats/reset` moves that window while the uptime keeps counting.

**Window, since.** The stretch of time the ledger's numbers cover: `since` is
when it began — the last reset, or the start of the process if the ledger was
never reset — and the length printed after the dot is the wall clock until now
(`window_seconds`). Inside it, `sampled_seconds` is the time the states were
actually observed: a tick the node did not answer adds to the window and to no
state, so the five states add up to `sampled_seconds` and not to
`window_seconds`.

**Requests in the window.** The `requests` column of the Distribution block:
the ledger's `requests` for the selected period — per node and model from
`load.hosts[].models[<model>].requests`, and per node for the fleet row from
`load.hosts[].requests`. It is the same counter as the ledger's `RQ` for that
period, not a second one: the period selector at the head of §2 chooses the
span, and the column's sub-label names it. A model that served a request only
outside the period shows 0. It counts what RIPPLE sent, so a retry is a second
dispatch and counts again, even to the same node; one request retried on the
other node appears under both. The `Requests since start` cell that used to
stand beside it is gone — the column follows the period now.

**Segment.** One stretch of a node's load bar: the width of a single state in
that row, drawn as its share of the row's sampled window, with its duration
and percentage in the tooltip. A state with zero seconds gets no segment at
all — a hairline of nothing would look like a measurement — so an empty bar
means nothing was sampled in that window — with idle hidden, that the whole
window was idle — and not a row of zeros.

**Cross-check.** The second book under the Load block: `RQ`, `PTK` and `CTK`
read from each node's own SQLite (`GET /admin/api/usage?range=7d`,
`?range=30d`), printed beside RIPPLE's ledger and never added to it. It is
comparable only for those two periods: the node knows today, 7 days and 30
days, and today begins at midnight rather than at the block's window. It is
there to be compared, not merged — the gap is the traffic that went past
RIPPLE — and it is deliberately independent: `POST /admin/stats/reset` zeroes
RIPPLE's ledger and leaves the node's table counting, so right after a reset
the two disagree and both are right.

**Overlay.** The operator state RIPPLE keeps *on top of* oMLX without writing
into it: maintenance windows, model policy and locks, the fleet itself, and
the measured load keys — `~/.ripple/maintenance.yaml`, `models.yaml`,
`runtime.yaml`. `runtime.yaml` also carries `load_keys` (the measured
`pp_tps`/`tg_tps`, `pp_curve` and their `source`) and `calibration_declined`
(the declined prefill offers); the measurement window is its own file,
`~/.ripple/quiet.yaml` (`placement.quiet_file`), not the overlay. It is an
overlay in the literal sense — RIPPLE reads it before it routes, oMLX never
sees it — which is why switching a model off, putting a node into maintenance
or adding a machine is always reversible and never changes the oMLX
installation. `config.yaml` is the baseline underneath it and is never written
back to; a node in `runtime.yaml` is one that only exists there, which is why
it can be removed again and why the fleet card marks it `added at the page`
(§5.1). The baseline is the one thing that cannot be undone from the page: a
node `config.yaml` declares answers `DELETE /admin/nodes/{name}` with `409
config_host` and the words *disable it instead*, because a click must not be
able to delete a machine from the file — disabled, it stays in the file,
leaves the pool, and the decision survives a restart.

**API key.** The bearer token a caller presents: a *client key* made on
`/keys`, which opens `/v1/*`, names the caller in the ledger's *Load per API
token* table and can be limited to a model list — or the *admin key* from
`config.yaml`, which opens `/admin/*` and every write control on the
dashboard. The page asks for the admin key once and keeps it in the tab;
without it the controls are greyed out and say why.

**Lock.** A promise of residency, set with the padlock on the Models tab: a
locked model is not evicted to make room for another, and RIPPLE preloads it
as soon as a node that lists it is healthy. It belongs to the model, not to a
machine, and it is not the policy field — `disabled` and `hidden` decide
whether a model is routed to, the lock decides whether its weights may be
unloaded. Not to be confused with a pinned *thread*, which has spent its moves
and has nothing to do with memory.

**Maintenance.** A window the operator declares on a node: it takes no new
work, the requests already running finish, and RIPPLE changes nothing on oMLX
— the window lives in `~/.ripple/maintenance.yaml` and survives a restart of
RIPPLE. A window with an end returns the node by itself, one without an end
runs until it is ended. Not the same as **Drain**: a window keeps the node in
the fleet, a drain is the bounded wait before a node is removed or disabled.

**Drain.** Taking a node out of the pool *and waiting*: no new work is
dispatched to it from the first moment, the requests it already accepted
finish, and only then is the node removed (`DELETE /admin/nodes/{name}`) or
kept and disabled (`POST /admin/nodes/{name}/disable`). The wait is bounded by
`fleet.drain_seconds` (120 s by default); when it expires nothing is removed
and the node is left disabled. Draining is the difference between a removal
and a cut — a request pulled out from under a node answers with a truncated
stream instead of an error.

**Load key, prefill price.** The two rates a (node, model) pair is priced in:
`pp_tps` for prefill and `tg_tps` for decode. `pp_tps` is the prefill price —
seconds of a move are `prompt_tokens / pp_tps` — and its author is kept in
`source`: `calibration` from the prefill tour's one cold 16 000-token prompt,
`estimated` from the estimator's p90 over cold minutes, or `operator` from a
hand-set value, a `config.yaml` line or a hand-edited overlay; the operator's
value is never overwritten. Since #290 a pair can also carry a measured
prefill size curve, `load_keys.<host>.models.<model>.pp_curve`, with one rate
per size (2k/8k/24k/64k), interpolated at the prompt's own size, clamped below
the smallest, held constant above the largest and a dip repaired by a running
maximum. The rates are stored in the runtime overlay
(`~/.ripple/runtime.yaml`) and served by `/healthz → threads.load_keys`
(rates, `source`, `pp_curve`, `estimates`, `estimator`); the admin API is `GET
/admin/load_keys` and `POST/DELETE /admin/nodes/{name}/load_keys`.

**Measurement window (quiet).** A bounded time in which RIPPLE serves only the
listed client keys and refuses every other client with `503`,
`x-ripple-reason: quiet_window` and `Retry-After`, so a benchmark measures its
own work and nobody else's. It is an end timestamp in `placement.quiet_file`
(`~/.ripple/quiet.yaml`): the check is `now < until`, an expired or unreadable
file means no window, and the window ends by itself — `DELETE /admin/quiet`
ends it early. `POST /admin/quiet` takes `{minutes, keys, reason, by?}` and
refuses `minutes` above `placement.quiet_max_minutes` (240), an empty or
unknown key list, or an instance with `auth.enabled: false`
(`quiet_window_invalid`). `/admin/*`, `/healthz`, the dashboard, `/v1/models`
and loopback are never affected. `/healthz → quiet` carries `open`, `until`,
`seconds_left`, `minutes_left`, `keys`, `reason`, `since`, `by` and `refused`;
the dashboard shows `banner.quiet`; `ripple quiet [open|close|status]` and
`ripple doctor`'s `quiet` line are the terminal side.

**Hardware line.** The line under a node card's head that says what machine it
is: chip and variant, GPU cores, memory, the load rate `1 ÷
load_seconds_per_gb` in GB/s (one decimal, `—` when missing or non-positive),
the cache (`Cache 15 GB`, `Cache off`, `—`, SSD cache size and directory in
the tooltip) and the first eight characters of the node's `node_id` in front
of it. Its source is `/healthz → hosts[].hardware`: `chip`, `variant`,
`chip_name`, `gpu_cores`, `memory_gb`, `load_seconds_per_gb`, `load_rate_gbs`,
`owner_hash`, and `cache` with `enabled`, `hot_cache_max_size_gb`,
`ssd_cache_max_size_gb` and `ssd_cache_dir`. The hardware is refreshed every
600 s; a missing value is `—`, never `0`, because an older oMLX without
`/admin/api/device-info`, a 401 or a timeout is an unknown machine, not an
empty one. The `owner_hash` is carried for a hardware swap under an unchanged
name.

**Owner hash, machine identity.** The machine identity RIPPLE keeps for a
node: the `owner_hash` from `/admin/api/device-info`, an oMLX-computed
fingerprint of IOPlatformUUID, chip, GPU cores and memory with no version and
no install id, so it survives restarts, updates, a rename and an address
change. It is served as `/healthz → hosts[].identity_seen` and is what RB-9
and the calibration key are built on. It is not the cluster id: `node_id` is
the cluster's id (it can be `None` when the cluster route answers 404) and
still feeds `node_id_seen`, the `identity_mismatch` check and the coordinator
choice. A declared `node_id` that can no longer be verified no longer removes
the host from the fleet; a wrong one still does. Calibration entries are keyed
by `owner_hash`, store the configured `host` beside their samples, merge
rather than overwrite when the hash changes, log the migration, and a shared
hash is a fleet warning.

---

*Sources for this manual: `ripple/dashboard.py`, `ripple/static/dashboard.js`, the
message catalog `ripple/static/i18n/en.json`, `docs/install.md`,
`docs/model-policy.md`, `docs/replication.md`, `docs/cluster-plan.md`, the key
page (`ripple/keys.py`,
`ripple/keys_page.py`), and for the fleet overlay and the drain `ripple/config.py`
and `ripple/hosts.py`. Chapter 9 rests on `ripple/placement.py`, the defaults in
`ripple/config.py`, `docs/concurrency.md` and the traces in
`tests/test_migrate_acceptance.py` / `tools/trace_migrate.py`. Screenshots: a
two-node test fleet on a throwaway instance, with invented data.*
