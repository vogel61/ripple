# Changelog

All notable changes to this project. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versions follow [Semantic Versioning](https://semver.org/).

## [0.10.1] - 2026-12-28

### Fixed

- **The node stripe keeps its colour when `/healthz` carries no `node_id` (#153).** oMLX's
  cluster route answers 404 with the feature switched off, so `/healthz → hosts[].node_id` is
  `null` and the declaration stands in `node_id_expected` (issue #284). `hostSlot()` fell back to
  the name for that case — and FNV-1a over `alpha` and `beta` lands in slot 6 for both:
  tone 3, pattern `lines`, one stripe for two nodes, while the scope table (from `/config`, which
  carries `node_id`) kept tone 1 and tone 3. `hostSlot()` and the `data-host` attribute now take
  `node_id || node_id_expected || name`, so the fleet card, the distribution bar and the thread
  row agree with the scope stripe again. `docs/dashboard-design.md` § "The host stripe" names
  the fallback order; `tests/test_dashboard.py` pins it.

### Docs

- **The release notes link the page mockup beside the manual (#154).** Every release body
  ends with the manual link; `tools/github_release.py` now appends a second line, *The page as a
  single file — the mockup:* [dashboard-mockup.html](https://github.com/vogel61/ripple/blob/main/docs/dashboard-mockup.html).

## [0.10.0] - 2026-12-28

### Added

- **The period selector governs §2 — now and period columns, the hide-idle toggle (#145).**
  The period bar moves to the head of §2 and drives §2 and 2.1 (2.1 loses its own bar; §1 stays
  outside). Every block keeps one `now` column (tok/s from the newest 5 s bucket) beside columns
  that follow the selected period: the fleet block gains `⌀ tok/s` and its `Anfragen` follows
  the period; the model blocks read `now` and `⌀ tok/s` per (host, model) with the same 30 s
  generation floor as 2.1. `now` is tinted in header and cells, and the word stays in the
  header. Server: `load.hosts[].models` carries `requests`, `prompt_tokens`,
  `completion_tokens` and `generation_seconds` per (host, model) from `models_m` / `models_h`;
  the new persisted `HostCounters.models_cum` (`load.models_since`, zeroed by
  `POST /admin/stats/reset`, seeded from the bucket maps on an old file) answers `seit Reset`.
  The hide-idle toggle (`dist.hide_idle`, `dist.idle_line`, off by default) folds models
  without traffic, the fleet grid folds below 568 px, five new ids in all 16 catalogs, and the
  glossary's `requests` entry follows the period in 15 languages.

- **The feedback round after the period selector (#146).** The bar now sits under the §2
  heading and stays sticky through 2.1. At a container width of 900 px and above the fleet block
  gets wider columns — 96 / 72 / 84 / 96 / 96 / 84 / 104 / 112 px, 744 px in all, 583 px left
  for the bar at 1440 px — so the headers stop wrapping over three lines. The split line under
  the fleet block goes away with its `dist.split*` ids (the server keeps serving
  `threads.split`), the grey `.dc-band` comparison band goes too, and the doubled row
  separators are gone (`.dist-row .now` now reaches the three cells of `.dc-group` through
  `display: contents`). With idle hidden the bars sum to 100 %: the denominator is the sum of
  the shown states, not `sampled − idle` (measured before: 99.62 / 98.93 % over 24 h, 99.46 /
  97.54 % over 7 d). Ziel / Ist / Abweichung carry the neutral `now` band, and the 2.1 hint
  names the period (`sec.load.hint_period`, `paintLoadHint`).

- **A thread's context size in its row (#149).** `_thread_rows()` writes `prompt_tokens`
  per row from `Thread.last_prompt_tokens` — the size of the last prompt, the value the
  migration decision prices the prefill with — on `/healthz` only (`snapshot()` and
  `/stats → threads` keep their shape; a shared label takes the larger value, as `active`
  does). The thread row shows `Kontext 70,3k` (en `ctx 70.3k`) after the turns and before
  idle/working; a 0 reads `—`, not `0`. The tooltip names the source, the estimate (whole
  request, 4 characters per token) and, when the node reported one, `usage.last.prompt_tokens`.
  Four new ids (`threads.ctx`, `threads.ctx_tip`, `threads.ctx_reported`, `tip.th_ctx`) in all
  16 catalogs; the design doc and manual §5.3 name the row.

- **The grey-band legend also in the Models block head (#151).** §3 carried only
  `sec.models.hint` while the Models table is the other place that draws the grey `now` band
  (`geladen`, `running`, `threads`). The hint is now a `<p class="hint">` with the hint span,
  the same `·` separator and the same `sec.dist.now_legend` chip as §2 (`.now-legend.now.both`)
  — one id, one look, one sentence, in `ripple/dashboard.py`. A test pins it, the design doc
  and the manual name it, and the mockup was regenerated in the same run.

- **A favicon for the three pages (#144).** Three concentric rings — the name — in the
  wordmark's sage `#9BBA7D` on the dark plate `#0b0d11`: `ripple/static/favicon.svg` on a
  32-unit grid (plate `rx 7.5`, centre dot `r 2.4`, rings `r 6.8` stroke `2.8` and `r 11.6`
  stroke `2.4`) and `ripple/static/favicon.ico` at 16, 32 and 48 px for Safari before 26 and
  anything that asks for `/favicon.ico` directly. Both `<link rel="icon">` tags sit in the
  heads of `/`, `/keys` and `/glossary`; `GET /favicon.ico` serves the file instead of a JSON
  404; `tools/make_favicon.py` holds the geometry, `tests/test_favicon.py` the acceptance, and
  nothing is fetched from the network (FA-22).

### Changed

- **English in code, tests and docs — the German comments are gone (#150).** The
  repository goes public on GitHub, so the rule is English in code comments, docstrings and
  `docs/*.md`; language-marked files (`install-de.md`, `manual-en.md`) and the i18n catalogs
  are the exceptions. Translated: `docs/dashboard-design.md` (1901 of 2533 lines German),
  `ripple/static/dashboard.js` (1607 of 2371), `dashboard.css` (915 of 1087),
  `tests/test_dashboard.py` (419 of 4182), `tests/dashboard_dom_stub.js`,
  `tools/mockup_fleet.py`, the comments in `ripple/{dashboard,estimator,proxy,registry}.py` and
  the smaller files in the table. Only comment text changed — no code, no behaviour, no line
  added or dropped where a `file:line` reference points at it. `AGENTS.md` and `CONTRIBUTING.md`
  drop the German exception for `dashboard-design.md`; the mockup, the pictures and the PDF
  were rebuilt.

- **The English placeholder ids translated into the 14 catalogs (#152).** The grey-band
  legend `sec.dist.now_legend` first, then the rest of the placeholder ids: `reason.*` (11),
  `tip.*` (11), `params.*` (5), `models.host_builtin`, `models.size_resident_*`,
  `threads.ctx_tip` / `threads.ctx_reported` / `tip.th_ctx`, `fleet.hw_cache`, `fleet.rates`,
  `dist.fleet_no_rate` — 37 ids in all, 29–33 per catalog, 432 lines. Values only: the ids
  exist in every catalog, nothing is inserted or reordered, formatting stays byte-identical
  (`json.dumps(..., ensure_ascii=False, indent=2) + "\n"`), backticked code and `{placeholders}`
  stay verbatim, and ids legitimately the same in a language stay. The placeholder assertions
  in `tests/test_i18n.py` became translation assertions (`!= en`).

### Fixed

- **`prefill_bias` reads the model's prefill rate, not the node's (#143).** The term never
  fired: `_prefill_bias()` read the node-level `host.cfg.pp_tps`, and since the rates live per
  (host, model) no node-level rate is set — `rates` was `[]` and every candidate got 0.0. It
  now takes the `model` from `choose()` and reads the same chain `proxy._pp_price` uses: the
  `pp_curve` interpolated at `prompt_tokens` (`_pp_rate_at`), else
  `cfg.load_key_rate(host.cfg, "pp", model)` — the model scalar, the node rate as fallback. The
  guards stay: never positive, 0.0 below `min_prompt_tokens` (4096), 0.0 with fewer than two
  known rates, cap `max_slots` (3.0), `slot_seconds` 60 s. With the measured rates (M5
  3,626.95 against M3 942.44 tok/s) a 64k prompt costs 68 s of cold prefill on M3 against
  17.6 s on M5 — 0.84 slots that now count. `tests/test_prefill_bias.py` covers the model-level
  rate and keeps the node fallback.

- **The now band fixes — a dark empty §2 cell, no band on unloaded models, Σ tok/s banded, one
  legend line (#147).** `#dist` drew its background in `var(--line)`, so the empty cell
  beside a lone block stood as a large grey field; the grid background is now `var(--surface)`
  and the 1 px hairline is a `box-shadow: 0 0 0 1px var(--line)` on each block. Rows of models
  that are not loaded (`tr.dim`, `tr.off`) carry no band in `#models`; the `Σ tok/s` column of
  2.1 is a now value and is banded (`.load-models th.now, .load-models td.now`). The legend
  sentence `grey background = momentary values` (`sec.dist.now_legend`, all 16 catalogs) sits
  in the §2 block head. `/static` is served with `Cache-Control: no-cache`
  (`_RevalidatingStaticFiles`), so a stale catalog revalidates on its ETag instead of printing
  raw ids after a deploy.

- **A builtin reads the same on every node (#148).** MarkItDown appeared twice and
  differed: `hidden` on alpha (a stored rule) against `unlisted` on beta, dimmed — and
  neither level means anything for an oMLX builtin, which has no policy field in the GUI and is
  routed to by nothing. `hostTip(x, m)` now returns `models.host_builtin` (source
  `/healthz → models[].builtin`) for a builtin on every host instead of `models.host_hidden` /
  `models.host_unlisted`, and the `off` class is not set for a builtin row
  (`x.policy === 'unlisted' && !m.builtin`), so both rows look the same. One new catalog id in
  all 16 catalogs; the design doc and the manual name it.

- **The Tokens cell names the PTK+CTK split (#137).** The model table's `Tokens` column is
  prompt plus completion, and its sum row differs from the two tables above by exactly the CTK
  column — nothing on the page said so. The cell tooltip of every model row and of the sum row
  now begins `PTK <prompt> + CTK <completion> = <total> Mtok` (measured:
  `PTK 4.671,59 + CTK 30,13 = 4.701,72 Mtok`; row: `tokens = prompt_tokens +
  completion_tokens`, `prompt = tokens − completion`; sum row from `load.models_total`), and a
  row whose tokens are not counted keeps `—` and the plain tooltip. The column header carries
  the sub-label `PTK+CTK · Mtok` instead of `Mtok`; its tooltip still names
  `/healthz → load.models[].prompt_tokens + completion_tokens`. No new i18n id — the line is
  assembled from `load.prompt_tokens` and `load.completion_tokens`. Manual §5.1 and the design
  doc say the tooltip carries the two halves.

- **The distribution raster follows the block, not the viewport (#138).** A viewport media
  query chose the raster while `#dist` put two blocks side by side from 941 px on: on an
  unfolded Galaxy Z Fold (1138 px) each block was 528 px, the eight-track raster needs 590 px
  plus the bar, and `THREAD-ANTEIL` fell to a 0-px column 578 px tall. `#dist > .dist-block` is
  now a query container (`container: distblock/inline-size`): under 690 px inner width the
  six-track compact raster takes over (52 / 1fr / 56 / 58 / 58 / 96, both `drate` columns
  hidden, `.drate-line` visible), under 400 px the five-track one without `Anfragen` (44 / 1fr
  / 50 / 50 / 80, `.dreq` on header and value). Every measured width from 390 to 1440 px now
  fits without a 0-px column.

- **The model column keeps its width — static columns step out first (#139).** The model
  table has eight fixed columns (946 px) and one `auto` for the name: at 1138 px the name read
  `DeepSeek-V4..` (111 px), below 1026 px the table scrolled sideways with the column stuck at
  80 px. The column set is now width-dependent: Größe leaves at ≤1257 px (`min-width: 904 px`),
  Kontext at ≤1134 px (`802 px`), PP Preis · warme TTFT at ≤1032 px (`616 px`), REQ at ≤814 px
  (`520 px`); hidden by CSS only through `nth-last-child` / `nth-child(5)` / `td.dpp`, which
  the model cell's `rowspan` cannot shift. `table-layout: auto` keeps a hidden column from
  holding its 122 px as an empty track; the name wraps to two lines (`-webkit-line-clamp: 2`).
  Measured after: 233 px at 1138, 407 at 1024, 247 at 832, 183 at 768.

- **The history reason column holds its longest chip (#140).** `delta_non_positive` is
  124 px wide and the reason cell gave the chip 116 − 2×10 = 96 px, so it ran 17.6 px into the
  prompt cell at every width above 820 px. `.log col.c-reason` is 144 px now (124 + 2×10 px
  padding); the `auto` model column gives the 28 px and still has ≥ 230 px at 1138. The pinned
  column-width dict in `tests/test_dashboard.py` and the design doc's table follow.

- **The history narrow column set applies from 1130 px, not 820 (#141).** Seven of the
  eight log columns are fixed (822 px after the reason column grew), and the narrow widths
  (78 / 104 / 92 / 84 / 62 / 112 / 90 = 622 px) sat in the 820 query — so between 821 and 900
  px the model column got 0–29 px (0 px at 860, 832 and 821, the table scrolling 11–50 px). The
  seven widths, the `letter-spacing: 0` of the headers and the wrap rules moved into
  `@media (max-width: 1130px)`; the 820 block keeps its font, padding and wrap rules. Measured
  after: the model column is 229 px at 900, 150 px at 821, no sideways scroll.

- **The fleet range row wraps on a phone instead of scrolling (#142).** The range row
  (`Zeitraum 15 min · 24 h · 7 Tage · 30 Tage · seit Reset`) is 383 px wide and did not wrap:
  at 412 px it scrolled 5 px, at 390 px 27 px (`seit Reset` cut), at 360 px 57 px. At
  `max-width: 820px` the row and the tool group now wrap (`#load .load-legendrow
  {flex-wrap: wrap}`, `#load .load-tools {flex-wrap: wrap; flex: 0 1 auto; min-width: 0}`):
  measured at 390 px the row is 356/356, two lines, 51 px tall, and the panel no longer
  scrolls. Above 480 px the row stays on one line.


## [0.9.0] - 2026-12-23

### Added

- **A prefill headroom forecast before dispatch (#130).** oMLX's own prefill guard can
  evict an idle model — even a locked one — when a large prompt needs memory, and the reload
  costs minutes (10.12.2026: `predicted=13.97GB` for 213,270 prompt tokens, the 79.7 s reload of
  DeepSeek-V4.1-Flash). RIPPLE now prices the prompt before it chooses a host:
  `placement.prefill_reserve()` charges `PREFILL_BYTES_PER_TOKEN = 70_335` bytes per prompt
  token, `prefill_headroom()` subtracts the resident sizes of the loaded engines from
  `hard_threshold × ceiling`, and `prefill_veto()` refuses a host whose headroom the prompt would
  exceed. `choose()` answers **503 `prefill_headroom`** (after the lock, before the cap),
  `admit()` vetoes a load the same way, and the proxy falls back only to a host that already has
  the model loaded and room for the prompt — never to a cold start. The reason is translated in
  all 16 catalogs; manual §5.4, §4.5 and the new §6.2 describe it, FA-18 names the reserve.

- **`stream_seconds` per (host, model) bucket (#131).** The ledger now records how many
  streams were in flight over time: `stream_seconds` = Σ n·dt (n = prefill + decode streams,
  left-Riemann over the 2 s ticks) in every `models_m` and `models_h` bucket, next to
  `sampled_seconds`, `requests`, `completion_tokens` and `generation_seconds`. `HostStats`
  gains `sample_streams()` and `add_stream_seconds()`, `HostRuntime.stream_counts()` feeds the
  same candidates as the rate series, and the field persists, resets and snapshots like the
  other counters (the snapshot shape is unchanged).

- **`maintenance_seconds` per host row and bucket (#132).** Time a host spends in an
  operator-declared maintenance window is booked as `maintenance_seconds` instead of a state
  and counted in `sampled_seconds`, so the five states plus `maintenance_seconds` add up to
  `sampled_seconds` — and a host that stopped answering is charged nothing after its last
  answer (`HostStats.sample()` drops it from `_observed`). The Ledger glossary names both
  terms — `stream_seconds` and `maintenance_seconds` — in all 16 languages.

- **The split line: what the fleet is actually splitting by (#133).** `/healthz →
  threads.split` reports, for the model with the most bound threads: `target {share, source}`,
  `weight_share`, `actual_share`, 24 h `work` (`generation_seconds` / `completion_tokens`),
  `tg_tps` with its age (`tg_age_s`, 60 s gate) and `warm_ttft_s` — `null` wherever a value is
  missing, `split: null` without bound threads. The dashboard shows the line in the fleet block
  with a tooltip (7 new i18n ids in all 16 catalogs); manual §6.8 explains it. No equal-time
  claim: the line reports, the operator decides.

- **Per-request curve samples `(n_during_decode, rate)` at completion (#134).** A `tg`
  time integral per model — with the prefill-deadline promotion and `TG_POINT_CAP = 512`
  checkpoints, so a past instant can be read back — lets a request read the mean number of
  decode streams over its own decode interval. `record_rate()` takes the first-token mark
  (streaming) or `usage.generation_duration` (non-streaming) and files the sample at the
  rounded level (at least 1). `curve()` and `curve_weights()` read the request samples first;
  the ring's EMA buckets are the fallback for levels no request sample covers; `_flush_curve()`
  submits them incrementally. `_sample_series()` stays as it was for the chart.

### Changed

- **The curve ring is fresh, the store is bounded, the flush is incremental, the isotonic
  repair is a sample-weighted PAV (#132).** `_ring_curve()` no longer filters at read
  time (the 900 s ring is what it says); `CurveStore` keeps at most `SAMPLE_CAP = 720` points
  per level and carries `last_sample_at` next to `measured_at`; `_flush_curve()` sends only new
  5 s buckets (`points_since`); `_curve_rate()` repairs `T(k) = k·rate(k)` with a
  sample-weighted pool-adjacent-violators pass instead of a running maximum — one outlier no
  longer lifts every higher level (47, 67, 47, 53 → 47, 56, 56, 56).

- **`weight: auto` is dropped (#131, NZ-9).** The share of new threads stays the
  operator's `weight` or the measured `tg` target share of the `load_keys`; the split line
  shows the deviation, the operator decides. Recorded as NZ-9 in `docs/requirements.md` §4 and
  quoted in `docs/comparisons/baseline.md` §3.

- **A tested LiteLLM-in-front recipe (#135).** Manual §7.5 carries the copy-paste config
  (timeout 600 and stream_timeout 600, `disable_cooldowns: true`, `num_retries: 0`,
  `background_health_checks: false`, `forward_client_headers_to_llm_api: true`), measured with
  LiteLLM 1.115.0: a chat with `X-Session-Id` answers in 0.12 s, a 503 passes through in
  0.08 s, and LiteLLM's defaults cost 4.2–5.0 s and three RIPPLE requests per client call.
  `docs/comparisons/litellm.md` §9 links to it.

### Fixed

- **A windowed period counts the requests a node never answered (#136).** `HostStats.error()`
  charged only the cumulative counter; a 1 h or 24 h window lost every error that never reached
  a node. It is now charged to the cumulative counter and the two bucket maps at the same
  instant (`requests` stays untouched: the node never saw it), exactly as `reset` does.

### Docs

- **The competitive comparisons were refreshed to 2026-12-21.** All four comparison documents —
  `docs/comparisons/litellm.md`, `landscape.md`, `commercial.md`, `olla-evaluation.md` — plus the
  field overview were re-read against their primary sources: 79 statements that had gone stale in
  the month since the November analysis were corrected, and four contradictions between the
  documents were fixed. Each document keeps its base date and now carries a `Refreshed:` line.
  `docs/comparisons/baseline.md`, the reference column the other three compare against, was
  re-inventoried at 0.9.0: every `file:line` reference re-verified against this tree, the 0.9.0
  capabilities added (prefill headroom, `stream_seconds`, `maintenance_seconds`, the split line,
  the per-request samples, the LiteLLM recipe), NZ-9 quoted.


## [0.8.0] - 2026-12-21

### Added

- **`resident_size` per (host, model), with its source and uncertainty (#126).** oMLX 0.8.x
  can keep parts of a model on SSD (DeepSeek V4.1 Engram tables, Qwen4 PLE tables, hy4
  Engram, MoE expert offload), so `estimated_size` overstates what the node must hold
  resident. RIPPLE now parses `/v1/models/status → resident_estimated_size` and reads
  `GET /admin/api/models` on `_relearn` and every `OFFLOAD_REFRESH_SECONDS = 60.0` (the
  list is ~105 KB on the M5, never on the 10 s tick) for the per-model table bytes and
  settings. `/healthz` carries `resident_size`, `size_source` (`runtime` | `offload` |
  `estimate` | `unknown`) and `size_uncertain` on every `models[].hosts[]` row, and
  `offload_metadata` (`available` | `absent` | `unavailable`) on every `hosts[]` row.
  `estimated_size` and `actual_size` stay untouched; the forecasts price `resident_size`
  (#127).

- **The dashboard, glossary and `ripple doctor` show `resident_size`, its source and its
  uncertainty (#128).** The dashboard's Size cell keeps `estimated / measured` and adds the
  planned resident size when it differs from the full checkpoint estimate (`230.1 GB with
  SSD offload`, `79.5 GB resident`), with a `?` marker and tooltip for `size_uncertain`
  (active offload with no published byte figure: expert offload on a family without a table,
  hy4 Engram; the forecast uses the full estimate). `ripple doctor` gains two per-node
  checks: `offload` warns when `/admin/api/models` is unreadable
  (`offload_state == unavailable`, naming `hosts[].api_key`) and `resident` warns per model
  that reads `size_uncertain`, naming host, model and the full estimate in GB
  (jundot/omlx#6669). The glossary and manual §10 gain a `resident_size` entry; manual §5,
  `docs/requirements.md` FA-18, `docs/routing-state.md` and `docs/dashboard-design.md` §5 now
  name the resident plan as the number the guard computes on and the forecast uses, while
  `estimated_size` remains the full checkpoint.

### Changed

- **Forecasts price a cold load with `resident_size`, not the full checkpoint (#127).**
  `placement.residency_tier`, `HostRuntime._forecast` (and with it `preload_forecast`,
  `loadable`, `routing_level`), `proxy._supervise_load` and the calibration's candidate pick
  and eviction forecast now use `host.resident_size(...)` for the loaded engines and the new
  model. A 443.0 GB checkpoint whose forced Engram plan is 230.1 GB is admitted on a 263.9 GB
  ceiling (`loadable: true`, `cold` instead of `blocked`), and a loaded offloaded model is
  counted at its runtime plan (`resident_estimated_size`) instead of the full estimate. A
  `size_uncertain` model keeps the full estimate; a zero size counts as no size (the
  `unknown` branch), so a guardless node still answers `None`. `estimated_size` stays the
  full checkpoint. Reported by @scottlowry in #123.

- **The utility rate banner and doctor's `utility` line name the way out (#124).** The
  message said what happens — the share falls back to the weight share until the estimator
  has `min_minutes` cold minutes of the model's traffic (`source: estimated`), and no tour
  visits a utility model — but not how to get rid of it. Both now end with the operator's
  call: `POST /admin/nodes/<node>/load_keys` with `model` and `pp_tps` in the body (the
  glossary term is "Load key, prefill price"). Manual §6.3 gained a paragraph on setting an
  operator rate directly — the call, `source: operator` in `runtime.yaml`, `GET
  /admin/load_keys`, and `DELETE /admin/nodes/{name}/load_keys?model=<id>` hands the pair
  back to the estimator; `docs/load-keys.md` carries the curl examples. The
  `banner.utility_rates` sentence is translated in all 16 catalogs.

- **The calibration banner and doctor's `prefill` line name the command that runs the tour
  (#125).** `banner.calibration` said a cold `{tokens}`-token prompt per pair prices the pair
  and offered `Decline {pair}`, but not what starts the measurement. It now reads "No prefill
  price for {pairs} — `ripple calibrate --prefill` sends one cold {tokens}-token prompt per
  pair and prices it; this line stays until it is measured or declined." and `ripple doctor`'s
  `prefill` WARN ends with "start the tour with `ripple calibrate --prefill`"
  (`CALIBRATION_CONSEQUENCE` unchanged, it is the banner tooltip). Manual §6.3, the dashboard
  design note and the 16 catalogs follow.

### Fixed

- **The fleet card shows the oMLX version again (#129).** `OmlxBackend.version()` read
  `GET /api/cluster/node_id`, a route oMLX registers only while
  `server.distributed_inference_enabled` is on, so both nodes answered 404 and
  `hosts[].version` was null. The version now comes from `GET /api/status` (same API key,
  always registered), with `/api/cluster/node_id` kept as the fallback for a node without a
  key or `/api/status`. Measured 2026-12-21: `/api/status` answers `{"version":"0.8.7",…}`.

## [0.7.0] - 2026-12-16

### Added

- **A utility model without a prefill rate is named, not silently priced by the weights.** An
  embedding or a reranker is priced in `pp` — its target share is `pp_tps_i / Σ pp_tps` — and the
  prefill tour skips every utility model by design (a rebind moves a thread and it has none), so
  the only author that can produce the rate is the estimator, after
  `placement.estimator.min_minutes` cold minutes of that model's traffic. Until then the share
  falls back to the weight, and nothing said so. `ripple doctor` now has a `utility` line after
  `prefill`: `WARN` naming the `<host>:<model>` pairs without a price, with the consequence (the
  weight share until the estimator has N cold minutes, `source: estimated`; no tour visits a
  utility model), `OK` when every utility model on two enabled hosts carries a price, `SKIP` when
  no service answers to type the models (the same refusal to guess as `prefill`). One predicate,
  `prefill_tour.unpriced_utility_pairs`, feeds the doctor line and `/healthz → calibration.utility`
  (with `utility_minutes`), and the page shows an informational banner (new id
  `banner.utility_rates`, English placeholder in the 14 untranslated catalogs) beside the chat
  calibration banner — no button, nothing is sent (#111).

- **The manual names the prefill tour, the estimator and the load keys.** §6.3 gained a
  subsection on how a prefill rate comes about — `ripple calibrate --prefill` (one cold
  16 000-token prompt per chat pair, `source: calibration`, run by `init`, `--no-tour` skips it,
  utility models skipped by design), the estimator (pure-prefill minutes, p90, `min_minutes`,
  every 300 s, `source: estimated`, skips named) and the share rule (`pp` for embedding/rerank,
  `tg` for chat, `rate_i / Σ rate`, the weight as the fallback); §4.2 says where the scalar comes
  from and points to `docs/load-keys.md`. The install guide's "The prefill tour" says that an
  embedding or a reranker is not visited and is priced by the estimator from its own traffic
  (issue #299).

- **The rebind price reads the prompt's own size from a measured prefill curve.** A move was priced
  `prompt_tokens / pp_tps` with one scalar rate, but prefill rate grows with prompt size: measured
  on 2026-12-14, a 135 621-token move was priced with a 1 038-token probe rate of 2 038 tok/s
  (66.6 s on the M5) while the same move measured 34.3 s cold. Each (host, model) can now carry a
  measured **size curve** — 2k / 8k / 24k / 64k cold prompts from `tools/prefill_bench.py`, stored
  in the runtime overlay as `load_keys.<host>.models.<model>.pp_curve` with its source mark
  (`calibration` / `estimated` / `operator`). The price is interpolated linearly at the thread's
  own `prompt_tokens`: clamped to the smallest rate below the smallest measured size, held constant
  above the largest (so cost stays linear in tokens), a dip repaired by a running maximum of the
  rate. The scalar `pp_tps`, configured `default_pp_tps`, ledger `cold_pp_tps` and the 8k probe stay
  as the fallback chain for a pair without a curve, and the decision / `rebind` log line names the
  source it used (`pp_source=curve`, `pp=curve`). The admin API accepts and reports `pp_curve`
  (`POST/GET/DELETE /admin/nodes/{name}/load_keys`, `/healthz`), `tools/prefill_bench.py --push
  URL` posts a measured curve, and the dashboard's pp tooltip names the curve when one exists
  (#103).

- **The admission cap comes from the node, not from a hand-written number.** `max_inflight: 8` in
  `config.yaml` was right by accident: oMLX runs that limit itself and publishes it on
  `GET /admin/api/global-settings` (`scheduler.max_concurrent_requests`, with
  `embedding_batch_size` beside it, same Bearer key as `/v1/models`). Raised to 16, the written 8
  threw half the machine away; lowered to 4, it overbooked the node and earned `503`s RIPPLE could
  not classify, because it never knew the limit it was crossing. The number now belongs to the
  **node**: `HostRuntime.max_inflight` resolves the operator's `max_inflight` (an explicit statement
  about this machine, so it wins — 6 stays 6 against a node that says 16), else the node's
  `scheduler.max_concurrent_requests`, else RIPPLE's default 8 for a node that says nothing (an
  older oMLX without the route, a foreign backend, a timeout). The probe is one GET on the
  **existing** tick — no second cycle, a two-second read budget, its own try block — so a change on
  the node applies on the next probe instead of after a restart, and every failure is a missing
  field, never a verdict: the last known number stands, so a transient timeout cannot re-open a node
  that admits 4 to 8. `max_inflight` gained a "not set" state (`None`, what an absent or `null` key
  means now) that is resolved in exactly one place and is therefore never read as `0` (a node that
  takes nothing) or as unlimited; `ripple init` no longer writes the key at all. `/healthz` carries
  the cap in effect plus `max_inflight_source` (`config` / `node` / `default`), because two nodes
  showing 8 are not the same statement, and a `scheduler` block beside the hardware with
  `embedding_batch_size` — the batch width the node's embedding engine takes in one pass, which a
  client (the ingest, at 16 texts) has to stay under instead of guessing. `max_inflight_utility`
  stays a budget of its own and follows whatever cap is in effect; `spill_threshold` and the thread
  affinity are untouched — a threshold above the node's cap is reported once, never rewritten
  (issue omlx-limits).

- **The node card says what machine it is: chip, GPU cores, memory and the load rate.** Both Macs
  answer `MacStudio-von-the operator.local` (alpha was cloned from beta), so "which node is this?"
  was answered only by RIPPLE's own name, and nothing on the card said whether it is the M5 or the
  M3. oMLX knows: `GET /admin/api/device-info` carries `chip_name`, `chip_variant`, `memory_gb`,
  `gpu_cores` and `owner_hash`, and `GET /v1/models/status` carries
  `load_seconds_per_gb_estimate` — the slope its own measurements produced. One line under the
  card's head now shows chip and variant, GPU cores, memory and that slope as a rate (`1 ÷ seconds
  per GB`, one decimal: 0.203 s/GB is 4.9 GB/s on the M5, 0.548 s/GB is 1.8 GB/s on the M3), with
  the first eight characters of the `node_id` in front of it — the name does not identify a node,
  the id does. Both are **new probes** and ride on the existing path (`_relearn()`: start-up and
  the transition into a healthy verdict) plus a ten-minute interval, never on the 10 s tick, with a
  two-second read budget; every failure is a **missing field**, not a verdict — an older oMLX
  without the admin route, a 401 and a timeout each leave `—` on the card and the host as healthy
  as it was. A missing value is never a `0`: `0 GB RAM` would be a measurement nobody made, and
  `0 GB/s` would read as an infinitely slow node. `/healthz → hosts[].hardware` carries the same
  figures per node, `owner_hash` included — it is not shown, but a changed hash under an unchanged
  name is the only trace a hardware swap leaves. The card keeps its grid: the machine is one line
  of text beside the existing cells, not a sixth one (issue hw-card).
- **The two load keys now derive themselves from the fleet's own counters.** `pp_tps` and `tg_tps`
  were measurements the operator had to take by hand — and a measurement taken once is wrong as soon
  as a node joins, a model switches, or the batch sizes of the day move. `ripple/estimator.py` reads
  `host_stats` on a timer (`placement.estimator`, 5 min) and writes both rates through
  `set_load_keys(..., auto=True)`; the next placement already uses them, no restart and no button.
  Four things make the number honest, and each is a way to get a plausible-looking rate that is
  wrong. **(1) A quantile, not a sum:** `prefill_seconds` contains the node's queue, so summing over
  a day prices the *busy* node down — the node that does more work — and the error feeds back, since
  a node that looks slow gets less traffic and looks slower still. The rate is p90 of the per-minute
  rates, the least-stalled minutes (measured over a day of real traffic: sum 2.25 : 1, p90 2.14 : 1
  between the two nodes). **(2) No value without a sample:** minutes under 256 prompt tokens or 32
  completion tokens are dropped, and a pair with fewer than `min_minutes` (5) usable minutes keeps
  the share its weight says (`Config._split_share`) instead of a number invented from three minutes
  — the second half of the anti-feedback rule. **(3) Per (node, model):** the ledger grew a fourth
  dimension (`HostCounters.models_m` / `models_h`, charged from the *same* delta as the node row), so
  a model switch has its own rate from the first request and an old model cannot colour a new one's
  for 24 h; a file written before the section existed still loads, no warning, no version bump.
  **(4) The operator wins:** a rate set by hand — admin POST without `auto`, a line in `config.yaml`,
  a hand edit of the overlay — is `source: operator` and is never overwritten; the estimator marks
  its own values `estimated` in `runtime.yaml` (`load_keys.<host>.models.<model>.source`), so a
  restart does not turn its own number into the operator's and freeze it. The overlay is rewritten
  at most hourly or when a rate moved by more than 10 % (`persist: false` in between), and
  `/healthz → threads.load_keys` now carries `source`, `estimates` (rate, minutes, source per model,
  node and currency) and `estimator` (enabled, interval, window, `last_run_at`, `last_write_at`), so
  a silent estimator is visible instead of looking like a rate that did not move.

- **An embedding is pure prefill, so its runtime is its prefill time.** The embedding backend answers
  plain usage — `{"prompt_tokens": 56, "total_tokens": 56}` — and no `prompt_eval_duration`, so the
  ledger held the tokens and no seconds: 17.8 M embedding tokens against 0.0 prefill seconds, and
  the prefill rate derived from that pair is a division by zero. The proxy knows both ends of the
  request, so it uses the wall clock from dispatch to last byte as the prefill time when the backend
  reported none (`Ripple._prefill_from_clock`), and 0 s of generation. Only for prefill-only work
  (embedding, rerank) and only when nothing was reported: a real `prompt_eval_duration` always wins,
  and a chat turn whose split is missing stays `requests_without_usage` — unknown is a statement, a
  guess is not.

- **A measurement window: serve only the listed client keys, and end by itself.** A load benchmark of
  the embedding path could not tell its own requests from another operator's — the measurement
  contained work nobody asked for, and the other operator got a slow answer for a reason he could not
  see. Node maintenance is the wrong tool (it takes the node out of the pool and blocks our own load
  generator with it), so the window is the opposite: `POST /admin/quiet {"minutes": 30, "keys":
  ["bench"], "reason": "embedding benchmark"}` answers with the effective end time, and while it is
  open a request whose client key is not listed is refused at once with `503`,
  `x-ripple-reason: quiet_window` and `Retry-After` in remaining seconds. `DELETE /admin/quiet` ends
  it early. The return path is the whole feature, because the failure mode is the maintenance
  incident of 06.12.2026 — state that outlives the process which set it: the window is an **end
  timestamp** in `~/.ripple/quiet.yaml` (`placement.quiet_file`), the check is `now < until` on the
  request, an unreadable or expired file means "no window" and never "window forever", and nothing
  has to run in a `finally` for it to expire. A window longer than `placement.quiet_max_minutes`
  (240 by default), an empty key list and a name the key store does not know are refused at
  creation, and so is a window on an instance with `auth.enabled: false` (there would be no key to
  serve). Admin endpoints, `/healthz`, the dashboard, `/v1/models` and loopback traffic are never
  affected, so the window cannot lock the operator out of his own instance. `/healthz → quiet`
  carries `open`, `until`, `seconds_left`, `minutes_left`, `keys`, `reason`, `since`, `by` and
  `refused`, and `ripple doctor` reports an open window with its remaining time (#96).

### Changed

- **The prefill probe measures at 8 000 tokens, not at 1 000 — and it sizes its own prompt from a
  measured ratio.** A move is priced `prompt_tokens / pp_tps` with prompts around 135 000 tokens, and
  the probe measured 1 038: on the same M5 in the same hour that was 2 038 tok/s against 4 404 at
  8 052 (`tools/prefill_bench.py`), so every move was priced about twice too high, in the direction
  that refuses work. `PP_PROBE_TOKENS = 8000` (the size the bench reports, ~1.8 s of prefill on an M5
  and ~7.3 s on an M3, well inside `PROBE_TIMEOUT_SECONDS = 60`), with 5 000 as the floor below which
  the fixed cost of the request still shows in the rate. The word count that produces it is no longer
  a belief: the docstring's "roughly 1.3 tokens each" was false by a factor of two on these tokenizers
  (409 words → 1 038 tokens, i.e. 2.54), so `PP_PROBE_TOKENS_PER_WORD` is only the first guess and
  `_record_pp_probe` keeps `prompt_tokens / words` from the probe it just filed — the next prompt is
  sized by that measurement. The `pp_probe` line still names the size it measured (`prompt_tokens=`,
  now with `words=` beside it), so a probe that comes back too small stays visible in the log instead
  of silently pricing a 135k move. Cooldown and cadence untouched; the size curve of issue #103 is a
  later wave.

- **The node identity no longer depends on the cluster feature: `owner_hash` is the machine.** The
  cluster feature was switched off on both nodes on 2026-12-14 (it burned ~26 % of a core idle), and
  `GET /api/cluster/node_id` — the route `OmlxBackend.identity()` read — went to 404 on both. Every
  host then reported no identity, `capabilities.identity` was empty and the page said "the address
  counts as identity (RB-9 violated)" — for two machines that were born as clones, with one mDNS name
  and overlapping address aliases. The identity is now the `owner_hash` from
  `GET /admin/api/device-info` (same Bearer key as `/v1/models`; `hardware()` already parsed that
  answer), an oMLX-computed fingerprint of IOPlatformUUID, chip, GPU cores and memory: no version, no
  install id, stable across restarts and updates, measured distinct on both nodes
  (`f63b5ad7…` M5, `231f4588…` M3). The two concepts stay apart, because collapsing them would break
  every host that declares a `node_id:`: `identity()` still answers the cluster id and still feeds
  `node_id_seen`, the `identity_mismatch` check and the coordinator choice, while the new
  `HostRuntime.identity_seen` (`/healthz → hosts[].identity_seen`) carries the machine and is what
  RB-9 and the FA-21 calibration key are built on. A declared `node_id:` that can no longer be
  verified (the route is gone) no longer takes the host out of the fleet — a *wrong* id still does —
  because the declaration is a claim and the machine identity is the evidence. Three guards keep a
  changed hash from silently orphaning a measured curve: every calibration entry now stores the
  configured `host` beside its samples, a known host's entries are carried to the new key (merged,
  never overwritten) and the event is logged; two hosts reporting one hash is a fleet warning, not
  silence; and an unreadable `device-info` (a 401 after a key rotation) is "unknown", not "a
  different machine" — nothing is moved and nothing is deleted, and the curve is still found by the
  host association. `version()` is untouched and stays unknown, because the cluster route was its
  only source (#98).

### Fixed

- **README: what success looks like after `ripple doctor` and `ripple init`, and the way in for an
  agent.** The Installation section listed the commands and stopped: a fresh installer had to open
  `docs/install.md` §4 to learn that `doctor` ends with `Result: OK — warnings only, nothing is
  broken.` (exit 0, a WARN line is something to know, not a failure), that `init` runs the prefill
  tour by default (one cold 16 000-token prompt per chat model on two or more nodes, `pp_tps` with
  `source: calibration`, `--no-tour` skips it) and that the proxy answers on the configured port
  afterwards. The README now says all three, and names `AGENTS.md` for agents (issue #307).

- **`ripple init` no longer dies on Python 3.9 at the prefill-tour step.** `ripple/prefill_tour.py`'s
  module-level type aliases (`Send`, `Record`) used `X | None` (PEP 604, 3.10+) and were evaluated at
  import; on 3.9 `init` wrote config and keys and then crashed with `TypeError: unsupported operand
  type(s) for |: 'types.GenericAlias' and 'NoneType'`, before the configuration check and the test
  request. The aliases are `Optional[...]` now, the `install_tour` import sits inside the tour step's
  `try` (an import failure is the step's WARN, not a crash), and `tests/test_py39.py` scans every
  module for `|` in import-time expressions — not only route annotations (#113).

- **`ripple init --home-dir` now writes `placement.quiet_file` and `placement.curve_file` under that
  home** — it wrote every other store there, these two stayed at `~/.ripple/quiet.yaml` and
  `~/.ripple/curve.json`. A fresh install under `--home-dir` read the production instance's quiet
  window and wrote its decode sweep into the production's curve file, where the next save of the
  production instance dropped it again (#114).

- **`ripple calibrate --curve` no longer treats a `markitdown` converter as a chat candidate.** The
  sweep's filter (`not is_utility_type(...)`) let a converter through: 4
  `calibration_curve_level_skipped … reason=no sample` WARNs per node and a misleading `models` list.
  The filter is the tour's `has_prefill` classifier (`llm`/`vlm`, an empty type still counts as chat)
  (#115).

- **`ripple calibrate --load` finishes on a node whose largest model fills it.** The job loaded the
  largest candidate first and kept it loaded while it tried the next; on a 512 GB node the 453 GB
  model left no room, both remaining candidates were refused and the job failed with `only 1 load(s)
  could be measured; a curve needs two`. Each measured model is now unloaded before the next load —
  every load starts from the same residency (#116).

- **Docs: the allow-list default is every offered model since #193** — `docs/install.md` §3.1 (sample
  transcript and the "Name, weight, models" paragraph), `docs/install-de.md` and `docs/manual-en.md`
  still described the chat-capable default (`empty = the chat-capable ones`, `all = every model`).
  They now show the current prompt (`empty = every model the node offers`, `all` = leave the list
  open) and the current allow-list sentence; the admin-key footnote names `secrets.yaml`
  (issue #305).

- **`ripple doctor`'s completion probe no longer picks `models[0]` and so asks for a cold load
  nobody wanted.** `/v1/models` is sorted and lists everything a healthy node offers and the policy
  permits, cold loads included; its first entry on this fleet was a runtime-approved
  `…1017-Uncensored-oQ4e-mtp` that is not loaded and cannot be (`needs memory that is held by a
  locked model`), so the probe's single chat completion ended in a 503 and doctor reported `FAILED`
  for a model it was never asked to use. The probe now chooses from `/healthz → models[]`: a chat
  model some node holds now (`routable`) first — no load at all —, else a **locked** chat model (its
  load is wanted anyway), else the first chat model `/v1/models` names; utility models (embedding,
  reranker) are never candidates, and a fleet with no chat model, or one where every chat model is
  `blocked`, gets a sentence instead of an unrelated 503 (#112).

- **The estimator can price an embedding: a pure-prefill minute without `cached_tokens` counts as cold.**
  Embedding and rerank endpoints report no cache counters, so their minute rows never carry
  `cached_tokens`; the #289 rule skipped every one of them and `minute_rates(..., cold_only=True)`
  could never produce a `pp` rate for a utility model — after the laser ingest the estimator wrote
  nothing for `Qwen3-Embedding-4B-4bit-DWQ` (`skipped {"no_sample": 6, ...}`) and the target share
  stayed on the weights (M5 3.0 : M3 2.0 = 60:40) instead of the measured ratio. A minute that is
  pure prefill (`tokens == "prompt_tokens"`, no `completion_tokens`) now reads an absent
  `cached_tokens` as cold — the field cannot exist on that endpoint, the same reading
  `is_cold_prompt` gives a live observation — while chat minutes without the field keep the #289
  rule and are still skipped. From the 15:00 ingest ledger this prices M5 ~6 900 and M3 ~1 380
  tok/s, and `target_share(host, "pp", model)` follows the rate ratio instead of the weights
  (#101).

- **`ripple doctor`'s name column overflowed and its §4 sample was stale.** `calibration` (11
  characters) was wider than `_NAME_WIDTH = 10`, so its line started its description one column
  late; the check is now `prefill` (7 characters), which also says what it is about (the prefill
  price, not the load/decode calibration file). `policy-seed` (11) is `policy` for the same reason.
  The sample output in `install.md` §4 and its German mirror now carries the real 18-check output
  of a single-node install — including `quiet`, `prefill`, `seed` and `policy` — and the check
  table lists every row (#110).

- **`ripple doctor` asked an embedding for a prefill price.** The `calibration` line (#292) treated
  every pair named in `config.yaml` as a chat model, because `_DeclaredHost.model_type()` answered
  `""` — "the file names models, it does not type them" — and `utility.is_utility_type("")` is
  `False` by design. Measured on production 2026-12-14, the WARN named
  `beta:Qwen3-Embedding-4B-4bit-DWQ`, `alpha:Qwen3-Embedding-4B-4bit-DWQ` and both
  `Qwen3-Reranker-4B-mxfp8` pairs: a rebind moves a *thread*, and those engines have none. The type
  now comes from the one place that has it — the port line's own `/healthz` payload, whose
  `models[].hosts[].type` is read once and passed to the check — and is judged by the classifier the
  dispatcher and the dashboard banner already use, so doctor and the banner cannot disagree about
  what a pair is. With no service answering there is no type to read, so the line is a `SKIP` that
  says why ("the configuration does not type models, and no service is running to ask") instead of a
  WARN naming pairs it cannot judge; doctor still needs no service to run. The non-resident pairs
  stay in the list — a pair without a price is still a pair without a price — and the line now names
  which of them need a load first, the reason the banner leaves them out (#109).

- **A ledger minute written before `cached_tokens` existed was read as a cold minute, so the filter
  from #285 passed everything it was built to remove.** `host_stats.is_cold_prompt` answers "cold"
  for an absent `cached_tokens`, and for the caller it was written for that is right:
  `proxy.cold_pp_tps` reads a live observation, and a server that reports no cache evaluates the
  whole prompt, so its rate *is* the cold rate. A **ledger** minute without the field is a different
  statement — it predates the counter — and the estimator read it as cold too. Measured on the live
  ledger right after #285 (`f95b76b`): M5 showed 117 usable minutes, cold=117, warm=0, p90 260 489
  tok/s; M3 35 minutes, cold=35, p90 85 881. The estimator re-persisted 260 177.958 within five
  minutes of the restart. `minute_rates(cold_only=True)` now requires the row to state the field
  (`"cached_tokens" in row`) and skips it otherwise; `is_cold_prompt`, `COLD_PP_CACHE_RATIO`,
  `COLD_PP_MIN_TOKENS` and `proxy._cold_pp` are untouched, because the live path still needs
  "absent = cold". The intended outcome is the one the docstring already promised: the `pp` estimate
  answers `no_sample` on the current ledger until enough **new** cold minutes exist, the pair keeps
  the operator value or none, and placement falls back to `hosts[].pp_tps` or the weight. A foreign
  backend that never reports the field gets no ledger-derived `pp`; the operator value and the
  rebind path still work (#100).

- **The load key priced cache hits as capacity, so `pp_tps` came out at 265 804 tok/s.** The
  estimator takes a p90 of the per-minute `prompt_tokens / prefill_seconds`, and oMLX reports the
  prompt in full but `prompt_eval_duration` only for the part it actually evaluated: a chat minute
  with prefix-cache hits divided a whole prompt by a fraction of its prefill. One real ledger minute
  on M5 (514 111 prompt tokens, 1.52 s) read 338 000 tok/s against the 3 900 the machine does, and
  `source: estimated` persisted 265 804.83 (M5) and 16 490.116 (M3) against 3 900 / 2 097 measured.
  A minute now only counts when its `cached_tokens` is ~0 — the rule RIPPLE already prices a cold
  prefill with (`proxy.cold_pp_tps`, #98) — and it is **one definition**: `COLD_PP_CACHE_RATIO`
  (0.02), `COLD_PP_MIN_TOKENS` (256) and `is_cold_prompt()` moved from `proxy.py` into
  `ripple/host_stats.py`, which both sides reach (`proxy` imports `estimator`, so the estimator
  cannot import `proxy`). The ledger carries `cached_tokens` per host, per model and per minute —
  read from `usage.prompt_tokens_details.cached_tokens` and the top-level shape — and a
  `host_stats.json` written before the field existed loads as 0 with no warning and no version bump.
  The throughput bound for prefill-only minutes stays: that one is about the queue, not the cache.
  The consequence is written down where the number is made: cold minutes are rare on this fleet, so
  `no_sample` is the normal outcome for hours and the pair keeps the operator's value or none — never
  a value invented to fill the gap (#99).

- **Embeddings and reranks were invisible to the placement rule, so a bulk ingest pinned itself to one
  node.** `_deficit()` counted a node's load as `max(weighted_slots + ephemeral, inflight)` — and
  `inflight` counts chat. A utility request increments `inflight_utility` instead, which the rule never
  read, so for every embedding both nodes looked idle, the deficit scores came out equal, and the
  tie-break `-c.host.cfg.weight` sent the whole run to the heavier machine until its budget was spent.
  Measured on a real ingest: 573 of 573 requests on alpha, beta idle for 535 s at weight 2 of 5;
  the only mechanism that ever moved utility traffic was `max_inflight_utility`. The two counters are
  disjoint (a utility request is deliberately not ephemeral), so the load term is their sum — the node's
  real concurrency — with the `+1.0` cap on the claim unchanged. A chat turn is now also placed away
  from a node that is embedding, and vice versa: the GPU is shared, which is what the docstring always
  said (#102).

- **The documentation matches the code again — a full audit against every change since 0.6.1
  (issues #310–#313).** `docs/manual-en.md` and `docs/glossary.json` (mirrored into §10, four new
  terms: load key/prefill price, measurement window, hardware line, owner hash) now carry the
  measurement window and `ripple quiet`, the node-supplied `max_inflight` cap and `scheduler`, the
  machine line with its cache, `owner_hash` as the machine identity, the calibration offer with its
  decline endpoints and banner, the utility rate line and banner, the model row's PP column with
  warm TTFT, the shared `inflight + inflight_utility` load term, the estimator's ×2 step clamp, the
  probe sizing and the curve's dip repair — plus corrected target-share, 503 and banner sentences
  and two wrong § references. `docs/load-keys.md` gained `pp_curve`, the third `source`
  (`calibration`) and the missing estimator fields; `docs/measurements.md`, `docs/routing-state.md`,
  `docs/concurrency.md`, `docs/requirements.md`, `docs/utility-models-plan.md` and
  `docs/dashboard-design.md` no longer describe the old price chain, the `node_id` identity, the
  removed migration banner or five tabs; `docs/loading-state-contract.md` carries an erratum.
  `docs/install.md`, `docs/install-de.md`, README, AGENTS.md and CONTRIBUTING.md name `ripple quiet`
  and `ripple calibrate`, the `utility` doctor line (19 checks, not 18), `--no-tour`, the 8 000-token
  probe, `secrets.yaml#admin` and the `--url` derivation. The 22 new sentence ids added since 0.6.1
  are translated in all 14 catalogs, `tip.node_id` / the `max_inflight` help texts are corrected for
  `owner_hash` and the node-sourced cap, and the calibration/utility banner variants have CSS.

- **A rerank's tokens are priced now — oMLX reports them in `total_tokens` only.** `/v1/rerank`
  answers `usage: {"total_tokens": 164}`: no `prompt_tokens`, no durations. `work_delta()` read
  `prompt_tokens`, so every rerank landed as `requests_without_usage` (the live ledger: 105
  requests, 0 tokens, 0 seconds) and the estimator could never price a reranker — the utility
  share stayed on the weight for ever. `_prefill_from_clock` now fills `prompt_tokens` from
  `total_tokens` for prefill-only work (embedding, rerank) when the backend named none, and takes
  the prefill seconds from the request's own wall clock as it already did for an embedding; a
  chat turn with the same usage shape stays `requests_without_usage` (#117).

- **The Σ tok/s cell is the cluster's parallel throughput again, not the sum of per-thread
  rates.** `capacityOf()` summed `models[].hosts[].tg_tps` — the per-request decode EMA, which
  falls as streams run in parallel, so 58.1 stood where the two node cards read 83.4 and 61.6
  (n = 3 and 2). The cell now sums the same number the distribution prints as `tok/s now`
  (`hosts[].series[].total`, n × per_thread, current bucket): a host without a sample is left
  out, n = 0 contributes 0.0, no host with a number is `—`. `tg_tps` stays where it is (the model
  cell's `tok/s`, the distribution's ÷ n) — the rate one thread gets on a node, good for
  calibration, not a capacity marker. Manual, glossary (16 files), `dashboard-design.md` and the
  tooltip follow (#118).

## [0.6.1] - 2026-12-13

### Changed

- **The model table's rate column said what one stream averaged, not what the fleet can do.** The
  `⌀ tok/s` cell was `completion_tokens / generation_seconds` — the average speed of one stream
  across all nodes and all concurrency — and read 47.3 for DeepSeek while the two model cards beside
  it measured 76.3 and 26.3: a true statement about a stream, and the wrong answer to the operator's
  question, which is how much of this model he can have. The column is `Σ tok/s` now: the sum of the
  per-node measured decode rates (`tg_tps`) over the hosts that offer the model, 102.6 for that row.
  A host without a measured rate is unknown, not 0, and does not enter the sum; a model that no host
  has measured reads `—`, and the total row reads `—` as well, because capacity is a property of one
  model and two models share the same machines. The delivered rate did not vanish — it sits in the
  cell's tooltip beside the capacity, with the sample it was taken from (#91).

- **The fleet card's two rate columns were two hardcoded em dashes and a sentence.** `tok/s` and
  `je Anfrage ÷ n` carried the sentence "No rate for the fleet — the fleet card carries each node's
  throughput", which was right about the model's currency (a row holds several models, so there is
  no rate *of the model*) and wrong about the row: the ledger counts per host, and both numbers
  exist. They now carry `completion_tokens / sampled_seconds` and `completion_tokens /
  generation_seconds` per host from the ledger — what the node delivered per wall-clock second and
  the rate of one stream while it generates, whose quotient is the time-averaged number of
  generating streams. The sentence for the remaining case names why a node has no rate, and below
  820 px each row keeps its `gesamt … tok/s · je Anfrage …` line instead of the two columns
  (#92).

- **`Ziel` / `Ist` / `Abweichung` read as one arithmetic that did not add up.** All eight heads of
  the distribution block were equally bold, so the three comparison columns and the five context
  columns around them looked like a single statement. The three now sit under a bracket band over
  exactly those columns, and the context columns `tok/s`, `je Anfrage` and `Anfragen` step back
  (`font-weight: 500`, dimmed): the row is one comparison, and the numbers beside it are the reasons
  for it (#93).

### Fixed

- **The column heads of the distribution model cards ran into the neighbouring column.** Measured at
  1440 px, `Rzeczywisty (sloty) %` needed 88 px in a 58 px column, `Solicitudes` 81 in 56 and
  `Csomópont host` 80 in 52 — fourteen of the fifteen non-English catalogs, and English itself by
  9 px. The heads wrap now and a long word may break inside (`overflow-wrap:anywhere`,
  `hyphens:auto`, and the document carries `lang`, so the browser hyphenates the right language);
  a second line costs the block 15 px once, a wider column would cost the bar. Measured after: 0
  overflowing cells in all sixteen languages (#94).

- **Ten `load.*` ids carried the English sentence in fourteen catalogs.** `cross_book`,
  `cross_ledger_shorter`, `cross_no_range`, `cross_same_span`, `data_since`, `fleet_503`, `fleet_507`,
  `rate_sample`, `reset_confirm` and `reset_confirm_empty` were English in `cs, el, es, fr, hr, hu,
  it, pl, pt, ru, sk, sl, tr, zh`; German already had them. They are translated now. Formulas and
  units (`{state} — {t} · {pct} %`, `⌀ tok/s`) stay untranslated by rule (#95).

## [0.6.0] - 2026-12-13

### Added

- **The statistics reset asks first and names the loss** (#88). One mis-click on `löschen`
  deleted months of ledger: the button sits next to the period selector and fired on the first click.
  It now opens a confirmation that reads the numbers it is about — *Reset the ledger? This deletes 413
  requests, 1.47 Mtok prompt and 0.06 Mtok completion tokens recorded over 2 h since 16.11. 11:46 —
  together with every bucket behind 15m · 24h · 7d · 30d* — and cancelling does nothing at all: no
  request, no spinner, no re-read. On an empty ledger the sentence says that instead of asking about
  nothing.

- **One period for the whole load block** (#80). The block answered for two spans at once: the
  two counters above the tables came from the ledger (hours, since a reset), the model table from a
  900-second series. Measured on a running instance: 9,087 requests / 1.18 G tokens against 7
  requests / 214 k tokens, a factor of 5,500. The ledger now carries a per-model row and minute/hour
  buckets, and a selector — `15m · 24h · 7d · 30d · seit Reset` — applies to the node, key, model and
  fleet tables together. `reset` clears the cumulative row *and* the buckets, and persists
  immediately. `/healthz` gains `load.period`, `load.data_since` and `load.models[]`; an unknown
  token is a `400`, not a silent fallback.

- **The fleet counters are the fourth block of §2.1** (#83). Requests, errors, 503 and 507
  refusals, thread hits, threads new, evicted and rebound — the same period as the three tables above,
  from a bucketed fleet row. The §1 strip that carried five of them, and its two "since start"
  sentences, are gone; uptime stays in the footer, where a process lifetime belongs.

- **`⌀ tok/s` is a decode rate over the period** (#82). The model table's last column is now
  Σ `completion_tokens` / Σ `generation_seconds`: how fast the model computes while it computes.
  Idle time does not dilute it, contention from other models on the same node does — that is the
  honest reading of a shared machine. Below 30 s of generation the cell and the total say `—`; the
  total is the quotient of the sums, not the sum of the rates (mock fleet: 25.6 against an unweighted
  33.5). The `~` and `≥` marks and the bucket-age caption went with the old semantics.

- **One declared reason vocabulary** (#84). `ripple/reasons.py` holds 33 tokens in three groups
  — routing, migration, refusal — each with the sentence that defines it, plus the ten tokens that
  only ever appear in `optimizer_skip` log lines. Every token has a catalog entry in all 16 languages
  and a row in the manual's table, and a test compares code, catalog and table in both directions, so
  a new reason cannot arrive as a bare token.

### Changed

- **The fleet card counts its own two rate columns** (issue #278). `tok/s` and `÷ n` stood as a
  hardcoded em dash with the sentence "the fleet card carries each node's throughput" — right about
  the model's currency (a row holds several models, so there is no rate *of the model*) and wrong
  about the row: the ledger counts per **host**, and both numbers exist. `tok/s` is
  `completion_tokens / sampled_seconds` (what the node delivered per wall-clock second, all models
  together), `÷ n` is `completion_tokens / generation_seconds` (the rate of one stream while it
  generates) — their quotient is the time-averaged number of generating streams, which is the `n` the
  model block divides by, so both blocks speak one vocabulary. Live on 13.12. (window 10,592 s):
  alpha 26.7 · 51.1, beta 12.6 · 42.0. A node without counted usage keeps `—` and says why.
- **The fleet band says which of its numbers are inside another** (#89). `503` and `507` are
  counted inside `errors` — every `status >= 400` goes into the same total — and the three cells sat
  side by side as if they added up. They are labelled `of which 503` / `of which 507`, the errors
  tooltip says both are part of it, and the manual has the entry it was missing: the causes of a 503
  (no node offering the model, `no_slot` from a node, a locked model, one switched off or hidden, a
  fleet momentarily full) and the single cause of a 507. The mock carried ten refusals under three
  errors; a test now pins `errors ≥ 503 + 507` on the payload.
- **The `503` tooltip no longer counts to two** (#89). It said "503 sums two refusals" while the
  dispatcher had five ways to answer 503. It names them in four readable groups now and says that the
  number alone does not tell which.

- **The cross-check asks for the period's own range** (#86, #87). The row reads each node's
  own SQLite and always asked for `today`, whatever period the block showed — while the node knows
  only `today · 7d · 30d`. It now asks for `7d` or `30d` when the period has an equivalent, and has
  three states instead of two numbers: comparable, `no_node_range` (the node has no such span) and
  `ledger_shorter` (the span matches but the ledger does not cover it — the case that made a
  four-hour ledger sit inside a seven-day window and invite 6 against 20,463). None of the three
  looks like a failed read.
- **The reason column's table is complete and counted** (#84). The manual claimed twenty-six
  tokens and listed 27; the second-most-common token in the live buffer — `delta_non_positive`, 56 of
  200 rows — was in neither. Now 33 rows, and the sentences that admitted bare tokens are gone
  because they became false.
- **§2 labels its instantaneous rate `now`** (#82), so the same three letters no longer mean
  two different things on one page.
- **The footer loses FA-22** (#81) — a requirement id belongs in the traceability file, not
  under the operator's nose — and a node's `role · site` no longer prints a dangling separator when
  it has no site.

### Fixed

- **A model that is not approved now reads as not approved** (#90). Its row was dimmed one
  step below an ordinary "not loaded" row, which on screen was barely visible; the bold node name
  carries its own colour rule and stayed white in the middle of a dark row; and the `löschen` button
  in a thread block sat 4.0 px below the text beside it, because the meta fields were stretched to the
  button's height and carried their text at the top while the button centred its label. Measured
  `--fg-3` 5.26:1 against `--fg-4` 3.71:1 on the background, and a text top of 359.7 px against
  355.7 px. The name follows its row now, and the button shares the line.

- **14 glossaries named a block that no longer exists** (#85). The five entries that said "KPI
  strip" in `cs, el, es, fr, hr, hu, it, pl, pt, ru, sk, sl, tr, zh` now say fleet block — and the
  footer for uptime — in each language's own words.

### Removed

- The §1 KPI strip and its catalog ids (#83), `load.bucket_age` and its 16 catalog entries
  (#82), the hardcoded English cross-check clause (#86), and `tests/test_i18n.py`'s
  second copy of the reason list (#84).

## [0.5.0] - 2026-12-12

### Added

- **Seven levels, from numbers the fleet already reports** (#72). The page
  said *routable* and meant five different things by it. A model's row now carries one
  level, derived on every read from four facts — how many nodes hold the weights, how
  many may carry them, whether RIPPLE holds a lock, and whether any of those nodes
  could load it now: `resilient` and `redundant` (two or more copies, locked or not),
  `pinned` and `single` (one), `cold` (none, but a node could load it) and `blocked`
  (none, and no node could — the level that was missing, because a row used to promise
  a cold start that could not happen), and `null` where no node offers the model at
  all — seven states, six of them a word. `/healthz` gains `models[].resident`,
  `models[].eligible` and `models[].level` plus `hosts[].permitted` and
  `hosts[].loadable`; the level is never stored, so it cannot drift from the numbers
  it is made of. `resilient` and `pinned` are promises about **RIPPLE's own unloads**
  and about nothing else — measured 2026-12-10, oMLX' prefill guard took a copy RIPPLE
  had locked.

- **A gate before the move, not after the eviction** (#73). RIPPLE would move a
  thread to a node whose memory was already at its admission target, evict a model to
  make room, and pay a reload when the eviction turned out not to be enough — measured:
  `M5 at 100% of its admission target: 497.6 GB of 497.3 GB`, and the thread paid a
  79.7 s reload. A move now carries `no_headroom` and does not start; the percentage is
  against the admission target, because that is the number the refusal is about.

- **A load RIPPLE did not start is visible** (#74 and #249). Two doors lead to
  the same memory: RIPPLE's own preload, and anything else that asks oMLX for a model —
  the prefill guard, or an operator with the node's admin API. The second was invisible,
  so RIPPLE reported a foreign load as its own `loading_external` and then explained the
  eviction it caused as an idle timeout. `/healthz` now carries `hosts[].load` (model,
  source, whether it is foreign, size, started_at, eta) and the page shows a banner
  above the cards until the load ends.

- **`model_gone`: the copy a request was routed to can disappear** (#76). When
  the node no longer holds the model the request was dispatched to, the answer is a 503
  with that reason token instead of a cold start that cannot happen.

- **One forecast, two projections** (#77). `preload_forecast` and `loadable` now
  share one arithmetic; a profile row whose engine is already warm adds no bytes, and
  "the guard is off" is `null`, never `yes`.

- **One state per (node, model), four values — and one control** (#78). Two
  mechanisms said the same thing and were ANDed: the allow-list (`hosts.<n>.models`, edit
  and restart) and the model policy (`disabled`/`hidden`, a click). Both set
  `permitted=false`, the page needed two sentences to say which one had spoken, and an
  earlier attempt to make both editable at runtime left two controls per row — measured on the
  rendered page: eleven "take off the list" buttons and one "allow", with the button
  missing exactly on the rows whose policy was `disabled`, so the operator had to put a
  model back in service before taking it off the list. There is now **one state**:
  `in_service`, `disabled`, `hidden`, `unlisted`, with `permitted` derived from it in one
  place (`HostRuntime.model_policy_state`) as rule → seed → `unlisted`. The seed is
  `config.yaml → hosts.<n>.models`: the deployment record, versioned, unchanged. The store
  is the operator's override and wins per pair; `/healthz` reports `hosts[].policy` and
  `policy_source` (`store` | `seed`). **The guard is default-deny, not a second list**: a
  model that newly appears on a node is named by no seed and has no rule, so it is
  `unlisted` — the 453.6 GB eviction of 2026-12-10 without a second data structure. An
  existing `allow:` section is migrated once at startup into explicit rules, so the
  operator's clicks survive; `ripple doctor` warns for a node with no seed (it approves
  everything it offers) and when the store and the seed disagree.

### Changed

- **The Models tab paints the ladder** (step 2 of #243). One glyph before the model
  name: a hub with three arrows (`load-balancer`) for two or more copies, a single dot
  for one, and `route-off` for none — solid and red for `blocked`, dashed and amber for
  `cold`, because those two are the difference between a wait and a refusal. The level
  word and `resident n/m` live in the tooltip: the cell is 100 px wide, and a boxed badge
  was shrunk to an icon for exactly this reason. Rows sort by level, then loaded,
  then id. Colour answers "can I use it right now" — green for loaded, amber for a load
  that would come first, red for none — and the shape answers "how many copies": the hub
  for two or more, `route` for one, a struck route for none. A green route is the ordinary
  case, servable at once and not redundant. The dot that stood for one copy from #243 to
  2026-12-12 is gone — it was a second family for a state the route already says, and it
  left `route-off` negating a sign that no longer existed.

- **The Models tab has one control per row again** (#78). The policy select offers
  the four target states — *in Betrieb*, *deaktiviert*, *ausgeblendet*, *nicht zugelassen* —
  and writes all of them through the route that already existed; the second button, the
  five `/admin/nodes/{n}/allow` routes and the two-door sentences are gone. The node cell
  tells one sentence per state, and a row that is `unlisted` is painted a step quieter
  (`--fg-3`), never amber: amber in this page means "a load could still happen", which is
  the one thing such a row cannot do.

- **The node cell says what the node is doing**, in five sentences instead of one:
  `serving here`, `resident here`, `listed but not loaded`, `not loadable: …` with the
  reason, and one refusal sentence per state (`unlisted`, `disabled`, `hidden`) — the last
  two used to be one sentence that blamed the node for RIPPLE's own list.

### Fixed

- The Distribution's `Ist` column named no denominator while the column beside it counted
  requests, so 116 : 6 requests next to "50 %" read as a contradiction (#79). The header
  now carries the currency — `Ist (Slots)` / `Ist (Anfragen)` / `Ist (Token)`, following the
  block's key. The number is unchanged; only its denominator is named.
- The node column of the Models tab was 108 px and the policy select inside it 90, so the
  fourth state was cut off in thirteen of sixteen languages — Hungarian needs 138 px for
  "nincs engedélyezve", the German "nicht zugelassen" 122 (#78's own state, invisible in
  most catalogs). The column is 156 px now, paid for by "loaded" (108 → 80; its header
  needs 56 px, its cell at most 28) and by the model column's `auto` remainder. A phone
  never showed it: below 700 px the table becomes cards and the select gets the row.

- `cold` and `blocked` were the same pixels: both the solid struck route, both red, so
  the new seventh level was invisible without hovering (issue #253).
- The redundancy glyph was `route` while `docs/routing-state.md` had named
  `load-balancer` from the start; both are Tabler outlines with two endpoints and no test
  read the sentence and the code together (issue #254).
- The manual still described the pre-#243 cell and never named the levels, so a reader
  of the PDF saw four shapes and could not look them up (issue #255).

## [0.4.0] - 2026-12-08

### Added

- **The glossary is translated, not just its heading** (#62). `/glossary`
  printed the English definitions under every language's heading: the selector
  and the Glossar button changed the chrome, the 44 entries stayed English, and
  the page never said so. Each language now has its own file beside the source,
  `docs/glossary.<lang>.json`, keyed by the English term and complete or
  absent — 44 entries in fifteen languages (de, fr, es, it, pt, tr, cs, el, hr,
  hu, pl, ru, sk, sl, zh), English as the sixteenth. The page resolves every
  `see` reference through the target entry's translated term, and a missing
  language or entry is named with its count instead of quietly serving English.
  The English file stays the source, so manual §10 and its PDF are unchanged.

- **Section 2.1 is titled after its three tables, and the third one says which
  model carries the load** (#63). The heading was the name of its first
  table, so the per-API-key table an earlier release added had no title of its own and
  the question *which model carries the load* had no table at all. The section
  is `Loads (hosts, API, models)` in all sixteen catalogs, every table has its
  own caption above it, and the new one reads `Model · RQ · Token · tok/s`: one
  row per model summed over the nodes, the requests of the window, the
  `total_tokens` the nodes reported, and a rate from one 5 s bucket cut on
  absolute time — `~` for a held rate, `≥` for a total that misses a model
  which ran without one, `—` for no rate, and no row for a model nobody called.
  It carries one token column and no bar: the prompt/completion split is known
  per node only, and idle, loading, prefill and decode are states of a node
  over time, so a per-model bar would be a guess. The three tables stand in one
  row under the bar now: stacked in the narrow right column beside it, they made
  the block 849 px tall with 590 px of nothing under a 135 px chart, and the
  three are three cuts of the same load, not a sequence.

### Changed

- **The fleet card reports the node's throughput, not one of its models**
  (#64). The card showed the rate of one unnamed model as the node's,
  and beside it a per-request rate that has no node-level meaning. It now
  carries one number, `series_node.total` — the sum over every model the node
  ran in that bucket — with the age of the measurement and one word that says
  what the number is; `n` moved into the tooltip, because a third concurrency
  figure next to `inflight` and the slots was the confusion, not the cure. The
  chart draws one line from the same series, a bucket in which the node worked
  but no rate exists is a gap, and the overlay says `no rate in the window` for
  it instead of `no samples yet`. The distribution took the two rates the card
  gave up: `tok/s` and `tok/s per request` on every host row, both from one
  bucket, `~` for a held total and `—` where none was measured. Eight columns
  fit above 820 px; below it the two rate columns are hidden and both numbers
  get a line of their own under the row — a tooltip is no answer on a phone,
  and on the one measured there all 24 rate cells were unreachable.

- **The distribution's actual share is the model's, and the fleet is a block of
  its own** (#65). The block is titled with a model, but the share it
  printed was the fleet's — every bound thread on a node, whatever model it
  holds — so a model split 2:0 read 50:50 as soon as the fleet happened to be
  even. `/healthz → threads.model_share` carries the split per model and node
  now, in raw slots: the block prints `N of M slots` two lines above, and a
  decayed share beside a raw count contradicted it — a conversation silent for
  five minutes read `1 of 40 slots` and an actual share of `0.0 %` in the same
  row. The decay stays the balancer's way of deciding where new work goes; the
  page reports where the slots are. The actual share is now a statement about
  the model, the target one about the node, `host.weight / total_weight`, which
  never had anything to do with slots. Above the model blocks the fleet stands
  as its own block with one row per node — name, share track, target, actual,
  delta — where a sentence with two percentages and no node names used to be;
  the operator's objection was that with five nodes nobody could tell which
  value belonged to which machine, and that a target cannot be a slot count,
  which is exactly what the old line looked like. It rises above the models by
  surface and type — one step lighter, its name set as a heading — and not by
  colour: violet means "node taken out of the pool" here, so a violet frame
  would have claimed the fleet was in maintenance.

- **The glossary's definitions were corrected against the page they describe**
  (issues #226, #227, #228, #235). A reconciliation of the fleet page's 52
  tooltips against the glossary found contradictions in both directions, and
  the entries were fixed where the entry was the wrong one. `RQ` is RIPPLE's
  own count of answered calls, not the node's; the load window, eviction and
  the two request counters have entries of their own; `Sweep` is defined, the
  distribution has two request columns rather than one, and `Rebind` counts
  both moves. `per thread` became `per request` — a thread is not a request,
  and the label was the forbidden use of the word — and a held rate no longer
  sits under `current`.

### Fixed

- **A full node hands its oldest idle slot to a request for another model
  instead of answering `503 no_slot`** (#67). A slot belongs to the
  host, not to a model: `slots_on_host()` counts every bound thread on the
  node, whatever model it holds. The eviction candidate was filtered by the
  requested model, so a node whose slots were all held by idle conversations
  refused a model whose own slots were free, for the whole TTL — measured at
  20/20 slots on both nodes with `inflight 0`. The candidate is now the oldest
  thread that is not running, of any model; `max_inflight` stays the limit on
  work, `max_threads` the limit on remembered conversations, and a remembered
  one yields. A running request is still never a candidate, and an interactive
  request still takes a finished batch thread's slot before another
  conversation's.

- **The sentences that explain the fleet match the numbers beside them again**
  (issues #229, #230, #231). The curve levels were described as the fixed list
  `1 … 4` with the rate assumed flat above it; they are the levels a node
  actually measured, and above the highest one the *total* is held, not the
  rate. The three slot figures read as disjoint buckets although `silent` is a
  subset of `idle`, so the third is now "of those N silent". The memory
  estimate was called a value from the model configuration; it is the node's
  own `engine_pool.current_model_memory` from its `/health` answer. The KPI
  strip counts requests when they arrive — a retry is not counted twice, and a
  `503` that reached no node still counts — while the card footer counts
  attempts and `RQ` counts the ledger's answered calls; `503` names both
  refusals it sums, a node answering `no_slot` and RIPPLE refusing for the
  fleet; `Uptime` has an entry next to `Window, since`, which is the
  distinction it needed. The per-key tooltip names five node states, not four.

- **A restart reaches the browser: the shell is served `no-store`** (#69). The shell carries the version stamp of `dashboard.js` in its own
  markup, so a cached copy pinned the page to a script that no longer existed
  on disk: the server served the new code and the browser kept drawing the old
  page, which reads as "the fix did not arrive". `/` and `/glossary` now answer
  `Cache-Control: no-store` — `no-cache` would not do, because the
  back-forward cache restores a page without any request at all. The two
  assets keep their caching; their URL carries the mtime.

- **A curve with gaps collapses into runs, not into a list of every level**
  (#70). Only a fully contiguous list became a range, so `1, 2, 3, 5`
  was printed level by level although `1 … 4` was a range. Every run of three
  or more is a range now, a run of one or two stays numbers — `3–4` is no
  shorter than `3, 4` and reads as a value range, a mistake fixed once before and
  already.

- **The rate formula no longer swallows its source** (#71). The tooltip
  read `total ÷ 1  Source: …`, and the operator asked what a "Source" was: the
  formula ends in a number, so the citation could not follow it on the same
  line. It gets its own line now; every other tooltip ends in a sentence and
  keeps its two spaces.

## [0.3.2] - 2026-12-06

### Fixed

- **A move could not be priced at the stream count the fleet was actually running,
  and a node that never received traffic could never be a destination** (issue
  #218). Two deadlocks met. The curve was read as an exact-level table, so a move
  priced at `n` streams needed a measured point at exactly `n` — but `n` follows the
  live thread count while a sweep measures a fixed range (`1 … 4`), so the readiness
  check could only be satisfied on an idle fleet; the dashboard then printed
  `Thread migration cannot fire` and advised `ripple calibrate --curve`, which could
  never satisfy it. Underneath, the price of a move is
  `prompt_tokens / pp_tps(destination)`, and a node that never receives traffic never
  gets a cold prompt — 6 889 log lines `no pp_tps on beta` on the operator's
  fleet.

  The curve is a total function now. Aggregate throughput `T(k) = k · rate(k)` is
  made non-decreasing by a running maximum (the M3's own 47, 67, 47, 53 tok/s
  aggregate for `k = 1 … 4` repairs to 47, 67, 67, 67), interpolated linearly between
  measured levels, held constant above the highest one — `rate(k) = T(k_max)/k` —
  and clamped below the lowest, and every lookup says whether it was measured,
  interpolated, saturated or clamped. A move is priced at the effective concurrency,
  `max(inflight, ceil(weighted_slots), 1)`: seven bound conversations of which two
  are streaming price at `n = 2`, so an idle thread on an idle host is worth almost
  nothing to move and stays. The prefill rate ends in a measurement — the configured
  value, then the node's own last cold prompt from the ledger, then one background
  probe (512 prompt tokens, `max_tokens: 1`, about 2 s of GPU, once per host and
  model per `placement.migrate.probe_cooldown_seconds`, default 900 s, resident
  models only); while the probe is in flight the reason is `measuring` and the next
  turn has the number. The gate is gone with it: `migration.ready`, `missing`, the
  banner and the instruction to calibrate are deleted, `curve.json` survives as an
  optional cold-start seed and as history, and `ripple doctor` reports how many
  levels are known per node and warns only when the file is damaged, never because a
  level is missing.

- **A decode sweep could not fill the curve on a fleet that keeps its models
  resident** (#59, #60, #61). Three separate guards refused the same
  run, each for its own reason, and each was measured on the live fleet before it
  was changed.

  The lock guard refused a node that had a locked model loaded — although a
  *decode* sweep loads nothing and unloads nothing, and the lock exists to keep a
  model from being evicted. `force=1` could not help: that flag is about a prefix
  cache. The guard now applies to load calibrations only, and a locked model is a
  valid sweep candidate, because it is the model that carries the traffic and
  therefore the one whose curve matters (#213).

  The candidate list was built from `plan.models` — what a *load* calibration
  would fetch, which by design prefers models that are not loaded — and then
  intersected with what is resident. On a fleet that pins its models that
  intersection is empty: the run stopped with "none of the models the plan would
  use are resident" while four models were loaded (#214). The list now comes from
  residency itself, filtered to the models the fleet serves and without the
  utility types.

  The stream reader counted only `delta["content"]`, and a reasoning model decodes
  into `delta["reasoning_content"]`. Measured on the live fleet: 128 completion
  tokens of which 128 were reasoning and 0 content, so every level reported "no
  sample", the curve stayed empty, and `migration.ready` could never become
  `ready` — the dashboard kept the "Thread migration cannot fire" banner while the
  nodes were decoding at full speed (#215).

## [0.3.1] - 2026-12-06

### Fixed

- **A client that disconnected left its generation running, and a body without
  `max_tokens` got the model's whole context window** (#58). Measured on
  05.12.2026: a non-streaming request whose client was long gone kept a node
  decoding for 76 minutes (207 060 of 262 144 tokens) while RIPPLE's own socket
  for it was already `CLOSED` — RIPPLE awaited the upstream and never looked at
  the client, so oMLX had no reason to stop. A control run sent directly to
  oMLX and killed after 3 s is gone from `activity` within 3 s, so the node was
  never the problem. The send is now raced against a watcher on the client
  connection and cancelled when the client goes away, for streaming and
  non-streaming alike (`status=499 note=client_gone`); the slot and the phase
  are released once, as before. A `max_tokens` above the model's context length
  is answered `400` instead of being forwarded, and `placement.max_tokens_default`
  substitutes a ceiling into a body that names none — shipped as `0` (off),
  because half of all logged requests never name one and cutting their answers
  is the worse trade; the runaway the key would bound is ended by the watcher.

- **A non-streaming request sat in `pp` for its whole life, and its stale rate
  became a curve point** (#57). A request that never reports a first token
  stayed "prefilling" until it ended, so a 68-minute generation blinked the model
  cell yellow for an hour. `tg_tps` is an EMA fed once per request, at its
  completion, so the fleet card showed the *previous* request's speed (25 tok/s
  while oMLX decoded at 73) and the tachograph filed that EMA as a live sample —
  three clean buckets made it a level, and since #210 it was persisted with
  `source=live` and became the price of a move. A request now leaves `pp` once
  its own prefill estimate (`prompt_tokens / pp_tps`, 30 s when no rate is
  measured) has passed, the ring files a rate only if it was measured in the last
  60 s, and a request with `max_tokens >= 8192` writes a `request_start` line
  with `agent=` at dispatch, so it is visible while it runs.

- **The update hint names a release published after the start, and it names it
  for a pre-release too** (#56). Two defects met: the check ran once per
  start and never again, and `parse_version` dropped the pre-release suffix, so
  `0.3.0rc1` and `v0.3.0` compared equal — an operator on the candidate never saw
  the release. The check now asks again every `update.interval_hours` (24 h by
  default, floor 36 s), and a pre-release orders below its final
  (`dev < alpha < beta < pre < rc < final`, `rc2 > rc1`) instead of being read as
  the same number.

## [0.3.0] - 2026-12-02

0.3.0 is 0.3.0rc1 after a day on someone else's fleet. An operator ran the
release candidate against the incident the memory-pressure mark was built for,
and the mark did what this file says it does: at `0.72` on a host holding
74.98 % of its ceiling, an embedding request that had co-located on that host
went to the roomier node instead; with the mark unset it stayed, three times out
of three. Three things he saw on the way are in this release — one defect, two
sentences the manual was missing.

### Fixed

- **A stop ends within 15 s, whatever is still streaming** (issue #206). uvicorn
  was started without `timeout_graceful_shutdown`, so SIGTERM stopped accepting
  and then waited for the open connections — and a streaming completion never
  closes by itself. On macOS `ripple shutdown` hid that behind its own 15 s
  SIGKILL; under systemd nothing enforced it, and `systemctl restart` hung for
  about fifteen minutes on live streams and jammed the unit's job queue. Both
  paths now share one constant, `STOP_GRACE_SECONDS`: the server ends within it
  on its own, and a stream still producing at the deadline is cut, not drained —
  the trade the restart dialog has always warned about. `install.md` says so
  where the stop commands are, for the operator who has no launchd.

### Changed

- **The manual says what the soak run taught** (GitHub #55). Two additions.
  `used_bytes` is the engine's own pool counter, and the engine gives an
  unloaded model's pages back late: a host can read as crowded while its model
  list is already empty, and the pressure mark keeps steering new loads away for
  as long as the estimate says the bytes are there — the conservative side it
  exists for, not a defect. And the cold-prefill rate a migration is priced with
  is measured by the running process and held in memory only, so a restart
  empties the ledger and a node without its own `hosts[].pp_tps` is no
  destination until traffic rebuilds the rate; the
  `migrate no_curve … (no pp_tps on <node>)` line after a restart is that, not a
  fault.

## [0.3.0rc1] - 2026-11-30

A release candidate, published for testing. By the version table in
`docs/release-process.md` this is a minor — the configuration surface grows a key
(`hosts[].memory_pressure`) and `/config` grows a field (`nullable`) — but the
key's effect on placement has been measured against a matrix of fleet shapes, not
against a live fleet under pressure. Run it, turn the knob, and 0.3.0 follows once
the mark has been seen to do what the manual says. Nothing changes for an
installation that does not set the key: the pressure mark is off by default, and
the parameter table shows the row without an effect.

### Added

- **A host can stop attracting cold loads at a share of its ceiling** (#203).
  `hosts[].memory_pressure` (and `defaults.memory_pressure`) is a preference, not
  a limit: from that share of the memory ceiling the host stops being chosen for
  *new* cold loads, so a load that still fits goes to the roomier node, while a
  warm thread stays where it is and the 95 % admission guard is untouched. Off by
  default; the value must lie in `(0, 1]` and not above `hard_threshold`, refused
  at load and by the endpoint with the loader's own sentence. It is a second sort
  key *inside* a tier, never a veto — a host that is the only one offering a model
  still serves it.
- **The parameter table sets it** (#204). This is the first editable path whose
  value may be `null`, so the page had to learn to say *off*: the cell reads `off`,
  the field opens empty, and clearing a field that carries a number writes `null`
  — the switch works in both directions. `/config` carries the subset of
  `editable` that may be null (`nullable`), derived from the same allow-list; an
  explicit off is written to the runtime overlay and stays distinguishable from
  *no override*, so the row's reset control returns the file's value. Label and
  help sentence ship in all sixteen catalogs.

### Changed

- **`proxy.request_log` does what its name says** (#140). The switch was parsed
  and read by nothing; it now gates the one-line-per-request access log at every
  call site, while the counters in `/stats` keep counting. The help sentence
  claimed the opposite and was corrected with it.
- **The balance hysteresis is no longer a page value** (#140).
  `placement.balance_abs_threshold` and `placement.balance_rel_threshold` remain in
  the file and still feed `placement.imbalance()`, but no placement is gated on
  that measure yet, so the page offers no field for them: a knob that changes
  nothing is a promise the product cannot keep. The two rows stay, read-only.
- **`discovery.unhealthy_after` left the example and the manual** (#140).
  `placement.flap_guard_failures` is what decides when a host leaves the pool; a
  value other than 3 raises a start-up warning, and the key is still parsed so
  older files keep loading.

### Fixed

- **An unknown top-level key is refused, not dropped** (#200). The loader
  enumerates the root keys it reads from its own body and answers with the key and
  the sorted allowed set — the same hole #194 closed one level down, where a host
  key the parser did not understand was silently discarded. A profile that names a
  section RIPPLE does not read now stops at load instead of running with a
  different configuration than the file describes.
- **The page and the manual name the overlay that exists** (#205).
  `~/.ripple/runtime.yaml`, not the legacy `fleet.yaml` that has not been written
  since #78: three strings in sixteen catalogs, five places in the manual, the
  mock-up payload and two design documents. A reader who sets a value at the page
  now finds the file that kept it.

## [0.2.5] - 2026-11-29

One new configuration key and one new observable behaviour — by the version
table in `docs/release-process.md` that is a minor, and the operator asked for
0.2.5. The deviation is written down here instead of being discovered later.
Nothing changes for an installation that does not set the key: the distribution
block shows the request share exactly as it did in 0.2.4.

### Added

- **A utility model's share can be measured over work, not requests** (GitHub
  #54). An embedding or reranker never holds a thread slot, so its
  block in the distribution panel counted requests — and fifty one-document
  reranks weighed as much as five fifty-document ones. The proxy now reads the
  `usage.total_tokens` the node itself reports for `/v1/embeddings` and
  `/v1/rerank` (from the tail of the buffered body, so a 1536-float answer is
  never parsed whole), sums it per (node, model) in the same 900 s window as the
  request counter, and serves it as `hosts[].work_by_model` plus a fleet sum in
  `/healthz`. `dashboard.utility_share: requests | work` decides which currency
  the block speaks — default `requests`, an unknown value is refused at load, and
  a model without work data falls back to requests and says so. The target column
  stays the weight quotient, so the deviation keeps its meaning.

## [0.2.4] - 2026-11-28

The release candidate, finished: four fixes and the cluster. By the version table
in `docs/release-process.md` a new configuration key and a new observable
behaviour are a minor — 0.3.0. The operator kept 0.2.4 because it had been
promised, and the deviation is written down here instead of being discovered
later. Nothing an existing installation does changes: `cluster:` is optional, and
what does change is that a misspelled key on a host is now an error instead of a
line the file made and the process dropped.

### Fixed

- **The eviction forecast counts engines, not rows** (GitHub #48, reported by
  Scott Lowry). oMLX lists every warm profile (`X:agent`, `X:think-1m`) as its
  own loaded model carrying the base engine's *full* size, and the forecast
  summed rows: one 113 GB whale with four warm profiles forecast 565 GB against
  a 242 GB ceiling while `/healthz` honestly reported 81.8 GB used. A 0.665 GB
  embedding request then "would evict the pinned engine", every host answered
  `conflict`, and nothing could cold-load anywhere until the node was reloaded
  by hand. Rows are now grouped by `source_model_id` — the field #195 added for
  the measured sum — so an engine is counted once, a new profile of a warm
  engine adds nothing, and an eviction frees a whole group at a time. The
  pinned/busy/locked vetoes are untouched.
- **The published tree ships no test that loads a withheld tool** (#51).
  A `!` line in `tools/public_allow.txt` lost against a group pattern such as
  `tests/**`, so the entry that withheld the release tooling was decorative and
  `tests/test_github_release.py` was published while `tools/github_release.py`
  was not: sixteen failures on a fresh checkout. `!` now wins, `drop_unlisted()`
  uses that one classification instead of reading the allowlist twice, and the
  export refuses to finish when a published test names an unpublished tool.
- **The suite runs on Linux** (#52). The launchd plist test carried the
  oMLX key on a host whose config file could not be read yet, the TIME_WAIT
  fixtures built a listener RIPPLE cannot run (uvicorn sets `SO_REUSEADDR`), and
  two replication tests parsed whatever format the host's rsync happened to
  print. One `darwin_only` marker, capability-detected rsync, and fixtures that
  model the real server: 24 failures to 0 on Debian 13.
- **The replication progress parser reads the byte count under any locale**
  (#53). `_PROGRESS_RE` reads a comma as the thousands separator, which
  is what `LC_ALL=C` prints; under `LANG=de_DE.UTF-8` rsync prints `2.097.152`
  and the parse stopped at the first digit — a 2 MB copy reported 2 bytes and
  1 %. Every child RIPPLE starts now runs in the C locale, the remote side
  included, because `ssh` forwards `LC_*` by default.

### Added

- **A cluster is one node.** When oMLX runs one model across two Macs, the fleet
  tab shows **one card** with a `cluster` chip, `×2`, and a `?` beside it that
  names the machines behind the number — address, the first eight characters of
  the `node_id`, and whether it answered. A member that answers with an id the
  configuration does not name says `identity ✗` instead of joining quietly, and
  the Models tab lists the model once rather than once per Mac. Every number on
  the card stays where it was, and none of them is added up: the capacity is the
  serving machine's, never two ceilings side by side, because a model that fits
  on one Mac does not fit twice as well on two. Declared in `config.yaml`
  (`cluster: true`, one address and one `node_id` per machine) and confirmed by
  the node, which reports `distributed` and `world_size` only once the
  deployment is loaded — so a cluster that is declared and not yet activated
  reads as two machines and no deployment, which is the truth rather than a
  guess. `docs/install.md` §8 carries the second profile, the two-command switch
  and the rollback (#49).
- **`distributed` and `cluster` on each `/healthz` model row** (#49,
  step 1). oMLX's own words: `distributed: true` says *this node is the
  coordinator* of a parallel deployment, and `cluster` carries `deployment_id`,
  `world_size`, `tensor_parallel_size`, `pipeline_stages`, `strategy`, `backend`,
  `target_context_tokens` and `profile` untouched. A worker reports `false` for
  the same model, so the flag never means "no deployment anywhere".

## [0.2.4rc1] - 2026-11-25

A release candidate, published for testing: the manual describes what this build
does, and the surface it adds is real, but the version is not the one to run a
fleet on until it has been tried. Minor, not patch: the configuration surface
grows a key (`hosts[].max_inflight_utility`) and the proxy serves a fourth path.

### Added

- **`POST /v1/rerank`** (#47). RIPPLE forwards a reranker call with the
  Cohere/Jina body (`query`, `documents`, `top_n`, `return_documents`), balances
  it like any other request and shows it in the dashboard. Until now a RAG stack
  needed a second base URL and a second key for its reranker, and the model lived
  outside the fleet.
- **`type` on `/v1/models`, `/healthz` and each `models[].hosts[]` row** — the
  node's own word (`llm`, `embedding`, `reranker`), empty when the node did not
  say. A client can tell what a model is without calling it.
- **A utility budget of its own**: `hosts[].max_inflight_utility`, empty follows
  `max_inflight`, a value above it is refused at load. A bulk ingest now fills its
  own budget instead of the one a conversation waits on.
- **The dashboard names the type** and gives a model that holds no slot a share
  measured in requests instead of thread slots, with the column header saying
  which key is in force.

### Fixed

- **The ghost thread disappears** (#47). `POST /v1/embeddings` used to
  open a thread — `anon:x`, or one per `X-Session-Id` — that held a slot for
  `affinity.ttl_seconds`: twenty embedding calls could take a node's whole slot
  account, and a request the node rejected left the same thread behind, because
  the thread was registered before the request was forwarded. An embedding or
  rerank request is now a utility request: it holds no thread and no slot, is
  placed by load and residency only, and `threads_new` no longer counts it.
  `/v1/rerank` is served, `/v1/models` and `/healthz` carry `type`, and
  `hosts[].max_inflight_utility` gives a bulk ingest a budget of its own. Those
  responses carry `x-ripple-thread` no more. No migration: the registry is in
  memory.
- **A profile model no longer counts its memory once per profile row**
  (issue #195). oMLX builds a profile row (`X:agent`, `X:think-1m`) as a copy of
  the source model's status, `actual_size` included, and the fleet card summed
  every resident row: one 112 GB engine with two profiles read 336 GB, and a
  user saw 449.6 GB against a 260.4 GB ceiling while oMLX's own number said
  40 %. A row carrying `source_model_id` is now skipped in
  `used_bytes_measured` — it is a view of a model already counted — while a real
  engine keeps contributing its size.

## [0.2.3] - 2026-11-23

The install path, repaired. Sixteen fixes in one release, because 0.2.2 was cut
internally and never published: 0.2.3 is its first public appearance. Patch, not
minor: the configuration surface is unchanged, except that an empty model
allow-list now means the chat-capable models.

Why a patch despite the behaviour change in #157: the previous behaviour was a
defect, not a contract — an empty answer routed oMLX's utility engines as if they
were chat models.

The first ten fixes were found by reading `init` against a stranger's machine;
the last six by running it on one that already had a fleet — a stale node in the
overlay that answered 401, a configuration written into the checkout instead of
the home directory, a plist that carried the oMLX key, and the site networks
that were never searched although typing `192.0.2.0/24` reads as "look there".

### Fixed

- **A fresh install ended without an admin key** (#13). `init` generated
  one, wrote it to `auth.admin_key` and said "not shown here", so the first thing
  an operator did was copy a secret out of a mode-0600 file — or conclude there
  was none. The question is `RIPPLE admin key (empty = generate a 32-hex one):`
  now; an empty answer prints the key once, in the same shape as the client key,
  and `--yes` does the same so a scripted run does not end without one.
- **The oMLX key went to `defaults.api_key` only** (#14), so a fresh start
  logged `host_stats: no oMLX admin key (replication.admin_key)` while `ripple
  doctor` reported the admin rights as OK — two statements that contradict each
  other on the same file, and the per-host curves never sampled. `init` writes
  both names now; `replication.enabled` keeps its `false`.
- **The add-node flow never asked for the node's own key** (#15). A node
  inherits nothing from `defaults`, so it arrived with `models=0`, no residency
  and FA-18 off fleet-wide. 7.1 has a field for it, the dry run and the add both
  send it, and an empty answer is a valid read-only node that says so instead of
  reporting "0 models".
- **An empty allow-list made oMLX's utility engines routable** (#16):
  `MarkItDown` (`model_type: markitdown`, loaded) appeared as its own block in
  the distribution and was offered over `/v1/models`. The empty answer now means
  the chat-capable models, `init` names what it left out, and `all` keeps the
  documented way to route everything.
- **A port a closed listener left in `TIME_WAIT` was called "in use by an
  unidentified process"** (#18) — and under `--yes` `init` moved to 8011
  while launchd and every client still pointed at 8010. The probe sets
  `SO_REUSEADDR` like uvicorn does and checks both the wildcard and the loopback
  address; a moved port is announced in one line at the end of the run.
- **The comma-separated network line `init` proposed was refused** (#19):
  the whole line was handed to `ipaddress`, so the site was written with
  `networks: []` — a block `ripple doctor` can only report, never check. A string
  is split on commas and whitespace now, every token must parse as CIDR and must
  carry a prefix (`192.0.2.0` quietly became a `/32` before).
- **A `${VAR}` that expanded to empty was silent** (#21). The message
  names the field and the variable.
- **`init --force` replaced the config and the key store without a backup**
  (#23) — the destructive path ran at the worst moment. Both files are
  copied aside as `<file>.bak-<YYYYmmdd-HHMMSS>`, mode 0600, before either is
  written, and both paths are printed.
- **The node sweep probed every candidate without the key** (#25), so
  every candidate came back with `model_count: 0` and `admin: false` — the one
  an operator will not add. `POST /admin/discover` sends the key the fleet
  itself probes with, and a swept node that has no key keeps its reason.
- **A rotated admin key looked like a broken sweep** (#24): the refusal
  was a bare `admin key required`, which the page could not map to a step. It
  carries `step: "admin"` and `code: "admin_key_refused"` now, with its own
  sentence in all sixteen catalogs that says where the current key is.
- **`ripple doctor` checked the wrong port** (#22): `--url` had a fixed
  default of 8010, so an installation on any other port was told its port was
  free and had its dashboard and completion checks skipped. Without `--url` the
  URL now comes from `listen_port` in the configuration that was just read.
- **The port question accepted `80`** (#20). Everything from 1 to 65535
  passed, and a port below 1024 then failed at start-up with `EACCES`, minutes
  after the question. Now 1024–65535 is accepted, the documented range
  `8010–8099` is named in the message, and the four ways to answer wrong (not a
  number, `0`, needs root, too high) each get their own sentence. A typo asks
  again instead of ending the install, and `--port 80` is refused the same way
  instead of writing a configuration that cannot bind.
- **An address typed at the question was never probed** (#31), so a typo
  or a machine without oMLX became a node that never answers, silently. Typed
  addresses go through the probe the automatic path already used, and the run
  says what it found: oMLX answered with its `node_id`, something answered that
  reports no `node_id` but a key-protected model list (which every
  OpenAI-compatible server with auth produces — measured against this machine's
  own gateway), something answered that is not oMLX at all, or nothing answered
  at all. An address that answers nothing stays possible — a node that is
  switched off today is the one you configure today — but it is confirmed once
  instead of assumed.
- **The launchd plist carried the oMLX key** (#46). `install-service`
  copied `~/.omlx/api_key.txt` into `EnvironmentVariables.OMLX_API_KEY`, so the
  key sat in a second file — one that every backup of `~/Library` picks up —
  although a configuration written by `init` names it as `defaults.api_key_file`
  and needs nothing there. The plist now carries the key **only** when the
  configuration asks for the variable (`api_key: ${OMLX_API_KEY}`); the template
  marks the block with `__KEY_BEGIN__`/`__KEY_END__` and `render_plist` drops it.
  `ripple doctor` gained a `plist` line: it warns in both directions — a key
  nobody needs, or a missing one the configuration asks for.
- **The site networks were never searched** (#45). Entering
  `192.0.2.0/24` at the networks question reads as "look there", but `init`
  probes only the addresses it was given — so a second machine was never asked
  for its name, weight or key. After the networks, `init` now offers the sweep
  (default **no**: a sweep is traffic on someone else's network), and every node
  it finds is asked the same three questions as one on loopback. A node already
  in the fleet is skipped by `node_id`.
- **`ripple -perm` read the checkout's config, which the install no longer
  writes** (#44). `service.config_path()` defaulted to the working
  directory — and the installed wrapper `cd`s into the checkout — so after #183
  every service command died on `<repo>/config.yaml` with advice about copying
  `config.example.yaml`. Both the command path and the plist path now use
  `default_config_path()` (`~/.ripple/config.yaml`, else `./config.yaml`), the
  job path always absolute, and the missing-file hint names `ripple init`.
- **A node added at the page answered 401** (#41). The runtime overlay
  has no field for a key — and must not have one, it is written by the API — so
  the node had none, `/v1/models` answered 401 and the eviction guard switched
  off fleet-wide. An overlay node now uses the fleet key (`defaults.api_key` or
  its `api_key_file` reference); a key set on the block itself still wins, and a
  fleet without any key says so once.
- **`init` wrote the config into the directory it ran in** (#42).
  `./install.sh` runs inside the checkout, so a stranger's `config.yaml` landed
  in the clone — invisible to `ripple` started elsewhere, and gone after the
  next re-clone — while the key store went to `~/.ripple/`. `init` now writes
  `~/.ripple/config.yaml`, and `ripple`/`ripple doctor` read it without a flag
  (`./config.yaml` stays the fallback).
- **The last line of `init` named `auth.admin_key` in `config.yaml`** (#43) — the file that stopped carrying it in #179. It names
  `~/.ripple/secrets.yaml` now.
- **The legend explained the fleet before the fleet was visible** (#40).
  On the fleet tab the seven states and the shape note stood above the node
  cards, so the first screen at 1440×900 was the explanation of a state nobody
  had seen yet. The legend keeps its place and collapses: `▶ Legende anzeigen`
  by default, `Legende ausblenden` when open, `aria-expanded`/`hidden` as a real
  button. The choice is remembered in `localStorage`, and the shape note travels
  inside the collapsible part.
- **The node list said `model list not read (the key comes later)` and was read
  a step later** (#39). The key question moved in front of the discovery,
  so the line carries the count it measured — `local  http://127.0.0.1:8000  23
  model(s)` — and a key that does not fit is visible there instead of one step
  on. The sentence stays for the install without any key.
- **The configuration carried the keys, so every shared file was a leak**
  (#38). `init` wrote the oMLX key and the admin key into `config.yaml`
  in plain text — the file an operator pastes into a forum. A credential may now
  be a reference instead: `api_key_file: ~/.ripple/secrets.yaml#omlx.fleet`, with
  the values in a 0600 file that `init` writes. A literal still works and wins
  over the reference, so older files load unchanged. `ripple doctor` gained a
  `secrets` check — `OK` when the file as written carries no credential, `WARN`
  naming the fields when it does.
- **The key question sent a fresh install to a file oMLX never writes** (#37). `oMLX API key (usually in ~/.omlx/api_key.txt …)` and the docs said the
  key "usually sits" there — but oMLX keeps it in `settings.json` under
  `auth.api_key` (admin panel → Settings → API key) and writes no text copy; the
  string appears in none of its binaries. A stranger with two fresh Mac Studios
  was sent to a path that does not exist, twice. The question now names the
  panel, per node; a file that *is* there is offered and called what it is — a
  copy — and the same holds in `docs/install*.md` and in the launchd error.
- **`install.sh` for the prerequisite nobody installs** (#36). macOS has
  shipped no Python since 12.3, so `python3 -m venv` printed `command not found`
  and the documentation listed "Python >= 3.9" without saying how to get it.
  `./install.sh` finds an interpreter (3.9–3.13), refuses anything older, creates
  `.venv`, installs, and offers `ripple init`; without Python it prints the two
  lines that fix it (`xcode-select --install`, `brew install python@3.13`).
  `Install.command` runs it by double-click. `--check` reports without writing.
- **A fresh install opened with two warnings it could not act on** (issues #175,
  #176). A missing `host_stats.json` on the first start is normal and is a note
  now, not a warning; and `rebind` no longer warns that it "cannot fire" when
  there is only one node — a move needs a destination, so with one node there is
  nothing to price and `ripple doctor` says `SKIP` instead. A two-node fleet
  behaves exactly as before.
- **The German dashboard said `Calibrate`** (issue #174) in the node card and in
  two sentences — the only untranslated strings in `de.json`. Now
  `Kalibrieren`.
- **One oMLX key for the whole fleet made a second node read-only** (#33).
  `hosts.<name>.api_key` exists for the fleet whose machines each carry their own
  `~/.omlx/api_key.txt`, but `init` asked once and wrote that key everywhere — the
  second node answered 401, delivered no model list and no residency signal, and
  FA-18 went off for the whole fleet without saying which node refused which key.
  The key is asked per node now: the first answer is the fleet default, a node
  that refuses it is asked once more for its own, and a key that differs is
  written as `hosts.<name>.api_key`. `empty = read-only` stays an answer, and a
  scripted run (`--yes`, `--omlx-key`) reports the refused node instead of
  asking.
- **A port outside 8010-8099 said `written as asked`** (#34) — a sentence
  that admitted a deviation and then shrugged. It names the consequence now (the
  dashboard, `ripple doctor` and `ripple start` follow that number) and asks
  once, default no, so a typo like `8199` for `8099` no longer passes as a
  decision. `--port` and `--yes` keep writing it: a flag is a decision, and a
  scripted run has nobody to ask.
- **A node typed at the address question got no name** (#35), so an empty
  answer wrote `name: ''` and the run ended with `the written configuration does
  not load: hosts[0]: 'name' missing` after the files were written. The typed
  address gets the suggestion the automatic path gets (`local`, or a `node-…`
  stub from its `node_id`), and the name question offers it as the default.
- **An unchanged capability note was logged on every refresh** (issue #170), so
  one node with an unreadable model list printed the same two lines twice inside
  a single `init` check and would have kept printing them on every probe
  interval. A note is news when it appears and when it goes away — the rule
  `version` and `models_unreadable` already followed.
- **The weight question explained nothing and validated nothing** (issue #169).
  `weight` is a word from the configuration file: a stranger cannot tell that the
  number is a *relative* share, and a typo (`abc`, `0`, `21`) was silently
  replaced by the default `1`. The question now says what the number does
  (`relative: higher takes more new threads, 1-20`) and insists: every wrong
  answer gets its own sentence and asks again. The file stays as tolerant as it
  was — `hosts.*.weight` is a positive float, so a hand-edited `1.5` keeps
  working; the range is what the question asks for, not what the file allows.
- **The discovered list said `0 model(s)` before the key was asked** (#32). oMLX answers `401` on `/v1/models` without a key, so the number named a
  measurement nobody had made. The line says what was measured now — that the
  node answered, and that the model list needs the key — and keeps the real count
  when a key was available.

### Added

- **One smoke test walks the install path** (#26): stop, `init --force
  --yes` against a stub node, start, read the log. Six defects reached the
  operator on one morning and every one had green unit tests; each part was
  correct, the path between them was not, and no test walked it.
- **The model dot blinks blue while a node loads** (#27): a cold load was
  invisible as a load — the request that triggered it sits in `pp`, so the dot
  blinked orange and read like a prefill on resident weights, for the minutes a
  453 GB load runs. `load` wins over `pp`, and `/healthz` carries the fact as
  `models[].hosts[].loading`.

### Changed

- **The two tok/s cells say "current", not "15 min"** (#28). The caption
  named a period the number does not use and read as an average the page never
  computes; the window stays on the chart, where it describes the line.

## [0.2.1] - 2026-11-21

Six changes and three fixes. Patch, not minor: nothing new to configure, only
what the page shows and how it reaches the browser.

### Changed

- **Five equal metric cells, and the rate is split into what a thread gets and
  what the node gives** (issue #145). The card had four cells and one tok/s
  figure — the smoothed decode rate per request — with the cache as a full-width
  row underneath. The row is five cells of equal width now: `inflight`, `thread
  slots`, `RTT`, `tok/s per thread` and `tok/s total`, with `cache` still the
  full-width row. Both rate cells are read from **the same bucket**, the last one
  with a `total` sample: reading each row's last number separately showed `0.0`
  next to `23.9` from a twenty-second-old bucket whenever the node was idle, and
  the card contradicted itself. `per thread` is set in the maintenance tone at
  the operator's request; `total` keeps the foreground, so the two cells do not
  compete for the same attention. Five columns at 1440 px are 117 px wide, and
  the longest subline (`target 60 % · load 0.36`) measured 130 px: it wraps onto
  a second line instead of being shortened — #80 had shortened the same line
  once and paid for it with the unit.

- **The plot is 46 px high, and its zero is the card's separator line** (issue
  #145). 34 px was the height the tab had without growing; at a ratio of 1.5
  between the two rows they sat 8 px apart and the separation could not be read.
  The block is 14 px head plus 46 px area now, 60 px in all. The 6 px padding
  under the area is gone for a measured reason: the eye took the grey rule 9 px
  below the true zero for the zero, so the two lines looked like two scales.
  Now the rule the operator already sees is the zero — a value of 0 merges with
  it, which is the right picture for "no traffic".

- **The sum row is one lightness step brighter, not taller** (issue #142). #138
  had marked the sum by height: 14 → 21 px, 50 % taller than the rows it sums.
  The operator's check on 21.11. took that back, for two measurable reasons: the
  21-px bar is the only tall element in `#load`, so the eye lands on the sum
  instead of the nodes; and the axis sat 8 px above the bar but 12 px below the
  row above, so it stuck to the sum instead of cutting between the rows. The
  axis stands at `top:-10px` now — 9 px above the sum, 11 px below the row
  above — and the five segments are one CIE-Lab step (+9 L\*) brighter at the
  same hue (`--sum-*`). HSL lightness +8 % was the first attempt and is not
  even: measured +4.9 (prefill) to +9.0 (decode, mixed), which looked unevenly
  lit rather than one step brighter. The orange sits at the edge of sRGB and
  lands at +8.4 (`#ffbb55`, ΔE76 2.1). The legend keeps the base colours — it
  describes the parts, not the sum.

- **The thread list goes one column at 1100 px, not at 1200** (issue #143). At
  1100 px the two columns are 518 px each and the key keeps 205 px — measured,
  nothing truncates, no line overflows; at 1060 px three of four keys do. The
  old 1200 was above what an iPad 10.9"/11" reports in landscape (1180–1194 CSS
  px), so those screens got one column although two would have carried.

- **The parameter help is translated, with the schema sentence as the fallback**
  (issue #144). The 29 `params.help.*` sentences live in all sixteen catalogs
  now; the page asks the catalog first and takes `/config → help` only when the
  language does not know the sentence. The fallback is what makes a new setting
  shippable before fifteen translations exist, and `en.json` carries the same 29
  sentences word for word so the two sources cannot drift.

- **The page's own CSS and JS carry their mtime** (no issue). Both links read
  `/static/dashboard.css?v=<mtime>` and `/static/dashboard.js?v=<mtime>`.
  `StaticFiles` sends `ETag` and `Last-Modified` but no `Cache-Control`, and a
  plain reload then does not necessarily refetch: on 21.11. the old sum colour
  stayed on screen although the server had long served the new file (compared by
  md5), and the operator would have had to clear the cache by hand. With the
  mtime in the URL every change is a new URL — the one kind of cache a browser
  cannot ignore.

### Fixed

- **A comment terminator inside a comment swallowed `--sum-idle`** (issue #142).
  The Lab explanation wrote `a*/b*`; the `*/` closed the CSS comment, the rest of
  the line was read as declarations, and `--sum-idle` was never defined — the
  idle segment of the sum row was drawn with no fill at all. It reads `a* and
  b*` now, and a test reads the custom properties out of the stylesheet instead
  of trusting the render.

- **The oMLX version in the foot was as muted as the counters beside it** (issue
  #145). It is the only value in the foot that says something about the node's
  build, so it is set in `--fg`, the foreground tone, while the counters keep the
  dimmed grey.

- **The replication section called itself "the third and last exception"** (issue
  #145). The list had grown with every amendment, and the sentence was true only
  when #13 was written. Manual and module docstring now say what is true:
  replication is the one write path that touches another machine's filesystem;
  calibration, maintenance, model policy, parameters, restart and the node list
  all stay on this host. The sentence lives in all sixteen catalogs — `de` and
  `en` with the code, the other fourteen in a follow-up.

## [0.2.0] - 2026-11-21

Eight new capabilities, four changes and eleven fixes. Minor, not patch: the
capabilities change what RIPPLE does, the changes and the fixes ride along. No
intermediate patch release — that would only produce two exports of the same
tree.

### Added

- **Every tooltip opens on a tap, `not routable` became a symbol, and 6.5 explains
  its own parameters** (issue #139). Three gaps with one cause: the page showed
  values and abbreviations without saying what they mean, and the tooltip layer
  opened on hover and focus only — `pointerover` fires on a touch, and the global
  click handler closed the box in the next instant, so on a phone no tooltip was
  reachable at all. A click now shows the box instead of hiding it, except
  within 400 ms of a pointer-show (that is the end of a tap, not a second wish)
  and except a second tap on the same owner. The `not routable` chip was
  84 × 35 px inside a 100 px model cell and wrapped onto two lines, twenty-one of
  them in the table; it is now the tabler `route-off` at 14 px in the colour of
  the failure, and the tooltip carries the reason the chip never named —
  `dispatch` false (the node does not offer the model) or listed but not loaded
  (the first request pays a cold load) — with `role="img"` and an `aria-label`,
  so a screen reader gets the sentence and not a picture. Section 6.5's forty
  rows of bare field names carry a sentence each: `FIELD_HELP` in the config
  schema, one entry per path, served as `help` in `GET /config` and rendered as
  the parameter's tooltip. It lives in the schema and not in `dashboard.js`,
  where the text would go stale the first time a field is renamed; 29 paths,
  every one of `EDITABLE_PATHS` held by a test, in English like the `Source:`
  lines. Four of the forty rows stay without a tooltip because they are not
  settings: the config file's path, the `loading` aggregate of four settings, and
  the two measured prefill rates.

- **The lock is a property of the model, not of its routability** (issue #118).
  `POST /admin/models/{model}/lock` now succeeds for a cold model, for one the
  allow-list keeps out of routing, and for one no node lists yet — the operator
  locking ahead of a start. The `409 lock_not_dispatchable` refusal from #28 is
  gone; it asked whether the lock could refuse something *right now* about a
  thing that is an attribute. The page carries one padlock per **model** row, in
  the cell with the `rowspan` and never in a node cell, because the lock has no
  host in its key; the open state is the neutral `--fg-2`, not the success
  colour, because an unlocked model is the *unprotected* state and not a good
  one. `MarkItDown` is a virtual oMLX engine — derived from `engine_type` in
  `/v1/models/status`, never from a list of ids in this repository: always
  locked, never releasable (`409 lock_builtin`), resident without weights, and
  its node cells offer no policy control.

- **A locked model is preloaded when its host becomes healthy** (issue #119).
  At startup and at the end of a maintenance window, on every host whose
  allow-list contains it, so the first thread after an oMLX restart no longer
  pays a cold load the operator had explicitly ruled out. The trigger is the
  healthy transition that already sets `relearn_due` (#86) — no second poller —
  and nothing awaits a load inside the health path or the lifespan: startup stays
  under 3 s while a 400 GB load runs. A preload that displaces a model reports
  what went (`hosts[].displaced`, `models[].hosts[].evicted_by`, a `▼` in the
  row); one that does not fit ends in a visible `failed` state with the numbers
  ("400.0 GB needed, 40.8 GB free") instead of a retry loop. Locking a cold model
  does not load it on the spot — that is a separate decision, not this issue's.

- **`ripple start | status | shutdown | restart | update`** (issue #121). The
  five operations in one module, with label, port, plist and config taken from
  `RIPPLE_LABEL`/`RIPPLE_PORT`/`RIPPLE_PLIST`/`RIPPLE_CONFIG` and the production
  values as defaults — which is what makes them testable without touching a
  running service. `restart` returns only once the dashboard answers (0.3 s
  measured on a warm node) and waits for the launchd job to be *gone* as well as
  the port to be free, because `bootout` is asynchronous and assuming otherwise
  left the service down. A process on the port that is not RIPPLE is named and
  left alone. `update` refuses on a dirty tree, runs the suite, and restarts only
  if it is green. `deploy/install-cli.command` installs the wrapper into
  `/usr/local/bin` if writable, else `~/.local/bin`, with no sudo.

- **Autostart on and off from the command line** (issue #122). `ripple -perm`
  renders the plist from the checkout it runs in, writes the oMLX key with
  `plutil`, bootstraps the job and waits for `/healthz`, then prints
  `autostart: on (ai.ripple, /path/to/repo)`. `ripple shutdown -perm` stops
  first, then removes the job and the plist, then verifies both. A running manual
  instance is never killed: the job is installed and launchd takes over at the
  next login, which the command says in one line instead of leaving it to be
  discovered.

- **The dashboard header offers a newer release** (issue #123). Checked once at
  startup against the public GitHub releases API, unauthenticated, in a
  background task; `unknown` (no network, no release yet, a 404) is silent, and
  `update.check` turns the check off for a machine without internet. A local
  build newer than the newest release reads as `current`, never as an offer
  pointing backwards. The comparison is semantic (`0.10.0 > 0.9.0`). Nothing is
  downloaded or installed — the header names `ripple update`, which is #121.

- **A lock that cannot be kept says so at the click** (issue #126). The lock is
  model-wide, so the question is not "does it fit on this host" but "does it fit
  on at least one host that permits it" — and the answer now travels with the
  view: per model `feasible` with `feasible_reason` and `feasible_host`, per host
  `fits` and `fit_reason`. The arithmetic is `HostRuntime.preload_forecast()`
  through one helper, so the padlock and the preload cannot drift apart, and the
  forecast stays read-only: nothing is evicted, unlocked or pinned to make room.
  Measured on the live fleet: `GLM-5.2-oQ4` needs 448.9 GB where 37.3 GB are free
  after evicting MarkItDown, `POST` returns 200, and the model reads back
  `feasible=False` with `feasible_host=alpha` — the lock is stored, and it is
  visible that it can be resident nowhere right now. A warning state, not a
  refusal, because the operator may be mid-reconfiguration (unlock DeepSeek, then
  lock GLM) and the intent is legitimate, only not satisfiable yet; refusing
  would be a dead end. The padlock has a third state for it — amber outline and
  an `!` badge, `aria-label` from the catalog, so it is carried by shape and text
  and not by colour alone — with the forecast's own sentence plus the next step
  in its tooltip. `feasible: null` (no host offers the model) and `locked` but
  not routed here (the drain pattern of #120) stay silent, and a builtin never
  warns.

- **The admin key is entered where the operator is** (issue #130). After a
  restart, a new tab or a browser restart every operator control was inert and
  the only hint was a tooltip pointing at `/keys`, so the operator found out by
  clicking something and reading the refusal. The masthead now carries a chip
  next to the language selector with three states — `read-only` (open shackle,
  muted), `checking`, `admin` (closed shackle, accent) — distinguishable by shape
  rather than tone, in the shell so the 2-s tick cannot eat what is being typed.
  Nothing is written before the key is verified: `GET /admin/models` has to
  answer 200 first, a 401 leaves the field open and `sessionStorage` untouched,
  and there is exactly one `setItem` in the whole script, standing behind that
  check. The verification is the request the padlock warnings already make
  (#126), so it costs one request and not two. Signing out clears the key and
  repaints the keyed blocks inert. No `localStorage` and no "loopback is admin":
  the first would put the secret on disk in plain text, the second would let any
  local script stop the process and write the policy file without a credential.

### Changed

- **The four statements about a model are documented, and separated** (issue
  #120). Capability (the allow-list: this host may serve it at all), rule (the
  policy, per host and model: RIPPLE routes here), lock (per model: it may not be
  unloaded) and residency (`loaded`: the weights are here now) are four
  independent axes, and #116 was one of them being read as another. The documents
  now carry the axis table with a code reference each, the combination matrix —
  including `locked` + not routed here, which is the *drain* pattern and
  legitimate — and the rule that two intents belong in two places: "exists on
  this SSD but must not be routed" is the allow-list, "should not exist on this
  machine" is oMLX. Seven statements in the manual and the design document were
  no longer true and are corrected, among them "the page is read-only" and "a
  locked model refuses the calibration run entirely".

- **The parameters table shows where one node's settings end** (issue #131).
  Section 6.5 was thirty rows with the node name repeated as plain text and
  nothing grouping them, so the eye had to parse the first column to find the
  boundary — while the rest of the page had solved that with the stripe from #89.
  Every node row now carries that stripe in its scope cell, the same `data-slot`
  as the same node in the fleet card, taken from the node object in `/config`
  instead of a name rebuilt in the renderer; `global`, `placement` and `affinity`
  get an empty slot of the same width, so all 40 scope texts start at x = 78.5.
  Six pixels, `aria-hidden`, no new id: the name is in the cell next to it, and
  the pattern still separates two nodes that share a tone. Below 1100 px, 12 px
  move from the parameter column into the scope column (the sum stays 476) —
  without that the stripe would have been paid for by the value column, which was
  already 7 px over its inner width.

- **The model table reads left to right as what runs, how fast, how much, how
  big** (issue #137). `Size` and `Context` are static and sat in the middle of the
  row while `tok/s` — the one number that changes second by second, and the reason
  to open the table at all — was the last column. The order is `Model · Node ·
  Loaded · tok/s · Req · Threads · Size · Context`, and `tok/s` is the only column
  in bold: weight 600 and full contrast, still right-aligned, because bold and
  right-aligned is a column of numbers while bold and left-aligned would be a
  second alignment edge in the same table. The fixed widths follow the content and
  still sum to 740 px, so the phone measurement in #135 is unchanged. `_tps_cell()`
  in the tests found the cell as `cells[-1]`; it now finds it by class — five tests
  would otherwise have stayed green against the Context column.

- **The sum in 2.1 is the taller row, not the quieter one** (issue #138). The 1-px
  rule above it is `--line-3` on the panel background, **2.22:1** — that is a table
  line, and a table line means "another row follows", not "the enumeration ends and
  the sum begins". The sum bar is 50 % taller than the bars it sums (14 → 21 px)
  and keeps their segment colours, so it reads as the same quantity, larger,
  instead of as a different one. What #106 decided stands: no ring, no second
  colour, no opacity.

### Fixed

- **A not-loaded model is not routable, lock or no lock** (issue #116). The
  availability column read `model_available()` — allow-list membership — and
  called it residency, so a listed-but-cold model claimed it could serve a
  request that would in fact cost a several-hundred-GB load. `HostRuntime.
  model_routable()` answers the stronger question, `routable` is reported in
  `/healthz` and `/admin/models`, and the eviction lock is deliberately not an
  input: a lock forbids an unload, it never proves a load.

- **The dashboard waited for a reachable node before it could be served** (issue
  #117). The app's lifespan awaited the whole host resolution, and the dashboard
  is served by that same app: with oMLX on the M5 switched off and only the M3
  reachable, uvicorn accepted no connection for 30 s (measured; the live log has
  the same shape at 45 s) and the page appeared only once a node answered.
  Resolution now runs in a background task, `alpha` reads `down` as soon as
  its address list is exhausted, and the walk probes the addresses concurrently
  with a 1.5 s connect cap instead of 5 s per entry — the startup itself no
  longer waits at all. A failed host is no longer resolved a second time by the
  refresh that follows it.

- **The tok/s column no longer presents the machine's capability as a model's
  rate** (issue #124). Two numbers lived in one cell: the per-(host, model) EMA
  over measured decode rates, and `hosts[].tg_tps` from `config.yaml`, which is a
  measurement of the *machine* from an AS-6 run. With no measurement for the
  model, the cell fell back to the machine's number, so a model that had never
  been served inherited a plausible rate belonging to a different model. The cell
  now shows the measured rate or a dash, and `MarkItDown` never shows a value.
  "Not measured yet" and "measured zero" look different and say different
  things; the machine capability stays in the tooltip, labelled as a property of
  the machine.

- **A thread with no traffic is visible as such** (issue #93). A conversation
  whose client session id changed mid-conversation can never be resumed, yet it
  kept a slot and a row until the TTL expired — indistinguishable from a live
  idle thread, while the operator reads the thread count as "what is running".
  The Threads tab now marks a thread silent after 900 s (the placement thread
  decay window, half the default TTL) with its age in its unit, and the host card
  splits its slot figure into active and idle. No backend field was added: the
  payload already carried `idle_seconds`, `turns` and `active`, and the TTL
  behaviour is unchanged.

- **A red full suite means something again** (issue #125).
  `test_streaming` failed intermittently in the full suite and never in
  isolation, and the failing assertion was a `200` that came back `503` — not the
  double upstream call the issue had assumed. Since #117 `Fleet.start(blocking=
  False)` resolves the hosts in a background task, so the fixture's
  `server.started` only meant the socket was open, and a request arriving before
  the first probe found no healthy host; it only lost on a busy machine, which is
  why the same tree produced three failures in six runs.
  `live_proxy_factory` gained `wait_healthy=True` — polls `/healthz` until every
  configured host has a verdict, 15 s deadline, and raises with the last payload
  instead of timing out silently. The default stays `False`, because
  `test_doctor` and `test_coldstart` deliberately observe the unresolved state.
  Full suite after the fix: 1406 passed in 241.98 s, twice green in a row.

- **The distribution fills its row instead of ending 38 px short** (issue #127).
  `#dist` was `width:max-content` with tracks capped at 660 px, so the container
  shrank to its content — 1323 px inside a 1361 px section — and the operator
  read the dead strip on the right as a layout error while the fleet cards below
  filled their row. `width:100%` with `minmax(470px,1fr)` fills it: 679 + 679 at
  1440 px, 509 + 509 at 1100, 0 px dead at either width, and three blocks wrap
  instead of squeezing. 470 and not the old 380 because the inner row is 418 px
  of fixed columns plus padding — three equal columns of ~453 px would have
  collapsed the host column. The 660 px cap did not disappear, it moved from the
  track to `:only-child`, so a single block still does not stretch across the
  page.

- **A button that could only produce a 409 is greyed, with the reason** (issue
  #128). The Calibrate button was disabled by two conditions — a running job, a
  bound thread — while the endpoint refuses on a third one the button never read
  (`host.locked_loaded()`), so it was enabled exactly when the click would be
  refused: measured on 21.11., `alpha` greyed for its thread while `beta`
  looked free with DeepSeek locked *and* resident on it. The page already carried
  the fact in `models[].hosts[].lock`, the same predicate, so no new field and no
  second computation. The lock is the third reason in the endpoint's order — job
  → thread → lock — and the tooltip names the one that would refuse first, so
  the page never promises a different cause than the answer names. `force=1`
  overrides the thread, never the lock, and both tooltips say so: that is the
  difference between "wait" and "unlock".

- **The sparkline no longer tears on one late probe** (issue #129). `SPARK_HOLD
  = 1` bridged exactly one empty bucket, and with a 5 s bucket against a 10 s
  probe one empty bucket is the *normal* cadence — the threshold sat on the
  boundary, so a few seconds of jitter lifted the pen. Measured on the M5
  DeepSeek series over 180 buckets: 88 gaps of length 1 and one of length 2, and
  that single gap broke the line into two subpaths at `dy 0` — a break at the
  same height, carrying nothing about the traffic. The hold is 2 now, the cadence
  plus one probe of slack, and a gap of 3 or more still tears, so "a probe that
  did not happen breaks the line" holds; the readout bridges with the same
  constant, and `stats.py`'s reference constant follows instead of documenting
  the old rule.

- **On a phone the two tables stop being tables** (issue #134). Measured on the
  operator's Android at a 492 px viewport: the value column of 6.5 was 0 px wide,
  so `0.0.0.0:8010` broke into three lines and read as three numbers, and the log
  table was 622 px in a 356 px panel with `Modell` and `Thread` headers at the
  same x, 95 = 95. One cause for both: `table-layout:fixed` with `<colgroup>`
  widths tuned for ≥1100 px hands the auto column a negative remainder, clamped
  to 0, and its content then overflows a box that is not there. Below 700 px both
  tables are one block per row now: the identity on the first line (scope and
  parameter with the #131 stripe in front, timestamp and thread key for the log),
  the rest as labelled pairs from `data-label`, values over the full panel width.
  Measured at 390 px: all 40 value cells 358 px (min = max), no token broken
  character-wise, `documentElement.scrollWidth == innerWidth`. Above the
  breakpoint nothing moved — 96/280/703/150/132 for 6.5 — and the desktop widths
  are pinned by a test. `display:block` costs the table semantics for assistive
  technology, which is why every value keeps its own label instead of leaning on
  a header row that is gone.

- **A chip is as tall above the text as below it** (issue #136). `.th-meta` is a
  flex row whose items stretch to the height of the delete button — deliberate,
  because the dotted underline of a `.tip` sits at the edge of its own box — but a
  `.chip` paints a background and a border, so the stretch became 4 px of empty box
  below the text: `still` measured 3.0 px above and 7.4 px below, while the button
  next to it was symmetric. A chip keeps its own height and is centred; only text
  fields stretch. The fix exposed a second defect in the same element: `.tip`
  stands later in the stylesheet than `.chip`, and its shorthand had replaced the
  chip's bottom border with a grey dotted line that the stretch had hidden 7.4 px
  below the text. A chip now keeps its own border and the tooltip stays on
  `data-tip`; measured after both: 21.4 px, 3.0 / 3.4, bottom edge identical to the
  top.

- **The work table's headers carry their own explanation** (issue #138). `RQ`,
  `PTK` and `CTK` are readable only to someone who already knows them, and the
  sentence stood on the number below and nowhere on the head. The header now
  carries the same tooltip (`tip.load_requests`, `tip.load_prompt_tokens`,
  `tip.load_completion_tokens`) — no new string, no second source that can age.

## [0.1.1] - 2026-11-20

### Added

- **`docs/competitive-analysis.md`** (issue #110) — what exists in the field and
  what does not, in four profiles under `docs/comparisons/`: **LiteLLM**
  (v1.110.2 — keys, budgets, spend tracking, 100+ provider adapters, the
  surrounding platform RIPPLE deliberately does not build), the **open-source
  landscape** (435 repositories screened, 16 profiled), the **commercial options**
  (12 products, list prices), and RIPPLE's **own inventory**, where every `yes`
  carries a `file:line`. `factcheck.md` is the audit trail: 40 claims checked
  against sources and against this repository, 10 corrected — two of them
  weakening our own argument. The verdict the documents defend: no open-source
  and no commercial tool combines thread placement, a deficit-corrected weighted
  share, residency awareness and eviction protection, and for anyone who rents
  capacity the honest answer is to use LiteLLM.

### Changed

- **The documentation no longer contradicts the code** (issue #110).
  `docs/loading-state-contract.md` gains a section "Protected and unprotected
  loads": `cold_load` is the client token both for a load the forecast cleared
  and for a load nobody forecast, so the header promises nothing about eviction,
  and `evict_idle` is a load as well — only the request log line says which
  happened. `warmup` is documented as inert wherever it was still sold as a
  startup feature: `config.py` refuses a non-empty list with a warning and FA-16
  is not implemented, so the key exists to let an old config parse. `model_pinned`
  was defined as an eviction lock; the lock is `model_locked`, and the two are no
  longer used as synonyms. FA-18 no longer claims that nothing is ever evicted —
  `evict_idle` is an eviction RIPPLE allows, and the requirement now names it
  instead of denying it.

### Fixed

- **`hosts[].prefer_resident` was parsed and never read** (issue #111).
  Placement ignored it, so a host marked `prefer_resident: false` behaved exactly
  like one that had not been marked at all — the key was documented, parsed,
  exported, in the overlay allow-list and covered by config tests, and no routing
  code looked at it. A resident model is now tier `resident` only while the
  preference is on; otherwise the host keeps taking part as an ordinary
  cold-load candidate with the note `resident_not_preferred` and the deficit
  decides. The eviction guard is unchanged: a host that would evict a locked,
  pinned or running model stays a 503.

- **`evict_idle` in `/stats` was always 0** (issue #112). The counter was
  incremented in an `elif` that a dispatched request never reached — an
  `evict_idle` placement is a cold load too, so the branch above it always won,
  and the number that says whether the fleet is thrashing read 0 for the lifetime
  of the process. It is counted from the placement tier now, as a separate `if`:
  `cold_load` stays "a load RIPPLE supervised" and `evict_idle` becomes the
  subset that first had to unload an idle model. Counting from the tier and not
  from the reason keeps the loads of a degraded host, whose reason is
  `degraded_host`.

## [0.1.0] - 2026-11-19

### Added

- **Sites as data** (issue #67) — a top-level `sites:` block of named locations
  with the CIDR networks they contain, and `hosts[].site` naming one by id. The
  claim is checked: the address a node is actually reached through is matched
  against the networks, and a contradiction is one `ripple doctor` line naming
  both sites plus a hint on the fleet card. `hosts[].replication.address` is an
  ordered list now (bridge first, LAN as the fallback — the first reachable
  entry wins and a fallback is reported). Placement never reads a site. A bare
  `site: SA` still parses; an unknown id is a warning, not an error.
- **`ripple init`** — first-run configuration for a machine that has nothing:
  port check that names the process holding it, nodes from discovery, an optional
  oMLX key (continuing without one works and is reported), a generated 32-hex
  admin key, one client key shown exactly once, and both files written with mode
  0600. `--yes` runs the same code path as the conversation.
- **`ripple discover`** — finds oMLX nodes without an address list. Probes the
  addresses it is given (default `127.0.0.1:8000`) and sweeps a network only with
  `--scan`. Identity over `GET /api/cluster/node_id`, admin rights probed
  separately so a 401 is a verdict about rights, not about the node.
- **`ripple doctor`** — one line per check, `OK`/`WARN`/`FAIL`, exit 0/1, ending
  in a real completion through the proxy. Missing admin rights are a warning, not
  a failure.
- **Packaging** — `pyproject.toml` (PEP 621), distribution `ripple-proxy`,
  console script `ripple`, `requires-python = ">=3.9"`, static assets as package
  data. A wheel test builds the real distribution and counts the 16 i18n
  catalogs, so a wheel that starts the dashboard without translations fails in CI
  rather than in front of a user.
- **`tools/coldstart.sh`** — the cold start as a script: clone, fresh venv,
  `init --yes`, `doctor`, a completion, `doctor` again against the running proxy,
  the dashboard, then stop and report.
- **`tools/secret_scan.py`** — scans the tracked tree and the whole history for
  secrets, including a literal search for a short key (`--key-file`), because a
  four-character key has no entropy signature. Prints redacted samples only.
- `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, and the internal cold-start
  handover notes (not published).
- **`docs/install.md`** (English, primary) and **`docs/install-de.md`** — the
  walkthrough from nothing to a running proxy:
  requirements, `pip install .` (and why not `-e`), the real `init` conversation,
  `doctor`, the client switch, the dashboard with screenshots, keys, and the
  failures that actually happened.
- **`docs/coldstart-report.md`** — the report of the first cold start on a second
  machine (macOS, system Python 3.9.6): what broke, in the order it broke, why,
  what was changed, and which check covers each finding today.

### Changed

- **`docs/measurements.md` replaces `docs/as6-measurement.md` and
  `docs/load-report.md`.** One document, two parts: what a node can do (decode,
  prefill, and what that says about the 3 : 2 weights) and what the fleet did
  (busy time per host, hourly shape, thread movements). Every number and table is
  carried over unchanged; the internal acceptance-step name is gone from the
  title. A closing section, "Measuring your own node", shows how to run
  `tools/as6_bench.py` against your own machine and what its number does not say.
- `config.example.yaml` no longer carries a live admin key, this fleet's
  `node_id`s, internal addresses, measured throughput or operator paths. It is a
  generic single-node example with the tuning knobs documented.
- `deploy/ai.ripple.plist` is a template (`__REPO__`, `__HOME__`);
  `deploy/install-launchd.command` renders it while installing.
- `ripple/__main__.py` dispatches `init`/`discover`/`doctor` by hand before
  argparse, so `--config`, `--check` and `--version` behave exactly as before.
- **`tools/coldstart.sh` takes `--model`.** Step 7 completed against whatever
  `/v1/models` listed first; on a node that serves real traffic that is the
  453 GB model, so a protocol run could have triggered its load. A named model is
  used when given, and a model the proxy does not offer is a red step.

### Fixed

- **`ripple doctor` called a node healthy when its answer was empty** (issue
  #82). The completion probe sent `max_tokens: 5` and only counted `choices`,
  so a reasoning model that spent the whole budget on its reasoning channel
  returned `content: ""` and the check said `OK` — the exact shape of the first
  cold start's finding 1. The probe now asks for one word and requires it back,
  and an empty answer is a `FAIL` naming the cause ("the node answers, but the
  answer is empty — a reasoning model spent the whole 64-token budget on its
  reasoning channel; raise max_tokens or clients see empty replies"). The budget
  is measured, not rounded: 5, 6, 8 and 10 tokens produced no visible text in
  any run, 16 did in every run, 64 in 43 of 43 (32 failed once in 19). The check
  costs about 0.8 s more per `doctor` run (median 558 ms → 1332 ms against the
  live fleet), because the probe now generates 12-26 tokens instead of five.

- **A loopback node is not placed, and `doctor` says so instead of skipping in
  silence** (issue #76). A fresh `ripple init` writes the `sites:` block but no
  `site:` on `127.0.0.1`, so the site check from #67 could only ever `SKIP` on the
  reference path, while a hand-written `site:` on that node turned it into a
  `WARN`. Loopback is in no site's networks on purpose: every machine's loopback
  is `127.0.0.1`, so a site containing it would contain every machine, and an
  `OK` there would report a comparison that never happened. `init` now prints one
  line naming the loopback node, `doctor` reports `SKIP` with the loopback as the
  reason (also when a `site:` was declared — unconfirmed, not contradicted), and
  both install guides state it.

- **The proxy did not start on Python 3.9.** FastAPI evaluates the annotations of
  a route handler when it builds the app, and `minutes: float | None` raises
  `TypeError: unsupported operand type(s) for |` there — every module imported
  cleanly, so neither an import check nor `--check` could see it. The annotation
  is `Optional[float]` now, guarded by a static test that runs everywhere.
- A test read the operator's real `~/.ripple/maintenance.yaml` and failed on the
  day a node was taken out of the pool, for reasons unrelated to the code under
  test. The harness keeps every operator store under `/tmp` again, with a guard
  test for all four paths.
- `ripple init --yes` ignored `$OMLX_API_KEY` and configured a read-limited node,
  then skipped its own test request.
- `ripple init` wrote the whole offered model list into `models:`. An empty
  allow-list means "everything this node offers"; a frozen list hides every model
  added to the node later, silently.
- `config.yaml.bak*` was not ignored, although a backup carries the same secrets
  as the file.
- **`tools/coldstart.sh` read a reasoning-only answer as a failure.** `max_tokens:
  16` was spent entirely on `reasoning_content`, so `content` came back empty and
  step 7 went red on a machine where the same model simply thought longer. The
  budget is 128 now and the extraction accepts `content` or `reasoning_content`,
  naming which one it used.
- **`tools/coldstart.sh` went red on `--no-key`,** which is a documented path.
  Measured: oMLX answers 401 on `/v1/models` without a key, so a read-limited node
  offers no model and there is nothing to complete with. That is a note now, not a
  failure; with a key an empty model list is still an error.
- **`tools/coldstart.sh` never proved doctor's `dashboard` and `completion`
  checks.** The only doctor run happened before the proxy started, so both were
  `SKIP` — the report said "green, including a real completion" without one ever
  having run. A second `ripple doctor` against the running proxy is step 8 now,
  and a red doctor stops the run.
