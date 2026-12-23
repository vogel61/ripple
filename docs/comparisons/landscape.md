# Open-source landscape

**Date:** Nov 20th, 2026
**Refreshed:** Dec 21st, 2026 — figures and statements re-read from primary sources; the Nov 20 screening was not repeated.
**Scope:** open-source projects that could replace or compete with RIPPLE — an OpenAI-compatible proxy for a small, heterogeneous fleet of Apple-Silicon inference nodes (oMLX/MLX), where models are huge and resident (300–450 GB) and the hard problems are thread affinity, weighted distribution (3:2), residency-aware placement and eviction protection.
**Question:** Which open-source project already solves that problem, and what exactly is missing from each of the ones that come close?

Every star count, licence and date below was read from the GitHub REST API on that day and re-read on Dec 21st, 2026 (see §1 and §11).

---

## 1. Method

**Tooling.** No third-party software was installed and no inference node was touched. Data came from
`gh api` (authenticated as `vogel61`), which returns the same fields the repo page shows:
`stargazers_count`, `license.spdx_id`, `language`, `pushed_at`, `archived`, `releases/latest`,
`commits?per_page=1`. READMEs were pulled raw (`repos/{owner}/{repo}/readme`,
`Accept: application/vnd.github.raw`) and searched locally for the feature words that matter here
(`sticky`, `weight`, `evict`, `unload`, `resident`, `prefix cache`, `mlx`, `dashboard`). Documentation
pages were read only where a README made a claim that needed checking (SMG routing docs, LocalAI
distributed mode, LocalAI P2P).

**Search queries (24, `sort=stars`, 30 results each).**

| # | Query | # | Query |
|---|---|---|---|
| 1 | `openai-compatible proxy load balancer` | 13 | `omlx` |
| 2 | `llm inference gateway` | 14 | `mlx cluster inference` |
| 3 | `llm gateway proxy` | 15 | `ollama multi node` |
| 4 | `model router llm` | 16 | `model residency routing` |
| 5 | `mlx distributed` | 17 | `llm proxy sticky session` |
| 6 | `distributed inference cluster` | 18 | `apple silicon inference cluster` |
| 7 | `ollama load balancer` | 19 | `openai compatible router weights` |
| 8 | `kv cache aware routing` | 20 | `llm eviction model swap` |
| 9 | `inference scheduler` | 21 | `gpu pool llm router` |
| 10 | `llm serving router` | 22 | `distributed ollama` |
| 11 | `openai proxy` | 23 | `local llm cluster proxy` |
| 12 | `multi-model server apple silicon` | 24 | `inference gateway mlx` |

**Volume.** 435 unique repositories screened from the 24 searches, plus 47 repositories opened
individually (`/repos/{owner}/{repo}`) for exact release and commit dates. 30 READMEs fetched and
searched for the feature words above. 4 documentation pages read in full.

**Inclusion criteria.**

1. A separate process/service that accepts OpenAI-shaped HTTP and forwards it to one or more
   *other* inference servers (an engine that only serves its own models is not a candidate — it can
   only ever be a backend).
2. More than one backend supported, documented, and configurable without writing code.
3. OSI-approved licence and a public repository.
4. Maintained: a commit within the last 12 months. Anything older appears only in §10, with the
   reason.
5. Relevance to at least one of: small non-Kubernetes fleet, Apple-Silicon/MLX backends, thread
   stickiness, residency/eviction semantics, weighted distribution.

**Strictness rules used in the table.**

- **Residency-aware** = the router reads *which model is currently loaded in which backend's memory*
  and uses that as a routing input. Prefix-cache affinity is **not** residency: a prefix hit says
  nothing about whether the model is loaded, only about KV blocks.
- **Eviction guard** = the router refuses, queues or moves a request rather than let a backend unload
  a model that another client is using.
- **Weighted distribution** = a configurable weight across backends that serve *the same* model.
  Weights across API keys or providers are marked ⚑ and do not count.
- "Not documented" is written as such. No feature is inferred from a project's ambition.

**No benchmarks were run** and no performance figure appears below unless it is a quote with a
source.

*Fact-checked against primary sources on Nov 20th, 2026; corrections applied — see `docs/comparisons/factcheck.md`.*

---

## 2. Group A — local / multi-host inference proxies (non-Kubernetes, laptop/desktop, OpenAI-compatible)

This is RIPPLE's own group: one process you start next to your models, pointed at a handful of
machines over LAN.

**thushan/olla** — 356★, Apache-2.0, Go, v0.2.0 (2026-11-24). The only project in this group that
advertises oMLX as a first-class backend ("oMLX-native" badge in the README) and ships a read-only
fleet dashboard at `/internal/ui/`. Its sticky sessions are the strongest single feature
(`X-Olla-Session-ID`, prefix hash fallback). Already measured against both Macs on 14.11.2026 (v0.1.0 /
v0.0.29): 3:2 is not representable, routing is by availability not residency, no eviction protection,
+45.4 ms overhead, path prefix `/olla/omlx/v1`. Full report:
[`../olla-evaluation.md`](../olla-evaluation.md). v0.2.0 (2026-11-24) fixes the release artefact — the
macOS zip now ships `config/profiles/` with 14 profiles, including `omlx` and `rapid-mlx` — and adds a
Rapid-MLX backend and mid-stream failover; the routing surface is unchanged: still three balancers
(`least-connections`, `priority`, `round-robin`), no configurable weight, no residency, no eviction
guard. v0.2.0 was not re-measured.
Note that the README's claim "KV-cache-aware affinity routing" is prefix affinity, not residency.

**smg-project/smg (Shepherd Model Gateway)** — 788★, Apache-2.0, Rust, v1.17.1 (2026-12-17),
commit 2026-12-21. Successor of the SGLang Model Gateway, now engine-agnostic, and the most complete
standalone multi-worker router in this group: `smg launch --worker-urls http://gpu1:8000
http://gpu2:8000 --policy cache_aware`. Ten policies, real conversation stickiness
(`--routing-key-override`, `rid` lineage, TTL, bounded spill), MLX listed as a supported backend, no
dashboard (Prometheus/OTel only). No weight field anywhere in the policy set. At v1.17.1 it has
Grand Central, an off-by-default policy engine (beta, `--grand-central on`) whose reference describes
"weighted scores for load or cache locality" — weights of scorers in a combined score, not
per-backend weights for a 3:2 share. Deep dive in §8.1.

**vllm-project/router** — 572★, Apache-2.0, Rust, v0.1.18.1 (2026-12-15), commit 2026-12-21. Fork of
the same SGLang gateway, narrowed to vLLM: nine policies in the CLI (`round_robin`, `random`,
`consistent_hash`, `power_of_two`, `cache_aware`, `kv_aware`, `sticky_least_loaded`, `least_load`,
`rendezvous_hash`); the README table lists six of them, including `kv_aware`. Session affinity is now
a documented feature: `sticky_least_loaded` keeps a per-session pin with a 2 h default TTL, and
`--session-affinity hard` (v0.1.18.1) pins any stateless policy to a worker with
`--session-affinity-ttl-secs` (default 7200); `consistent_hash` on a header and `cache_aware`/`kv_aware`
prefix locality remain. HTTP workers are "transparent OpenAI reverse proxies". Still no weights, no
residency, no dashboard, no MLX.

**NVIDIA-NeMo/Switchyard** — 3,921★, Apache-2.0, Rust, v0.5.0 (2026-12-18). Looks like a router,
is a *model-tier* router: it decides which tier or model in a configured model pool (efficient →
intermediate → capable) should answer (`llm_classifier`, `stage_router`, `composite`, decision
models; cache-aware Stage routing is alpha). Placement across hosts is out of scope; it embeds as
`libsy` in someone else's gateway. See §6.

**autonomous-ai/autonomous-grid (AI Grid)** — 288★, MIT, Python, v0.3.63 (2026-11-03). The closest
product *idea* to RIPPLE's deployment reality — "one OpenAI-compatible endpoint over the computers you
own", installs engines (`grid engine install llama.cpp`), supports MLX on Apple Silicon. But routing
is by model name only: "routed to whichever computer serves it". No stickiness, no weights, no
residency, no eviction. It is an installer plus a name-based dispatcher, not a placement engine.

**mudler/LocalAI** — 51,049★, MIT, Go, v5.3.0 (2026-12-18). A single-host model server with
multi-machine modes bolted on: P2P (the old federated mode was removed in v5.1.0; P2P now admits each
machine by one-time invite, and a federation group serves one model name from remotes with least-busy
or round-robin routing), model-split workers (`llama-cpp-rpc`, `mlx-distributed`, join by invite), and
**distributed mode** (PostgreSQL; NATS optional since v5.1.0; gRPC workers) whose SmartRouter is the
only scheduler in this entire landscape that is explicitly residency-aware and has an eviction rule.
v5.3.0 adds a per-node routing weight (`LOCALAI_NODE_WEIGHT`, default 100, or "Routing weight" in the
UI) — node weights, not thread affinity — and rewrote the eviction ladder around a strict VRAM fit that
protects in-flight, `min_replicas`, pinned and failover models (see §8.2). It cannot front oMLX — its
workers are LocalAI-managed gRPC processes. Deep dive in §8.2.

---

## 3. Group B — Kubernetes inference gateways and schedulers

Architecturally rich, operationally wrong for two Macs on a desk: they assume a control plane, a
service registry and pods that can be created and destroyed.

**llm-d/llm-d** — 5,515★, Apache-2.0, Python (manifests/guides), v1.1.0 (2026-12-07), commit
2026-12-21. "Optimized for production deployments on Kubernetes"; CNCF Sandbox since 2026-03; the
routing brain is the Endpoint Picker. Prefix-cache- and load-aware balancing, tiered KV offload,
predicted-latency scheduling. v1.1.0 adds active-active EPP foundations (`p2p-syncer`, alpha),
experimental multi-cluster hub routing, upstream gRPC inference and disaggregation.
`weighted-fair-share` is an alpha flow-control/QoS plugin, not per-backend weights across replicas of
one model, and `lora-residency-scorer` scores LoRA adapter residency, not which base model is loaded.
No per-backend weights, no model residency, no eviction guard, no Apple Silicon.

**llm-d/llm-d-router** — 516★, Apache-2.0, Go, v1.1.0 (2026-12-04), commit 2026-12-21. New home of
the EPP, `InferenceObjective` and `InferenceModelRewrite` APIs, moved out of the Kubernetes SIG repo
in November 2026. Two deployment modes, both Gateway API based. v1.1.0 shares the llm-d release
themes (active-active EPP foundations, multi-cluster hub routing); no per-backend weights, no model
residency, no eviction guard, no Apple Silicon.

**kubernetes-sigs/gateway-api-inference-extension** — 820★, Apache-2.0, Go, v1.6.2 (2026-09-17).
Defines `InferencePool` and the ext-proc contract an inference gateway implements. It hosts the
`InferencePool` API and the conformance tests (both migrating to `kubernetes-sigs/gateway-api`); LWEPP
moved to `gateway-api-conformance-images/epp-basic` in December 2026. The full EPP,
`InferenceObjective`/`InferenceModelRewrite` and the body-based router have moved to `llm-d-router`
and `llm-d-inference-payload-processor`, and the moved packages "will be archived soon". Routing
signal is "kv-cache and request cost aware" endpoint scoring.

**theagentrouter/agent-router (formerly Envoy AI Gateway)** — 2,546★, Apache-2.0, Go, v1.3.0
(2026-11-18). Renamed in 2026 (now an Agentic AI Foundation project), CRDs unchanged
(`AIGatewayRoute`, `AIServiceBackend`). Runs standalone on a laptop (`aigw run`, listens on
`:1975`), but its centre of gravity is provider credentials, quotas and failover; the "Tier Two
Gateway" defers inference-aware picking to an endpoint picker. 23 provider integrations in the
README, and per-backend weights on `AIGatewayRouteRuleBackendRef` — the only real ones in this
group — but zero local-fleet residency features.

**NVIDIA Dynamo** — 8,750★, Rust, v1.8.0 (2026-12-18), licence not auto-detected by GitHub
(`NOASSERTION`). "Datacenter-scale inference stack" above vLLM/SGLang/TensorRT-LLM. Its KV-aware
router "routes requests based on worker load and KV cache overlap" — prefix/KV locality, not model
residency. Since v1.7.0 (2026-11-24) it also has session affinity (`dynamo-sticky-min-load`): a
session is pinned to its first-bound least-loaded worker (`x-dynamo-session-id`, idle TTL,
`hard`/`soft` modes), and v1.8.0 adds a DynamoDB session-affinity store in Global Router. Still
KV/prefix-based, not model residency; no eviction guard. GPU-only by construction; the companion
`ai-dynamo/grove` (302★) is gang scheduling for Kubernetes.

**kserve/kserve** — 6,341★, Apache-2.0, Go, v0.21.0 (2026-09-25). Standard K8s model-serving CRDs,
OpenAI-compatible protocol, KV-cache offload. Pod-per-model, so "residency" is "is the pod ready".

**Also present, not tabled:** `vllm-project/aibrix` (5,262★, K8s control plane, prefix-cache and
engine-state routing, ModelClaim lifecycle), `kubeai-project/kubeai` (1,298★, prefix-aware proxy,
scale-from-zero), `vllm-project/production-stack` (2,766★, Helm chart around the vLLM router).

**Why the whole group is a category error for RIPPLE:** every one of them derives placement from
*pod* state. RIPPLE's unit is a *thread*, its backends are two machines that are always up, and its
scarce resource is 400 GB of resident weights that a single wrong request can evict. Gateway API
`HTTPRoute` does carry a `backendRef.weight`, but it is per-route and stateless — it cannot express
"24 of the next 40 new threads go to M5", because that requires an accumulator, not a probability.

---

## 4. Group C — multi-provider AI gateways

Built for the opposite problem: many *providers*, small models, no residency, and the customer's
problem is cost and keys.

**BerriAI/litellm** — 65,464★, Python, v1.114.2 (2026-12-19). The default answer to "OpenAI-compatible
gateway"; virtual keys, spend tracking, budgets, admin UI. The GitHub description now reads "Rust core
with Python SDK" (the language field is still Python). Provider/deployment load balancing, no thread
affinity, no notion of a loaded model. Mentioned once here; not evaluated.

**Portkey-AI/gateway** — 13,539★, MIT, TypeScript, v1.15.2 (2026-01-12), last commit 2026-05-25.
README: "Distribute LLM requests across multiple API keys or AI providers **with weights**". Weights
are real ⚑ but they live on keys/providers; the routing target is a provider, not a machine holding a
400 GB model. Nearly seven months without a commit (last commit 2026-05-25); a `pushed_at` bump on
2026-11-20 added no commit on the default branch.

**maximhq/bifrost** — 10,588★, Apache-2.0, Go, helm-chart-v2.1.54 (2026-12-18), commit 2026-12-21.
23+ providers, web UI, "~10 ns to pick weighted API keys" ⚑. Same category, better maintained than
Portkey, same absence of placement semantics.

**higress-group/higress** — 10,013★, Apache-2.0, Go, v2.2.8 (2026-11-30). Envoy/Istio-based gateway with
an `ai-proxy` Wasm plugin covering mainstream providers; console included. No weighting documented for
backends of one model, no residency.

**apache/apisix** — 17,463★, Apache-2.0, Lua, 3.21.0 (2026-11-19). "Dynamic Load Balancing: Round-robin
load balancing with weight" and consistent-hash sessions — generic upstream features that predate LLM
serving. You could bolt oMLX behind it, and you would still have to write the residency logic.

**songquanpeng/one-api** (37,601★, MIT) and **QuantumNous/new-api** (53,936★, AGPL-3.0) — Chinese
key-pooling gateways with channel weights and a UI; one-api's last commit is 2025-02-21, new-api is
active. Both are account aggregators; nothing about models in memory.

**katanemo/plano** — 7,151★, Apache-2.0, Rust, 0.4.40 (2026-11-30). AI-native proxy/data plane for
agentic apps; routing by intent and model preference, not by residency.

---

## 5. Group D — distributed / aggregated inference runtimes

These make several machines behave like one bigger machine. That is a different product from making
several machines behave like a fleet.

**exo-explore/exo** — 48,903★, Apache-2.0, Python, app release v1.0.71 (2026-04-23), commit 2026-11-06.
The reference implementation for "cluster of Macs". MLX backend, MLX distributed for tensor
parallelism, RDMA over Thunderbolt (macOS 26.2+), automatic device discovery, a built-in dashboard
whose cluster view shows which models are loaded on which Mac, OpenAI/Claude/Responses/Ollama API
compatibility, and a placement planner with a preview endpoint (`/instance/previews`). Deep dive in
§8.3.

**b4rtaz/distributed-llama** — 3,163★, MIT, C++, v0.17.1 (2026-11-10). Root node loads and forwards
weights, workers process a slice of the network. One model, one cluster, no routing, no OpenAI server
beyond a thin one.

**ggml-org/llama.cpp RPC** — 140,109★, MIT, v1.2.0 (2026-12-16). `rpc-server` + `--rpc` splits one
model across hosts by layer. Explicitly not a fleet router; the model must fit the aggregate memory.

**ml-explore/mlx (MLX distributed)** — 29,576★, MIT, v0.33.0 (2026-12-18). `mlx.distributed` gives
ring all-reduce over Thunderbolt/IP; a library primitive, not a service. This is what exo and LocalAI's
MLX distributed mode are built on.

**ray-project/ray (Ray Serve LLM)** — 44,579★, Apache-2.0, ray-2.61.0 (2026-12-05). General
distributed serving with a real scheduler, replica autoscaling, and OpenAI-compatible ingress. Multi-
host yes; residency no — Ray schedules *replicas*, and a replica that is not running is a cold start,
not an eviction.

**sgl-project/sglang** — 40,082★, Apache-2.0, v1.0.0 (2026-12-04). Ships its own router (the ancestor
of SMG) and now lists Apple Silicon via Metal/MLX as a platform. The engine is the interesting part
here, not the router.

**mudler/LocalAI P2P** (see also §8.2) — the old P2P network, registration token and `--federated`
mode were removed in v5.1.0 (2026-11-29). P2P now admits each machine by one-time invite; a federation
group serves one model name from remotes (least-busy or round-robin); model-split workers join by
invite.

**crowdllama/crowdllama** — 33★, MIT, Go, last commit 2025-11-27. Distributed Ollama across machines;
too small and too stale to matter, listed so nobody rediscovers it.

---

## 6. Group E — routers and classifiers, and why they are a different problem

A classifier answers *"which model should answer this prompt?"*. RIPPLE answers *"which machine already
holds this model, and where does this thread belong?"*. The first is a quality/cost decision made per
request from the prompt; the second is a placement decision made once per thread from cluster state.
They share the word "router" and nothing else.

- **lm-sys/RouteLLM** — 5,796★, Apache-2.0, last commit 2024-08-10, no release. Strong-vs-weak model
  choice by a trained classifier and a cost threshold. Dead for 28 months.
- **vllm-project/semantic-router** — 6,834★, Apache-2.0, Go, v0.5.0 (2026-12-02), commit 2026-12-21.
  The live successor to the idea: prompt classification, model selection, guardrails, a "decision
  layer for models and compute". Still chooses a model, not a host.
- **aurelio-labs/semantic-router** — 4,093★, MIT, v1.4.0 (2026-12-08). Embedding-based utterance
  routing inside an application. Library, not infrastructure.
- **NVIDIA-NeMo/Switchyard** — 3,921★, Apache-2.0, v0.5.0 (2026-12-18). Agent-aware tier routing
  across a configured model pool (decision models, Cost API, cache-aware Stage routing alpha) with an
  evaluation loop; can be embedded in a gateway, has no concept of a backend.
- **NotDiamond, Martian, OpenRouter** — closed services. Same category: model choice by quality/cost.

Why this matters for the landscape: a RIPPLE reader who searches "LLM router" will land in this group
and conclude that the space is crowded. It is not crowded where RIPPLE stands — none of these projects
knows what a loaded model is.

---

## 7. Master table

Legend: **Yes** = documented and verifiable (evidence number in brackets, list below the table).
**Partial** = present in a narrower form, explained in the evidence. **No** = absent, and the absence
is itself evidenced. ⚑ = weights exist only across API keys/providers, not across backends of one
model. Star counts and dates: GitHub API, 20.11.2026; figures refreshed 21.12.2026.

| Project | Stars | License | Language | Last release / commit | Maintained? | Multi-host? | Sticky threads? | Weighted distr.? | Residency-aware? | Eviction guard? | Local Apple-Silicon backends? | Dashboard? |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| thushan/olla | 356 | Apache-2.0 | Go | v0.2.0 · 2026-11-24 | yes (quiet) | Yes | **Yes** [1] | **No** [1] | **No** [2] | **No** [2] | **Yes** (oMLX profile) [1] | Yes [1] |
| smg-project/smg | 788 | Apache-2.0 | Rust | v1.17.1 · 2026-12-17 | yes | Yes | **Yes** [3] | No [4] | No [4] | No [4] | **Yes** (MLX listed) [4] | No (Prometheus) |
| vllm-project/router | 572 | Apache-2.0 | Rust | v0.1.18.1 · 2026-12-15 | yes | Yes | **Yes** (opt-in hard pin / `sticky_least_loaded`, TTL) [5] | No [5] | No [5] | No | No | No |
| mudler/LocalAI (distributed) | 51,049 | MIT | Go | v5.3.0 · 2026-12-18 | yes | Yes | Partial [6] | **Partial** (node weight, 5.3.0) | **Yes** [6] | **Partial** [6] | Yes (MLX modes) [7] | Yes [7] |
| exo-explore/exo | 48,903 | Apache-2.0 | Python | v1.0.71 · 2026-04-23 | yes | Yes | No | No | Yes (own runtime) [8] | No [8] | **Yes** (MLX native) [8] | **Yes** [8] |
| llm-d/llm-d | 5,515 | Apache-2.0 | Python | v1.1.0 · 2026-12-07 | yes | Yes (K8s) | Partial [9] | No | Partial [9] | No | No | No |
| llm-d/llm-d-router | 516 | Apache-2.0 | Go | v1.1.0 · 2026-12-04 | yes | Yes (K8s) | Partial [9] | No | Partial [9] | No | No | No |
| kubernetes-sigs/gateway-api-inference-extension | 820 | Apache-2.0 | Go | v1.6.2 · 2026-09-17 | yes | Yes (K8s) | No | No | Partial [10] | No | Partial (any HTTP engine) | No |
| theagentrouter/agent-router | 2,546 | Apache-2.0 | Go | v1.3.0 · 2026-11-18 (rolling `latest-main` prerelease) | yes | Yes | No | **Yes** (HTTPRoute `backendRef.weight`) [11] | No [11] | No | Via custom provider | No |
| ai-dynamo/dynamo | 8,750 | NOASSERTION | Rust | v1.8.0 · 2026-12-18 | yes | Yes (K8s) | **Partial** (session affinity, TTL; v1.7.0+) | No | Partial (KV overlap) [12] | No | No | No |
| kserve/kserve | 6,341 | Apache-2.0 | Go | v0.21.0 · 2026-09-25 | yes | Yes (K8s) | No | No | No | No | No | No |
| BerriAI/litellm | 65,464 | NOASSERTION | Python | v1.114.2 · 2026-12-19 | yes | Yes | No | n/d | No | No | Via OpenAI endpoint | Yes |
| Portkey-AI/gateway | 13,539 | MIT | TypeScript | v1.15.2 · 2026-01-12 · c. 2026-05-25 | stale-ish | Yes | No | ⚑ Yes [13] | No | No | Via custom provider | Yes |
| maximhq/bifrost | 10,588 | Apache-2.0 | Go | helm-chart-v2.1.54 · 2026-12-18 | yes | Yes | No | ⚑ Partial [14] | No | No | Via Ollama/OpenAI | Yes |
| higress-group/higress | 10,013 | Apache-2.0 | Go | v2.2.8 · 2026-11-30 | yes | Yes | Partial (hash) | No | No | No | No | Yes |
| apache/apisix | 17,463 | Apache-2.0 | Lua | 3.21.0 · 2026-11-19 | yes | Yes | Partial (hash) [15] | Partial (upstream) [15] | No | No | No | Yes (separate repo) |
| autonomous-ai/autonomous-grid | 288 | MIT | Python | v0.3.63 · 2026-11-03 | yes | Yes | No | No | No [16] | No | Yes (MLX engine) | No (CLI) |

**Evidence**

1. olla README: "**Sticky Sessions**: KV-cache-aware affinity routing that pins multi-turn
   conversations to the same backend"; embedded read-only dashboard at `/internal/ui/`; backend table
   lists "oMLX | Integration | Passthrough". Measured on 14.11.2026: 5/5 sticky hits via
   `X-Olla-Session-ID`; no `weight` field read; three selectors only (`LeastConnections`,
   `Priority`, `RoundRobin`) → [`../olla-evaluation.md`](../olla-evaluation.md) §4, §6.
2. Same report §5: a request for a non-resident model was routed by `model_found` and evicted the
   403 GB resident model; "Olla neither prevented it nor reported it: the client saw HTTP 200".
   The README's "KV-cache-aware affinity" refers to prefix affinity, not loaded-model knowledge.
3. SMG docs, *Sticky Sessions and Routing Keys*: routing key from `x-smg-routing-key` or body `rid`
   with lineage suffixes stripped (`conv_t2_r1` → `conv`), pins on any policy, idle pins expire
   (`--max-idle-secs`, default 14400), bounded spill at 2 in-flight requests per key.
4. SMG docs, *Load Balancing*: ten policies listed — `cache_aware`, `least_load`, `power_of_two`,
   `bucket`, `consistent_hashing`, `prefix_hash`, `manual`, `round_robin`, `random`, `passthrough`.
   No weighted policy; "weight" appears only as `kv_pressure_weight` in the expected-wait score.
   README lists "MLX (Apple Silicon)" among self-hosted engines. Observability is Prometheus/OTel.
5. vllm-project/router docs at v0.1.18.1: the CLI reference lists nine policies (`random`,
   `round_robin`, `cache_aware`, `kv_aware`, `power_of_two`, `consistent_hash`, `sticky_least_loaded`,
   `least_load`, `rendezvous_hash`); the README table lists six of them, including `kv_aware`.
   `sticky_least_loaded` keeps a
   per-session pin with a 2 h default TTL; `--session-affinity hard` pins any stateless policy to a
   worker with `--session-affinity-ttl-secs` (default 7200); `consistent_hash` routes a session by
   header. HTTP workers described as "transparent OpenAI reverse proxies"; metrics via Prometheus only.
   Still no weights, no residency, no eviction guard, no dashboard, no MLX.
6. LocalAI docs, *Distributed Mode* → "Scheduling Algorithm" (v5.3.0): with a size estimate and no
   node with enough free VRAM, the scheduler evicts idle models on the one node where that makes room
   (fewest evictions first), protecting in-flight requests, `min_replicas` floors, pinned models and
   failover targets; otherwise 503 with `Retry-After`. Without an estimate it falls back to
   idle/least-loaded/LRU-zero-in-flight/wait. Node weight: `LOCALAI_NODE_WEIGHT` (default 100, or
   "Routing weight" in the UI); warm replicas pick the lowest `(in_flight + 1) / weight`; a strong
   prefix match still wins. Sticky = partial: prefix-cache affinity, no thread pin.
7. LocalAI docs, *P2P / Federated Inference*: the old P2P network, registration token and `--federated`
   mode were removed in v5.1.0; P2P now admits each machine by one-time invite, a federation group
   serves one model name from remotes (least-busy or round-robin), and model-split workers
   (`llama-cpp-rpc`, `mlx-distributed`) join by invite. Web UI and a fleet operations dashboard
   (release notes, 4.10.0).
8. exo README: "exo uses MLX as an inference backend and MLX distributed for distributed inference";
   built-in dashboard whose cluster view shows "4 × M3 Ultra Mac Studio with DeepSeek v3.1 and
   Kimi-K2-Thinking loaded"; `/instance/previews` "will preview all valid placements for your model".
   No documented rule that refuses a request to protect a loaded model — placement is planned by the
   cluster, and a new model load is a cluster decision, not a router decision.
9. llm-d README: "Intelligent Routing … prefix-cache and load-aware balancing, including experimental
   predicted latency"; deployment on Kubernetes only. Affinity is prefix-based, not a thread pin.
   v1.1.0's `weighted-fair-share` is an alpha flow-control/QoS plugin, not per-backend weights, and
   `lora-residency-scorer` scores LoRA adapter residency only.
10. GAIE README: inference scheduler uses "Metrics and Capabilities … such as Prefix Cache status or
    LoRA Adapters availability". Engine-agnostic HTTP, so an MLX server could sit behind it, but there
    is no MLX-specific integration. LWEPP moved to `gateway-api-conformance-images/epp-basic`
    (December 2026); the repo hosts the `InferencePool` API and conformance tests while they migrate to
    `kubernetes-sigs/gateway-api`.
11. agent-router API reference, `AIGatewayRouteRuleBackendRef`: "Each backend can have a weight
    that determines the traffic distribution … Default is 1", inherited from Gateway API
    `BackendRef`. Backends are `AIServiceBackend` resources pointing at any OpenAI-compatible
    endpoint, so two self-hosted backends serving the same model can be weighted — this is the one
    project in the table with real per-backend weights. Residency is still absent: the Tier Two
    gateway defers picking to an endpoint picker that reads KV-cache and queue state, not which
    model is loaded. No eviction guard.
12. Dynamo README: "KV-Aware Routing — Routes requests based on worker load and KV cache overlap".
    That is prefix/KV locality across replicas of a model, not knowledge of which model is resident.
    Session affinity since v1.7.0: `x-dynamo-session-id`, idle TTL, `hard`/`soft` modes; v1.8.0 adds a
    DynamoDB session-affinity store. Still KV/prefix-based, not model residency; no eviction guard.
13. Portkey README: "Load Balancing: Distribute LLM requests across multiple API keys or AI providers
    **with weights**". Key/provider level only.
14. Bifrost README: "Fast Key Selection — ~10 ns to pick weighted API keys"; "Load Balancing —
    Intelligent request distribution across multiple API keys and providers".
15. APISIX README: "Dynamic Load Balancing: Round-robin load balancing with weight"; "Hash-based Load
    Balancing: Load balance with consistent hashing sessions". Generic upstream features.
16. AI Grid README: "Grid puts every computer you own behind one OpenAI-compatible endpoint, and sends
    each request to whichever one runs the right model"; the routing section describes model-name
    dispatch only (`X-Grid-Routed-Model` header names the winner).

---

## 8. The three closest alternatives, in depth

Olla is the fourth and is already covered by measurement in
[`../olla-evaluation.md`](../olla-evaluation.md); it is not repeated here. The three below are the ones a RIPPLE user would actually evaluate next, for three
different reasons: same shape (SMG), same semantics (LocalAI), same hardware (exo).

### 8.1 SMG — Shepherd Model Gateway (smg-project/smg)

**What it is.** The SGLang Model Gateway, detached from SGLang and generalised: a Rust binary that
sits in front of vLLM, SGLang, TensorRT-LLM, TokenSpeed, **MLX** or "any OpenAI-compatible server
(e.g. Ollama)". 788★, Apache-2.0, v1.17.1 (2026-12-17), commits through 2026-12-21.

**What it does well.**

- *Deployment shape is RIPPLE's shape*: `smg launch --worker-urls http://gpu1:8000 http://gpu2:8000
  --policy cache_aware`. No Kubernetes, no control plane, one binary, `pip install smg` or a container.
- *Thread stickiness is better than Olla's* and better than anything else in the non-K8s group. The
  routing key comes from a header (`x-smg-routing-key`) or the request body's `rid`, and SMG strips
  turn/retry suffixes so that `conv_t1`, `conv_t2`, `conv_t2_r1` all resolve to `conv`. Pins survive
  any policy (`--routing-key-override`), expire after `--max-idle-secs` (default 4 h) and — the part
  worth stealing — a third concurrent request for the same key is **re-placed** instead of queuing
  behind the pin ("cap_respill"), so one hot conversation cannot stack up on one node.
- *Honest operational surface*: per-worker in-flight counters, load reports polled every 10 s
  (`/v1/loads`, falling back to the engine's Prometheus), a documented expected-wait score
  `(queued + running + in_flight tokens) / throughput + kv_pressure_weight · k/(1-k)`, and decision
  counters labelled by policy branch.
- *Multi-replica safety* is at least discussed: the docs say plainly that each replica keeps its own
  pin map, and that `consistent_hashing` is the replica-independent alternative.

**What it cannot do for RIPPLE's case.**

- **No weights.** The classic policy table is exhaustive — ten policies, none of them weighted — and
  the word "weight" appears only inside the KV-pressure term of the load score. The v1.17.1 Grand
  Central policy engine is beta and off by default; its reference describes "weighted scores for load
  or cache locality" — weights of scorers in a combined score, not per-backend weights for a 3:2
  share. 3:2 is not representable, and not because of a missing config key: the design routes on
  *expected wait* and *prefix locality*. Even a weight field would not be enough (see §9.1 on the
  deficit accumulator).
- **No residency knowledge.** A worker's load report carries waiting requests, KV usage, queued tokens,
  throughput, resident context tokens. It does not carry "which model is loaded". SMG assumes every
  worker can serve every model — true for a vLLM pool of identical replicas, false for two Macs with
  400 GB of resident weights and a model filter.
- **No eviction guard.** Nothing in the routing path can refuse a request because serving it would
  unload someone else's model; the concept does not exist in the code path that chooses a worker.
- **No dashboard.** 90+ Prometheus metrics and OTel traces, no UI. RIPPLE's FA-22 (active models per
  host) has no counterpart.
- **Cold start is invisible to it.** A request for a model that exists on disk but is not loaded is
  just a request to a worker that will take 16 s to answer.

**Verdict.** The closest thing to a drop-in replacement for RIPPLE's *transport* layer, and the best
source of ideas for thread keys and pin lifecycle — but it solves the homogeneous-pool problem. Put
two heterogeneous Macs behind it and it will happily route a thread to a node that then evicts the
model another thread is using.

### 8.2 LocalAI distributed mode — the only residency-aware scheduler in the landscape

**What it is.** LocalAI (51,049★, MIT, Go, v5.3.0 2026-12-18) with `--distributed`: stateless
frontends behind a load balancer, workers that self-register, PostgreSQL for state, NATS for lifecycle
events (optional since v5.1.0), and a **SmartRouter** that decides where a model gets loaded.

**What it does well.** Its documented scheduling ladder is, step for step, the problem RIPPLE exists to
solve (v5.3.0 wording):

1. if the model is already loaded on a node → use it (per-model gRPC address);
2. drop nodes without room to *store* the model;
3. otherwise prefer nodes with enough free VRAM;
4. with a model size estimate and no node with enough free VRAM → **evict idle models on the one node
   where that makes room** (fewest evictions first); in-flight requests, `min_replicas` floors, pinned
   models and failover targets are never evicted; if nothing can make room → **503 with `Retry-After`**;
5. without a size estimate → idle nodes, then least-loaded, then the LRU model with zero in-flight
   requests;
6. if every model is busy → **wait (with timeout) for a model to become idle**;
7. carrier weight breaks ties between otherwise equal nodes;
8. `backend.install` event, worker starts a per-model gRPC process, `LoadModel`, record in the DB.

Steps 1, 4 and 6 are exactly residency awareness plus an eviction guard — and the v5.3.0 rule is a
genuinely better answer than RIPPLE's flat 503: it evicts only on the one node where that makes room,
protects in-flight requests, `min_replicas`, pinned and failover models, and otherwise returns 503 with
`Retry-After` instead of unloading someone's model; without an estimate it degrades into a bounded
wait. LocalAI also derives the model-load deadline from the checkpoint size on disk, stages files only
when nodes do not share a models volume, and refuses nodes without disk headroom *at scheduling time*
rather than halfway through a transfer.

**What it cannot do for RIPPLE's case.**

- **It is not a proxy in front of oMLX.** Workers are LocalAI processes speaking gRPC; the frontend
  loads models through `LoadModel`. There is no "bring your own OpenAI server" mode. Two Macs running
  oMLX cannot be its workers, so none of the above applies to RIPPLE's actual backends.
- **Heavy prerequisites.** PostgreSQL with auth enabled is still required; NATS is now optional
  (PostgreSQL-only bus, workers over WebSocket or P2P), and paired P2P workers need no shared
  registration token. Shared storage (or per-node staging) remains. For two machines on a desk this is
  still more moving parts than the thing it schedules.
- **Node weights, no thread affinity.** `LOCALAI_NODE_WEIGHT` gives a faster worker proportionally
  more traffic (warm replicas pick the lowest `(in_flight + 1) / weight`, cold placement prefers the
  heavier idle node); a strong prefix match still wins. Placement is by model and load, not by
  conversation. A thread can bounce between workers that both hold the model.
- **Not a fleet of resident giants.** The design assumes models are loaded and unloaded on demand;
  RIPPLE assumes they stay resident and that eviction is the failure mode.

**Verdict.** Not adoptable, extremely worth reading. It is the only project in the landscape that
wrote down the eviction policy RIPPLE needs, and it wrote it more carefully (protected eviction on one
node, LRU **with zero in-flight requests**, 503 with `Retry-After` rather than an unprotected unload)
than most readers would.

### 8.3 exo — the same hardware, a different product

**What it is.** 48,903★, Apache-2.0, Python, app v1.0.71 (2026-04-23) with commits through 2026-11-06.
Connects Macs into one cluster: MLX backend, MLX distributed, RDMA over Thunderbolt, automatic device
discovery, a dashboard with a cluster view, and OpenAI/Claude/Responses/Ollama-compatible endpoints.

**What it does well.**

- *It is the only project here that treats "several Macs with 512 GB each" as the normal case.*
  Device discovery is automatic; the dashboard shows which models are loaded on which Mac; RDMA over
  Thunderbolt is a first-class transport.
- *Placement is explicit and inspectable.* `/instance/previews` returns "all valid placements for your
  model", including the sharding strategy (e.g. `"sharding": "Pipeline"`) — a dry-run API for "where
  would this go and why". RIPPLE has nothing comparable, and it is cheap to add.
- *Memory-aware by construction*: tensor parallelism up to 1.8× on 2 devices and 3.2× on 4 (their
  number, not measured here) exists because the planner fits shards into aggregate memory.

**What it cannot do for RIPPLE's case.**

- **It is the runtime, not a proxy over runtimes.** exo replaces oMLX rather than fronting it. Adopting
  exo means giving up oMLX's model management, its residency reporting, its quantisation formats and
  its eviction semantics — for a cluster that shards *one* model across devices, not one that keeps
  *several* 400 GB models resident and picks between them.
- **No thread affinity and no weights.** Requests are routed by model name to wherever the cluster put
  it; there is no conversation pin, no 3:2, and no per-node preference.
- **No eviction guard in RIPPLE's sense.** Load decisions belong to the cluster planner; there is no
  documented rule that refuses a request because a running thread holds a model.
- **Version coupling.** Devices must run the same build and wire version to join, which is fine for a
  homogeneous cluster and hostile to a fleet where one Mac is mid-upgrade.

**Verdict.** The wrong layer, the right hardware. Read it for the placement-preview API, the cluster
view and the memory planner; do not expect it to proxy oMLX.

---

## 9. What RIPPLE should adopt from each

Concrete, in the order they would pay off.

### 9.1 From SMG

1. **Routing-key lineage grammar.** Accept a thread key from `X-Ripple-Thread` first, then the body's
   `rid`, and strip one trailing `_r<N>` and one `_t<N>` suffix so `conv_t2_r1` and `conv_t2` are the
   same thread. This removes the most common cause of a "new" thread on every turn in agent clients
   that regenerate request ids. Log the key source in a response header
   (`X-Ripple-Thread-Key-Source: header|rid|prefix-hash`).
2. **Bounded pin spill.** Keep a per-thread in-flight counter; when a thread already has 2 requests
   running on its node, place the third by the normal rule instead of stacking it. Prevents one
   agent loop from turning a 3:2 fleet into a 1:0 fleet.
3. **Idle pin TTL with a sweep.** `--max-idle-secs`-style expiry (SMG defaults to 4 h) plus a
   periodic sweep, with a metric for pins dropped. RIPPLE's thread table otherwise only grows.
4. **Decision counters per branch.** SMG exports `smg_worker_selection_total{policy,branch}` and a
   counter per decision branch (`occupied_miss`, `cap_respill`, …). RIPPLE should count *why* each
   placement happened — `thread_hit`, `deficit`, `residency`, `spillover`, `eviction_refused` — because
   that is the only way to prove the 3:2 rule is working in production without reading logs.
5. **State the replica caveat in the docs.** SMG says outright that each replica pins independently
   and points at consistent hashing for replica-independent placement. RIPPLE's docs should say the
   same about its thread table, or the thread store must be shared.

### 9.2 From LocalAI distributed mode

6. **Write the placement ladder down as a numbered list, in code order.** Loaded → fits → strict
   VRAM-fit eviction on one node with in-flight, `min_replicas`, pinned and failover models protected
   (else 503 + `Retry-After`) → fallback without an estimate (idle → least-loaded → LRU **with zero
   in-flight** → wait) → install. A single function with those steps in that order, and a log line
   naming the step, makes the eviction guard auditable. LocalAI's doc is the template.
7. **Tighten the eviction-guard predicate to "zero in-flight requests on that model, cluster-wide".**
   RIPPLE's guard is defined per running thread; the stricter predicate (no request at all touching
   the model on any node) is what LocalAI uses before it unloads, and it is the difference between
   "probably safe" and "provably safe".
8. **Replace the flat 503 with wait-then-503.** If the only node that can serve a model is busy with a
   model that cannot be evicted, hold the request for a bounded window (`Retry-After` + a reason
   header) and answer 503 only when the window expires. The client sees a slow request instead of a
   failure, and the dashboard can show "queued on capacity" as a distinct state. LocalAI's v5.3.0
   ladder now returns 503 with `Retry-After` when a size estimate shows nothing can make room, and
   falls back to a bounded wait only without an estimate.
9. **Check disk headroom before routing a cold model.** LocalAI rejects nodes that cannot *store* the
   model at scheduling time. RIPPLE already knows the model list per node; adding "is the file present
   on that node's disk" turns a 16.5 s cold start into a routing decision instead of a surprise.
10. **Heartbeat + stale-node detection instead of URL identity.** LocalAI's node registry compares
    every reported field against the last write and flags stale nodes; RIPPLE's node identity check
    (`/api/cluster/node_id`) should be paired with a heartbeat so a restarted node that comes back with
    a different model set is not trusted until it re-reports.

### 9.3 From exo

11. **A route-preview endpoint.** `GET /admin/route-preview?thread=…&model=…` returning the chosen
    node, the rule that fired, the residency state of both nodes and the projected effect (would this
    load, would it evict, would it be refused). exo's `/instance/previews` is the same idea for
    placements; for RIPPLE it is the cheapest possible debugging tool and it makes the 3:2 deficit
    visible.
12. **A cluster view that shows loaded models per host, not availability.** exo's dashboard literally
    shows which models sit on which Mac. RIPPLE's dashboard should make "Active models" the first
    panel, with size and the eviction risk of each host, because that is the state the operator
    actually reasons about.
13. **Treat the memory plan as a first-class object.** exo returns placements with a sharding strategy;
    RIPPLE should compute, per node, "resident + candidate model vs ceiling" before routing, and expose
    that number. It is the same arithmetic the eviction guard needs, computed once.

### 9.4 From Olla (already measured; see [`../olla-evaluation.md`](../olla-evaluation.md) §9)

14. Sticky key fallback chain header → prefix hash; `X-Olla-*`-style traceability headers; the
    three-tab dashboard layout; model filtering by endpoint model list. Do not adopt its balancers.

**What not to adopt from anyone:** probabilistic weights without a deficit accumulator. A weight field
alone gives 3:2 only in expectation; with 5 new threads you get 3:2 or 4:1, and with 40 you get
24:16 ± noise. RIPPLE's deficit rule is the correct mechanism, and none of the projects above has it —
which is precisely why the 3:2 requirement is a differentiator rather than a configuration detail.

---

## 10. Repos that look similar but are not

| Project | Why it is not a RIPPLE alternative |
|---|---|
| ollama/ollama (190,965★, MIT, v0.40.25) | An inference server, not a proxy. Its multi-model handling is `OLLAMA_MAX_LOADED_MODELS` + unload-oldest — the exact behaviour RIPPLE's eviction guard exists to prevent, with no way to refuse a request. Single host. |
| ggml-org/llama.cpp RPC (140,109★, v1.2.0) | Splits one model across hosts by layer. No model choice, no routing, no residency. |
| ml-explore/mlx distributed (29,576★, v0.33.0) | A collective-communication primitive. Building on it is what exo and LocalAI do; it is not a service. |
| bigscience-workshop/petals (10,722★, MIT) | Dead: last commit 2024-08-25, last release 2023-09-06 (38 months). Also a sharded-model swarm, not a fleet proxy. |
| lm-sys/RouteLLM (5,796★, Apache-2.0) | Dead: last commit 2024-08-10, no releases. And a quality/cost classifier, not a placement engine (§6). |
| tensorzero/tensorzero (11,700★, Apache-2.0) | **Archived** (last commit 2026-06-04). Was an observability-first gateway; do not build on it. |
| songquanpeng/one-api (37,601★, MIT) | Last commit 2025-02-21, last release 2025-02-02. Key-pooling for hosted providers. |
| mudler/LocalAI **P2P/federated** mode | Old P2P/federated mode removed in 5.1.0; invite-based P2P, federation groups (one model name per group), model-split workers. Still not a residency-aware fleet router. (LocalAI's *distributed* mode is a different thing — §8.2.) |
| autonomous-ai/autonomous-grid (288★) | Routes by model name only; the product is the installer and the engine management. No stickiness, weights, residency or eviction. |
| crowdllama/crowdllama (33★, MIT) | Distributed Ollama, last commit 2025-11-27, too small and too stale. |
| b4rtaz/distributed-llama (3,163★, v0.17.1) | Root/worker sharding of one model. Complementary to a fleet, not a replacement for its router. |
| vllm-project/production-stack (2,766★) | A Helm chart for vLLM on Kubernetes; the routing is vllm-project/router. |
| kubeai-project/kubeai (1,298★), vllm-project/aibrix (5,262★), kserve/kserve (6,341★) | Kubernetes control planes: placement is pod placement. Nothing to run on two Macs. |
| triton-inference-server/server (11,156★, BSD-3-Clause, v2.75.0) | Single host, but the one project here with *explicit* model load/unload control (`model_management.md`, model control API). Worth reading for the control-plane shape of "load this model now"; useless as a multi-host proxy. |
| NVIDIA-NeMo/Switchyard (3,921★), vllm-project/semantic-router (6,834★), aurelio-labs/semantic-router (4,093★) | Model-selection classifiers (§6). They choose which model should answer; RIPPLE chooses which machine holds it. |
| janhq/jan (45,906★), LM Studio (closed) | Desktop apps with an embedded server. Single host, no fleet, no proxy. |
| vllm-project/vllm (97,245★), sgl-project/sglang (40,082★) | Inference engines. They are what RIPPLE's backends are made of (oMLX plays this role); their routers are covered as SMG / vllm-project/router. |
| OpenRouter, NotDiamond, Martian | Closed services. Cost/quality routing to hosted models. |

---

## 11. Sources

All GitHub pages accessed **Nov 20th, 2026** via the GitHub REST API (`gh api`), which returns the
values rendered on the repo page. Figures and release tags re-read **Dec 21st, 2026** from the same
API; the Nov 20 screening was not repeated. Star counts are point-in-time.

**Repositories (page + README + releases + last commit)**

- https://github.com/thushan/olla — README, releases v0.2.0 (v0.1.0/v0.0.29 for the 14.11.2026 measurements)
- https://github.com/smg-project/smg — README, releases v1.17.1
- https://github.com/vllm-project/router — README, releases v0.1.18.1
- https://github.com/mudler/LocalAI — README, releases v5.3.0
- https://github.com/exo-explore/exo — README, releases v1.0.71
- https://github.com/llm-d/llm-d — README, releases v1.1.0
- https://github.com/llm-d/llm-d-router — README, releases v1.1.0
- https://github.com/kubernetes-sigs/gateway-api-inference-extension — README, releases v1.6.2
- https://github.com/theagentrouter/agent-router (formerly https://github.com/envoyproxy/ai-gateway) — README, releases v1.3.0
- https://github.com/ai-dynamo/dynamo — README, releases v1.8.0
- https://github.com/ai-dynamo/grove — releases v0.2.2-beta1
- https://github.com/kserve/kserve — README, releases v0.21.0
- https://github.com/vllm-project/aibrix — README, releases v0.8.0
- https://github.com/kubeai-project/kubeai — README
- https://github.com/vllm-project/production-stack — README
- https://github.com/BerriAI/litellm — README, releases v1.114.2
- https://github.com/Portkey-AI/gateway — README, releases v1.15.2
- https://github.com/maximhq/bifrost — README, releases helm-chart-v2.1.54
- https://github.com/higress-group/higress — README, releases v2.2.8
- https://github.com/apache/apisix — README, releases 3.21.0
- https://github.com/songquanpeng/one-api — releases v0.6.10
- https://github.com/QuantumNous/new-api — releases v1.0.0-rc.53
- https://github.com/katanemo/plano — releases 0.4.40
- https://github.com/autonomous-ai/autonomous-grid — README, releases v0.3.63
- https://github.com/b4rtaz/distributed-llama — README, releases v0.17.1
- https://github.com/crowdllama/crowdllama — README
- https://github.com/bigscience-workshop/petals — README, releases v2.2.0
- https://github.com/ggml-org/llama.cpp — releases v1.2.0
- https://github.com/ml-explore/mlx — releases v0.33.0
- https://github.com/ray-project/ray — releases ray-2.61.0
- https://github.com/sgl-project/sglang — README, releases v1.0.0
- https://github.com/vllm-project/vllm — releases v0.34.0
- https://github.com/lm-sys/RouteLLM — README
- https://github.com/vllm-project/semantic-router — README, releases v0.5.0
- https://github.com/aurelio-labs/semantic-router — releases v1.4.0
- https://github.com/NVIDIA-NeMo/Switchyard — README, releases v0.5.0
- https://github.com/triton-inference-server/server — README, releases v2.75.0
- https://github.com/ollama/ollama — releases v0.40.25
- https://github.com/janhq/jan — releases v0.8.8
- https://github.com/tensorzero/tensorzero — README, archived flag, releases 2026.6.0
- https://github.com/Helicone/helicone — releases v2025.08.21-1

**Documentation pages**

- SMG — Load Balancing: https://lightseek.org/smg/v1.15.0/concepts/routing/load-balancing
- SMG — Sticky Sessions and Routing Keys: https://lightseek.org/smg/v1.15.0/concepts/routing/sticky-sessions
- LocalAI — Distributed Mode: https://localai.io/docs/administration/distributed-mode/
- LocalAI — P2P / Federated Inference: https://localai.io/docs/administration/p2p-federated-inference/
- Triton — Model management: https://github.com/triton-inference-server/server/blob/main/docs/user_guide/model_management.md

**Internal**

- RIPPLE — Olla evaluation, 14.11.2026: [`../olla-evaluation.md`](../olla-evaluation.md)

**Not covered, by design:** LiteLLM (one line only, see §4), commercial control planes (NVIDIA NIM,
Databricks, Together), hosted routers (OpenRouter, Martian, NotDiamond), and anything requiring
Kubernetes operators beyond the six projects listed in Group B.

---

Part of the competitive analysis: [docs/competitive-analysis.md](../competitive-analysis.md). Licence of this text: MIT, like the project.
