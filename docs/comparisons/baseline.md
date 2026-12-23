# RIPPLE — capability inventory

**Date:** Nov 20th, 2026
**Refreshed:** Dec 23rd, 2026 — figures and statements re-read from primary sources at main af8686b; the Nov 20 screening was not repeated.
**Scope:** RIPPLE at commit `af8686b` (2026-12-23, version `0.9.0`) — the reference column the other three documents are compared against: functional and non-functional requirements, non-goals, operational surface, what is distinctive, and the known limits. Everything below describes that snapshot.
**Question:** What does RIPPLE actually implement, with `file:line` evidence, and where is the evidence thin or absent?

Every `yes` below is backed by a `file:line` in this repository (commit `af8686b`, 2026-12-23, version `0.9.0`), by a config key or test name, or — where a line reference had already moved — by the name of the function or constant that carries the evidence. Where the evidence was a docstring claim rather than a test or a measurement, the maturity column says so.

Two notes on reading this table. First, the acceptance record and the live-run protocols are **part of this tree** — `docs/acceptance.md`, `docs/as5-live-*` and `docs/loading-state-live-*` are tracked; `docs/comparisons/` holds three sibling documents plus `factcheck.md`. Second, this inventory describes 0.9.0 at `af8686b`. Since 0.1.0 the major additions are utility routing (embeddings/rerank), arriving-turn migration, calibration and the ledger estimator, the quiet measurement window, cluster/site configuration, resident-size forecasts with SSD offload, and — in 0.9.0 — the prefill headroom forecast, `stream_seconds`/`maintenance_seconds`, the split line and per-request curve samples; the two 0.1.1 fixes (`prefer_resident` honoured, `/stats` counting `evict_idle`) are historical CHANGELOG entries (`CHANGELOG.md:1894-1912`).

## 1. Positioning

RIPPLE is an OpenAI-compatible HTTP proxy that sits in front of two or more **oMLX**
instances on one LAN and decides *which machine answers which conversation*, not which
machine answers which request. The unit of placement is the thread: a conversation is
bound to a node on its first turn and stays there, so the prefix cache stays warm — though
an existing thread **can be moved** when the measured gain beats the prefill
(`README.md:90-95`, `docs/manual-en.md:201-213`) — and the configured weight ratio (3:2 in
the reference deployment) emerges from placing *new* threads on whichever node is furthest
below its target share. Before dispatch it also refuses to choose a node whose memory would
evict a model another live thread is using, where a forecast exists: forecasts price
**`resident_size`**, not `estimated_size` (`ripple/hosts.py:3393-3409`,
`placement.py:330-362`), and the unprotected case (no ceiling or no size) is documented
(`README.md:121-138`). Utility calls (embeddings, rerank) are routed by load and residency
with no thread and no slot (`ripple/utility.py:32,47`, `proxy.py:4419-4478`). It is built
for one operator with a handful of Macs, a handful of agent clients (Hermes, opencode,
scripts) and models large enough that a wrong placement costs a 70-second reload. It is
explicitly **not** an auth gateway, not a scheduler with budgets or quotas, not a
multi-provider router, not a WAN/multi-site control plane, and not a model manager: it
speaks HTTP, needs no Thunderbolt, patches nothing, and passes client keys through rather
than owning identity (`docs/manual-en.md` §1, `docs/requirements.md` §4). Two qualifications:
it starts two operator-initiated loads itself — a calibration and the locked/pinned preload
(`docs/manual-en.md:29-36`); and it has an optional client key store with per-key model
allow-lists (`ripple/keys.py:1-15`, `config.example.yaml:223-231`), with `auth.enabled`
defaulting to `false` in code (`ripple/config.py:737`) while the shipped example sets `true`
(`config.example.yaml:224`).

## 2. Functional capability matrix

`NFA-1..NFA-8` are the non-functional requirements (§7). The `NZ-1..NZ-9` identifiers in
§4 are non-goals, not requirements — they are quoted verbatim in §3 instead of being
scored here.

| ID | Requirement (short) | Implemented? | Evidence | Maturity |
|---|---|---|---|---|
| FA-1 | Single external entry point; `POST /v1/chat/completions` with and without `stream`, and `POST /v1/rerank` (since #193) | yes | `PROXY_PATHS = ("v1/chat/completions", "v1/completions", "v1/embeddings", "v1/rerank")` at `ripple/proxy.py:692-693`; registered at `proxy.py:3432-3433`; `listen_host`/`listen_port` `config.example.yaml:11-12` | unchanged; tested indirectly by routing tests (`tests/conftest.py`, `tests/support.py`); live run in `docs/acceptance.md` (historical, AS-1..AS-13) |
| FA-2 | New thread → node with largest deficit; idle threads fade quadratically; atomic reservation; AND-hysteresis | yes | `_deficit()` `ripple/placement.py:506`; `imbalance()` `:728`; atomic reservation `proxy.py:4509` (`async with self._lock`); `_deficit` also sums `inflight + inflight_utility` (issue #282) | tested: `test_fa2_atomic_reservation_never_overshoots_one_host`, `test_fa2_idle_threads_fade_quadratically`, `test_fa2_hysteresis_needs_both_thresholds`; **9** FA-2-named tests in `tests/test_distribution.py` |
| FA-3 | Weights, `max_inflight`, `spill_threshold`, `thread_ttl_seconds` adjustable in YAML, no code change | yes | `config.example.yaml:29-32` (defaults), `:63` weight, `:113-125` affinity; parsed in `ripple/config.py` | tested: `test_fa3_weight_change_shifts_the_distribution` |
| FA-4 | Route only to nodes that offer the model; unknown model → 404 | yes | model map per host in the probe loop (`ripple/hosts.py`); `model_pinned` pinning in `placement.py`; 404 path `_error()` `proxy.py:5678` | tested: `test_as8_fa4_model_offered_by_one_host_is_pinned_there`, `test_fa4_unknown_model_is_rejected_with_404`; new `model_list_unavailable` reason (`reasons.py:59-61`) |
| FA-5 | `max_inflight` hard cap, `spill_threshold` soft cap; when all full, largest relative headroom instead of rejecting | yes | `_at_cap()` `placement.py:788`, `_admission_load()` `:768`, `choose()` `:794`; `max_inflight` resolves operator → node `scheduler.max_concurrent_requests` → 8 (`hosts.py:1772-1798`, CHANGELOG 0.7.0 `:202-224`) | tested: `test_fa5_spill_threshold_moves_new_thread_to_the_other_host` |
| FA-6 | Thread detection: header → fingerprint → prefix similarity; must survive context compression | yes, with a documented deviation | `_identify()` `proxy.py:5166`; header `key_for_family()` `registry.py:583`; `fingerprint()` `:403`; `best_prefix_match()` `:522`; `block_chain()` `:111`; `match_ratio` denominator is still the shorter side (`registry.py:442-464`) | tested: `test_fa6_compressed_conversation_keeps_its_binding`, `test_fa6_session_header_beats_the_fingerprint`, `test_fa6_unrelated_prompt_opens_a_new_thread` |
| FA-7 | Single short user message (< `affinity.min_prompt_tokens`) holds no slot, releases immediately | yes | `_is_ephemeral()` `proxy.py:5195`; `affinity.min_prompt_tokens` / `ephemeral_window_seconds` `config.example.yaml:120-125` | tested: `test_fa7_short_single_message_holds_no_slot_but_a_long_one_does`, `test_as4_twenty_short_requests_split_twelve_to_eight` |
| FA-8 | SSE passed chunk by chunk, no buffering | yes | `_stream()` `proxy.py:5299`; `x-ripple-*` headers set at `proxy.py:4988-4990` | tested: `test_fa8_streaming_arrives_chunk_by_chunk`, `test_fa8_streaming_request_is_a_single_upstream_call`; live AS-7 in `docs/acceptance.md` (historical) |
| FA-9 | No read timeout on running generations; only connect/write bounded | yes (thin) | `httpx.Timeout(connect=…, read=None, write=…)` `proxy.py:921-922`; key `proxy.connect_timeout_seconds` `config.example.yaml:267` | still no 15-min test; `test_as7_a_slow_stream_is_not_cut_off` (`tests/test_operation.py:47`) covers the stream side |
| FA-10 | Retry only before the first byte, max one attempt per node | yes | retry before the first byte, `tried` set and `len(tried) >= len(self.fleet.hosts)` at `proxy.py:4944`; `retry_other_node` log `:4967` | tested: `test_fa10_retry_on_5xx_before_the_first_byte`, `test_fa10_no_retry_after_the_response_started`, `test_fa10_no_retry_when_both_hosts_fail` |
| FA-11 | If the fallback node is down, everything goes to the remaining node | yes | `reason = "fallback"` at `proxy.py:4687` and `:4972`; `model_gone` is the new sibling when the node lost the weights (`proxy.py:4638-4690`) | tested: `test_fa11_as5_fallback_when_one_host_is_down` |
| FA-12 | Prefer a node where the model is already loaded | yes | `residency_tier()` `placement.py:330`; `prefer_resident` `config.py:295` (honoured since 0.1.1) | tested: `test_fa12_a_warm_node_beats_a_heavier_cold_one` + 4 more in `test_eviction.py`/`test_fa12_prefer_resident.py` |
| FA-13 | `/healthz` per host + global view; `/stats` counters | yes | `GET /healthz` `proxy.py:2185`, `healthz()` `:6071`; `/stats` `:2210`, `stats_payload()` `:6507`; `/healthz` now carries `capabilities`, `quiet`, `calibration`, `threads.load_keys`, `load`, `seed`, `warnings`, `fleet` overlay | no FA-13-named test; heavily exercised by `tests/test_dashboard.py` (506 tests) |
| FA-14 | Exactly one log line per request with reason, no prompt content, no keys | yes | `log_request()` `ripple/stats.py:743-793`; called at `proxy.py:4918, 4995, 5039, 5698`; fields include `client`, `key`, `thread_source`, `prompt_tokens`, `note`, `decision` | **changed:** now has dedicated tests — `test_request_log_on_writes_exactly_one_line_per_request` and `test_request_log_off_silences_the_lines_and_the_counters_keep_counting` (`tests/test_config.py:1535,1558`); the 0.1.0 "thin/no dedicated test" claim is false |
| FA-15 | Per-upstream key from config (`${VAR}` expanded), otherwise client key passed through; never logged | yes | `_client_key()` `proxy.py:796`; key store `ripple/keys.py:1-15`; `config.example.yaml:222-231`; auth can now be on | tested: `test_fa15_as10_keys_never_appear_in_stats_healthz_or_logs`, `test_fa15_client_key_is_passed_through_without_an_upstream_key`; note the auth tests in `tests/test_auth.py:47+` (renamed off `test_fa23_*` in #326) |
| FA-16 | `warmup_models` preloads models at start | **no** | `config.py:3415-3421`: `warmup … is not implemented (FA-16 is optional; NZ-4 forbids RIPPLE loading models)`; `warmup` accepted and inert (`hosts.py:4030-4036`) | still inert; locked/pinned preload (`proxy.py:1042` → `hosts.py:4039 request_preload`) and calibration load/unload (`backends.py:689-700`) are real load commands; README `:121-138` now says so (#326) |
| FA-18 | Never choose a node whose load would evict a model a live thread uses; tier hierarchy, 503 on conflict | yes | `residency_tier()` `placement.py:330-362`; tiers `TIER_RESIDENT/COLD/EVICT_IDLE/CONFLICT/NO_SLOT/FULL` `:67-72`; forecast uses `resident_size()` (`hosts.py:3434-3559`, `placement.py:330-362`); `preload_forecast()` `hosts.py:3560`; 503 conflict path in `choose()`/`_error()`; `hosts[].memory_pressure` (#203) feeds placement (`config.py:255`, `tests/test_memory_pressure.py`); **prefill headroom (#327)**: `prefill_reserve()` `placement.py:230`, `prefill_headroom()` `:288`, `prefill_veto()` `:309`, `Candidate.prefill` `:128`, 503 `prefill_headroom` from `choose()` (`_prefill_decision()` `:652`), `admit()` veto `:1750`, `PREFILL_BYTES_PER_TOKEN = 70_335` `:88` (13.97 GiB / 213,270 tokens, measured 2026-12-10) — the lock does not reach oMLX's prefill guard, this forecast does; covers the resident case only where the node reports `guard_enabled` and a ceiling | tested: `test_fa18_cold_load_goes_to_the_host_that_does_not_evict`, `test_fa18_pinned_model_blocks_the_host_with_503`, `test_fa18_active_thread_blocks_the_host_with_503`, `test_fa18_without_a_ceiling_there_is_no_forecast`, `tests/test_prefill_headroom.py` (10.12 fixture: 446.48 loaded, 459.84 target, 213,270 tokens → 13.97 GB reserve → host not chosen; both hosts full → 503 `prefill_headroom`; guard off → unchanged); AS-5b still stub-only (`docs/acceptance.md:21,49-53`) |
| FA-19 | Slots and deficit counted per model, not globally | yes | `slots()` `registry.py:880`; `weighted_slots()` `:899`; `slots_on_host()` `:884`; per-(host, model) accounting | tested: `test_fa19_when_every_slot_is_taken_an_idle_thread_gives_way`, `test_fa19_a_thread_with_a_request_in_flight_never_gives_up_its_slot` |
| FA-20 | `--check` validates config, probes upstreams, prints routing table, serves nothing | yes | `run_check()` `ripple/__main__.py:104`; `--check` flag `:302`; dispatches `asyncio.run(run_check(cfg))` `:324` | tests only indirect (`tests/test_cli.py:86` missing-config path); no FA-20-named test |
| FA-21 | 1:n host→address probing, same-subnet first, identity check, re-resolve on demand | yes | `resolve()` `ripple/hosts.py:1020`; identity is now `owner_hash` from `/admin/api/device-info` (`identity_seen`, `hosts.py:470-480,1547-1572`), cluster `node_id` is fallback/legacy; `identity_mismatch` `:987,1049-1051`; `addr_switch` `:1092-1093,1166-1167`; `--reinit`/`POST /reinit` `proxy.py:3425` | tested: `test_as11_fa21_unreachable_first_address_falls_back_to_the_second`, `test_as12_fa21_foreign_node_id_is_rejected`, `test_as13_reinit_keeps_thread_bindings` |
| FA-22 | Read-only dashboard at `/`, no build step, no CDN, reload every 2 s | yes, claim changed | route `/` `proxy.py:2156`; shell tabs `ripple/dashboard.py:234-252` (6 tabs: fleet/models/threads/history/ops/nodes); assets `ripple/static/dashboard.js` 379,780 B, `dashboard.css` 127,587 B; 16 i18n catalogues; `/glossary` route `proxy.py:2168` | tested structurally: `tests/test_dashboard.py:1007` (`test_the_page_carries_no_external_url`), `:1168` (`test_the_shell_carries_six_tabs_with_one_panel_each`); **no longer "3 write exceptions"**: manual `:594-596` names calibration, maintenance, model policy, padlock, replication, restart and the node tab as writes behind the admin key, plus quiet window, load keys, parameter table and keys; `read-only` is now an admin-mode chip (`manual-en.md:601-624`) |
| FA-23 | Backend adapter; capabilities probed against the live backend, missing ones visible, `residency` absent → eviction guard off | yes | `ALL_CAPABILITIES` `ripple/backends.py:21`; `probe_capabilities()` `:745`; `merge_capabilities()` `:840`; `eviction_guard` in `/healthz` `proxy.py:6372-6380` | tested: `test_fa23_openai_compatible_backend_switches_the_guard_off`, `test_fa23_mixed_fleet_reports_the_intersection_of_capabilities`; requirements FA-23 is the backend adapter (`requirements.md:1145`) |
| NFA-1 | TTFB overhead p50 < 5 ms, p95 < 20 ms over 100 requests | **no evidence** | no p50/p95 TTFB measurement in `docs/`; `docs/competitive-analysis.md:332` itself says "TTFB overhead (NFA-1) and RSS (NFA-2) have [not been measured]" | unmeasured; any competitor comparison on overhead is unsupported by this repo |
| NFA-2 | < 300 MB RSS under load | **no evidence** | same; no RSS figure in `docs/` | unmeasured |
| NFA-3 | No build step; start by command and by double-click | yes | `deploy/start-ripple.command`, `stop-ripple.command`, `verify-ripple.command`, `install-cli.command`; `pyproject.toml:47` console script `ripple` | cold-start report `docs/coldstart-report.md` (2026-11) still the strongest evidence |
| NFA-4 | Runs as a launchd service, starts after reboot | yes | `deploy/ai.ripple.plist`, `install-launchd.command`; supervision detection `proxy.py:496` (`supervision_state`) | coded + install script; no automated plist test |
| NFA-5 | Standard deps only (FastAPI, httpx, PyYAML, uvicorn) | yes | `requirements.txt` 4 runtime deps (`fastapi`, `uvicorn`, `httpx`, `PyYAML`); `pyproject.toml:30-35` | `tests/test_packaging.py`, `tests/test_py39.py` |
| NFA-6 | Tests run without oMLX and without a model | yes | `tests/conftest.py:1-138` stub upstreams; README snapshot at `README.md:41-44` (2,648 tests, 22.12.2026); actual 2,705 collected | measured; no CI badge |
| NFA-7 | No access from outside the LAN; bind address configurable | partial | `listen_host: 0.0.0.0` default `config.example.yaml:11`, override `--host` `__main__.py:306`; `auth.enabled` default false in code (`config.py:737`), example true (`config.example.yaml:224`) | deployment promise, not enforced |
| NFA-8 | Log rotation, no unbounded log | yes | `RotatingFileHandler(10 MB × 5)` `__main__.py:91-92`; `access_log=False` `:195`; `tests/test_logging.py` (5 tests) | tested |

### Capabilities added after 0.1.0 without an FA id

These are implemented and tested features that `docs/requirements.md` does not give an FA number. They are listed here rather than assigned invented IDs.

| Capability | Evidence | What it does |
|---|---|---|
| Utility routing (embeddings/rerank) | `ripple/utility.py:32,47`; `proxy.py:4419-4478`; `config.example.yaml:313-318`; `reasons.py:87-89`; `tests/test_issue193_utility.py` (6 tests), `tests/test_issue193_rerank.py` (6 tests) | No thread, no slot; own `max_inflight_utility`; share by requests or work (`dashboard.utility_share`) |
| Arriving-turn migration (#95) | `decide_migration()` `placement.py:2137`; `_price_move()` `:2028`; `MigrateConfig` `config.py:533-572`; `config.example.yaml:151-157`; `tests/test_migrate_acceptance.py` (6 tests), `tests/test_migrate_wire.py` | Moves a bound thread on an arriving turn when the priced gain beats the prefill, with noise band, return factor and per-thread budget |
| Prefill calibration tour (#291) | `ripple/prefill_tour.py`; `ripple calibrate --prefill` (`__main__.py`); routes `calibration_api.py:1329,1374,1382,1409`; `tests/test_prefill_tour.py` (26 tests) | Measures cold-prompt prefill across sizes and writes `load_keys … pp_tps` into `runtime.yaml` |
| Decode-curve calibration (`--curve`) | `ripple/curve.py`; `config.example.yaml:214-220`; `tests/test_calibration_curve.py`, `tests/test_curve.py`, `tests/test_issue290_curve.py` | Measures decode rate at several context levels and persists them to `curve.json` |
| Estimator | `ripple/estimator.py`; `placement.estimator` `config.example.yaml:165-179`; `tests/test_estimator.py` | Self-derives `pp_tps`/`tg_tps` from the ledger when no calibration exists |
| Quiet / measurement window (#281) | `ripple/quiet.py`; `ripple/quiet_cli.py`; routes `proxy.py:2413-2482`; `quiet_window` reason `proxy.py:1141`; `tests/test_quiet.py` (23 tests) | Refuses new work with 503 + `Retry-After` for a bounded window so a measurement is clean; admin/healthz/loopback exempt |
| Cluster / node roles / sites | `hosts[].cluster` `config.py:303`, `config.example.yaml:92-109`; `role` `config.example.yaml:60`; `sites:` `:43-48`; manual §6.7 `:2129-2200` | One model over two Macs is presented as one node/card; roles and site grouping |
| Locked/pinned preload (#119) | `proxy.py:1042` → `hosts.py:4039 request_preload`, `:4121 _preload_host`; manual §1 `:29-36` | Preloads a locked or pinned model as soon as its node is healthy |
| Model states / default-deny seed (#257) | `model_policy_state()` (`hosts.py`), `config.example.yaml:189-191`; manual §6.2 `:1791-1891`; `tests/test_issue257_states.py` | Four states `in_service`/`disabled`/`hidden`/`unlisted`, default-deny seed vs store |
| `memory_pressure` (#203) | `config.py:255`, CHANGELOG 0.3.0rc1 `:1061-1069`; `tests/test_memory_pressure.py` | Host-reported memory pressure feeds placement |
| Dashboard load ledger / periods / utility share | `dashboard.utility_share` `config.example.yaml:312-318`; `/healthz ?period=` `proxy.py:2185-2208`; manual §5.1 | Period selector 15m · 24h · 7d · 30d · since reset; fleet counters and utility share |
| Resident-size / SSD offload forecasts (#318/#319) | `resident_size()` `hosts.py:3393`; `_forecast()` `:3434`; `OFFLOAD_REFRESH_SECONDS=60` `hosts.py:131`; CHANGELOG 0.8.0 `:89-126`; `tests/test_resident_size.py` | Forecasts price `resident_size` and report `size_source` / `size_uncertain` |
| Client-gone watcher (#212), `max_tokens_default` | `proxy.py:_ClientGone` `:199`, `_client_gone()` `:5227`; `config.example.yaml:130-134`; status 499 | Cancels generation when the client disconnects; optional `max_tokens` insertion |
| Update check (`update:` block, `ripple update`) | `config.example.yaml:298-308`; `proxy.py:3442 _update_check`; `ripple/update.py` | Checks for a newer release and updates the service |
| Glossary page `/glossary` (16 languages, 50 terms) | `proxy.py:2168`; `ripple/glossary_page.py`; `docs/glossary.json` + 15 translations | Standalone glossary page in 16 languages |
| Prefill headroom forecast (#327) | `prefill_reserve()` `placement.py:230`, `prefill_headroom()` `:288`, `prefill_veto()` `:309`; `PREFILL_BYTES_PER_TOKEN = 70_335` `placement.py:88`; `Candidate.prefill`/`headroom_bytes`/`reserve_bytes` `placement.py:128-130`; 503 `prefill_headroom` `placement.py:652`; `admit()` veto `placement.py:1750`; `prefill_refusal()` `:659`; proxy fallback rule `proxy.py:4590-4593,4647-4671`; `tests/test_prefill_headroom.py` (14 tests); manual §6.2 `:1859-1873` | Prices the prompt's prefill before dispatch: a host whose `hard_threshold × ceiling − Σ resident_size` cannot hold `prompt_tokens × 70,335` B is vetoed; 503 `prefill_headroom` when no node fits; the proxy falls back only to a host that already holds the model with room, never to a cold start |
| `stream_seconds` per (host, model) bucket (#146) | `HostStats.sample_streams()` `host_stats.py:1289`; `HostCounters.add_stream_seconds()` `:796`; `MODEL_BUCKET_MAPS` `:230`, `MODEL_BUCKET_FIELD_NAMES` `:251`; `HostRuntime.stream_counts()` `hosts.py:2706`; `tests/test_stream_seconds.py` (12 tests) | Σ n·dt over the 2 s ticks (prefill + decode streams) in every `models_m`/`models_h` bucket; persists, resets and snapshots like the other counters |
| `maintenance_seconds`, silent-host fix (#330) | `HostCounters.add_maintenance()` `host_stats.py:779`; `HostStats.sample()` `host_stats.py:1241`, `_observed` drop `:1276-1278,1287`; `tests/test_maintenance.py` (11 tests) | Maintenance time is booked in `maintenance_seconds` and in `sampled_seconds`; a host that stopped answering is charged nothing after its last answer, so the five states plus maintenance add up to `sampled_seconds` |
| The split line (#331) | `/healthz → threads.split` `proxy.py:6455`, built by `_split_view()` `:5966`; manual §6.8 `:2201-2224`; `tests/test_issue331_split.py` (6 tests) | For the model with the most bound threads: `target {share, source}`, `weight_share`, `actual_share`, 24 h `work`, `tg_tps` + `tg_age_s`, `warm_ttft_s`; `null` where a value is missing; the dashboard shows the line |
| Per-request curve samples (#332) | `record_rate()` `hosts.py:2584`, `_record_request_sample()` `:2612`; `decode_mark()` `:2533`, `_tg_integral_before()` `:2511`; `TG_POINT_CAP = 512` `hosts.py:107`; `curve()` `hosts.py:2952`, `curve_weights()` `:3087`; `_request_curve()` `:3031`; `tests/test_issue332_curve.py` (13 tests) | A `tg` time integral per model; a request reads the mean decode streams over its own decode interval; `curve()`/`curve_weights()` read the request samples first, the ring's EMA buckets are the fallback |
| Curve fixes: ring, bounded store, incremental flush, PAV (#330) | `_ring_curve()` `hosts.py:3067`; `SAMPLE_CAP = 720` `curve.py:55`, `last_sample_at` `curve.py:88`; `_flush_curve()` `hosts.py:2822`, `points_since()` `:374`; `_curve_rate()` `placement.py:1246`, `_isotonic_totals()` `:1202` | The ring is read as it is; the store keeps at most 720 points per level; the flush sends only new 5 s buckets; `T(k) = k·rate(k)` is repaired by a sample-weighted PAV instead of a running maximum |
| LiteLLM in front — tested recipe (#328) | manual §7.5 `:2354-2461`; `docs/comparisons/litellm.md` §9 `:537` | Copy-paste LiteLLM config (timeout 600, `disable_cooldowns`, `num_retries: 0`, `forward_client_headers_to_llm_api`) measured with LiteLLM 1.115.0 |

## 3. Non-goals — verbatim from §4, with the consequence

Quoted from `docs/requirements.md:92-137`. The table after the quotes is this
inventory's addition: what the operator therefore has to bring themselves.

> - **NZ-1** No model splitting across machines (that remains reserved for the oMLX cluster).
> - **NZ-2** No models outside the shared two (DeepSeek-V4.1, Qwen3.5-9B). Other models are passed through, but not distributed.
> - **NZ-3** No copying/distributing of model files, no model management **as part of routing or on RIPPLE's own initiative**. The one exception is the operator-initiated replication job of the FA-22 third amendment: one model, one target, behind a confirmation dialog (`docs/replication.md`). Nothing is copied because a model is missing somewhere — only because an operator asked for it.
> - **NZ-4** No change to oMLX itself, no patches in the app bundle. The three
>   loads the balancer ever makes are API calls to oMLX, not changes to it, all
>   operator-initiated and admin-key protected: a calibration
>   (`POST /v1/models/{id}/load`), the preload of a locked or pinned model as soon
>   as its node is healthy (`docs/manual-en.md` §1, issue #119), and the reload
>   after a replication job (see the FA-22 amendment and `docs/loading-state.md`
>   §6.1).
>   **RIPPLE does not change oMLX, but it may place model files for the operator —
>   never on its own, never as part of routing.** That is the replication job
>   (FA-22 third amendment, `docs/replication.md`): it writes a model directory onto
>   another machine and then calls `POST /admin/api/reload` there, both on the
>   operator's explicit instruction and both inside a maintenance window it opened
>   itself.
> - **NZ-5** No request rewriting (prompt manipulation, rephrasing).
> - **NZ-6** No replacement for authentication: the balancer is not an auth gateway, it passes keys through.
> - **NZ-7** **No WAN/cross-site operation in version 1.** The balancer assumes a LAN with single-digit millisecond RTT. Globally distributed nodes are technically possible (it is HTTP), but they need things that are deliberately not built here: an encrypted tunnel (oMLX itself offers no TLS), a placement weighted by RTT and site, a site failure concept and one model copy per site. That is expansion stage M5, not part of acceptance.
> - **NZ-8** **Remote providers are expansion stage M6.** OpenRouter and comparable services are not a load-balancing target (§6.2, FA-23): no fixed capacity, no prefix cache, no memory to protect. They come into play exclusively via explicit policy (allow-list, overflow threshold, cost budget), **off** by default, and never as a silent fallback.
> - **NZ-9** **No automatic weight controller (`weight: auto`).** The share of new threads is the operator's `weight` or the measured `tg` target share of the `load_keys`; RIPPLE does not derive weights from the curves to equalise per-thread decode time. The second opinion on #146 (comment 5110) showed that the equal-time fixed point ignores TTFT, moves with N, and would fight the `load_keys` estimator and the migration's throughput criterion; the split line (#331) shows the deviation, the operator decides.

| Non-goal | What the user must bring themselves |
|---|---|
| NZ-1 | If one model does not fit a machine, this tool is the wrong layer; the oMLX cluster (JACCL/TB5) or another inference server is. RIPPLE distributes *requests*, never tensors. |
| NZ-2 | Only models offered by ≥2 nodes get a ratio at all. A single-offer model is pinned to its node (`model_pinned`), so "3:2" is a property of the shared subset only. |
| NZ-3 | Model provisioning stays manual (or `ripple init`-time). Calibration and the locked/pinned preload are **loads** — API calls, not copies — so they do not violate NZ-3; the one copy path is operator-triggered `rsync`/SSH replication, disabled by default (`config.example.yaml:239`). |
| NZ-4 | Anything oMLX-side — settings, profiles, patches, a real load/unload UI — is out of scope. Three load paths exist: calibration (`backends.py:689-700`), the locked/pinned preload (`proxy.py:1042` → `hosts.py:4039`, manual §1 `:29-36`), and replication — all admin-key gated, and requirements NZ-4 now names all three. Calibration also writes `~/.ripple/calibration.yaml` and `--curve` writes `curve.json`; the prefill tour writes `load_keys … pp_tps` into `runtime.yaml`. |
| NZ-5 | Prompt shaping, caching tricks, context pruning, guardrails: not here. RIPPLE forwards the body (minus hop-by-hop headers, `HOP_BY_HOP` at `proxy.py:694-696`). `placement.max_tokens_default` can insert `max_tokens` when set; default 0 = off (`config.example.yaml:130-134`). |
| NZ-6 | Identity, tenancy, spend limits, per-team quotas: none. `auth:` is an optional static key store (`ripple/keys.py`) with per-key model allow-lists and a loopback exemption — not OIDC, not RBAC, no budgets; code default is `false` (`config.py:737`) while the shipped example enables it (`config.example.yaml:224`). |
| NZ-7 | Cross-site/WAN operation: you supply the tunnel, the RTT-aware policy and the site-failure model. RIPPLE assumes single-digit-ms LAN RTT (`requirements.md:120`) and binds `0.0.0.0` by default. |
| NZ-8 | Cloud/OpenRouter overflow, cost budgets, allow-listed remote providers: not implemented. There is no second backend class for remote providers — `OpenAICompatibleBackend` (`backends.py:718`) is a local-API adapter that reports *fewer* capabilities, not a billing-aware remote target. |
| NZ-9 | No automatic weight controller: the operator sets `weight` (or the `load_keys` tg share applies); the split line (#331) shows the deviation, the operator decides. |

## 4. Operational surface

### Endpoints (52 registrations: 41 `@app` routes, 4 `PROXY_PATHS`, 7 calibration router routes)

`ripple/proxy.py` — public and proxied:

| Method | Path | Handler | Line | Purpose |
|---|---|---|---|---|
| GET | `/` | `dashboard` | 2156 | dashboard shell |
| GET | `/glossary` | `glossary` | 2168 | glossary page (16 languages) |
| GET | `/healthz` | `healthz` | 2185 | fleet/per-host state, capabilities, quiet, calibration, threads, load |
| GET | `/stats` | `stats` | 2210 | counters + thread snapshot + ledger + decisions |
| GET | `/config` | `config_view` | 3411 | effective config, secrets `set`/`none` |
| GET | `/v1/models` | `models` | 3418 | merged model list, key-filtered |
| POST | `/reinit` | `reinit` | 3425 | re-resolve host addresses |
| POST | `/v1/chat/completions` | `_make_handler` | 692, 3433 | proxied, thread-routed |
| POST | `/v1/completions` | `_make_handler` | 692, 3433 | proxied |
| POST | `/v1/embeddings` | `_make_handler` | 692, 3433 | proxied, utility |
| POST | `/v1/rerank` | `_make_handler` | 692, 3433 | proxied, utility (since #193) |

`ripple/proxy.py` — keys, threads, ledger:

| Method | Path | Handler | Line | Purpose |
|---|---|---|---|---|
| GET | `/keys` | `keys_page` | 2293 | key admin page |
| GET | `/admin/keys` | `keys_list` | 2299 | list keys |
| POST | `/admin/keys` | `keys_create` | 2307 | create key |
| POST | `/admin/keys/{name}/{action}` | `keys_action` | 2332 | enable/disable/rotate key |
| POST | `/admin/stats/reset` | `stats_reset` | 2214 | reset per-host ledger |
| DELETE | `/admin/threads/{key}` | `thread_delete` | 2244 | drop one thread binding |

`ripple/proxy.py` — admin nodes, policy, operations:

| Method | Path | Handler | Line | Purpose |
|---|---|---|---|---|
| GET | `/admin/nodes/{name}/maintenance` | `maintenance_get` | 2357 | read maintenance windows |
| POST | `/admin/nodes/{name}/maintenance` | `maintenance_set` | 2368 | open/update window |
| DELETE | `/admin/nodes/{name}/maintenance` | `maintenance_clear` | 2396 | clear window |
| GET | `/admin/quiet` | `quiet_get` | 2413 | read measurement window |
| POST | `/admin/quiet` | `quiet_open` | 2421 | open quiet window |
| DELETE | `/admin/quiet` | `quiet_close` | 2482 | close quiet window |
| POST | `/admin/nodes` | `nodes_add` | 2519 | add overlay node |
| POST | `/admin/discover` | `nodes_discover` | 2640 | probe a candidate node |
| DELETE | `/admin/nodes/{name}` | `nodes_delete` | 2695 | drain then remove overlay node |
| POST | `/admin/nodes/{name}/disable` | `nodes_disable` | 2745 | drain out of pool |
| POST | `/admin/nodes/{name}/enable` | `nodes_enable` | 2783 | back into pool |
| GET | `/admin/load_keys` | `load_keys_get` | 2831 | read pp/tg rates + curves |
| POST | `/admin/nodes/{name}/load_keys` | `load_keys_set` | 2851 | set `pp_tps`/`tg_tps`/`pp_curve` |
| DELETE | `/admin/nodes/{name}/load_keys` | `load_keys_clear` | 2895 | clear rates |
| GET | `/admin/nodes/{name}/models` | `models_policy_get` | 2918 | per-(host, model) policy |
| POST | `/admin/nodes/{name}/models/{model:path}` | `models_policy_set` | 2929 | set state (`in_service`/`disabled`/`hidden`/`unlisted`) |
| DELETE | `/admin/nodes/{name}/models/{model:path}` | `models_policy_clear` | 2962 | drop rule, back to seed |
| GET | `/admin/models` | `models_lock_get` | 2983 | model locks |
| POST | `/admin/models/{model:path}/lock` | `model_lock` | 2990 | lock model |
| DELETE | `/admin/models/{model:path}/lock` | `model_unlock` | 3044 | unlock |
| GET | `/admin/restart` | `restart_get` | 3077 | restart state |
| POST | `/admin/restart` | `restart_post` | 3084 | supervised restart |
| GET | `/admin/replication/plan` | `replication_plan_view` | 3152 | replication plan |
| POST | `/admin/nodes/{name}/replicate` | `replicate` | 3164 | start model copy |
| GET | `/admin/nodes/{name}/replication` | `replication_view` | 3237 | copy progress |
| DELETE | `/admin/nodes/{name}/replication` | `replication_cancel` | 3263 | cancel copy |
| PATCH | `/admin/config/{section}` | `config_patch` | 3308 | runtime policy edit (overlay) |
| DELETE | `/admin/config/{section}` | `config_delete` | 3378 | reset policy edit |

`ripple/calibration_api.py` (`@router.*`, mounted at `proxy.py:2355`):

| Method | Path | Handler | Line | Purpose |
|---|---|---|---|---|
| POST | `/admin/nodes/{name}/calibrate` | `calibrate` | 1038 | load/curve/both calibration |
| POST | `/admin/nodes/{name}/calibrate/cancel` | `cancel` | 1211 | cancel sweep |
| GET | `/admin/nodes/{name}/calibration` | `calibration` | 1256 | calibration state/plan |
| POST | `/admin/prefill-tour` | `prefill_tour_start` | 1329 | start prefill tour |
| GET | `/admin/prefill-tour` | `prefill_tour_state` | 1374 | tour state |
| POST | `/admin/calibration/decline` | `calibration_decline` | 1382 | decline an offer |
| DELETE | `/admin/calibration/decline` | `calibration_allow` | 1409 | undo decline |

### Headers

- **In:** `X-Session-Id` (name configurable via `affinity.header`, `config.example.yaml:114`); `Authorization: Bearer …` — client key when auth is enabled, otherwise passed upstream; `X-Forwarded-For` believed only from `proxy.trusted_proxies` (`config.example.yaml:270-273`; `client_address()` `proxy.py:5060`, `_trusted()` `:5082`).
- **Out:** `x-ripple-host`, `x-ripple-reason`, `x-ripple-thread` (third only when a slot is involved) — set at `proxy.py:4988-4990`. A `quiet_window` refusal sets `x-ripple-reason: quiet_window` plus `Retry-After` (`proxy.py:1141`).
- **Reason values:** `ripple/reasons.py` declares **34** tokens in three groups:
  - `ROUTING_REASONS` (`reasons.py:40-90`): `thread`, `new_thread`, `one_shot`, `ephemeral`, `fallback`, `no_candidate`, `no_healthy_host`, `unknown_model`, `model_list_unavailable`, `slot_evict`, `cold_load`, `evict_idle`, `resident`, `conflict`, `model_locked`, `prefill_headroom`, `model_pinned`, `degraded_host`, `model_gone`, `utility`.
  - `MIGRATION_REASONS` (`:93-121`): `moved`, `rebind`, `no_headroom`, `no_repayment`, `delta_non_positive`, `cost_exceeds_ttl`, `gain_below_band`, `cooldown`, `pinned`, `budget`, `batch_no_rebind`.
  - `REFUSAL_REASONS` (`:124-133`): `model_disabled`, `model_hidden`, `error`.
  - Plus `quiet_window` (`proxy.py:1141`, outside the History vocabulary, `manual-en.md:2320-2322`).
  - `LOG_ONLY_REASONS` (`reasons.py:151-162`): `ok`, `measuring`, `price_unknown`, `min_gain`, `cost_not_repaid`, `no_target`, `no_curve`, `disabled`, `in_flight`, `too_recent`.
  - Note: `reasons.py:30-34` says `rebind` and `resident` are declared but no longer written by current code.

### Config keys (`config.example.yaml`, 338 lines)

`listen_host` (`:11`), `listen_port` (`:12`), `log_level` (`:13`), `log_file` (`:14`); `defaults` (`:17-32`: `backend`, `api_key_file`, commented `api_key`, `max_inflight`; `max_threads`, `spill_threshold`, `hard_threshold`, `prefer_resident`); `sites[]` (`:43-48`: `id`, `name`, `networks[]`); `hosts[]` (`:50-109`: `name`, `node_id`, `role`, `site`, `weight`, `addresses[]`, `models[]`; commented `warmup`, `replication` (`address[]`, `ssh_user`, `model_roots[]`), `cluster` + per-address `node_id`; comments mention `tg_tps`/`pp_tps`; **parsed but not in the example:** `hosts[].max_inflight_utility`, `hosts[].memory_pressure` (`config.py:246,255`), `hosts[].max_inflight` (defaults only)); `affinity` (`:113-125`: `header`, `ttl_seconds`, `batch_ttl_seconds`, `prefix_chars`, `match_threshold`, `min_prompt_tokens`, `ephemeral_window_seconds`); `placement` (`:128-220`: `binding_strategy`, `max_tokens_default`, `balance_abs_threshold`, `balance_rel_threshold`, `thread_decay_seconds`, `rebind.*` (`enabled`, `min_idle_seconds`, `per_thread_cooldown_seconds`, `max_per_hour`, `safety_factor`, `min_gain_seconds`, `assumed_completion_tokens`, `default_pp_tps`), `migrate.probe_cooldown_seconds`, `prefill_bias.*` (`enabled`, `slot_seconds`, `max_slots`, `min_prompt_tokens`), `estimator.*` (`enabled`, `interval_seconds`, `window_seconds`, `min_minutes`, `quantile`, `write_seconds`, `write_share`), `flap_guard_failures`, `maintenance_file`, `model_policy_file`, `quiet_file`, `quiet_max_minutes`, `loading.*` (`enabled`, `safety_factor`, `max_seconds`, `calibration_file`, `samples`), `curve_file`, `curve.*` (`levels`, `samples_per_level`, `prompt_tokens`, `max_tokens`); **parsed but not in the example:** `placement.optimizer.*` (`config.py:475-495`, manual §4.4), the other `placement.migrate.*` keys (`band_samples`, `return_factor`, `max_moves_per_thread`, `window_seconds`, `config.py:533-572`)); `auth` (`:223-231`: `enabled`, `keys_file`, `admin_key`, `allow_loopback`; code also `admin_key_file`, `config.py:740`); `replication` (`:238-258`: `enabled`, `admin_key`, `ssh_command`, `rsync_command`, `ssh_user`, `model_roots`, `free_space_factor`, `copy_timeout_seconds`, `settings_exclude`, `verify_settings`); `discovery` (`:261-263`: `interval_seconds`, `timeout_seconds`); `proxy` (`:266-273`: `connect_timeout_seconds`, `retry_other_node`, `request_log`, `trusted_proxies`); `stats` (`:280-284`: `file`, `persist`, `flush_seconds`); `update` (`:298-308`: `check`, `url`, `timeout_seconds`, `interval_hours`); `dashboard` (`:312-318`: `utility_share`); `fleet` (`:330-337`: `file`, `persist`, `drain_seconds`, `drain_poll_seconds`).

Runtime state lives under `~/.ripple/` — ten files, all overridable (`ripple/config.py`; `init --home-dir` writes them under that home, `ripple/init.py:1490-1500`): `config.yaml` (hand-written baseline, `init.py:1833`; never rewritten by RIPPLE), `secrets.yaml` (credentials referenced as `file#section.key`, `init.py:1431`; mode 0600), `keys.yaml` (client key store, `config.py:738`; `init.py:1835`), `maintenance.yaml` (`config.py:797`), `models.yaml` (`config.py:801`), `quiet.yaml` (measurement window end stamp, `config.py:806`; `ripple/quiet.py:1-25`), `curve.json` (persisted decode-curve levels, `config.py:811`; `ripple/curve.py:39`), `calibration.yaml` (load calibration samples, `config.py:610`), `host_stats.json` (per-host ledger, `config.py:834`), `runtime.yaml` (fleet/overlay + load keys, `config.py:916`; legacy `fleet.yaml` adopted if present `:2504`).

### Dashboard (`ripple/dashboard.py`, `ripple/static/`)

Six hash-routed tabs (`#fleet`, `#models`, `#threads`, `#history`, `#ops`, `#nodes`; `ripple/dashboard.py:234-252`; `tests/test_dashboard.py:1168`). Assets are local — `ripple/static/dashboard.js` 379,780 B (370.9 KiB), `dashboard.css` 127,587 B (124.6 KiB), shipped fonts, no CDN, no framework, no build step (`tests/test_dashboard.py:1007`). UI text comes from 16 catalogues (`ripple/static/i18n/*.json`: cs, de, el, en, es, fr, hr, hu, it, pl, pt, ru, sk, sl, tr, zh); the separate `/glossary` page carries 50 terms × 16 languages (`docs/glossary.json` + 15 translations). New surfaces since 0.1.0: load ledger with period selector `15m · 24h · 7d · 30d · seit Reset` (CHANGELOG 0.6.0 `:577-584`), fleet counters block, utility share key, seven-level model ladder (CHANGELOG 0.5.0 `:667-680`), quiet window panel, load-key/parameter editing, and a `read-only`/`admin` chip (`manual-en.md:601-624`).

### CLI

- `ripple` (or `python -m ripple`) — run the proxy; flags `-c/--config`, `--check`, `--reinit`, `--host`, `--port`, `--log-level`, `--version` (`__main__.py:302-309`).
- Service words: `ripple` (start/report), `status`, `shutdown` (`-perm` removes the launchd job), `restart`, `update`; `-perm` (autostart ON).
- `ripple init` — `--yes`, `--force`, `--port`, `--host URL` (repeatable), `--omlx-key`, `--home-dir`, `--config`, `--name`, `--site-name`, `--site-networks`, `--no-check`, `--no-tour`.
- `ripple discover` — `--address` (repeatable), `--scan CIDR` (repeatable), `--port`, `--timeout`, `--concurrency`, `--omlx-key`, `--json`.
- `ripple doctor` — `-c/--config`, `--url`, `--json`, `--timeout`; 21 distinct check names, 27 rows on the local two-host config (`ripple doctor --json`, 2026-12-23).
- `ripple calibrate` — `-c/--config`, `--url`, `--curve | --load | --both | --prefill`, `--node NAME` (repeatable), `--allow-load`, `--deadline SECONDS`, `--dry-run`, `--force`.
- `ripple quiet [open|close|status]` — `-c/--config`, `--base-url`; `open`: `--minutes N`, `--key NAME` (repeatable), `--all`, `--reason TEXT`. Exit codes 0/3/2.
- Console script `ripple = "ripple.__main__:main"` (`pyproject.toml:47`); launchd via `deploy/install-launchd.command`.

### Logging

One line per request through `log_request()` (`ripple/stats.py:743-793`): `model`, `host`, `reason`, `client`, `key` (name only), `thread`, `thread_source` (`sid`/`fp`/`sid+fp`), `prompt_chars`, `prompt_tokens`, `duration_ms`, `status`, optional `note` and `decision`; never prompt content or key values. Gated by `proxy.request_log` (`stats.py:749-755`, `config.example.yaml:269`). Rotating file handler 10 MB × 5 (`__main__.py:91-92`), `access_log=False` and `timeout_graceful_shutdown=STOP_GRACE_SECONDS` (15 s) at `__main__.py:195-196`, `ripple/service.py:553`. Call sites: `proxy.py:4918, 4995, 5039, 5698`.

## 5. What is genuinely distinctive

1. **Residency-aware admission that reproduces the backend's own arithmetic.** `residency_tier()` `placement.py:330-362`; the forecast now prices **`resident_size`** (`hosts.py:3393-3559`), with `size_source` (`runtime`/`offload`/`estimate`/`unknown`) and `size_uncertain` on `/healthz` (CHANGELOG 0.8.0 `:89-113`). Example moved: 443.0 GB checkpoint / 230.1 GB resident admitted on a 263.9 GB ceiling (CHANGELOG `:120-123`); the old 422.5 vs 402.6 remains at `requirements.md:920`. Olla eviction evidence: [docs/olla-evaluation.md](../olla-evaluation.md).
2. **Thread identity that survives context compression.** `_identify()` `proxy.py:5166`; three-tier detection; `block_chain()` `registry.py:111`; `key_for_family()` `:583`; `match_ratio()` `:442` with the denominator deviation still documented at `:447-455`; tests `test_fa6_compressed_conversation_keeps_its_binding`, `test_fa6_session_header_beats_the_fingerprint`.
3. **Idle-decay weighted deficit (quadratic, not linear).** `_deficit()` `placement.py:506` weights a thread `(1 − idle/thread_decay_seconds)²`; `weighted_slots()` `registry.py:899`; `test_fa2_idle_threads_fade_quadratically`; plus the `inflight + inflight_utility` load term (issue #282, CHANGELOG 0.7.0 `:466-476`).
4. **Rebind priced in seconds against measured prefill and decode rates — now expanded.** `plan_rebind()` `placement.py:1444`, `_delta_total()` `:1407`, `decide_migration()` `:2137`, `_price_move()` `:2028`, `_band_seconds()` `:1919`, `_turns_left()` `:1950`; arriving-turn migration amortises over expected remaining turns (`requirements.md:500-662`), headroom gate `no_headroom` (#246), return factor 2.0, per-thread pin `max_moves_per_thread: 2`, prefill size curve (`pp_curve`, CHANGELOG 0.7.0 `:186-200`), prefill probe at 8,000 tokens (`proxy.py:127 PP_PROBE_TOKENS = 8000`), tour and estimator.
5. **Capability probing that disarms requirements visibly.** `backends.py:21 ALL_CAPABILITIES`, `:745 probe_capabilities`, `:840 merge_capabilities`; `eviction_guard` `proxy.py:6379`; tests `test_fa23_openai_compatible_backend_switches_the_guard_off`, `test_fa23_mixed_fleet_reports_the_intersection_of_capabilities`.
6. **Address is transport, identity is the machine — identity is now `owner_hash`.** From `/admin/api/device-info` (`hosts.py:470-480,1547-1572`, CHANGELOG 0.7.0 `:317-339`), with cluster `node_id` as fallback and `identity_seen` in `/healthz`; `resolve()` `hosts.py:1020`; `addr_switch` `:1092-1093,1166-1167`; tests `test_as11_fa21_*`, `test_as12_fa21_*`, `test_as13_reinit_keeps_thread_bindings`.
7. **Per-model accounting and operator policy.** `slots()` `registry.py:880`, `slots_on_host()` `:884`; four-state policy `in_service`/`disabled`/`hidden`/`unlisted` with default-deny seed (`requirements.md:176-211`, manual §6.2 `:1791`); locks, maintenance; `~/.ripple/models.yaml`.
8. **A no-build, offline, 16-language dashboard.** True, but the numbers changed: 6 tabs, 380 kB JS / 128 kB CSS, 16 catalogues, `/glossary` 50 terms × 16; DOM tests `tests/test_dashboard.py` (506 tests). "Read-only except three writes" is no longer accurate: manual `:594-596` lists calibration, maintenance, model policy, padlock, replication, restart, node tab; plus quiet, load keys, parameters.

Candidates added since 0.1.0, code-supported only:

9. **Utility routing with a separate budget.** Embedding/rerank hold no thread or slot, own `max_inflight_utility`, share by requests or tokens (`proxy.py:4419-4478`, `config.example.yaml:313-318`, `utility.py:32,47`).
10. **Arriving-turn migration with amortisation, measured noise band, return factor and per-thread pin** (`placement.py:2137`, `config.py:533-572`, `tests/test_migrate_acceptance.py`).
11. **Measurement window (`ripple quiet`).** File with an end stamp, 503 `quiet_window` + `Retry-After`, admin/healthz/loopback exempt (`ripple/quiet.py`, `proxy.py:2413-2482`, `tests/test_quiet.py`).
12. **Cluster as one node.** `cluster: true`, one card/capacity, per-address `node_id` (`config.example.yaml:92-109`, manual §6.7).
13. **A prefill headroom forecast before dispatch.** `prefill_reserve()`/`prefill_headroom()`/`prefill_veto()` `placement.py:230,288,309`; `PREFILL_BYTES_PER_TOKEN = 70_335` `placement.py:88`; 503 `prefill_headroom` `placement.py:652`; `admit()` veto `placement.py:1750`; the proxy falls back only to a host that already holds the model with room (`proxy.py:4647-4671`).

## 6. Known limits and rough edges

**From the docs' own admissions**

- **"What the weighting cannot do"** (`README.md:140-153`): single-offer models go 100 %; the cold-load paragraph now says `warmup` is accepted and inert, warning at startup, and that a locked or pinned model is preloaded (manual §1 `:29-36`); the eviction guard needs `resident_size` and `final_ceiling` (fixed in #326).
- **"Where it does not help"** (`docs/manual-en.md:503-528`): one client/one thread; a very long context; a node that never ran the model is invisible; no idle thread; "it does not make a single request faster."
- **Single point of failure, by design** (RB-2, `requirements.md:1175-1176`); documented emergency path RB-1 (`requirements.md:1173-1174`). No HA, no shared state.
- **No persistence of routing state** — still true for thread bindings (in memory); `curve.json` now persists measured levels and `runtime.yaml` persists the overlay; the tachograph ring is still one hour in memory (`requirements.md:1117-1118`).
- **Warmup is advertised but inert.** `config.py:3415-3421`; README/example say so (`README.md:144-148`, `config.example.yaml:70-71`); RIPPLE issues loads for calibration and the locked/pinned preload, and the README now says so (`README.md:121-138`, fixed in #326).
- **The `match_ratio` denominator deviates from the spec.** `registry.py:442-464` (unchanged); header path uses `block_chain` instead.
- **"Read-only dashboard" is now an admin-mode chip** (`manual-en.md:601-624`). Writes behind the admin key: calibration, maintenance, model policy, padlock, replication, restart, node tab (`manual-en.md:594-596`), plus quiet window, load keys, parameters.
- **Auth is optional.** Code default `false` (`config.py:737`), shipped example `true` (`config.example.yaml:224`); `admin_key: "CHANGE-ME"` example still at `config.example.yaml:226`; measurement history `keys.py:1-15`.
- **AS-5b was never run live** — still stub-only (`docs/acceptance.md:21,47-53`).
- **`docs/acceptance.md` is historical evidence** — Nov 2026, maps AS-1..AS-13 (39 passed / 261 passed notes at `:4,156`); it does not cover migration, utility routing, quiet or cluster.
- **RB-6: the 3:2 weights are a specification, not a measurement** (`requirements.md:1184-1185`); but `docs/measurements.md` and `docs/concurrency.md` now carry measured curves, and AS-6 numbers exist in `tools/as6/results` (23 files).
- **LAN-only, single-digit-ms RTT assumed** (NZ-7); `listen_host: 0.0.0.0` default (`config.example.yaml:11`).

**Rough edges visible in the code**

- 36 modules / 37,593 LOC of production Python; largest files: `proxy.py` 6,576; `hosts.py` 4,494; `config.py` 3,465; `init.py` 2,086; `placement.py` 2,334; `doctor.py` 1,880; `host_stats.py` 1,797. The surface-to-core ratio grew (dashboard, keys, init, doctor, replication, calibration).
- Hand-tuned constants still: `balance_abs_threshold: 1` (`config.example.yaml:135`), `thread_decay_seconds: 300` (`:137`), `safety_factor: 1.5` (`:145`), `min_gain_seconds: 2.0` (`:146`), `prefill_bias.slot_seconds: 60.0` (`:161`), `flap_guard_failures: 3` (`:184`), `PP_PROBE_TOKENS = 8000` (`proxy.py:127`), `COLD_PP_CACHE_RATIO = 0.02` / `COLD_PP_MIN_TOKENS = 256` (`host_stats.py:133-134`), `STOP_GRACE_SECONDS = 15` (`service.py:553`), `OFFLOAD_REFRESH_SECONDS = 60.0` (`hosts.py:131`).
- Two hourly budgets still separate (`rebind.max_per_hour: 4` `config.example.yaml:143`; `optimizer.max_moves_per_hour` manual §4.4 `:482`), plus a new per-thread move budget (`migrate.max_moves_per_thread: 2`).
- German/English mixed comments still; docs English-first.
- **Test coverage per requirement:** named tests exist for FA-2 (9), FA-3 (1), FA-4 (4), FA-5 (1), FA-6 (3), FA-7 (1), FA-8 (4), FA-10 (3), FA-11 (1), FA-12 (5), FA-15 (2), FA-18 (4), FA-19 (2), FA-21 (3), FA-23 (2). **No FA-named test** for FA-1, FA-9, FA-13, FA-14 (but now dedicated log tests in `tests/test_config.py:1535,1558`), FA-16 (not implemented), FA-20, FA-22 (DOM-structure tests), NFA-1..8.
- **README load sentences fixed in #326.** `README.md:121-138` now says RIPPLE starts two loads itself (calibration, locked/pinned preload), that `warmup` is inert and warns at startup, and the guard names `resident_size`; `README.md:144-148` no longer claims `ripple config` warns.
- **Distribution:** `ripple-proxy` package (import package `ripple`), console script `ripple = "ripple.__main__:main"` (`pyproject.toml:6,46-47`); **no PyInstaller configuration exists at `af8686b`** (`grep -ri pyinstaller` only hits `baseline.md`; `ripple/build.py:1-14` reports the git commit). The 0.1.0 baseline's "PyInstaller build" claim is unsupported.

## 7. Maturity signals

| Signal | Value | Source |
|---|---|---|
| Version | `0.9.0` | `ripple/__init__.py:5`; `CHANGELOG.md:6` |
| Last commit | `af8686b` — "release: 0.9.0, prefill headroom, stream_seconds, the split line, per-request samples", 2026-12-23 13:39:25 +0100 | `git log -1` |
| History | 1,221 commits; 18 tags (`v0.1.0`…`v0.8.0`; no `v0.9.0` tag exists at this commit) | `git rev-list --count HEAD`; `git tag` |
| Tests | 2,705 collected; 2,531 `def test_` in 108 files; full suite 2,703 passed, 2 skipped, 445.66 s on `af8686b` (23.12.2026); README still records the older snapshot 2,648 passed, 0 skipped, 437.63 s (`python -m pytest -q`, 22.12.2026, main e6e1524) | `pytest --collect-only -q`; `README.md:41-44` |
| Test independence | stub upstreams, no oMLX, no model, no network | `tests/conftest.py:1-138` |
| Licence | MIT | `LICENSE:1-3`; `pyproject.toml:10` |
| Distribution | `ripple-proxy` package (import package `ripple`), console script `ripple`; no PyInstaller build found | `pyproject.toml:6,46-47`; `ripple/build.py:1-14` |
| Measured reports | `docs/measurements.md` (818 lines), `docs/coldstart-report.md`, `docs/olla-evaluation.md`, `docs/acceptance.md` (394 lines), `docs/as5-live-2026-11-14*.md` (2) + `2026-11-15.md`, `docs/loading-state-live-2026-11-15.md`, `docs/concurrency.md`, `docs/agent-load-split.md` | `docs/` |
| Benchmarks in tree | `tools/as6_bench.py`, `tools/prefill_bench.py`, `tools/load_report.py`, `tools/concurrency_report.py`, `tools/concurrency_series.py`, `tools/soak_sample.py`, `tools/trace_migrate.py`, `tools/as5_live.py`, `tools/mockup_snapshot.py`, `tools/pdf_manual.py`; 23 JSON in `tools/as6/results/` | `ls tools/*.py` |
| Documentation | 45 `.md` in `docs/`; manual 3,464 lines, 10 chapters + troubleshooting; install EN/DE; glossary 50 terms × 16 languages; 13 handover docs; `docs/comparisons/` has 5 files | `docs/` |
| CI | none (no `.github/workflows`; only `.github/ISSUE_TEMPLATE`) | `ls -la .github` |

---

Part of the competitive analysis: [docs/competitive-analysis.md](../competitive-analysis.md). Licence of this text: MIT, like the project.
