/* RIPPLE dashboard — behaviour (FA-22).
 *
 * One file, no framework, no build step, no CDN. It reads `/healthz`, `/stats`
 * and `/config` and patches the DOM every two seconds. It never reloads the
 * page: the decision log keeps its scroll position, the tooltips keep working
 * and nothing flickers (see `apply()` at the bottom).
 *
 * The design is `docs/dashboard-mockup.html`, the reasoning behind it
 * `docs/dashboard-design.md`. Two rules from there show up everywhere below:
 *
 *   - Every number is wrapped in `T(key, …)`, so it carries its definition and
 *     the endpoint + field it came from. A number without a source is not a
 *     number, it is a rumour.
 *   - Two memory bases are never mixed: the card shows `used_bytes_measured`
 *     (sum of `actual_size`), the guard decides on `used_bytes` (the estimate).
 *     Fill, occupancy and reserve come from the measurement; the dashed hard
 *     threshold and the bar's colour come from the estimate.
 */
'use strict';

const $ = id => document.getElementById(id);

/* ── Languages (issue #17) ───────────────────────────────────────────────── */
/* `ripple/static/i18n/en.json` is the source: every label, every sentence
   and every tooltip lives there under a flat id, `de.json` has exactly the
   same key set. Both catalogs come with the page at startup
   (FA-22: nothing from the network), after that a tick still costs exactly
   /healthz, /stats and /config.

   Language order: a choice in the GUI (`localStorage['ripple_lang']`),
   else `navigator.languages` — the first supported entry wins —,
   else English. A missing id falls back to English and is named once
   in the console; it never becomes an empty string. */
const LANGS = [
  /* `locale` is the Intl tag: German stays de-AT (what the page had hardcoded
     before this issue), English is en-US — the default of Intl for "en", with
     dot as thousands separator and a 12-hour clock. */
  {code: 'de', label: 'Deutsch', flag: '\u{1F1E9}\u{1F1EA}', locale: 'de-AT'},
  {code: 'en', label: 'English', flag: '\u{1F1EC}\u{1F1E7}', locale: 'en-US'},
  /* tr/fr: drafts, no native speaker has read them (docs/dashboard-design.md §10).
     `locale` is the Intl tag: Turkish groups with a dot and separates decimals with a
     comma, French groups with a narrow space — both the CLDR default,
     hence no entry in GROUP_DOT. */
  {code: 'tr', label: 'Türkçe', flag: '\u{1F1F9}\u{1F1F7}', locale: 'tr-TR'},
  {code: 'fr', label: 'Français', flag: '\u{1F1EB}\u{1F1F7}', locale: 'fr-FR'},
  {code: 'it', label: 'Italiano', flag: '\u{1F1EE}\u{1F1F9}', locale: 'it-IT'},
  {code: 'es', label: 'Español', flag: '\u{1F1EA}\u{1F1F8}', locale: 'es-ES'},
  {code: 'pt', label: 'Português', flag: '\u{1F1F5}\u{1F1F9}', locale: 'pt-PT'},
  {code: 'ru', label: 'Русский', flag: '\u{1F1F7}\u{1F1FA}', locale: 'ru-RU'},
  /* The nine languages from 2026-11-16: drafts, machine-made, no native
     speaker has read them (docs/dashboard-design.md §10). The
     `locale` is the Intl tag; numbers and times come from `Intl`, only
     German has its own rule with GROUP_DOT. */
  {code: 'zh', label: '中文', flag: '\u{1F1E8}\u{1F1F3}', locale: 'zh-CN'},
  {code: 'pl', label: 'Polski', flag: '\u{1F1F5}\u{1F1F1}', locale: 'pl-PL'},
  {code: 'hu', label: 'Magyar', flag: '\u{1F1ED}\u{1F1FA}', locale: 'hu-HU'},
  {code: 'cs', label: 'Čeština', flag: '\u{1F1E8}\u{1F1FF}', locale: 'cs-CZ'},
  {code: 'sk', label: 'Slovenčina', flag: '\u{1F1F8}\u{1F1F0}', locale: 'sk-SK'},
  {code: 'sl', label: 'Slovenščina', flag: '\u{1F1F8}\u{1F1EE}', locale: 'sl-SI'},
  {code: 'hr', label: 'Hrvatski', flag: '\u{1F1ED}\u{1F1F7}', locale: 'hr-HR'},
  {code: 'el', label: 'Ελληνικά', flag: '\u{1F1EC}\u{1F1F7}', locale: 'el-GR'},
];
const FALLBACK = 'en';
const LANG_KEY = 'ripple_lang';
const catalogs = {};          // code → {id: text}
const i18nWarned = new Set();
let lang = FALLBACK;

const supported = code => {
  const base = String(code || '').toLowerCase().split('-')[0];
  return LANGS.some(l => l.code === base) ? base : null;
};
const langInfo = () => LANGS.find(l => l.code === lang) || LANGS[1];
const locale = () => langInfo().locale;

/* Like `t`, but the fallback is a text, not an id (#144): if the sentence is
   missing from the catalog, the English one from the schema comes up. `t` would
   show `params.help.x` here — and that is the difference between "translated"
   and "translated once someone gets around to it". */
function tOr(id, fallback) {
  const cat = catalogs[lang] || {};
  const s = cat[id] !== undefined ? cat[id] : (catalogs[FALLBACK] || {})[id];
  return s === undefined ? fallback : s;
}

/* `{name}` placeholders; a missing value stays as `{name}`, so the gap is
   visible instead of becoming half a sentence. */
const fill = (s, params) => String(s).replace(/\{(\w+)\}/g, (m, k) =>
  (params[k] === undefined || params[k] === null) ? m : String(params[k]));

function t(id, params) {
  const cat = catalogs[lang] || {};
  let s = cat[id];
  if (s === undefined) {
    s = (catalogs[FALLBACK] || {})[id];
    if (s === undefined) {
      if (!i18nWarned.has(id)) {
        i18nWarned.add(id);
        console.warn('i18n: unknown message id "' + id + '"');
      }
      return id;                      // never an empty string
    }
    if (!i18nWarned.has(id)) {
      i18nWarned.add(id);
      console.warn('i18n: no "' + lang + '" text for "' + id + '", using English');
    }
  }
  return params ? fill(s, params) : s;
}

/* Both catalogs at startup; a missing catalog is named and the page keeps
   running with ids instead of staying empty. */
async function loadCatalogs() {
  await Promise.all(LANGS.map(async l => {
    try {
      const r = await fetch('/static/i18n/' + l.code + '.json');
      if (!r.ok) throw new Error('HTTP ' + r.status);
      catalogs[l.code] = await r.json();
    } catch (e) {
      catalogs[l.code] = catalogs[l.code] || {};
      console.warn('i18n: catalog ' + l.code + ' not loaded — ' + (e && e.message ? e.message : e));
    }
  }));
}

/* The shell carries ids, not text: `data-i18n` (text) and `data-i18n-html`
   (the few paragraphs with <b>/<code>). Both are filled at startup and after
   every language switch — one HTML, not a copy per language. */
const shellNodes = attr => (typeof document.querySelectorAll === 'function'
  ? Array.from(document.querySelectorAll('[' + attr + ']')) : []);

function fillShell() {
  for (const el of shellNodes('data-i18n')) el.textContent = t(el.getAttribute('data-i18n'));
  for (const el of shellNodes('data-i18n-html')) el.innerHTML = t(el.getAttribute('data-i18n-html'));
  for (const el of shellNodes('data-i18n-aria')) el.setAttribute('aria-label', t(el.getAttribute('data-i18n-aria')));
  /* The glossary button carries the chosen language in its `href` (#226): the
     page is rendered by the server and cannot see `localStorage['ripple_lang']`,
     `?lang=` is the only way to tell it the language. The
     shell keeps `/glossary` as target so the link opens without a script. */
  const gloss = $('glossLink');
  if (gloss && gloss.setAttribute) gloss.setAttribute('href', '/glossary?lang=' + lang);
  if (document.documentElement && document.documentElement.setAttribute) {
    document.documentElement.setAttribute('lang', lang);
  }
  /* #344: `sec.load.hint` is a `data-i18n` node; the pass above resets it
     to the bare catalog text. The composed hint with the period (see
     `paintLoadHint`) must therefore be restored after every language switch
     — the next tick does it via `renderLoad`, and this line does it already
     here, so no bare hint stands between `fillShell()` and the
     next tick. */
  paintLoadHint(last && last.h);
}

const storedLang = () => {
  try { return supported(localStorage.getItem(LANG_KEY)); } catch (e) { return null; }
};
const systemLang = () => {
  const nav = typeof navigator === 'undefined' ? null : navigator;
  const list = (nav && (nav.languages && nav.languages.length ? nav.languages : [nav.language])) || [];
  for (const tag of list) { const c = supported(tag); if (c) return c; }
  return null;
};

/* A language switch refills the shell and renders the last dataset again
   — the same path as a tick, so the same DOM shape. */
function applyLang(code) {
  lang = supported(code) || FALLBACK;
  fillShell();
  /* The chip in the header carries its tooltip from the catalog and its state
     in the attribute: `fillShell()` writes the word, `adminPaint()` the rest
     (#130). */
  adminPaint();
  if (last) render(last.h, last.s, last.c);
  const sel = $('langSel');
  if (sel && sel.value !== lang) sel.value = lang;
}

function chooseLang(code) {
  const c = supported(code) || FALLBACK;
  try { localStorage.setItem(LANG_KEY, c); } catch (e) { /* privater Modus */ }
  applyLang(c);
}

/* ── Tabs (issue #56, five since #73) ─────────────────────────────────────── */
/* Five tabs, one state: the URL hash. `activeTab` is only the last
   read answer, not the truth — the hash is read (at startup and on
   every `hashchange`), and nothing is read from the DOM: the 2 s patch
   replaces nodes, a tab held in a class on the container would be gone
   after a tick. The hash survives reload and language switch because the
   browser keeps it.

   `#fleet` is the default: no hash and every unknown hash land there.
   The numbers 1…6 stay in the headings (anchor to the requirement),
   the tab names come from the catalog (`tab.*`). Since #73
   there are five: the thread registry grew out of the fleet tab.
   Since #71 a sixth, `Knoten` — appended so the reading order 1–6
   stays unchanged and `Betrieb` keeps the maintenance blocks 6.1…6.6. */
const TABS = ['fleet', 'models', 'threads', 'history', 'ops', 'nodes'];
const DEFAULT_TAB = 'fleet';
let activeTab = DEFAULT_TAB;

/* The hash, read without navigation: `location` can be missing in a test
   environment or throw, and a missing hash is not an error. */
function hashTab() {
  let raw = '';
  try {
    raw = (typeof location !== 'undefined' && location && location.hash)
      ? String(location.hash) : '';
  } catch (e) { raw = ''; }
  const name = raw.replace(/^#/, '').trim().toLowerCase();
  return TABS.indexOf(name) === -1 ? DEFAULT_TAB : name;
}

/* What the bar and the panels should show — pure, so the test harnesses
   can measure it without having the shell. */
function tabView(name) {
  const active = TABS.indexOf(name) === -1 ? DEFAULT_TAB : name;
  return TABS.map(id => ({id: id, selected: id === active, hidden: id !== active}));
}

/* The hash is written, not storage: `replaceState` creates no history
   entry (the back button should leave the page, not page through
   five tabs) and fires no `hashchange`. Without `history` the hash
   stays the second path. */
function writeHash(name) {
  try {
    if (typeof history !== 'undefined' && history &&
        typeof history.replaceState === 'function') {
      history.replaceState(null, '', '#' + name);
    } else if (typeof location !== 'undefined' && location) {
      location.hash = name;
    }
  } catch (e) { /* an environment without URL must not stop the page */ }
}

function paintTabs() {
  const view = tabView(activeTab);
  for (const btn of shellNodes('role="tab"')) {
    const row = view.filter(v => v.id === btn.getAttribute('data-tab'))[0];
    if (!row) continue;
    btn.setAttribute('aria-selected', row.selected ? 'true' : 'false');
    btn.setAttribute('tabindex', row.selected ? '0' : '-1');
  }
  for (const panel of shellNodes('role="tabpanel"')) {
    const row = view.filter(v => v.id === panel.getAttribute('data-tab'))[0];
    if (!row) continue;
    if (row.hidden) panel.setAttribute('hidden', '');
    else panel.removeAttribute('hidden');
  }
  /* `Betrieb` is a collapsed `<details>`: as its own tab the content would be
     a single line. The tab expands it — exactly what the operator used to do
     by hand —, and its `toggle` event then reads the rules without a line
     (#16). Without an admin key that costs no request. */
  if (activeTab === 'ops') {
    const ops = $('ops');
    if (ops && ops.open === false) ops.open = true;
  }
}

/* `write: false` for the path from hash into page: the hash is already the
   truth there, and an unknown hash must not be overwritten. */
function setTab(name, opts) {
  const next = TABS.indexOf(name) === -1 ? DEFAULT_TAB : name;
  const changed = next !== activeTab;
  activeTab = next;
  if ((!opts || opts.write !== false) && changed) writeHash(next);
  paintTabs();
  return activeTab;
}

/* The hash changed (reload, back button, typed by hand). */
function applyHash() { return setTab(hashTab(), {write: false}); }

/* A hash change without reload — the back button, a bookmark, a typed
   address — must move the tab along, or the address would show something
   else than the page. `writeHash` writes via `replaceState` and therefore
   fires no `hashchange`: no loop. */
if (typeof window !== 'undefined' && window.addEventListener) {
  window.addEventListener('hashchange', applyHash);
}

document.addEventListener('click', ev => {
  const btn = ev.target && ev.target.closest ? ev.target.closest('[role="tab"]') : null;
  if (!btn) return;
  setTab(btn.getAttribute('data-tab'));
});
/* Arrow keys as in every tablist pattern: they switch the tab, not just
   the focus. Escape stays with the tooltip. */
document.addEventListener('keydown', ev => {
  if (ev.key !== 'ArrowRight' && ev.key !== 'ArrowLeft') return;
  const btn = ev.target && ev.target.closest ? ev.target.closest('[role="tab"]') : null;
  if (!btn) return;
  const i = TABS.indexOf(btn.getAttribute('data-tab'));
  if (i === -1) return;
  if (ev.preventDefault) ev.preventDefault();
  const next = TABS[(i + (ev.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length];
  setTab(next);
  const el = $('tab-' + next);
  if (el && typeof el.focus === 'function') el.focus();
});

const esc = s => String(s === null || s === undefined ? '—' : s)
  .replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
/* Numbers follow the language: 1.234,5 in German, 1,234.5 in English. The
   formatters are built once per (language, decimals). */
const numFmts = new Map();
const numFmt = d => {
  const k = lang + ':' + d;
  let f = numFmts.get(k);
  if (!f) {
    f = new Intl.NumberFormat(locale(), {minimumFractionDigits: d, maximumFractionDigits: d});
    numFmts.set(k, f);
  }
  return f;
};
const nf = (v, d = 0) => (v === null || v === undefined || Number.isNaN(Number(v))) ? '—'
  : withGrouping(numFmt(d).format(Number(v)));
/* CLDR groups German with a narrow space since 2021
   (`1 234,5`). The operator documents and the acceptance of this issue write
   `1.234,5`; the dot therefore stays the thousands separator. Decimal separator and
   digit count still come from Intl — only the thousands separator is
   replaced, and only in German. */
const GROUP_DOT = {de: /[\u00a0\u202f\u2009 ]/g};
const withGrouping = s => (GROUP_DOT[lang] ? s.replace(GROUP_DOT[lang], '.') : s);
/* Context size in tokens, short: `70,3k` / `1,2M`. A thread line is one
   line, not a column — the full number (`70.349`) would be three digits
   wider than any other value there. The tip names it in full. (#347) */
const fmtTok = v => {
  const n = Number(v);
  if (!isFinite(n) || n <= 0) return '—';
  if (n >= 1e6) return nf(n / 1e6, 1) + 'M';
  if (n >= 1000) return nf(n / 1000, 1) + 'k';
  return nf(n);
};
/* Times likewise: the snapshot and the time column of the decision
   log come from Intl instead of a fixed locale. */
const timeFmts = new Map();
const timeFmt = () => {
  let f = timeFmts.get(lang);
  if (!f) {
    f = new Intl.DateTimeFormat(locale(), {hour: '2-digit', minute: '2-digit', second: '2-digit'});
    timeFmts.set(lang, f);
  }
  return f;
};
const clock = d => timeFmt().format(d);
/* A measurement window’s deadline ends on the minute, not the second
   (#283): the same locale as `clock`, just without seconds. Own map, because the
   key of `timeFmts` is the language alone. */
const hmFmts = new Map();
const clockHM = d => {
  let f = hmFmts.get(lang);
  if (!f) {
    f = new Intl.DateTimeFormat(locale(), {hour: '2-digit', minute: '2-digit'});
    hmFmts.set(lang, f);
  }
  return f.format(d);
};
/* `decisions[].ts` is the instant, `decisions[].time` only the finished
   string from the server; where `ts` is missing, it stays as is. */
const logTime = x => (typeof x.ts === 'number' ? clock(new Date(x.ts * 1000)) : x.time);
const gb = b => (b === null || b === undefined) ? '—' : nf(b / 1e9, 1);
const pct = v => (v === null || v === undefined) ? '—' : nf(v * 100, 1);
const pctP = v => (v === null || v === undefined) ? '—' : nf(v * 100, 1) + ' %';
/* A number from /config in the page’s language: integers without decimals,
   otherwise as many places as it has (at most three). Before, the raw JS
   value stood here — in the German view `0.95` instead of `0,95`. */
const fmtNum = v => {
  if (typeof v !== 'number' || !isFinite(v)) return v === null || v === undefined ? '—' : String(v);
  const frac = (String(v).split('.')[1] || '').length;
  return nf(v, Number.isInteger(v) ? 0 : Math.min(3, frac));
};
const signed = v => (v > 0 ? '+' : '') + nf(v * 100, 1);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
/* As measured, not rounded: the fit's intercept is the number that matters. */
const num = v => (v === null || v === undefined) ? '—' : String(v);
const sleep = ms => new Promise(r => setTimeout(r, ms));
/* ── The page’s clock (issue #34) ─────────────────────────────────────────── */
/* Two numbers on the page are deadlines: the remaining time of a load and
   that of a thread. Both count down locally, but against the server’s
   clock: `server_time` comes with every /healthz, and `offset = server_time −
   browser_now` is set anew on every fetch. A browser on another
   machine with a skewed clock still counts correctly. */
let clockOffset = 0;                       // server_time − browser_now, in seconds
const browserNow = () => Date.now() / 1000;
const pageNow = () => browserNow() + clockOffset;

function anchorClock(h) {
  const server = h && h.server_time;
  if (typeof server === 'number' && isFinite(server)) clockOffset = server - browserNow();
  return clockOffset;
}

/* One place fetches `/healthz`: the 2 s tick and the wait after a restart read
   the same payload through the same call, so the page never has two ideas of
   what the service looks like (issue #25). It also re-anchors the clock (#34).
   Since #259 the call carries the period of the load block — except for its
   default: without `period`, the server reads the ledger since the last reset,
   and that is exactly `reset`. The default therefore stays the same call as before
   #259 (an old server understands it unchanged), and every other choice goes
   as `?period=`. The literal `/healthz` stays, so the check
   "the page fetches nothing but its own endpoints" sees the path. */
const getHealth = () => fetch('/healthz' + (loadPeriod && loadPeriod !== 'reset'
    ? '?period=' + loadPeriod : ''))
  .then(r => r.json()).then(h => {
    anchorClock(h);
    return h;
  });

/* ── Deadlines: a number counting down (issue #34) ─────────────────────────── */
/* Every element showing a deadline carries `data-deadline` (absolute end in
   epoch seconds) and `data-deadline-kind` (how the text reads). The 1 s tick
   writes only `textContent` of that element: no block is re-rendered,
   so no flicker, no scroll jump, no lost tooltip and no new node —
   after a 2 s render the list is queried again, so the tick
   sees the new nodes. */
const pad2 = n => String(n).padStart(2, '0');

/* `m:ss` above one minute, `n s` below — the shape the acceptance asks for. */
const countdown = sec => {
  const s = Math.max(0, Math.round(sec));
  return s >= 60 ? Math.floor(s / 60) + ':' + pad2(s % 60) : s + ' s';
};
/* Threads: minutes above one minute, seconds below. */
const countdownMin = sec => {
  const s = Math.max(0, sec);
  return s >= 60 ? nf(Math.max(1, Math.round(s / 60)), 0) + ' min' : Math.ceil(s) + ' s';
};

function deadlineText(kind, remaining) {
  if (kind === 'thread') {
    /* At 0 the thread is not gone, but due: the TTL clears it within
       30 s — the page says "free" instead of a number that does not exist. */
    return remaining > 0 ? t('threads.remaining', {t: countdownMin(remaining)})
                         : t('threads.free');
  }
  /* A load ends by oMLX’ own signal (docs/loading-state.md),
     not by our arithmetic: at 0 this reads "overdue", never "done"
     and never a negative number. */
  return remaining > 0 ? t('load.remaining', {t: countdown(remaining)})
                       : t('load.overdue', {t: countdown(-remaining)});
}

const deadlineNodes = () => (typeof document.querySelectorAll === 'function'
  ? Array.from(document.querySelectorAll('[data-deadline]')) : []);

function paintDeadlines() {
  const now = pageNow();
  for (const el of deadlineNodes()) {
    const at = Number(el.getAttribute('data-deadline'));
    if (!isFinite(at)) continue;
    const text = deadlineText(el.getAttribute('data-deadline-kind'), at - now);
    if (el.textContent !== text) el.textContent = text;
  }
}

let deadlineTimer = null;
function startDeadlines() {
  if (deadlineTimer !== null) return;
  deadlineTimer = setInterval(paintDeadlines, 1000);
}

/* ── Sources: what a tooltip cites ───────────────────────────────────────── */
/* Only the source stays here — field paths and endpoints are not
   translated, they are names, not sentences. Label and explanation come
   from the catalog under `tip.<key>` (`en.json` is the source, `de.json` the
   translation). */
const SRC = {
  state:        '/healthz → hosts[].state',
  address:      '/healthz → hosts[].address, addresses[]',
  addr_sw:      '/healthz → hosts[].addr_switches',
  version:      '/healthz → hosts[].version (oMLX /api/status)',
  guard:        '/healthz → hosts[].guard_enabled',
  used:         '/healthz → hosts[].used_bytes_measured (sum of models[].hosts[].actual_size, oMLX /v1/models/status)',
  used_est:     '/healthz → hosts[].used_bytes (oMLX /health → engine_pool.current_model_memory)',
  ceiling:      '/healthz → hosts[].ceiling_bytes (oMLX /health)',
  ratio:        'computed: used_bytes_measured / ceiling_bytes',
  headroom:     'computed: ceiling_bytes − used_bytes_measured',
  hard:         '/healthz → hosts[].hard_threshold × ceiling_bytes',
  inflight:     '/healthz → hosts[].inflight',
  max_inflight: '/healthz → hosts[].max_inflight',
  spill:        '/healthz → hosts[].spill_threshold',
  slots:        '/healthz → hosts[].thread_slots',
  max_threads:  '/healthz → hosts[].max_threads',
  target_share: '/healthz → hosts[].target_share',
  rtt:          '/healthz → hosts[].rtt_ms',
  tps:          '/healthz → hosts[].metrics[<model>].tg_tps, /config → hosts[].tg_tps',
  samples:      '/healthz → hosts[].metrics[<model>].tg_samples',
  measured:     '/healthz → hosts[].metrics[<model>].measured_at',
  cache:        '/healthz → hosts[].usage.last (oMLX usage.cached_tokens, prompt_tokens, prompt_tokens_per_second, generation_tokens_per_second)',
  requests:     '/healthz → hosts[].requests_total',
  errors:       '/healthz → hosts[].errors_total',
  models_avail: '/healthz → hosts[].models_available',
  loaded:       '/healthz → models[].hosts[].loaded (oMLX /v1/models/status)',
  size_est:     '/healthz → models[].hosts[].estimated_size (oMLX /v1/models/status)',
  size_act:     '/healthz → models[].hosts[].actual_size (oMLX /v1/models/status)',
  /* The planned resident bytes and their uncertainty (#320). */
  size_resident: '/healthz → models[].hosts[].resident_size, size_source (oMLX /v1/models/status, /admin/api/models)',
  size_uncertain: '/healthz → models[].hosts[].size_uncertain (oMLX /admin/api/models, /v1/models/status)',
  ctx:          '/healthz → models[].hosts[].context_len (oMLX /v1/models)',
  running:      '/healthz → models[].hosts[].inflight',
  threads_m:    '/healthz → models[].hosts[].threads',
  tps_m:        '/healthz → models[].hosts[].tg_tps',
  tps_cap:      '/config → hosts[].tg_tps (AS-6 calibration, a property of the machine)',
  /* The effective prefill price and the warm latency (#288) — two statements in
     two units. The rate comes from the load keys (model beats node,
     the same resolution as `cfg.load_key_rate`), the latency from the minute grid
     of the ledger. */
  pp_price:     '/healthz → threads.load_keys.models.<model>.pp.<host> (else load_keys.pp.rates.<host>), threads.load_keys.models.<model>.pp_curve.<host>, threads.load_keys.source.<model>.pp.<host>',
  warm_ttft:    '/healthz → threads.warm_pp.<model>.<host> (computed from the ledger minute grid, `host_stats.HostCounters.models_m`)',
  /* #344: the divider from `threads.split` is gone — the server still carries
     the field (served, tested, without consumers), the page no longer reads
     it. Hence there is no `split` entry either: `tip.*` and
     the source table match 1:1 (`test_every_tip_key_has_exactly_one_catalog_entry`). */
  share_t:      '/healthz → threads.target_share',
  share_a:      '/healthz → threads.model_share',
  delta:        'computed from threads.model_share − target_share',
  /* The two rates of the fleet row (#278): the ledger per node, not the
     5 s series — that one is per model and would mix models. */
  fleet_rate:   '/healthz → load.hosts[].completion_tokens / sampled_seconds, load.hosts[].completion_tokens / generation_seconds',
  dist_rate_period: '/healthz → load.hosts[].models[].completion_tokens / generation_seconds, load.hosts[].completion_tokens / generation_seconds',
  dist_hide_idle: 'localStorage[\'ripple_dist_hide_idle\'], models[].hosts[].threads, models[].hosts[].loading, load.hosts[].models[].requests',
  slots_total:  '/healthz → threads.registry, hosts[].max_threads',
  /* The fleet counters (#265). Until then they sat as a strip under the
     cards and read `/stats` — process uptime, next to a block that answers for
     a period. Since #265 they carry the same period as the
     three tables, so the tip cites `load.fleet` and no longer `/stats`. */
  load_by_fleet: '/healthz → load.fleet (same period as load.total)',
  fleet_requests: '/healthz → load.fleet.requests (copied from load.total.requests)',
  fleet_errors: '/healthz → load.fleet.errors (copied from load.total.errors)',
  k_5xx:        '/healthz → load.fleet.http_503, load.fleet.http_507',
  k_hits:       '/healthz → load.fleet.thread_hits',
  k_new:        '/healthz → load.fleet.threads_new, load.fleet.threads_evicted',
  k_rebind:     '/healthz → load.fleet.threads_rebind',
  d_time:       '/stats → decisions[].ts',
  d_model:      '/stats → decisions[].model',
  d_host:       '/stats → decisions[].host',
  d_reason:     '/stats → decisions[].reason',
  d_prompt:     '/stats → decisions[].prompt_chars',
  d_dur:        '/stats → decisions[].duration_ms',
  d_status:     '/stats → decisions[].status',
  d_bar:        'computed from decisions[].duration_ms',
  taken:        'pull of /healthz + /stats, every 2 s',
  d_count:      '/stats → decisions[]',
  d_med:        'computed from /stats → decisions[].duration_ms',
  th_turns:     '/healthz → threads.registry[].turns',
  th_ctx:       '/healthz → threads.registry[].prompt_tokens',
  th_key:       '/healthz → threads.registry[].key_name',
  th_idle:      '/healthz → threads.registry[].idle_seconds',
  th_ttl:       '/healthz → threads.registry[].ttl_seconds',
  loading:      '/healthz → hosts[].loading (model, size_gb, eta_seconds, source)',
  /* The two deadlines (issue #34) count down locally: the absolute end
     sits as `data-deadline` on the element, the clock comes from /healthz →
     server_time. */
  load_remaining: '/healthz → hosts[].loading (started_at + eta_seconds, server_time)',
  th_remaining: '/healthz → threads.registry[].ttl_seconds − idle_seconds (server_time)',
  th_delete:    'DELETE /admin/threads/{key} (admin key)',
  loaded_routable: '/healthz → hosts[].models_loaded, models[].hosts[].dispatch',
  not_loaded:   '/healthz → models[].hosts[].loaded',
  maint:        '/healthz → hosts[].maintenance (POST/DELETE /admin/nodes/{name}/maintenance)',
  maint_preset: 'POST /admin/nodes/{name}/maintenance?minutes=',
  maint_until:  '/healthz → hosts[].maintenance.until',
  maint_left:   '/healthz → hosts[].maintenance.minutes_left',
  maint_by:     '/healthz → hosts[].maintenance.by',
  maint_drain:  '/healthz → hosts[].inflight',
  maint_done:   '/healthz → hosts[].inflight',
  policy:       '/healthz → models[].hosts[].policy, policy_source, permitted (POST /admin/nodes/{name}/models/{model}?level=)',
  policy_orphans: 'GET /admin/nodes/{name}/models → models[].offered: false, level (POST /admin/nodes/{name}/models/{model}?level=)',
  lock:         '/healthz → models[].lock, models[].hosts[].lock',
  /* The model’s level (#243): a derivation from two measured numbers and
     an operator decision — the server computes it, the page reads it.
     All six labels share the same source because they are the same computation
     (`placement.routing_level`). */
  level_resilient: '/healthz → models[].level (placement.routing_level), models[].resident, models[].eligible, models[].lock',
  level_redundant: '/healthz → models[].level (placement.routing_level), models[].resident, models[].eligible, models[].lock',
  level_pinned: '/healthz → models[].level (placement.routing_level), models[].resident, models[].eligible, models[].lock',
  level_single: '/healthz → models[].level (placement.routing_level), models[].resident, models[].eligible, models[].lock',
  level_cold:   '/healthz → models[].level (placement.routing_level), models[].resident, models[].eligible, models[].lock',
  level_blocked: '/healthz → models[].level (placement.routing_level), models[].resident, models[].eligible, models[].lock',
  restart:      '/healthz → restart (GET/POST /admin/restart)',
  restart_supervised: '/healthz → restart.supervised, restart.supervisor',
  restart_inflight: '/healthz → restart.inflight (sum of hosts[].inflight), restart.hosts',
  restart_delay: '/healthz → restart.delay_seconds',
  /* 2.1 Load (nodes, API, models) (#33). The states are measured: one call
     to /admin/api/activity per node and probe tick, each tick exactly one
     state. The work comes from the `usage` of the answer, `client` from RIPPLE’s
     own clock. */
  load_idle:    '/healthz → load.hosts[].idle (oMLX /admin/api/activity, one tick every 10 s)',
  load_loading: '/healthz → load.hosts[].loading (oMLX /admin/api/activity → is_loading)',
  load_prefill: '/healthz → load.hosts[].prefill (oMLX /admin/api/activity → prefilling)',
  load_decode:  '/healthz → load.hosts[].decode (oMLX /admin/api/activity → generating)',
  load_mixed:   '/healthz → load.hosts[].mixed (prefilling and generating in the same tick)',
  load_requests: '/stats → host_stats.hosts[].requests (counted by RIPPLE)',
  load_prefill_s: '/healthz → load.hosts[].prefill_seconds (oMLX usage.prompt_eval_duration, summed)',
  load_decode_s: '/healthz → load.hosts[].generation_seconds (oMLX usage.generation_duration, summed)',
  load_prompt_tokens: '/healthz → load.hosts[].prompt_tokens (oMLX usage.prompt_tokens, summed)',
  load_completion_tokens: '/healthz → load.hosts[].completion_tokens (oMLX usage.completion_tokens, summed)',
  load_since:   '/healthz → load.since, load.window_seconds',
  load_period:  '/healthz → load.period, load.window_seconds, load.data_since',
  load_lead:    '/healthz → load.hosts[].{idle,loading,prefill,decode,mixed} / sampled_seconds',
  load_hide_idle: '/healthz → load.hosts[].sampled_seconds, .idle',
  load_seg:     '/healthz → load.hosts[].{idle,loading,prefill,decode,mixed} / sampled_seconds',
  load_reset:   'POST /admin/stats/reset (admin key)',
  load_no_usage: '/healthz → load.total.requests_without_usage',
  load_cross:   "GET /admin/api/usage?range={7d|30d} per node → totals (the node's own SQLite; asked only for the two periods it has a span for, #268)",
  load_by_token: '/healthz → load.keys[] and load.keys_total (the client-key name, never the token)',
  /* 2.1 carries three tables since #240: per node, per API key, per model.
     Each names its source in the subline. Since #259 all three answer for
     the same period, and the model table reads the ledger per model instead of
     the 900 s series. */
  load_by_host: '/healthz → load.hosts[] and load.total (oMLX usage, summed per node)',
  load_by_model: '/healthz → load.models[] and load.models_total (the ledger per model); the rate: load.models[].completion_tokens / generation_seconds',
  load_tokens: '/healthz → load.models[].prompt_tokens + completion_tokens (the ledger per model, summed)',
  load_requests_model: '/healthz → load.models[].requests (the selected period, summed over the nodes)',
  load_tok_s: '/healthz → load.models[].completion_tokens / generation_seconds (the selected period)',
  /* The capacity column (#274) reads not the ledger but the measured
     rate of the nodes — two sources in one cell, so the source line names
     both: capacity on top, delivered rate of the period below. */
  load_capacity: '/healthz → hosts[].series[].total (tok/s now, summed over the hosts that offer the model); load.models[].completion_tokens / generation_seconds (delivered)',
  /* 7 nodes (issue #71). Every number of the preview comes from the answer of
     the dry run, which makes the same two calls as adding —
     so the endpoint stands there and not oMLX: what the page shows is
     exactly what the write operation reads afterwards. */
  node_id:      'POST /admin/nodes?dry_run=true → node_id (oMLX /api/cluster/node_id)',
  node_models:  'POST /admin/nodes?dry_run=true → models[] (oMLX /v1/models, /v1/models/status)',
  node_memory:  'POST /admin/nodes?dry_run=true → used_bytes, ceiling_bytes (oMLX /health → engine_pool)',
  node_rtt:     'POST /admin/nodes?dry_run=true → rtt_ms (measured round trip of the /health probe)',
  node_site:    'POST /admin/nodes?dry_run=true → site_derived (config.yaml sites[].networks)',
  node_source:  '/healthz → hosts[].source (config.yaml or the runtime overlay)',
  node_inflight: '/healthz → hosts[].inflight',
  node_drain:   '/healthz → fleet.drain_seconds (config.yaml fleet.drain_seconds)',
  node_scan:    'POST /admin/discover → found[] (ripple discover --scan over the CIDR)',
  /* #210: the migration curve as the node reports it — one entry per measured
     concurrency level, not a rate. */
  curve_levels: '/healthz → hosts[].curve_levels',
};

/* A tooltip is label, explanation and source — one sentence. */
const tipText = key => {
  if (!SRC[key]) throw new Error('no source text for ' + key);
  return t('tip.' + key) + '  ' + t('common.source') + ': ' + SRC[key];
};

/* Tooltip: definition + source. `flip` opens to the left when there is no room on the right. */
function T(key, text, flip) {
  return '<span class="tip' + (flip ? ' flip' : '') + '" data-tip="' + esc(tipText(key)) + '">' + text + '</span>';
}
/* Several metrics in one cell: one explanation naming all of them. */
const tipBody = keys => keys.map(tipText).join('\n');
/* `more` is a line that comes not from the source table but from the
   record — the sample count of the tok/s measurement (issue #80). It sits in the tip and
   not in the cell, because the cell in a quarter card has room for
   *one* value. */
const cell = (keys, inner, flip, more, cls) =>
  '<div class="metric tip cell' + (flip ? ' flip' : '') + (cls ? ' ' + cls : '') +
  '" data-tip="' +
  esc(more ? tipBody(keys) + '\n' + more : tipBody(keys)) + '">' + inner + '</div>';
/* The phase (issue #18): what the node is doing right now. `pp` sits between
   dispatch and the first token (prefill — nothing is coming yet), `tg`
   streams tokens. The phase comes from RIPPLE’s own book of running
   requests, not from an extra query to oMLX: the dot is a
   statement about *now*, not about the last probe interval. */
/* Phase and source in one sentence — the same rule as for every metric:
   colour reinforces the statement, it does not carry it alone. */
const phaseTip = (ph, where) => t('phase.' + ph) + '  ' + t('common.source') + ': /healthz → ' + where;
const chip = (s, phase, tip) => '<span class="state" data-state="' + esc(s) + '"' +
  (phase ? ' data-phase="' + esc(phase) + '"' : '') +
  (tip ? ' data-tip="' + esc(tip) + '"' : '') +
  '><i class="glyph"></i>' + esc(s) + '</span>';

/* ── Tooltip: one layer on <body> ──────────────────────────────────────────── */
/* Why not `::after` on the element (what the page did until 15.11.2026):
   (a) every `overflow:hidden` ancestor clips it — the model table and
       the decision log are exactly that;
   (b) it hangs on the hover state of a node that the 2 s patch can replace;
   (c) `attr()` in `content` does not behave the same in every browser.
   The text comes from `data-tip` — the same attribute the tests check. */
const TIP_GAP = 7;
let tipEl = null, tipOwner = null;

function tipLayer() {
  if (!tipEl) {
    tipEl = document.createElement('div');
    tipEl.id = 'tip-layer';
    tipEl.setAttribute('role', 'tooltip');
    document.body.appendChild(tipEl);
  }
  return tipEl;
}

/* When the box last opened — the click handler tells
   "finger up" from "second tap" with it (#139). */
let tipShownAt = 0;

function tipHide() {
  tipOwner = null;
  if (tipEl) { tipEl.classList.remove('on'); tipEl.textContent = ''; }
}

function tipPlace(owner, el) {
  const r = owner.getBoundingClientRect();
  const w = el.offsetWidth, h = el.offsetHeight;
  const vw = document.documentElement.clientWidth;
  const vh = document.documentElement.clientHeight;
  let x = r.left;
  let y = r.bottom + TIP_GAP;
  if (y + h > vh - 6) y = r.top - TIP_GAP - h;      // no room below: above
  if (x + w > vw - 6) x = r.right - w;              // no room right: flush left
  el.style.left = Math.round(clamp(x, 6, Math.max(6, vw - w - 6))) + 'px';
  el.style.top = Math.round(clamp(y, 6, Math.max(6, vh - h - 6))) + 'px';
}

function tipShow(owner) {
  const text = owner.getAttribute('data-tip');
  if (!text) return;
  const el = tipLayer();
  el.textContent = text;            // textContent: the text is data, not markup
  el.classList.add('on');
  tipOwner = owner;
  tipShownAt = Date.now();          // see the click handler: detecting the end of a tap
  tipPlace(owner, el);
}

const tipTarget = ev => (ev.target instanceof Element ? ev.target.closest('[data-tip]') : null);

document.addEventListener('pointerover', ev => {
  const owner = tipTarget(ev);
  if (!owner) { if (tipOwner) tipHide(); return; }
  if (owner !== tipOwner) tipShow(owner);
});
document.addEventListener('pointerout', ev => {
  if (!tipOwner) return;
  const to = ev.relatedTarget;
  if (to instanceof Node && tipOwner.contains(to)) return;
  tipHide();
});
document.addEventListener('focusin', ev => {
  const owner = tipTarget(ev);
  if (owner) tipShow(owner); else tipHide();
});
document.addEventListener('focusout', tipHide);
/* Since 21.11.2026 a click also opens the box (#139). On a phone there is
   no hover: `pointerover` does fire on a tap, but this handler closed the
   box again the next moment — no tooltip was reachable there,
   and an icon without a tooltip is mute. Now the click shows instead of
   hiding; two exceptions: within 400 ms of a pointer show
   (that is the end of the tap, not a second wish) it stays, and a
   second click on the same owner closes it as before. A click
   elsewhere always closes. */
document.addEventListener('click', ev => {
  const owner = tipTarget(ev);
  if (!owner) { tipHide(); return; }
  if (tipOwner === owner && Date.now() - tipShownAt < 400) return;
  if (tipOwner === owner) { tipHide(); return; }
  tipShow(owner);
}, true);
document.addEventListener('keydown', ev => { if (ev.key === 'Escape') tipHide(); });
/* The box is viewport-fixed: scrolling and resizing make its
   position wrong, so it disappears instead of moving. */
window.addEventListener('scroll', tipHide, true);
window.addEventListener('resize', tipHide);

/* ── Admin key ────────────────────────────────────────────────────────────── */
/* Same rule as /keys: sessionStorage for this tab, Bearer on each call, never
   in the URL, never rendered into the page. Calibrate uses it, and the
   maintenance toggle (#10) is the second caller — both go through `adminApi()`.

   `key` is the one exception (#130): the admin chip verifies a key the operator
   just typed, and that key is not in the storage yet — it is only put there
   after the answer. Passing it in keeps the header in one place instead of a
   second `fetch()` that builds its own. */
/* The name in `sessionStorage` for the two **new** accesses (#130): the chip
   writes the key after the check and deletes it on logout. The
   read stays as a literal in `adminKey()` — it is the line
   `tests/test_dashboard_loading.py` reads as a contract (`getItem('ripple_admin')`),
   and a second name for the same storage would be the mistake the
   constant here prevents. */
const ADMIN_STORE = 'ripple_admin';
const adminKey = () => sessionStorage.getItem('ripple_admin') || '';
const keyHelp = () => t('key.help');

async function adminApi(method, path, body, given) {
  const key = given === undefined ? adminKey() : given;
  if (!key) throw new Error(keyHelp());
  const init = {
    method,
    headers: {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'},
  };
  /* Only the replication POST carries a body so far; `undefined` keeps the
     other callers byte-identical to before. */
  if (body !== undefined) init.body = JSON.stringify(body);
  const r = await fetch(path, init);
  const text = await r.text();
  let data = null;
  try { data = JSON.parse(text); } catch (e) { data = {error: {message: text || ('HTTP ' + r.status)}}; }
  if (!r.ok) {
    const err = new Error((data.error && data.error.message) || ('HTTP ' + r.status));
    err.status = r.status;
    /* The body travels with the error: the restart's 409 carries `inflight` and
       `hosts` beside the message, and the second confirmation names both
       instead of parsing the sentence apart (issue #25). */
    err.data = data;
    throw err;
  }
  return data;
}

/* ── Admin mode in the masthead (issue #130) ─────────────────────────────── */
/* Until here the admin state was an invisible fact: the key
   sat in `sessionStorage['ripple_admin']`, and only the operator blocks knew
   about it. The chip in the header makes it visible — and only after the
   server has confirmed it. The order is the point: `checking` →
   `GET /admin/models` → `200` → **only now** into storage and onto `admin`.
   A key the page claims only because a string sits in
   storage would be a display without measurement.

   Three states, three words from the catalog (`admin.readonly`,
   `admin.checking`, `admin.admin`); the script sets `data-i18n`
   along on a switch, so `fillShell()` writes the same word after a language switch.
   The key itself is never rendered: it leaves as `Authorization: Bearer`,
   stands in no URL and in no log. */
const ADMIN_WORDS = {readonly: 'admin.readonly', checking: 'admin.checking',
                     admin: 'admin.admin'};
let adminState = 'readonly';       // readonly | checking | admin

/* `hidden` as attribute, not as property: the patch and the tests read
   the attribute, and a mere `el.hidden = false` would leave it in place. */
function adminHide(el, on) {
  if (!el) return;
  if (on) el.setAttribute('hidden', ''); else el.removeAttribute('hidden');
}

/* Open means: no `hidden` attribute. Via `getAttribute`, not via
   `hasAttribute` — the page’s two measurement harnesses build different small
   DOMs, and only `getAttribute` exists in both. */
const adminIsOpen = el => !!el && el.getAttribute('hidden') === null;

function adminPaint() {
  const chip = $('adminChip');
  const word = $('adminWord');
  const ask = $('adminAsk');
  const id = ADMIN_WORDS[adminState] || ADMIN_WORDS.readonly;
  if (word) {
    word.setAttribute('data-i18n', id);
    word.textContent = t(id);
  }
  if (chip) {
    chip.setAttribute('data-state', adminState);
    /* The label is the word of the state; the tooltip says what it means
       and names the source of the key (`sessionStorage`, this tab only). */
    chip.setAttribute('data-i18n-aria', id);
    chip.setAttribute('aria-label', t(id));
    chip.setAttribute('data-tip',
                      t(adminState === 'admin' ? 'admin.tip_admin' : 'admin.tip'));
    chip.setAttribute('aria-expanded', adminIsOpen(ask) ? 'true' : 'false');
  }
  /* Logout exists only when there is something to log out of. */
  adminHide($('adminOut'), adminState !== 'admin');
}

function adminSay(text) {
  const msg = $('adminMsg');
  if (msg) msg.textContent = text || '';
}

/* Open and close the field. Closing clears it: a typed
   key that was not submitted does not stay in the DOM. */
function adminOpen(on) {
  const ask = $('adminAsk');
  const field = $('adminKey');
  adminHide(ask, !on);
  if (field) {
    field.value = '';
    if (on && typeof field.focus === 'function') field.focus();
  }
  if (on) adminSay('');
  adminPaint();
  return !!on;
}

function adminToggle() {
  if (adminState === 'checking') return false;
  return adminOpen(!adminIsOpen($('adminAsk')));
}

/* Redraw the keyed blocks, without reload: the same path as a tick, so
   the same DOM shape. The next 2 s tick confirms it. */
function adminRepaint() {
  if (last) render(last.h, last.s, last.c);
}

/* `GET /admin/models` is the cheapest question that only a valid key
   answers with 200: a model lock is readable without writing anything.
   It goes via `adminApi()` — the same header, the same error shape (`status`,
   `message` from the body) as every other admin call of the page. */
async function adminSubmit() {
  const field = $('adminKey');
  const key = String((field && field.value) || '').trim();
  if (!key) return false;
  adminState = 'checking';
  adminPaint();
  adminSay('');
  try {
    await adminApi('GET', '/admin/models', undefined, key);
  } catch (e) {
    /* No 200, so no admin: the chip stays what it was before. A 401
       is the rejection of the key (`admin.rejected`), everything else the
       server’s message, verbatim. The field stays open and says it. */
    adminState = adminKey() ? 'admin' : 'readonly';
    adminPaint();
    adminSay(e && e.status === 401 ? t('admin.rejected')
                                  : (e && e.message ? e.message : String(e)));
    return false;
  }
  /* Into storage only after the 200: a wrong key never lands here. */
  try { sessionStorage.setItem(ADMIN_STORE, key); } catch (e) { /* privater Modus */ }
  adminState = 'admin';
  adminOpen(false);
  adminPaint();
  adminRepaint();
  return true;
}

function adminSignOut() {
  try { sessionStorage.removeItem(ADMIN_STORE); } catch (e) { /* privater Modus */ }
  adminState = 'readonly';
  adminOpen(false);
  adminPaint();
  /* The operator blocks read the key while drawing — a repaint makes
     them inert again without waiting for a tick. */
  adminRepaint();
  return adminState;
}

/* The result of the check that runs at startup anyway: `loadFeasibility()`
   reads `GET /admin/models` once with the key from `/keys` (the
   feasibility of the locks, #126). Exactly this answer also says whether the tab
   is admin — hence one request and not two. Without 200 the key is
   deleted: display and panels must never diverge, and a key
   that does not apply has no place in this tab. */
function adminBooted(ok) {
  if (ok) {
    adminState = 'admin';
    adminPaint();
    return adminState;
  }
  try { sessionStorage.removeItem(ADMIN_STORE); } catch (e) { /* privater Modus */ }
  adminState = 'readonly';
  adminPaint();
  return adminState;
}

document.addEventListener('click', ev => {
  const el = ev.target;
  if (!el || !el.closest) return;
  if (el.closest('#adminChip')) { adminToggle(); return; }
  if (el.closest('#adminOut')) adminSignOut();
});
document.addEventListener('keydown', ev => {
  const el = ev.target;
  if (!el || el.id !== 'adminKey') return;
  if (ev.key === 'Enter') { ev.preventDefault(); adminSubmit(); }
  else if (ev.key === 'Escape') { ev.preventDefault(); adminOpen(false); }
});

/* ── Legend: the state system, spelled out once ──────────────────────────── */
/* The state itself is a token (`healthy`, `loading`, …) and stays
   untranslated; the sentence beside it comes from `state.<token>`. The order is
   that of the shapes, not that of the incident: the two operator states stand
   next to their group (#77) — `maintenance`/`draining` (open square, drop)
   and `down`/`disabled` (cross, hollow triangle) read together in one line.
   Since #79 each of the seven has its own shape; the group is a
   kinship of meaning, no longer a shared silhouette. */
const LEGEND = ['healthy', 'loading', 'degraded', 'maintenance',
                /* The two operator states of issue #70: a node that is leaving
                   (draining) and one that is out for good (disabled). */
                'draining', 'down', 'disabled'];
/* Since #181 the legend is collapsed when nobody has opened it: the
   operator should see the state when opening the tab, not the explanation
   of the state. The choice stays in `localStorage` — otherwise the overhead
   would be back on every reload, and the button would be Sisyphus work. */
const LEGEND_OPEN_KEY = 'ripple_legend_open';
function legendOpen() {
  try { return localStorage.getItem(LEGEND_OPEN_KEY) === '1'; } catch (e) {
    return false;                       /* private mode: collapsed, without memory */
  }
}
function legendToggle() {
  const open = !legendOpen();
  try { localStorage.setItem(LEGEND_OPEN_KEY, open ? '1' : '0'); } catch (e) { /* s. o. */ }
  apply('legend', renderLegend());
}
function renderLegend() {
  const open = legendOpen();
  return '<button class="legend-toggle" type="button" aria-expanded="' +
      (open ? 'true' : 'false') + '" aria-controls="legendBody" ' +
      'onclick="legendToggle()">' + esc(t(open ? 'legend.hide' : 'legend.show')) +
      '</button><div class="legend-body" id="legendBody"' +
      (open ? '' : ' hidden') + '>' +
    LEGEND.map(s => '<div class="legend-item">' + chip(s) +
      '<div class="legend-def">' + esc(t('state.' + s)) + '</div></div>').join('') +
    '<div class="legend-note">' + esc(t('legend.note')) + '</div></div>';
}

/* ── Banner: what the page explains before you read it ────────────────────── */
function renderBanners(h) {
  const caps = h.capabilities || {};
  const out = [];
  if (!caps.eviction_guard) out.push(t('banner.no_guard'));
  if (!caps.identity) out.push(t('banner.no_identity'));
  /* The quiet window (issue #283): `/healthz → quiet` carries the whole state,
     and while it is open the page must say it — on 13.12.2026
     a client was refused for two hours (`quiet_refused … seconds_left=7191`)
     and the page showed nothing. The countdown comes from `seconds_left` of the
     respective fetch: no own tick, no second clock. A closed
     window is no line — a permanent "no window" notice would be noise. */
  const q = h.quiet;
  if (q && q.open) {
    out.push(t('banner.quiet', {
      until: clockHM(new Date(q.until)),
      left: countdownMin(q.seconds_left),
      keys: (q.keys || []).join(', ') || '—',
      refused: nf(q.refused || 0, 0),
    }) + (q.reason ? ' ' + t('banner.quiet_reason', {reason: q.reason}) : ''));
  }
  /* #218: the readiness banner is gone. A move is priced from the levels the
     fleet has or takes, so an incomplete curve is not a finding and there is
     nothing for the operator to fix — `h.migration` is not read any more. */
  for (const w of (h.warnings || [])) out.push(w);
  /* A load that RIPPLE did not start (issue #249): oMLX has its
     own admin API — web UI, menubar, a script with the main key —,
     and such a load passes RIPPLE by. `hosts[].load.foreign` is the
     one answer that says so (`ripple/hosts.py:load_note`), and because it comes from
     the running state and not from an event, the
     line disappears by itself when the load ends. One line per node, no
     voice, no dialog: the operator is not to blame, he should know.
     The size is missing when the node does not name it (`size_gb: null`) — then
     it reads `—`, no estimate. */
  for (const x of (h.hosts || [])) {
    const L = x.load;
    if (!L || !L.foreign) continue;
    const size = (L.size_gb === null || L.size_gb === undefined)
      ? '—' : nf(L.size_gb, 1) + ' GB';
    const ago = isNum(L.started_at) ? ageText(Math.max(0, pageNow() - L.started_at)) : '—';
    out.push(t('models.foreign_load',
               {model: L.model, host: x.name, size: size, ago: ago}));
  }
  /* The calibration (issue #292): the state is the occasion, not an event.
     A (node, chat model with >= 2 providers) without a price is the offer —
     `/healthz → calibration` carries it ready-made, the page recomputes nothing. The
     tooltip is the sentence from the catalog (`banner.calibration_consequence`)
     and the same that `ripple doctor` cites in its line; `tokens` names
     the size of the one measurement, so nobody takes it for an accident. A
     declined pair no longer arrives in `pairs` — the decline is
     logged (`declined`), the price stays missing and `doctor` says so. */
  const cal = h.calibration;
  const calPairs = (cal && cal.pairs) || [];
  const extra = calPairs.length ? calibrationBanner(cal, calPairs) : '';
  /* The utility-model rates (issue #300): an embedding or reranker on two
     providers without a pp price. The tour never visits it, so its share
     falls back to the weights until the estimator has seen enough cold minutes.
     An answer, not an action — no button, no declining. */
  const utilPairs = (cal && cal.utility) || [];
  const utilExtra = utilPairs.length ? utilityBanner(cal, utilPairs) : '';
  return out.map(b => '<div class="banner">' + esc(b) + '</div>').join('') +
    extra + utilExtra;
}

/* A banner with an action, hence its own markup and not through `esc`:
   the text comes from the catalog, the buttons from the state. `title` is the
   consequence sentence the operator reads nowhere else. */
function calibrationBanner(cal, pairs) {
  const named = pairs.map(p => p.host + ':' + p.model).join(', ');
  const tokens = isNum(cal.tokens) ? nf(cal.tokens, 0) : '16 000';
  const tip = t('banner.calibration_consequence');
  const keyed = !!adminKey();
  const buttons = pairs.map(p =>
    '<button class="banner-action" type="button"' +
    (keyed ? ' onclick="declineCalibration(' + esc(jsString(p.host)) + ',' +
             esc(jsString(p.model)) + ')"' : ' disabled title="' + esc(keyHelp()) + '"') +
    '>' + esc(t('banner.calibration_decline', {pair: p.host + ':' + p.model})) +
    '</button>').join('');
  return '<div class="banner banner-calibration" title="' + esc(tip) + '">' +
    '<span>' + esc(t('banner.calibration', {pairs: named, tokens: tokens})) + '</span>' +
    buttons + '</div>';
}

/* A hint without an action (issue #300): the utility-model rates are missing, and
   nobody is going to measure them by tour. The text names the pairs and the minutes
   the estimator still needs; `utility_minutes` comes from `/healthz`. */
function utilityBanner(cal, pairs) {
  const named = pairs.map(p => p.host + ':' + p.model).join(', ');
  const minutes = isNum(cal.utility_minutes) ? nf(cal.utility_minutes, 0) : '5';
  return '<div class="banner banner-utility">' +
    '<span>' + esc(t('banner.utility_rates', {pairs: named, minutes: minutes})) +
    '</span></div>';
}

/* `'M5'` as a JS literal, without inventing the quotes: `JSON.stringify`
   is the one place that does escaping right. */
function jsString(value) {
  return JSON.stringify(String(value === null || value === undefined ? '' : value));
}

/* The decline (issue #292): one POST, then the next tick. No local
   state — the banner disappears because `/healthz → calibration.pairs` no
   longer names the pair, not because the page hides it. */
async function declineCalibration(host, model) {
  if (!adminKey()) return;
  try {
    await adminApi('POST', '/admin/calibration/decline', {host: host, model: model});
  } catch (e) {
    return;                       /* the banner stays: nothing was noted */
  }
  tick();
}

/* The calibrated capability per node (#30): `tg_tps` from config.yaml, the
   value `ripple/placement.py` decides with — a property of the machine, not of
   the moment. It comes from /config, which the 2 s tick fetches anyway, and is
   kept here instead of travelling in every /healthz row: the number changes
   only with the configuration.
   Since #124 it lives **only in the tooltip** of the tok/s cell, named as a
   property of the machine: inside the cell it read as a measurement of the
   model. */
let capability = new Map();          // host name → calibrated tok/s, or undefined

function rememberCapability(c) {
  capability = new Map(((c && c.hosts) || []).map(x => [x.name, x.tg_tps]));
}

/* The rate of the model with the most measurement samples on this node. */
function hostTps(h) {
  const m = h.metrics || {};
  let best = null;
  for (const id of Object.keys(m)) {
    const r = m[id] || {};
    if (r.tg_tps === null || r.tg_tps === undefined) continue;
    if (!best || (r.tg_samples || 0) > (best.tg_samples || 0)) best = Object.assign({model: id}, r);
  }
  return best;
}

/* ── The tachograph per node (issue #83) ─────────────────────────────────── */
/* Two lines across the window that `/healthz` already delivers: `hosts[].series`
   is one entry per model, oldest sample first, `null` for a bucket without a
   sample. Solid is `total` (tok/s across all streams of the node),
   dashed `per_thread` (the same rate divided by the number of streams). Both
   come ready-made from the backend; `total = n · rate` stands in `ripple/stats.py`
   and is not computed a second time here — what the contract sends is
   drawn.

   Why `<svg>` and not `<canvas>`: the card is a string, and an
   SVG is part of that string. It needs no second drawing step
   after the patch (no `getContext`, no width measurement, no DPR, no
   ResizeObserver): `width:100%` and `preserveAspectRatio="none"` follow the
   card by themselves, `vector-effect` keeps stroke width and dash pattern in
   pixels, so the dashed line also looks dashed in a wide card
   of any width. */
const SPARK_W = 1000;   /* time axis units — the card scales them */
const SPARK_H = 46;     /* px, fixed: the height from #145 (CSS: 46px) */
const SPARK_PAD = 3;    /* headroom on top so a peak does not stick to the edge */
const SPARK_FLOOR = 0;  /* zero sits on the bottom edge = the card’s line
                           (#145): the operator had read the grey divider under
                           the curve as the zero line — it lay 9 px below
                           the real zero, and thus the two series looked like
                           two scales. Now the line you see is the
                           zero; a value of 0 merges with it, which for
                           "no traffic" is the right picture. */

const isNum = v => typeof v === 'number' && isFinite(v);

/* A bucket in time axis units. The same computation as in the path, so
   crosshair and line sit on the same x. */
const sparkX = (i, span) => Math.round((i / Math.max(1, span)) * SPARK_W * 10) / 10;

/* The entry the card shows: the model whose rate sits in the tok/s cell.
   Without measurement (`metrics` empty) the first entry — then the curve
   is the only information there is about the node. */
function hostSeries(x) {
  const list = x && Array.isArray(x.series) ? x.series : [];
  if (!list.length) return null;
  const tps = hostTps(x);
  const want = tps ? tps.model : null;
  return list.filter(s => s && s.model === want)[0] || list[0];
}

/* The two series of an entry, brought to one length. No arithmetic:
   `total` and `per_thread` are what the contract delivers; a missing or
   unusable value becomes `null` — and `null` means "no sample here".
   `held` is not a third series but a mark on `total` (issue #219):
   a point whose rate was held from the last measurement because a stream
   is still running. It is drawn, but not measured here — the readout says
   so with `~`, the cell with one word. */
function seriesRows(entry) {
  const e = entry || {};
  const total = Array.isArray(e.total) ? e.total : [];
  const per = Array.isArray(e.per_thread) ? e.per_thread : [];
  const counts = Array.isArray(e.n) ? e.n : [];
  const mark = Array.isArray(e.held) ? e.held : [];
  const len = Math.max(total.length, per.length);
  const at = (arr, i) => (isNum(arr[i]) ? arr[i] : null);
  return {
    total: Array.from({length: len}, (_, i) => at(total, i)),
    per_thread: Array.from({length: len}, (_, i) => at(per, i)),
    /* Issue #227: `n` is the divisor of `per_thread` — the number of streams in
       this bucket (`derive_total`: `total = n · per_thread`). It is read here
       and nowhere recomputed, so the tooltip names the same factor the service
       divided by. */
    n: Array.from({length: len}, (_, i) => at(counts, i)),
    held: Array.from({length: len}, (_, i) => mark[i] === true),
  };
}

/* The node's throughput, as the payload serves it (#237). One number for the
   whole node: `series_node.total` is the sum over every model the node ran in
   the bucket. The per-request rate is **not** here — `total / n` across models
   averages a 400 GB DeepSeek with a 9B Qwen and describes neither, so it lives
   in the distribution where the model has a name.

   The bucket is `series_node.bucket`: the newest bucket that carries **any**
   sample. Never a backward scan for the newest numeric total — that skips a
   bucket in which the node demonstrably worked and no rate exists, and the
   card would print an older number (or "no measurement since the restart" on a
   node whose only traffic is a first generation). A `null` total in that
   bucket is the state, not a hole to look past.

   `age_s` is the age of the newest sample of any kind (the age of a `0.0`
   total, which is a measurement of "nothing ran"); `rate_age_s` is the age of
   the rate behind a positive total, measured, not ticked. Both come from the
   one digest the row was built with. */
function liveRates(x) {
  const node = x && x.series_node;
  if (!node || !Array.isArray(node.total)) return null;
  const i = isNum(node.bucket) ? node.bucket : -1;
  if (i < 0) return null;
  /* A missing array and a `null` at that index are the same answer here: no
     value in this bucket. `0` is a value (`n = 0`, `total = 0.0`). */
  const at = arr => (Array.isArray(arr) && isNum(arr[i]) ? arr[i] : null);
  return {total: at(node.total), n: at(node.n), unrated_n: at(node.unrated_n),
          partial: Array.isArray(node.partial) ? node.partial[i] === true : false,
          bucket: i, age_s: node.age_s, rate_age_s: node.rate_age_s,
          window: node.window_s, models: node.models};
}

/* One row as a path. A `null` is not a sample — but not every `null` is a gap:
   the probe runs every 10 s (`discovery.interval_seconds`) and a bucket is 5 s
   wide (`stats.BUCKET_SECONDS`), so between two probes there is **always**
   exactly one empty bucket. The pen does not lift there (issue #96) — otherwise
   the path is all `M` and no `L`, and SVG paints nothing for a subpath of one
   point: measured, six `M`, zero `L`, a curve that had been invisible for days.

   One empty bucket is the cadence, not a measurement that went missing — and
   `SPARK_HOLD = 1` sat exactly on that boundary, with no room for the probe's
   own jitter. Measured on alpha, DeepSeek series, 180 buckets on 21.11.:
   88 gaps of length 1 and **one gap of length 2**, from a probe that landed a
   few seconds late and nothing more. At a hold of 1 that single gap tore the
   line: `moves: 2`, seam at x 648 → 664.8, `dy 0` — the line continued at the
   same height, so the break carried no information about the traffic.

   So the hold is 10 s probe / 5 s bucket = 2: the one empty bucket the cadence
   puts there, plus the jitter of one probe. A run of 3 or more empty buckets is
   ≥ 15 s without a probe — a tick that did not happen, a node that was away —
   and there the line still ends, so an absent node cannot look like a busy one.
   Nothing is interpolated and no slot is moved: `x(i)` stays the bucket the
   sample fell into. */
const SPARK_HOLD = 2;

function seriesPath(values, x, y) {
  let d = '', down = false, skipped = 0;
  for (let i = 0; i < values.length; i++) {
    if (!isNum(values[i])) {
      if (down) { skipped++; if (skipped > SPARK_HOLD) down = false; }
      continue;
    }
    d += (down ? 'L' : 'M') + x(i) + ' ' + y(values[i]);
    down = true;
    skipped = 0;
  }
  return d;
}

/* The value the line shows at a bucket — the same rule as the path, and the
   same `hold`. Without that one source the drawing and the number drifted apart
   at the next tuning (#105): `seriesPath()` bridged an empty bucket, the readout
   answered `—` for exactly that bucket — the picture said "there is a line
   here", the number said "there is nothing here".

   Only what the line really crosses is bridged: a run of at most `hold` empty
   buckets **between** two samples. The value is then the sample before it,
   because that is the sample the segment crossing the bucket is drawn from —
   not interpolated, no second computation. `held` tells the reader that the
   number was not measured at this x position. A longer run is a probe that did
   not happen: there the line tears, so `—`. At the edge of the row (before the
   first or after the last sample) no segment is drawn — no number there either,
   instead of inventing one.

   A measured bucket can still be `held` (issue #219): `total` carries the last
   measured rate while one long stream runs, and the payload's `held[i]` says so.
   The number is there — the line draws it — and the mark says it was carried
   over, which is exactly what `~` already means. */
function seriesValueAt(rows, index, hold, flags) {
  const list = Array.isArray(rows) ? rows : [];
  const i = Number(index);
  if (!isFinite(i) || i < 0 || i !== Math.floor(i) || i >= list.length) {
    return {value: null, held: false};
  }
  if (isNum(list[i])) {
    return {value: list[i], held: !!(Array.isArray(flags) && flags[i] === true)};
  }
  const bridge = isNum(hold) && hold >= 0 ? Math.floor(hold) : SPARK_HOLD;
  /* The whole run around this bucket, not just the neighbours: its length
     decides whether the pen stays up or lifts. */
  let a = i, b = i;
  while (a > 0 && !isNum(list[a - 1])) a--;
  while (b < list.length - 1 && !isNum(list[b + 1])) b++;
  /* Same threshold as in the path: `skipped > SPARK_HOLD` lifts the pen. */
  if (b - a + 1 > bridge) return {value: null, held: false};
  if (a === 0 || b === list.length - 1) return {value: null, held: false};
  return {value: list[a - 1], held: true};
}

/* A point that stands alone is a point and not a line (issue #96): a
   node with exactly one sample looked so far like a node without any sample.
   The marker is a round dot in **screen** pixels: `h0.01` is a
   segment of practically zero length, and with `stroke-linecap:round` plus
   `vector-effect:non-scaling-stroke` the browser paints a disc of
   the width of the stroke from it — round at every card width (measured: 5×6 px
   at 675 px card, 6×6 px at 300 px). A `<circle>` would be under
   `preserveAspectRatio="none"` an ellipse whose width shrinks with the card
   (at 300 px a hairline), and a segment of length **zero**
   paints nothing at all — exactly that was the defect. */
function seriesDots(values, x, y) {
  let d = '', run = 0, start = 0, skipped = 0;
  /* A run ends by the same rule as the path: one empty bucket is crossed, more
     than `SPARK_HOLD` of them lift the pen. A point the line reaches is no lone
     point — it needs no marker. */
  const close = () => {
    if (run === 1) d += 'M' + x(start) + ' ' + y(values[start]) + 'h0.01';
    run = 0;
  };
  for (let i = 0; i < values.length; i++) {
    if (!isNum(values[i])) {
      if (run) { skipped++; if (skipped > SPARK_HOLD) close(); }
      continue;
    }
    if (!run) start = i;
    skipped = 0;                 /* every sample resets the counter */
    run++;
  }
  close();
  return d;
}

/* Geometry: a linear scale from 0 to the highest value of the window, y
   upwards. **One** series since #237 — the card draws the node’s
   sum (`series_node.total`), no longer two rates of a model. `max`
   goes back with it, so a test can compute the drawn points against the numbers of the
   contract. */
function seriesGeom(entry) {
  const rows = seriesRows(entry);
  /* Issue #237: the node aggregate has no `held` array — `partial` carries both
     causes (a rate carried over, and a model that ran without one). For the
     readout they mean the same thing, and it is what `held` meant before: this
     point is not a clean measurement of this bucket. The mark travels with the
     number, so the glossary's `~` stays true. */
  if (Array.isArray(entry && entry.partial)) {
    rows.held = Array.from({length: rows.total.length},
                           (_, i) => entry.partial[i] === true);
  }
  const nums = rows.total.filter(isNum);
  const max = nums.length ? Math.max.apply(null, nums) : 0;
  const span = Math.max(1, rows.total.length - 1);
  const base = SPARK_H - SPARK_FLOOR;
  /* To two decimals: a `d` with 17 places is not precision
     but ballast in the 2 s patch. `base` is the zero (the bottom edge, #145),
     `SPARK_PAD` the distance of the peak upwards. */
  const scale = v => Math.round((max > 0 ? base - (v / max) * (base - SPARK_PAD) : base) * 100) / 100;
  const x = i => sparkX(i, span);
  return {
    total: seriesPath(rows.total, x, scale),
    dots: seriesDots(rows.total, x, scale),
    /* `span` goes back with it: the pointer computes its bucket from exactly this
       number (number of buckets − 1) and not from the card width. `hold` likewise:
       the readout bridges with the same constant the path draws with. */
    rows: rows, max: max, points: nums.length, n: rows.total.length, span: span,
    hold: SPARK_HOLD,
  };
}

/* The window as number with unit: `15 min`, or `90 s` when it is not full
   minutes. The unit is that of the axis, not that of the language. */
const windowLabel = ws => {
  const s = Number(ws);
  if (!isFinite(s) || s <= 0) return '—';
  return s % 60 === 0 ? nf(s / 60, 0) + ' min' : nf(s, 0) + ' s';
};

/* The last real point of a series — the number that sits in the aria-label. */
const lastNum = arr => {
  for (let i = arr.length - 1; i >= 0; i--) if (isNum(arr[i])) return arr[i];
  return null;
};

/* ── The pointer on the curve (issue #102) ────────────────────────────────── */
/* The area is 34 px high and carries no y axis: a scale there would be
   smaller than its label. The pointer replaces it — it names **both**
   numbers of the bucket it points at, in the header where the
   legend sits. No box over the area (it covered exactly the shape you ask
   about), no new height, no new words: the two ids of the legend
   are the two ids of the readout.

   The state sits in a module variable and is read by `sparkline()`,
   not written into the DOM afterwards. That way every 2 s patch carries it
   by itself — the string is the function of this state (the same rule
   as `showDim` and `loadHideIdle`). A crosshair painted into the SVG
   by hand only would be gone twice a second. */
let sparkHover = null;            /* {key: host name, i: bucket index} or null */

/* Screen x → bucket. The viewBox (1000 units) is stretched onto the card,
   so viewBox units are not pixels: the fraction comes from
   the rectangle of the `<svg>`, the index from `span` — rounded, so a pointer
   between two buckets names the nearer one, and clamped, so a pointer at
   the edge does not point into a bucket that does not exist. */
function sparkIndex(clientX, rect, span) {
  const w = rect && rect.width > 0 ? rect.width : 0;
  if (!w) return 0;
  return Math.round(clamp((clientX - rect.left) / w, 0, 1) * Math.max(1, span));
}

/* A number, or `—`. A bucket without its own sample is not automatically no
   measurement: the probe runs every 10 s into 5 s buckets, every second one is
   empty by design (#96), and the line draws across it. The readout follows the
   line (#105): an empty bucket the pen crosses names the value of the segment —
   the sample before it — marked with `~`. The mark is the tilde and not the
   sample's timestamp: at 12 px `~152.5` is a number, `12:34` would be two
   readings in one column, and with `tabular-nums` the header does not shift by
   four digits when the pointer crosses a gap. A run of three or more empty
   buckets (a lost tick, an absent node) stays `—` — exactly where the line
   tears. `0` would never do: it would be the clock as a result. A held rate
   (issue #219) carries the same `~`: the number is real, the measurement behind
   it is older than the bucket. */
const sparkValue = (rows, i, hold, flags) => {
  const v = seriesValueAt(rows, i, hold, flags);
  return isNum(v.value) ? (v.held ? '~' : '') + nf(v.value, 1) : '—';
};

function sparkReadout(g, i) {
  const hold = g && isNum(g.hold) ? g.hold : SPARK_HOLD;
  const flags = g && g.rows ? g.rows.held : null;
  return {total: sparkValue(g && g.rows.total, i, hold, flags)};
}

/* After a state change the fleet is redrawn: `apply()`
   compares the string and writes only what changed — the
   `<svg>` stays, crosshair and the two numbers are added. */
function sparkRepaint() {
  if (last) apply('fleet', renderFleet(last.h));
}

function sparkHoverSet(key, i) {
  if (sparkHover && sparkHover.key === key && sparkHover.i === i) return sparkHover;
  sparkHover = {key: key, i: i};
  sparkRepaint();
  return sparkHover;
}

function sparkHoverClear() {
  if (!sparkHover) return null;
  sparkHover = null;
  sparkRepaint();
  return null;
}

/* The pointer is read at document level, like the tooltip: the card is
   patched every 2 s, a listener on the `<svg>` would be gone after the first patch.
   Computed against the plot area, not the whole block — the
   header carries legend and window and is no time axis. `touch` stays
   out: on a finger there is no hover, and the `aria-label` still names
   the last values of both series. */
function sparkMove(ev) {
  if (ev.pointerType === 'touch') return;
  const box = ev.target && ev.target.closest ? ev.target.closest('.spark') : null;
  const plot = box ? box.querySelector('.spark-plot') : null;
  if (!plot) return sparkHoverClear();
  const r = plot.getBoundingClientRect();
  if (ev.clientY < r.top || ev.clientY > r.bottom) return sparkHoverClear();
  const card = box.closest('[data-key]');
  if (!card) return sparkHoverClear();
  return sparkHoverSet(card.getAttribute('data-key'),
                       sparkIndex(ev.clientX, r, Number(plot.getAttribute('data-span'))));
}

document.addEventListener('pointermove', sparkMove);
/* When the pointer leaves the window, no `pointermove` comes any more — without these
   two lines the readout would stay on the last bucket. */
document.addEventListener('pointerout', ev => { if (!ev.relatedTarget) sparkHoverClear(); });
window.addEventListener('blur', sparkHoverClear);

/* The block: a header (unit left, the line in the middle, the window
   right) and the drawing below — 14 px header + 46 px area.

   The frame stands **always** (issue #96). Before, for a node without
   `series` an empty string came back: after a restart the block vanished
   and the card got shorter — "such dynamics are not good for the GUI". A
   node with 0, with 1 and with 200 samples now has the same geometry; what
   is missing is ink, not height.

   Since #237 the block draws **one** line: the node’s sum from
   `series_node.total`. A bucket without rate is a gap, not a mark — the
   block is `role="img"` with an `aria-label` and carries no tooltip, a
   state mark would be unexplained there; the state belongs in the cell above.
   What the block must say is the difference between "nothing measured" and
   "measured, but no rate": a node that works and has no rate yet
   is not empty. Hence `fleet.series_no_rate` as soon as the window
   carries samples and no numeric sum; `fleet.series_empty` stays for a
   truly empty window. The same choice is made by the `aria-label`. */
function sparkline(x) {
  const node = x && x.series_node;
  const g = node && Array.isArray(node.total) ? seriesGeom(node) : null;
  const drawn = !!(g && g.points);
  const win = windowLabel(node ? node.window_s : null);
  /* "Samples, but no rate": some bucket has a numeric `n`, and
     none a numeric sum. Only then is `series_no_rate` the truth. */
  const sampled = !!(g && g.rows.n.some(isNum));
  const empty = t(sampled && !drawn ? 'fleet.series_no_rate' : 'fleet.series_empty');
  /* A number, a state word, an age — the same words as in the cell
     (#237): the screen reader should not hear what the card does not show. */
  const state = rateState(x);
  const shown = v => (isNum(v) ? nf(v, 1) : '—');
  const aria = drawn
    ? x.name + ': ' + t('fleet.series_total') + ' ' + shown(state.live && state.live.total) +
      ' tok/s · ' + state.sub + ' · ' + win
    : x.name + ': ' + empty;
  /* Is the pointer on this card? Then the legend mark carries the number
     of its bucket, and the crosshair sits in the area. Without a sample in the block
     there is nothing to show — then the legend stays as it is. */
  const at = drawn && sparkHover && sparkHover.key === x.name ? sparkHover.i : null;
  const ro = at === null ? null : sparkReadout(g, at);
  const line = d => d
    ? '<path class="spark-line total" d="' + d + '" vector-effect="non-scaling-stroke"></path>'
    : '';
  const dot = d => d
    ? '<path class="spark-dot total" d="' + d + '" fill="none" stroke-width="5"' +
      ' stroke-linecap="round" vector-effect="non-scaling-stroke"' +
      ' style="stroke:var(--load)"></path>'
    : '';
  /* The mark keeps its pattern and gets the number beside it; the word is
     the same as without pointer, so the header does not wrap on hover.
     `tabular-nums` keeps the width steady while moving. */
  const key = (cls, label, v) =>
    '<span class="spark-key"><span class="sw ' + cls + '"></span>' + esc(label) +
    (v === null ? '' : '<b class="spark-v">' + esc(v) + '</b>') + '</span>';
  const cross = at === null ? '' :
    '<line class="spark-cross" x1="' + sparkX(at, g.span) + '" y1="0" x2="' +
    sparkX(at, g.span) + '" y2="' + SPARK_H + '" vector-effect="non-scaling-stroke"></line>';
  return `
      <div class="spark" style="position:relative" role="img" aria-label="${esc(aria)}">
        <div class="spark-head">
          <span class="spark-unit">tok/s</span>
          <span class="spark-leg">
            ${key('solid', t('fleet.series_total'), ro ? ro.total : null)}
          </span>
          <span class="spark-win">${esc(win)}</span>
        </div>
        <svg class="spark-plot" viewBox="0 0 ${SPARK_W} ${SPARK_H}" preserveAspectRatio="none" data-span="${g ? g.span : 1}" aria-hidden="true" focusable="false">${drawn
          ? line(g.total) + dot(g.dots) + cross
          : ''}</svg>${drawn ? '' : `
        <span class="spark-empty" style="position:absolute;left:0;right:0;bottom:0;height:${SPARK_H}px;display:flex;align-items:center;justify-content:center;font-size:var(--t-xs);color:var(--fg-3);pointer-events:none">${esc(empty)}</span>`}
      </div>`;
}

/* ── Host strip (issue #89) ──────────────────────────────────────────────── */
/* A node carries a colour and a pattern. Both hang on its identity
   — `node_id`, as oMLX reports it — and never on the index in `hosts[]`: otherwise
   a node leaving the pool would repaint all the others, and "M3 is the
   green one" would be wrong after every restart. A node without reported `node_id`
   falls back to the declaration `node_id_expected` (#351) and only then to its
   name; both are stable and likewise not positional. 16 slots are 4 tones × 4 patterns: two nodes can share a
   slot — the name stays in the text —, but never a tone without a
   different pattern. The mapping is the whole statement; it stands in
   docs/dashboard-design.md §3, not in a catalog (the strip needs
   no text and is `aria-hidden`). */
const HOST_TONES = 4;
const HOST_PATTERNS = ['solid', 'hatch', 'dots', 'lines'];

function hostSlot(x) {
  /* #351: oMLX's cluster route answers 404 with the feature switched off, so
     `/healthz` carries `node_id: null` (#284). The declaration `node_id_expected`
     is the same stable, identity-based string — without it the fallback to the
     name put alpha and beta in the same slot (both hash to 6). */
  const s = String((x && (x.node_id || x.node_id_expected || x.name)) || '');
  let h = 2166136261;                                  /* FNV-1a, 32 Bit */
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0) % (HOST_TONES * HOST_PATTERNS.length);
}

function hostStripe(x) {
  if (!x) return '';
  const slot = hostSlot(x);
  const tone = slot % HOST_TONES;
  /* The pattern is rotated by the tone: two nodes with the same tone therefore
     always get a different pattern. That is the invariant that carries the
     grayscale check — colour may be missing, pattern may not. */
  const pattern = HOST_PATTERNS[(Math.floor(slot / HOST_TONES) + tone) % HOST_PATTERNS.length];
  return '<i class="host-stripe" aria-hidden="true"' +
    ' data-host="' + esc(x.node_id || x.node_id_expected || x.name || '') + '"' +
    ' data-slot="' + slot + '"' +
    ' data-tone="' + (tone + 1) + '"' +
    ' data-pattern="' + pattern + '"></i>';
}

/* Name → node of the answer, so a row that knows only the name (the
   thread registry, the distribution) gets the strip of the same node. */
const hostsByName = h => new Map(((h && h.hosts) || []).map(x => [x.name, x]));

/* ── 1 Fleet ─────────────────────────────────────────────────────────────── */
/* Two bases, never mixed: `used_bytes` = estimate (oMLX /health,
   current_model_memory), `used_bytes_measured` = sum of actual_size
   (oMLX /v1/models/status). The card shows the measurement, the guard computes with
   the estimate — therefore the estimate stays visible as a second track. */
function memBar(h) {
  const hasMeasured = h.used_bytes_measured !== null && h.used_bytes_measured !== undefined;
  const measured = hasMeasured ? h.used_bytes_measured : h.used_bytes;
  const estimated = h.used_bytes;
  const ceiling = h.ceiling_bytes || 0;
  const hard = h.hard_threshold === null || h.hard_threshold === undefined ? 0.95 : h.hard_threshold;

  const ratio = ceiling ? measured / ceiling : null;
  const ratioEst = ceiling && estimated !== null && estimated !== undefined ? estimated / ceiling : null;
  const headroom = ceiling && measured !== null && measured !== undefined ? ceiling - measured : null;
  /* The guard decides on the estimate, not on the measurement. */
  const over = ratioEst !== null && ratioEst > hard;
  const hardPct = clamp(hard * 100, 0, 100);
  const usedPctN = ratio === null ? 0 : clamp(ratio * 100, 0, 100);
  const estPctN = ratioEst === null ? usedPctN : clamp(ratioEst * 100, 0, 100);
  const estWidth = Math.max(0, estPctN - usedPctN);
  const estExcess = estWidth > 0.05;

  const ariaMem = hasMeasured
    ? t('fleet.aria_measured', {measured: gb(measured), ceiling: gb(ceiling), estimated: gb(estimated)})
    : t('fleet.aria_estimate', {measured: gb(measured), ceiling: gb(ceiling)});

  return `
      <div class="mem">
        <div class="mem-top">
          <span class="lbl">${esc(t('fleet.memory'))}</span>
          <span class="mem-right">
            <span class="mem-amount">
              ${T('used', '<b class="num">' + gb(measured) + '</b>')}<span class="unit">GB</span>
              <span class="of">${esc(t('fleet.of'))}</span>
              ${T('ceiling', '<span class="num cap">' + gb(ceiling || null) + '</span>')}<span class="unit">GB</span>
            </span>
            ${hasMeasured ? '<span class="mem-est">' + T('used_est', esc(t('fleet.estimated', {v: gb(estimated)}))) + '</span>' : ''}
          </span>
        </div>
        <div class="bar" role="img" aria-label="${esc(h.name)}: ${esc(ariaMem)}">
          ${hostStripe(h)}
          <span class="fill${estExcess ? ' joint' : ''}${over ? ' over' : ''}" style="width:${usedPctN.toFixed(1)}%"></span>
          ${estExcess ? '<span class="est' + (over ? ' over' : '') + '" style="left:' + usedPctN.toFixed(1) + '%;width:' + estWidth.toFixed(1) + '%"></span>' : ''}
          <span class="danger" style="left:${hardPct.toFixed(1)}%"></span>
          <span class="hard" style="left:${hardPct.toFixed(1)}%"></span>
          <span class="limit"></span>
        </div>
        <div class="mem-foot">
          <span>${T('ratio', '<b style="color:var(--fg-2)">' + pct(ratio) + ' %</b>')} ${esc(t('fleet.used_pct'))}</span>
          <span>${T('headroom', gb(headroom) + ' GB')} ${esc(t('fleet.reserve'))}</span>
          <span>${T('hard', esc(t('fleet.hard_limit', {v: nf(hard * 100, 0)})))}</span>
        </div>
      </div>`;
}

/* ── The machine (issue hw-card) ─────────────────────────────────────────── */
/* What kind of machine the node is: chip and variant ("M5 Ultra"), GPU cores,
   memory and the load rate the node measured itself
   (`load_seconds_per_gb_estimate`, as GB/s = 1 ÷ value).

   One line under the card header, no new cell: the card’s grid
   stays as it is. If a value is missing — an older oMLX without
   `/admin/api/device-info`, a foreign backend, a timeout — a dash
   stands there. `nf()` delivers it for `null` by itself; a 0 would be a measurement
   nobody made.

   The `node_id` stands visibly in front, because the name does not
   identify the node: alpha was born as a clone of beta and is still called
   `MacStudio-von-the operator.local` on the network — two cards can carry the same
   name. Eight characters suffice to tell them apart, the full value sits in the tip. */
function hwLine(x) {
  const hw = x.hardware || {};
  const id = x.node_id ? String(x.node_id) : '';
  const idTip = t('fleet.hw_id_tip') + (id ? '\n' + id : '') +
    '\n' + t('common.source') + ': /healthz → hosts[].node_id';
  const tip = t('fleet.hw_tip') + '\n' + t('common.source') +
    ': /healthz → hosts[].hardware';
  /* The cache is a property of the machine, not of the model (issue #286):
     `Cache 15 GB` when the node says it is on and names the hot size,
     `Cache off` only when the node really said `enabled: false`, and `—` when
     the cache block is absent — "unknown" is never read as "off". */
  const cache = hw.cache || null;
  const cacheText = (cache && cache.enabled === false) ? t('fleet.hw_cache_off')
    : ((cache && cache.hot_cache_max_size_gb !== null
        && cache.hot_cache_max_size_gb !== undefined)
        ? t('fleet.hw_cache', {v: nf(cache.hot_cache_max_size_gb)}) : '—');
  const cacheTipParts = [t('fleet.hw_cache_tip')];
  if (cache) {
    cacheTipParts.push(t('fleet.hw_cache_ssd', {
      size: nf(cache.ssd_cache_max_size_gb),
      dir: cache.ssd_cache_dir || '—',
    }));
  }
  cacheTipParts.push(t('common.source') + ': /healthz → hosts[].hardware.cache');
  const cacheTip = cacheTipParts.join('\n');
  return '<div class="host-hw tip" data-tip="' + esc(tip) + '">' +
    '<span class="hw-id tip num" data-tip="' + esc(idTip) + '">' +
      esc(id ? id.slice(0, 8) : '—') + '</span>' +
    '<span>' + esc(t('fleet.hw_chip')) + ' ' +
      (hw.chip_name ? esc(hw.chip_name) : '—') + '</span>' +
    '<span class="num">' + esc(t('fleet.hw_gpu', {v: nf(hw.gpu_cores)})) + '</span>' +
    '<span class="num">' + esc(t('fleet.hw_ram', {v: nf(hw.memory_gb)})) + '</span>' +
    '<span class="num">' + esc(t('fleet.hw_rate', {v: nf(hw.load_rate_gbs, 1)})) + '</span>' +
    '<span class="num tip" data-tip="' + esc(cacheTip) + '">' + esc(cacheText) + '</span>' +
    '</div>';
}

/* Which models are locked **and** loaded on this node? That is exactly
   the check with which `ripple/calibration_api.py` rejects a calibration run
   (`host.locked_loaded()`), and the page has it long since: `models[].hosts[].lock`
   stands for "locked **and loaded here**", not for "locked". Without this
   line the button was free exactly when the click produces a 409 — on M5
   and M3 DeepSeek sits locked and loaded, on M3 without a bound thread,
   so the button looked inviting there and could do nothing (issue #128). */
function lockedOn(h, name) {
  const out = [];
  for (const m of ((h && h.models) || [])) {
    for (const x of (m.hosts || [])) {
      if (x.host === name && x.lock) out.push(m.id);
    }
  }
  return out.sort();
}

/* The order of the reasons is the endpoint’s (job → request → lock): the
   tooltip names the reason that would refuse first, so the page never promises
   another cause than the answer names. `force=1` overrides the
   running request, never the lock — that is the difference between "wait"
   and "unlock", and it stands in both tooltips.

   What is counted is `inflight`, not `thread_slots` (issue #220): a *bound*
   conversation is no running work. It holds its slot for the TTL, its
   answer was sent long ago, and a load costs it only the
   prefix cache it rebuilds on the next access anyway. On `thread_slots`
   the button stayed permanently off on an idle fleet (measured: both
   nodes `thread_slots 1`, `inflight 0`, thread idle) — the operator could not
   calibrate a node on which nothing runs. */
function calButton(x, h) {
  const locked = lockedOn(h, x.name);
  const running = (x.inflight || 0) > 0;
  const busy = !!calibBusy[x.name];
  const why = busy ? t('fleet.cal_busy')
            : running ? t('fleet.cal_held')
            : locked.length ? t('fleet.cal_locked', {models: locked.join(', ')})
                            : t('fleet.cal_ready');
  return `<button class="btn" data-node="${esc(x.name)}" onclick="calibrate('${esc(x.name)}')"` +
         `${busy || running || locked.length ? ' disabled' : ''} title="${esc(why)}">` +
         `${esc(t('fleet.calibrate'))}</button>`;
}

/* The end of the load is absolute: `started_at + eta_seconds` from
   /healthz. The display is only the distance to that number (#34). */

/* `size_gb` is already gigabytes (proxy.py rounds `bytes / 1e9`), `gb()` expects
   bytes instead — the double divisor showed "0.0 GB" for a 453 GB load
   (#36). Here therefore `nf`, not `gb`. */
const loadDeadline = L => (typeof L.started_at === 'number' && typeof L.eta_seconds === 'number'
  ? L.started_at + L.eta_seconds : null);

function loadingLine(x) {
  const L = x.loading;
  if (!L) return '';
  const at = loadDeadline(L);
  const left = at === null ? null
    : `<span data-deadline="${esc(at)}" data-deadline-kind="load">` +
      esc(deadlineText('load', at - pageNow())) + '</span>';
  return `<div class="loading tip" data-tip="${esc(tipBody(['loading', 'load_remaining']))}"><span>${t('fleet.loading', {model: esc(L.model)})}</span>` +
         `<span>${nf(L.size_gb, 1)} GB</span><span>${left === null ? '—' : left}</span>` +
         `${L.source ? '<span class="src">' + esc(L.source) + '</span>' : ''}</div>`;
}

/* A preload (issue #119) is a load without a request: the lock
   promises residency, and the service loads the model as soon as the node becomes
   healthy. The running operation sits in `loadingLine` (`source: preload`); here
   stand only the two sentences the load state cannot say: why a
   preload failed, and whom it evicted. Both from /healthz →
   hosts[].preloads, none of it invented here. */
function preloadLine(x) {
  const rows = [];
  (x.preloads || []).forEach(p => {
    const displaced = (p.displaced || []).join(', ');
    if (p.state === 'failed') {
      rows.push('<div class="loading preload-fail" data-model="' + esc(p.model) + '">' +
        '<span>' + t('fleet.preload_failed',
                     {model: esc(p.model), reason: esc(p.reason || '—')}) + '</span></div>');
    } else if (displaced) {
      rows.push('<div class="loading preload-evict" data-model="' + esc(p.model) + '">' +
        '<span>' + t('fleet.preload_displaced',
                     {model: esc(p.model), list: esc(displaced)}) + '</span></div>');
    }
  });
  return rows.join('');
}

/* ── Maintenance (operator action, admin key, issue #10) ─────────────────── */
/* "take a machine gently out of service, e.g. to apply updates":
   the node accepts no new work any more, running requests
   finish. The backend holds the window (`ripple/maintenance.py`,
   persisted), the card only displays it — `state`, `maintenance` and
   `inflight` come from /healthz, none of it invented here. */
const MAINT_PRESETS = [[30, 'maint.preset_30'], [60, 'maint.preset_60'], [null, 'maint.preset_endless']];

/* Local time of this machine, as `until` carries it — without locale formatting,
   so the display does not depend on the browser’s ICU version. */
const maintClock = iso => {
  const d = new Date(iso);
  return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
};

/* One sentence about the window, from the answer of GET/POST/DELETE — for the
   panel in the operations block, not for the card (which reads /healthz). */
const maintLine = v => {
  const w = v && v.maintenance;
  if (!w) return t('maint.none');
  return (w.until ? t('maint.until', {v: maintClock(w.until)}) : t('maint.endless')) +
    (w.minutes_left === null || w.minutes_left === undefined ? '' : t('maint.line_left', {v: nf(w.minutes_left, 0)})) +
    t('maint.line_by', {v: w.by || 'operator'}) +
    (v.in_pool ? t('maint.in_pool') : t('maint.not_in_pool')) +
    ((v.inflight || 0) > 0 ? t('maint.running', {n: nf(v.inflight)}) : t('maint.nothing_running'));
};

function maintControl(x, keyed) {
  const w = x.maintenance || null;
  /* Without a key the button is off and says why — the same rule as for
     Calibrate: the key sits in sessionStorage[’ripple_admin’]. */
  const dis = keyed ? '' : ' disabled';
  const why = keyed ? '' : ' title="' + esc(keyHelp()) + '"';
  const presets = MAINT_PRESETS.map(([m, id]) =>
    '<button class="btn maint-btn" data-node="' + esc(x.name) + '"' +
    ' onclick="maintenance(\'' + esc(x.name) + '\', ' + (m === null ? 'null' : m) + ')"' +
    dis + why + '>' + T('maint_preset', esc(t(id))) + '</button>').join('');

  /* work_in_progress is no state RIPPLE holds: it is `inflight > 0`
     on a node that accepts no new work any more. At 0 the machine is
     free and an update safe — then the line reads `ready_for_update`. */
  const drain = !w ? ''
    : ((x.inflight || 0) > 0
        ? '<span class="maint-drain">' + T('maint_drain', esc(t('maint.work_in_progress', {n: nf(x.inflight)}))) + '</span>'
        : '<span class="maint-done">' + T('maint_done', esc(t('maint.ready_for_update'))) + '</span>');
  const until = !w ? ''
    : (w.until ? T('maint_until', esc(t('maint.until', {v: maintClock(w.until)})))
               : T('maint_until', esc(t('maint.endless'))));
  const left = w && w.until ? T('maint_left', esc(t('maint.left', {v: nf(w.minutes_left, 0)}))) : '';
  const by = w ? T('maint_by', esc(t('maint.by', {v: w.by || 'operator'}))) : '';
  const end = !w ? ''
    : '<button class="btn maint-end" data-node="' + esc(x.name) + '"' +
      ' onclick="maintenanceClear(\'' + esc(x.name) + '\')"' + dis +
      ' title="' + esc(keyed ? t('maint.end_tip') : keyHelp()) + '">' +
      esc(t('maint.end')) + '</button>';

  return `
      <div class="maint${w ? ' on' : ''}" data-key="maint-${esc(x.name)}">
        <div class="maint-row">
          <span class="maint-lbl">${T('maint', esc(t('maint.label')))}</span>
          ${drain}${until}${left}${by}
          <span class="maint-btns">${presets}${end}</span>
        </div>
        ${keyed ? '' : '<div class="maint-why">' + esc(keyHelp()) + '</div>'}
      </div>`;
}

/* The load sentence of the slots cell (#224). `relative_load` is the share of
   the node's own single-stream rate that is lost right now: 1 − current rate /
   single-stream rate. 0 % means it still runs at its solo speed; a missing
   value is **not measured**, not 0 — a missing measurement is no statement
   about the machine, a 0 would be one. The number used to sit in the
   sub-label beside the target share, where two different quantities (`Ziel
   60 %`, a routing target, and `16 %`, a current loss) read as
   target-versus-actual of one quantity. The cell keeps one figure — slots held
   / slots allowed — and this sentence carries the load together with what it
   means, so the number is explained where it is read. */
function slotLoad(x) {
  if (!isNum(x.relative_load)) return t('fleet.slots_load_none');
  return t('fleet.slots_load', {v: nf(clamp(x.relative_load, 0, 1) * 100, 0)});
}

/* The age of the measurement in the unit you read it in (issue #80). Raw
   seconds were the cause of the overflow: "32018569 s ago" is five digits in a
   149.6 px cell and wider than the cell in seven languages; an
   age of 86 400 s is read as "1 d". The bounds are those of the
   calendar (60 s, 60 min, 24 h), not rounded — hence `Math.floor` and
   no fractional part: "1.5 d" would be a precision the measurement does not have.
   The sample count stood in the same line until #80 and has moved into the tooltip of the
   cell (see `metric(…, more)`): two pieces fit here in no
   language, one does. `null` means **not measured** — `fleet.no_sample`,
   not "0 s". */
function ageText(sec) {
  if (!isNum(sec)) return t('fleet.no_sample');
  if (sec <= 5) return t('fleet.now');
  if (sec < 60) return t('fleet.ago_s', {v: nf(sec, 0)});
  if (sec < 3600) return t('fleet.ago_min', {v: nf(Math.floor(sec / 60), 0)});
  if (sec < 86400) return t('fleet.ago_h', {v: nf(Math.floor(sec / 3600), 0)});
  return t('fleet.ago_d', {v: nf(Math.floor(sec / 86400), 0)});
}

/* ── the server’s measurement (issue #98) ────────────────────────────────── */
/* oMLX puts into every answer what it measured itself; `/healthz →
   hosts[].usage` is the summary per node. The cell shows **one**
   number: how many tokens of the last request came from the prefix cache, against
   the prompt size — `689 / 694` means "the cache carried it", `0 / 691`
   means "cold prefix". A missing value is `—` and never `0`: a 0 is
   a statement about the cache, a missing field is none. The ratio in the
   subline is derived (`cached / prompt`) and therefore not in the payload;
   the sample count and the rates sit in the tooltip. */
function cacheOf(x) {
  const u = (x && x.usage) || null;
  const last = (u && u.last) || {};
  if (!u || !isNum(last.cached_tokens)) return null;
  const prompt = isNum(last.prompt_tokens) && last.prompt_tokens > 0
    ? last.prompt_tokens : null;
  return {
    tokens: last.cached_tokens,
    prompt: prompt,
    share: prompt === null ? null : clamp(last.cached_tokens / prompt, 0, 1),
    samples: isNum(u.samples) ? u.samples : 0,
    pp: last.prompt_tokens_per_second,
    tg: last.generation_tokens_per_second,
  };
}

/* Can this model be served on this node *now* (issue #116)?
   `dispatch` answers the further question ("would RIPPLE send here?" — a
   cold start counts), and exactly from that the availability was derived
   before: a listed but not loaded model stood as routable next to
   `loaded: false`. The backend sends `routable` for this (residency, not lock).
   `phase === 'pp'` stays routable in addition: a request already runs there,
   the cold start is underway — the badge should not blink on every load
   (#18). The fallback applies only to payloads without the field (fixtures). */
const routableNow = r => !!r && (r.phase === 'pp' || (r.routable !== undefined
  ? r.routable === true
  : r.dispatch !== false && r.loaded === true));

/* The model cell summarizes the rows of a model, so it answers
   for the *model* — not for the first row the server just sorted to the top.
   Since #243 that answer is the level (`models[].level`) which
   the server derives from `resident` and `eligible` across the whole fleet; the
   cell reads it and recomputes nothing. A model the second node
   loaded is not cold, even when the first row says "not loaded"
   (DeepSeek on M5/M3, measured 2026-12-09). */

/* The measured curve of one node (#210): the concurrency levels it has a decode
   rate for. A run of three or more levels reads as a range (`1–5`), a run of one
   or two stays as numbers (`1, 3`), and an empty list as the dash every empty
   cell uses — "no level" is not a zero. Three, not two: `3–4` is no shorter than
   `3, 4` and reads as a value range, which is the mistake #222 fixed once
   already. Sorted and deduplicated here because the cell is a summary: the
   payload already promises a sorted list, and a cell that repeated a level
   would read as a second measurement. */
function curveLevels(levels) {
  const v = Array.from(new Set((levels || []).filter(isNum))).sort((a, b) => a - b);
  if (!v.length) return '—';
  const parts = [];
  let start = v[0];
  let prev = v[0];
  for (let i = 1; i <= v.length; i += 1) {
    const cur = v[i];
    if (i < v.length && cur === prev + 1) { prev = cur; continue; }
    /* more than two in a row — a two-level run would gain nothing */
    parts.push(prev - start >= 2 ? start + '–' + prev
      : (start === prev ? String(start) : start + ', ' + prev));
    start = cur;
    prev = cur;
  }
  return parts.join(', ');
}

/* Does this node have a measured curve at all? The levels outlive a restart,
   the series ring does not, so the two cells below answer different questions
   (#223): with a curve but no series, "no measurement" would read as a property
   of the node instead of "nothing since the process started". */
function hasCurve(x) {
  return Array.isArray(x && x.curve_levels) && x.curve_levels.length > 0;
}

/* The one rate of the card (#237): the number, one word that says what it is,
   and its age. Five states, and the word follows the number — never the other
   way round, so a dash is never dressed up as a measurement.

   | total  | n    | word                                   |
   |--------|------|----------------------------------------|
   | null   | null | `series_since_restart` / `series_empty` |
   | null   | > 0  | `rate_busy_unknown`                     |
   | number | —    | `rate_unrated` when `unrated_n > 0`     |
   | number | —    | `rate_held` when `partial` and no unrated |
   | number | —    | none — the age is the whole sub-line    |

   The age is `ageText()`, the page's one formatter: `now` up to five seconds,
   then s/min/h/d. A raw `{s} s` entry would put `vor 720 s` under a rate that
   is twelve minutes old. `rate_age_s` belongs to a positive total (the age of
   the measurement behind it), `age_s` to `0.0` (the age of the sample that
   says "nothing ran"). A `null` age drops the age and keeps the word. */
function rateState(x) {
  const live = liveRates(x);
  const rated = !!(live && isNum(live.total));
  const kind = !rated
    ? (live && isNum(live.n) && live.n > 0 ? 'busy' : 'empty')
    : (isNum(live.unrated_n) && live.unrated_n > 0 ? 'unrated'
      : (live.partial ? 'held' : 'plain'));
  const word = kind === 'empty'
    ? (hasCurve(x) ? t('fleet.series_since_restart') : t('fleet.series_empty'))
    : kind === 'busy' ? t('fleet.rate_busy_unknown')
      : kind === 'unrated' ? t('fleet.rate_unrated')
        : kind === 'held' ? t('fleet.rate_held') : '';
  const sec = !rated ? null : (live.total > 0 ? live.rate_age_s : live.age_s);
  const age = isNum(sec) ? ageText(sec) : null;
  /* A word and an age, or one of them; a state with neither still says
     something, and `ageText(null)` is `fleet.no_sample`. */
  const sub = [word, age].filter(Boolean).join(' · ') || ageText(null);
  return {live: live, rated: rated, kind: kind, word: word, age: age, sub: sub};
}

/* The age of the curve (#223): `hosts[].curve_measured_at` is the newest
   `measured_at` among the levels in force, ISO 8601, `null` when there is no
   curve. `pageNow()` is the clock the page counts against, so a browser with a
   skewed clock still reads the age right. `null` — no curve, or a level the
   store has not stamped yet — leaves the sub-line empty; `—` already says why. */
function curveAgeOf(x) {
  const at = x && x.curve_measured_at;
  if (typeof at !== 'string' || !at) return null;
  const parsed = Date.parse(at);
  if (!isFinite(parsed)) return null;
  return Math.max(0, pageNow() - parsed / 1000);
}

function renderFleet(h) {
  const keyed = !!adminKey();
  return (h.hosts || []).map(x => {
    const cache = cacheOf(x);
    const split = threadSplit(h, x.name);
    const loaded = (x.models_loaded || []).length;
    const routable = (h.models || []).filter(m =>
      (m.hosts || []).some(r => r.host === x.name && routableNow(r))).length;
    // The declared site against the one the used address falls into (issue #67).
    // A location is data, so a contradiction is shown here — the same fact
    // `ripple doctor` reports as one check.
    const siteWarn = x.site_mismatch
      ? '<span class="site-warn">⚠ ' + esc(t('fleet.site_mismatch',
          {declared: x.site, derived: x.site_derived || '?'})) + '</span>'
      : '';
    /* Role and site, one field (#263): the dot belongs only *between*
       two values. A host without `site:` in `config.yaml` (alpha) carried
       a "·" without a right half before; now only the role stands there. */
    const roleSite = [x.role, x.site]
      .filter(v => v !== null && v !== undefined && String(v).trim() !== '')
      .map(esc).join(' · ');
    /* The one rate of the card (#237): the node’s sum, its age and a
       word that says what the number is. The rate per request is gone from the card
       — `total / n` across models averages a DeepSeek with
       a Qwen and describes neither; it sits in the distribution,
       where the model has a name. `flip` opens the tip to the left because the
       cell sits at the card’s right edge. */
    const state = rateState(x);
    /* The state carries its own sentence; `n` stands **only** in the tip ("a
       third concurrency number next to `inflight` and `Thread-Slots` would be
       confusion, not the cure"), and the age stands where it
       is read — in the subline. */
    const why = state.kind === 'busy' ? t('fleet.rate_busy_unknown_tip')
      : state.kind === 'unrated' ? t('fleet.rate_unrated_tip')
        : state.kind === 'held' ? t('fleet.rate_held_tip') : '';
    const when = state.age && isNum(state.live && state.live.n)
      ? t('fleet.rate_when', {age: state.age, n: nf(state.live.n, 1)}) : '';
    const rateTip = [why, when,
      t('common.source') + ': /healthz → hosts[].series_node'].filter(Boolean).join('\n');
    const rateCell = '<div class="metric tip cell flip rate rate-t"' +
      ' data-tip="' + esc(rateTip) + '">' +
      '<div class="metric-lbl">' + esc(t('fleet.series_total')) + '</div>' +
      '<div class="metric-val num">' +
        (state.rated ? nf(state.live.total, 1) + '<span class="den"> tok/s</span>' : '—') + '</div>' +
      '<div class="metric-sub">' + esc(state.sub) + '</div>' +
      '</div>';
    const metric = (keys, label, value, sub, flip, more, cls) =>
      cell(keys, '<div class="metric-lbl">' + label + '</div>' +
                 '<div class="metric-val num">' + value + '</div>' +
                 '<div class="metric-sub">' + sub + '</div>', flip, more, cls);
    /* Where the node comes from (Issue #70): from the handwritten
       config.yaml or from the overlay the page itself writes. Without
       this mark a node added on the page looks like one
       someone forgot in the file. The tip names its source like every
       other (`tipBody` builds `tip.<key>` + source; here the sentence stands directly,
       because there is no second sentence to translate). */
    const srcBadge = '<span class="host-src" data-src="' + esc(x.source || 'config') + '"' +
      ' data-tip="' + esc(t('fleet.source_tip') + '  ' + t('common.source') +
                           ': /healthz → hosts[].source') + '">' +
      esc(t(x.source === 'overlay' ? 'fleet.source_overlay' : 'fleet.source_config')) +
      '</span>';
    /* A cluster arrives as one `hosts[]` row (issue #194): its machines are
       `members`, not rows, so the card stays one card with every number it
       already had. The chip carries `world_size` — the one figure the row
       would otherwise not show — and the member list hangs off a `?` beside
       it: two addresses inside the card body would make one row as tall as
       two and read as two nodes again. */
    const members = Array.isArray(x.members) ? x.members : [];
    /* The curve cell (#210): the levels this node can take a moved thread at.
       One figure in the cell, the sentence in the tooltip — same rule as every
       other cell here. */
    const levels = Array.isArray(x.curve_levels) ? x.curve_levels : [];
    /* How old the levels are (#223). The cell said `1–4 parallel` and left the
       sub-line empty while the two rate cells next to it said "no measurement";
       the age is what turns the two into one state: the levels are a
       measurement from before the restart, the series is the one since it. No
       curve and no stamp leave the line empty — the value is `—` and
       `fleet.no_sample` says the rest. */
    const curveAge = curveAgeOf(x);
    const curveSub = isNum(curveAge)
      ? esc(t('fleet.curve_measured', {age: ageText(curveAge)}))
      : '';
    /* `world_size` stays null until oMLX starts the deployment (the plan's
       "cluster, not loaded yet"), and the declared member list is the count
       then: "one model across — machines" would read as a defect instead of
       as a state the operator is waiting out. */
    const worldSize = isNum(x.world_size) ? x.world_size : (members.length || null);
    const memberTip = members.map(mb => {
      /* The id is shortened to eight characters: a full oMLX id is a UUID and
         would push the line past the tooltip's 320 px. */
      const node = mb.node_id ? String(mb.node_id).slice(0, 8) : '—';
      /* Two literal ids in the ternary, not a composed one: the i18n scan
         reads literals and would take a prefix for a missing entry. */
      const verdict = mb.reachable ? t('fleet.member_ok') : t('fleet.member_unreachable');
      let line = [mb.address || '—', node, verdict].join(' · ');
      /* `identity_ok: false` is the one member fact that must not be inferred
         from `reachable`: the member answers, but it is not the machine the
         configuration names (step 3 of the plan). */
      if (mb.identity_ok === false) line += ' · ' + t('fleet.member_identity_bad');
      if (mb.error) line += ' (' + mb.error + ')';
      return line;
    });
    const clusterChip = x.cluster
      ? '<span class="chip cluster tip" data-tip="' +
          esc(t('fleet.cluster_tip', {n: nf(worldSize)})) + '">' +
          esc(t('fleet.cluster')) +
          (isNum(worldSize)
            ? '<span class="den"> ×' + nf(worldSize) + '</span>' : '') +
        '</span>' +
        (memberTip.length
          ? '<span class="tip cluster-members" data-tip="' +
              esc(memberTip.join('\n')) + '">?</span>'
          : '')
      : '';

    return `
    <article class="card host" data-key="${esc(x.name)}">
      ${hostStripe(x)}
      <div class="host-head">
        <div class="host-title">
          <h3>${esc(x.name)}</h3>
          ${chip(x.state || x.status || 'unknown', x.phase || null,
                 x.phase ? phaseTip(x.phase, 'hosts[].phase') : '')}
          ${clusterChip}
          ${roleSite ? '<span class="role">' + roleSite + '</span>' : ''}
          ${srcBadge}
          ${siteWarn}
        </div>
        <div class="host-addr">
          <span class="addr">${T('address', esc(x.address))}</span>
          <span class="addr-note">${T('addr_sw', esc(t('fleet.addr_note', {n: nf((x.addresses || []).length),
            m: nf(x.addr_switches)})))}</span>
          ${calButton(x, h)}
        </div>
      </div>
      ${hwLine(x)}
      ${memBar(x)}
      ${loadingLine(x)}
      ${preloadLine(x)}
      <div class="metrics">
        ${metric(['inflight', 'max_inflight', 'spill'], esc(t('fleet.inflight')),
                 nf(x.inflight) + '<span class="den"> / ' + nf(x.max_inflight) + '</span>',
                 esc(t('fleet.spill_from', {v: nf(x.spill_threshold)})))}
        ${metric(['slots', 'max_threads', 'target_share'], esc(t('fleet.slots')),
                 nf(x.thread_slots) + '<span class="den"> / ' + nf(x.max_threads) + '</span>',
                 esc(t('fleet.target', {v: nf((x.target_share || 0) * 100, 0)})),
                 false,
                 /* The cell's own sentence (#224), after the glossary: what the
                    cell is, what the target means, and the current load with
                    its meaning. The target share and the relative load are two
                    different quantities — putting both in the sub-label made
                    them read as target-versus-actual of one. The split stays
                    the last line (#93): the cell is one figure in a 150 px box,
                    and a second number there breaks the layout in half the
                    languages. */
                 t('fleet.slots_what', {used: nf(x.thread_slots), max: nf(x.max_threads),
                                        target: nf((x.target_share || 0) * 100, 0)}) +
                 '\n' + slotLoad(x) +
                 '\n' + t('fleet.slots_split', {active: nf(split.active), idle: nf(split.idle),
                                                silent: nf(split.silent)}))}
        ${metric(['curve_levels'], esc(t('fleet.curve')),
                 /* #222: `1–4` alone read as a value range ("the curve lies
                    between 1 and 4") instead of as the levels measured. The
                    unit says which — the same `.den` span `tok/s` and `×2`
                    already carry. */
                 esc(curveLevels(levels)) + (levels.length
                   ? '<span class="den"> ' + esc(t('fleet.curve_unit')) + '</span>'
                   : ''),
                 levels.length ? curveSub : esc(t('fleet.no_sample')))}
        ${metric(['rtt'], 'RTT',
                 nf(x.rtt_ms, 1) + '<span class="den"> ms</span>',
                 esc(t('fleet.probe', {host: x.name})), true)}
        ${rateCell}
        ${metric(['cache'], esc(t('fleet.cache')),
                 cache ? nf(cache.tokens) +
                   (cache.prompt === null ? '' : '<span class="den"> / ' + nf(cache.prompt) + '</span>')
                   : '—',
                 cache && cache.share !== null
                   ? esc(t('fleet.cache_hit', {v: nf(cache.share * 100, 0)}))
                   : esc(t('fleet.no_sample')),
                 false,
                 cache ? esc(t('fleet.samples', {n: nf(cache.samples)})) +
                   (isNum(cache.pp) && isNum(cache.tg)
                     ? '\n' + esc(t('fleet.rates', {pp: nf(cache.pp, 1), tg: nf(cache.tg, 1)}))
                     : '')
                   : '',
                 'wide')}
      </div>
      ${sparkline(x)}
      <div class="host-foot">
        <span class="ver">${T('version', esc(t('fleet.version', {v: x.version || '—'})))}</span>
        <span>${T('guard', 'Guard ' + esc(x.guard_enabled ? t('common.on') : t('common.off')))}</span>
        <span>${T('models_avail', esc(t('fleet.models', {n: nf(x.models_available)})))}</span>
        <span>${T('loaded_routable', esc(t('fleet.loaded_routable', {loaded: nf(loaded), routable: nf(routable)})))}</span>
        <span>${T('requests', esc(t('fleet.requests', {n: nf(x.requests_total)})))}</span>
        <span>${T('errors', esc(t('fleet.errors', {n: nf(x.errors_total)})))}</span>
      </div>
      ${maintControl(x, keyed)}
    </article>`;
  }).join('');
}

/* ── 2 Models ────────────────────────────────────────────────────────────── */
/* Loaded models are the answer to FA-22 point 2 (a matrix model × node with
   residency). The available-but-not-loaded ones are the same matrix with the
   answer "no": they cost disk, not memory, and there are twenty of them. They
   stay in the table, collapsed behind one row that names their number — the
   design hands that content decision to this issue (§6). */
/* Expanded by default: Models is its own tab since #56, so the tab's job is to
   show what the fleet has, not what it has loaded. A click on the divider row
   collapses the twenty dimmed rows when an operator wants only the busy ones. */
let showDim = true;

/* ── Model policy (operator action, issue #11) ───────────────────────────── */
/* One state per (node, model), four target values, and it is pure
   RIPPLE state (#257):

     in_service  routed and in /v1/models
     disabled    not routed, stays in /v1/models  (paused)
     hidden      not routed, not in /v1/models
     unlisted    not permitted — the initial state of every new model

   #256 had two mechanisms for this (allow-list **and** policy), so two
   controls that AND together: 11 buttons and 1 select field on
   one screen, and the button forced the order "first in service,
   then out of the list". Since #257 there is one door: default deny is the
   initial state, not a second list. The control therefore sits in
   the node cell — one row is one (model, node) pair, one state. */
/* The state is a token (it goes to the server like that), the word comes from
   the catalog — `disabled` stood here before as an id and was therefore shown
   in English in the German view. */
const POLICY_STATES = [['in_service', 'models.policy_active'],
                       ['disabled', 'models.policy_disabled'],
                       ['hidden', 'models.policy_hidden'],
                       ['unlisted', 'models.policy_unlisted']];

const POLICY_LABEL = new Map(POLICY_STATES);

/* The word for a state, or `''` for a payload that names none
   (page against a server from before #257: `policy` does not exist there). */
const policyWord = state => (POLICY_LABEL.has(state) ? t(POLICY_LABEL.get(state)) : '');

/* The tooltip names the state /healthz reports, and the source — the
   state itself is a fact, not decoration. If the payload names no state,
   the tooltip names none either: "currently in service" would be, for a row
   the page knows nothing about, a claim. */
const policyTip = word => tipBody(['policy']) +
  (word ? '\n' + t('models.policy_tip', {level: word}) : '');

function policyControl(m, x, keyed) {
  /* An oMLX builtin gets no select field (issue #118): it stands in no
     list, no state would have an effect there, and a field that cannot
     change would look like a decision that does not exist. The cell
     stays without a field; the lock beside it says what the model is. */
  if (m.builtin) return '';
  /* Without `policy`, the page claims no state: no entry is
     selected and an empty field stands in front. A fallback to
     "permitted ? in_service : disabled" would be an invention — `permitted` says
     only that something said no, not who. The same rule as for the
     payload without `allowed` in #243. */
  const state = policyWord(x.policy) ? x.policy : '';
  const opts = POLICY_STATES.map(([value, label]) =>
    '<option value="' + value + '"' + (value === state ? ' selected' : '') + '>' +
    esc(t(label)) +
    '</option>').join('');
  const none = state ? '' : '<option value="" selected disabled>—</option>';
  /* Without a key the field is off and the table says why (keyHelp()) —
     the same rule as for Calibrate and maintenance: the key sits in
     sessionStorage[’ripple_admin’]. */
  return '<select class="pol-sel" data-level="' + esc(state) + '"' +
    ' data-node="' + esc(x.host) + '" data-model="' + esc(m.id) + '"' +
    ' data-tip="' + esc(policyTip(policyWord(state))) + '"' +
    ' aria-label="' + esc(t('models.policy_aria', {model: m.id, host: x.host})) + '"' +
    ' onchange="modelPolicy(this)"' + (keyed ? '' : ' disabled') + '>' +
    none + opts + '</select>';
}

/* What a model is (issue #193): oMLX names the type in `/v1/models`, and
   `/healthz → models[].type` carries it up to here. Only the two classes that
   never hold a thread get a badge — `llm` is the normal case
   and needs none, and a missing type is not a claim but an
   empty field. The type also decides the currency of the distribution block
   (`distKey`), not the number of slots occupied right now: a chat model without
   a warm thread can have one tomorrow, an embedding model never. */
const TYPE_CHIP = {embedding: 'models.type_embedding',
                   reranker: 'models.type_reranker'};
const modelType = m => String((m && m.type) || '').toLowerCase();
const isUtilityModel = m => !!TYPE_CHIP[modelType(m)];
const typeChip = m => {
  const id = TYPE_CHIP[modelType(m)];
  return id ? '<span class="chip model-type">' + esc(t(id)) + '</span>' : '';
};

/* Who took a model off a node, and when (issue #247).
   `gone` carries the whole event from `/healthz → models[].hosts[].gone`:
   `source` says whether it was RIPPLE’s own preload (`preload`) or the node
   itself (`external` — oMLX’ prefill guard, the oMLX UI, a client on
   :8000), `at` when, `reason` the node’s sentence. That is `null` as long as
   oMLX delivers none — then none is invented either: the page says "the
   node took it away", not why. `evicted_by` stays the fallback for
   a page that holds a payload from before #247 (the same glyph, as
   before). */
const goneAge = g => {
  const at = g && g.at;
  const parsed = typeof at === 'string' ? Date.parse(at) : NaN;
  return isFinite(parsed) ? ageText(Math.max(0, pageNow() - parsed / 1000)) : '—';
};

function goneTip(x) {
  const g = x && x.gone;
  if (g) {
    const ago = goneAge(g);
    if (g.source === 'external') {
      return g.reason
        ? t('models.gone_external_reason', {ago: ago, reason: g.reason})
        : t('models.gone_external', {ago: ago});
    }
    return t('models.gone_preload', {model: g.by, ago: ago});
  }
  return x && x.evicted_by ? t('models.evicted_by', {model: x.evicted_by}) : null;
}

/* ── Prefill price and warm latency per (model, node) — issue #288 ───────── */
/* The cell carries **two** statements in **two** units, and they never become
   one: the price of a prefill (tok/s, measured cold) and the latency the
   prefix cache buys (seconds to first token). A rate from a warm
   minute would be no capacity: measured on 14.12.2026 on M5, 4 540 tokens in
   0.11 s are "41 000 tok/s", and the two uncached tokens in it "18 tok/s" —
   both overhead. Therefore a time stands there and nothing else.

   Four states, distinguishable without hover, because they are four different
   claims:
     calibration → `PP 4 543 tok/s · kalibriert`      (a cold 16k measurement)
     estimated   → `PP kalt 3 677 tok/s · gemessen`   (p90 over cold minutes)
     operator    → `PP 4 000 tok/s · gesetzt`         (by hand or from config.yaml)
     else        → `—` and the reason in the tooltip  (no cold sample)

   What is read is the router’s resolution: the model rate beats the node’s
   (`cfg.load_key_rate`), and the **origin comes from the same level** as the
   number — otherwise one rate would claim the other’s source. A price set
   by hand is no measurement, but it **is** a price: until
   #293 it stood there as `—`, the same sign as "there is no price", while its
   own tooltip named the number. Four origins, four words — the word says
   the origin, the tooltip the number and that it is the configured one. */

/* The state of a pair: `calibrated` | `measured` | `operator` | `none`.
   `curve` carries the measured prefill size curve when there is one (#290):
   the cell stays what `ppPair` said before, the tooltip names it. */
function ppPair(keys, model, host) {
  if (!keys) return {state: 'none', rate: null, source: null, curve: null};
  const curves = keys.models && keys.models[model] && keys.models[model].pp_curve;
  const curve = curves && curves[host] && typeof curves[host] === 'object'
    ? curves[host] : null;
  const own = keys.models && keys.models[model] && keys.models[model].pp;
  const node = keys.pp && keys.pp.rates;
  const modelRate = own && isNum(own[host]) ? own[host] : null;
  const nodeRate = node && isNum(node[host]) ? node[host] : null;
  const rate = modelRate !== null ? modelRate : nodeRate;
  if (rate === null) return {state: 'none', rate: null, source: null, curve};
  const src = keys.source || {};
  const table = modelRate !== null ? (src[model] && src[model].pp)
                                   : (src['*'] && src['*'].pp);
  const source = (table && table[host]) || null;
  const state = source === 'calibration' ? 'calibrated'
              : source === 'estimated' ? 'measured' : 'operator';
  return {state, rate, source, curve};
}

/* The tooltip of the price: what was measured, and where the number comes from. */
function ppTip(keys, model, host, pp) {
  const est = keys && keys.estimates && keys.estimates[model]
    && keys.estimates[model][host] && keys.estimates[model][host].pp;
  let line;
  if (pp.curve) {
    line = t('models.pp_tip_curve');
  } else if (pp.state === 'calibrated') {
    line = t('models.pp_tip_calibrated');
  } else if (pp.state === 'measured') {
    line = t('models.pp_tip_measured',
             {minutes: nf(est && isNum(est.minutes) ? est.minutes : null)});
  } else if (pp.state === 'operator') {
    line = t('models.pp_tip_operator', {v: nf(pp.rate, 0)});
  } else {
    line = t('models.pp_tip_none');
  }
  return line + '\n' + tipText('pp_price');
}

/* The tooltip of the latency: the median, the minutes it carries, and the share
   the cache held — the same selection of minutes, no second one. */
function ttftTip(w) {
  if (!w) return t('models.ttft_tip_none') + '\n' + tipText('warm_ttft');
  return t('models.ttft_tip', {n: nf(w.minutes), cached: nf(w.cached),
                               prompt: nf(w.prompt)}) + '\n' + tipText('warm_ttft');
}

function modelRows(m, order, keyed, alias, keys, warm) {
  /* A cluster is one logical node (issue #194): if a payload lists one of its
     member addresses as a host of the model, that row belongs to the cluster's
     row. Two rows for one deployment would read as two nodes serving the same
     model — the duplication this step exists to remove. `alias` maps such an
     address to the name of the cluster's `hosts[]` row; without it (every
     non-cluster payload) this is the plain one-row-per-host loop it was. */
  const byHost = new Map();
  for (const x of m.hosts) {
    const name = (alias && alias.get(x.host)) || x.host;
    const row = name === x.host ? x : Object.assign({}, x, {host: name});
    const prev = byHost.get(name);
    if (!prev) { byHost.set(name, row); continue; }
    /* The two entries describe the same node: keep the one that carries the
       resident weight, so LOADED and tok/s do not go empty. */
    if (row.loaded && !prev.loaded) byHost.set(name, row);
  }
  const hosts = [...byHost.values()]
    .sort((a, b) => (order.get(a.host) ?? 9) - (order.get(b.host) ?? 9));
  return hosts.map((x, i) => {
    /* Two dimmings, and they are ordered (#256/#257): `dim` means "not
       loaded, but reachable", `off` means "not permitted" — that is the
       quieter statement, so `off` stands in the class after `dim` and the
       stylesheet paints it last. No amber: amber is the colour of `cold`
       and means "a load could still happen", `off` means the opposite.
       Only `unlisted` is `off`: `disabled` and `hidden` are decisions of
       the operator about a permitted model, not a refusal — and a payload
       without `policy` claims nothing, not even a dimming. */
    /* An oMLX builtin has no permission and no policy (#118, #346): the
       level `unlisted` there is no no to a request but the list
       that never existed for a builtin — and the operator cannot change it in the GUI.
       Therefore no dimming: the node rows of a builtin look
       the same, even when an old entry in the store carries a different level. */
    const cls = [i === 0 ? 'group-start' : '', x.loaded ? '' : 'dim',
                 (x.policy === 'unlisted' && !m.builtin) ? 'off' : ''].filter(Boolean).join(' ');
    const goneNote = goneTip(x);
    let out = '<tr class="' + cls + '" data-key="' + esc(m.id + '|' + x.host) + '">';
    if (i === 0) {
      /* The cell shortens long names with "…"; the level’s mark is
         shortened along. The `title` therefore carries the level too, or it would be
         lost when hovering a shortened name (#19). Above the name
         stands the lock’s padlock since #23 — in this cell, because the lock applies per
         model and the cell summarizes the rows of a model.
         The lock prevents unloading — it does not prove that it is loaded;
         its tooltip says so (`lock.nowhere`). */
      /* The cell summarizes the rows of a model and therefore answers
         for the model, not for `hosts[0]` (#242): the level comes as
         `models[].level` from the server, which derives it from `resident` and `eligible` across
         the whole fleet — the cell reads it and recomputes nothing
         (#243). The state of *one* node stays in its row: the sentence in
         the node cell carries it. */
      const lv = levelOf(m);
      const label = lv === null ? '' : ' · ' + t(LEVELS[lv]);
      out += '<td class="model-cell" rowspan="' + hosts.length + '" title="' + esc(m.id + label) + '">' +
             lockButton(m, keyed) +
             /* Beside the lock, not behind the name: the lock stands
                above the name anyway and costs no line height — the mark
                here inherits the same trick (#139). It stands there only when the
                payload carries a level. */
             levelIcon(m) +
             '<span class="model-line"><span class="model-name">' + esc(m.id) + '</span>' +
             '</span>' + typeChip(m) + '</td>';
    }
    out += '<td class="node-cell" data-label="' + esc(t('models.th_node')) + '">' +
           /* The node name carries the sentence of this row (#243): what *this*
              node does with the model, in the order of the gates. It stands in the
              tooltip and not as a second text in the cell — the column is
              narrow, and the sentence is an explanation, not a value. */
           '<span class="node-name tip" data-tip="' + esc(hostTip(x, m)) + '">' + esc(x.host) + '</span>' +
           /* A model a preload evicted (issue #119) stays visible in the
              model: `evicted_by` names the event that cost it.
              The lock wins the eviction — it must not disappear.
              Since #247 the same glyph also carries the case RIPPLE did *not*
              cause: `gone.source === 'external'` means "the node took
              it away itself" (oMLX’ prefill guard, the UI, a
              client on :8000), and the tooltip says who and when. Own
              class, because that was not RIPPLE’s decision — `--down` instead of
              `--warn`. The sentence stands in the tooltip, never in a `::after`: the
              layer `#tip-layer` is the only one `.table-wrap` does not
              clip. */
           (goneNote
             ? '<span class="evicted tip' +
               (x.gone && x.gone.source === 'external' ? ' gone-external' : '') +
               '" data-tip="' + esc(goneNote) + '">▼</span>'
             : '') +
           policyControl(m, x, keyed) + '</td>';
    /* Since #18 the dot also says what the node does with the model: `pp`
       blinks orange (prefill — waiting), `tg` blinks green (it flows). If no
       phase is active, it stays the quiet dot from before. The phase hangs on
       both dots, also on the empty one: a model being cold-loaded right now
       is not yet `loaded`, but already waits for its first token — exactly
       the case the page is there for. The `title` names phase and source,
       so the colour is never the only carrier.

       Since #149 loading takes precedence over prefill: as long as the node
       loads *this* model, the dot blinks blue (`load`). `pp` there would be only
       a symptom — the request waits because the weights are not there yet,
       and a 453 GB load takes minutes in which the dot would otherwise look like
       an ordinary prefill. Both facts come from `/healthz`, neither
       is derived here. */
    const ph = x.loading ? 'load' : (x.phase || null);
    const phaseAttr = ph ? ' data-phase="' + esc(ph) + '"' : '';
    const where = x.loading ? 'models[].hosts[].loading' : 'models[].hosts[].phase';
    /* #343: `geladen`, `running` and `threads` are momentary states — they sit
       next to each other in one neutral `now` band (outer edges only); `tok/s`
       follows them but stays outside the band (`tg_tps` is a process-lifetime
       EMA, not a `now` value). */
    out += '<td class="num now l" data-label="' + esc(t('models.th_loaded')) + '">' +
           '<span class="dot ' + (x.loaded ? 'on' : 'off') + '"' + phaseAttr +
           ' title="' + esc((x.loaded ? t('models.dot_loaded') : t('models.dot_available')) +
                            (ph ? ' · ' + phaseTip(ph, where) : '')) +
           '"></span></td>';
    out += '<td class="num now" data-label="' + esc(t('models.th_req')) + '">' +
           T('running', nf(x.inflight)) + '</td>';
    out += '<td class="num now r" data-label="' + esc(t('models.th_threads')) + '">' +
           /* An embedding or rerank model never holds a thread (issue
              #193): `0` would be no measurement here but a number that stays
              the same forever. The dash says "does not apply here"; for a
              chat model the 0 stays a real zero. */
           (isUtilityModel(m) ? '—' : T('threads_m', nf(x.threads))) + '</td>';
    /* tok/s stands behind LOADED in bold since 21.11.2026:
       it is the only number in the row that changes every second, and
       the reason you open the table at all. SIZE and CONTEXT
       are static and therefore stand at the end — the row reads from left
       to right as "what runs, how fast, how much, how big".
       One number, and it is the one measured for *this* (node, model) pair
       (#124). The rate oMLX reports per request and the service smooths
       (alpha 0.3) falls when requests run in parallel — it is not a property
       of the machine. Until a request for this model has finished on this node
       there is no such number, and the cell says so with the same dash the
       rest of the table uses; a measured zero is a number and stays `0,0`.
       An oMLX builtin is never routed (`builtin`, #118), so it never gets a
       measurement and keeps the dash.

       The machine’s calibrated capability (`tg_tps` from config.yaml, the
       AS-6 number `placement.py` decides with) is a different base and lives
       only in the tooltip, explicitly labelled as the machine’s — it must
       never stand in the cell as if it described this model (#124). */
    const measured = !m.builtin && isNum(x.tg_tps);
    const cap = capability.get(x.host);
    const tip = [
      tipText('tps_m'),
      m.builtin ? t('lock.builtin_tip', {model: m.id})
                : measured ? t('models.tps_measured', {v: nf(x.tg_tps, 1)})
                           : t('models.tps_never'),
      isNum(cap) ? t('tip.tps_cap', {v: nf(cap, 1)}) + '  ' + t('common.source') +
                   ': ' + SRC.tps_cap
                 : t('models.tps_cap_none') + '  ' + t('common.source') + ': ' + SRC.tps_cap,
    ].join('\n');
    /* `data-label` on every value row (#135): below 700 px the row stands as a
       block, the header drops away — every value then names itself. The
       words are the header’s (the same catalog ids, no new word);
       "tok/s" stands there as a literal, because it is translated in no language.
       The model cell carries no label: it **is** the block header. */
    out += '<td class="num dtps" data-label="tok/s"><span class="tip" data-tip="' + esc(tip) + '">' +
           (measured ? nf(x.tg_tps, 1) : '—') + '</span></td>';
    /* Price and warm latency of the pair (#288), two lines in one cell: the
       units are two, the statement is one line per unit. The cell is
       `nowrap` like every number column — what does not fit is measured and
       the column widened, not the word shortened. */
    const pp = ppPair(keys, m.id, x.host);
    const warmPair = warm && warm[m.id] ? warm[m.id][x.host] : null;
    const ppText = pp.state === 'calibrated'
      ? t('models.pp_calibrated', {v: nf(pp.rate, 0)})
      : pp.state === 'measured'
        ? t('models.pp_measured', {v: nf(pp.rate, 0)})
        : pp.state === 'operator'
          ? t('models.pp_operator', {v: nf(pp.rate, 0)})
          : '—';
    out += '<td class="num dpp" data-label="' + esc(t('models.th_pp')) + '">' +
           '<span class="tip pp-line" data-tip="' + esc(ppTip(keys, m.id, x.host, pp)) + '">' +
             esc(ppText) + '</span>' +
           '<span class="tip pp-line" data-tip="' + esc(ttftTip(warmPair)) + '">' +
             esc(warmPair ? t('models.ttft_warm', {v: nf(warmPair.ttft_s, 2)})
                          : t('models.ttft_none')) + '</span></td>';
    /* The divider between estimated and measured size stood in the darkest
       line tone and was barely visible on the body; it now carries the colour
       of the numbers beside it (#19). Body only — the header writes it
       as text. */
    /* The cell keeps the two numbers it had (estimated / measured) and adds
       the planned resident size only when the node publishes one that differs
       from the full checkpoint estimate (#320). `size_uncertain` is a `?`
       marker: the estimate is the full checkpoint because oMLX publishes no
       offloaded byte figure, and the forecast uses that full estimate. */
    const residentDiffers = isNum(x.resident_size) &&
      (!isNum(x.estimated_size) || x.resident_size !== x.estimated_size);
    const residentText = residentDiffers
      ? (x.size_source === 'offload'
          ? t('models.size_resident_offload', {v: gb(x.resident_size)})
          : t('models.size_resident_runtime', {v: gb(x.resident_size)}))
      : '';
    out += '<td class="num" data-label="' + esc(t('models.th_size')) + '">' +
           T('size_est', gb(x.estimated_size)) +
           (x.size_uncertain === true ? ' ' + T('size_uncertain', '?') : '') +
           '<span style="color:var(--fg)"> / </span>' +
           (x.actual_size === null || x.actual_size === undefined ? '—' : T('size_act', gb(x.actual_size))) +
           (residentDiffers ? '<br>' + T('size_resident',
             '<span style="white-space:normal">' + esc(residentText) + '</span>') : '') + '</td>';
    out += '<td class="num" data-label="' + esc(t('models.th_ctx')) + '">' +
           (x.context_len === null || x.context_len === undefined ? '—' : T('ctx', nf(x.context_len))) + '</td>';
    return out + '</tr>';
  }).join('');
}

/* Tabler `route-off` (outline, 24 grid, stroke width 2 like the original) —
   as a glyph, not as an image: `currentColor` takes the colour from the CSS, and
   the file needs no second request. */
const ROUTE_OFF =
  '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"' +
  ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round"' +
  ' aria-hidden="true" focusable="false">' +
  '<path d="M4 19a2 2 0 1 0 4 0a2 2 0 1 0 -4 0"/>' +
  '<path d="M16 5a2 2 0 1 0 4 0a2 2 0 1 0 -4 0"/>' +
  '<path d="M12 19h4.5c.71 0 1.372 -.212 1.924 -.576m1.545 -2.459a3.5 3.5 0 0 0 -3.469 -3.965h-.499m-4 0h-3.501a3.5 3.5 0 0 1 -2.477 -5.972m2.477 -1.028h3.5"/>' +
  '<path d="M3 3l18 18"/></svg>';

/* Tabler `load-balancer` (outline, 24 grid, stroke width 2, paths unchanged
   from the original, MIT) — the glyph for "two nodes hold the weights"
   (issue #254). It shows one point from which three paths leave: traffic that starts
   at one place and arrives at two. That is the statement of the level
   `resilient`/`redundant`; `route` (one path between two points) says only that
   a connection exists, not that a second copy exists.
   `docs/routing-state.md` names this glyph since #244 — the code drew
   the other one until #254. */
const LOAD_BALANCER =
  '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"' +
  ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round"' +
  ' aria-hidden="true" focusable="false">' +
  '<path d="M9 13a3 3 0 1 0 6 0a3 3 0 1 0 -6 0"/>' +
  '<path d="M11 20a1 1 0 1 0 2 0a1 1 0 1 0 -2 0"/>' +
  '<path d="M12 16v3"/>' +
  '<path d="M12 10v-7"/>' +
  '<path d="M9 6l3 -3l3 3"/>' +
  '<path d="M14.894 12.227l6.11 -2.224"/>' +
  '<path d="M17.159 8.21l3.845 1.793l-1.793 3.845"/>' +
  '<path d="M9.101 12.214l-6.075 -2.211"/>' +
  '<path d="M6.871 8.21l-3.845 1.793l1.793 3.845"/></svg>';

/* `route-off` **dashed** — the level `cold` (issue #253). It and `blocked`
   share the glyph, because both have no copy; they differ
   in whether a path there is open. A dash pattern is the difference that
   survives in grayscale and with red-green deficiency (the legend demands form
   before colour), and it is the same path — no second glyph invented. */
const ROUTE_OFF_DASHED =
  '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"' +
  ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="4 3"' +
  ' aria-hidden="true" focusable="false">' +
  '<path d="M4 19a2 2 0 1 0 4 0a2 2 0 1 0 -4 0"/>' +
  '<path d="M16 5a2 2 0 1 0 4 0a2 2 0 1 0 -4 0"/>' +
  '<path d="M12 19h4.5c.71 0 1.372 -.212 1.924 -.576m1.545 -2.459a3.5 3.5 0 0 0 -3.469 -3.965h-.499m-4 0h-3.501a3.5 3.5 0 0 1 -2.477 -5.972m2.477 -1.028h3.5"/>' +
  '<path d="M3 3l18 18"/></svg>';

/* The model’s level (issue #243, `docs/routing-state.md`): `models[].level`
   from `/healthz`, `models[].resident` and `models[].eligible` beside it. The page
   does **not** recompute the level — it reads it. A predicate in the browser would be
   the second arithmetic next to the dispatcher’s, and exactly that drifts away
   (#116, #242); six labels that follow on the server from two measured numbers
   cannot do that.

   The glyph carries the number of copies, not the level: `route` with both
   endpoints for two and more (then load can be distributed), the one node
   of the same glyph for exactly one, `route-off` for none. Three pictures for
   seven levels — the cell is 100 px wide, and #139 has already shrunk a
   box to one glyph there. What the level means, the tooltip says;
   protection is still carried by the lock beside it. */
const LEVELS = {
  resilient: 'level.resilient', redundant: 'level.redundant',
  pinned: 'level.pinned', single: 'level.single',
  cold: 'level.cold', blocked: 'level.blocked',
};

/* The sentence for each level. As a table and not as `'tip.level_' + lv`: the
   ids are then literals the catalog test sees, and a missing sentence
   stands out while reading, not only in the browser. */
const LEVEL_TIPS = {
  resilient: 'tip.level_resilient', redundant: 'tip.level_redundant',
  pinned: 'tip.level_pinned', single: 'tip.level_single',
  cold: 'tip.level_cold', blocked: 'tip.level_blocked',
};

/* The order of the ladder: what stands on top is what the operator wants to see first.
   `blocked` stands behind `cold` — both have no copy, but `cold` can
   load one and `blocked` cannot; without a level (`m = 0`, the model is offered
   nowhere) it stands last. */
const LEVEL_RANK = {resilient: 0, redundant: 1, pinned: 2, single: 3, cold: 4, blocked: 5};

/* `level` is the contract; a payload from before #243 does not have it, and then
   there is no level — none guessed. */
const levelOf = m => (m && Object.prototype.hasOwnProperty.call(LEVELS, m.level)
                      ? String(m.level) : null);
const levelRank = m => { const lv = levelOf(m); return lv === null ? 9 : LEVEL_RANK[lv]; };

/* `route` (Tabler, outline) — the path from the requester to the node that
   serves it. Exactly one copy means: there is one path, and only one (#243, #254,
   operator decision 12.12.). Between #243 and 12.12. a
   single dot stood here ("one copy is a node, not a path") — that was wrongly
   thought: `route-off` in amber and red says "there is currently no path from the
   requester to a node that can serve it", so the path from the
   requester to the model is meant and not machine→machine. Thus the
   dot was a second family for a state the route already expresses —
   and `route-off` negated a glyph that no longer existed. The number of
   copies is carried by the tooltip (`resident n/m`) and the shape: hub versus path. */
const ROUTE =
  '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"' +
  ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round"' +
  ' aria-hidden="true" focusable="false">' +
  '<path d="M3 19a2 2 0 1 0 4 0a2 2 0 0 0 -4 0"/>' +
  '<path d="M19 7a2 2 0 1 0 0 -4a2 2 0 0 0 0 4"/>' +
  '<path d="M11 19h5.5a3.5 3.5 0 0 0 0 -7h-8a3.5 3.5 0 0 1 0 -7h4.5"/></svg>';

/* How many nodes hold the weights — the number the glyph paints. It
   comes from `models[].resident`; if it is missing in an older payload, the
   level says the same (it is derived from exactly this number), and only then is
   it read here. */
const levelCopies = m => {
  if (isNum(m.resident)) return m.resident;
  const rank = levelRank(m);
  return rank <= 1 ? 2 : (rank <= 3 ? 1 : 0);
};

/* State, number and source in one sentence — the same rule as for every number. */
const levelTip = m => {
  const lv = levelOf(m);
  if (lv === null) return '';
  const parts = [t(LEVEL_TIPS[lv])];
  if (isNum(m.resident) && isNum(m.eligible))
    parts.push(t('level.count', {resident: nf(m.resident), eligible: nf(m.eligible)}));
  parts.push(t('common.source') + ': ' + SRC['level_' + lv]);
  return parts.join('\n');
};

const levelIcon = m => {
  const lv = levelOf(m);
  if (lv === null) return '';
  const n = levelCopies(m);
  /* No copy means two things (#253): `cold` has an open path (dashed),
     `blocked` none (crossed out). Without the difference the two
     levels would be the same pixels — and the level would be invisible on the page. */
  const svg = n >= 2 ? LOAD_BALANCER
    : (n === 1 ? ROUTE : (lv === 'cold' ? ROUTE_OFF_DASHED : ROUTE_OFF));
  const text = t(LEVELS[lv]) + ' · ' + levelTip(m);
  return '<span class="lvl tip" data-level="' + esc(lv) + '" role="img" aria-label="' + esc(text) +
         '" data-tip="' + esc(text) + '">' + svg + '</span>';
};

/* The sentence of the node cell (issue #243): what **this** node does with this model.
   The order is that of the gates from `docs/routing-state.md` — the first
   that applies wins:

     loading right now → serving (inflight/phase) → holds it (routable) →
     not permitted (permitted false) → available false (the node does not list it)
     → loadable false (does not fit without eviction) → loadable null
     (no forecast) → cold.

   The last two are two sentences, not one: "does not fit" is a
   refusal, "no forecast" an open question, and out of an open question the page
   must not make a no (#251). `permitted` and `available` are likewise
   two doors: one is RIPPLE’s decision, the other the node’s list — until
   #116 both read "the node does not offer it".

   The refusal itself has **one** sentence per state since #257 instead of two doors
   (#256): `unlisted` is the missing permission, `disabled` and `hidden` are
   decisions of the operator about a permitted model. Which of the three
   applies, `policy` says — without the field (payload from before #257), the
   common sentence from #243 stays, instead of guessing a state. */
const HOST_WHERE = {
  'models.host_loading': 'loading',
  'models.host_serving': 'inflight, phase',
  'models.host_resident': 'routable, loaded',
  'models.host_unlisted': 'policy, policy_source',
  'models.host_disabled': 'policy, policy_source',
  'models.host_hidden': 'policy, policy_source',
  'models.host_not_permitted': 'permitted, policy',
  'models.nr_unlisted': 'available',
  'models.host_not_loadable': 'loadable',
  'models.host_no_forecast': 'loadable',
  'models.nr_resident': 'loaded, routable',
};

/* The state `/healthz` reports, and the sentence that explains it (#257). */
const HOST_REFUSAL = {'unlisted': 'models.host_unlisted',
                      'disabled': 'models.host_disabled',
                      'hidden': 'models.host_hidden'};

/* Does this node hold the weights? `hosts[].routable` is the server’s
   answer; a payload from before #243 does not carry it, there `loaded`
   with `dispatch` decides as before. */
const hostHolds = x => (x.routable !== undefined
  ? x.routable === true
  : (!!x.loaded && x.dispatch !== false));

/* May RIPPLE carry the model here? Since #257 that is one question, not an AND:
   `permitted` is `policy === 'in_service'`, and the server sends both.
   Without `permitted`, the state decides; without that too (payload from before
   #257), the old fields say the same: the allow-list and the policy level.
   `dispatch` does not belong in this fallback — it also contains the node’s
   list, and that is another door. */
const hostPermitted = x => (x.permitted !== undefined
  ? x.permitted === true
  : (x.policy === 'in_service' ? true
     : (x.policy ? false : x.allowed !== false)));

const hostSentence = x => {
  if (!x) return 'models.nr_resident';
  if (x.loading) return 'models.host_loading';
  if ((isNum(x.inflight) && x.inflight > 0) || x.phase) return 'models.host_serving';
  if (hostHolds(x)) return 'models.host_resident';
  if (!hostPermitted(x)) {
    /* One sentence per state (#257): the operator reads which of the four applies,
       and what he has to change. A payload without `policy` carries no state —
       there the common sentence stays, instead of inventing one. */
    return HOST_REFUSAL[x.policy] || 'models.host_not_permitted';
  }
  if (x.available === false) return 'models.nr_unlisted';
  if (x.loadable === false) return 'models.host_not_loadable';
  if (x.loadable === null) return 'models.host_no_forecast';
  return 'models.nr_resident';
};

/* Every tooltip of the page names its source — this one too, or the sentence
   is a claim without address (`test_every_tooltip_names_its_source`). */
const hostTip = (x, m) => {
  /* An oMLX builtin is no model with a level (#118, #346): it stands in
     no list, every level would be without effect, and the operator cannot set it in the
     GUI. The sentence therefore names the origin, not a state
     nobody has set — and it is the same on every node. */
  if (m && m.builtin) {
    return t('models.host_builtin') + '  ' + t('common.source') + ': /healthz → models[].builtin';
  }
  const id = hostSentence(x);
  return t(id) + '  ' + t('common.source') + ': /healthz → models[].hosts[].' + HOST_WHERE[id];
};

function renderModels(h) {
  const keyed = !!adminKey();
  const order = new Map((h.hosts || []).map((x, i) => [x.name, i]));
  const models = (h.models || []).slice().sort((a, b) => {
    /* The ladder first (#243, `docs/routing-state.md`): `resilient` on top is
       the purpose of the order — it is what the operator wants to see
       first. Then `loaded`, then the id; a payload without a level falls back to the
       old order, because then all carry the same rank. */
    const ra = levelRank(a), rb = levelRank(b);
    if (ra !== rb) return ra - rb;
    const la = a.hosts.some(x => x.loaded) ? 0 : 1;
    const lb = b.hosts.some(x => x.loaded) ? 0 : 1;
    return la !== lb ? la - lb : String(a.id).localeCompare(String(b.id));
  });
  const loaded = models.filter(m => m.hosts.some(x => x.loaded));
  const dim = models.filter(m => !m.hosts.some(x => x.loaded));

  /* Member addresses point at the cluster's own row (issue #194): the models
     table keeps one row per logical node, so an address that is a member of a
     cluster host is folded into that host's name before the rows are built. */
  const alias = new Map();
  for (const x of (h.hosts || [])) {
    if (!x.cluster) continue;
    for (const mb of (x.members || [])) {
      if (mb && mb.address) alias.set(mb.address, x.name);
    }
  }

  /* The two blocks the prefill cell reads from (#288): the effective
     rate with its origin, and the warm latency per pair. Both are optional —
     a server from before this step does not carry them, and then the cell says
     `—` with the reason, instead of guessing. */
  const keys = (h.threads && h.threads.load_keys) || null;
  const warm = (h.threads && h.threads.warm_pp) || null;

  let rows = loaded.map(m => modelRows(m, order, keyed, alias, keys, warm)).join('');
  if (dim.length) {
    const label = dim.length === 1 ? t('models.count_one', {n: nf(dim.length)})
                                   : t('models.count_many', {n: nf(dim.length)});
    rows += '<tr class="divider-row toggle" data-toggle="dim" ' +
            'title="' + esc(t('models.dim_tip')) + '">' +
            '<td colspan="9"><span class="tw" aria-hidden="true">' +
            (showDim ? '▾' : '▸') + '</span> ' +
            esc(t('models.dim')) + ' · ' + T('not_loaded', esc(label)) + '</td></tr>';
    if (showDim) rows += dim.map(m => modelRows(m, order, keyed, alias, keys, warm)).join('');
  }

  /* Without a key every field is off; the sentence above says why, instead of
     a dozen dead select fields leaving the question open. */
  const why = keyed ? ''
    : '<div class="pol-why">' + esc(keyHelp()) + '</div>';

  /* Nine columns in a fixed grid. The node column carries, since #11,
     also the policy select field — and since #257 its four states, of
     which "not permitted" is the longest word in every language. Measured
     on 12.12.2026 in the browser across all sixteen catalogs (select with `width:
     auto`, same font): Hungarian "nincs engedélyezve" 138 px, Greek
     "απενεργοποιημένο" 133, German "nicht zugelassen" 122, Polish 118,
     Chinese 62. Plus 16 px cell padding and 2 px border — hence 156 px.
     Before, 108 stood here, the field had 90 and clipped in all languages
     except English and Chinese; on the phone it did not show, because the
     table there becomes cards below 700 px and the field gets the row.

     The space comes from the "loaded" column: its header needs in the longest catalog
     56 px (Greek "φορτωμένο"), its cell at most 28 (a number or a
     dot), so 80 instead of 108 suffice. The rest (20 px) comes from the
     model column, which is `auto` and shares the rest anyway.

     The ninth column (prefill price and warm latency, #288) is 186 px wide,
     because it carries two one-line sentences — `PP 4.543 tok/s · kalibriert` and
     `TTFT warm 0,80 s` — and no number column may wrap. Measured in the
     browser at 1440 px: German needs 156 px, English 161 (the longer
     form of "calibrated"), the cell gives 186 - 16 = 170. Before, 172 stood here,
     and the English line overflowed by 5 px (`scrollWidth 161` against
     `clientWidth 156`). */
  return `
    ${why}
    <table>
      <colgroup>
        <col style="width:auto"><col style="width:156px"><col style="width:80px">
        <col style="width:96px"><col style="width:100px"><col style="width:104px">
        <col style="width:186px"><col style="width:122px"><col style="width:102px">
      </colgroup>
      <thead>
        <tr>
          <th><span class="th-main">${esc(t('models.th_model'))}</span><span class="th-sub">${esc(t('models.th_model_sub'))}</span></th>
          <th><span class="th-main">${esc(t('models.th_node'))}</span><span class="th-sub">${esc(t('models.th_node_sub'))}</span></th>
          <th class="num now l"><span class="th-main">${T('loaded', esc(t('models.th_loaded')))}</span><span class="th-sub">${esc(t('models.th_loaded_sub'))}</span></th>
          <th class="num now"><span class="th-main">${T('running', esc(t('models.th_req')))}</span><span class="th-sub">${esc(t('models.th_req_sub'))}</span></th>
          <th class="num now r"><span class="th-main">${T('threads_m', esc(t('models.th_threads')))}</span><span class="th-sub">${esc(t('models.th_threads_sub'))}</span></th>
          <th class="num"><span class="th-main unit">${T('tps_m', 'tok/s')}</span><span class="th-sub">${esc(t('models.th_tps_sub'))}</span></th>
          <th class="num"><span class="th-main">${esc(t('models.th_pp'))}</span><span class="th-sub">${esc(t('models.th_pp_sub'))}</span></th>
          <th class="num"><span class="th-main">${esc(t('models.th_size'))}</span><span class="th-sub">${esc(t('models.th_size_sub'))}</span></th>
          <th class="num"><span class="th-main">${T('ctx', esc(t('models.th_ctx')))}</span><span class="th-sub">${esc(t('models.th_ctx_sub'))}</span></th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>`;
}

/* ── Rules without a table row (issue #16) ───────────────────────────────── */
/* The table above is built from /healthz and therefore knows only models that
   a node **currently** offers. The model file can, however, hold a rule for a
   model the node no longer serves — after a changed seed, an oMLX update
   or a deleted model file. This rule
   would have no row, would thus be invisible and only reversible through the admin routes.
   Therefore the operations block reads `GET /admin/nodes/{n}/models`
   and shows every rule with `offered: false`.

   Only what is visible is read: with an admin key, when opening
   `Betrieb` and once in the first tick after a change — not in every
   2 s tick and without a key not at all. An admin request every two
   seconds would be load without insight; without a key it would be a 401 in the log. */
const MODEL_FILE = '~/.ripple/models.yaml';

let policyOrphans = null;   // null = not read yet, [] = no rule without a row
let policyError = '';       // a node view was not readable
let policyMsg = null;       // the last feedback of a change
let policyStale = false;    // a change: the next tick reads once more
let policyBusy = false;

const adminPolicyPath = node =>
  '/admin/nodes/' + encodeURIComponent(node) + '/models';

/* One row per rule: model, node, when set, and the same control
   as in the table — `in Betrieb` takes the rule back. An own field
   would be a second control of the same state. */
function policyOrphanRow(r) {
  const when = r.since ? String(r.since).replace('T', ' ').slice(0, 16) : '—';
  const why = t('policy.orphan_why', {file: MODEL_FILE}) + '  ' + t('common.source') + ': ' +
    'GET /admin/nodes/{name}/models → offered: false';
  return '<tr data-key="' + esc(r.node + '|' + r.model) + '">' +
    '<td><code>' + esc(r.model) + '</code>' +
      '<span class="tip" data-tip="' + esc(why) + '">?</span></td>' +
    '<td>' + esc(r.node) + '</td>' +
    '<td class="num"><span class="tip" data-tip="' + esc(t('policy.orphan_since_tip') + '  ' + t('common.source') + ': GET /admin/nodes/{name}/models → since') + '">' +
      esc(when) + '</span></td>' +
    '<td>' + policyControl({id: r.model}, {host: r.node, policy: r.level}, true) + '</td>' +
    '</tr>';
}

function renderPolicyPanel() {
  const parts = [];
  if (policyMsg) parts.push('<div class="' + policyMsg.cls + '">' + esc(policyMsg.text) + '</div>');
  /* Without a key there is nothing to read — so no request and no
     list either, but the sentence that says why. */
  if (!adminKey()) {
    parts.push(esc(t('panel.policy.idle')));
    parts.push('<div class="calib-line">' + t('policy.no_key') + '</div>');
    return parts.join('');
  }
  if (policyError) parts.push('<div class="calib-line bad">' + esc(policyError) + '</div>');
  if (policyOrphans === null) {
    if (!policyError) parts.push('<div class="calib-line">' + t('policy.unread') + '</div>');
    return parts.join('');
  }
  if (!policyOrphans.length) {
    parts.push('<div class="calib-line">' + t('policy.none', {file: MODEL_FILE}) + '</div>');
    return parts.join('');
  }
  const n = policyOrphans.length;
  parts.push('<div class="calib-head"><strong>' + esc(t('policy.head')) + '</strong>' +
    T('policy_orphans', esc(n === 1 ? t('policy.count_one', {n: nf(n)}) : t('policy.count_many', {n: nf(n)}))) + '</div>');
  parts.push('<div class="calib-line">' + t('policy.intro') + '</div>');
  parts.push('<table><thead><tr><th>' + esc(t('policy.th_model')) + '</th><th>' + esc(t('policy.th_node')) +
    '</th><th class="num">' + esc(t('policy.th_since')) + '</th>' +
    '<th>' + esc(t('policy.th_state')) + '</th></tr></thead><tbody>' +
    policyOrphans.map(policyOrphanRow).join('') + '</tbody></table>');
  return parts.join('');
}

function paintPolicy() {
  apply('policyPanel', renderPolicyPanel());
}

/* One request per node, only the rules without a row remain. A node
   that does not answer costs its rows and is named — an empty list
   here would be a claim nobody checked. */
async function loadPolicyOrphans() {
  if (!adminKey() || policyBusy) return policyOrphans;
  /* If someone opens `Betrieb` before the first /healthz, no node is
     known yet: then the next tick reads, instead of the request failing. */
  if (!last) { policyStale = true; return policyOrphans; }
  const hosts = ((last.h && last.h.hosts) || []).map(x => x.name);
  if (!hosts.length) return policyOrphans;
  policyBusy = true;
  try {
    const views = await Promise.all(hosts.map(name =>
      adminApi('GET', adminPolicyPath(name))
        .then(view => ({name, view}), () => ({name, view: null}))));
    const rows = [];
    for (const {name, view} of views) {
      for (const r of ((view && view.models) || [])) {
        if (r.offered === false) {
          rows.push({node: name, model: r.id, level: r.level || '',
                     since: r.since, by: r.by, note: r.note || ''});
        }
      }
    }
    const failed = views.filter(v => v.view === null).map(v => v.name);
    policyError = failed.length
      ? t('policy.read_failed', {nodes: failed.join(', ')})
      : '';
    policyOrphans = rows;
  } finally {
    policyBusy = false;
  }
  paintPolicy();
  return policyOrphans;
}

/* Opening `Betrieb` is the moment the list becomes visible — then
   it is read, not before. */
(function watchOps() {
  const ops = $('ops');
  if (!ops || typeof ops.addEventListener !== 'function') return;
  ops.addEventListener('toggle', () => {
    if (!ops.open || !adminKey()) return;
    loadPolicyOrphans();
  });
})();

/* ── 2 Distribution ──────────────────────────────────────────────────────── */
/* One block **per model** (issue #73): the model name is the heading, the
   blocks stand side by side (`#dist` is the grid, see dashboard.css) and
   stacked below 900 px. Before, all models stood stacked in
   one block — the comparison this is about thus lay two
   screen halves apart, and the thread registry beside it made the
   row so tall that the load below left a gap. */
/* Two currencies, two columns (issue #91). The slot share is the
   routing quantity and stays — but it counts **threads**, not work: a model
   without a warm thread had no row here at all, although it was loaded on both nodes
   and served requests. Therefore the heading now reads
   `thread share` (not `share`), beside it the requests per (node, model) in the
   same window as the history, and a row without a slot says with
   `no warm thread` why its bar is missing. */
/* D5 (issue #193): the second currency for a model that **never** holds a slot.
   `embedding` and `reranker` occupy no thread, so "share of
   the occupied slots" is permanently 0/0 for them; instead the
   share of requests in the window is measured (`hosts[].requests_by_model`). The target
   stays the quotient of the weights, so the deviation answers the same question:
   "the weights say 60/40, the traffic runs 75/25".

   This one function is the seam for D5b (issue #202): the operator switches
   `dashboard.utility_share: work`, and the block then measures the **tokens** the
   nodes computed and reported themselves (`hosts[].work_by_model`)
   instead of the number of requests — fifty one-document reranks thus no longer weigh
   as much as five fifty-document reranks. The data situation never switches
   by itself: without the switch the block stays at `requests`, and without
   work data in the window it falls back there and says so (`distNote`). */
const distKey = (m, work, wantWork) =>
  isUtilityModel(m) ? (wantWork && work > 0 ? 'work' : 'requests') : 'slots';

/* The note under the block (D5b): the **number** decides `distKey`, here
   only what it means is named — the work currency itself or the
   fallback when the operator chose `work` and this model in the window
   has no work. For the slot currency it is not called: there the
   three sentences from #91/#107 stay, unchanged. */
function distNote(key, work, wantWork) {
  if (key === 'work') return {id: 'dist.note_work_key', vars: {n: nf(work)}};
  if (wantWork) return {id: 'dist.note_no_work', vars: {}};
  return {id: 'dist.note_requests_key', vars: {}};
}

/* The currency in which **target and deviation** of a model block stand.
   An embedding or rerank model is pure prefill work, a chat model
   decode work. `m.currency` comes from `/healthz → models[].currency`; the
   fallback to the model type keeps an older answer (and the mockup) readable —
   the same rule as `distKey` beside it.

   Since #287 only `tg` still carries a target: a prefill is placed against **no**
   share, so there is no prefill share against which one could measure
   (the prefill column was permanently empty on both nodes because
   `hosts[].target_share_pp` exists only when someone sets `hosts[].pp_tps`
   by hand). A prefill model therefore again stands on the
   weight quotient — not on an invented substitute quantity. The
   prefill rates per model and node stand in the model tab, where the rates are. */
const distCurrency = m => (m && (m.currency === 'pp' || m.currency === 'tg'))
  ? m.currency : (isUtilityModel(m) ? 'pp' : 'tg');

/* The target table of the **one** key this block still speaks:
   `threads.target_share_tg` (issue #287). If it is missing — a server from before #277
   or a model without decode key —, `threads.target_share` applies, thus
   exactly the weight quotient the block showed before. Without calibration
   the two tables are the same quotient anyway; the server computes the
   fallback, not the page, so cell and placement never have
   two opinions. */
const distTargets = (th, keyed) => keyed && th.target_share_tg
  && typeof th.target_share_tg === 'object'
  ? th.target_share_tg : (th.target_share || {});

/* What the target column *is*. `keyed` says whether the number comes from the decode key
   — then the column carries its name (`decode share`); otherwise the
   old caption (`node weight`) stays, because then it is the
   weight quotient. The number itself comes from the row
   (`models[].hosts[].target_share`), not from a second computation here. */
const distTargetLabel = keyed => keyed
  ? 'dist.th_target_tg' : 'dist.th_target_sub';

/* The path the target column comes from — for the deviation’s tooltip. */
const distTargetSource = keyed => keyed
  ? 'models[].hosts[].target_share (tg)' : 'threads.target_share';

/* The last-read `/config` view (#202). `render()` passes it to
   `renderDist`; the fallback here is for the direct call (the
   DOM stub renders the block on its own) — the rule itself stays in `distKey`. */
let distConfig = null;

/* The two rates of one (host, model) pair, from **one** bucket (#237): the
   newest bucket in which this model's entry on this host carries a `total`.
   Reading each column from its own last-numeric bucket recreates the defect
   the one-bucket rule was introduced for — `0.0` beside `23.9` out of a 20 s
   old bucket, on one row.

   `hostSeries()` is not the source here: it resolves the **card's** model (the
   one with the most samples), and a model block knows its own id. Three
   answers, and the row says which: no entry at all, an entry with samples but
   no rate anywhere in the window, or the two numbers. `per_thread === null`
   renders `—`, never `0`. */
function modelRates(host, model) {
  const list = host && Array.isArray(host.series) ? host.series : [];
  const entry = list.filter(e => e && e.model === model)[0] || null;
  if (!entry) return null;
  const total = Array.isArray(entry.total) ? entry.total : [];
  const per = Array.isArray(entry.per_thread) ? entry.per_thread : [];
  const mark = Array.isArray(entry.held) ? entry.held : [];
  let i = total.length - 1;
  while (i >= 0 && !isNum(total[i])) i--;
  if (i < 0) return {total: null, per_thread: null, held: false, bucket: -1};
  return {total: total[i], per_thread: isNum(per[i]) ? per[i] : null,
          held: mark[i] === true, bucket: i};
}

/* The two rates of the **fleet** on one node (issue #278). Until then they stood
   as a fixed dash with the sentence "the fleet has no rate" — right for
   the model’s currency (one row carries several models, so there is no
   rate *of the model*), wrong for the row: the ledger counts per **node**, and
   both numbers exist there.

   `tok/s` = `completion_tokens / sampled_seconds` — what the node delivered per
   wall-clock second, all models together.
   `÷ n`  = `completion_tokens / generation_seconds` — the rate of **one** stream,
   while it generates. The quotient of the two is the time-averaged number
   of generating streams, thus exactly the `n` that `÷ n` divides by in the model block;
   both blocks therefore speak one language.

   Without counted usage there is no rate: `—`, never `0`. If
   `requests_without_usage` covers all requests of the node, it counted nothing —
   then `0 / 7140 s` would be a measurement of zero instead of none. */
function fleetRates(load, name) {
  const rows = load && Array.isArray(load.hosts) ? load.hosts : [];
  const row = rows.filter(r => r && r.name === name)[0] || null;
  if (!row) return {tps: null, per: null, why: true};
  const ctk = row.completion_tokens;
  const reqs = row.requests;
  const noUse = row.requests_without_usage;
  const counted = isNum(ctk) && ctk > 0 &&
    !(isNum(reqs) && reqs > 0 && isNum(noUse) && noUse >= reqs);
  const tps = counted && isNum(row.sampled_seconds) && row.sampled_seconds > 0
    ? ctk / row.sampled_seconds : null;
  const per = counted && isNum(row.generation_seconds) && row.generation_seconds > 0
    ? ctk / row.generation_seconds : null;
  return {tps: tps, per: per, why: tps === null && per === null};
}

/* The generation floor of the period rate (#264, #343): two tokens in 0.02 s
   is noise, not a rate. One constant for 2.1 and §2 so the two columns that
   carry the same number cannot disagree about when it is a number. */
const RATE_FLOOR_S = 30;

/* The ledger row of one node for the selected period (#343). The `load` block
   is the same one 2.1 reads; §2 no longer needs a second source. */
function loadHostRow(load, name) {
  const rows = load && Array.isArray(load.hosts) ? load.hosts : [];
  return rows.filter(r => r && r.name === name)[0] || null;
}

/* One (host, model) counter set for the period (#343): `load.hosts[].models`. */
function periodModelRow(load, hostName, modelId) {
  const row = loadHostRow(load, hostName);
  const models = row && row.models && typeof row.models === 'object' ? row.models : null;
  const m = models ? models[modelId] : null;
  return m && typeof m === 'object' ? m : null;
}

/* Requests of one model in the period, summed over the nodes (#343). */
function periodModelRequests(load, modelId) {
  const rows = load && Array.isArray(load.hosts) ? load.hosts : [];
  return rows.reduce((acc, r) => {
    const m = r && r.models && typeof r.models === 'object' ? r.models[modelId] : null;
    return acc + (m ? Number(m.requests || 0) : 0);
  }, 0);
}

/* The period rate of one row (#343): completion tokens over generation seconds,
   the rate of one request — not the sum over threads. Under RATE_FLOOR_S the
   quotient is noise and reads `—`; a row whose requests all came without usage
   has nothing counted and reads `—` too, never `0`. */
function periodRateOf(row) {
  if (!row) return null;
  const reqs = Number(row.requests || 0);
  const ctk = row.completion_tokens;
  const gen = row.generation_seconds;
  const noUse = row.requests_without_usage;
  const counted = isNum(ctk) && ctk > 0 &&
    !(isNum(reqs) && reqs > 0 && isNum(noUse) && noUse >= reqs);
  if (!counted || !isNum(gen) || gen < RATE_FLOOR_S) return null;
  return ctk / gen;
}

/* The node's `now` rates from `series_node` at its own `bucket` (#343):
   `total[bucket]` and `total[bucket] / n[bucket]`. `n == 0` is a sampled idle
   bucket — the total is a measured `0.0`, the quotient is undefined and reads
   `—`, never `0.0` or `NaN`. A missing node or bucket is `—` in both. */
function nodeNowRates(host) {
  const node = host && host.series_node;
  if (!node || !isNum(node.bucket)) return {total: null, per: null};
  const i = node.bucket;
  const total = Array.isArray(node.total) ? node.total[i] : null;
  const n = Array.isArray(node.n) ? node.n[i] : null;
  if (!isNum(total)) return {total: null, per: null};
  return {total: total, per: isNum(n) && n > 0 ? total / n : null};
}

function renderDist(h, s, c) {
  const cfg = c || distConfig;
  const th = h.threads || {};
  const total = th.active || 0;
  const slotsTotal = (h.hosts || []).reduce((a, x) => a + (x.max_threads || 0), 0);
  const order = new Map((h.hosts || []).map((x, i) => [x.name, i]));
  /* The strip of a row is its node’s (#89) — the same mapping
     as on the card and in the thread row, from the same `node_id`. */
  const byName = hostsByName(h);
  const win = h.requests_window_seconds;
  /* #343: the period token arrives in the same `load` block 2.1 reads. Without
     it (a server before the change) §2 stays on the 900 s deques exactly as
     before: no period columns, no band, no period label. */
  const period = LOAD_PERIODS.filter(p => p.token === ((h.load || {}).period))[0] || null;
  const withPeriod = period !== null;
  const periodLabel = period ? t(period.id) : '';
  /* #343: a payload that names a period but carries no per-model counters yet
     (a server between the two changes, or a test fixture) keeps the request
     column on the 900 s deques; only a `models` object decides a zero. */
  const hasModels = withPeriod && (h.load.hosts || []).some(
    r => r && r.models && typeof r.models === 'object');
  /* Requests of this model on this node in the window (#91). The counter
     sits on the **node** (`hosts[].requests_by_model`, one model → number), not
     on the model row — that one knows only threads. The counter runs from startup;
     the window cuts it to the same period the history shows. */
  const nodeReq = new Map((h.hosts || []).map(x => [x.name, x.requests_by_model || {}]));
  const reqOf = (m, hostName) => Number((nodeReq.get(hostName) || {})[m.id] || 0);
  /* #343: the period counts live in `load.hosts[].models`; the deques stay for
     a payload without `load.period` (the fallback of the old server). */
  const periodReq = (m, hostName) => {
    const row = periodModelRow(h.load, hostName, m.id);
    if (row) return Number(row.requests || 0);
    return hasModels ? 0 : reqOf(m, hostName);
  };
  const periodReqsOf = m => hasModels ? periodModelRequests(h.load, m.id)
    : m.hosts.reduce((a, x) => a + reqOf(m, x.host), 0);
  const reqTip = (withPeriod
    ? t('dist.req_period_tip', {p: periodLabel})
    : t('dist.req_window_tip')) + '  ' + t('common.source') +
    (withPeriod ? ': /healthz → load.hosts[].models'
                : ': /healthz → hosts[].requests_by_model');
  /* Work per (node, model) in the **same** window (D5b, issue #202): the
     tokens the node computed itself and reported in `usage`. The
     fleet value `healthz.work_by_model` is the same sum; what is drawn is
     per row, so the sum of the rows is the block’s denominator. */
  const nodeWork = new Map((h.hosts || []).map(x => [x.name, x.work_by_model || {}]));
  const workOf = (m, hostName) => Number((nodeWork.get(hostName) || {})[m.id] || 0);
  /* The operator’s switch: `work` only when `/config` carries it. It
     comes with the tick the page fetches anyway — nothing is reloaded. */
  const wantWork = (((cfg || {}).dashboard || {}).utility_share === 'work');
  /* Listed is who holds a slot, **or** served traffic in the window, **or** is
     loaded and routable on at least one node (#107). The third case is the
     operator's: `Qwen3.5-9B-oQ4e-mtp` sits resident on both nodes (16.8 GB),
     holds no thread and is called about every 50 minutes — so it was visible
     for 15 minutes and gone for 35, and the operator never saw it in a day.
     The row is not wrong, it was intermittent; the weight is the fact that
     does not blink.

     `loaded` and `dispatch` are per (model, node), and both are required: a
     model that is resident but not routed to is not part of the distribution.
     `MarkItDown` is an oMLX-internal tool and arrives as `dispatch: false`,
     `policy: "unlisted"`, `actual_size: 0`, `tg_tps: null` on every node — it gets
     no row until a policy says otherwise. Models that are not loaded (20 of 23
     today) stay out as before. */
  const residentRoutable = m => (m.hosts || []).some(
    x => x.loaded === true && x.dispatch === true);
  const withWork = (h.models || []).filter(m =>
    residentRoutable(m) || (m.hosts || []).some(x => (x.threads || 0) > 0) ||
    (withPeriod ? periodReqsOf(m) > 0
                : (m.hosts || []).some(x => reqOf(m, x.host) > 0)));

  if (!withWork.length) {
    /* A block without neighbours takes the whole row: half a column with
       one sentence in it would look like a missing block. */
    return '<div class="dist-block dist-note dist-solo">' + esc(t('dist.empty')) + '</div>';
  }

  /* The fleet as its **own block** above the models (#238, rebuilt on
     08.12.2026). Before, a sentence with two percentage pairs in fixed
     order stood here — `Ist 66,7 % / 33,3 %` — without a single node name. With
     two nodes you guess the mapping, with five not; and the bracket
     "3 of 40 slots" before it made the target look like a slot calculation, although
     it is `host.weight / total_weight` and has nothing to do with the slots.
     Now it carries the same grid as every model block: one row per node,
     every number under its label, in the same font size — the number that
     steers placement is no footnote. */
  /* The currency in the header of the column "Ist" (issue #258). It was called
     "Ist" and nothing on the row said of what — beside it stood "Anfragen", and the
     operator computed 116 to 6 requests and expected 95 %, while the block
     showed the thread slots (3 : 3 = 50 %). Both were right, only not
     the same. The number stays as it is; its denominator now stands in the header. */
  const actualHead = key => t('dist.th_actual') + ' (' +
    t(key === 'requests' ? 'dist.th_req'
      : key === 'work' ? 'dist.unit_work' : 'dist.unit_slots') + ')';

  const fleetBlock = (() => {
    const hosts = h.hosts || [];
    const act = th.actual_share || {};
    const tgt = th.target_share || {};
    const fleetTip = t('dist.fleet_tip') + '  ' + t('common.source') +
      ': /healthz → threads.actual_share, threads.target_share';
    /* #343: two sources, two tips. The `now` columns are the node's own
       `series_node` bucket (all models together); the period `⌀ tok/s` is the
       ledger's completion_tokens / generation_seconds for the selected period —
       the rate of one request, the counterpart of `je Anfrage` in the model
       blocks. In the fallback (no period) the two cells keep the ledger rates
       of #278 and their tip (`fleetRates`). */
    const rateTip = t('dist.th_rate_sub') + '  ' + t('common.source') +
      ': /healthz → hosts[].series_node.total[bucket]';
    const perNowTip = t('fleet.series_per_thread') + ' = ' + t('fleet.series_total') +
      ' ÷ n  ' + t('common.source') +
      ': /healthz → hosts[].series_node.total[bucket], n[bucket]';
    const periodRateTip = tipText('dist_rate_period');
    const fleetReqTip = t('dist.requests_tip') + '  ' + t('common.source') +
      (withPeriod ? ': /healthz → load.hosts[].requests' : ': /stats → by_host[].requests');
    const rows = hosts.map(x => {
      const a = act[x.name], tShare = tgt[x.name] ?? 0;
      const hasA = isNum(a);
      const led = loadHostRow(h.load, x.name);
      const reqs = withPeriod ? Number((led && led.requests) || 0)
        : (h.models || []).reduce((acc, m) => acc + reqOf(m, x.name), 0);
      const now = nodeNowRates(byName.get(x.name));
      const nowTxt = isNum(now.total) ? nf(now.total, 1) : '—';
      const nowPerTxt = isNum(now.per) ? nf(now.per, 1) : '—';
      const pRate = periodRateOf(led);
      const pRateTxt = isNum(pRate) ? nf(pRate, 1) : '—';
      const pWhy = (led && isNum(led.requests) && led.requests > 0 &&
          isNum(led.requests_without_usage) &&
          led.requests_without_usage >= led.requests) ? t('dist.fleet_no_rate') : '';
      const periodRateTip = tipText('dist_rate_period');
      const periodRateSrc = [pWhy, periodRateTip + '  ' + t('common.source') +
        ': /healthz → load.hosts[].completion_tokens / generation_seconds']
        .filter(Boolean).join('\n');
      const legacy = withPeriod ? null : fleetRates(h.load, x.name);
      const legTps = legacy && isNum(legacy.tps) ? nf(legacy.tps, 1) : '—';
      const legPer = legacy && isNum(legacy.per) ? nf(legacy.per, 1) : '—';
      const rateWhy = legacy && legacy.why ? t('dist.fleet_no_rate') : '';
      const nowCellTip = [rateWhy, rateTip].filter(Boolean).join('\n');
      const perCellTip = [rateWhy, perNowTip].filter(Boolean).join('\n');
      /* Below 820 px the two columns are hidden (#237) — the numbers
         get the same own row there as in the model blocks, instead of
         disappearing behind a tip you cannot hit. */
      const rateLine = withPeriod
        ? (t('fleet.series_total') + ' ' + nowTxt + ' tok/s · ' +
           t('load.th_rate') + ' ' + pRateTxt)
        : (rateWhy || (t('fleet.series_total') + ' ' + legTps +
           ' tok/s · ' + t('fleet.series_per_thread') + ' ' + legPer));
      const track = hasA
        ? `<span class="dtrack">${hostStripe(x)}<i class="a" style="width:${(a * 100).toFixed(1)}%"></i><i class="tk" style="left:${(tShare * 100).toFixed(1)}%"></i></span>`
        : '<span class="dist-why">' + esc(t('dist.no_warm_thread')) + '</span>';
      const d = a - tShare;      // fraction like in the model rows, `signed` computes in percent
      const nowCls = withPeriod ? ' now l' : '';
      const perCls = withPeriod ? ' now r' : '';
      const tpsCell = withPeriod ? nowTxt : legTps;
      const perCell = withPeriod ? nowPerTxt : legPer;
      return `
        <div class="dist-row tip" data-tip="${esc(fleetTip)}">
          <span class="dist-host" title="${esc(x.name)}">${esc(x.name)}</span>
          ${track}
          <span class="dval num tip drate ctx${nowCls}" data-tip="${esc(nowCellTip)}">${tpsCell}</span>
          <span class="dval num tip drate ctx${perCls}" data-tip="${esc(perCellTip)}">${perCell}</span>
          ${withPeriod ? `<span class="dval num tip dper ctx" data-tip="${esc(periodRateSrc)}">${pRateTxt}</span>` : ''}
          <span class="dval num tip dreq ctx" data-tip="${esc(fleetReqTip)}">${nf(reqs)}</span>
          <span class="dc-group">
            <span class="dval bal now l">${T('share_t', pct(tShare), true)}</span>
            <span class="dval bal now">${hasA ? pct(a) : '—'}</span>
            <span class="dval bal now r">${hasA ? `<span class="delta ${Math.abs(d) > 0.1 ? 'off' : 'on'}">${signed(d)}</span>` : '—'}</span>
          </span>
          <span class="drate-line">${esc(rateLine)}</span>
        </div>`;
    }).join('');
    const fleetCls = 'dist-block dist-fleet';
    const periodAttr = withPeriod ? ' data-period="' + esc(period.token) + '"' : '';
    return `
      <div class="${fleetCls}" data-key="__fleet"${periodAttr}>
        <div class="dist-head">
          <span class="dist-name tip" data-tip="${esc(fleetTip)}">${esc(t('sec.fleet'))}</span>
          <span class="dist-count">${T('slots_total', esc(t('dist.slots', {a: nf(total), b: nf(slotsTotal)})))}</span>
        </div>
        <div class="dist-cols" aria-hidden="true">
          <span class="dc"><b>${esc(t('dist.th_node'))}</b><span class="key">${esc(t('dist.th_node_sub'))}</span></span>
          <span class="dc"><b>${esc(t('dist.th_share'))}</b><span class="key">${esc(t('dist.th_share_sub'))}</span></span>
          <span class="dc num tip drate ctx${withPeriod ? ' now l' : ''}" data-tip="${esc(rateTip)}"><b class="unit">${esc(t('dist.th_rate'))}</b><span class="key">${esc(t('dist.th_rate_now'))}</span></span>
          <span class="dc num tip drate ctx${withPeriod ? ' now r' : ''}" data-tip="${esc(perNowTip)}"><b>${esc(t('fleet.series_per_thread'))}</b><span class="key">÷ n</span></span>
          ${withPeriod ? `<span class="dc num tip dper ctx" data-tip="${esc(periodRateTip)}"><b class="unit">${esc(t('load.th_rate'))}</b><span class="key">÷ n · ${esc(periodLabel)}</span></span>` : ''}
          <span class="dc num tip dreq ctx" data-tip="${esc(fleetReqTip)}"><b>${esc(t('dist.th_req'))}</b><span class="key">${esc(withPeriod ? periodLabel : t('dist.th_req_sub', {n: nf(win)}))}</span></span>
          <span class="dc-group">
            <span class="dc num bal now l"><b>${esc(t('dist.th_target'))}</b><span class="key">${esc(t('dist.th_target_sub'))}</span></span>
            <span class="dc num bal now"><b>${esc(actualHead('slots'))}</b><span class="key">%</span></span>
            <span class="dc num bal now r"><b>${esc(t('dist.th_delta'))}</b><span class="key">${esc(t('dist.th_delta_sub'))}</span></span>
          </span>
        </div>
        ${rows}
      </div>`;
  })();

  const modelBlocks = withWork.map(m => {
    const threadsHere = m.hosts.reduce((a, x) => a + (x.threads || 0), 0);
    /* Which currency this block speaks (D5/D5b) and, for `requests`, the
       denominator: all requests of this model in the window across the nodes; for
       `work` the tokens of the same window. #343: with a period the denominator comes
       from `load.hosts[].models`, without it as before from the 900 s series. */
    const reqTotal = withPeriod ? periodReqsOf(m)
      : m.hosts.reduce((a, x) => a + reqOf(m, x.host), 0);
    const workTotal = m.hosts.reduce((a, x) => a + workOf(m, x.host), 0);
    const key = distKey(m, workTotal, wantWork);
    /* Target and deviation in the currency of **this model** (#277, since #287 only
       decode). A chat model is placed by the decode share, so
       its block measures against that share; an embedding model runs in pure
       prefill, and for that there is **no** share against which one would place —
       it therefore stands on the weight quotient (`node weight`). `keyed`
       means: this model has a decode key **and** at least one
       node row carries its measured target share. */
    const keyed = distCurrency(m) === 'tg'
      && (m.hosts || []).some(x => isNum(x.target_share));
    const tgtTable = distTargets(th, keyed);
    const targetLabel = t(distTargetLabel(keyed));
    const targetSource = distTargetSource(keyed);
    /* Without an occupied slot there is no actual share: 0 / 0 is no measurement,
       but a division by zero. Then the sentence that says so stands here,
       instead of "Ist 100,0 %" and
       "Ist 0,0 %". The rows stay anyway — a number of requests without a slot is the reason the block exists. */
    /* One row per (model, node) — but a node that would neither dispatch this
       model nor served it has nothing to distribute there, and a row of zeros
       under "target share" would claim it does. So the row set is the nodes
       that can serve it (`dispatch`) or did (a thread, a request in the
       window); the second kind is why Qwen3.5-9B keeps its M3 row in #91 even
       with `dispatch: false`. A model included by `residentRoutable` always
       has at least one such node, so `rows` is never empty. */
    const rows = m.hosts.filter(x => x.dispatch !== false ||
        (x.threads || 0) > 0 ||
        (withPeriod ? periodReq(m, x.host) > 0 : reqOf(m, x.host) > 0))
      .sort((a, b) => (order.get(a.host) ?? 9) - (order.get(b.host) ?? 9)).map(x => {
      /* The target of this row (#287): the measured target share **only** for a
         decode model. A prefill model carries in `x.target_share` its
         prefill share — exactly the number that has disappeared here —, so
         it is not read for this model; it stands on the
         weight quotient as before #277. */
      const tShare = keyed && isNum(x.target_share) ? x.target_share
        : tgtTable[x.host] ?? (th.target_share || {})[x.host] ?? 0;
      /* The actual share of this **model** (#238). The slot belongs to the node,
         but the block’s question is how this model is distributed — before,
         the whole fleet’s share stood here, and a model with 2:0 read
         50:50 as soon as the fleet happened to stand 20:20. `model_share` computes with
         the same decay as the placement; `actual_share` stays the fallback
         for an older payload. */
      const perModel = (th.model_share || {})[m.id] || {};
      const aShare = isNum(perModel[x.host]) ? perModel[x.host]
        : ((th.actual_share || {})[x.host] ?? 0);
      const reqs = withPeriod ? periodReq(m, x.host) : reqOf(m, x.host);
      const work = workOf(m, x.host);
      /* The actual share comes from the block’s currency: for `slots` from the
         server’s slot share, for `requests` from this node divided
         by all requests of the model in the window, for `work` from the tokens
         of this node divided by the tokens of the model (D5b). The target
         stands in `tShare` — the key’s target share or, where there is none,
         the quotient of the weights. */
      const share = key === 'requests'
        ? (reqTotal > 0 ? reqs / reqTotal : 0)
        : key === 'work'
          ? (workTotal > 0 ? work / workTotal : 0)
          : aShare;
      const d = share - tShare;
      const hasShare = key === 'requests'
        ? reqTotal > 0
        : key === 'work' ? workTotal > 0 : threadsHere > 0;
      /* The bar is the actual share of the block currency: for `slots` the share
         of occupied slots, for `requests` the share of requests, for
         `work` the share of tokens in the window. Without a measurement there is
         nothing to fill: a slot model then says why; a slot-less
         model carries the dash. */
      const track = hasShare
        ? `<span class="dtrack">${hostStripe(byName.get(x.host) || {name: x.host})}<i class="a" style="width:${(share * 100).toFixed(1)}%"></i><i class="tk" style="left:${(tShare * 100).toFixed(1)}%"></i></span>`
        : key === 'slots'
          ? '<span class="dist-why">' + esc(t('dist.no_warm_thread')) + '</span>'
          : '<span class="dist-why">—</span>';
      /* The tip names the currency and its source; for `work` it is the same
         sentence as under the block, so cell and note do not have two opinions
         about the same number. Called only in the `work` branch: a tip that asks the
         catalog for a currency the block does not speak would be a
         missing entry without occasion. */
      const actualTip = key === 'requests'
        ? t('dist.note_requests_key') + '  ' + t('common.source') +
          ': /healthz → hosts[].requests_by_model'
        : key === 'work'
          ? t('dist.note_work_key', {n: nf(workTotal)}) + '  ' +
            t('common.source') + ': /healthz → hosts[].work_by_model'
          : tipText('share_a');
      const deltaTip = key === 'requests'
        ? t('dist.note_requests_key') + '  ' + t('common.source') +
          ': hosts[].requests_by_model − ' + targetSource
        : key === 'work'
          ? t('dist.note_work_key', {n: nf(workTotal)}) + '  ' +
            t('common.source') +
            ': hosts[].work_by_model − ' + targetSource
          : tipText('delta');
      const actual = hasShare
        ? '<span class="tip flip" data-tip="' + esc(actualTip) + '">' + pct(share) + '</span>'
        : '—';
      const delta = hasShare
        ? `<span class="delta ${Math.abs(d) > 0.1 ? 'off' : 'on'}"
            data-tip="${esc(deltaTip)}">${signed(d)}</span>`
        : '—';
      /* The two rates of this model on this node (#237), from **one**
         bucket: the sum from `total`, the rate per request from `per_thread`
         of the same index. A missing entry and a window without a rate are
         two different answers, and the tip names the right one; `—` is
         no 0. The mark `~` travels with the number — a row has no
         subline, so the tip carries the reason (held, estimated). */
      const rates = modelRates(byName.get(x.host), m.id);
      const rateWhy = !rates ? t('fleet.no_sample')
        : !isNum(rates.total) ? t('fleet.series_no_rate') : '';
      const srcRate = t('common.source') + ': /healthz → hosts[].series[].';
      const rateTxt = rates && isNum(rates.total)
        ? (rates.held ? '~' : '') + nf(rates.total, 1) : '—';
      const perTxt = rates && isNum(rates.per_thread)
        ? (rates.held ? '~' : '') + nf(rates.per_thread, 1) : '—';
      /* #343: in the new block `÷ n` moves into the tooltip of the now cell —
         one rate column in the row, its per-request partner named beside it. */
      const rateTip = [rateWhy, t('dist.th_rate_sub'),
        srcRate + 'total',
        t('fleet.series_per_thread') + ' ' + perTxt + ' tok/s',
        srcRate + 'per_thread, n = hosts[].series[].n'].filter(Boolean).join('\n');
      const perTip = [rateWhy,
        t('fleet.series_per_thread') + ' = ' + t('fleet.series_total') + ' ÷ n',
        srcRate + 'per_thread, n = hosts[].series[].n'].filter(Boolean).join('\n');
      /* The period rate of this (host, model) pair (#343): the ledger row of
         the selected period, same definition as 2.1's `⌀ tok/s`, 30 s floor.
         A row whose requests all came without usage says why the cell is `—`. */
      const led = withPeriod ? periodModelRow(h.load, x.host, m.id) : null;
      const pRate = withPeriod ? periodRateOf(led) : null;
      const pRateTxt = isNum(pRate) ? nf(pRate, 1) : '—';
      const pWhy = (led && isNum(led.requests) && led.requests > 0 &&
          isNum(led.requests_without_usage) &&
          led.requests_without_usage >= led.requests) ? t('dist.fleet_no_rate') : '';
      const periodRateSrc = [pWhy, tipText('dist_rate_period') + '  ' +
        t('common.source') +
        ': /healthz → load.hosts[].models[].completion_tokens / generation_seconds']
        .filter(Boolean).join('\n');
      /* The row carries both numbers also when the two columns are hidden
         below 700 px: there is no room for them there, and the hint
         is no substitute. */
      const rowTip = [rateWhy || (t('fleet.series_total') + ' ' + rateTxt + ' tok/s · ' +
          (withPeriod ? t('load.th_rate') + ' ' + pRateTxt
                      : t('fleet.series_per_thread') + ' ' + perTxt)),
        srcRate + 'total, per_thread'].join('\n');
      /* Below 820 px the two rate columns are hidden (#237) — six tracks
         fit, eight do not. A tooltip there is no answer, though: you have to tap
         a spot that has no own tip, and the hidden cells
         cannot be hit at all with `display:none` (measured on the phone,
         08.12.2026: 24 of 24 rate cells invisible, the row tip reachable only via the
         node cell). The two numbers therefore get an own
         row under the model row: always present in the DOM, hidden with `display:none`
         on a wide window, where the columns stand. */
      const rateLine = rateWhy || (t('fleet.series_total') + ' ' + rateTxt +
        ' tok/s · ' + (withPeriod
          ? t('load.th_rate') + ' ' + pRateTxt
          : t('fleet.series_per_thread') + ' ' + perTxt));
      return `
        <div class="dist-row tip" data-tip="${esc(rowTip)}">
          <span class="dist-host" title="${esc(x.host)}">${esc(x.host)}</span>
          ${track}
          <span class="dval num tip drate ctx${withPeriod ? ' now both' : ''}" data-tip="${esc(rateTip)}">${rateTxt}</span>
          ${withPeriod
            ? `<span class="dval num tip dper ctx" data-tip="${esc(periodRateSrc)}">${pRateTxt}</span>`
            : `<span class="dval num tip drate ctx" data-tip="${esc(perTip)}">${perTxt}</span>`}
          <span class="dval num tip dreq ctx" data-tip="${esc(reqTip)}">${nf(reqs)}</span>
          <span class="dc-group">
            <span class="dval bal now l">${T('share_t', pct(tShare), true)}</span>
            <span class="dval bal now">${actual}</span>
            <span class="dval bal now r">${delta}</span>
          </span>
          <span class="drate-line">${esc(rateLine)}</span>
        </div>`;
    }).join('');

    const note = distNote(key, workTotal, wantWork);
    /* #343: "hide models without traffic" folds a block when it has no request
       in the period, no bound thread anywhere and is not loading. A model that
       holds a slot is never folded; the fleet block is never folded either. */
    const loading = (m.hosts || []).some(x => x.loading === true);
    const idle = withPeriod && threadsHere === 0 && !loading &&
      periodReqsOf(m) === 0;
    const html = `
      <div class="dist-block" data-key="${esc(m.id)}">
        <div class="dist-head">
          <span class="dist-name" title="${esc(m.id)}">${esc(m.id)}</span>
          <span class="dist-count">${T('slots_total', esc(t('dist.slots', {a: nf(threadsHere), b: nf(slotsTotal)})))}</span>
        </div>
        ${key === 'slots' && threadsHere === 0 ? '<div class="dist-empty">' + t('dist.no_slots') + '</div>' : ''}
        <div class="dist-cols" aria-hidden="true">
          <span class="dc"><b>${esc(t('dist.th_node'))}</b><span class="key">${esc(t('dist.th_node_sub'))}</span></span>
          <span class="dc"><b>${esc(t(key === 'requests' ? 'dist.th_share_requests'
                                            : key === 'work' ? 'dist.th_share_work'
                                                             : 'dist.th_share'))}</b><span class="key">${esc(t('dist.th_share_sub'))}</span></span>
          <span class="dc num tip drate ctx${withPeriod ? ' now both' : ''}" data-tip="${esc(t('dist.th_rate_sub') + '  ' + t('common.source') + ': /healthz → hosts[].series[].total')}"><b class="unit">${esc(t('dist.th_rate'))}</b><span class="key">${esc(t('dist.th_rate_now'))}</span></span>
          ${withPeriod
            ? `<span class="dc num tip dper ctx" data-tip="${esc(tipText('dist_rate_period'))}"><b class="unit">${esc(t('load.th_rate'))}</b><span class="key">÷ n · ${esc(periodLabel)}</span></span>`
            : `<span class="dc num drate ctx"><b>${esc(t('fleet.series_per_thread'))}</b><span class="key">÷ n</span></span>`}
          <span class="dc num tip dreq ctx" data-tip="${esc(reqTip)}"><b>${esc(t('dist.th_req'))}</b><span class="key">${esc(withPeriod ? periodLabel : t('dist.th_req_sub', {n: nf(win)}))}</span></span>
          <span class="dc-group">
            <span class="dc num bal now l"><b>${esc(t('dist.th_target'))}</b><span class="key">${esc(targetLabel)}</span></span>
            <span class="dc num bal now"><b>${esc(actualHead(key))}</b><span class="key">%</span></span>
            <span class="dc num bal now r"><b>${esc(t('dist.th_delta'))}</b><span class="key">${esc(t('dist.th_delta_sub'))}</span></span>
          </span>
        </div>
        ${rows}
        <div class="dist-note tip" data-tip="${esc(reqTip)}">
          ${key === 'slots'
            ? (threadsHere === 0
                ? t('dist.note_noslot')
                : total <= 1
                  ? t('dist.note_one')
                  : esc(t('dist.note_many')))
            : esc(t(note.id, note.vars))}
        </div>
      </div>`;
    return {id: m.id, idle: idle, html: html};
  });

  /* #343: the filter is off by default (#107: a resident model called rarely
     would blink out). On, the idle blocks fold into one line at the bottom of
     `#dist`; clicking the line expands them for this view (not persisted) and
     the line stays above them. */
  const hideIdle = withPeriod && distHideIdle;
  const shown = hideIdle ? modelBlocks.filter(b => !b.idle) : modelBlocks;
  const folded = hideIdle ? modelBlocks.filter(b => b.idle) : [];
  const foldedHtml = folded.map(b => b.html).join('');
  const idleLine = folded.length
    ? '<button type="button" class="btn dist-idle-line" onclick="distShowIdle()" aria-expanded="' +
      (distIdleOpen ? 'true' : 'false') + '">' +
      esc(t('dist.idle_line', {n: nf(folded.length)})) + '</button>'
    : '';
  return fleetBlock + shown.map(b => b.html).join('') + idleLine +
    (distIdleOpen ? foldedHtml : '');
}

/* ── The period bar at the head of §2 (issue #343) ──────────────────────────
   The selector governs §2 and 2.1, so it sits in the shared wrapper above both
   (see `ripple/dashboard.py`) and sticks from §2 until the end of 2.1. The
   toggle "hide models without traffic" belongs to §2's block and lives in the
   same bar; its state is a view, not a server fact — `localStorage`, off by
   default because a resident model called rarely would blink out (#107). */
const DIST_HIDE_IDLE_KEY = 'ripple_dist_hide_idle';
let distHideIdle = (() => {
  try { return localStorage.getItem(DIST_HIDE_IDLE_KEY) === '1'; } catch (e) { return false; }
})();
let distIdleOpen = false;   // expanded folded blocks, ephemeral for this view

function renderPeriodBar(h) {
  const ld = (h && h.load) || {};
  const period = LOAD_PERIODS.filter(p => p.token === ld.period)[0] || null;
  if (!period) return '';
  return '<div class="period-row">' +
    '<span class="load-tools" role="group" aria-label="' + esc(t('load.period')) +
    '" data-tip="' + esc(tipText('load_period')) + '">' +
    '<span class="tip period-label">' + esc(t('load.period')) + '</span>' +
    LOAD_PERIODS.map(p =>
      '<button class="btn load-toggle" type="button" data-period="' + p.token +
      '" aria-pressed="' + (p.token === period.token ? 'true' : 'false') +
      '" onclick="loadSetPeriod(\'' + p.token + '\')">' + esc(t(p.id)) +
      '</button>').join('') +
    '</span>' +
    '<button class="btn load-toggle dist-hide-idle" type="button" aria-pressed="' +
    (distHideIdle ? 'true' : 'false') + '" onclick="distToggleHideIdle()" title="' +
    esc(t('tip.dist_hide_idle')) + '">' + esc(t('dist.hide_idle')) + '</button>' +
    '</div>';
}

const repaintDist = () => {
  if (!last) return;
  apply('dist', renderDist(last.h, last.s, last.c));
  apply('periodBar', renderPeriodBar(last.h));
};

function distToggleHideIdle() {
  distHideIdle = !distHideIdle;
  distIdleOpen = false;
  try { localStorage.setItem(DIST_HIDE_IDLE_KEY, distHideIdle ? '1' : '0'); } catch (e) { /* privater Modus */ }
  repaintDist();
}

/* The line under the blocks: clicking expands the folded blocks for this view;
   the line stays and the blocks appear below it. */
function distShowIdle() { distIdleOpen = true; repaintDist(); }

/* ── 4 Thread registry (issue #73: an own tab) ───────────────────────────── */
/* The remaining time of a thread (#34): `idle_seconds` was measured at the time of
   the fetch, so the binding ends at
   `fetch_time + ttl_seconds − idle_seconds`. `fetch_time` is the `server_time`
   of this payload — the same clock the page counts against. */
/* The last action on a thread that did not go through (#35): the reason stands
   as a line in the block itself. The block has no own panel like operations or
   policy, and a silent refusal would not be distinguishable from a click
   without effect. */
let threadError = '';

/* The source chip names the origin, not the age (#103). `source` is
   written once at the birth of the thread and never again: a thread that
   arrives without an affinity header stands forever as `new` in the registry — even
   after 62 turns, when nothing about it is new any more. The log reads the same
   fact from the key (`_thread_source()` in proxy.py: no `sid:`
   prefix = `fp`) and is thus the more honest of the two languages. Therefore
   `new` here names only the birth, and only as long as it is one: from the
   second turn on the chip shows `fp`. The remaining values (`header`,
   `fingerprint`, `prefix_match`) are no age indication and stay as they
   are — the full alignment with the log is not part of #103. */
function threadSource(source, turns) {
  return source === 'new' && Number(turns) > 1 ? 'fp' : source;
}

/* A thread is **silent** when it has not been asked anything for this long
   (#93). 900 s is the placement thread decay window
   (`placement.thread_decay_seconds`) — the point at which placement itself
   stops counting the thread as warm — and half of the default
   `affinity.ttl_seconds` (1800 s). Measured on the live instance on 19.11.:
   a thread sat at `turns=23, active=0, idle_seconds=1394` and never received
   another request, because the client's session id had moved and the old
   cache scope can never be resumed. It still held a slot and a row until the
   TTL ran out, and the operator reads the thread count as "what is running".
   A silent thread is not running — the row says so. */
const THREAD_SILENT_SECONDS = 900;
const threadSilent = th => !(Number(th.active || 0) > 0) &&
  isNum(th.idle_seconds) && Number(th.idle_seconds) >= THREAD_SILENT_SECONDS;

/* Per node: how many of its threads carry a request right now, how many are
   idle, and how many of those have gone silent. The host card shows one figure
   in the cell and this split in the tooltip (#93). */
function threadSplit(h, host) {
  const reg = ((h.threads || {}).registry || []).filter(th => th.host === host);
  const active = reg.filter(th => Number(th.active || 0) > 0).length;
  return {active: active, idle: reg.length - active,
          silent: reg.filter(threadSilent).length};
}

function renderThreads(h) {
  const reg = (h.threads || {}).registry || [];
  const fetched = typeof h.server_time === 'number' ? h.server_time : pageNow();
  const keyed = !!adminKey();
  /* The strip of a thread row is that of the node from `threads[].host`
     (#89): the row still names the name in the text, the strip only makes
     scanning faster. A node no longer in `hosts[]` (just
     removed) keeps its strip via the name. */
  const byName = hostsByName(h);
  const notice = threadError ? '<div class="maint-why">' + esc(threadError) + '</div>' : '';
  const rows = reg.length
    ? reg.map(th => {
      const at = fetched + Number(th.ttl_seconds) - Number(th.idle_seconds);
      const text = deadlineText('thread', at - pageNow());
      /* The TTL itself stands in the tooltip: the row counts down, it
         does not repeat the fixed number. */
      const tip = tipBody(['th_remaining', 'th_ttl']) + '\n' +
        t('threads.ttl', {n: nf(th.ttl_seconds)});
      /* The context size (#347): `prompt_tokens` is the value with which the
         migration decision prices the prefill (`last_prompt_tokens / pp_tps`)
         — an estimate of the *whole* request (chars/4), not the node’s
         number. The tip names it in full and, if the node reported one,
         that one too (`usage.last.prompt_tokens`). */
      const ctxTip = tipText('th_ctx') + '\n' +
        t('threads.ctx_tip', {n: nf(th.prompt_tokens)}) +
        ((th.usage && th.usage.last && Number(th.usage.last.prompt_tokens) > 0)
          ? '\n' + t('threads.ctx_reported', {n: nf(th.usage.last.prompt_tokens)}) : '');
      /* The delete button (#35): off without a key and with the reason in the `title`,
         off with a running request and with `threads.delete_active` — a
         action that pulls the slot out from under a running request is exactly
         what the reservation prevents. The button stands *beside* the
         deadline, not inside it: the 1 s tick writes only the text of the
         `data-deadline` element and must keep its node (#34). */
      /* The state stands in the markup, not in a handler (#69): the 2 s patch
         replaces the whole node, an attribute set afterwards would be gone on the
         next tick. `data-busy` is missing on an idle thread —
         an attribute with `false` would be a second truth. */
      const busy = Number(th.active || 0) > 0;
      /* The silence (#93): a thread past the threshold gets the word, not just
         the absence of `data-busy` — `active: 0` also describes a thread that
         answered a second ago. The chip carries the threshold in its tooltip;
         the row keeps its slot until the TTL, so it cannot simply disappear. */
      const silent = threadSilent(th);
      const why = !keyed ? keyHelp() : busy ? t('threads.delete_active') : '';
      const del = '<button class="btn" style="margin-left:auto"' +
        ' data-key="' + esc(th.key) + '" onclick="threadDelete(this)"' +
        (keyed && !busy ? '' : ' disabled') +
        (why ? ' title="' + esc(why) + '"' : '') + '>' +
        T('th_delete', esc(t('threads.delete'))) + '</button>';
      return `
      <div class="thread-item" data-key="${esc(th.key)}"${busy ? ' data-busy="true"' : ''}${silent ? ' data-silent="true"' : ''}>
        ${hostStripe(byName.get(th.host) || {name: th.host})}
        <div class="th-top">
          <span class="th-key">${esc(th.key)}</span>
          <span class="chip">${esc(th.kind)} · ${esc(threadSource(th.source, th.turns))}</span>
          <span class="chip">${T('th_key', esc(th.key_name ? t('threads.key', {name: th.key_name})
                                                        : t('threads.key_anon')))}</span>
        </div>
        <div class="th-model" title="${esc(th.model)}">${esc(th.model)}</div>
        <div class="th-meta">
          <span>${esc(th.host)}</span>
          <span>${T('th_turns', esc(t('threads.turns', {n: nf(th.turns)})))}</span>
          <span class="tip" data-tip="${esc(ctxTip)}">${esc(t('threads.ctx', {n: fmtTok(th.prompt_tokens)}))}</span>
          <span>${busy ? T('th_idle', esc(t('threads.busy')))
                       : T('th_idle', esc(t('threads.idle', {t: ageText(Number(th.idle_seconds))})))}</span>
          ${silent ? '<span class="chip th-silent tip" data-tip="' +
            esc(t('threads.silent_tip', {min: nf(THREAD_SILENT_SECONDS / 60)})) + '">' +
            esc(t('threads.silent')) + '</span>' : ''}
          <span><span data-deadline="${esc(at)}" data-deadline-kind="thread" class="tip" data-tip="${esc(tip)}">${esc(text)}</span></span>
          ${del}
        </div>
      </div>`;}).join('')
    : '<div class="thread-item th-meta">' + esc(t('threads.none')) + '</div>';
  return notice + rows;
}

/* A thread holds its node’s slot until the TTL (1800 s) — the button
   ends that earlier (#35). A confirmation, a call via `adminApi()`, then
   the same tick as after every other admin action; cancelling the confirmation
   sends nothing. The key in the path is the `label` the page shows. */
async function threadDelete(btn) {
  const key = btn && btn.getAttribute ? btn.getAttribute('data-key') : '';
  if (!key) return;
  if (!adminKey()) { threadError = keyHelp(); repaintThreads(); return; }
  if (!window.confirm(t('threads.delete_confirm'))) return;
  threadError = '';
  try {
    await adminApi('DELETE', '/admin/threads/' + encodeURIComponent(key));
    await tick();
  } catch (e) {
    threadError = e.status === 401 ? keyHelp() : e.message;
    repaintThreads();
  }
}

const repaintThreads = () => { if (last) apply('threads', renderThreads(last.h)); };

/* ── 2.1 Load (nodes, API, models) (#33, #208, #240) ─────────────────────── */
/* What the nodes did since RIPPLE runs — not what RIPPLE sent them.
   Three compact tables stacked, and the section is named
   after all three since #240:

   (a) Time: five *exclusive* states per node. Every probe tick (10 s) is
       assigned to exactly one, so they add up to the sampled window —
       the second line of each cell is the share of it. `loading` is
       its own state: a 453 GB cold start takes two minutes and is
       neither idle nor decode.
   (b) Work: requests, prefill and decode seconds from the `usage` oMLX
       measures itself, beside it `client` — RIPPLE’s own clock from dispatch
       to the last byte. The two stand side by side and not stacked, because
       they measure different things: what the client waited for is not
       the time the node worked.
   (c) Per caller (#208) and per model (#240): the same counters over the same
       answer, only cut differently — every answer has an author and a
       model. No bar in either: the time is the node’s.

   Below it the nodes’ own count (SQLite) as a cross-check — for the
   two periods the node can also answer (#268): the gap to the
   RIPPLE count is the traffic that passed RIPPLE by. And the one
   action of the block — reset — behind the admin key, like every
   other write action of the page. */
/* The one write action of the block: `loadBusy` holds off the second click,
   `loadError` is the last refusal (key missing or the endpoint says no). */
let loadBusy = false;
let loadError = '';
/* The one read action of the block (#39): with idle hidden, the
   shares compute only over the time under load — window minus idle. Pure
   view matter, no server state: the toggle redraws the block. */
let loadHideIdle = false;

/* The period of the block (#259): one choice for all three tables. Until then
   the two ledger tables answered for "since the last reset" and the
   model table for the 900 s series — two periods in one block, and the
   tooltip claimed it was the same. The choice sits in `localStorage`, because
   it is a view and describes no server state; the server gets
   it as `?period=` and answers with the period it applied
   (`load.period`) — on that also hangs whether the page draws the toggle at all:
   a server without the field gets the block from before.
   The ids stand as literals in the table, not assembled: the
   catalog test reads literals in the script, and an assembled id would be invisible to
   it. */
const LOAD_PERIODS = [
  {token: '15m', id: 'load.period_15m'},
  {token: '24h', id: 'load.period_24h'},
  {token: '7d', id: 'load.period_7d'},
  {token: '30d', id: 'load.period_30d'},
  {token: 'reset', id: 'load.period_reset'},
];
const LOAD_PERIOD_KEY = 'ripple_load_period';
const loadPeriodTokens = () => LOAD_PERIODS.map(p => p.token);
/* An unknown value in storage (or a private mode in which there is no
   `localStorage`) falls back to `reset` — the period the page
   always showed before #259. */
function storedLoadPeriod() {
  try {
    const v = localStorage.getItem(LOAD_PERIOD_KEY);
    return v && loadPeriodTokens().indexOf(v) >= 0 ? v : null;
  } catch (e) { return null; }
}
let loadPeriod = storedLoadPeriod() || 'reset';

/* Display order (#44): `mixed` stands between the two states it
   connects. Read at the end it was a remainder at the right edge; between prefill
   and decode the bar reads as one movement — nothing, loading, prefill,
   prefill+decode, decode. */
const LOAD_STATES = [
  {id: 'load.idle', field: 'idle', tip: 'load_idle'},
  {id: 'load.loading', field: 'loading', tip: 'load_loading'},
  {id: 'load.prefill', field: 'prefill', tip: 'load_prefill'},
  {id: 'load.mixed', field: 'mixed', tip: 'load_mixed'},
  {id: 'load.decode', field: 'decode', tip: 'load_decode'},
];
/* The work columns: catalog id of the heading, field in the payload, tooltip id
   and whether the number is a seconds or a count value. */
/* The work table carries only what the bar does not say: how many requests,
   and how many tokens they moved — in millions, because nobody reads six-digit
   numbers in a column. The seconds of prefill and decode
   stand in the bar as a share and in the tooltip as a duration; as own columns
   they would be a second scale next to the first (#38). */
const LOAD_WORK = [
  {id: 'load.requests', field: 'requests', tip: 'load_requests', unit: 'n'},
  {id: 'load.prompt_tokens', field: 'prompt_tokens', tip: 'load_prompt_tokens', unit: 'mtok'},
  {id: 'load.completion_tokens', field: 'completion_tokens',
   tip: 'load_completion_tokens', unit: 'mtok'},
];
/* The unit under the abbreviation (#37): symbols, not words — the same rule as
   for `h`/`min`/`s` in `loadDur`. A count value carries none. */
const LOAD_UNIT = {n: '', s: 's', mtok: 'Mtok'};

/* The fourth table of the block (#265): the fleet’s own counters, one field
   per column from `load.fleet`. Eight counts, so no unit under the
   heading; each carries its tip, because `503` and `507` alone explain
   nothing and `Rebind` is two events in one number.
   The order is that of the question, not that of the payload: first what the
   fleet answered (requests, errors), then what it refused itself
   (503, 507), then what its thread cache did (hits, new, evicted,
   rebound).

   The two 5xx tiles are called `of which 503` / `of which 507` since #271:
   the proxy counts every answer >= 400 in `errors`, the two refusals are
   thus a **part** of it and no second sum beside it. Three tiles
   side by side otherwise read like an addition; the label says it, and
   `tip.fleet_errors` says it once more.

   Five of the eight labels keep their `kpi.` id from the strip: they
   are the same words, and they stand translated in all sixteen catalogs
   (`Thread-Treffer`, `Nová vlákna`). A renaming to `load.fleet_*`
   would mean retranslating five words in fourteen languages so no reader
   sees something else — and the glossary headings hang on exactly these ids
   (`tests/test_glossary.py`, `HEAD_IDS`). The meaning is carried by the tip, not
   the id. */
const FLEET_COLS = [
  {id: 'kpi.requests', field: 'requests', tip: 'fleet_requests'},
  {id: 'kpi.errors', field: 'errors', tip: 'fleet_errors'},
  {id: 'load.fleet_503', field: 'http_503', tip: 'k_5xx'},
  {id: 'load.fleet_507', field: 'http_507', tip: 'k_5xx'},
  {id: 'kpi.hits', field: 'thread_hits', tip: 'k_hits'},
  {id: 'kpi.threads_new', field: 'threads_new', tip: 'k_new'},
  {id: 'load.fleet_evicted', field: 'threads_evicted', tip: 'k_new'},
  {id: 'kpi.rebind', field: 'threads_rebind', tip: 'k_rebind'},
];

/* A value of the work table in its unit. `Mtok` divides by 1e6 and
   writes two places — 522 105 tokens are 0,52 Mtok, not 522.105. */
const loadValue = (value, unit) => {
  const n = Number(value || 0);
  if (unit === 'mtok') {
    if (n === 0) return nf(0, 0);
    /* A fresh count lies below 0,005 Mtok; "0,00" would then not be wrong,
       but unreadable — so name the bound, instead of claiming a zero. */
    return n / 1e6 < 0.005 ? '<' + nf(0.01, 2) : nf(n / 1e6, 2);
  }
  return nf(n, 0);
};

/* Duration in the unit that keeps the number readable. The units are symbols
   (`h`, `min`, `s`) like `ms` in the decision stream — they are not translated. */
const loadDur = v => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const s = Number(v);
  if (s >= 3600) return nf(s / 3600, 1) + ' h';
  if (s >= 60) return nf(s / 60, 0) + ' min';
  return nf(s, 0) + ' s';
};

/* The same duration for the block’s span (#259): above two days in days —
   `168.0 h` for a week is a number nobody reads in days —, and
   whole hours without a decimal (`24 h`, not `24.0 h`). `d` is, like
   `h`/`min`/`s`, a symbol and is not translated. */
const loadSpanDur = v => {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—';
  const s = Number(v);
  if (s >= 172800) return nf(s / 86400, 0) + ' d';
  if (s >= 3600) return nf(s / 3600, Number.isInteger(s / 3600) ? 0 : 1) + ' h';
  if (s >= 60) return nf(s / 60, 0) + ' min';
  return nf(s, 0) + ' s';
};

/* When the window began: time, and the day only when it is not today —
   a reset from yesterday should not look like one from ten minutes ago. */
const loadWhen = ts => {
  const d = new Date(Number(ts) * 1000);
  const hhmm = String(d.getHours()).padStart(2, '0') + ':' +
               String(d.getMinutes()).padStart(2, '0');
  const now = new Date();
  const sameDay = d.getFullYear() === now.getFullYear() &&
                  d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  return sameDay ? hhmm
    : String(d.getDate()).padStart(2, '0') + '.' +
      String(d.getMonth() + 1).padStart(2, '0') + '. ' + hhmm;
};

const loadShare = (part, whole) =>
  (whole > 0 ? nf(Number(part || 0) / whole * 100, 1) + ' %' : '—');

/* The bar is the display, not the number series (#38): five states as one
   horizontal bar per node, width = share of the sampled window. A
   state with 0 s gets no segment — a 0 % dash would look like a measurement.
   Every segment carries duration and percentage in the tooltip; both are computed from the same
   number as the bar itself. */
/* The states the bar shows: all, or without idle. */
const loadStates = () => (loadHideIdle ? LOAD_STATES.filter(c => c.field !== 'idle')
                                       : LOAD_STATES);

/* The computation window of a row: the sampled window, or — when idle
   is hidden — the sum of the states shown (#344). Before,
   it was `sampled − idle`; the five states did not cover `sampled_seconds`
   exactly (lost ticks), so the bars with idle hidden added up to
   99,62 % (24 h alpha), 98,93 % (24 h beta),
   99,46 / 97,54 % (7 d), 99,74 / 98,68 % (30 d) and at 15 min with a 0 s gap
   to 100 %. With idle everything stays as before: the denominator is
   `sampled_seconds`, the sum of the five states thus 99,9 % instead of 100 %. */
const loadWindow = row => {
  const sampled = Number(row.sampled_seconds || 0);
  if (!loadHideIdle) return sampled;
  return loadStates().reduce((acc, col) => acc + Number(row[col.field] || 0), 0);
};

const loadBar = row => {
  const window = loadWindow(row);
  if (!(window > 0)) return '<span class="loadbar empty"></span>';
  const segs = loadStates().map(col => {
    const value = Number(row[col.field] || 0);
    if (!(value > 0)) return '';
    const pct = value / window * 100;
    /* `toFixed` for the width: `nf()` writes a comma in German, and a
       comma in `style="width:…%"` is no length. */
    /* The values of this row above the source: `tipText` explains the segment and
       names the source, the second line names duration and share. */
    return '<span class="seg seg-' + col.field + '" style="width:' + pct.toFixed(3) + '%"' +
      ' data-tip="' + esc(tipText('load_seg') + '\n' +
        t('load.seg_tip', {state: t(col.id), t: loadDur(value), pct: nf(pct, 1)})) +
      '"></span>';
  }).join('');
  return '<span class="loadbar">' + segs + '</span>';
};

/* The leading number beside the bar: which state dominates the row. Without
   it you would have to hover the bar for every row to know what it
   says — and for a bar that is 100 % one state, that is
   the only information there is. */
const loadLead = row => {
  const window = loadWindow(row);
  /* Under load and still nothing to distribute: the node was empty in the whole
     window. An empty bar without a word would not be distinguishable from "no data",
     so the row says it. */
  if (!(window > 0)) return loadHideIdle ? esc(t('load.noload')) : '';
  let best = null;
  for (const col of loadStates()) {
    const value = Number(row[col.field] || 0);
    if (!(value > 0)) continue;
    if (best === null || value > best.value) best = {col, value};
  }
  if (best === null) return '';
  const pct = best.value / window * 100;
  /* This number needs a source too — it is computed from the same window
     as the bar and would otherwise stand as a bare number. */
  return '<span class="tip" data-tip="' + esc(tipText('load_lead')) + '">' +
    '<b>' + nf(pct, 1) + ' %</b> ' + esc(t(best.col.id)) + '</span>';
};

/* One row: name, bar, leading number. The sum row gets the same
   shape, so it does not hang as a footnote under the table. */
/* The sum row carries an axis across the full row width (#106). It is
   the first child of the row, but stands absolute (`left:0;right:0` in the
   `position:relative` of the row) and thus outside the grid: as a
   `grid-column:1/-1` child it would open a second grid row plus `gap`
   and grow the row by 15 px. Absolute it sits in the
   8 px distance that `margin-top` pays. `aria-hidden`, because it says nothing
   the text does not already say. */
const loadRow = (row, kind) =>
  '<div class="loadrow' + (row.name ? '' : ' total') + '" data-key="' + kind + '-' +
  esc(row.name || 'total') + '">' +
  (row.name ? '' : '<span class="load-sum-rule" aria-hidden="true"></span>') +
  '<span class="lr-name">' + esc(row.name || t('load.total')) + '</span>' +
  loadBar(row) +
  '<span class="lr-lead">' + loadLead(row) + '</span>' +
  '</div>';

/* One legend for the whole block instead of five column headers: colour alone
   never carries the meaning (design §3) — every entry names the state and
   explains it in the tooltip. */
const loadLegend = () =>
  '<div class="loadlegend">' + LOAD_STATES.map(col =>
    '<span class="lg tip" data-tip="' + esc(tipText(col.tip)) + '">' +
    '<i class="seg-' + col.field + '"></i>' + esc(t(col.id)) + '</span>').join('') +
  '</div>';

/* The hint above 2.1 names the period (#344): the catalog text alone
   read as if the numbers applied to the moment. The period words are those
   of the bar (`load.period_*`: `15 min`, `24 h`, `7 Tage`, `seit Reset`) — an
   inserted "for the last 7 days" would not work for `seit Reset`.
   Without `load.period` (older server) the bare hint stays; a
   language switch resets the node via `data-i18n`, `fillShell()` and
   every `renderLoad` restore the composition. */
function paintLoadHint(h) {
  const el = $('loadHint');
  if (!el) return;
  const ld = (h && h.load) || {};
  const period = LOAD_PERIODS.filter(p => p.token === ld.period)[0] || null;
  el.textContent = period
    ? t('sec.load.hint') + ' · ' + t('sec.load.hint_period', {period: t(period.id)})
    : t('sec.load.hint');
}

function renderLoad(h) {
  const ld = (h && h.load) || {};
  paintLoadHint(h);
  const rows = ld.hosts || [];
  if (!rows.length) return '';
  const total = ld.total || {};
  const keyed = !!adminKey();
  /* Without a key the button is off and says why — the same rule as for
     Calibration and Maintenance: the key sits in
     sessionStorage[’ripple_admin’], the label is a tooltip with source,
     the explanation of the action stands in the `title`. */
  const resetBtn = '<button class="btn load-reset" onclick="loadReset()"' +
    (keyed && !loadBusy ? '' : ' disabled') +
    ' title="' + esc(keyed ? t('load.reset_tip') : keyHelp()) + '">' +
    T('load_reset', esc(t('load.reset'))) + '</button>';
  const why = keyed ? '' : '<div class="maint-why">' + esc(keyHelp()) + '</div>';
  const trouble = loadError ? '<div class="maint-why">' + esc(loadError) + '</div>' : '';

  /* The period the server applied (#259). If it is missing, it is a
     server from before the change: no toggle, no span in the
     sublines, and the model table computes over the series as before. */
  const period = LOAD_PERIODS.filter(p => p.token === ld.period)[0] || null;

  /* The node column has a fixed width, because the table inherits
     `table-layout:fixed` and the column would otherwise share the rest evenly: Hungarian
     "Csomópont" needs 90 px, got 69 in the narrow column of 2.1 and
     ran into the RQ column (#53). 96 px covers all sixteen languages.
     The first header cell is a parameter since there are two work tables
     (#208): the node table names the node, the key table the
     key. The same 96 px in both, so the three number columns
     stand under each other and do not slip by 4 px. Since
     #240 the width is a parameter too: the model table names a
     model (`DeepSeek-V4.1-Flash-1017-oQ4e-mtp`), and 96 px are the width
     of a node name, not that of a model id. */
  const head = (labelId, cells, width) => '<thead><tr><th style="width:' +
    (width || '96px') + '"><span class="th-main">' +
    esc(t(labelId)) + '</span></th>' + cells + '</tr></thead>';
  /* Header cell: abbreviation on top, unit below (#37). The units are symbols
     (`s`, `Tok`) like `h`/`min` in `loadDur` — they are not translated.
     Since 21.11.2026 the header also carries the tooltip: `PTK`, `CTK` and `RQ`
     reveal themselves only to someone who already knows the abbreviation, and the
     explanation stood so far only at the number below (operator find). It is the
     same text as on the cell — no second source, no second sentence that can
     age. */
  const th = (id, unit, tipKey, headUnit, cls) => '<th class="num' + (cls ? ' ' + cls : '') +
    (tipKey ? ' tip' : '') + '"' +
    (tipKey ? ' data-tip="' + esc(tipText(tipKey)) + '"' : '') +
    '><span class="th-main' + (headUnit ? ' unit' : '') + '" style="white-space:normal">' +
    esc(t(id)) + '</span>' +
    (unit ? '<span class="th-sub">' + esc(unit) + '</span>' : '') + '</th>';

  /* `group-start` draws the divider across the sum row — the one
     mark the table needs, and it already sits in the style sheet. */
  /* One row of the work table: name, then the three work numbers. Both
     tables go through this one function (#208) — the columns are
     `LOAD_WORK`, not a second list beside it, or the
     key table would have four cells at the next column growth and the
     node table five. `label` is the text of the first cell, `slug` the anchor
     in `data-key` (the two nameless rows of the key table — "no
     key" and the sum — would otherwise both be called `key-total`), `last` sets
     `group-start` on the sum row. */
  const workRow = (row, kind, label, slug, last) =>
    '<tr' + (last ? ' class="group-start"' : '') + ' data-key="' + kind + '-' +
    esc(slug) + '"><td>' + esc(label) + '</td>' + LOAD_WORK.map(col =>
      '<td class="num">' + T(col.tip, loadValue(row[col.field], col.unit)) +
      '</td>').join('') + '</tr>';
  const barRows = rows.concat([{...total, name: null}])
    .map(row => loadRow(row, 'time')).join('');

  /* The toggle above the bar (#39): a view, no write action —
     hence a button with `aria-pressed` and without confirmation. The label
     changes with the state, so you do not have to read off the bar what
     the percentages currently refer to. */
  const idleToggle = '<span class="load-tools">' +
    '<button class="btn load-toggle" onclick="loadToggleIdle()" aria-pressed="' +
    (loadHideIdle ? 'true' : 'false') + '" title="' + esc(tipText('load_hide_idle')) +
    '">' + esc(t(loadHideIdle ? 'load.show_idle' : 'load.hide_idle')) + '</button></span>';
  const workRows = rows.concat([{...total, name: null}]).map(row =>
    workRow(row, 'work', row.name || t('load.total'), row.name || 'total',
            !row.name)).join('');

  /* The work table a second time, per caller (#208): the operator asked
     for 2.2 for the number per API key — RQ, PTK and CTK are the
     numbers by which he grants keys, and they can be measured honestly per caller
     because every answer has exactly one author. The bar on the left
     stays with the node: idle, loading, prefill and decode are states of a
     node over time, and a split of node idle onto a
     caller would exist only as an invented number. Therefore a table here and no
     second bar — the omission is a decision, not a gap.
     `keys_total` stands as the last row below, because the table would otherwise have no
     reference to `total` above and the reader would have to add the rows
     himself; it carries the same `group-start` line as the sum row of the
     node table.
     A server without `keys` gets neither label nor table: the block
     must look exactly as before without the field (#208 is an addition,
     no conversion), an empty heading over an empty table would be
     the worse answer to a server that does not know the field yet.
     The row without key is called `no key` and not `total`: `name: null`
     are the requests over loopback, that is those without caller — they are a
     row like any other, not a sum, and therefore stand at their sorted
     place and without a divider. */
  const keys = ld.keys || [];
  const keyRows = keys.map(row => workRow(row, 'key',
    row.name === null ? t('load.no_key') : row.name,
    row.name === null ? 'nokey' : row.name, false)).join('');
  /* The subline of a table (#240): since the section carries three tables,
     none of them is the section’s title any more — each names in one line
     what it shows. It sits on `.dist-note`, the small print the block
     already uses for the cross-check — an own class would exist only with a
     second rule in the style sheet, and the small print of this block is already
     named. The tooltip carries the source: for a table without a bar,
     "where does this come from?" is the first question, and `load-tokens`/`load-models` are
     the anchors for the measurements — three tables of the same build in one
     block can otherwise be told apart only by their order. */
  const note = (id, tipKey, more) => '<div class="dist-note tip" data-tip="' +
    esc(tipText(tipKey)) + '">' + esc(t(id)) + (more ? ' · ' + more : '') + '</div>';
  /* The span in the subline of every table (#259). It is the chosen
     period, in the same word as its button ("24 h", "7 Tage"); if it starts
     before the data, "data since …" is added — a 30-day view of a three
     day old installation is not broken, it is young, and without the addition
     it would look like data loss. For `reset` the span is the ledger
     itself, thus its own phrasing ("since …"). A server without
     `load.period` gets no span: its block is the one from before, and that
     had none. */
  const spanStart = Number(ld.since || 0);
  const dataSince = Number(ld.data_since || 0);
  const young = dataSince > 0 && spanStart > 0 && dataSince > spanStart + 1;
  const spanNote = period === null ? ''
    : period.token === 'reset'
      ? esc(t('load.since', {t: loadWhen(ld.since || ld.started_at || 0)}))
      : esc(t(period.id)) +
        (young ? ' · ' + esc(t('load.data_since', {t: loadWhen(dataSince)})) : '');
  const withSpan = more => [spanNote, more].filter(Boolean).join(' · ');
  const keyTable = keys.length
    ? note('load.by_token', 'load_by_token', withSpan('')) +
      '<table class="load-work load-tokens">' +
      head('load.th_token',
           LOAD_WORK.map(col => th(col.id, LOAD_UNIT[col.unit], col.tip)).join('')) +
      '<tbody>' + keyRows +
      workRow(ld.keys_total || {}, 'key', t('load.total'), 'total', true) +
      '</tbody></table>'
    : '';

  /* ── The third table: the load per model (#240, ledger since #259) ───────
     The operator asked for 2.1 for a load statistic per model. Until
     #259 the page summed `hosts[].requests_by_model` and
     `hosts[].tokens_by_model` over the 900 s series for it, while the two tables
     above showed the ledger since the last reset: three tables, two
     periods, and the tooltip claimed it was the same. Now RQ,
     tokens **and the rate** read `load.models[]` — the same eight fields as a
     key row, for the same period as the two tables above.
     Since #264 the rate is the **decode rate over the chosen period**
     (`Σ completion_tokens / Σ generation_seconds`), no longer the newest
     5 s bucket of the series: one column, one period. Before, two
     meanings of the same number ("now" here, "over the period" beside it) stood on
     one page, and the reader could not tell them apart.

     The column is called `Tokens` and carries prompt **plus** completion. The ledger
     counts the split per model (the old reasoning "nobody knows" no longer
     applies), but the question of this table is which model carries the load
     — one column, the sum; the two halves stand in the tooltip.

     For the same reason there is no bar here: idle, loading, prefill and
     decode are states of a **node** over time (see the
     key table above), and a split of node time onto a model
     would exist only as an estimate. The rate is the only time statement measured
     per model; it stands as a number there, and its tooltip names the
     sample it comes from.

     Sum over the nodes instead of one row per (model, node): the question of the
     block is which model carries the load, and a model runs on both
     nodes — two rows per model would be two half answers. A model without
     requests in the period gets no row — absent, not 0, the same
     rule as in the distribution. */
  const ledgerModels = Array.isArray(ld.models) ? ld.models : null;
  const fleetHosts = (h && h.hosts) || [];
  const byModel = new Map();
  const modelRow = id => {
    let row = byModel.get(id);
    if (!row) {
      row = {id: id, requests: 0, tokens: 0, completion: 0, generation: 0,
             counted: false};
      byModel.set(id, row);
    }
    return row;
  };
  if (ledgerModels) {
    /* The ledger per model (#259): RQ and the two token halves, already
       summed over the nodes by the server. `requests_without_usage` are requests
       without `usage` — their tokens are unknown and are not estimated,
       so they contribute nothing to `tokens`. `generation_seconds` is the time
       the model actually generated: the denominator of the rate (#264). */
    ledgerModels.forEach(row => {
      const id = row && row.name;
      if (!id) return;
      const n = Number(row.requests || 0);
      if (!(n > 0)) return;                  // absent, not 0
      const r = modelRow(id);
      r.requests = n;
      r.tokens = Number(row.prompt_tokens || 0) + Number(row.completion_tokens || 0);
      r.completion = Number(row.completion_tokens || 0);
      r.generation = Number(row.generation_seconds || 0);
      r.counted = true;
    });
  } else {
    fleetHosts.forEach(host => {
      const reqs = (host && host.requests_by_model) || {};
      Object.keys(reqs).forEach(id => {
        const n = Number(reqs[id] || 0);
        if (!(n > 0)) return;                // absent, not 0
        modelRow(id).requests += n;
      });
    });
    /* `tokens_by_model`, not `work_by_model`: the work series counts only
       embedding and rerank (that is its purpose in the work share), the load table
       lists the chat models and therefore stood at `—` for every one of them. */
    fleetHosts.forEach(host => {
      const tokens = (host && host.tokens_by_model) || {};
      Object.keys(tokens).forEach(id => {
        if (!byModel.has(id)) return;        // only models with requests in the window
        const row = byModel.get(id);
        row.tokens += Number(tokens[id] || 0);
        row.counted = true;                  // a node reported tokens
      });
    });
  }
  /* The rate of this column is the **capacity of the cluster for this
     model** (measured this way since #309): the sum of the `tok/s now` rates the
     distribution prints for the nodes that offer it — `hosts[].series[].total`
     in the newest bucket with a number, read via `modelRates()`, so cell
     and distribution row never show two numbers for the same bucket.

     Until #309 the sum of `tg_tps` per node stood here: the per-request
     decode rate EMA (alpha 0,3), that is "one stream per node, added". Live
     the cell read 58,1, while the two cards reported 83,4 (n = 3) and 61,6
     (n = 2) — the cluster delivered ≈145 tok/s for the model. `tg_tps`
     stays where it belongs (the `tok/s` cell on the model and `÷ n` in the
     distribution): the rate of one thread on a node, good for calibration,
     no capacity mark.

     A `null` rate is **unknown, not 0**: the node measured nothing for this
     model in this bucket (cold node, freshly loaded,
     embedding). It does not enter the sum, and if no node measured,
     `—` stands in the cell — never `0`. A node with n = 0 contributes
     `0.0` instead; the distribution prints a measured zero there too.
     The same rule as everywhere in this table: absent, not null.

     The delivered rate is not lost, it moves into the tooltip: what
     the cluster can do and what it actually delivered in the period are
     two numbers, and the distance between them is the explanation, not a
     mistake. */
  const modelRows = Array.from(byModel.values()).sort((a, b) =>
    (b.tokens - a.tokens) || (b.requests - a.requests) ||
    (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  /* The capacity of a model: `null` when no node in the current bucket
     measured a rate — otherwise the sum and the contributions per node, so
     the tooltip can name them individually. Read is `hosts[].series[].total`
     via `modelRates()` — exactly the number the distribution row prints as
     `tok/s now`, no second reading path. `isNum` and not `Number(x)`:
     `Number(null)` is `0` and would turn "unknown" into a measured
     zero. */
  const capacityOf = id => {
    const entry = id ? ((h && h.models) || []).find(m => m && m.id === id) : null;
    if (!entry) return null;
    const byName = hostsByName(h);
    let sum = 0;
    const parts = [];
    (entry.hosts || []).forEach(x => {
      const rates = modelRates(byName.get(x && x.host), id);
      const rate = rates && isNum(rates.total) ? rates.total : null;
      if (rate === null) return;             // unknown, not 0
      sum += rate;
      parts.push(x.host + ' ' + nf(rate, 1));
    });
    return parts.length ? {sum: sum, parts: parts} : null;
  };
  const modelCapacity = row => {
    const c = capacityOf(row.id);
    return c === null ? '—' : nf(c.sum, 1);
  };
  /* The **delivered** rate in the period (#264), the same computation as before:
     `Σ completion_tokens / Σ generation_seconds` from `load.models[]`. It
     stands now in the tooltip, no longer in the column. Below 30 s generation
     the number is noise (two tokens in 0,02 s), so `—`. */
  const deliveredRate = row => {
    const gen = Number(row.generation || 0);
    if (!(gen >= RATE_FLOOR_S)) return '—';
    return nf(Number(row.completion || 0) / gen, 1);
  };
  /* The cell’s tooltip names both: the capacity with its contributions per
     node, the delivered rate with its sample (requests and seconds) and
     the definition of the column with source. A number without its denominator is
     not verifiable; two numbers without their names would be two strangers. */
  const capacityTip = row => {
    const c = capacityOf(row.id);
    const cap = c === null ? '—' :
      nf(c.sum, 1) + (c.parts.length ? ' — ' + c.parts.join(' · ') : '');
    return t('load.th_capacity') + ' ' + cap + '\n' +
      t('load.th_rate') + ' ' + deliveredRate(row) + ' · ' +
      t('load.rate_sample', {n: nf(Number(row.requests || 0)),
                             t: loadDur(row.generation || 0)}) + '\n' +
      tipText('load_capacity');
  };
  /* The tokens column is prompt **plus** completion (#259); the two tables
     above show the same two halves separately. Whoever compares the sum rows
     sees the gap (exactly the CTK column) and takes it for a
     calculation error — therefore the cell’s tooltip names the split the
     number comes from: `PTK 4.671,59 + CTK 30,13 = 4.701,72 Mtok`. The two abbreviations
     are those of the neighbouring tables (`load.prompt_tokens` / `load.completion_tokens`,
     present in all 16 catalogs) — no new id, no second number. The
     row carries `tokens` (sum) and `completion`; `prompt` is the difference. */
  const tokenSplit = row => {
    const total = Number(row.tokens || 0);
    const completion = Number(row.completion || 0);
    const prompt = Math.max(0, total - completion);
    return t('load.prompt_tokens') + ' ' + loadValue(prompt, 'mtok') + ' + ' +
           t('load.completion_tokens') + ' ' + loadValue(completion, 'mtok') + ' = ' +
           loadValue(total, 'mtok') + ' Mtok';
  };
  const tokenTip = row => row.counted
    ? tokenSplit(row) + '\n' + tipText('load_tokens')
    : tipText('load_tokens');
  const tokenCell = row =>
    '<td class="num tip" data-tip="' + esc(tokenTip(row)) + '">' +
    (row.counted ? loadValue(row.tokens, 'mtok') : '—') + '</td>';
  const modelCells = row =>
    '<td class="num">' + T('load_requests_model', loadValue(row.requests, 'n')) + '</td>' +
    tokenCell(row) +
    /* #345: `Σ tok/s` is the current 5-s bucket — a now value, so the cell
       carries the neutral band like `geladen/running/threads` in #models. */
    '<td class="num tip now both" data-tip="' + esc(capacityTip(row)) + '">' +
    modelCapacity(row) + '</td>';
  /* The sum row: RQ and tokens are sums of the rows (like `keys_total`
     above the key table). The **capacity** is no sum over rows:
     two models share the same nodes, adding their rates would
     claim a throughput the machines do not deliver at the same time.
     The cell of the sum row therefore stands at `—` (`row.id` is missing, so
     `capacityOf` finds no model); the delivered rate of the period stands
     in its tooltip. */
  const modelTotal = modelRows.reduce((a, row) => ({
    requests: a.requests + row.requests,
    tokens: a.tokens + (row.counted ? row.tokens : 0),
    completion: a.completion + (row.counted ? row.completion : 0),
    generation: a.generation + (row.counted ? row.generation : 0),
    counted: a.counted || row.counted,
  }), {requests: 0, tokens: 0, completion: 0, generation: 0, counted: false});
  /* The sum row is `load.models_total` — the number the server already
     added, like `keys_total` above the key table. It carries
     `completion_tokens` and `generation_seconds` as column sums, thus
     the same quotient from the same rows. Without `models_total` it stays
     at the sum of the rows. */
  const modelsTotal = (ld.models_total && typeof ld.models_total === 'object' &&
                       ld.models_total.requests !== undefined) ? ld.models_total : null;
  if (modelsTotal) {
    modelTotal.requests = Number(modelsTotal.requests || 0);
    modelTotal.tokens = Number(modelsTotal.prompt_tokens || 0) +
                        Number(modelsTotal.completion_tokens || 0);
    modelTotal.completion = Number(modelsTotal.completion_tokens || 0);
    modelTotal.generation = Number(modelsTotal.generation_seconds || 0);
    modelTotal.counted = true;
  }
  const modelTable = modelRows.length
    ? note('load.by_model', 'load_by_model', withSpan('')) +
      '<table class="load-work load-models">' +
      head('load.th_model', [
        th('load.requests', LOAD_UNIT.n, 'load_requests_model'),
        th('load.tokens', t('load.prompt_tokens') + '+' + t('load.completion_tokens') +
           ' · ' + LOAD_UNIT.mtok, 'load_tokens'),
        th('load.th_capacity', '', 'load_capacity', true, 'now both'),
      ].join(''), '200px') +
      '<tbody>' + modelRows.map(row =>
        '<tr data-key="model-' + esc(row.id) + '"><td title="' + esc(row.id) + '">' +
        esc(row.id) + '</td>' + modelCells(row) + '</tr>').join('') +
      '<tr class="group-start" data-key="model-total"><td>' + esc(t('load.total')) +
      '</td><td class="num">' + T('load_requests_model', loadValue(modelTotal.requests, 'n')) +
      '</td>' + tokenCell(modelTotal) +
      '<td class="num tip now both" data-tip="' + esc(capacityTip(modelTotal)) + '">' +
      modelCapacity(modelTotal) + '</td></tr>' +
      '</tbody></table>'
    : '';

  /* ── The fourth block: the fleet’s own counters (#265) ────────────────────
     Until #265 these eight numbers stood as a strip at the end of §1 and read
     `/stats`: process uptime next to cards whose numbers apply to a window.
     Here they answer for the same period as the three tables
     above, from `load.fleet` — the server copies `requests` and `errors` from
     `load.total`, so this row and the sum row of the same page do not show
     two numbers for one thing.

     Eight tiles instead of one table row, and that is measured, not
     taste: a table with nine columns (`Flotte` + eight numbers) divides at
     1440 px 1327 px onto nine cells, that is 154 px per number. The longest
     **unbreakable** heading of the sixteen catalogs is the Russian
     `Перепривязка` at 147 px (measured in the header font, with tracking); with
     the cell padding it needs 159 px. Eight columns would need 1368 px, that
     is 41 px more than the page gives — a header cell would run into the
     neighbouring column (the class of errors from #53) or the table would get at 1440
     a horizontal bar. A tile carries its label above the number and
     may wrap; `auto-fit minmax(280px,1fr)` gives it 332 px at 1440 px
     (four per row), two at 900 px and one on the phone — in every one of the
     sixteen languages without overflow and without a bar.
     It is also the shape the strip already had (label on top, number
     below): the operator’s reading habit carries over, only the period is
     new. The typography stays that of the block — label in `th-main` manner
     (12 px, uppercase, tracked), number right-aligned and tabular. */
  const fleetRow = (ld.fleet && typeof ld.fleet === 'object') ? ld.fleet : null;
  const fleetBlock = fleetRow
    ? '<div class="load-fleet-block">' +
      note('load.by_fleet', 'load_by_fleet', withSpan('')) +
      '<div class="fleet-counters">' +
      FLEET_COLS.map(col =>
        '<div class="fc tip" data-tip="' + esc(tipText(col.tip)) + '">' +
        '<span class="fc-lbl">' + esc(t(col.id)) + '</span>' +
        '<span class="fc-val num">' + loadValue(fleetRow[col.field], 'n') + '</span>' +
        '</div>').join('') +
      '</div></div>'
    : '';

  /* `since` carries both: the start of the window and its length. Two numbers
     in one sentence instead of a second label that does not exist in eight languages.
     Since #259 the length is the chosen period — the same number
     that stands in the sublines of the three tables. */
  const since = loadWhen(ld.since || ld.started_at || 0) + ' · ' +
                loadSpanDur(ld.window_seconds);
  const noUsage = Number(total.requests_without_usage || 0);

  /* The cross-check: the label of the three numbers once on top, below it per
     node a triple and the sum. The same words as the column headers
     above — they are the same three quantities. */
  const cross = ld.cross || {};
  const crossRows = cross.hosts || [];
  const triple = row => nf(row.requests) + ' · ' + loadDur(row.prefill_seconds) +
    ' · ' + loadDur(row.generation_seconds);
  /* The cross-check (#268): the nodes’ own SQLite, for the period they
     can also answer. The node knows `today`, `7d` and `30d` and
     answers everything else with 422; `today` begins at midnight and is
     neither rolling nor the reset instant. Only `7d` and `30d` are therefore
     the same period as the block — everything else gets a sentence instead of
     a number that looks like the block’s counter (#268).

     The third answer (#269): the node has the span, the book does not.
     `data_since` lies in the window — the buckets began when the feature
     came, and a reset shifts `data_since` without touching the node’s database.
     Then the node counts 168 h and the block 4,2 h. The sentence names
     both numbers and says that the gap is missing history and not
     traffic past RIPPLE; `cross_book` and `cross_same_span` do not stand
     in this state, because both invite comparison. */
  const crossTable = crossRows.length
    ? [t('load.requests'), t('load.prefill_s'), t('load.decode_s')]
        .map(word => esc(word)).join(' · ') + '<br>' +
      crossRows.map(r => esc(r.name) + ' ' + triple(r)).join('   ·   ') +
      '   ·   ' + esc(t('load.total')) + ' ' + triple(cross.total || {})
    : '';
  const crossLine = cross.reason === 'ledger_shorter'
    ? '<div class="dist-note"' +
      (cross.error ? ' title="' + esc(cross.error) + '"' : '') + '>' +
      esc(t('load.cross_ledger_shorter', {
        range: cross.range,
        since: loadWhen(ld.data_since || 0),
        covered: loadSpanDur(cross.coverage_seconds),
        window: loadSpanDur(cross.window_seconds)})) +
      (crossTable ? '<br>' + crossTable : '') + '</div>'
    : cross.comparable === false
      ? '<div class="dist-note tip" data-tip="' + esc(tipText('load_cross')) + '"' +
        (cross.error ? ' title="' + esc(cross.error) + '"' : '') + '>' +
        esc(t('load.cross_no_range')) + '</div>'
      : crossRows.length
        ? '<div class="dist-note tip" data-tip="' + esc(tipText('load_cross')) + '"' +
          (cross.error ? ' title="' + esc(cross.error) + '"' : '') + '>' +
          esc(t('load.cross', {range: cross.range})) + ' — ' +
          esc(t('load.cross_book')) + ' · ' + esc(t('load.cross_same_span')) + '<br>' +
          crossTable + '</div>'
        : '';

  /* The bar across the full width, the three tables as a **row of
     equals** below (#240, rebuilt 08.12.2026). Before they stood
     stacked in a narrow right column beside a 135 px high bar:
     590 px of nothing on the left, 723 px of table on the right. The three tables cut
     the same load three ways — node, key, model —, so they stand
     side by side and not one behind the other; the bar is a time series and
     wants the width the column used to take from it. */
  /* The period toggle (#259) stands at the head of §2 since #343, no
     longer here: the choice applies to §2 and 2.1, so it sticks above both (see
     `renderPeriodBar`). 2.1 keeps only the span in its sublines. */

  return `
    <div class="load-split">
      <div class="load-main">
        <div class="loadbars">${barRows}</div>
        <div class="load-legendrow">${loadLegend()}${idleToggle}</div>
      </div>
      <div class="load-side">
        <div class="load-tbl">
          ${note('load.by_host', 'load_by_host', withSpan(''))}
          <table class="load-work">
            ${head('dist.th_node', LOAD_WORK.map(col => th(col.id, LOAD_UNIT[col.unit], col.tip)).join(''))}
            <tbody>${workRows}</tbody>
          </table>
        </div>
        ${keyTable ? '<div class="load-tbl">' + keyTable + '</div>' : ''}
        ${modelTable ? '<div class="load-tbl">' + modelTable + '</div>' : ''}
      </div>
    </div>
    ${fleetBlock}
    <div class="log-foot">
      <span>${T('load_since', esc(t('load.since', {t: since})))}</span>
      ${noUsage > 0 ? '<span>' + T('load_no_usage',
        esc(t('load.no_usage', {n: nf(noUsage)}))) + '</span>' : ''}
      <span style="margin-left:auto">${resetBtn}</span>
    </div>
    ${why}${trouble}
    ${crossLine}`;
}

/* The confirmation before the reset (#270): the button sits at the right end of the
   footer, one line under the period toggle, and a click meant for the
   period hits it. The sentence names what disappears, with the numbers
   that already stand in the block — `nf`, `loadValue` and `loadSpanDur` are the same
   formatters as in the tables and in the footer, no second spelling
   for the same quantity. An empty ledger gets the other sentence: there is
   nothing to lose, only the start of the window shifts. */
const loadResetAsk = ld => {
  const total = (ld && ld.total) || {};
  const since = loadWhen((ld && (ld.since || ld.data_since)) ||
                         (ld && ld.started_at) || 0);
  if (!(Number(total.requests || 0) > 0)) {
    return t('load.reset_confirm_empty', {since: since});
  }
  return t('load.reset_confirm', {
    requests: nf(total.requests),
    prompt: loadValue(total.prompt_tokens, 'mtok'),
    completion: loadValue(total.completion_tokens, 'mtok'),
    span: loadSpanDur(ld.window_seconds),
    since: since,
  });
};

/* Without a key the button says why; with a key it asks first and then sets
   the count to zero and reads it again at once — otherwise for up to
   two seconds the old numbers would stand under the new `since`. A "no" leaves
   the page as it was: no spinner, no reread, no message. */
async function loadReset() {
  if (loadBusy) return;
  if (!adminKey()) { loadError = keyHelp(); repaintLoad(); return; }
  if (!window.confirm(loadResetAsk(last && last.h && last.h.load))) return;
  loadBusy = true;
  loadError = '';
  repaintLoad();
  try {
    await adminApi('POST', '/admin/stats/reset');
    await tick();
  } catch (e) {
    loadError = e.status === 401 ? keyHelp() : e.message;
  } finally {
    loadBusy = false;
    repaintLoad();
  }
}

const repaintLoad = () => { if (last) apply('load', renderLoad(last.h)); };

/* The idle toggle: no server call, only a new drawing with a different
   computation window. */
function loadToggleIdle() { loadHideIdle = !loadHideIdle; repaintLoad(); }

/* The period toggle (#259): view, no write action. It remembers
   the choice and reads the block again — the numbers come from the server, so
   a tick and no conversion in the browser. An unknown token is
   rejected: the server answers it with 400, and a 400 in the 2 s tick
   would be a broken page. */
function loadSetPeriod(period) {
  if (loadPeriodTokens().indexOf(period) < 0) return;
  loadPeriod = period;
  distIdleOpen = false;
  try { localStorage.setItem(LOAD_PERIOD_KEY, period); } catch (e) { /* privater Modus */ }
  tick();
}

/* The same state without drawing — for measurements that want to check the block as a
   string (the same role as `setDim`). */
const loadSetHideIdle = value => { loadHideIdle = !!value; };

/* ── 4 Decisions ─────────────────────────────────────────────────────────── */
/* The filter state (issue #101) is module scope, not DOM: the bar itself lives
   in the shell above `#log`, so the 2 s patch of the log cannot reach the field
   the operator is typing in. `logSetFilter` is the only writer; `renderLog`
   reads it. */
const logFilter = {sid: '', reason: '', host: ''};

/* The short form of a thread key for the narrow column. `sid:` comes off, the
   family marker (`gwk_`, `local-`) stays whole, the id is cut to eight
   characters — and a `#<fp8>` suffix survives untouched, because it is what
   tells two work units of one conversation apart (#92). A key without a marker
   is cut to twelve. The full key stays in `title` and in the tooltip. */
function logShortSid(value) {
  if (value === null || value === undefined || value === '') return '—';
  let key = String(value);
  if (key.slice(0, 4).toLowerCase() === 'sid:') key = key.slice(4);
  const unit = key.indexOf('#');
  const family = unit >= 0 ? key.slice(0, unit) : key;
  const suffix = unit >= 0 ? key.slice(unit) : '';
  /* A marker longer than six characters is not a marker: a Hermes sid is
     `20261117_150500_…`, and keeping that whole would make the cell wider than
     the column it exists for. */
  const found = /^([A-Za-z0-9]+[_-])/.exec(family);
  const head = found && found[1].length <= 6 ? found[1] : '';
  return head + family.slice(head.length, head.length + (head ? 8 : 12)) + suffix;
}

/* One row against the three filters: a substring on the raw `thread` value
   (typing `sid:` or a fragment of the id both work, case-insensitively), an
   exact match on the reason token and on the host name. */
function logMatch(x) {
  const sid = logFilter.sid.trim().toLowerCase();
  if (sid) {
    const raw = x.thread === null || x.thread === undefined ? '' : String(x.thread);
    if (raw.toLowerCase().indexOf(sid) === -1) return false;
  }
  if (logFilter.reason && x.reason !== logFilter.reason) return false;
  if (logFilter.host && (x.host || '') !== logFilter.host) return false;
  return true;
}

/* The single writer of `logFilter`: set, then repaint the one container below
   the bar. `patch` is partial, so a keystroke in the sid field leaves the two
   selects alone. */
function logSetFilter(patch) {
  if (patch && typeof patch === 'object') {
    if ('sid' in patch) logFilter.sid = patch.sid === null || patch.sid === undefined ? '' : String(patch.sid);
    if ('reason' in patch) logFilter.reason = patch.reason ? String(patch.reason) : '';
    if ('host' in patch) logFilter.host = patch.host ? String(patch.host) : '';
  }
  if (last) apply('log', renderLog(last.s));
  return logFilter;
}

/* The two selects offer what the ring buffer actually holds — the reason tokens
   and the host names of the payload, plus the "all" option the shell carries.
   The list is rewritten only when it changes: a rebuild while the dropdown is
   open would close it, and the 2 s tick must not do that. A chosen value that
   left the buffer stays as its own option, so the select keeps saying which
   filter is in force. */
function fillLogSelect(id, field, values) {
  const el = $(id);
  if (!el) return;
  const seen = {};
  const list = [];
  for (const v of values) {
    if (v === null || v === undefined || v === '' || seen[v]) continue;
    seen[v] = 1;
    list.push(String(v));
  }
  list.sort();
  const chosen = logFilter[field];
  if (chosen && list.indexOf(chosen) === -1) list.push(chosen);
  const shape = lang + '\u0000' + list.join('\u0000');
  if (el.__shape === shape) { el.value = chosen; return; }
  el.__shape = shape;
  el.innerHTML = '<option value="">' + esc(t('log.filter_all')) + '</option>' +
    list.map(v => '<option value="' + esc(v) + '">' + esc(v) + '</option>').join('');
  el.value = chosen;
}

function fillLogFilters(s) {
  const rows = (s && s.decisions) || [];
  fillLogSelect('logFilterReason', 'reason', rows.map(x => x.reason));
  fillLogSelect('logFilterHost', 'host', rows.map(x => x.host));
}

function renderLog(s) {
  const all = s.decisions || [];
  /* Newest first (issue #101). `decisions` is the payload's array, oldest
     first, and it is the same object the page keeps for the next re-render —
     so the reversal happens on a copy. Everything below describes the rows the
     filter left visible; `all.length` is the ring buffer they come from. */
  const d = all.slice().reverse().filter(logMatch);
  const max = Math.max(...d.map(x => x.duration_ms || 0), 1);
  const durs = d.map(x => x.duration_ms).filter(v => typeof v === 'number').sort((a, b) => a - b);
  const med = durs.length ? durs[Math.floor(durs.length / 2)] : null;
  const p90 = durs.length ? durs[Math.min(durs.length - 1, Math.floor(durs.length * 0.9))] : null;
  const bad = d.filter(x => x.status >= 400).length;

  const rows = d.map(x => {
    const cls = x.status >= 500 ? 'bad' : (x.status >= 400 ? 'warn' : '');
    /* The reason is a token (`thread`, `rebind`, …) and stays as a token;
       `reason.<token>` explains it. An unknown token falls back to
       itself. */
    const whyId = 'reason.' + x.reason;
    const why = t(whyId) === whyId ? x.reason : t(whyId);
    /* `data-label` on every cell (#134): below 700 px the row stands as a
       block, the header is then gone — every value carries its label
       itself, from the same catalog as `thead` (`log.th_*`), no new ids.
       The time is `log.th_time`, not the subline `th_time_sub`
       ("local time"): in the block "Zeit" is the label that carries. */
    return `<tr data-key="${esc([x.time, x.model, x.host, x.reason, x.duration_ms, x.status, x.thread].join('|'))}">
      <td class="t num" data-label="${esc(t('log.th_time'))}">${T('d_time', esc(logTime(x)))}</td>
      <td class="m" data-label="${esc(t('log.th_model'))}" title="${esc(x.model)}">${T('d_model', esc(x.model))}</td>
      <td class="sid" data-label="${esc(t('log.th_sid'))}" title="${esc(x.thread || '—')}" data-tip="${esc((x.thread || '—') + '  ' + t('common.source') + ': /stats → decisions[].thread')}">${esc(logShortSid(x.thread))}</td>
      <td data-label="${esc(t('log.th_node'))}">${T('d_host', esc(x.host || '—'))}</td>
      <td data-label="${esc(t('log.th_reason'))}"><span class="chip" data-tip="${esc(t('log.reason_tip', {why: why}) + '  ' + t('common.source') + ': /stats → decisions[].reason')}">${esc(x.reason)}</span></td>
      <td class="num" data-label="${esc(t('log.th_prompt'))}">${T('d_prompt', nf(x.prompt_chars))}</td>
      <td class="num" data-label="${esc(t('log.th_dur'))}"><div class="dur">${T('d_dur', nf(x.duration_ms, 1))}
        ${T('d_bar', '<span class="dur-track"><i style="width:' + ((x.duration_ms || 0) / max * 100).toFixed(0) + '%"></i></span>')}
      </div></td>
      <td class="num" data-label="${esc(t('log.th_status'))}"><span class="st ${cls}">${T('d_status', nf(x.status))}</span></td>
    </tr>`;
  }).join('');

  /* Measured maxima across the sixteen catalogs: Greek needs 92 px for
     "Κατάσταση" — the column was 74 px and the panel answered with a horizontal
     scrollbar (#53) — 81 for the prompt length, Russian 126 for the duration.
     The widths live in `dashboard.css` as `col.c-*` since #101: the eighth
     column (sid) needs a narrower raster at 741 px, and an inline width cannot
     be overridden by the media query that does it. */
  const body = d.length ? rows : `<tr class="log-none"><td colspan="8">${esc(t('log.filter_none'))}</td></tr>`;
  return `
    <table>
      <colgroup>
        <col class="c-time"><col class="c-model"><col class="c-sid"><col class="c-node">
        <col class="c-reason"><col class="c-prompt"><col class="c-dur"><col class="c-status">
      </colgroup>
      <thead>
        <tr>
          <th><span class="th-main">${esc(t('log.th_time'))}</span><span class="th-sub">${esc(t('log.th_time_sub'))}</span></th>
          <th><span class="th-main">${esc(t('log.th_model'))}</span></th>
          <th><span class="th-main">${esc(t('log.th_sid'))}</span></th>
          <th><span class="th-main">${esc(t('log.th_node'))}</span></th>
          <th><span class="th-main">${esc(t('log.th_reason'))}</span><span class="th-sub">${esc(t('log.th_reason_sub'))}</span></th>
          <th class="num"><span class="th-main">${esc(t('log.th_prompt'))}</span><span class="th-sub">${esc(t('log.th_prompt_sub'))}</span></th>
          <th class="num"><span class="th-main">${esc(t('log.th_dur'))}</span><span class="th-sub">${esc(t('log.th_dur_sub'))}</span></th>
          <th class="num"><span class="th-main">${esc(t('log.th_status'))}</span></th>
        </tr>
      </thead>
      <tbody>${body}</tbody>
    </table>
    <div class="log-foot">
      <span>${T('d_count', '<b>' + nf(d.length) + '</b>')} ${esc(t('log.count_suffix'))} · ${esc(t('fleet.of'))} ${T('d_count', nf(all.length))}</span>
      <span>${esc(t('log.median'))} ${T('d_med', '<b>' + nf(med, 1) + ' ms</b>')}</span>
      <span>${esc(t('log.p90'))} ${T('d_med', '<b>' + nf(p90, 1) + ' ms</b>')}</span>
      <span>${T('d_status', '<b>' + nf(bad) + '</b>')} ${esc(t('log.error_suffix'))}</span>
      <span>${esc(t('log.oldest'))} ${T('d_time', esc(d.length ? logTime(d[d.length - 1]) : '—'))} ${esc(t('log.newest'))} ${T('d_time', esc(d.length ? logTime(d[0]) : '—'))}</span>
    </div>`;
}

/* ── Parameter: value in effect, where it comes from, reset per row (#78) ─── */
/* The block used to be a list of what is in force and said so in its own words:
   "changing them means: edit the configuration file and restart". That is right
   for identity and transport and wrong for routing policy. Since #78 the table
   carries three columns behind its two labels — the value in effect, where it
   comes from (`config.yaml` or `set at the page`) and a reset control per row —
   and the policy paths the server lists in `editable` are fields.

   The origin is derived, never hardcoded: a row whose dotted path is in
   `overrides` was set at the page, everything else comes from the file. A
   backend that sends neither key (an older one) gets the table of before: no
   third column, no field, no reset, no error. */

/* `hosts.*.weight` covers every host row, `affinity.ttl_seconds` is one path. */
function paramsPattern(pattern, path) {
  const a = String(pattern).split('.');
  const b = String(path).split('.');
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) if (a[i] !== '*' && a[i] !== b[i]) return false;
  return true;
}

const paramsEditable = (path, editable) =>
  !!path && (editable || []).some(p => paramsPattern(p, path));

/* The subset of `editable` whose value may be `null` (#204). Same pattern
   grammar, same defensiveness: a backend that does not send `nullable` (an
   older one) makes every path non-nullable, and the table renders exactly as
   before — an em dash where the value is missing, no empty field. */
const paramsNullable = (path, nullable) =>
  !!path && (nullable || []).some(p => paramsPattern(p, path));

const paramsOverridden = (overrides, path) =>
  !!path && !!overrides && Object.prototype.hasOwnProperty.call(overrides, path);

/* The number the operator typed, read the way the page writes it: `0,9` on the
   German page and `0.9` on the English one are the same value, `1.800` and
   `1,800` the same thousand. The decimal mark comes from the formatter the
   cells use, not from a second list of locales. */
const paramsDecimal = () => (nf(1.5, 1).indexOf(',') === -1 ? '.' : ',');

function paramsRead(text, kind) {
  const raw = String(text === null || text === undefined ? '' : text).trim();
  if (kind === 'bool') return raw === 'true' || raw === 'on';
  let s = raw.replace(/[\s\u00a0\u202f\u2009']/g, '');
  if (paramsDecimal() === ',') s = s.replace(/\./g, '').replace(',', '.');
  else s = s.replace(/,/g, '');
  return s === '' ? NaN : Number(s);
}

/* The loader's own message, verbatim: a 400 answers `{"error": "invalid_value",
   "path": …, "message": …}` — the sentence is the field's, not ours. */
function paramsMessage(e) {
  const d = (e && e.data) || {};
  if (typeof d.message === 'string' && d.message) return d.message;
  if (d.error && typeof d.error.message === 'string' && d.error.message) return d.error.message;
  return (e && e.message) || '';
}

/* The last refusal, per path: it is drawn next to the field it belongs to and
   survives the 2 s patch until the next write. */
let paramsErr = null;

/* The scope cell carries the node strip on the left (#131): in the fleet card
   it stands at the card edge, here in the text flow before the name. Both row kinds
   get the same 6 px slot — a node row the strip, `global`,
   `placement`, `affinity` & Co. an empty slot of the same width. Without the
   empty slot the text of the non-node rows would jump by exactly this width,
   and the column would no longer be a column. The strip is
   `aria-hidden` and carries no text: it is a mark, not an answer — you read the
   name beside it. */
function paramsSlot(host) {
  return host ? hostStripe(host) : '<i class="pslot" aria-hidden="true"></i>';
}

/* One row: scope · parameter · value in effect · origin · reset. The `data-key`
   carries the value and the origin, so the reconciler replaces a row whose
   number changed on the server and leaves a row alone while the operator is
   typing in it. */
function paramsRow(scope, label, value, o) {
  const path = o.path || '';
  const tip = esc(o.keyed ? t('params.edit_tip') : keyHelp());
  const lock = o.keyed ? '' : ' disabled';
  /* An explicit `null` on a nullable path is *off*, and `fmtNum(null)` would
     draw `—` — the field would open on a dash that is not a value. It opens
     empty instead and says `off` as its placeholder. `data-nullable` marks the
     *path*, never the current value: without it on a row that carries a number,
     a set mark could be typed but never cleared back to off — the one-way knob
     this issue is about, only in the other direction. */
  const off = !!o.nullable && (o.raw === null || o.raw === undefined);
  let cell = esc(value);
  if (o.edit) {
    const words = o.words || ['common.yes', 'common.no'];
    const field = o.kind === 'bool'
      ? '<select class="pedit" data-path="' + esc(path) + '" data-kind="bool"' +
        ' aria-label="' + esc(label) + '" data-tip="' + tip + '"' + lock + '>' +
        '<option value="true"' + (o.raw ? ' selected' : '') + '>' + esc(t(words[0])) + '</option>' +
        '<option value="false"' + (o.raw ? '' : ' selected') + '>' + esc(t(words[1])) + '</option>' +
        '</select>'
      : '<input class="pedit" type="text" inputmode="decimal" autocomplete="off"' +
        ' spellcheck="false" data-path="' + esc(path) + '" data-kind="num"' +
        ' aria-label="' + esc(label) + '" data-tip="' + tip + '"' +
        ' value="' + (off ? '' : esc(fmtNum(o.raw))) + '"' +
        (off ? ' placeholder="' + esc(t('common.off')) + '"' : '') +
        (o.nullable ? ' data-nullable="1"' : '') +
        lock + '>';
    cell = '<span class="pval">' + cell + '</span> ' + field;
  }
  if (o.why) cell += '<span class="pwhy">' + esc(o.why) + '</span>';
  if (paramsErr && paramsErr.path === path) {
    cell += '<span class="perr">' + esc(paramsErr.message) + '</span>';
  }

  const src = o.over
    ? '<span class="psrc page" data-tip="' + esc(t('params.src_page_tip')) + '">' +
      esc(t('params.src_page')) + '</span>'
    : '<span class="psrc">' + esc(t('params.src_file')) + '</span>';

  const reset = o.over
    ? '<button class="btn pbtn" type="button" data-path="' + esc(path) + '"' +
      ' data-tip="' + esc(t('params.reset_tip', {path: path})) + '"' + lock + '>' +
      esc(t('params.reset')) + '</button>'
    : '';

  const key = (path || String(label)) + '|' + String(o.raw) + '|' + (o.over ? 'page' : 'file');
  /* `data-label` on every cell (#134): below 700 px the row is a block,
     and the column header that would have explained the value is gone. Every
     cell carries its label itself — the same words as `thead`, from
     the same catalog, no new ids. The classes (`pname`, `pv`, `ps`, `pr`)
     are the handle by which the block styling shapes the rows. */
  return '<tr data-key="' + esc(key) + '">' +
         '<td class="pscope" data-label="' + esc(t('params.th_scope')) + '">' +
         paramsSlot(o.host) + esc(scope) + '</td>' +
         '<td class="pname" data-label="' + esc(t('params.th_param')) + '">' +
           (o.help ? '<span class="tip" data-tip="' + esc(o.help) + '">' + esc(label) + '</span>'
                   : esc(label)) +
         '</td>' +
         '<td class="pv" data-label="' + esc(t('params.th_value')) + '">' + cell + '</td>' +
         '<td class="ps" data-label="' + esc(t('params.th_source')) + '">' + src + '</td>' +
         '<td class="pr" data-label="' + esc(t('params.th_reset')) + '">' + reset + '</td></tr>';
}

function paramsTableLive(c, overrides, editable, nullable) {
  const rows = [];
  const keyed = !!adminKey();
  const onoff = b => b ? t('common.on') : t('common.off');
  const yesno = b => b ? t('common.yes') : t('common.no');
  /* The explanatory sentence comes from the config schema (`GET /config → help`,
     #139): there it stands beside the field it describes, and cannot silently
     become wrong when a field is renamed. Host paths carry the
     node name, the table lists them with `*` — hence the second lookup. */
  const helpMap = c.help || {};
  /* The sentence for a row (#144): first the catalog (`params.help.<path>`,
     for node rows `params.help.hosts.*.<field>`), then the English text that
     `/config` sends along with the schema. The fallback is the reason the
     sentences are translatable at all: a field that has an explanation in the schema
     stands explained even when this language does not yet
     know the sentence — and a new field cannot ship without a sentence. */
  const helpOf = path => {
    if (!path) return '';
    const wild = String(path).replace(/^hosts\.[^.]+\./, 'hosts.*.');
    const key = helpMap[path] !== undefined ? path
      : (helpMap[wild] !== undefined ? wild : '');
    if (!key) return '';
    return tOr('params.help.' + key, helpMap[key]);
  };
  const add = (scope, label, value, opts) => {
    const o = Object.assign({keyed: keyed}, opts || {});
    o.help = helpOf(o.path);
    /* Both derived from the two keys the server sends, never hardcoded: a row
       is a field when its path matches an `editable` pattern, and it was set at
       the page when its path is in `overrides`. */
    o.edit = paramsEditable(o.path, editable);
    o.over = paramsOverridden(overrides, o.path);
    /* `null` is a value, not a missing one, only where the server says so
       (#204). An older backend sends no `nullable`, and every row keeps the
       formatting it had. */
    o.nullable = paramsNullable(o.path, nullable);
    rows.push(paramsRow(scope, label, value, o));
  };

  /* Restart-bound: identity and transport. Shown with the reason instead of an
     input — the page cannot change them without dropping every in-flight
     request, so it says so rather than pretending. */
  const restart = t('params.restart_bound');

  add('global', t('params.file'), c.source || '—');
  add('global', t('params.listen'), c.listen, {path: 'listen', why: restart});
  add('global', t('params.log_level'), (c.log_level || '—') + ' · ' + (c.log_file || '—'),
      {path: 'log_level', why: restart});

  const p = c.placement || {};
  add('placement', 'binding strategy', p.binding_strategy, {path: 'placement.binding_strategy'});
  add('placement', 'balance_abs_threshold', fmtNum(p.balance_abs_threshold),
      {path: 'placement.balance_abs_threshold', kind: 'num', raw: p.balance_abs_threshold});
  add('placement', 'balance_rel_threshold', fmtNum(p.balance_rel_threshold),
      {path: 'placement.balance_rel_threshold', kind: 'num', raw: p.balance_rel_threshold});
  const rb = p.rebind || {};
  add('placement', t('params.rebind'), onoff(rb.enabled),
      {path: 'placement.rebind.enabled', kind: 'bool', raw: !!rb.enabled,
       words: ['common.on', 'common.off']});
  add('placement', 'rebind.max_per_hour', fmtNum(rb.max_per_hour) + '/h',
      {path: 'placement.rebind.max_per_hour', kind: 'num', raw: rb.max_per_hour});
  add('placement', 'rebind.safety_factor', '≥ ' + fmtNum(rb.safety_factor) + '×',
      {path: 'placement.rebind.safety_factor', kind: 'num', raw: rb.safety_factor});
  add('placement', 'rebind.per_thread_cooldown_seconds',
      fmtNum(rb.per_thread_cooldown_seconds) + ' s',
      {path: 'placement.rebind.per_thread_cooldown_seconds', kind: 'num',
       raw: rb.per_thread_cooldown_seconds});
  add('placement', t('params.idle_decay'),
      (p.thread_decay_seconds === undefined ? '—' : t('params.quadratic', {v: fmtNum(p.thread_decay_seconds)})),
      {path: 'placement.thread_decay_seconds'});

  const L = p.loading || {};
  add('placement', 'loading',
      onoff(L.enabled !== false) +
      ' · safety ×' + fmtNum(L.safety_factor) +
      ' · max ' + fmtNum(L.max_seconds) + ' s' +
      ' · ' + t('params.samples_per_node', {n: fmtNum(L.samples)}) +
      ' · calibration_file ' + (L.calibration_file || '—'));
  add('placement', 'flap_guard_failures',
      t('params.flap', {n: p.flap_guard_failures === null || p.flap_guard_failures === undefined
                             ? '—' : fmtNum(p.flap_guard_failures)}),
      {path: 'placement.flap_guard_failures'});

  const a = c.affinity || {};
  add('affinity', t('params.session_header'), a.header, {path: 'affinity.header', why: restart});
  add('affinity', t('params.ttl'),
      t('params.ttl_minutes', {v: fmtNum(a.ttl_seconds), m: fmtNum(Math.round(a.ttl_seconds / 60))}),
      {path: 'affinity.ttl_seconds', kind: 'num', raw: a.ttl_seconds});
  add('affinity', t('params.batch_ttl'),
      (a.batch_ttl_seconds === undefined ? '—' : fmtNum(a.batch_ttl_seconds) + ' s'),
      {path: 'affinity.batch_ttl_seconds'});
  add('affinity', t('params.prompt_tokens'), fmtNum(a.min_prompt_tokens),
      {path: 'affinity.min_prompt_tokens'});
  add('affinity', t('params.prefix_match_label'),
      t('params.prefix_match', {ratio: fmtNum(a.match_threshold), chars: fmtNum(a.prefix_chars)}),
      {path: 'affinity.match_threshold', kind: 'num', raw: a.match_threshold});
  add('affinity', t('params.ephemeral'), fmtNum(a.ephemeral_window_seconds) + ' s',
      {path: 'affinity.ephemeral_window_seconds', kind: 'num', raw: a.ephemeral_window_seconds});

  const d = c.discovery || {};
  add('discovery', t('params.interval'),
      fmtNum(d.interval_seconds) + ' s / ' + fmtNum(d.timeout_seconds) + ' s',
      {path: 'discovery.interval_seconds'});
  add('discovery', 'unhealthy after (legacy)',
      t('params.unhealthy_after', {n: fmtNum(d.unhealthy_after)}),
      {path: 'discovery.unhealthy_after'});

  const x = c.proxy || {};
  add('proxy', t('params.retry'), yesno(x.retry_other_node), {path: 'proxy.retry_other_node'});
  add('proxy', 'request log', onoff(x.request_log), {path: 'proxy.request_log'});
  add('proxy', 'connect timeout', fmtNum(x.connect_timeout_seconds) + ' s',
      {path: 'proxy.connect_timeout_seconds'});

  for (const host of (c.hosts || [])) {
    const hp = 'hosts.' + host.name + '.';
    const models = host.models || [];
    /* Every row of this node carries its strip (#131) — the record
       comes from the answer, not from `{name}`: `/config` carries the same
       `node_id` as `/healthz`, and exactly from that the slot in the
       fleet block falls. A self-built node would have the name as key
       and would get another tone than its card. */
    const row = (label, value, opts) =>
      add(host.name, label, value, Object.assign({host: host}, opts || {}));
    row(t('params.weight'), fmtNum(host.weight) + ' → ' + pctP(host.share),
        {path: hp + 'weight', kind: 'num', raw: host.weight});
    /* The cap is an **override** now (issue omlx-limits): `null` here means the
       file does not name one and the node's own `scheduler.max_concurrent_requests`
       decides — `fmtNum(null)` prints `—`, and the fleet card above shows the
       number in effect (`/healthz → hosts[].max_inflight`). The cell says nothing
       about the node because this table is the declaration, not the state. */
    row(t('params.max'), fmtNum(host.max_inflight) + ' / ' + fmtNum(host.max_threads),
        {path: hp + 'max_inflight', why: restart});
    /* The utility budget has a row of its own (issue #193): it is a second
       admission cap, not a detail of the first, and `/config` sends the number
       in effect, so the cell needs no "follows max_inflight" wording — `—` only
       when the file names neither budget, which the node then answers.
       Restart-bound like the cap it belongs to. */
    row(t('params.max_utility'), fmtNum(host.max_inflight_utility),
        {path: hp + 'max_inflight_utility', why: restart});
    row(t('params.spill'), fmtNum(host.spill_threshold),
        {path: hp + 'spill_threshold', kind: 'num', raw: host.spill_threshold});
    /* The pressure mark (#204): the first editable path whose value may be
       `null`, and `null` means off — so the *caller* owns the words in the
       cell (`off`), while the field opens empty. The value in force is what
       `/config` sends, override or file, so a page value and a file value read
       the same here. */
    row(t('params.memory_pressure'),
        host.memory_pressure === null ? t('common.off') : fmtNum(host.memory_pressure),
        {path: hp + 'memory_pressure', kind: 'num', raw: host.memory_pressure});
    row(t('params.hard'), fmtNum(host.hard_threshold),
        {path: hp + 'hard_threshold', why: restart});
    row(t('params.prefer_resident'), yesno(host.prefer_resident),
        {path: hp + 'prefer_resident', kind: 'bool', raw: !!host.prefer_resident});
    row(t('params.pp_rate'),
        host.pp_tps === null || host.pp_tps === undefined
          ? t('params.pp_unmeasured') : t('params.pp_cold', {v: fmtNum(host.pp_tps)}));
    row('allow list', fmtNum(models.length) + ' — ' + models.join(', '),
        {path: hp + 'models', why: restart});
    row(t('params.api_key'), host.api_key, {path: hp + 'api_key', why: restart});
  }

  const head = '<thead><tr><th>' + esc(t('params.th_scope')) + '</th><th>' + esc(t('params.th_param')) +
    '</th><th>' + esc(t('params.th_value')) + '</th><th>' + esc(t('params.th_source')) +
    '</th><th>' + esc(t('params.th_reset')) + '</th></tr></thead>';
  /* Without a key the fields are off and the block says why, in the same
     sentence the other operator blocks use (`key.help`). */
  const why = keyed ? '' : '<div class="params-why">' + esc(keyHelp()) + '</div>';
  return why + '<table class="ptable"><colgroup>' +
    '<col class="c-scope"><col class="c-param"><col class="c-value">' +
    '<col class="c-source"><col class="c-reset"></colgroup>' + head +
    '<tbody>' + rows.join('') + '</tbody></table>';
}

/* An older backend: `editable` and `overrides` are absent, so the block is the
   read-only list it was before this issue — same columns, same formatting, no
   input and no empty column. */
function paramsTableLegacy(c) {
  const rows = [];
  /* The same scope cell as in the field table (#131): the empty slot
     stands here too, or the column would be another one in one table than
     in the other. `data-label` on both label cells as there (#134):
     below 700 px this list becomes blocks too. The value cell stays
     deliberately a bare `<td>`: `tests/dashboard_dom_stub.js` measures the
     numbers of this table via `<td>…</td>` (German/English the same values),
     and the stub is not part of this issue. In the block the styling recognises it
     as `td:last-child:not(.pr)` — it is the only cell behind the two
     labels. */
  const add = (scope, k, v, host) =>
    rows.push(`<tr><td class="pscope" data-label="${esc(t('params.th_scope'))}">` +
              `${paramsSlot(host)}${esc(scope)}</td>` +
              `<td class="pname" data-label="${esc(t('params.th_param'))}">${esc(k)}</td>` +
              `<td>${esc(v)}</td></tr>`);
  const onoff = b => b ? t('common.on') : t('common.off');
  const yesno = b => b ? t('common.yes') : t('common.no');

  add('global', esc(t('params.file')), c.source || '—');
  add('global', esc(t('params.listen')), c.listen);
  add('global', esc(t('params.log_level')), c.log_level + ' · ' + (c.log_file || '—'));

  const p = c.placement || {};
  add('placement', 'binding strategy', p.binding_strategy);
  add('placement', 'hysteresis abs / rel', fmtNum(p.balance_abs_threshold) + ' / ' + fmtNum(p.balance_rel_threshold));
  add('placement', esc(t('params.rebind')),
      !p.rebind || !p.rebind.enabled
        ? esc(t('common.off'))
        : esc(t('params.rebind_on', {n: p.rebind.max_per_hour, gain: fmtNum(p.rebind.safety_factor),
                                     cooldown: fmtNum(p.rebind.per_thread_cooldown_seconds)})));
  add('placement', esc(t('params.idle_decay')),
      (p.thread_decay_seconds === undefined ? '—' : esc(t('params.quadratic', {v: fmtNum(p.thread_decay_seconds)}))));

  const L = p.loading || {};
  add('placement', 'loading',
      esc(onoff(L.enabled !== false)) +
      ' · safety ×' + fmtNum(L.safety_factor) +
      ' · max ' + fmtNum(L.max_seconds) + ' s' +
      ' · ' + esc(t('params.samples_per_node', {n: fmtNum(L.samples)})) +
      ' · calibration_file ' + (L.calibration_file || '—'));
  add('placement', 'flap_guard_failures',
      esc(t('params.flap', {n: p.flap_guard_failures === null || p.flap_guard_failures === undefined
                               ? '—' : fmtNum(p.flap_guard_failures)})));

  const a = c.affinity || {};
  add('affinity', esc(t('params.session_header')), a.header);
  add('affinity', esc(t('params.ttl')), esc(t('params.ttl_minutes', {v: fmtNum(a.ttl_seconds), m: fmtNum(Math.round(a.ttl_seconds / 60))})));
  add('affinity', esc(t('params.batch_ttl')),
      (a.batch_ttl_seconds === undefined ? '—' : fmtNum(a.batch_ttl_seconds) + ' s'));
  add('affinity', esc(t('params.prompt_tokens')), fmtNum(a.min_prompt_tokens));
  add('affinity', esc(t('params.prefix_match_label')), esc(t('params.prefix_match', {ratio: fmtNum(a.match_threshold), chars: fmtNum(a.prefix_chars)})));
  add('affinity', esc(t('params.ephemeral')), fmtNum(a.ephemeral_window_seconds) + ' s');

  const d = c.discovery || {};
  add('discovery', esc(t('params.interval')), fmtNum(d.interval_seconds) + ' s / ' + fmtNum(d.timeout_seconds) + ' s');
  add('discovery', 'unhealthy after (legacy)', esc(t('params.unhealthy_after', {n: fmtNum(d.unhealthy_after)})));

  const x = c.proxy || {};
  add('proxy', esc(t('params.retry')), esc(yesno(x.retry_other_node)));
  add('proxy', 'request log', esc(onoff(x.request_log)));
  add('proxy', 'connect timeout', fmtNum(x.connect_timeout_seconds) + ' s');

  for (const host of (c.hosts || [])) {
    add(host.name, esc(t('params.weight')), fmtNum(host.weight) + ' → ' + pctP(host.share), host);
    add(host.name, esc(t('params.max')), fmtNum(host.max_inflight) + ' / ' + fmtNum(host.max_threads), host);
    add(host.name, esc(t('params.spill')), fmtNum(host.spill_threshold), host);
    add(host.name, esc(t('params.hard')), fmtNum(host.hard_threshold), host);
    add(host.name, esc(t('params.prefer_resident')), esc(yesno(host.prefer_resident)), host);
    add(host.name, esc(t('params.pp_rate')),
        host.pp_tps === null || host.pp_tps === undefined
          ? esc(t('params.pp_unmeasured')) : esc(t('params.pp_cold', {v: fmtNum(host.pp_tps)})), host);
    add(host.name, esc(t('params.allow_list')), fmtNum(host.models.length) + ' — ' + host.models.join(', '), host);
    add(host.name, esc(t('params.api_key')), host.api_key, host);
  }

  return '<table><thead><tr><th>' + esc(t('params.th_scope')) + '</th><th>' + esc(t('params.th_param')) +
         '</th><th>' + esc(t('params.th_value')) + '</th></tr></thead>' +
         '<tbody>' + rows.join('') + '</tbody></table>';
}

function renderParams(c) {
  const cfg = c || {};
  const overrides = cfg.overrides && typeof cfg.overrides === 'object' ? cfg.overrides : null;
  const editable = Array.isArray(cfg.editable) ? cfg.editable : null;
  /* Absent on an older backend: then no path is nullable and every field is
     formatted as it was (#204). */
  const nullable = Array.isArray(cfg.nullable) ? cfg.nullable : null;
  if (!overrides || !editable) return paramsTableLegacy(cfg);
  return paramsTableLive(cfg, overrides, editable, nullable);
}

/* ── 6.5 write: PATCH per path, DELETE for the row ────────────────────────── */
/* The page builds the request from the row it drew: `PATCH
   /admin/config/<path>` with `{"value": …, "confirm": false}`. A 409 means the
   value moves running threads — the question names the count before anything is
   applied, and only the second call carries `confirm: true` (#78). */

/* The question a weight change asks, in the page's language: the count comes
   from the 409, the sentence from the catalog. */
const paramsWeightQuestion = (n, value) =>
  t('params.weight_confirm', {n: nf(n, 0), w: fmtNum(value)});

async function paramsSubmit(path, value) {
  if (!adminKey()) return {ok: false, status: 0, message: keyHelp()};
  paramsErr = null;
  try {
    const data = await adminApi('PATCH', '/admin/config/' + path,
                                {value: value, confirm: false});
    await tick();
    return {ok: true, status: 200, applied: true, data: data};
  } catch (e) {
    const d = (e && e.data) || {};
    /* 409: the value is legal and would move threads that are running now. Ask
       with the number, then repeat the same PATCH with `confirm: true`. */
    if (e && e.status === 409 && typeof d.threads_that_would_move === 'number') {
      const n = d.threads_that_would_move;
      const ask = paramsWeightQuestion(n, value);
      /* Without a way to ask, nothing is applied: a silent redistribution is
         exactly what this confirmation exists to prevent. */
      const yes = typeof window !== 'undefined' && typeof window.confirm === 'function' &&
                  window.confirm(ask);
      if (!yes) return {ok: false, status: 409, threads: n, applied: false, question: ask};
      try {
        const done = await adminApi('PATCH', '/admin/config/' + path,
                                    {value: value, confirm: true});
        await tick();
        return {ok: true, status: 200, threads: n, applied: true, question: ask, data: done};
      } catch (e2) {
        paramsErr = {path: path, message: paramsMessage(e2)};
        await tick();
        return {ok: false, status: (e2 && e2.status) || 0, message: paramsErr.message,
                threads: n, applied: false, question: ask};
      }
    }
    paramsErr = {path: path, message: paramsMessage(e)};
    await tick();
    return {ok: false, status: (e && e.status) || 0, message: paramsErr.message};
  }
}

async function paramsReset(path) {
  if (!adminKey()) return {ok: false, status: 0, message: keyHelp()};
  paramsErr = null;
  try {
    const data = await adminApi('DELETE', '/admin/config/' + path);
    await tick();
    return {ok: true, status: 200, data: data};
  } catch (e) {
    paramsErr = {path: path, message: paramsMessage(e)};
    await tick();
    return {ok: false, status: (e && e.status) || 0, message: paramsErr.message};
  }
}

/* Enter saves, Escape puts the field back to the value in effect, and the same
   save runs when the field loses focus with a changed value. */
function paramsKey(ev) {
  const el = ev && ev.target && ev.target.closest ? ev.target.closest('.pedit') : null;
  if (!el) return false;
  if (ev.key === 'Escape') {
    const v = el.getAttribute('value');
    if (v !== null) el.value = v;
    if (typeof el.blur === 'function') el.blur();
    return true;
  }
  if (ev.key !== 'Enter') return false;
  if (ev.preventDefault) ev.preventDefault();
  paramsCommit(el);
  return true;
}

async function paramsCommit(el) {
  const path = el.getAttribute('data-path');
  const kind = el.getAttribute('data-kind') || 'num';
  /* An empty field on a nullable path is a *value* — off — and it is sent as
     JSON `null` (#204). It is not collapsed with the refusal below: `abc` or
     `off` typed into the same field is still `params.not_a_number` and writes
     nothing, and an empty field on a path the server did not mark nullable
     keeps the refusal it always had (`paramsRead('')` is not a number). */
  const blank = String(el.value === null || el.value === undefined ? '' : el.value).trim() === '';
  const off = kind === 'num' && blank &&
    typeof el.hasAttribute === 'function' && el.hasAttribute('data-nullable');
  const value = off ? null : paramsRead(el.value, kind);
  if (!off && kind === 'num' && !isFinite(value)) {
    /* Not a number in this language: do not send a null, say it at the field. */
    paramsErr = {path: path, message: t('params.not_a_number', {v: el.value})};
    if (last) apply('params', renderParams(last.c));
    return {ok: false, status: 0, message: paramsErr.message};
  }
  const res = await paramsSubmit(path, value);
  /* Declined: nothing was written, so the field goes back to the value in
     effect instead of keeping a number the fleet never took. */
  if (res && res.status === 409 && res.applied === false) {
    const back = el.getAttribute('value');
    if (back !== null) el.value = back;
  }
  return res;
}

document.addEventListener('keydown', paramsKey);
document.addEventListener('change', ev => {
  const el = ev && ev.target && ev.target.closest ? ev.target.closest('.pedit') : null;
  if (el) paramsCommit(el);
});
document.addEventListener('click', ev => {
  const btn = ev && ev.target && ev.target.closest ? ev.target.closest('.pbtn') : null;
  if (btn && !btn.disabled) paramsReset(btn.getAttribute('data-path'));
});

/* ── Calibration (operator action, admin key) ────────────────────────────── */
const calibBusy = {};   // node name → job id while a calibration runs
const calibPost = {};   // node name → the POST answer (models / evicts)

function calibNotice(text, cls) {
  apply('calibPanel', '<div class="' + (cls || 'warn') + '">' + esc(text) + '</div>');
}

function calButtonState(name, disabled) {
  const b = document.querySelector('button[data-node="' + name + '"]');
  if (b) b.disabled = !!disabled;
}

function renderCalibration(name, d, post) {
  const job = (d && d.job) || null;
  const parts = [];
  parts.push(`<div class="calib-head"><strong>${esc(name)}</strong>` +
    `<span class="chip">${esc(t('calib.source', {v: (d && d.source) || '—'}))}</span>` +
    (d && d.calibrated_at ? `<span class="chip">${esc(d.calibrated_at)}</span>` : '') + '</div>');
  if (post) {
    const models = (post.models || []);
    const evicts = (post.evicts || []);
    parts.push(`<div class="calib-line num">${esc(t('calib.job_line', {job: post.job, node: post.node_id || '—'}))}</div>`);
    parts.push(`<div class="calib-line num">${esc(t('calib.loads', {list: models.length ? models.join(', ') : '—'}))}</div>`);
    parts.push(`<div class="calib-line num">${esc(t('calib.may_evict', {list: evicts.length ? evicts.join(', ') : t('calib.nothing')}))}</div>`);
  }
  if (job) {
    const cls = job.state === 'running' ? 'info' : job.state === 'failed' ? 'bad' : 'ok';
    parts.push(`<div class="calib-line num ${cls}">${esc(t('calib.job_state', {state: job.state, step: job.step || '—'}))}</div>`);
  }
  const samples = (d && d.samples) || [];
  if (samples.length) {
    parts.push('<table><thead><tr><th>' + esc(t('calib.th_model')) + '</th><th class="num">GB</th>' +
      '<th class="num">' + esc(t('calib.th_seconds')) + '</th></tr></thead><tbody>' +
      samples.map(s => `<tr><td>${esc(s.model)}</td>` +
        `<td class="num">${nf(s.size_gb, 1)}</td>` +
        `<td class="num">${nf(s.seconds, 1)}</td></tr>`).join('') + '</tbody></table>');
  }
  const f = (d && d.fit) || null;
  if (f) {
    // The intercept stays as measured — a negative value is the interesting
    // number (the fit subtracts a fixed cost), so it is not rounded away.
    parts.push(`<div class="calib-line num">${esc(t('calib.fit', {slope: num(f.slope), intercept: num(f.intercept),
      worst: num(f.worst_slope), linearity: num(f.linearity)}))}</div>`);
    if (f.intercept !== null && f.intercept < 0) {
      parts.push('<div class="note">' + esc(t('calib.negative_intercept')) + '</div>');
    }
  }
  apply('calibPanel', parts.join(''));
}

async function calibrate(name) {
  if (calibBusy[name]) return;                    // one job per node, ever
  const ops = $('ops');
  if (ops) ops.open = true;                       // the job's output lives in there
  const base = '/admin/nodes/' + encodeURIComponent(name);
  if (!adminKey()) { calibNotice(keyHelp(), 'warn'); return; }

  // 1. current state first, so the dialog says what it replaces
  let cur = null;
  try {
    cur = await adminApi('GET', base + '/calibration');
  } catch (e) {
    calibNotice(e.status === 401 ? keyHelp()
      : t('calib.unreadable', {node: name, msg: e.message}), 'bad');
    return;
  }
  const now = t('calib.now_source', {src: (cur && cur.source) || '—'}) +
    (cur && cur.calibrated_at ? t('calib.now_at', {at: cur.calibrated_at}) : t('calib.now_never')) +
    (cur && (cur.samples || []).length ? t('calib.now_samples', {n: cur.samples.length}) : '');

  // 2. the confirmation names the node, the models that will be loaded and what
  //    may be evicted. `plan` is the dry run the GET computes with the same
  //    function as the POST, so the dialog cannot promise something else.
  const plan = (cur && cur.plan) || null;
  if (plan && plan.error) {
    calibNotice(t('calib.not_calibratable', {node: name, err: plan.error}), 'bad');
    return;
  }
  const models = (plan && plan.models) || [];
  const evicts = (plan && plan.evicts) || [];
  /* The bound conversations whose prefix cache the load costs
     (issue #220): the GET names them under `threads`, read from the same
     registry the endpoint’s refusal also comes from. They are the price
     the calibration pays without the node being busy — without
     this line the operator decides about a price nobody named
     to him. */
  const bound = (cur && cur.threads) || [];
  const heldNames = bound.map(th => th.key).join(', ');
  const heldLine = bound.length === 1
    ? t('calib.confirm_held_one', {list: heldNames})
    : bound.length ? t('calib.confirm_held_many', {n: nf(bound.length), list: heldNames})
                   : '';
  const what = models.length ? t('calib.confirm_loads', {list: models.join(', ')}) : '';
  const risk = evicts.length ? t('calib.confirm_evicts', {list: evicts.join(', ')})
                             : t('calib.confirm_nothing');
  const msg = t('calib.confirm', {node: name, what: what, risk: risk,
                                  held: heldLine, now: now});
  if (!window.confirm(msg)) return;

  // 3. start the job
  calibBusy[name] = 'starting';
  calButtonState(name, true);
  let res = null;
  try {
    res = await adminApi('POST', base + '/calibrate');
  } catch (e) {
    delete calibBusy[name];
    calButtonState(name, false);
    const text = e.status === 409 ? t('calib.busy_409', {msg: e.message})
               : e.status === 401 ? keyHelp()
               : t('calib.start_failed', {msg: e.message});
    calibNotice(text, 'bad');
    return;
  }
  calibBusy[name] = res.job;
  calibPost[name] = res;
  renderCalibration(name, cur, res);

  // 4. poll the state while the job runs
  let d = cur;
  let state = 'running';
  let seen = false;
  let ticks = 0;
  while (state === 'running' && ticks < 900) {
    await sleep(2000);
    ticks++;
    try {
      d = await adminApi('GET', base + '/calibration');
    } catch (e) {
      calibNotice(t('calib.lost', {node: name, msg: e.message}), 'bad');
      break;
    }
    if (d.job) { seen = true; state = d.job.state || 'done'; }
    else if (seen) { state = 'done'; }
    renderCalibration(name, d, res);
  }
  delete calibBusy[name];
  calButtonState(name, false);
}

/* ── Replication: one model from A to B (issue #13) ───────────────────────── */
/* The third and last write path of the page. The same flow as for Calibrate:
   check the key, fetch the plan, confirm, start, poll the job. The plan
   comes from the server (`GET /admin/replication/plan`) and is computed by the same
   function as the POST — the confirmation therefore cannot promise anything
   other than the job does. The source of each field stands in the `data-tip`. */
const replState = {plan: null, job: null, target: '', source: '', model: '', busy: false};

function replNotice(text, cls) {
  const ops = $('ops');
  if (ops) ops.open = true;
  apply('replPanel', '<div class="' + (cls || 'warn') + '">' + esc(text) + '</div>');
}

function replValue(id) {
  const el = $(id);
  return el && el.value ? el.value : '';
}

function replModels(h, source) {
  return ((h && h.models) || [])
    .filter(m => (m.hosts || []).some(x => x.host === source))
    .map(m => m.id).sort();
}

function replSelect(id, label, values, current, tip) {
  const opts = values.map(v => '<option value="' + esc(v) + '"' +
    (v === current ? ' selected' : '') + '>' + esc(v) + '</option>').join('');
  return '<label class="repl-field tip" data-tip="' + esc(tip) + '">' +
    '<span>' + esc(label) + '</span>' +
    '<select id="' + id + '">' + (opts || '<option value="">—</option>') + '</select></label>';
}

function renderReplication(h) {
  const hosts = ((h && h.hosts) || []).map(x => x.name);
  const source = replState.source || replValue('replSource') || hosts[0] || '';
  const target = replState.target || replValue('replTarget') ||
    hosts.find(n => n !== source) || '';
  const models = replModels(h, source);
  const model = replState.model || replValue('replModel') || models[0] || '';
  const keyed = !!adminKey();
  const parts = [];

  parts.push('<div class="repl-form">' +
    replSelect('replSource', t('repl.source'), hosts, source,
      t('repl.source_tip') + '  ' + t('common.source') + ': /healthz → hosts[].name') +
    replSelect('replModel', t('repl.model'), models, model,
      t('repl.model_tip') + '  ' + t('common.source') + ': /healthz → models[].hosts[].host') +
    replSelect('replTarget', t('repl.target'), hosts.filter(n => n !== source), target,
      t('repl.target_tip') + '  ' + t('common.source') + ': /healthz → hosts[].name') +
    '<label class="repl-field tip" data-tip="' + esc(t('repl.overwrite_tip') + '  ' + t('common.source') + ': /admin/replication/plan → already_there') +
      '"><span>' + esc(t('repl.overwrite')) + '</span>' +
      '<span class="repl-check"><input type="checkbox" id="replOverwrite"' +
      (replState.plan && replState.plan.overwrite ? ' checked' : '') +
      '></span></label>' +
    '<button class="btn" onclick="replicationCheck()"' + (keyed ? '' : ' disabled') +
      '>' + esc(t('repl.check')) + '</button>' +
    '</div>');

  const plan = replState.plan;
  if (plan) {
    const cls = plan.ok ? 'ok' : 'bad';
    parts.push('<div class="calib-head"><strong>' + esc(plan.source) + ' → ' +
      esc(plan.target) + '</strong>' +
      '<span class="chip">' + esc(plan.model) + '</span>' +
      '<span class="chip ' + cls + '">' + esc(plan.ok ? t('repl.copyable') : t('repl.refused')) + '</span></div>');
    parts.push('<div class="calib-line num">' +
      '<span class="tip" data-tip="' + esc(t('repl.size_tip') + '  ' + t('common.source') + ': /admin/replication/plan → size_gb') + '">' +
      gb(plan.size_bytes) + ' GB</span>' +
      ' ' + esc(t('repl.needs', {v: gb(plan.required_bytes)})) +
      ' ' + esc(t('repl.free', {v: gb(plan.free_bytes)})) +
      ' <span class="tip" data-tip="' + esc(t('repl.free_tip') + '  ' + t('common.source') + ': /admin/replication/plan → free_bytes') + '">?</span>' +
      '</div>');
    if (plan.target_path) {
      parts.push('<div class="calib-line num">' + t('repl.to', {path: esc(plan.target_path)}) +
        '<span class="tip" data-tip="' + esc(t('repl.path_tip') + '  ' + t('common.source') + ': /admin/replication/plan → target_path') + '">?</span></div>');
    }
    (plan.errors || []).forEach(e => parts.push('<div class="calib-line bad">' + esc(e) + '</div>'));
    (plan.warnings || []).forEach(w => parts.push('<div class="calib-line warn">' + esc(w) + '</div>'));
    if (plan.ok) {
      parts.push('<div class="repl-actions"><button class="btn" onclick="replicationStart()"' +
        (replState.busy ? ' disabled' : '') + '>' + esc(t('repl.copy')) + '</button></div>');
    }
  }

  const job = replState.job;
  if (job) {
    const cls = job.state === 'running' ? 'info' : job.state === 'failed' ? 'bad'
      : job.state === 'cancelled' ? 'warn' : 'ok';
    parts.push('<div class="calib-line num ' + cls + '">' + esc(t('calib.job_state', {state: job.state, step: job.step || '—'})) + '</div>');
    parts.push('<div class="calib-line num">' +
      '<span class="tip" data-tip="' + esc(t('repl.progress_tip') + '  ' + t('common.source') + ': /admin/nodes/<target>/replication → job.percent') + '">' +
      esc(t('repl.progress', {p: nf(job.percent || 0, 0)})) + '</span>' +
      ' · ' + gb(job.bytes_done) + ' GB' +
      (job.rate ? ' · ' + esc(job.rate) : '') +
      (job.eta ? ' ' + esc(t('repl.eta', {v: job.eta})) : '') + '</div>');
    if (job.reload) {
      parts.push('<div class="calib-line num">' + esc(job.reload.ok ? t('repl.reload_ok') : t('repl.reload_failed')) +
        ': ' + esc(job.reload.message || '—') + '</div>');
    }
    if (job.settings && job.settings.sent) {
      parts.push('<div class="calib-line num">' + esc(t('repl.settings', {sent: nf(job.settings.sent),
        compared: nf(job.settings.compared), diff: nf((job.settings.mismatches || []).length)})) +
        '<span class="tip" data-tip="' + esc(t('repl.settings_tip') + '  ' + t('common.source') + ': /admin/nodes/<target>/replication → job.settings') + '">?</span></div>');
      (job.settings.mismatches || []).slice(0, 8).forEach(m =>
        parts.push('<div class="calib-line bad">' + esc(t('repl.mismatch', {key: m.key,
          src: JSON.stringify(m.source), dst: JSON.stringify(m.target)})) + '</div>'));
    }
    const rep = job.report || {};
    if (job.state !== 'running') {
      parts.push('<div class="calib-line num">' +
        esc(t('repl.report', {bytes: gb(rep.bytes), s: nf(rep.seconds || 0, 1), rate: nf(rep.mb_per_s || 0, 1)})) +
        '<span class="tip" data-tip="' + esc(t('repl.report_tip') + '  ' + t('common.source') + ': /admin/nodes/<target>/replication → job.report') + '">?</span></div>');
      (rep.not_replicated || []).forEach(x =>
        parts.push('<div class="calib-line bad">' + esc(t('repl.not_replicated', {x: x})) + '</div>'));
    }
    if (job.error) parts.push('<div class="calib-line bad">' + esc(job.error) + '</div>');
    if (job.state === 'running') {
      parts.push('<div class="repl-actions"><button class="btn" onclick="replicationCancel()">' + esc(t('repl.cancel')) + '</button>' +
        '<span class="hint"> ' + esc(t('repl.cancel_note')) + '</span></div>');
    }
  }

  if (!keyed) parts.push('<div class="pol-why">' + esc(keyHelp()) + '</div>');
  return parts.join('');
}

async function replicationCheck() {
  if (!adminKey()) { replNotice(keyHelp(), 'warn'); return; }
  const source = replValue('replSource');
  const target = replValue('replTarget');
  const model = replValue('replModel');
  const overwrite = !!($('replOverwrite') && $('replOverwrite').checked);
  if (!source || !target || !model) { replNotice(t('repl.choose'), 'warn'); return; }
  replState.source = source; replState.target = target; replState.model = model;
  replState.job = null;
  const q = '?source=' + encodeURIComponent(source) + '&target=' + encodeURIComponent(target) +
    '&model=' + encodeURIComponent(model) + (overwrite ? '&overwrite=1' : '');
  try {
    replState.plan = await adminApi('GET', '/admin/replication/plan' + q);
  } catch (e) {
    replNotice(e.status === 401 ? keyHelp() : t('repl.check_failed', {msg: e.message}), 'bad');
    return;
  }
  if (last) apply('replPanel', renderReplication(last.h));
}

async function replicationStart() {
  const plan = replState.plan;
  if (!plan || !plan.ok || replState.busy) return;
  if (!adminKey()) { replNotice(keyHelp(), 'warn'); return; }
  // The confirmation names source, target, size and free space — the four things
  // the operator must know before a 100 GB copy starts.
  const free = (plan.free_gb === null || plan.free_gb === undefined) ? '?' : gb(plan.free_bytes);
  const msg = t('repl.confirm', {model: plan.model, src: plan.source, dst: plan.target,
    size: gb(plan.size_bytes), free: free});
  if (!window.confirm(msg)) return;

  replState.busy = true;
  let res = null;
  try {
    res = await adminApi('POST', '/admin/nodes/' + encodeURIComponent(plan.target) + '/replicate',
      {source: plan.source, model: plan.model, overwrite: !!plan.overwrite});
  } catch (e) {
    replState.busy = false;
    replNotice(e.status === 409 ? ('409 — ' + e.message)
      : e.status === 401 ? keyHelp()
      : t('repl.start_failed', {msg: e.message}), 'bad');
    if (last) apply('replPanel', renderReplication(last.h));
    return;
  }
  replState.job = res.job_state || null;
  replState.target = plan.target;
  if (last) apply('replPanel', renderReplication(last.h));

  // From here poll until the job stands — the state comes from the GET, not from
  // the POST: a 202 only says that it runs.
  const base = '/admin/nodes/' + encodeURIComponent(plan.target) + '/replication';
  let ticks = 0;
  while (ticks < 3600) {
    await sleep(2000);
    ticks++;
    try {
      const d = await adminApi('GET', base);
      replState.job = d.job;
    } catch (e) {
      replState.busy = false;
      replNotice(t('repl.lost', {dst: plan.target, msg: e.message}), 'bad');
      return;
    }
    if (last) apply('replPanel', renderReplication(last.h));
    if (!replState.job || replState.job.state !== 'running') break;
  }
  replState.busy = false;
  if (last) apply('replPanel', renderReplication(last.h));
}

async function replicationCancel() {
  if (!replState.target) return;
  if (!window.confirm(t('repl.cancel_confirm', {dst: replState.target}))) return;
  try {
    await adminApi('DELETE', '/admin/nodes/' + encodeURIComponent(replState.target) + '/replication');
    replNotice(t('repl.cancelled'), 'warn');
  } catch (e) {
    replNotice(t('repl.cancel_failed', {msg: e.message}), 'bad');
  }
}

/* ── Maintenance: set and end (issue #10) ────────────────────────────────── */
/* The path is the same as for Calibrate: check the key, confirm, then
   a call via `adminApi()`. The feedback lands in the operations block, and
   the card is the actual answer — hence a `tick()` afterwards, instead of
   waiting up to two seconds for the next one. */
function maintNotice(text, cls) {
  const ops = $('ops');
  if (ops) ops.open = true;
  apply('maintPanel', '<div class="' + (cls || 'warn') + '">' + esc(text) + '</div>');
}

async function maintenance(name, minutes) {
  if (!adminKey()) { maintNotice(keyHelp(), 'warn'); return; }
  const span = (minutes === null || minutes === undefined)
    ? t('maint.confirm_endless') : t('maint.confirm_minutes', {n: minutes});
  const msg = t('maint.confirm', {node: name, span: span});
  if (!window.confirm(msg)) return;
  const q = (minutes === null || minutes === undefined)
    ? '' : '?minutes=' + encodeURIComponent(minutes);
  try {
    const res = await adminApi('POST', '/admin/nodes/' + encodeURIComponent(name) + '/maintenance' + q);
    maintNotice(t('maint.set_ok', {node: name, line: maintLine(res)}), 'ok');
  } catch (e) {
    maintNotice(e.status === 401 ? keyHelp()
      : t('maint.set_failed', {node: name, msg: e.message}), 'bad');
  }
  tick();
}

async function maintenanceClear(name) {
  if (!adminKey()) { maintNotice(keyHelp(), 'warn'); return; }
  if (!window.confirm(t('maint.clear_confirm', {node: name}))) return;
  try {
    const res = await adminApi('DELETE', '/admin/nodes/' + encodeURIComponent(name) + '/maintenance');
    maintNotice(res.maintenance
      ? t('maint.still_running', {node: name, line: maintLine(res)})
      : t('maint.cleared', {node: name}), 'ok');
  } catch (e) {
    maintNotice(e.status === 401 ? keyHelp()
      : t('maint.clear_failed', {node: name, msg: e.message}), 'bad');
  }
  tick();
}

/* ── Model policy: set and take back (issue #11) ──────────────────────────── */
/* The same path as for maintenance and calibration: check the key, confirm on the
   incisive steps, a call via `adminApi()`,
   feedback in the operations block, then `tick()`. The table itself reads
   /healthz — what happens here stands in models[].hosts[].policy after the tick. */
function policyNotice(text, cls) {
  const ops = $('ops');
  if (ops) ops.open = true;
  policyMsg = {text: text, cls: cls || 'warn'};
  paintPolicy();
}

/* A model name may contain a slash (`org/model`) and the
   backend takes `{model:path}`: encode per segment, leave the slash
   standing — otherwise exactly the case would not be addressable for which the
   path parameter exists. */
const policyPath = (node, model) => '/admin/nodes/' + encodeURIComponent(node) +
  '/models/' + String(model).split('/').map(encodeURIComponent).join('/');

/* One sentence from the answer of GET/POST/DELETE — for the operations block. The
   fields are those of the admin view and not invented: `level` (the state),
   `listed` (would the model be in /v1/models?) and `dispatch` (would RIPPLE
   route here?). The state is a token; the word comes from the catalog
   (#257), so the German view does not write `unlisted`. */
const policyLine = (res, model) => {
  const row = ((res && res.models) || []).find(r => r.id === model);
  if (!row) return t('policy.saved');
  return (policyWord(row.level) || row.level || t('models.policy_active')) +
    (row.listed ? ' · ' + t('policy.in_models') : ' · ' + t('policy.not_in_models')) +
    (row.dispatch ? ' · ' + t('policy.routes_here') : ' · ' + t('policy.no_route'));
};

async function modelPolicy(sel) {
  const node = sel.getAttribute('data-node') || '';
  const model = sel.getAttribute('data-model') || '';
  const was = sel.getAttribute('data-level') || '';
  const level = sel.value || '';
  if (level === was) return;
  /* An empty field is no target state but "the payload names none"
     (#257): the selection there is the placeholder, not an order. */
  if (!POLICY_LABEL.has(level)) { sel.value = was; return; }
  if (!adminKey()) { sel.value = was; policyNotice(keyHelp(), 'warn'); tick(); return; }

  /* The two target states the client sees: `hidden` and `unlisted`
     take the model out of /v1/models as soon as no node offers it any more —
     Hermes and opencode then lose it from their list. Therefore ask
     first, and likewise on the way back to `in_service`, because that also changes
     the list. `disabled` is the quiet level and does without confirmation,
     in both directions. */
  const ask = level === 'hidden' ? t('policy.confirm_hide', {model: model, node: node})
    : level === 'unlisted' ? t('policy.confirm_unlist', {model: model, node: node})
    : (level === 'in_service' && (was === 'hidden' || was === 'unlisted'))
      ? t('policy.confirm_restore', {model: model, node: node})
      : '';
  if (ask && !window.confirm(ask)) { sel.value = was; return; }

  try {
    /* One path for all four target states (#257): the state is the value the
       store saves, so it goes as `level` to the same route the
       select field already wrote. No second call, no DELETE: "in Betrieb"
       is a state like the other three and must also work for a model
       that stands in no seed. */
    const res = await adminApi('POST', policyPath(node, model) +
                               '?level=' + encodeURIComponent(level));
    policyNotice(t('policy.notice', {node: node, model: model, line: policyLine(res, model)}), 'ok');
    /* The state changed: the admin view from which the list of
       rules without a row comes is therefore stale. The next tick reads it
       once — not every tick, and not a second request right away. */
    policyStale = true;
  } catch (e) {
    sel.value = was;
    policyNotice(e.status === 401 ? keyHelp()
      : t('policy.change_failed', {model: model, node: node, msg: e.message}), 'bad');
  }
  await tick();
}

/* ── The lock: the padlock above the model name (issue #23) ───────────────── */
/* #21 holds the state (the file, the refusal, the admin routes) and
   reports it in /healthz; here only the control stands. The padlock sits in
   the model cell and not in the node column, because the lock applies per **model**:
   `hosts[].lock` says only where it currently protects something (locked *and*
   loaded there), `models[].lock` is the state the icon shows.

   FA-22: no icon set, no font glyph, no external file — an inline SVG
   with two paths. The colour comes from `currentColor`, thus from the
   stylesheet, and the state hangs on `data-locked`: the 2 s patch rewrites
   attribute and path without replacing the node. Open and closed
   differ in the shape of the shackle, not only in the hue. */
const LOCK_SHACKLE = {
  open: 'M8 11V7a4 4 0 0 1 8 0',        // shackle ends at the top: open
  closed: 'M8 11V7a4 4 0 0 1 8 0v4',    // shackle meets the body: closed
};

const lockSvg = locked =>
  '<svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true" focusable="false">' +
  '<rect x="5" y="11" width="14" height="9" rx="2" fill="currentColor"/>' +
  '<path d="' + (locked ? LOCK_SHACKLE.closed : LOCK_SHACKLE.open) + '" fill="none"' +
  ' stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';

/* Where the lock currently protects something: `hosts[].lock` is "locked **and**
   loaded here" — the copy that can trigger a refusal. */
const lockHosts = m => (m.hosts || []).filter(x => x.lock).map(x => x.host).sort();

/* The third state (issue #126): locked, but not feasible to make resident on any
   host. The statement comes from the admin view — `feasible === false` means
   "at least one host offers the model and **none** can take it".
   `feasible === null` is something else: no host offers it, the lock is
   then not wrong, only moot — and the padlock stays quiet, as
   before. An oMLX builtin has no operator state and never warns. */
const lockWarn = m => !m.builtin && !!m.lock && m.feasible === false;

/* **Every** model is lockable (issue #118): lockability is a property
   of the model, not of its routability. The lock says what happens *when* a
   model is resident — so it must be settable on a cold model, on
   one that is `unlisted`, and on one that no node lists yet
   (fresh oMLX start). #28 refused such writes,
   because a lock could refuse nothing there; that was the wrong question.
   The one exception is no model but an oMLX builtin (MarkItDown,
   `builtin: true` from `/healthz`): always locked, cannot be lifted. Its padlock
   is disabled and says why in the tooltip, instead of leading into a 409. */

/* State, effect and source in one sentence — the same rule as for every
   metric: colour reinforces the statement, it does not carry it alone. */
const lockTip = (m, keyed) => {
  /* A builtin has no operator state: "open" there would be a statement
     that does not exist. The tooltip therefore names only what it is — with
     the same source line as every other tip of the page, here `builtin`
     instead of `lock`: the state is derived, not stored (#118). */
  if (m.builtin) return tipBody(['lock']) + '\n' +
    t('lock.builtin_tip', {model: m.id}) + '  ' +
    t('common.source') + ': /healthz → models[].builtin';
  const locked = !!m.lock;
  const here = lockHosts(m);
  const warn = lockWarn(m);
  /* The warning sentence names host and reason from the admin view (#126) — and only
     what the answer really carries: if one of the two is missing, there is no
     half sentence. The short state `lock.warn` stands in the state line. */
  const at = warn && m.feasible_host ? String(m.feasible_host) : '';
  const why = warn && m.feasible_reason ? String(m.feasible_reason) : '';
  return tipBody(['lock']) + '\n' +
    t('lock.state', {state: locked ? (warn ? t('lock.warn') : t('lock.closed')) : t('lock.open')}) +
    (locked
      ? (m.lock_reason
          ? t('lock.in_effect', {hosts: here.join(', ') || t('lock.nohost')})
          : t('lock.nowhere'))
      : t('lock.may_evict')) +
    (at && why ? '\n' + t('lock.warn_tip', {host: at, reason: why}) + '  ' +
      t('common.source') + ': /admin/models → models[].feasible' : '') +
    (keyed ? '' : t('lock.no_key', {help: keyHelp()}));
};

/* The button is visible without a key, but without effect. `aria-disabled`
   instead of `disabled`: a disabled form element gets no
   pointer events, then the tooltip would not come — and that names exactly the
   reason. The click checks the key itself and otherwise does nothing; on a
   builtin it checks `data-builtin` and does not write at all. */
function lockButton(m, keyed) {
  const builtin = !!m.builtin;
  const locked = builtin || !!m.lock;
  const warn = lockWarn(m);
  const inert = builtin || !keyed;
  return '<button type="button" class="model-lock tip" data-model="' + esc(m.id) + '"' +
    ' data-locked="' + (locked ? '1' : '0') + '"' +
    (builtin ? ' data-builtin="1"' : '') +
    /* The third state is an attribute, not a class (#126): `data-warn`
       stands only when it applies, and the stylesheet hangs contour and
       exclamation mark on it — the state therefore survives the grayscale
       view too. Colour reinforces it, it does not carry it. */
    (warn ? ' data-warn="1"' : '') +
    ' data-tip="' + esc(lockTip(m, keyed)) + '"' +
    ' aria-disabled="' + (inert ? 'true' : 'false') + '"' +
    ' aria-label="' + esc(t('lock.aria', {model: m.id,
      state: warn ? t('lock.warn') : (locked ? t('lock.closed') : t('lock.open'))})) + '"' +
    /* The cell’s `title` otherwise applies to the padlock too — two tooltips
       on top of each other. An empty `title` turns off the inherited one. */
    ' title="" onclick="modelLock(this)">' + lockSvg(locked) + '</button>';
}

/* `{model:path}` in the backend: encode per segment, leave the slash
   standing — the same rule as for the policy (#11), or `org/model`
   would not be addressable exactly in the case the path parameter exists for. */
const lockPath = model => '/admin/models/' +
  String(model).split('/').map(encodeURIComponent).join('/') + '/lock';

/* One sentence from the answer of the write — the admin view, not invented. */
const lockLine = (res, model) => {
  const row = ((res && res.models) || []).find(r => r.id === model);
  if (!row) return t('lock.saved');
  const here = (row.hosts || []).filter(x => x.lock).map(x => x.host);
  /* The lock is stored but has no effect (#126): `feasible === false`
     means no host can take the model. The note says that with the
     reason from the same answer, instead of letting the operator wait until the next preload.
     If the reason is missing, the dash stands that the page sets for
     a missing value — no invented sentence. */
  const warn = row.lock && row.feasible === false;
  return (row.lock ? t('lock.locked') : t('lock.free')) +
    (row.lock
      ? (here.length ? t('lock.resident', {hosts: here.join(', ')}) : t('lock.not_loaded'))
      : t('lock.evict_again')) +
    (row.listed ? ' · ' + t('policy.in_models') : '') +
    (warn ? ' · ' + t('lock.warn_saved', {model: model,
      reason: row.feasible_reason || '—'}) : '');
};

/* Pull the state from the answer locally, so the padlock flips at once
   — without a second request. The next 2 s tick confirms it from /healthz,
   the one source; the admin view is only the answer to the click. */
function applyLockView(view, model) {
  if (!last || !view) return;
  const row = ((view.models) || []).find(r => r.id === model);
  const m = ((last.h && last.h.models) || []).find(x => x.id === model);
  if (!row || !m) return;
  m.lock = !!row.lock;
  m.lock_reason = row.lock_reason === undefined ? null : row.lock_reason;
  if (row.builtin !== undefined) m.builtin = !!row.builtin;
  /* The feasibility comes from the same answer (#126): both write endpoints
     deliver `_models_lock_view()`, thus the same three fields as the read. */
  if (row.feasible !== undefined) m.feasible = row.feasible;
  if (row.feasible_reason !== undefined) m.feasible_reason = row.feasible_reason;
  if (row.feasible_host !== undefined) m.feasible_host = row.feasible_host;
  /* The answer is the freshest view the page has: it moves into the
     cache, so the next /healthz tick does not wipe the warning state
     again (#126). */
  rememberFeasibility(view.models);
  const byHost = new Map((row.hosts || []).map(x => [x.host, !!x.lock]));
  (m.hosts || []).forEach(x => { if (byHost.has(x.host)) x.lock = byHost.get(x.host); });
  apply('models', renderModels(last.h));
}

/* Feasibility is no /healthz field: it stands only in the admin view
   (`GET /admin/models`). The 2 s tick replaces `last.h` with a fresh
   /healthz fetch — without this cache the warning state would be gone
   two seconds after startup. Read at startup and with the
   answer of every click; if the store changes in between, that shows with
   the next click or a reload, not with a request every two
   seconds (the tick stays with its three endpoints). */
const feasibleById = new Map();

function rememberFeasibility(rows) {
  (rows || []).forEach(r => {
    if (r.feasible === undefined) return;      // an older answer says nothing
    feasibleById.set(r.id, {
      feasible: r.feasible,
      feasible_reason: r.feasible_reason === undefined ? null : r.feasible_reason,
      feasible_host: r.feasible_host === undefined ? null : r.feasible_host,
    });
  });
}

function mergeFeasibility(h) {
  ((h && h.models) || []).forEach(m => {
    const r = feasibleById.get(m.id);
    if (!r) return;
    m.feasible = r.feasible;
    m.feasible_reason = r.feasible_reason;
    m.feasible_host = r.feasible_host;
  });
  return h;
}

/* The feasibility **before** the click (#126): a lock on a model that
   has no room anywhere is stored and still without effect — without
   this line the operator notices that only at the next preload. `GET
   /admin/models` carries per model `feasible`, `feasible_reason` and
   `feasible_host`; the page puts exactly these three onto the rows it
   already shows, and redraws the table. Everything else stays /healthz. */
function applyFeasibility(view) {
  if (!last || !view) return;
  rememberFeasibility(view.models);
  mergeFeasibility(last.h);
  apply('models', renderModels(last.h));
}

/* Once at startup, and only with a key: without a key the route answers
   403, and a request whose answer is certain is no measurement. The
   2 s tick stays with its three endpoints — feasibility changes with
   the store, not with the second. After a click `applyLockView`
   pulls it from the answer of the write. */
async function loadFeasibility() {
  if (!adminKey() || !last) return;
  try {
    applyFeasibility(await adminApi('GET', '/admin/models'));
    /* The same answer answers the chip’s question (#130): the key
       in the tab is valid, the tab is admin. */
    adminBooted(true);
  } catch (e) {
    /* Not read means unknown, not "feasible": the rows keep
       `feasible: null`, and the padlock stays quiet, instead of claiming a warning
       nobody has seen. And the chip claims no admin:
       a key that fails here is deleted. */
    adminBooted(false);
  }
}

/* The same path as for policy, maintenance and calibration: check the key,
   confirm, a call via `adminApi()`, feedback in the operations block.
   Both directions ask — both change what the fleet accepts. One click
   costs exactly one request: POST to lock, DELETE to lift. */
async function modelLock(btn) {
  const model = btn.getAttribute('data-model') || '';
  /* An oMLX builtin is not written at all (issue #118): the backend
     refuses both directions with 409 `lock_builtin`, and a click that can only
     produce a refusal is a dead end. The tooltip says why. */
  if (btn.getAttribute('data-builtin') === '1') return;
  const locked = btn.getAttribute('data-locked') === '1';
  if (!adminKey()) return;                      // visible, but without effect
  const ask = locked
    ? t('lock.confirm_unlock', {model: model})
    : t('lock.confirm_lock', {model: model});
  if (!window.confirm(ask)) return;
  let res = null;
  try {
    res = locked ? await adminApi('DELETE', lockPath(model))
                 : await adminApi('POST', lockPath(model));
  } catch (e) {
    policyNotice(t('lock.not_changed', {model: model,
      msg: e.status === 403 ? keyHelp() : e.message}), 'bad');
    return;
  }
  applyLockView(res, model);
  policyNotice(t('lock.notice', {model: model, line: lockLine(res, model)}), 'ok');
}

/* ── Restart: end the process, launchd starts it again (issue #25) ───────── */
/* The one operator action that ends the process it runs in. #22 built the
   endpoint and its guards; this is its surface. Three things make it different
   from the four controls above:

   - Its state costs no request: `/healthz` carries `restart` (`supervised`,
     `supervisor`, `reason`, `inflight`, `hosts`, `pending`, `delay_seconds`),
     and `/healthz` is already in the tick — without a key, because the reason a
     control is off has to be readable *before* an unlock. The plain 2 s tick
     stays at exactly `/healthz`, `/stats`, `/config`.
   - The reason is the service's own sentence, shown as it is: it is written for
     the operator, and a paraphrase would be a second version of a fact.
   - After the 202 the process ends about a second later. The page therefore
     stops polling into the void: it waits for the service to answer again as a
     *new* process (smaller `uptime_seconds`) and then lets the normal tick show
     the new `build.commit` in the footer.

   `force` is sent only after the second question, and only because the endpoint
   answered 409: the page never acknowledges a drain it has not been told about. */
const RESTART_PATH = '/admin/restart';
/* Half a second between probes, sixty of them: half a minute is longer than any
   launchd relaunch measured here, short enough that an open page recovers. */
const RESTART_PROBE_MS = 500;
const RESTART_PROBES = 60;

/* The refusal cause is a token, not a sentence (#29). The service sends
   `restart.reason_code` beside its English prose; the page renders
   `restart.reason.<code>` from the catalog and keeps the prose as the tooltip,
   so the German page reads one German sentence and the operator can still check
   the service's own wording. A code the page does not know falls back to the
   prose verbatim — the page never invents a friendlier cause than the service
   has. */
const RESTART_REASONS = {
  no_label: 'restart.reason.no_label',
  inherited_label: 'restart.reason.inherited_label',
  label_not_owner: 'restart.reason.label_not_owner',
  query_failed: 'restart.reason.query_failed',
  inflight: 'restart.reason.inflight',
};
const RESTART_WHY_SRC = '/healthz → restart.reason, restart.reason_code';
const RESTART_REFUSAL_SRC = 'POST /admin/restart → error.message, reason_code';

/* The sentence and the prose behind it, for a `restart` block from `/healthz`
   or an error body from the endpoint. `params` come from `reason_params`. */
function restartReason(r) {
  if (!r || !r.reason) return null;
  const id = RESTART_REASONS[r.reason_code];
  if (!id) return {text: r.reason, tip: null};
  return {text: t(id, r.reason_params || {}), tip: r.reason};
}

/* The cause as the page shows it: one sentence from the catalog, the service's
   prose in the tooltip (with its source, like every other tooltip). */
function restartWhy(r, src) {
  const why = restartReason(r);
  if (!why) return '';
  const tip = why.tip
    ? ' data-tip="' + esc(why.tip + '\n' + t('common.source') + ': ' + (src || RESTART_WHY_SRC)) + '"'
    : '';
  return '<div class="restart-why bad"' + tip + '>' + esc(why.text) + '</div>';
}

const restartState = {busy: false, pending: false, msg: null};
let tickTimer = null;

const restartOf = h => (h && h.restart) || null;

function paintRestart() {
  apply('restartPanel', renderRestart(last ? last.h : null));
}

function restartNotice(text, cls, tip) {
  restartState.msg = {text: text, cls: cls || 'warn', tip: tip || null};
  paintRestart();
}

/* The block names what the service says about itself, in its own words: whether
   launchd started it, how much is running, how long the delay is — and why the
   button is off. Every number carries its tooltip with the source. */
function renderRestart(h) {
  const r = restartOf(h);
  const keyed = !!adminKey();
  const pending = restartState.pending || !!(r && r.pending);
  const supervised = r ? !!r.supervised : null;
  const inflight = r && typeof r.inflight === 'number' ? r.inflight : null;
  const hosts = (r && r.hosts) || [];
  const delay = r && typeof r.delay_seconds === 'number' ? r.delay_seconds : null;
  const off = pending || !keyed || supervised === false || restartState.busy;
  const parts = [];

  const state = [];
  if (r) {
    if (supervised) {
      state.push(T('restart_supervised',
        esc(t('restart.supervised', {label: r.supervisor || '—'}))));
    }
    if (inflight !== null) {
      state.push(T('restart_inflight', esc(inflight > 0
        ? t('restart.inflight', {n: nf(inflight), hosts: hosts.join(', ') || '—'})
        : t('restart.inflight_none'))));
    }
    if (delay !== null) {
      state.push(T('restart_delay', esc(t('restart.delay', {v: nf(delay, 1)}))));
    }
    if (pending) state.push('<span class="restart-pending">' + esc(t('restart.pending')) + '</span>');
  }

  parts.push('<div class="restart-row">' +
    '<button type="button" class="btn restart-btn" data-state="' +
      (pending ? 'pending' : supervised === false ? 'unsupervised' : 'ready') + '"' +
      ' onclick="restartNow()"' + (off ? ' disabled' : '') + '>' +
      esc(t(pending ? 'restart.pending_btn' : 'restart.button')) + '</button>' +
    (state.length ? '<div class="restart-state">' + state.join(' · ') + '</div>' : '') +
    '</div>');

  /* Why the control is off, in words and in front of it — a disabled button
     without a reason is a dead end. Both reasons can hold at once. */
  if (!keyed) {
    parts.push('<div class="restart-why">' + esc(keyHelp()) + '</div>');
  }
  if (supervised === false) {
    parts.push(restartWhy(r));
  }
  if (restartState.msg) {
    parts.push('<div class="' + restartState.msg.cls + '"' +
      (restartState.msg.tip ? ' data-tip="' + esc(restartState.msg.tip) + '"' : '') +
      '>' + esc(restartState.msg.text) + '</div>');
  }
  if (!r && !restartState.msg) {
    parts.push('<div class="calib-line">' + esc(t('panel.restart.idle')) + '</div>');
  }
  return parts.join('');
}

/* One tick into a process that is gone would only paint a connection error every
   two seconds. The wait below owns the requests until the service is back. */
function stopTick() {
  if (tickTimer !== null && typeof clearInterval === 'function') clearInterval(tickTimer);
  tickTimer = null;
}

function startTick() {
  if (tickTimer !== null) return;
  tickTimer = setInterval(tick, 2000);
}

async function probeHealth() {
  try {
    return (await getHealth()) || null;
  } catch (e) {
    return null;
  }
}

/* The answer after the gap is the *new* process: its uptime is smaller than the
   one the page held before the 202 (the old process keeps answering for up to a
   second after it accepted). A changed `build.commit` counts too. */
function isNewProcess(h, before) {
  if (!before || typeof before.uptime !== 'number') return true;
  const now = typeof h.uptime_seconds === 'number' ? h.uptime_seconds : null;
  if (now === null) return false;
  if (now < before.uptime) return true;
  const commit = (h.build || {}).commit || '';
  return !!before.commit && !!commit && commit !== before.commit;
}

async function waitForRestart(before) {
  stopTick();
  let seen = null;
  for (let i = 0; i < RESTART_PROBES && !seen; i++) {
    await sleep(RESTART_PROBE_MS);
    const h = await probeHealth();
    if (h && isNewProcess(h, before)) seen = h;
  }
  restartState.pending = false;
  restartState.msg = seen
    ? {text: t('restart.back', {commit: ((seen.build || {}).commit) || '—',
                               n: nf(seen.uptime_seconds || 0, 0)}), cls: 'ok'}
    : {text: t('restart.gone', {n: nf(RESTART_PROBES * RESTART_PROBE_MS / 1000, 0)}), cls: 'bad'};
  startTick();
  await tick();
}

/* The accepted restart: 202 says the exit is on its way. The page shows that,
   then waits — and the footer, not this panel, carries the new commit. */
async function restartAccepted(res) {
  restartState.busy = false;
  restartState.pending = true;
  const before = (last && last.h)
    ? {commit: ((last.h.build || {}).commit) || '', uptime: last.h.uptime_seconds}
    : null;
  const delay = res && typeof res.delay_seconds === 'number' ? res.delay_seconds : 1;
  restartNotice(t('restart.accepted', {v: nf(delay, 1)}), 'ok');
  await waitForRestart(before);
}

/* The second question. The 409 carries the drain sentence and the numbers; the
   confirmation repeats them and names the one thing the operator cannot read out
   of a counter: the streaming request is their own session. */
async function restartForce(refusal) {
  const data = (refusal && refusal.data) || {};
  const hosts = data.hosts || [];
  const ok = window.confirm(t('restart.force_confirm', {
    n: nf(typeof data.inflight === 'number' ? data.inflight : 0),
    hosts: hosts.join(', ') || '—',
    msg: refusal.message || '',
  }));
  if (!ok) {
    /* The panel says why in the page's language (#29); the service's own
       sentence — the one that names the streaming session — stays in the
       question above, where the operator just read it. */
    restartNotice(t('restart.inflight_kept', {
      msg: t('restart.reason.inflight', {
        n: nf(typeof data.inflight === 'number' ? data.inflight : 0),
        hosts: hosts.join(', ') || '—',
      }),
    }), 'warn', (refusal.message || '') + '\n' + t('common.source') + ': ' +
       RESTART_REFUSAL_SRC);
    return;
  }
  restartState.busy = true;
  paintRestart();
  try {
    const res = await adminApi('POST', RESTART_PATH + '?force=1');
    await restartAccepted(res);
  } catch (e) {
    restartState.busy = false;
    restartNotice(e.status === 401 ? keyHelp() : t('restart.failed', {msg: e.message}), 'bad');
  }
}

async function restartNow() {
  if (restartState.busy) return;
  if (!adminKey()) { restartNotice(keyHelp(), 'warn'); return; }
  const r = restartOf(last ? last.h : null) || {};
  /* A click while the exit is pending is not an error at the endpoint (it
     answers 202 again) — the page shows `pending` and keeps the button off. */
  if (r.pending || restartState.pending) { restartNotice(t('restart.pending'), 'info'); return; }
  if (r.supervised === false) {
    const why = restartReason(r);
    restartNotice(why ? why.text : t('restart.not_supervised'),
                  'bad', why && why.tip ? why.tip + '\n' + t('common.source') + ': ' +
                                         RESTART_WHY_SRC : null);
    return;
  }
  const delay = typeof r.delay_seconds === 'number' ? r.delay_seconds : 1;
  /* The first question already says how much is running — `/healthz` carries
     the number, so this costs no request. "Cancel" is the offer to wait. */
  const busy = (typeof r.inflight === 'number' && r.inflight > 0)
    ? ' ' + t('restart.confirm_busy', {n: nf(r.inflight),
                                       hosts: (r.hosts || []).join(', ') || '—'})
    : '';
  if (!window.confirm(t('restart.confirm', {v: nf(delay, 1), busy: busy}))) return;

  restartState.busy = true;
  paintRestart();
  let res = null;
  try {
    res = await adminApi('POST', RESTART_PATH);
  } catch (e) {
    restartState.busy = false;
    if (e.status === 409) { await restartForce(e); return; }
    /* 503 is the race the page cannot see: /healthz said supervised and the
       endpoint disagreed. Its body carries the code too (#29), so the notice is
       a sentence in the page's language with the service's wording as tooltip. */
    if (e.status === 503) {
      const data = e.data || {};
      const why = restartReason({reason: e.message, reason_code: data.reason_code,
                                 reason_params: data.reason_params});
      restartNotice(why ? why.text : t('restart.not_supervised'),
                    'bad', why && why.tip ? why.tip + '\n' + t('common.source') +
                                           ': ' + RESTART_REFUSAL_SRC : null);
      return;
    }
    restartNotice(e.status === 401 ? keyHelp()
      : e.status === 429 ? t('restart.rate_limited', {msg: e.message})
      : t('restart.failed', {msg: e.message}), 'bad');
    return;
  }
  await restartAccepted(res);
}

/* ── 7 Nodes: take in and remove (issue #71) ─────────────────────────────── */
/* Two ways in, one out — and none of them without confirmation:

   - by address: `POST /admin/nodes?dry_run=true` reads the node (node_id,
     model list, memory, measured latency, derived site) and
     writes nothing. Only the second call, after the confirmation, changes the
     fleet.
   - by search: `POST /admin/discover` runs over a CIDR and delivers the same
     profile per answer; a click takes the address into the
     first path, so the preview is the same code for both paths.
   - out: `DELETE /admin/nodes/{name}` is the drain from #70. The dialog
     names what is in flight and how long it waits before asking.

   Why the fields survive the 2 s tick: the address and CIDR fields stand
   in the shell (`dashboard.py`) and are touched by no patch. The four
   preview fields (name, weight, site, role) live in `nodeState`:
   what is typed stands there, and the next tick builds the same string
   and therefore writes nothing. In addition `applyNode()` holds back every patch
   while focus is in an input field of this box — a
   replaced field loses text and cursor, and both are more expensive than a tick
   delay. */
/* `admin` is the rejected admin key (#156): the server sends it with
   `step: "admin"` instead of a bare 401, and the sentence then names the cause —
   the tab holds the previous key, the current one stands in `config.yaml`.
   Without this entry a rotated credential would read like a broken node. */
const NODE_STEPS = {resolve: 'nodes.err.resolve', node_id: 'nodes.err.node_id',
                    models: 'nodes.err.models', cidr: 'nodes.err.cidr',
                    admin: 'nodes.err.admin'};
const NODE_ROLES = [['worker', 'nodes.role_worker'], ['entry', 'nodes.role_entry']];

const nodeState = {
  preview: null,   // the dry-run answer, as the server sent it
  found: null,     // the discovery answer
  drain: null,     // the node whose removal is being confirmed
  msg: null,       // {text, cls, tip}
  busy: false,
  draft: {name: '', weight: '1', site: '', role: 'worker'},
};

function nodeValue(id) {
  const el = $(id);
  return el && typeof el.value === 'string' ? el.value.trim() : '';
}

const nodeNum = (v, fallback) => {
  const n = parseFloat(String(v === undefined || v === null ? '' : v).replace(',', '.'));
  return isFinite(n) ? n : fallback;
};

function nodeNotice(text, cls, tip) {
  nodeState.msg = {text: text, cls: cls || 'warn', tip: tip || null};
  paintNodes();
}

/* The server names the step (`resolve`, `node_id`, `models`, `cidr`); the
   page turns that into a sentence in its language and keeps its wording as
   tooltip — the same rule as for the abort reasons of the restart (#29). A
   step without catalog text falls back to `nodes.err.other`, so a new
   error kind does not appear as an empty box. */
function nodeError(e) {
  const data = (e && e.data) || {};
  const err = data.error || data || {};
  const detail = err.last_error || err.message || (e && e.message) || '';
  const id = NODE_STEPS[err.step];
  return {text: id ? t(id, {detail: detail}) : t('nodes.err.other', {msg: detail}),
          tip: detail || null};
}

/* What stands in the four fields is the truth — not the state from
   before: the click reads them before sending (the same rule as `replValue`
   in the replication form). */
function nodeReadDraft() {
  const d = nodeState.draft;
  const take = (id, key) => {
    const el = $(id);
    if (el && typeof el.value === 'string') d[key] = el.value;
  };
  take('nodeName', 'name');
  take('nodeWeight', 'weight');
  take('nodeSite', 'site');
  take('nodeRole', 'role');
  return d;
}

/* A field being typed in is not replaced by any tick. The
   patch is then postponed to the next tick; the next tick comes in
   two seconds, and a form that loses the text is the more expensive
   mistake. */
function applyNode(id, html) {
  const host = $(id);
  if (!host) return;
  const active = document.activeElement;
  if (active && typeof active.tagName === 'string' &&
      /^(INPUT|SELECT|TEXTAREA)$/.test(active.tagName) &&
      typeof host.contains === 'function' && host.contains(active)) {
    return;
  }
  apply(id, html);
}

function paintNodes(h, c) {
  const health = h || (last && last.h) || null;
  const cfg = c || (last && last.c) || null;
  applyNode('nodePreview', renderNodePreview(cfg));
  applyNode('nodeFound', renderNodeFound());
  applyNode('nodeDrain', renderNodeDrain());
  applyNode('nodeMsg', renderNodeMsg());
  applyNode('nodeList', renderNodeList(health));
}

/* ── 7.1 The preview: what the node is before it belongs ──────────────────── */
async function nodePreview(address) {
  if (!adminKey()) { nodeNotice(keyHelp(), 'warn'); return; }
  const addr = (typeof address === 'string' && address) || nodeValue('nodeAddress');
  if (!addr) { nodeNotice(t('nodes.need_address'), 'warn'); return; }
  nodeState.busy = true;
  nodeState.preview = null;
  nodeState.found = null;
  nodeState.msg = null;
  paintNodes();
  try {
    /* The node’s own key (#161): a node inherits nothing from
       `defaults`, so the preview must read with the same key with which
       the real POST later takes it in — otherwise "0 models" stands here and
       after adding too. Empty means: read-only, and that is said. */
    const body = {address: addr};
    const key = nodeValue('nodeApiKey');
    if (key) body.api_key = key;
    const p = await adminApi('POST', '/admin/nodes?dry_run=true', body);
    nodeState.preview = p;
    /* The three decisions with their measured defaults: equal weight,
       the site derived from the address, role `worker`. */
    nodeState.draft = {
      name: p.name || '',
      weight: String(p.weight === null || p.weight === undefined ? 1 : p.weight),
      site: p.site || p.site_derived || '',
      role: p.role || 'worker',
    };
  } catch (e) {
    const why = nodeError(e);
    nodeNotice(why.text, 'bad', why.tip);
  }
  nodeState.busy = false;
  paintNodes();
}

function nodeCancel() {
  nodeState.preview = null;
  nodeState.msg = null;
  paintNodes();
}

/* The one click that writes: what stands in the preview goes out as is. */
async function nodeAdd() {
  const p = nodeState.preview;
  if (!p || nodeState.busy) return;
  if (!adminKey()) { nodeNotice(keyHelp(), 'warn'); return; }
  const d = nodeReadDraft();
  const body = {
    address: p.address,
    name: (d.name || p.name || '').trim(),
    weight: nodeNum(d.weight, 1),
    role: d.role || 'worker',
  };
  if (d.site) body.site = d.site;
  /* The same key as in the preview (#161): the field stands in the shell
     form, not in the card, so the read value is the typed one. */
  const key = nodeValue('nodeApiKey');
  if (key) body.api_key = key;
  const ok = window.confirm(t('nodes.confirm', {
    name: body.name, address: body.address, weight: nf(body.weight, 1),
    site: body.site || '—', role: body.role,
  }) + (key ? '' : '\n' + t('nodes.readonly')));
  if (!ok) return;
  nodeState.busy = true;
  paintNodes();
  try {
    const res = await adminApi('POST', '/admin/nodes', body);
    nodeState.preview = null;
    /* Zero models are a finding, not a property of the node (#161): without
       a key the model list is not readable, and the message says that —
       instead of "0 models" as if the machine had nothing. */
    if (!res.models && res.models_error) {
      nodeNotice(t('nodes.added_readonly', {name: body.name,
                                            detail: res.models_error}), 'warn');
    } else {
      nodeNotice(t('nodes.added', {name: body.name, models: nf(res.models || 0),
                                   rtt: nf(p.rtt_ms, 1)}), 'ok');
    }
    await tick();
  } catch (e) {
    const why = nodeError(e);
    nodeNotice(why.text, 'bad', why.tip);
  }
  nodeState.busy = false;
  paintNodes();
}

/* ── 7.2 The search: the same profile per answer ─────────────────────────── */
async function nodeScan() {
  if (!adminKey()) { nodeNotice(keyHelp(), 'warn'); return; }
  const cidr = nodeValue('nodeCidr');
  if (!cidr) { nodeNotice(t('nodes.need_cidr'), 'warn'); return; }
  const port = nodeNum(nodeValue('nodePort'), 8000);
  nodeState.busy = true;
  nodeState.found = null;
  nodeState.preview = null;
  nodeState.msg = null;
  paintNodes();
  try {
    nodeState.found = await adminApi('POST', '/admin/discover', {cidr: cidr, port: port});
  } catch (e) {
    const why = nodeError(e);
    nodeNotice(why.text, 'bad', why.tip);
  }
  nodeState.busy = false;
  paintNodes();
}

/* A click on a find is no second way to add: it fills the
   address field and runs through the same preview as 7.1. */
function nodePick(address) {
  const el = $('nodeAddress');
  if (el) el.value = address;
  return nodePreview(address);
}

/* ── 7.3 The drain dialog (issue #70) ────────────────────────────────────── */
function nodeAskRemove(name) {
  if (!adminKey()) { nodeNotice(keyHelp(), 'warn'); return; }
  const h = last && last.h;
  const x = ((h && h.hosts) || []).filter(v => v.name === name)[0] || null;
  const fleet = (h && h.fleet) || {};
  nodeState.drain = {
    name: name,
    inflight: x ? (x.inflight || 0) : 0,
    models: nodeRunning(h, name),
    deadline: typeof fleet.drain_seconds === 'number' ? fleet.drain_seconds : null,
    source: x ? x.source : '',
    busy: false,
  };
  nodeState.msg = null;
  paintNodes();
}

/* What runs on the node, from the book RIPPLE keeps anyway:
   `/healthz → models[].hosts[]` carries `inflight` per (model, node). */
function nodeRunning(h, name) {
  const out = [];
  for (const m of ((h && h.models) || [])) {
    for (const x of (m.hosts || [])) {
      if (x.host === name && (x.inflight || 0) > 0) {
        out.push({model: m.id, inflight: x.inflight});
      }
    }
  }
  return out;
}

function nodeDrainCancel() {
  nodeState.drain = null;
  paintNodes();
}

async function nodeDrainConfirm() {
  const d = nodeState.drain;
  if (!d || d.busy) return;
  if (!adminKey()) { nodeNotice(keyHelp(), 'warn'); return; }
  d.busy = true;
  paintNodes();
  try {
    const res = await adminApi('DELETE', '/admin/nodes/' + encodeURIComponent(d.name));
    nodeState.drain = null;
    nodeNotice(t('nodes.removed', {name: d.name, v: nf(res.waited_seconds || 0, 2),
                                   n: nf(res.threads_released || 0)}), 'ok');
    await tick();
  } catch (e) {
    d.busy = false;
    const data = (e && e.data) || {};
    const err = data.error || data || {};
    if (err.code === 'drain_timeout') {
      /* Nothing was removed: the node is suspended, not half gone. The
         numbers of the answer replace the page’s, so the dialog shows the
         current state and not the one from before the click. */
      d.inflight = typeof err.inflight === 'number' ? err.inflight : d.inflight;
      d.models = err.models || d.models;
      d.deadline = typeof err.deadline_seconds === 'number' ? err.deadline_seconds : d.deadline;
      nodeNotice(t('nodes.drain_timeout', {msg: err.message || ''}), 'bad',
                 err.message || null);
    } else if (err.code === 'config_host') {
      nodeState.drain = null;
      nodeNotice(t('nodes.remove_config'), 'warn', err.message || null);
    } else {
      nodeNotice(e.status === 401 ? keyHelp()
        : t('nodes.err.other', {msg: (e && e.message) || ''}), 'bad');
    }
  }
  paintNodes();
}

/* The way out of a drain that does not finish: suspend instead of
   remove. The same endpoint #70 offers for that. */
async function nodeDrainDisable() {
  const d = nodeState.drain;
  if (!d || d.busy) return;
  if (!adminKey()) { nodeNotice(keyHelp(), 'warn'); return; }
  d.busy = true;
  paintNodes();
  try {
    await adminApi('POST', '/admin/nodes/' + encodeURIComponent(d.name) + '/disable');
    nodeState.drain = null;
    nodeNotice(t('nodes.disabled', {name: d.name}), 'warn');
    await tick();
  } catch (e) {
    d.busy = false;
    const why = nodeError(e);
    nodeNotice(why.text, 'bad', why.tip);
  }
  paintNodes();
}

/* ── 7 The three boxes ────────────────────────────────────────────────────── */
const nodeField = (id, label, value, type) =>
  '<label class="node-field"><span>' + esc(label) + '</span>' +
  '<input id="' + id + '" type="' + type + '" value="' + esc(value) + '"' +
  ' autocomplete="off" spellcheck="false"' +
  (type === 'number' ? ' min="0" step="0.1"' : '') + '></label>';

const nodeSelect = (id, label, options) =>
  '<label class="node-field"><span>' + esc(label) + '</span>' +
  '<select id="' + id + '">' + options + '</select></label>';

/* The site the address yields — and the contradiction when the
   operator chooses another (#67). Both stand as a sentence, not as
   colour: the site is a location, no routing rule, and a node
   outside every site can still be taken in. */
function nodeSiteLine(p) {
  if (p.site_mismatch) {
    return '<div class="calib-line warn">⚠ ' + esc(t('nodes.site_mismatch', {
      declared: p.site_name || p.site || '—',
      derived: p.site_derived_name || p.site_derived || '—'})) + '</div>';
  }
  if (!p.site_derived) {
    return '<div class="calib-line warn">⚠ ' +
      esc(t('nodes.site_none', {address: p.address || '—'})) + '</div>';
  }
  return '';
}

function renderNodePreview(c) {
  const p = nodeState.preview;
  if (!p) {
    return '<div class="calib-line">' +
      esc(t(nodeState.busy ? 'nodes.previewing' : 'panel.nodes.idle')) + '</div>';
  }
  const keyed = !!adminKey();
  const models = p.models || [];
  const shown = models.slice(0, 12).map(m => '<span class="chip">' + esc(m) + '</span>');
  if (models.length > 12) shown.push('<span class="chip">+' + nf(models.length - 12) + '</span>');
  const modelList = models.length ? shown.join(' ')
    : '<span class="warn">' + esc(t(p.models_error ? 'nodes.models_unreadable'
                                                  : 'nodes.models_none')) + '</span>';
  const parts = [];

  parts.push('<div class="calib-head"><strong>' + esc(p.name || p.address) + '</strong>' +
    '<span class="chip">' + esc(p.address || '—') + '</span>' +
    '<span class="chip ' + (p.step ? 'warn' : 'ok') + '">' +
      esc(t(p.step ? 'nodes.preview_partial' : 'nodes.preview_ok')) + '</span>' +
    '<span class="chip">' + esc(t('nodes.dry_run')) + '</span></div>');

  /* Four numbers, each with its source (the page’s tooltip convention). */
  parts.push('<div class="node-facts">' +
    '<div class="calib-line num">' + T('node_id',
      '<b>' + esc(t('nodes.node_id')) + '</b> ' + esc(p.node_id || '—')) + '</div>' +
    '<div class="calib-line num">' + T('node_models',
      '<b>' + esc(t('nodes.models')) + '</b> ' + nf(models.length)) + ' ' + modelList + '</div>' +
    '<div class="calib-line num">' + T('node_memory',
      '<b>' + esc(t('nodes.memory')) + '</b> ' + gb(p.used_bytes) + ' / ' +
      gb(p.ceiling_bytes) + ' GB') + '</div>' +
    '<div class="calib-line num">' + T('node_rtt',
      '<b>' + esc(t('nodes.rtt')) + '</b> ' + nf(p.rtt_ms, 1) + ' ms') + '</div>' +
    '<div class="calib-line num">' + T('node_site',
      '<b>' + esc(t('nodes.site')) + '</b> ' +
      esc(p.site_derived_name || p.site_derived || '—')) + '</div>' +
    '</div>');

  parts.push(nodeSiteLine(p));
  /* Without a key nobody reads the model list (#161) — that is a state
     the operator chose, and it stands as a sentence, not as a gap. */
  if (p.keyed === false && !models.length) {
    parts.push('<div class="calib-line">' + esc(t('nodes.readonly')) + '</div>');
  }
  if (p.models_error) {
    parts.push('<div class="calib-line warn">' + esc(t('nodes.models_unreadable')) +
      ': ' + esc(p.models_error) + '</div>');
  }

  /* The three decisions plus the name — with the measured defaults. */
  const sites = ((c && c.sites) || []).map(s => s.id);
  if (p.site_derived && sites.indexOf(p.site_derived) === -1) sites.push(p.site_derived);
  const siteOpts = ['<option value="">—</option>'].concat(sites.map(id =>
    '<option value="' + esc(id) + '"' +
    (id === nodeState.draft.site ? ' selected' : '') + '>' + esc(id) + '</option>')).join('');
  const roleOpts = NODE_ROLES.map(([v, id]) =>
    '<option value="' + v + '"' + (v === nodeState.draft.role ? ' selected' : '') + '>' +
    esc(t(id)) + '</option>').join('');

  parts.push('<div class="node-form node-draft">' +
    nodeField('nodeName', t('nodes.name'), nodeState.draft.name, 'text') +
    nodeField('nodeWeight', t('nodes.weight'), nodeState.draft.weight, 'number') +
    nodeSelect('nodeSite', t('nodes.site'), siteOpts) +
    nodeSelect('nodeRole', t('nodes.role'), roleOpts) +
    '</div>');

  parts.push('<div class="repl-actions">' +
    '<button class="btn" onclick="nodeAdd()"' +
      (keyed && !nodeState.busy ? '' : ' disabled') + '>' +
      esc(t(nodeState.busy ? 'nodes.adding' : 'nodes.add')) + '</button>' +
    '<button class="btn" onclick="nodeCancel()">' + esc(t('nodes.cancel')) + '</button>' +
    (keyed ? '' : '<span class="hint">' + esc(keyHelp()) + '</span>') +
    '</div>');
  return parts.join('');
}

function renderNodeFound() {
  const r = nodeState.found;
  if (!r) {
    return nodeState.busy
      ? '<div class="calib-line">' + esc(t('nodes.scanning')) + '</div>' : '';
  }
  if (!r.count) {
    return '<div class="calib-line">' +
      esc(t('nodes.found_none', {cidr: r.cidr || '—'})) + '</div>';
  }
  const head = '<div class="calib-line num">' +
    esc(t('nodes.found_n', {n: nf(r.count), cidr: r.cidr || '—'})) + '</div>';
  return head + (r.found || []).map(f => {
    const known = f.known
      ? '<span class="warn">' + esc(t('nodes.known', {nodes: (f.known_nodes || []).join(', ')})) +
        '</span>' : '';
    return '<div class="node-row" data-key="found-' + esc(f.address) + '">' +
      '<span class="node-addr num">' + esc(f.address) + '</span>' +
      '<span class="node-name">' + esc(f.name || '—') + '</span>' +
      (f.node_id ? '<span class="chip">' + esc(f.node_id) + '</span>' : '') +
      '<span class="num">' + T('node_scan', esc(t('nodes.models')) + ' ' + nf(f.model_count)) +
        '</span>' +
      '<span class="num">' + T('node_scan', nf(f.latency_ms, 1) + ' ms') + '</span>' +
      (f.site_derived ? '<span class="chip">' + esc(f.site_derived) + '</span>'
                      : '<span class="warn">' + esc(t('nodes.site_unknown')) + '</span>') +
      known +
      '<button class="btn" onclick="nodePick(\'' + esc(f.address) + '\')"' +
        (f.known ? ' disabled' : '') + '>' + esc(t('nodes.pick')) + '</button>' +
      '</div>';
  }).join('');
}

function renderNodeDrain() {
  const d = nodeState.drain;
  if (!d) return '';
  const deadline = d.deadline;
  const models = (d.models || []).map(m =>
    '<span class="chip">' + esc(m.model || m) + ' ×' +
    esc(nf(m.inflight || 0)) + '</span>').join(' ');
  const parts = [];
  parts.push('<div class="node-dialog" data-key="drain-' + esc(d.name) + '">');
  parts.push('<div class="calib-head"><strong>' +
    esc(t('nodes.drain_title', {name: d.name})) + '</strong>' +
    '<span class="chip ' + (d.inflight > 0 ? 'warn' : 'ok') + '">' +
      esc(d.inflight > 0 ? t('nodes.drain_inflight', {n: nf(d.inflight)})
                         : t('nodes.drain_idle')) + '</span>' +
    (d.source ? '<span class="chip">' + T('node_source', esc(d.source)) + '</span>' : '') +
    '</div>');
  if (models) {
    parts.push('<div class="calib-line num">' + esc(t('nodes.drain_models')) + ' ' +
      models + '</div>');
  }
  if (deadline !== null && deadline !== undefined) {
    parts.push('<div class="calib-line num">' + T('node_drain',
      esc(t('nodes.drain_wait', {v: nf(deadline, 0)}))) + '</div>');
  }
  parts.push('<p class="hint">' + esc(t('nodes.drain_note')) + '</p>');
  parts.push('<div class="repl-actions">' +
    '<button class="btn" onclick="nodeDrainConfirm()"' +
      (d.busy ? ' disabled' : '') + '>' + esc(t('nodes.drain_confirm')) + '</button>' +
    '<button class="btn" onclick="nodeDrainCancel()">' + esc(t('nodes.drain_cancel')) +
      '</button>' +
    '<button class="btn" onclick="nodeDrainDisable()"' +
      (d.busy ? ' disabled' : '') + '>' + esc(t('nodes.drain_disable')) + '</button>' +
    '</div>');
  parts.push('</div>');
  return parts.join('');
}

function renderNodeMsg() {
  const m = nodeState.msg;
  if (!m) return '';
  return '<div class="' + esc(m.cls || 'warn') + '"' +
    (m.tip ? ' data-tip="' + esc(m.tip) + '"' : '') + '>' + esc(m.text) + '</div>';
}

function renderNodeList(h) {
  const keyed = !!adminKey();
  const hosts = (h && h.hosts) || [];
  if (!hosts.length) return '<div class="calib-line">' + esc(t('panel.nodes.empty')) + '</div>';
  return hosts.map(x => {
    /* A node from `config.yaml` is the base and is never deleted (#70):
       the button is off and says why, instead of waiting for the 409. */
    const fixed = x.source === 'config';
    const why = !keyed ? keyHelp() : fixed ? t('nodes.remove_config') : '';
    return '<div class="node-row" data-key="node-' + esc(x.name) + '">' +
      '<span class="node-name">' + esc(x.name) + '</span>' +
      chip(x.state, x.phase) +
      '<span class="node-addr num">' + esc(x.address || '—') + '</span>' +
      '<span class="node-src">' + T('node_source', esc(x.source || '—')) + '</span>' +
      '<span class="node-inflight num">' + T('node_inflight', esc(nf(x.inflight || 0))) +
        '</span>' +
      '<button class="btn node-remove" onclick="nodeAskRemove(\'' + esc(x.name) + '\')"' +
        (keyed && !fixed && !x.draining ? '' : ' disabled') +
        (why ? ' title="' + esc(why) + '"' : '') + '>' +
        esc(t('nodes.remove_btn')) + '</button>' +
      '</div>';
  }).join('');
}

/* What is typed moves into the state — the next tick builds the
   same string from it, and therefore writes nothing. The field ids are the
   only mapping that is needed. */
function nodeInputChanged(el) {
  if (!el || !el.id) return;
  const d = nodeState.draft;
  if (el.id === 'nodeName') d.name = el.value;
  else if (el.id === 'nodeWeight') d.weight = el.value;
  else if (el.id === 'nodeSite') d.site = el.value;
  else if (el.id === 'nodeRole') d.role = el.value;
}
document.addEventListener('input', ev => nodeInputChanged(ev.target));
document.addEventListener('change', ev => nodeInputChanged(ev.target));

/* The filter bar of the decision log (issue #101). It sits in the shell, so
   these two listeners are the whole wiring: `input` for the sid field (each
   keystroke narrows the table), `change` for the two selects. Both only
   re-render `#log`; the field keeps its text, its selection and its focus
   because no tick ever touches it. */
document.addEventListener('input', ev => {
  const el = ev.target;
  if (el && el.id === 'logFilterSid') logSetFilter({sid: el.value});
});
document.addEventListener('change', ev => {
  const el = ev.target;
  if (!el) return;
  if (el.id === 'logFilterReason') logSetFilter({reason: el.value});
  else if (el.id === 'logFilterHost') logSetFilter({host: el.value});
});

/* ── DOM patch instead of full reload ────────────────────────────────────── */
/* Each tick builds HTML strings and pushes them through `apply()`. If the
   string is identical to the last one, nothing is touched at all — that alone
   is what keeps the 2 s tick from flickering. Otherwise the children are
   reconciled one by one: same tag + same `data-key` stays, only changed text
   and attributes are written. The scroll container of the decision log is
   never replaced, so its scroll position survives, and a hovered tooltip does
   not disappear under the pointer. */
function apply(id, html) {
  const host = $(id);
  if (!host || host.__html === html) return;
  host.__html = html;
  const tpl = document.createElement('template');
  tpl.innerHTML = html;
  sync(host, tpl.content);
}

function sameKind(x, y) {
  if (!x || !y || x.nodeType !== y.nodeType) return false;
  if (x.nodeType !== 1) return true;
  if (x.tagName !== y.tagName) return false;
  return (x.getAttribute('data-key') || '') === (y.getAttribute('data-key') || '');
}

function sync(host, src) {
  const a = Array.from(host.childNodes);
  const b = Array.from(src.childNodes);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const x = a[i], y = b[i];
    if (!y) { host.removeChild(x); continue; }
    if (!x) { host.appendChild(document.importNode(y, true)); continue; }
    if (!sameKind(x, y)) { host.replaceChild(document.importNode(y, true), x); continue; }
    if (x.nodeType === 3) { if (x.nodeValue !== y.nodeValue) x.nodeValue = y.nodeValue; continue; }
    if (x.nodeType !== 1) continue;
    if (x.outerHTML === y.outerHTML) continue;
    for (const at of Array.from(y.attributes)) {
      if (x.getAttribute(at.name) !== at.value) x.setAttribute(at.name, at.value);
    }
    for (const at of Array.from(x.attributes)) {
      if (!y.hasAttribute(at.name)) x.removeAttribute(at.name);
    }
    sync(x, y);
  }
}

/* The collapse row is a plain click target: the table is patched anyway, so a
   toggle only has to flip the flag and re-render the one container. */
function setDim(on) {
  showDim = !!on;
  if (last) apply('models', renderModels(last.h));
  return showDim;
}
document.addEventListener('click', ev => {
  const row = ev.target && ev.target.closest ? ev.target.closest('[data-toggle="dim"]') : null;
  if (row) setDim(!showDim);
});

/* ── The update offer (issue #123) ────────────────────────────────────────── */
/* The proxy asks the public GitHub releases API once at start-up and reports
   the answer in `/healthz` → `update`. The page only draws it — and only for
   `newer`: `current` (including a local build *ahead* of the last release),
   `unknown` (no network, a timeout, a 404) and `disabled` (the config switch)
   return the empty string, so the header never grows a line because a hint
   failed. The command is a literal, not a catalog entry — a command is not
   translated — the sentence around it is. */
function renderUpdate(h) {
  const u = (h && h.update) || {};
  if (u.state !== 'newer' || !u.latest) return '';
  const href = u.url ? ' href="' + esc(u.url) + '" target="_blank" rel="noopener"' : '';
  return '<a class="update-link"' + href + ' data-tip="' + esc(t('update.tip')) + '">' +
    esc(t('update.available', {v: u.latest})) + ' <code>ripple update</code></a>';
}

/* ── One tick ────────────────────────────────────────────────────────────── */
function render(h, s, c) {
  rememberCapability(c);
  /* The `/config` view for the distribution block (#202): `renderDist` gets
     it passed below, and a direct call (DOM stub) finds it here. */
  distConfig = c;
  apply('legend', renderLegend());
  apply('banners', renderBanners(h));
  apply('fleet', renderFleet(h));
  apply('models', renderModels(h));
  /* #343: the period bar lives at the head of §2 in the shell; the tick paints
     it beside the block it governs, so a language switch and a period change
     both reach it. */
  apply('periodBar', renderPeriodBar(h));
  apply('dist', renderDist(h, s, c));
  apply('threads', renderThreads(h));
  apply('load', renderLoad(h));
  apply('log', renderLog(s));
  /* The bar above the log (issue #101): its selects offer what this payload
     holds. The fields themselves are in the shell, so the patch above cannot
     take their text or their focus. */
  fillLogFilters(s);
  /* `applyNode`, not `apply`: a field the operator is typing in must not be
     replaced by the 2 s tick (#78, same rule as the node tab). */
  applyNode('params', renderParams(c));
  apply('replPanel', renderReplication(h));
  apply('policyPanel', renderPolicyPanel());
  apply('restartPanel', renderRestart(h));
  /* The node tab (issue #71). It hangs not directly on `apply()` but on
     `applyNode()`: a field being typed in is not replaced. */
  paintNodes(h, c);
  /* The patch replaces nodes; a replaced node fires no `pointerout`.
     Without this line the box would stay with the text of an element
     that no longer exists. */
  if (tipOwner && !tipOwner.isConnected) tipHide();
  apply('snapTime', T('taken', esc(clock(new Date()))));
  /* The update offer (issue #123): the header line, or nothing. It hangs on the
     same tick as everything else, so a language switch redraws it without a
     reload and an answer that arrives late appears within 2 s. */
  apply('updateHint', renderUpdate(h));
  /* The origin of the numbers ("live fetch from /healthz and /stats") stands as
     tooltip at the clock instead of as its own line in the header (#57). Every tick sets
     it anew, so a language switch without reload comes along. */
  const snapSrc = document.querySelector('.snap-src');
  const snapWhen = document.getElementById('snapWhen');
  if (snapSrc && snapWhen) snapWhen.setAttribute('data-tip', snapSrc.textContent.trim());
  const b = h.build || {};
  apply('conn', esc(t('conn.connected', {v: h.version || '—'})) +
    (b.commit ? ' · ' + esc(b.commit) + (b.dirty ? '-dirty' : '') : '') +
    (b.date ? ' (' + esc(b.date) + ')' : '') +
    ' ' + esc(t('conn.uptime', {n: nf((h.uptime_seconds || 0) / 60, 0)})));
}

let last = null;   // the payload the page currently shows, for a local re-render

async function tick() {
  try {
    const [h, s, c] = await Promise.all([
      getHealth(),
      fetch('/stats').then(r => r.json()),
      fetch('/config').then(r => r.json()),
    ]);
    last = {h, s, c};
    /* The /healthz fetch carries no feasibility (#126): it comes from the
       last-read admin view and is put onto the new rows here,
       so the warning state survives the 2 s tick. */
    mergeFeasibility(h);
    render(h, s, c);
    /* A change to the policy is the one moment the admin view
       of the rules is stale: read once, in the first tick after. Without
       a key there is nothing to read, and a tick without change makes no
       admin request — the 2 s tick stays at three requests. */
    if (policyStale) {
      policyStale = false;
      await loadPolicyOrphans();
    }
  } catch (e) {
    /* Keep what is on screen — a lost tick is not a reason to empty the page.
       The last successful numbers stay, the footer says they are old. */
    apply('conn', esc(t('conn.lost', {msg: e && e.message ? e.message : e})));
  }
}

/* Start: first the catalogs, then the language (GUI choice, else system language,
   else English) and the first tick. Without a catalog the page keeps running with ids
   — it stays readable instead of empty. `ready` is the same
   promise for the test harnesses: only when it is fulfilled are catalogs
   and first tick there. */
const ready = (async () => {
  await loadCatalogs();
  applyLang(storedLang() || systemLang() || FALLBACK);
  const sel = $('langSel');
  if (sel && typeof sel.addEventListener === 'function') {
    sel.addEventListener('change', ev => chooseLang(ev.target.value));
  }
  /* The tab comes from the hash, not from a stored state: a
     reload with `#models` lands on `Modelle`, a reload without hash on
     `Flotte`. */
  applyHash();
  await tick();
  /* The warning state on the padlock must be there before the first click (#126):
     feasibility stands only in the admin view, not in /healthz. Once, with
     a key, after the first tick — without a key it costs no request. */
  await loadFeasibility();
  startTick();
  /* The 1 s tick of the deadlines lives beside the 2 s patch: it writes only the text
     of the `data-deadline` elements and re-renders no block (#34). */
  startDeadlines();
})();

/* Exported for the layout test (tests/test_dashboard.py): the render functions
   are pure string builders, so a DOM stub can measure what they produce. */
globalThis.RIPPLE = {
  renderFleet, renderModels, renderDist, renderThreads, renderLog,
  /* The seam of the distribution block (#202): the key and the note it
     means — as a public surface, so a test can name the rule
     instead of searching for it in the markup. */
  distKey, distNote,
  /* The history (#101): the short form of a thread key, the predicate of the
     three filters, the one writer of the filter state and the two selections
     the tick fills from the buffer — measured instead of judged by the picture. */
  logShortSid, logMatch, logSetFilter, fillLogFilters,
  get logFilter() { return logFilter; },
  renderParams, renderLegend, renderBanners, render, tick, apply, setDim,
  /* The update offer (#123): the one string builder, measured against a payload
     in both languages instead of being eyeballed in a browser. */
  renderUpdate,
  /* The parameter block (#78): the two tables (with and without `editable`), the
     path check, the reading of a typed value and the three calls a
     row triggers — the test measures payload and URL, not the intent. */
  paramsTableLegacy, paramsTableLive, paramsPattern, paramsEditable,
  paramsNullable, paramsOverridden, paramsRead, paramsSubmit, paramsReset,
  paramsCommit, paramsKey, paramsWeightQuestion,
  /* The tachograph (#83): the two series, their geometry and the block
     a card draws — the tests compute the drawn points against
     the numbers of the contract, instead of judging a picture. */
  sparkline, hostSeries, seriesRows, seriesPath, seriesDots, seriesGeom, windowLabel,
  seriesValueAt, liveRates,
  /* The one rate of the card (#237): its state (number, word, age) and the
     two rates of a distribution row from one bucket. */
  rateState, modelRates,
  /* The pointer on the curve (#102): the index from a pointer position, the
     readout of a bucket and the state a patch must carry along. */
  sparkIndex, sparkReadout, sparkValue, sparkX, sparkHoverSet, sparkHoverClear, sparkMove,
  get sparkHover() { return sparkHover; },
  SPARK_W, SPARK_H, SPARK_PAD, SPARK_FLOOR, SPARK_HOLD,
  /* The slots cell's load sentence (#224): the cell renders it against a
     payload with and without a measurement. */
  slotLoad,
  maintControl, maintenance, maintenanceClear, maintLine,
  policyControl, modelPolicy, policyLine, policyPath,
  lockButton, lockTip, lockPath, lockLine, modelLock, lockWarn,
  applyFeasibility, loadFeasibility,
  renderPolicyPanel, loadPolicyOrphans, policyOrphanRow,
  renderReplication, replicationCheck, replicationStart, replicationCancel,
  replState,
  /* The per-host ledger (#33): the block, the one click behind the admin key and
     the formatters its cells use. */
  renderLoad, loadReset, loadResetAsk, loadToggleIdle, loadSetHideIdle, loadDur, loadWhen,
  loadShare, LOAD_STATES, LOAD_WORK,
  /* #343: the period bar at the head of §2 and the "hide models without
     traffic" toggle — both measured through the real functions. */
  renderPeriodBar, distToggleHideIdle, distShowIdle,
  get distHideIdle() { return distHideIdle; },
  distSetHideIdle: (v, quiet) => { distHideIdle = !!v; distIdleOpen = false;
    if (!quiet) repaintDist(); },
  distOpenIdle: () => { distIdleOpen = true; },
  /* The period of the block (#259): the table of the five tokens, the path into
     storage and the span that stands in the sublines. */
  loadSetPeriod, loadPeriodTokens, storedLoadPeriod, LOAD_PERIODS, loadSpanDur,
  /* The delete control of a thread (#35): the click behind the admin key. */
  threadDelete,
  /* The source of a thread in the chip (#103): `new` is the birth, not the
     life — the test calls the rule directly instead of searching for it in the markup. */
  threadSource,
  /* The restart control (#25): the panel, the click, the wait after the 202 and
     the state the page keeps — the request accounting is measured through them. */
  renderRestart, restartNow, restartForce, restartState, waitForRestart,
  isNewProcess, startTick, stopTick, RESTART_PATH,
  /* The refusal cause as a code (#29): the catalog lookup and the block that
     renders it, so the harness measures all five codes instead of one. */
  restartReason, restartWhy, RESTART_REASONS,
  /* i18n (#17): `t`, the language switch and the two formatters are the page's
     public surface — the tests drive them directly instead of guessing at the
     catalogs. */
  t, chooseLang, applyLang, fillShell, loadCatalogs, LANGS, nf, clock,
  get lang() { return lang; },
  get catalogs() { return catalogs; },
  /* The tabs (#56, five since #73): the catalog of the five, the path from hash into
     the page and the pure view that describes bar and panels —
     measured, not judged by the picture. */
  TABS, DEFAULT_TAB, hashTab, tabView, setTab, applyHash, paintTabs,
  get activeTab() { return activeTab; },
  /* The node tab (#71): the preview, the search, the drain dialog and the
     state they share — so the harness measures "what is typed survives the
     tick" instead of believing it. */
  renderNodePreview, renderNodeFound, renderNodeDrain, renderNodeList,
  renderNodeMsg, nodePreview, nodeScan, nodeAdd, nodeCancel, nodePick,
  nodeAskRemove, nodeDrainConfirm, nodeDrainDisable, nodeDrainCancel,
  nodeError, nodeRunning, nodeReadDraft, nodeInputChanged, paintNodes,
  applyNode, NODE_STEPS, NODE_ROLES, nodeState,
  /* The deadlines (#34): the clock the page counts against, the two texts and
     the 1 s ticker — measured directly instead of guessing at a timer. */
  anchorClock, pageNow, deadlineText, paintDeadlines, startDeadlines,
  countdown, countdownMin,
  get clockOffset() { return clockOffset; },
  /* The admin mode in the masthead (#130): the chip, the one field, the
     verification before display and the logout path — the test drives the
     states through the real functions and measures what lands in storage. */
  adminPaint, adminOpen, adminToggle, adminSubmit, adminSignOut, adminBooted,
  adminSay, adminIsOpen,
  get adminState() { return adminState; },
  ready,
};
