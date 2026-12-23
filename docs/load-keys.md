# Two load keys: prefill and decode

A node has **two** rates, not one: how fast it processes a prompt (prefill,
`pp_tps`) and how fast it generates tokens (decode, `tg_tps`). They are not
proportional. Measured 13.12.2026 on the two Macs of this fleet:

| Work | alpha | beta | Ratio |
|---|---|---|---|
| Embedding prefill, batch 16 | 10 668 tok/s | 2 721 tok/s | 3.92 : 1 |
| Embedding prefill, batch 64 | 8 851 | 2 836 | 3.12 : 1 |
| Chat prefill (7 786 tokens) | 7 240 | 2 097 | 3.45 : 1 |
| Chat decode (128 tokens) | 51.2 | 38.7 | 1.32 : 1 |

The weights (`weight: 3` / `weight: 2`) are one ratio for all of it, so they can
be right for at most one kind of work. Hence two **load keys** next to the
weight:

| Currency | Work it is about | Share of a node |
|---|---|---|
| `slots` | thread slots (the weight) | `weight_i / Σ weight` |
| `pp` | prefill-bound: embedding, rerank | `pp_tps_i / Σ pp_tps` |
| `tg` | decode-bound: chat | `tg_tps_i / Σ tg_tps` |

With the numbers above the prefill share is **79.7 % / 20.3 %** and the decode
share **56.9 % / 43.1 %** — both against the weight's 60 / 40.

`placement.choose()` picks the currency by request class: `pp` for a utility
request (embedding, rerank), `tg` for a chat turn. Chat gets `tg` as a whole
class, which is a known approximation: a chat request is one prefill *and* a
decode, and the mix moves with the prompt length. The long-prompt end is priced
separately by `placement.prefill_bias`, which charges the extra cold prefill a
long prompt costs on the slower node.

## Where the numbers live

Three levels, and the more specific one wins:

* `hosts[].pp_tps` / `hosts[].tg_tps` — the node's own rate, for every model it
  serves. This is what a hand-written `config.yaml` carries;
* `hosts[].model_rates.<model>.pp_tps` / `.tg_tps` — the rate of one model on
  that node. Measured per (node, model), because the prefill rate depends on the
  engine and the batch size, not on the machine alone;
* `load_keys.<host>.models.<model>.pp_curve` — the model-level prefill **size
  curve** (`{prompt_tokens: tok/s}`, runtime overlay only): 2k / 8k / 24k / 64k
  cold prompts from `tools/prefill_bench.py`. The rebind price is
  `prompt_tokens / pp_tps(dst, prompt_tokens)`: the curve is interpolated at the
  thread's own prompt size first, and the scalar is only the fallback
  (`proxy._pp_price`, `placement._pp_rate_at`). The curve rules are: linear
  interpolation between measured sizes; clamped to the smallest measured rate
  below the smallest size; held constant above the largest size (so cost stays
  linear in tokens); and a dip repaired by a running maximum of the rate
  (isotonic, because a larger prompt is never prefilled slower per token). The
  curve is model-level only — `pp_curve` requires `model`.

The decode **concurrency curve** (`rate_h(n)`, `placement.curve_file` →
`~/.ripple/curve.json`) is a separate document from the load keys: one point per
(node, model, level) with `rate`, `samples`, `measured_at`, `last_sample_at` and
`source`. Since #330 the live flush submits only new 5 s buckets, `samples` is a
bounded rolling window (at most 720 buckets) rather than a lifetime count, and
`last_sample_at` names the newest sample window while `measured_at` is only the
write stamp; the isotonic repair behind `rate_h(k)` is sample-weighted PAV instead
of a running maximum. Since #332 the live curve's primary channel is the
**per-request sample**: every completed request adds one `(n_during_decode, rate)`
observation — the mean in-flight `tg` stream count over its own decode interval
(rounded to the integer level), with `rate = completion_tokens /
generation_duration` — and `samples` counts those requests one each; the 5 s
ring's EMA buckets are only the fallback for a level no request sample exists for.

A pair without a curve has a five-step price chain, in this order: the size
curve → the persisted scalar `pp_tps` (model level, else node level) → the
configured `placement.rebind.default_pp_tps` → the ledger's cold prefill rate
`cold_pp_tps` → an 8 000-token probe (since #290; it was 512 tokens). The
decision names the step it used (`pp_source=curve`, `pp=curve`, …); no probe is
scheduled when an earlier step prices the pair.

Both scalars are optional. A node without a rate is **unmeasured**, not slow: it
keeps the share its weight says, and the measured nodes divide the remainder in their
measured ratio. With every node measured that is the plain `rate_i / Σ rate`;
with none measured it is the weights, i.e. exactly the behaviour before the keys
existed. A node that was just added therefore keeps some work — a node at 0 %
would never be measured, and never being measured is how it stays at 0 %.

## Writing them at runtime

The rates are measurements, so they are not page controls: `PATCH
/admin/config/hosts` refuses `pp_tps` / `tg_tps` / `model_rates` for that reason.
Two ways in:

**Admin API** — the path an estimator uses, no restart needed (the share is
computed on every placement, nothing is cached):

```bash
# the node's own rate, for every model
curl -sS -X POST http://127.0.0.1:8080/admin/nodes/alpha/load_keys \
  -H "Authorization: Bearer $RIPPLE_ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"pp_tps": 79152.0, "tg_tps": 50.9}'

# one model on that node
curl -sS -X POST http://127.0.0.1:8080/admin/nodes/alpha/load_keys \
  -H "Authorization: Bearer $RIPPLE_ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model": "BGE-M3-embedding", "pp_tps": 10668.0, "tg_tps": 51.2}'

# read back: the rates, the shares they produce, the weights
curl -sS http://127.0.0.1:8080/admin/load_keys -H "Authorization: Bearer $RIPPLE_ADMIN_KEY"

# forget them: the weight is the share again
curl -sS -X DELETE "http://127.0.0.1:8080/admin/nodes/alpha/load_keys?model=BGE-M3-embedding" \
  -H "Authorization: Bearer $RIPPLE_ADMIN_KEY"
```

The body accepts `pp_curve` beside the scalar rates, and a `source` mark
(`operator` / `estimated` / `calibration`). A curve belongs to a model:
`pp_curve` without `model` is refused with
`load_keys.<name>.pp_curve: a size curve belongs to a model — send 'model'`.
`tools/prefill_bench.py --push URL` posts each host's measured curve as
`{"model": ..., "pp_curve": {...}, "source": "calibration"}`.

The answer carries the two shares the write produced (`target_share`,
`target_share_pp`, `target_share_tg`), `pp_curve`, `source` (`operator` when no
mark was sent), `node_row`, `persisted` and `calibrated`, so a caller can verify
the effect instead of trusting it. `"persist": false` skips the file write — for
a caller that recomputes every minute and writes occasionally.

**The overlay file** — `~/.ripple/runtime.yaml`, the same file the page writes.
A hand edit is enough; the block is read at start-up:

```yaml
load_keys:
  alpha:
    pp_tps: 79152.0          # the node, every model
    tg_tps: 50.9
    models:
      BGE-M3-embedding:
        pp_tps: 10668.0      # this model on this node
        tg_tps: 51.2
        pp_curve:            # cold prefill size curve, prompt tokens -> tok/s
          2000: 3041.9
          8000: 3688.6
          24000: 4053.8
          64000: 4110.5
  beta:
    pp_tps: 35220.0
    tg_tps: 41.2
```

A rate that is not a positive number is refused with a warning and ignored; a
name the fleet does not declare is a warning too (a typo must not add a
machine). `save_overlay` writes the block back with every page action, so a
weight change at the dashboard cannot drop it.

### Who wrote a rate: `source`

A rate has three authors — the operator, the estimator over the ledger, and the
prefill tour (`calibration`, #291) — and neither derived author may overwrite
the operator's. `LOAD_KEY_SOURCES = ("operator", "estimated", "calibration")`.
The file says which one:

```yaml
load_keys:
  alpha:
    models:
      BGE-M3-embedding:
        pp_tps: 10668.0
        tg_tps: 51.2
        source:                 # absent = operator
          pp_tps: estimated
          pp_curve: calibration
```

`estimated` means "computed from `host_stats`, replaceable by the next run";
`calibration` means a cold calibration measurement (the prefill tour's 16 000-token
prompt, or a size curve pushed by `tools/prefill_bench.py`), replaceable only by
the next calibration, never by the estimator; anything else — including **no
mark at all** — means the operator wrote it, and the estimator leaves it alone
(it skips both `operator` and `calibration`). The mark is per field, so a
hand-set prefill rate and a
derived decode rate can sit side by side; `pp_curve` carries its own mark
(`source.pp_curve`). An admin POST accepts a `source` field and removes the mark
for the fields it writes when none is sent; the tour writes
`source="calibration"`, the estimator writes it with `auto=true` (both through
`set_load_keys(..., auto=…, source=…)`). A file written before the mark existed
therefore reads exactly as before: every rate in it is the operator's.

## What `/healthz` says

| Field | Meaning |
|---|---|
| `hosts[].pp_tps`, `hosts[].tg_tps` | the node's rates, `null` when unmeasured |
| `hosts[].target_share` | the weight quotient (the slot key, unchanged) |
| `hosts[].target_share_pp`, `target_share_tg` | the node-level shares, `null` when no node has a rate |
| `threads.target_share_pp`, `target_share_tg` | the same per node, always numbers (the weight when unmeasured) |
| `threads.load_keys.pp`, `.tg` | `{calibrated, rates}` — whether a node-level rate exists at all |
| `threads.load_keys.models` | `{model: {pp: {host: rate}, tg: {host: rate}, pp_curve: {host: {size: rate}}}}` — the per-model entries |
| `threads.load_keys.source` | `{model: {pp: {host: operator\|estimated\|calibration}, pp_curve: {host: operator\|estimated\|calibration}}}` — who wrote it, `*` for the node-level rate |
| `threads.load_keys.estimates` | `{model: {host: {pp: {rate, minutes, source, measured?}, tg: {rate, minutes, source, measured?}}}}` — the estimator's last answer, the sample it rests on, and the raw value when the ×2 step clamp limited it |
| `threads.load_keys.estimator` | `{enabled, interval_seconds, window_seconds, quantile, min_minutes, last_run_at, last_write_at, written, skipped, limited}` |
| `threads.warm_pp` | `{model: {host: {ttft_s, minutes, cached, prompt}}}` — the median warm prefill latency (time to first token), per (model, node); a pair with no warm minute is absent, not zero (#288) |
| `models[].currency` | `pp` for an embedding or a reranker, `tg` for chat |
| `models[].hosts[].target_share` | that (model, node) target, `null` when the model has no rate anywhere |
| `calibration.utility`, `calibration.utility_minutes` | the unpriced utility (embedding/reranker) pairs and the cold minutes the estimator needs before it can price them (#300) |

The dashboard's distribution block keys its target on decode only
(`distCurrency(m) === 'tg'`): a chat model reads `models[].hosts[].target_share`
and the `threads.target_share_tg` table (falling back to `threads.target_share`),
labelled `decode share`. An embedding or reranker block falls back to the node
weight (`threads.target_share`, labelled `node weight`) — there is no prefill
target in the distribution block, even though `models[].hosts[].target_share`
for a utility model carries its `pp` share.

## The estimator: the rates derive themselves

Nobody has to press a button. `ripple/estimator.py` reads the ledger on a timer
and writes both rates through `set_load_keys(..., auto=True)`; the next
placement already uses them. The schedule is `placement.estimator`:

```yaml
placement:
  estimator:
    enabled: true
    interval_seconds: 300      # how often it looks (the ledger's tick is seconds)
    window_seconds: 86400      # the rolling span, the minute map's own 24 h
    min_minutes: 5             # fewer usable minutes than this → no value
    quantile: 0.9              # of the per-minute rates, not of the sum
    write_seconds: 3600        # the overlay is rewritten at most hourly…
    write_share: 0.10          # …or when a rate moved by more than 10 %
```

The formula, per **(node, model)** and over the window:

```
pp_tps = quantile(max(prompt_tokens / prefill_seconds,
                      prompt_tokens / MINUTE_SECONDS), q)   over the cold minutes
tg_tps = quantile(completion_tokens / generation_seconds, q)
```

For a pure-prefill minute (embedding / rerank, no `completion_tokens`) the
wall-clock rate cannot exceed the throughput bound `tokens / MINUTE_SECONDS`
(60 s), so the larger of the two is taken (`ripple/estimator.py:160-173`). A
step clamp then caps a single run's move at a factor of 2 either way
(`STEP_LIMIT = 2.0`): the applied rate is at most doubled or halved against the
current one, the raw value is reported as `measured`, and `estimator.limited`
counts how often that happened.

Five decisions make the number honest, and each of them is a way to get a
plausible-looking rate that is wrong:

**A quantile, not a sum.** `prefill_seconds` contains the node's queue: while
the node is busy, a request waits before it is prefilled and that waiting is
charged to the prefill. A sum over the window therefore prices the *busy* node
down — exactly the node that does more work — and the error feeds back, because
a node that looks slow gets less traffic and looks slower still. The
least-stalled minutes are the ones that show the capability, so the rate is p90
of the per-minute rates. Measured over a day of real traffic: sum 2.25 : 1,
p90 2.14 : 1 between the two nodes. Not the same number, and the quantile is the
one that survives a busy node.

**Only a cold prompt measures the machine.** oMLX reports `prompt_tokens` in
full but `prompt_eval_duration` only for the part it actually evaluated, so a
minute with prefix-cache hits divides a whole prompt by a fraction of its
prefill time. One real ledger minute on M5 (14.12.2026) read 514 111 prompt
tokens against 1.52 s of prefill — 338 000 tok/s on a node that does 3 900. A
minute therefore only counts when its `cached_tokens` is ~0: within 2 % of the
prompt (`COLD_PP_CACHE_RATIO`) and the prompt at least 256 tokens
(`COLD_PP_MIN_TOKENS`) — the same rule, from the same place
(`ripple/host_stats.py: is_cold_prompt`), that prices the rebind decision
(`proxy.cold_pp_tps`, #98).

What an **absent** `cached_tokens` means depends on where the row comes from, and
the two readings are opposite:

| the row | field absent means | counts as |
|---|---|---|
| a live observation (`proxy.cold_pp_tps`) | the server does not report a cache, so it evaluated the whole prompt | **cold** — its rate *is* the cold rate |
| a chat ledger minute (the estimator) | the row was written before the counter existed, so it says nothing about the prompt | **not a sample** — skipped |
| a pure-prefill ledger minute (embedding / rerank, no `completion_tokens`) | the endpoint reports no cache counters at all, so the field cannot exist | **cold** — as the live path reads it (issue #298) |

The estimator requires a chat row to state the field (`"cached_tokens" in row`,
issue #289). Read as cold, an old minute re-admits exactly what the rule is
there to remove: measured on the live ledger right after #285, M5 showed 117 of
117 minutes cold at a p90 of 260 489 tok/s, and the estimator re-persisted
260 177.958 within five minutes of the restart. A pure-prefill minute (an
embedding or a rerank: `tokens == "prompt_tokens"`, no `completion_tokens`) is
exempt: its endpoint never reports cache counters, so the absent field cannot
mean "older than the counter" and the minute counts as cold (issue #298).

The consequence is worth saying out loud: most traffic on this fleet shares a
long system prompt, so **cold minutes are rare and `no_sample` is the normal
outcome for hours** — and on a ledger written before the counter existed it is
the only outcome until enough **new** cold minutes have accumulated. That is
correct — the pair keeps the value the operator gave it, or no value at all, and
placement falls back to `hosts[].pp_tps` or the weight. A foreign chat backend
that never reports the field gets no ledger-derived `pp` at all; the operator
value and the rebind path still work. The estimator never invents a number to
fill the gap; the report's `minutes` count says how thin the sample is.

**A minimum sample, or no value.** A minute with 12 tokens is one short request
and the fixed cost around it, not a measurement of capacity: minutes below 256
prompt tokens (prefill) or 32 completion tokens (decode) are dropped, and a pair
with fewer than `min_minutes` usable minutes gets no rate at all. That is the
second half of the anti-feedback rule — a node with little work has few usable
minutes, keeps no rate, and therefore keeps the share its weight says
(`Config._split_share`). It is never declared slow for being idle. A pair that
was measured and then goes quiet keeps its last value; deleting it would hand
the node back to the weights for a reason nobody asked for.

**Per (node, model), never mixed.** A prefill rate belongs to the engine and the
batch size, so the ledger counts the work per pair (`HostCounters.models_m`,
`models_h`) and the estimator reads the pair. A model switch therefore has its
own numbers from the first request, and an old model cannot colour a new one's
rate for 24 h. Beside the work fields each pair bucket also carries
`stream_seconds` (Σ n · dt from the probe tick), so the mean concurrency of a
minute is `stream_seconds / sampled_seconds` and the split can be measured by
time, not by thread count (issue #146).

**The operator wins.** A rate the operator set — an admin POST without a
`source` mark, a hand edit of `runtime.yaml`, a line in `config.yaml` — is
`source: operator` and is never touched. Only a rate marked `estimated` is
replaced by the estimator; a rate marked `calibration` is only replaced by the
next prefill tour. `DELETE /admin/nodes/<node>/load_keys` hands a pair back to
the estimator.

The file is written rarely: every run sets the values in memory
(`persist: false`), the overlay is rewritten when an hour has passed or a rate
moved by more than `write_share`. The first run after a start always writes —
a rate that only ever lived in memory is gone at the next restart.

### An embedding has no prefill time of its own

The embedding backend answers plain usage — `{"prompt_tokens": 56,
"total_tokens": 56}` — and no `prompt_eval_duration`. The ledger then has the
tokens and no seconds, which is worse than having nothing: 17.8 M embedding
tokens stood against 0.0 prefill seconds, and the prefill rate derived from that
pair is a division by zero.

An embedding is **pure prefill** — there is no decode to subtract — so the proxy
uses the request's own runtime (dispatch to last byte) as the prefill time when
the backend reported none (`Ripple._prefill_from_clock`). It does that only for
prefill-only work (embedding, rerank) and only when nothing was reported: a real
`prompt_eval_duration` always wins, and a chat turn whose split is missing stays
`requests_without_usage` — unknown is a statement, a guess is not.

### What it produces

Over 24 h of real traffic the ledger reads PP 79 152 / 35 220 (2.25 : 1) and TG
50.9 / 41.2 (1.24 : 1) — lower than the bench because real traffic mixes batch
sizes, which is exactly why the value is recomputed and not frozen.

