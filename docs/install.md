# Installing RIPPLE

English · [Deutsch](install-de.md)

RIPPLE is a placement proxy in front of one or more oMLX nodes. It speaks the OpenAI-compatible API on `/v1` and decides which node answers. The unit of placement is the thread, not the request: a conversation is bound to a node on its first request and stays there for its follow-up turns, new conversations are distributed over the nodes by weight, and a request that would force a node to evict a model another conversation is using is refused with a named reason instead of served.

Three commands do the work:

```
ripple init      # once: port, nodes, location, keys — writes the configuration
ripple doctor    # says what is missing, and sends one real request
ripple           # starts the proxy
```

---

## 1. What RIPPLE is and what you need

RIPPLE does not run models. It needs at least one oMLX instance that already serves them, and it must be able to read that instance's model list — otherwise it has nothing to route.

| | |
|---|---|
| Python | **>= 3.9**. 3.9 and 3.13 are both fine. |
| oMLX | one or more running instances, reachable over HTTP (oMLX listens on `:8000` by default) |
| oMLX API key | only if your node lists models only with a key — see below |
| Network | once, for the install (the build fetches `setuptools`) |

No other tooling is needed: no Homebrew, no `uv`, no `pipx`, no compiler. A `python3 -m venv` and `pip` are enough. `uv` works too, and section 2 shows it.

**The key matters more than it looks.** An oMLX instance answers its model list with `401` when no key is sent:

```bash
$ curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/v1/models
401
$ curl -s http://127.0.0.1:8000/v1/models
{"error":{"message":"API key required","type":"authentication_error","param":null,"code":null}}
```

Without a key a node is unreadable to RIPPLE: it knows no models and can route nothing. The installation still works — the proxy starts, the dashboard shows the node, `ripple doctor` reports the limitation as a warning instead of a failure — but no traffic flows. The key is in oMLX itself: open the admin panel of that instance (`http://<host>:8000/admin`) → **Settings** → **API key**. It is stored in `~/.omlx/settings.json` under `auth.api_key`. oMLX writes **no** text copy of it — if `~/.omlx/api_key.txt` exists on a machine, someone put it there so that other tools could read it, and `ripple init` offers it when it is there; `$OMLX_API_KEY` works too. `ripple init` does not write the key into `config.yaml` — it writes `~/.ripple/secrets.yaml` (mode 0600) and leaves references behind (`api_key_file: ~/.ripple/secrets.yaml#omlx.fleet`), because the configuration is the file an operator pastes into a forum. `ripple doctor` reports `OK secrets` when a file carries no credential. With more than one node the key is asked per node: the first answer is the default for the rest, and a node that refuses the key is asked once more for its own — the difference is written as `hosts.<name>.api_key`, because each machine has its own key.

---

## 2. Install

```bash
git clone <repo-url>
cd ripple
./install.sh
```

`install.sh` finds Python, creates `.venv`, installs RIPPLE and offers to run `ripple init` at the end. In the Finder you can double-click `Install.command` instead — macOS opens it in Terminal. The same steps by hand, if you prefer them:

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install .

./.venv/bin/ripple --version
# RIPPLE 0.2.3
```

### No `python3`? That is the one thing the install cannot do for you

macOS ships no Python since 12.3. RIPPLE's own dependencies (fastapi, uvicorn, httpx, PyYAML) are installed by pip; Python is not. `./install.sh` says so and prints the two lines that fix it — copy one into Terminal:

```bash
xcode-select --install      # Apple's Command Line Tools, brings python3
brew install python@3.13    # or Homebrew, if you have it
```

Nothing else is missing: no compiler, no `uv`, no `pipx`.

The distribution is named `ripple-proxy` (the PyPI name `ripple` belongs to unrelated projects); the import package and the console script are both `ripple`. The dashboard, its stylesheet and all 16 language catalogs travel inside the wheel.

### `pip install .` works on an old venv, `pip install -e .` does not

A bare `python3 -m venv` on macOS 3.9.6 gives you pip 21.2.4 and setuptools 58.0.4. `pip install .` works there, because the build runs in an isolated environment that fetches a current `setuptools`. `pip install -e .` does not:

```
ERROR: File "setup.py" or "setup.cfg" not found. Directory cannot be installed in editable mode: /Users/you/ripple
(A "pyproject.toml" file was found, but editable mode currently requires a setuptools-based build.)
```

If you want an editable install — you are changing the code — upgrade the build tools first:

```bash
./.venv/bin/python -m pip install -U pip setuptools
./.venv/bin/python -m pip install -e .
```

### With uv

```bash
uv venv .venv
uv pip install --python .venv/bin/python .
```

---

## 3. First run: `ripple init`

```bash
./.venv/bin/ripple init
```

`init` asks six things and writes two files. A run against a single local node looks like this; anything in brackets is the default, and a line without an answer took it. (The configuration check at the end is shortened here to its per-node block.)

```
RIPPLE init — first-run configuration
config:   /Users/you/ripple/config.yaml
key store: /Users/you/.ripple/keys.yaml

Port [8010]:
port: 8010
discovered 1 node(s):
  local  http://127.0.0.1:8000  23 model(s)
Use these nodes? [Y/n]:
node 1/1 (http://127.0.0.1:8000) name [local]: alpha
node 1/1 (http://127.0.0.1:8000) weight [1]:
node 1/1 (http://127.0.0.1:8000) models (comma separated; empty = the chat-capable ones, `all` = every model the node offers):
Site name (room, building or city; empty = local) [local]:
Site networks (CIDR, comma separated) [192.0.2.0/24]:
site local: local — 192.0.2.0/24
  loopback: alpha — this machine, no site: written (loopback is in no site's networks; `ripple doctor` reports SKIP)
Use the oMLX key from $OMLX_API_KEY? [Y/n]:
oMLX key: read from $OMLX_API_KEY
node alpha: allow-list = 21 chat-capable model(s); left out 2 that are not chat models: MarkItDown (markitdown), Qwen3-Embedding-4B-4bit-DWQ (embedding) — name them (or answer `all`) to route them
RIPPLE admin key (empty = generate a 32-hex one):

wrote /Users/you/ripple/config.yaml (mode 0600)
RIPPLE admin key — shown once, store it now:
  4f1c8a2b7d3e90516caf42b8de710593
  (also in config.yaml at auth.admin_key; it opens /keys and /admin/*)

wrote /Users/you/.ripple/keys.yaml (mode 0600)

client key "first-client" — shown once, store it now:
  rip-EXAMPLE00000000000000000000000

  use it as:  Authorization: Bearer <the key above>
  later only the masked form is shown; rotate it on the /keys page with the admin key.

— configuration check —
[alpha] role=worker site=- weight=1.0 target=100%
  address:  http://127.0.0.1:8000   status: healthy
  node_id:  4b7d1e0a-9c62-4f38-8a15-2e5c9d7f3b61
  version:  0.8.0rc1   rtt: 0.8 ms
  memory:   219902325555/274877906944 bytes (80.0%), guard=on
  models:   23 offered, 3 loaded

— one real request through the new configuration —
test request: 200 — model qwen3-coder-30b — {"id":"chatcmpl-9f3c1a2b","object":"chat.completion",…}

RIPPLE is configured. Start it with:  ripple --config /Users/you/ripple/config.yaml
```

### What the questions mean

**Port.** Where the proxy listens (`listen_host: 0.0.0.0`, so on every interface). If the port is taken, `init` names the process holding it and offers the next free one:

```
Port [8010]:
port 8010 is already in use by PID 48911 (python3.13)
Use port 8011 instead? [Y/n]:
port: 8011
```

Take the suggestion, or answer `n` and type a port. Either way the rest of this guide assumes `8010` — substitute yours everywhere, including the client base URL and `ripple doctor --url`. Do not stop the process that holds the port just to keep the number.

**Nodes.** Without `--host`, `init` probes exactly one address, `http://127.0.0.1:8000`, and nothing else. A network sweep never happens by itself; that is a separate, explicit command:

```bash
./.venv/bin/ripple discover --scan 192.168.1.0/24
```

`discover` prints one line per node with address, `node_id`, model count, latency and whether admin rights exist; `--json` gives the same as data, `--address` probes a specific node instead of sweeping. Identity comes from `GET /api/cluster/node_id`, never from the address — a node that moved gets found again. An address that answers nothing still becomes a node in the configuration: a node that is down right now is exactly the one you want configured today, so it is picked up when it returns.

**Name, weight, models.** The name is the stable key for thread slots, affinity and every log line; pick something you will recognise in a log. Weight is the target share of new threads — `3` and `2` mean 60 % / 40 %. The models answer is an allow-list: empty takes the default, which is the **chat-capable** models the node offers — everything whose `model_type` is a chat type (`llm`, `vlm`, …). oMLX serves utility engines beside them (`markitdown` converts documents, `embedding` is an embedding model); they are legitimate but they are not threads to balance, so they stay out unless you name them. `init` says in one line what it allowed and which models it left out, with their type — the empty answer is a decision you can read, not a default. Answer `all` to keep `models` empty on purpose: every model the node offers is then routable, including the utility engines, and `init` says how many. A list you type is written exactly as typed, and it freezes today's fleet — a model you add to oMLX next month would stay invisible in RIPPLE, with nothing saying why, which is why the chat-capable default exists rather than tonight's full list. The type is the node's own declaration, and it is not always what an operator would call a chat model: a speculative-decoding draft model (`…-drafter`) is declared `llm` and would be routed like any other. If your node carries one, name it out of the list or hide it with the model policy (manual §6.2).

**The location.** After the nodes, `init` asks where this machine stands: a name — the room, the building, the city — and the networks that belong to it, written as CIDR. The order is not cosmetic: those networks are matched against the node addresses, so the nodes have to be known first. The suggestion for the networks is derived from the interface that carries the default route (`ifconfig` on macOS, `ip -o -4 addr` on Linux); loopback (`127.0.0.0/8`) and link-local (`169.254.0.0/16`) are dropped, because an interface that carries only a self-assigned address is not a location. Where nothing can be derived, `init` asks instead of inventing `192.168.0.0/24`.

**The networks are not a search area** — `init` probes the addresses it was given and nothing else, and the networks are a label for where this machine stands. An operator who types `192.0.2.0/24` reads that as "look there", so right after the networks `init` offers the sweep:

```
Scan 192.0.2.0/24 for further oMLX nodes? (a sweep: one request per address, port 8000) [y/N]:
```

The default is **no**: a sweep is traffic on someone else's network, which is why `ripple discover` keeps it behind an explicit `--scan` as well. Answer `y` and every node the sweep finds is asked the same three questions as the one that answered on loopback — name, weight, models — and then treated exactly like it (per-node key question, allow-list, `doctor`). A node the fleet already has is skipped by `node_id`: the same oMLX answers on every address it listens on, including this machine's LAN address.

Pressing Enter takes the default `local` and the derived network. The location is written as one block — the id comes from the name, lower case with hyphens — and `site: <id>` goes **only** on a node whose address really lies inside one of the networks. A node on another network stays without a site instead of inheriting a claim that `doctor` would then have to contradict: a single local node reached over loopback keeps `site=-` while the block exists, and `init` says so in one line instead of leaving you to notice. That is the honest answer, not a gap: `127.0.0.1` means *this machine*, a site names *networks*, and loopback is in none of them — so there is nothing to compare and `ripple doctor` reports `SKIP` with the loopback as the reason (see §4). Once a second machine is configured, its address lies in a network and its `site:` is a claim that is actually checked.

A blank name means **no site**: no `sites:` block, no `site:` on any node, and nothing to warn about or check. The question's default is `local`, so a blank name is a deliberate answer (`--site-name` with a value that strips to nothing) or a hand-written configuration — pressing Enter is not it.

With invented values — documentation networks from RFC 5737 — the two questions look like this:

```
Site name (room, building or city; empty = local) [local]: Werkstatt
Site networks (CIDR, comma separated) [192.0.2.0/24, 198.51.100.0/24]:
site werkstatt: Werkstatt — 192.0.2.0/24, 198.51.100.0/24
  nodes inside it: alpha
```

What that writes — the `sites:` block and the host entry:

```yaml
sites:
- id: werkstatt
  name: Werkstatt
  networks:
  - 192.0.2.0/24
  - 198.51.100.0/24
hosts:
- name: alpha
  addresses:
  - http://192.0.2.10:8000
  weight: 1.0
  site: werkstatt
```

A site written without `networks` is accepted rather than refused: it is a name nobody can check, and `ripple doctor` says exactly that instead of pretending. Two sites whose networks overlap are a warning too — the first site in the file wins.

**The oMLX key.** `init` takes it from `$OMLX_API_KEY`, from `~/.omlx/api_key.txt`, or from your typing (not echoed). An empty answer is valid and means read-only: the configuration is written without a key and the node answers `401` on its model list. The key is never printed and never logged.

**The prefill rate (`pp_tps`).** `init` does not write it, and nothing needs it to start: `hosts[].pp_tps` is a node's measured cold-prefill rate in tokens per second, and it has exactly one job — pricing a move. When RIPPLE moves a bound thread to another node, the thread's whole prompt has to be prefilled there again, which costs `prompt_tokens / pp_tps` seconds; `placement.rebind` weighs that cost against the decode gain before it moves anything. A node without a configured rate is still a destination: since #218 the price falls back to the node's own last cold prompt and then to one background probe — 512 prompt tokens, `max_tokens: 1`, about 2 s of GPU, at most once per `placement.migrate.probe_cooldown_seconds` (900 s) per host and model — and the decision says `measuring` for the one turn that takes. `placement.rebind.default_pp_tps: 0` means *not measured*, not *infinitely fast*. Writing the number into the host entry is still worth it, because it prices the first move from the first request instead of after a probe; take it from your own measurement (`docs/measurements.md` has the method and the reference values).

**The decode curve (`placement.curve`).** The other half of a move's price is `rate_h(n)`, the per-stream decode rate at `n` concurrent streams (manual §4.2). It is measured, not configured, and kept in `placement.curve_file` (`~/.ripple/curve.json`): one point per node, model and concurrency level, written atomically with mode `0600`, and it survives a restart — which is the point, because a restart used to leave the optimizer with nothing to divide by. Since #218 the file is an optional cold-start seed and the history of what was measured, not a condition for a move: the lookup makes the aggregate non-decreasing, interpolates between measured levels, holds it constant above the highest one and clamps below the lowest, so it always returns a number. A missing file is an empty curve; a corrupt one is refused with a sentence and left untouched, because a proxy that measures again is better than one that will not start over a price list. Four keys describe the sweep that fills the levels traffic never ran (`POST /admin/nodes/{name}/calibrate?what=curve`, manual §6.3): `placement.curve.levels` (`4` — how many levels, `n = 1 … levels`), `samples_per_level` (`2` — rounds per level), `prompt_tokens` (`512`) and `max_tokens` (`128`), the fixed sizes that make two runs comparable. All four have working defaults, so a configuration written before #210 loads unchanged. The sweep itself is optional: `ripple calibrate --curve` makes the first minutes better by replacing interpolation with measurement, and nothing in the install asks for it.

### What `init` writes

| File | Content |
|---|---|
| `~/.ripple/config.yaml` (or `--config PATH`) | the configuration, mode `0600`; it names the credentials, it does not carry them |
| `~/.ripple/keys.yaml` (or `<home-dir>/.ripple/keys.yaml`) | client keys, mode `0600` |

The admin key is asked for: type one (it is used exactly as given and never echoed — only its length is reported, because a short key is a legitimate choice) or press Enter and `init` generates 32 hex characters and prints them once, in the same shape as the client key. Either way the key ends up in `~/.ripple/secrets.yaml` under `admin` (the configuration names it as `auth.admin_key_file`) and the operator ends the install holding it. The client key is printed exactly once — copy it now; afterwards only the masked form is shown. Neither key ever reaches the log file or the routing table. Finally `init` loads the configuration it just wrote, prints the routing table and sends one real completion through the proxy, because a configuration that validates is not the same as one that answers. An existing `config.yaml` or key store is never overwritten: `init` refuses, names the path, and points at `--force`.

The oMLX key is written under **both** names, on purpose — one question, two fields:

```yaml
defaults:
  api_key: …            # RIPPLE → oMLX: the client key it passes through
replication:
  admin_key: …          # the same oMLX key: admin calls and the state sampling
  # `enabled` stays false — the key alone does not switch replication on
```

`defaults.api_key` is what RIPPLE sends to the nodes for completions. `replication.admin_key` is the same key under the name the per-host state sampling (`GET /admin/api/activity`, the curves on the fleet card) and the replication admin calls read. A configuration with only the first field is why a fresh install used to show a green `ripple doctor` and an empty fleet-card history at the same time; `init` writes both so the two agree. A hand-written configuration needs both lines as well — `replication.enabled` stays at its default (`false`) until you turn replication on deliberately.

Flags (`ripple init --help`):

| Flag | Effect |
|---|---|
| `--yes` | take every default instead of asking — the same code path, so a scripted run produces what an interactive one produces |
| `--force` | overwrite an existing `config.yaml` / key store |
| `--port N` | listen port (default 8010; a busy port moves to the next free one) |
| `--host URL` | oMLX address, repeatable |
| `--name NAME` | node name; only with exactly one node |
| `--config PATH` | where to write `config.yaml` (default `~/.ripple/config.yaml`) |
| `--home-dir PATH` | home directory instead of `$HOME`; the key store goes to `<path>/.ripple/keys.yaml` |
| `--omlx-key KEY` | the oMLX key on the command line instead of the environment |
| `--no-check` | skip the final configuration check and the test request |

Exit codes: `0` configured and checked, `1` refused or cancelled (nothing written), `2` files written but the check did not pass.

---

## 4. Check the installation: `ripple doctor`

```bash
./.venv/bin/ripple doctor --config config.yaml
```

Defaults: `~/.ripple/config.yaml` (or `./config.yaml` when that is the only one), `--url http://127.0.0.1:8010`, `--timeout 10` seconds per network check. Before the proxy runs, `dashboard` and `completion` are skipped, and so are `plist` (no launchd job installed yet) and `site` — because this install's only node is reached over loopback and there is no network address to hold against the site's networks:

```
RIPPLE 0.1.0 — doctor
config: /Users/you/ripple/config.yaml   proxy: http://127.0.0.1:8010
────────────────────────────────────────────────────────────────────────
OK   python     3.13.9 (requires >= 3.9)
OK   config     /Users/you/ripple/config.yaml — 1 host(s), no warnings
SKIP rebind     one enabled node — a move needs a destination, so there is nothing to price
SKIP curve      one enabled node — a move needs a destination
OK   secrets    no credential in this file — it can be pasted as it is; the keys are named by `*_key_file` references
SKIP plist      no launchd job installed (ai.ripple.plist does not exist); `ripple -perm` installs one
OK   port       port 8010 on 127.0.0.1 is free — RIPPLE can bind it
OK   node       alpha: http://127.0.0.1:8000 answered in 9.1 ms
OK   identity   alpha: node_id 4b7d1e0a-9c62-4f38-8a15-2e5c9d7f3b61 matches the config
OK   admin      alpha: admin rights (HTTP 200 on /admin/api/activity)
SKIP site       alpha: reached over loopback (http://127.0.0.1:8000) — this machine; a site names networks and loopback is in none, so nothing was compared
OK   keys       /Users/you/.ripple/keys.yaml — 1 key(s), mode 0600, admin key set
SKIP dashboard  no RIPPLE on http://127.0.0.1:8010 — skipped
SKIP completion no RIPPLE on http://127.0.0.1:8010 — skipped
────────────────────────────────────────────────────────────────────────
14 checks: 8 OK, 0 WARN, 0 FAIL, 6 skipped
Result: OK — nothing to fix.
```

Nothing here is a `WARN`. The two checks that would be findings on a fleet are `rebind` and `curve`, and both are `SKIP` for the same reason: with one enabled node there is no destination, so there is no move to price and no curve to inventory. Add a second node and both become real, and neither can warn any more — they are inventories, not gates: `curve` reports how many measured levels the file holds, `OK` whatever the count, because a missing level is interpolated, saturated or clamped, and `WARN` only when the file itself is damaged; `rebind` names which nodes carry a configured `pp_tps` and which will be probed on first need, `OK` either way, because since #218 a node without a configured rate is priced from its own last cold prompt and, failing that, from a background probe (manual §4.2), and the decision says `measuring` for the one turn that takes. Every request is routed either way; writing the measured cold prefill into the host entry (`pp_tps: 3680`, see §3) is worth it because it prices the first move from the first request instead of after a probe.

Against a running proxy the last two run instead of being skipped, and the port line says so:

```
OK   port       port 8010 is already serving RIPPLE 0.1.0
OK   dashboard  http://127.0.0.1:8010: /healthz 200, dashboard page 7.3 kB, 1/1 node(s) healthy
OK   completion qwen3-coder-30b answered in 3661 ms via alpha ('ok')
14 checks: 11 OK, 0 WARN, 0 FAIL, 3 skipped
```

The three skipped checks are `rebind`, `curve` and `site`: the first two because one node is no destination (see above), and `site` because the node is reached over loopback, so it *is* this machine and there is no network address to hold against the site's networks. A single-machine install has nothing to verify there, and the line says exactly that instead of leaving you to guess — the same outcome `ripple init` announced when it wrote the block. With a node reached over a network and a `site:` on it, the line is an `OK` or a `WARN` per node — see below.

What is checked, in this order:

| Check | Question |
|---|---|
| `python` | interpreter version against the 3.9 floor |
| `config` | the file loads — through `load_config`, the same call `ripple --check` makes, so doctor cannot bless a file the proxy would refuse |
| `rebind` | which enabled nodes carry a configured prefill rate to start from: `OK` naming the nodes that have `pp_tps` and the ones that will be probed on first need (~2 s, manual §4.2); never `WARN`, because a node without one is measured rather than skipped; `SKIP` when rebinding is switched off or when fewer than two enabled nodes could take a thread |
| `curve` | how many concurrency levels the measured curve carries, per node, read from `placement.curve_file`: `OK` whatever the count is, because a level that is missing is interpolated, saturated or clamped rather than refused; `WARN` only when the **file** is damaged — it is refused with a sentence and left untouched; `SKIP` when rebinding is off, when fewer than two enabled nodes could take a thread, or when no model is declared on two enabled nodes |
| `secrets` | whether `config.yaml` as written carries a literal credential (`api_key`, `admin_key`, `hosts[].api_key`): `OK` when every key is a `*_key_file` reference, `WARN` naming the fields that would travel with the file |
| `plist` | whether the installed launchd job carries the oMLX key in `EnvironmentVariables`: `OK` when it carries none or the configuration asks for it, `WARN` when it carries one the configuration does not need, `SKIP` when no job is installed |
| `port` | free, already serving RIPPLE, or held by something else (that one is a `FAIL` and names the process) |
| `node` | per node: which address answered and how fast; `WARN` when it answers but reports itself unhealthy |
| `identity` | per node: the `node_id` it reports against the one in the configuration; `WARN` when the configuration has none or the node cannot be read, `FAIL` on a mismatch |
| `admin` | per node: `GET /admin/api/activity` — `200` is admin rights, `401`/`403` is read-only and a `WARN`, not an error |
| `site` | per node: the declared site against the address that actually answered — `OK` confirmed, `WARN` contradicted (both sites are named) or in none of its networks, `SKIP` when no site is declared, the node is unreachable, or it is reached over loopback (the line says which) |
| `keys` | the key store exists, parses, is mode `0600`, and an admin key is set |
| `dashboard` | `/healthz` returns RIPPLE's payload and `/` returns the dashboard page |
| `completion` | a real completion through the proxy: `/v1/models`, then one chat request |

`node`, `identity`, `admin` and `site` produce one line per node, so the total grows with the fleet — never compare it against a fixed number. Without a `sites:` block and without a `site:` on any host, `site` is a single `SKIP` line for the whole report.

The `site` check is the one that holds a claim against a measurement. The claim is `hosts[].site`; the measurement is the address the node was actually reached through — the one the proxy would use, not necessarily the first entry in `addresses`. If that address lies inside the declared site's networks, the line is `OK`. If it lies inside *another* site's networks, it is a `WARN` naming both sites, and it ends in `the node is not where the configuration says`. If it lies in none of the declared site's networks, it is a `WARN` too: the claim is not contradicted, only unconfirmed, and the usual cause is a forgotten network. A site without `networks` cannot be checked at all — that is deliberate, and `doctor` reports it rather than guessing. A node reached over loopback is the one case with no comparison at all: `127.0.0.1` is this machine, a site that contained it would contain every machine's loopback, so the line is a `SKIP` that names the loopback, and a `site:` written on such a node stays unconfirmed instead of being reported as contradicted.

`OK` means checked and fine. `WARN` means working with a limitation — a node without admin rights is the normal case for anyone who does not hold oMLX's own key, and it must not read as a broken installation; **a `WARN` does not change the exit code**. `FAIL` is exit code 1. `SKIP` means the check could not run, usually because no proxy was listening yet.

The last check decides whether the installation is usable: it sends a completion through the proxy, so a green report with a red `completion` still means nothing works.

`--json` prints the same report as data — `version`, `config`, `url`, `checks`, a `summary` with `checks`/`ok`/`warn`/`fail`/`skipped`, and `exit_code`.

---

## 5. Start it

```bash
./.venv/bin/ripple --config config.yaml
```

It logs to stderr and to the rotating file named by `log_file` (`~/Library/Logs/ripple.log` in `config.example.yaml`, 10 MB × 5 files). Other flags: `--host` and `--port` override `listen_host`/`listen_port`, `--log-level` overrides `log_level`, `--reinit` re-resolves every node address before starting.

To check the configuration and the nodes without accepting a single request:

```bash
./.venv/bin/ripple --config config.yaml --check
```

`--check` builds the fleet, binds no port, prints the per-node block and the routing table, and exits `0` if at least one node is healthy, `2` if none is.

### As a service (launchd, macOS)

```bash
deploy/install-launchd.command
```

The script frees port 8010, renders `deploy/ai.ripple.plist` (a template with `__REPO__` and `__HOME__` placeholders) into `~/Library/LaunchAgents/`, writes the oMLX key from `~/.omlx/api_key.txt` into it, sets the file to `0600`, loads the agent and checks `/healthz`. `--dry-run` prints what it would do and changes nothing; it fails loudly if the key file is not readable, because the agent cannot start without it.

The same install from the CLI, without the script:

```bash
ripple -perm        # autostart on: install the job from THIS checkout and start it
ripple shutdown -perm   # autostart off: stop the proxy, then remove the job
```

`ripple -perm` renders the template for the directory the command runs from — `ProgramArguments`, `WorkingDirectory` and the config path are this checkout, never a copy of an older plist — sets it to `0600`, bootstraps it, and reports only after `/healthz` answered. The oMLX key goes into the plist **only** when the configuration asks for it (`api_key: ${OMLX_API_KEY}`); a configuration `init` wrote names it as `defaults.api_key_file`, so the job carries no key and the line says so:

```
the job carries no oMLX key — config.yaml names it itself (defaults.api_key_file); nothing to copy into the plist
```


```
autostart: on (ai.ripple, /Users/you/Projects/ripple)
  verified: launchctl print gui/501/ai.ripple → loaded, pid 49841; /healthz answered after 0.6 s
```

A manual instance holding the port is **not** killed: the plist is installed, that process keeps running, and launchd takes over at the next login (`ripple restart` does it immediately). Running `-perm` twice is a no-op while the job is loaded and answering. A missing `config.yaml` — or a missing `~/.omlx/api_key.txt` for a configuration that asks for the variable — is refused by name, and nothing is written; a process that is not RIPPLE holding the port is named and left alone.

`ripple shutdown -perm` is the way back. It stops first — the launchd job if there is one, otherwise the listener — then removes the plist, then reads both facts back: `launchctl print gui/$(id -u)/ai.ripple` fails with `Could not find service`, and nothing listens on the port. It prints `autostart: off (ai.ripple)` plus which of the two it stopped. `ripple shutdown` **alone** stops the service but leaves the job installed, so it returns at the next login; that difference is the whole point of the flag.

Exit codes for the two words: `0` the state was reached and read back, `2` missing `config.yaml` or key file (and `-perm` combined with the wrong word), `3` the port belongs to something that is not RIPPLE, or launchd refused the plist, `4` a stop did not stop, `5` the installed job never answered `/healthz`, `6` the plist could not be written or does not lint.

```bash
launchctl print gui/$(id -u)/ai.ripple | head -20
```

The agent starts at login and restarts after a crash, but not after a clean exit. Details, the manual sequence and how to unload it: [`deploy/README.md`](../deploy/README.md).

### The `ripple` command

```bash
deploy/install-cli.command     # writes the wrapper; no sudo, no shell-profile edit
ripple status                  # running/stopped, pid, port, version, uptime, log path
ripple restart                 # stop, start, wait for the dashboard, print the seconds
ripple shutdown                # stop (the launchd job if there is one, else the listener)
ripple                         # start in this terminal, or report that it already runs
ripple update                  # fetch, run the suite, restart — only if the suite is green
ripple -perm                   # autostart on: install the job from this checkout
ripple shutdown -perm          # autostart off: stop, then remove the job
```

The installer writes a two-line wrapper into `/usr/local/bin` when that directory is writable, otherwise into `~/.local/bin`; in the second case it prints the `PATH` line to add and does not edit any profile. It is idempotent, needs no sudo, and `deploy/install-launchd.command` runs it as its last step — a fresh checkout gets the command too.

Both modes are supported and they do not fight over the port: with the launchd job loaded, `ripple` reports it and exits `0`; without a job it starts the same foreground process as `deploy/start-ripple.command`; if something else holds the port, it names the PID and exits non-zero without touching it. `ripple restart` returns only once the dashboard answers, because the socket is open before the app is ready. `ripple update` refuses a dirty tree, and a red suite leaves the running build in place. `ripple -perm` and `ripple shutdown -perm` switch autostart on and off — see §5 above; `-perm` with `start`, `status`, `restart` or `update` is a usage error, because none of them changes autostart.

The label and the port come from `RIPPLE_LABEL` (default `ai.ripple`) and `RIPPLE_PORT` (default: `listen_port` from the config), so a second instance on another port can be driven without touching the service. `RIPPLE_CONFIG`, `RIPPLE_PLIST` and `RIPPLE_UPDATE_SUITE` (the suite `update` runs, for tests) override the rest.

### Stopping it under systemd (Linux)

The process ends within 15 s of `SIGTERM`, open streams or not: the server is given the same 15 s that `ripple shutdown` allows before it sends `SIGKILL`. A unit therefore needs no `TimeoutStopSec` of its own, and `systemctl restart` returns in seconds even while a completion is streaming. A generation that is still producing when the 15 s run out is cut, not drained — the same trade the restart dialog warns about, because a stop that waits for an open SSE stream waits forever.

---

## 6. Point a client at it

The client now talks to `http://<host>:8010/v1` instead of `:8000/v1`, with a **client key** from `ripple init` (not the admin key):

```bash
curl -s http://127.0.0.1:8010/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $RIPPLE_CLIENT_KEY" \
  -H "X-Session-Id: my-session" \
  -d '{"model":"qwen3-coder-30b","messages":[{"role":"user","content":"Hello"}],"max_tokens":128}'
```

Anything that speaks the OpenAI API works: set its base URL to `http://<host>:8010/v1` and its key to a client key. Clients that read `OPENAI_BASE_URL` need nothing else.

Every answer carries `x-ripple-host` and `x-ripple-reason`:

```
x-ripple-host: alpha
x-ripple-reason: resident
```

The host is the node that answered. The reason is a short token from a fixed vocabulary — `resident` (the model was already loaded there), `cold_load` (it has to be loaded), `new_thread`, `thread` (a known conversation staying where it is), `fallback` (its node was gone, the thread moved), `model_pinned` (only one node offers this model), `degraded_host` (served from a node that missed a probe rather than failing). When a thread holds a slot, `x-ripple-thread` names it.

**`X-Session-Id` is optional and worth sending.** The placement unit is the thread, not the request: an id per conversation means RIPPLE never has to guess, and an agent that sets its own id is never moved to the wrong node. Without the header RIPPLE recognises the thread by a fingerprint of model plus first user message — the system prompt is excluded because it carries timestamps — and then by prefix similarity, which survives a compressed conversation.

**Emergency path.** If the proxy itself is down, the node still serves on `:8000`. Point the client at `http://<host>:8000/v1` — one line — and RIPPLE holds no state that would have to be recovered before you go back.

---

## 7. The dashboard

`http://<host>:8010/` — one page, no CDN, no build step, refreshed every 2 seconds.

![Fleet overview](images/dashboard-fleet.png)

At the top, a legend and then one card per node: state, role, addresses, memory against the ceiling with the 95 % admission line and the remaining headroom, `inflight` against the spill threshold, thread slots against the target share, RTT, tok/s, model counts, requests and errors. Status is colour **and** shape — circle, half circle, filled triangle, open square, droplet, cross, hollow triangle, one per state — so it stays readable in greyscale and with red-green colour blindness. Below the cards, counters for the whole fleet: requests, errors, 503/507, thread hits, new threads, rebinds, uptime.

![Models](images/dashboard-models.png)

Further down: **Models** (one row per model and node, models that are not loaded are dimmed), **Distribution** (target share against the actual share of thread slots), **Threads** (who holds a slot, idle time, remaining time), **Loads (hosts, API, models)** — three tables: per node (idle, loading, prefill and decode as exclusive seconds), per API token, per model — **Last interaction round**, and the **Operations** block: maintenance, model policy, calibration, replication, parameters, restart.

- The language is chosen in the header. The choice is stored in `localStorage['ripple_lang']`; 16 catalogs ship with the package.
- The operator panels need the admin key. Enter it on the key page, `http://<host>:8010/keys`; it stays in that tab (`sessionStorage`), is sent as a bearer token on each call, never appears in the URL and is never rendered into the page. Without it the panels say so instead of failing.
- **Maintenance** takes a node out of the pool for 30 minutes, 60 minutes or without an end. Running requests finish, new work goes to the other nodes. This is the gentle way to swap a model: drain first, then update. The same control ends the window.

---

## 8. One model across two Macs

oMLX can run **one model across both Macs**: one deployment, one engine, two
machines, one coordinator. RIPPLE shows that pair as one node — one card, one
model row, one capacity (manual §5.1 and §6.7) — and it needs a configuration
that says so.

**It replaces the fleet while it runs.** A deployment consumes both Macs, so it
cannot sit beside the productive fleet. The cluster therefore gets a **second
profile**, `~/.ripple/cluster.yaml`, and a **second RIPPLE instance**: its own
port (`8011`; the productive one keeps `8010`), its own log, and its own state
files. Every store moves, because two instances on one ledger poison each
other's numbers — the ledger, the calibration curve, the maintenance windows,
the model policy and the runtime overlay:

```yaml
listen_port: 8011
log_file: ~/Library/Logs/ripple-cluster.log
hosts:
- name: willendorf-cluster
  cluster: true                      # a declaration; the node confirms it
  node_id: <the coordinator's node_id>
  addresses:
  - address: http://127.0.0.1:8000
    node_id: <coordinator node_id>   # what this Mac answers with
  - address: http://192.0.2.9:8000
    node_id: <second Mac's node_id>  # and this one
  models: [<the model the deployment runs>]
placement:
  maintenance_file: ~/.ripple/cluster-maintenance.yaml
  model_policy_file: ~/.ripple/cluster-models.yaml
  loading:
    calibration_file: ~/.ripple/cluster-calibration.yaml
stats:
  file: ~/.ripple/cluster-host_stats.json
fleet:
  file: ~/.ripple/cluster-runtime.yaml
```

Each `node_id` is what that Mac answers on `GET /api/cluster/node_id`; the
host's own `node_id` is the coordinator, the member that carries the deployment.
`cluster: true` with fewer than two addresses, without a coordinator, or with an
unknown key is refused — `ripple --config ~/.ripple/cluster.yaml --check` says
which. The key paths are the real ones: a top-level `calibration_file:` or
`host_stats:` is not a key RIPPLE reads, and a profile written that way would
quietly write into the productive stores.

**The switch is two commands.**

```bash
ripple shutdown                                       # the productive instance, :8010
RIPPLE_CONFIG=~/.ripple/cluster.yaml ripple           # the cluster instance, :8011
```

Between them: activate the deployment in oMLX's Cluster panel and load the model
on the coordinator. The cluster instance then answers on `:8011` with one card
and `cluster ×2`; `curl -s :8011/healthz` shows `cluster: true`, `world_size: 2`
and both members. Nothing is edited in `config.yaml`, so the productive fleet is
one start away.

**Back the same way.** `oMLX → Cluster → Deactivate` (an engine already loaded
keeps running until its normal unload), unload the model on the coordinator,
stop the cluster instance with `Ctrl-C`, then:

```bash
ripple                                                # :8010, the fleet as before
```

The productive configuration was never touched, so there is nothing to restore —
only to restart. The cluster profile writes to `cluster-*` files and nowhere
else; deleting them resets the cluster instance alone.

**Do not point a client at a member's `:8000` while a deployment runs.** That
server would load the whole checkpoint for itself instead of feeding the
deployment — a second copy of the model, not a share of it. Clients talk to
`:8011`.

---

## 9. Keys

| Key | Where | What it opens |
|---|---|---|
| Admin key | `config.yaml` → `auth.admin_key` (typed at `init`, or generated there — 32 hex) | `/admin/*` and `/keys`: maintenance, model policy, calibration, replication, key management |
| Client keys | `~/.ripple/keys.yaml`, mode `0600` | `Authorization: Bearer …` on `/v1/*` |
| oMLX key | `defaults.api_key`, or `hosts[].api_key` per node; `${VAR}` is expanded | RIPPLE → oMLX |

Client keys are shown in full exactly once, at creation. On `/keys` you can create one (name, kind — `interactive`, `batch`, `one-shot` — and an optional model list), rotate it, disable it and revoke it; every one of those calls requires the admin key. Rotating prints the new value once, like creation does.

A refused admin key is reported as a refused key, not as a broken panel: the usual cause is a rotation (`ripple init --force` writes a new `auth.admin_key`), and the open tab must be given the current one from `config.yaml`.

**One trap worth naming:** do not set `auth.admin_key` to the same value as the oMLX key. A hand-made configuration invites it, and then one leaked admin key opens both the proxy's admin routes and every oMLX node behind it. `ripple init` asks for (or generates) a separate key for exactly this reason.

---

## 10. Troubleshooting

**Everything answers 401.** The oMLX key is missing or wrong. This includes `GET /v1/models`, which is what makes the failure look like a proxy problem:

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  -H "Authorization: Bearer $OMLX_API_KEY" http://127.0.0.1:8000/v1/models
```

`200` means the node is fine and RIPPLE's key is not. Put the key in `defaults.api_key` (or in `hosts[].api_key` for one node) and restart.

**The proxy does not start on Python 3.9.** FastAPI evaluates the annotations of a route handler when it builds the app, and `minutes: float | None` raises `TypeError: unsupported operand type(s) for |` there. Every module imported cleanly, so neither an import check nor `--check` could see it; the traceback appears only at startup, inside FastAPI's route setup. Fixed in 0.1.0 — the annotation is `Optional[float]` now, with a static test that runs on every interpreter. On an older build, run on 3.10+ or upgrade.

**A response with empty `content` and only `reasoning_content`.** The token budget was too small and a thinking model spent all of it on reasoning:

```json
{"choices":[{"message":{"role":"assistant","content":"",
  "reasoning_content":"The user asks to reply with the single word: ok. So I should"},
  "finish_reason":"length"}],
 "usage":{"completion_tokens":16,"completion_tokens_details":{"reasoning_tokens":16}}}
```

`finish_reason: length` with `completion_tokens` equal to `reasoning_tokens` is the signature. Use at least `max_tokens: 128` for a thinking model. A model that answers with reasoning only is not broken — it answered, the budget ran out before the visible part.

**A healthy node but no models in the proxy.** Two causes: the key is missing (see the 401 above), or `models:` in the configuration is too narrow. A written list is an allow-list; empty means everything the node offers. `ripple doctor` shows per node what is offered and what is loaded, and `--check` prints the routing table.

**HTTP 503 naming a model.** The eviction guard refused. `model_locked` means the model's memory is held by a model the operator locked, and the message names it plus the endpoint that unlocks it (`DELETE /admin/models/<model>/lock`). `conflict` means no node could take the request without evicting a model a running thread holds; the message lists each node with its reason. Both are deliberate: an honest 503 beats silently evicting a session someone is using. Options: take the node into maintenance, wait for the running threads to finish, or send the request to a node that offers the model.

**The dashboard has no translations or no styles.** The wheel was built without the static data. Check the catalogs:

```bash
ls .venv/lib/python*/site-packages/ripple/static/i18n/*.json | wc -l   # 16
```

Fewer than 16 means a broken wheel — reinstall from a clean checkout.

**`doctor` warns on `admin`.** The node answered, but `GET /admin/api/activity` returned `401` or `403`: the configured key is not oMLX's own key. That is normal for a node you do not administer, and not an error. What you lose is maintenance control, model policy and the resident model sizes — and with them the eviction forecast, which switches itself off visibly rather than silently: `eviction_guard: false` in `/healthz` and a banner on the dashboard.

**Port already in use.** `init` names the process (PID and name, from `lsof`) and offers the next free port. `doctor` reports a held port as `FAIL` and names the holder too. Do not kill a running proxy to get the port back — pick another one.

---

## 11. Where things live

| Path | Content |
|---|---|
| `config.yaml` | the configuration, mode `0600`, contains the admin key |
| `~/.ripple/keys.yaml` | client keys, mode `0600` |
| `~/.ripple/maintenance.yaml` | maintenance windows (which node is out, until when) |
| `~/.ripple/models.yaml` | model policy: `(node, model)` switched off or hidden |
| `~/.ripple/calibration.yaml` | calibration samples for cold-load estimates |
| `~/.ripple/curve.json` | the measured decode curve: per node, model and concurrency level the rate, its sample count, when it was measured, and whether it came from live traffic or a sweep (`source`, `live` or `calibration`); an optional cold-start seed and the history of what was measured, never a condition for a move (#218) |
| `~/.ripple/host_stats.json` | per-node counters (idle, loading, prefill, decode) |
| `~/.ripple/runtime.yaml` | the runtime overlay: nodes added or disabled at the page, and the routing policy set there |
| `~/Library/Logs/ripple.log` | the log, rotating 10 MB × 5 |

Every operator store can be moved in the configuration: `placement.maintenance_file`, `placement.model_policy_file`, `placement.loading.calibration_file`, `placement.curve_file`, `auth.keys_file`, `stats.file`, `fleet.file` (the runtime overlay) and `log_file` for the log. Nothing is written next to the code.

`~/.ripple/runtime.yaml` is an **overlay**, never a replacement: `config.yaml` stays the baseline and RIPPLE never writes into it. The file carries three blocks —

```yaml
hosts:
  overrides:            # a host from config.yaml, changed at the page
    alpha: {weight: 2.0}
  nodes:                # a machine added at the page (deletable again)
    M5-beta: {addresses: ["http://192.0.2.40:8000"]}
policy:                 # routing policy set at the page (issue #78)
  affinity: {ttl_seconds: 900}
  placement: {rebind: {max_per_hour: 6}}
```

— and is written atomically (`.tmp`, fsync, rename) with mode `0600`, because an overlay node may carry an oMLX key. An override may change only the operator's decisions for a host — `enabled`, `weight`, `site`, `spill_threshold`, `prefer_resident` — never its identity (address, `node_id`, key, backend, limits): a machine the page can redefine is a machine that can silently become another one.

Since issue #78 the routing policy can be set without editing the file at all: `PATCH /admin/config/{dotted.path}` sets one value (for example `affinity.ttl_seconds` or `hosts.alpha.weight`) and `DELETE` on the same path drops the override so the value from `config.yaml` applies again. Both are behind `auth.admin_key` and both go through the loader's own parser, so a value that would be refused at start-up is refused here with the same message. A weight change applies to new threads only — the running ones keep their host until they end — so a change that would place them differently asks for confirmation and names how many threads would move.

A `fleet.yaml` from before the rename is still read, once, with a warning; the first write creates `runtime.yaml`. Nothing else is migrated.

To uninstall:

```bash
launchctl bootout gui/$(id -u)/ai.ripple      # if it runs as a service
rm ~/Library/LaunchAgents/ai.ripple.plist
rm -rf ~/.ripple
rm -rf /path/to/ripple                        # the checkout and its .venv
```

Nothing else is left behind — no system-wide files, no daemon, no state outside those paths.

---

## 12. Where to read more

- [`README.md`](../README.md) — what RIPPLE does, the routing rules in detail, the configuration shape.
- [`docs/manual-en.md`](manual-en.md) — the operator's manual: every panel and every control, what it costs and what can go wrong (§4 is the optimizer, §6.6 covers the key page).
- [`docs/requirements.md`](requirements.md) — the specification: every rule with its number, and why it is a rule.
- [`docs/commissioning.md`](commissioning.md) — putting it into operation, including how to switch a client over and roll back.
- [`docs/dashboard-design.md`](dashboard-design.md) — what the page shows and why, down to the individual panel.
- [`docs/olla-evaluation.md`](olla-evaluation.md) — the measured evaluation of an off-the-shelf proxy, and why this one exists instead.
- [`SECURITY.md`](../SECURITY.md) — how to report a vulnerability, and the weaknesses that are stated on purpose (no TLS, LAN only).
- [`config.example.yaml`](../config.example.yaml) — every knob with a comment; the reference when you want more than `init` writes.
- [`CONTRIBUTING.md`](../CONTRIBUTING.md) and [`CHANGELOG.md`](../CHANGELOG.md) — how to work on it, and what changed between versions.
