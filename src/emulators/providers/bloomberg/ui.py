"""Self-contained amber-on-black Bloomberg Terminal inspired desktop HTML shell."""

from __future__ import annotations

import json

_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BLOOMBERG TERMINAL — Synthetic Desktop</title>
<style>
:root {
  --bg: #000000;
  --panel: #090b0e;
  --panel-alt: #0f1217;
  --panel-hdr: #141820;
  --border: #2b2416;
  --border-hi: #6e4f16;
  --amber: #ff9f1c;
  --amber-bright: #ffbe3b;
  --amber-dim: #b87314;
  --yellow: #ffd166;
  --cyan: #4cc9f0;
  --green: #00d26a;
  --red: #ff4d4f;
  --text: #f3e4c6;
  --muted: #9b8a6b;
  --row-hover: #1a150b;
  --row-sel: #281e0b;
  --font: 'Cascadia Mono', 'Consolas', 'SFMono-Regular', 'Liberation Mono', 'DejaVu Sans Mono', monospace;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  width: 100%;
  height: 100%;
  background: var(--bg);
  color: var(--text);
  font-family: var(--font);
  font-size: 12px;
  line-height: 1.35;
  overflow: hidden;
  font-variant-numeric: tabular-nums;
}
button, input {
  font-family: inherit;
  font-size: 12px;
}
.shell {
  display: grid;
  grid-template-rows: 36px 28px 1fr 24px;
  height: 100vh;
  width: 100vw;
  background: var(--bg);
}
/* Top command bar */
.cmd-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  background: #0d1016;
  border-bottom: 1px solid var(--border-hi);
}
.brand {
  background: var(--amber);
  color: #000;
  font-weight: 700;
  padding: 2px 7px;
  letter-spacing: 0.06em;
  white-space: nowrap;
}
.active-pill {
  background: #1c1507;
  border: 1px solid var(--amber-dim);
  color: var(--yellow);
  padding: 2px 7px;
  font-weight: 700;
  white-space: nowrap;
}
.cmd-form {
  display: flex;
  align-items: center;
  flex: 1;
  min-width: 180px;
  background: #000;
  border: 1px solid var(--amber);
  padding: 0 4px;
}
.cmd-prompt {
  color: var(--amber-bright);
  font-weight: 700;
  margin-right: 6px;
  user-select: none;
}
.cmd-input {
  flex: 1;
  background: transparent;
  border: 0;
  color: var(--amber-bright);
  outline: none;
  padding: 4px 2px;
  text-transform: uppercase;
  caret-color: var(--amber-bright);
}
.cmd-input::placeholder {
  color: #6b5835;
  text-transform: none;
}
.btn-go {
  background: #0f3d1e;
  color: var(--green);
  border: 1px solid var(--green);
  padding: 3px 10px;
  font-weight: 700;
  cursor: pointer;
  letter-spacing: 0.04em;
}
.btn-go:hover, .btn-go:focus-visible {
  background: var(--green);
  color: #000;
  outline: none;
}
.user-box {
  display: flex;
  align-items: center;
  gap: 4px;
  color: var(--muted);
  white-space: nowrap;
}
.user-badge {
  color: var(--cyan);
  font-weight: 700;
  border: 1px solid #1b3b4b;
  background: #07151c;
  padding: 2px 6px;
}
.user-switch {
  width: 68px;
  background: #000;
  color: var(--amber);
  border: 1px solid var(--border-hi);
  padding: 2px 5px;
  outline: none;
}
.user-switch:focus { border-color: var(--amber-bright); }
.btn-mini {
  background: #15120b;
  color: var(--amber);
  border: 1px solid var(--border-hi);
  padding: 2px 7px;
  cursor: pointer;
  white-space: nowrap;
}
.btn-mini:hover, .btn-mini:focus-visible {
  background: var(--amber);
  color: #000;
  outline: none;
}
.clock-readout {
  color: var(--amber-dim);
  white-space: nowrap;
  font-weight: 700;
}
/* Function key strip */
.fkey-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 2px 8px;
  background: #080a0d;
  border-bottom: 1px solid var(--border);
  overflow-x: auto;
}
.fkey-group {
  display: flex;
  align-items: center;
  gap: 4px;
}
.fkey {
  background: #13110c;
  border: 1px solid var(--border-hi);
  color: var(--amber);
  padding: 2px 7px;
  cursor: pointer;
  font-size: 11px;
  white-space: nowrap;
}
.fkey:hover, .fkey:focus-visible {
  background: #2b200a;
  color: var(--amber-bright);
  outline: none;
}
.fkey.active {
  background: var(--amber);
  color: #000;
  font-weight: 700;
}
.fkey.yellow {
  border-color: #7c6419;
  color: var(--yellow);
}
.fkey.cyan {
  border-color: #1f4d61;
  color: var(--cyan);
}
/* Main 3-pane desktop grid */
.workspace {
  display: grid;
  grid-template-columns: 245px 1fr 270px;
  min-height: 0;
  height: 100%;
  overflow: hidden;
}
@media (max-width: 1100px) {
  .workspace { grid-template-columns: 210px 1fr 220px; }
}
@media (max-width: 860px) {
  .workspace { grid-template-columns: 190px 1fr; }
  .rail-right { display: none; }
}
.pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  background: var(--panel);
  border-right: 1px solid var(--border);
}
.pane:last-child { border-right: 0; }
.pane-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 4px 8px;
  background: var(--panel-hdr);
  border-bottom: 1px solid var(--border-hi);
  color: var(--amber);
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  font-size: 11px;
}
.pane-sub {
  padding: 4px 6px;
  border-bottom: 1px solid var(--border);
  background: #06080b;
  display: flex;
  gap: 4px;
}
.filter-input {
  width: 100%;
  background: #000;
  color: var(--amber-bright);
  border: 1px solid var(--border-hi);
  padding: 3px 6px;
  outline: none;
  font-size: 11px;
}
.filter-input:focus { border-color: var(--amber-bright); }
.scroll {
  flex: 1;
  overflow: auto;
  min-height: 0;
}
/* Dense tables */
table.bbg-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11px;
}
table.bbg-table th {
  position: sticky;
  top: 0;
  background: #12151c;
  color: var(--amber);
  text-align: left;
  padding: 4px 6px;
  border-bottom: 1px solid var(--border-hi);
  font-weight: 700;
  white-space: nowrap;
  z-index: 1;
}
table.bbg-table th.num, table.bbg-table td.num { text-align: right; }
table.bbg-table td {
  padding: 3px 6px;
  border-bottom: 1px solid #151410;
  white-space: nowrap;
}
table.bbg-table tbody tr {
  cursor: pointer;
}
table.bbg-table tbody tr:hover {
  background: var(--row-hover);
}
table.bbg-table tbody tr.selected {
  background: var(--row-sel);
}
.sym { color: var(--yellow); font-weight: 700; }
.issuer-sub {
  display: block;
  color: var(--muted);
  font-size: 10px;
  max-width: 115px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.up { color: var(--green); }
.down { color: var(--red); }
.flat { color: var(--amber); }
.muted { color: var(--muted); }
.cyan-txt { color: var(--cyan); }
.amber-txt { color: var(--amber-bright); }
/* Main view header */
.main-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  background: #120f08;
  border-bottom: 1px solid var(--amber-dim);
}
.banner-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}
.banner-sec {
  color: var(--yellow);
  font-size: 14px;
  font-weight: 700;
}
.banner-name {
  color: var(--text);
  font-size: 12px;
  font-weight: 700;
}
.banner-fn {
  color: var(--cyan);
  font-size: 11px;
  font-weight: 700;
}
.banner-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}
.main-body {
  flex: 1;
  overflow: auto;
  padding: 8px 10px;
  min-height: 0;
}
/* DES layout */
.quote-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(105px, 1fr));
  gap: 4px;
  margin-bottom: 8px;
}
.kpi-box {
  background: var(--panel-alt);
  border: 1px solid var(--border);
  padding: 5px 7px;
}
.kpi-lbl {
  color: var(--muted);
  font-size: 10px;
  text-transform: uppercase;
}
.kpi-val {
  color: var(--amber-bright);
  font-size: 13px;
  font-weight: 700;
  margin-top: 1px;
}
.des-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
@media (max-width: 980px) {
  .des-grid { grid-template-columns: 1fr; }
}
.card {
  background: var(--panel-alt);
  border: 1px solid var(--border);
  padding: 7px 9px;
}
.card-title {
  color: var(--amber);
  font-weight: 700;
  font-size: 11px;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  border-bottom: 1px solid var(--border);
  padding-bottom: 3px;
  margin-bottom: 6px;
}
.kv-grid {
  display: grid;
  grid-template-columns: 128px 1fr;
  row-gap: 3px;
  column-gap: 8px;
  font-size: 11px;
}
.kv-k { color: var(--muted); }
.kv-v { color: var(--text); word-break: break-word; }
.desc-text {
  margin-top: 7px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
  color: #dfd0b2;
  font-size: 11px;
}
/* GP Chart */
.toolbar-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 6px;
}
.chart-wrap {
  background: #040507;
  border: 1px solid var(--border-hi);
  padding: 6px;
  margin-bottom: 8px;
}
.chart-readout {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 11px;
  color: var(--amber);
  padding-bottom: 4px;
  border-bottom: 1px solid var(--border);
  margin-bottom: 4px;
}
.chart-svg {
  width: 100%;
  height: 310px;
  display: block;
}
/* Right rail split */
.rail-right {
  display: grid;
  grid-template-rows: 1fr 1fr;
  min-height: 0;
  background: var(--panel);
}
.rail-section {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-bottom: 1px solid var(--border-hi);
}
.rail-section:last-child { border-bottom: 0; }
.hist-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.hist-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  padding: 4px 7px;
  border-bottom: 1px solid #151410;
  cursor: pointer;
  font-size: 11px;
}
.hist-item:hover { background: var(--row-hover); }
.hist-cmd {
  color: var(--amber-bright);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.hist-meta {
  color: var(--muted);
  font-size: 10px;
  white-space: nowrap;
}
/* MON inline add form */
.inline-form {
  display: flex;
  gap: 4px;
  align-items: center;
}
.btn-del {
  background: #23090a;
  color: var(--red);
  border: 1px solid #6b1d20;
  padding: 1px 5px;
  cursor: pointer;
  font-size: 10px;
}
.btn-del:hover {
  background: var(--red);
  color: #000;
}
/* HELP cards */
.help-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
@media (max-width: 980px) {
  .help-grid { grid-template-columns: 1fr; }
}
.ex-btn {
  display: inline-block;
  margin: 2px 4px 2px 0;
  background: #161106;
  color: var(--yellow);
  border: 1px solid var(--border-hi);
  padding: 2px 7px;
  cursor: pointer;
  font-size: 11px;
}
.ex-btn:hover {
  background: var(--amber);
  color: #000;
}
/* Status bar */
.status-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 2px 8px;
  background: #0c0a06;
  border-top: 1px solid var(--border-hi);
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
}
.status-msg {
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--amber);
}
.status-msg.err { color: var(--red); font-weight: 700; }
.status-msg.ok { color: var(--green); }
</style>
</head>
<body>
<div class="shell">
  <header class="cmd-bar">
    <span class="brand">BBG SYNTH</span>
    <span class="active-pill" id="active-sec-pill">HAG US Equity</span>
    <form class="cmd-form" id="cmd-form" autocomplete="off">
      <span class="cmd-prompt">&gt;</span>
      <input
        id="cmd-input"
        class="cmd-input"
        type="text"
        aria-label="Bloomberg command line"
        placeholder="Type command: HAG001 US Equity DES, GP 3M, HP, MON ADD HAG005, HELP"
        spellcheck="false"
      >
      <button type="submit" class="btn-go" id="btn-go" title="Execute command (Enter)">&lt;GO&gt;</button>
    </form>
    <div class="user-box">
      <span class="user-badge" id="user-badge">AUTH...</span>
      <input
        id="user-switch-input"
        class="user-switch"
        type="text"
        aria-label="Switch synthetic employee ID"
        title="Enter employee ID (e.g. p001, p018) and click USR"
        placeholder="p001"
      >
      <button type="button" class="btn-mini" id="btn-user-switch" title="Authenticate as employee ID">USR</button>
    </div>
    <span class="clock-readout" id="clock-readout">--:--:--</span>
  </header>

  <nav class="fkey-bar" aria-label="Function keys">
    <div class="fkey-group" id="fkey-group">
      <button type="button" class="fkey cyan" data-cmd="HELP">F1 HELP</button>
      <button type="button" class="fkey" data-fn="DES" data-cmd="DES">F2 DES</button>
      <button type="button" class="fkey" data-fn="GP" data-cmd="GP">F3 GP</button>
      <button type="button" class="fkey" data-fn="HP" data-cmd="HP">F4 HP</button>
      <button type="button" class="fkey" data-fn="MON" data-cmd="MON">F5 MON</button>
      <button type="button" class="fkey" data-fn="HISTORY" data-cmd="HISTORY">F6 HIST</button>
      <button type="button" class="fkey yellow" id="btn-equity-key">F8 EQUITY</button>
    </div>
    <div class="fkey-group">
      <span class="muted">KEYS: [/] CMD · [ENTER] GO · [↑/↓] HISTORY · [ESC] CLEAR</span>
    </div>
  </nav>

  <div class="workspace">
    <aside class="pane" aria-label="Security picker">
      <div class="pane-hdr">
        <span>SECURITIES (US EQUITY)</span>
        <span id="sec-count" class="muted">0</span>
      </div>
      <div class="pane-sub">
        <input
          id="sec-filter"
          class="filter-input"
          type="text"
          aria-label="Filter securities"
          placeholder="Filter ticker or issuer..."
        >
      </div>
      <div class="scroll">
        <table class="bbg-table" aria-label="Security list">
          <thead>
            <tr>
              <th>TICKER</th>
              <th class="num">LAST</th>
              <th class="num">CHG%</th>
            </tr>
          </thead>
          <tbody id="sec-tbody"></tbody>
        </table>
      </div>
    </aside>

    <main class="pane" aria-label="Terminal workspace">
      <div class="main-banner">
        <div class="banner-title">
          <span class="banner-sec" id="banner-sec">HAG US Equity</span>
          <span class="banner-name" id="banner-name">Loading...</span>
          <span class="banner-fn" id="banner-fn">DES</span>
        </div>
        <div class="banner-actions" id="banner-actions"></div>
      </div>
      <div class="main-body" id="main-body"></div>
    </main>

    <aside class="rail-right" aria-label="Monitor and command history">
      <section class="rail-section">
        <div class="pane-hdr">
          <span>MON WATCHLIST</span>
          <span id="mon-count" class="muted">0</span>
        </div>
        <div class="pane-sub">
          <form class="inline-form" id="rail-mon-form" style="width:100%">
            <input
              id="rail-mon-input"
              class="filter-input"
              type="text"
              aria-label="Add ticker to watchlist"
              placeholder="Add ticker (e.g. HAG005)"
            >
            <button type="submit" class="btn-mini">+MON</button>
          </form>
        </div>
        <div class="scroll">
          <table class="bbg-table" aria-label="Compact watchlist">
            <thead>
              <tr>
                <th>SYM</th>
                <th class="num">LAST</th>
                <th class="num">CHG%</th>
                <th></th>
              </tr>
            </thead>
            <tbody id="rail-mon-tbody"></tbody>
          </table>
        </div>
      </section>

      <section class="rail-section">
        <div class="pane-hdr">
          <span>COMMAND HISTORY</span>
          <button type="button" class="btn-mini" id="btn-clear-hist" title="Clear command history">CLR</button>
        </div>
        <div class="scroll">
          <ul class="hist-list" id="rail-hist-list"></ul>
        </div>
      </section>
    </aside>
  </div>

  <footer class="status-bar">
    <span class="status-msg" id="status-msg">Initializing Bloomberg synthetic terminal...</span>
    <span id="auth-mode">AUTH: BEARER (MEMORY) · HALCYON SYNTHETIC FEED · OFFLINE</span>
  </footer>
</div>

<script id="bbg-boot" type="application/json">__BOOT_JSON__</script>
<script>
(function () {
  'use strict';

  const bootEl = document.getElementById('bbg-boot');
  const boot = bootEl ? JSON.parse(bootEl.textContent || '{}') : {};

  // Bearer token lives strictly in JS closure memory — never persisted to storage or DOM.
  let bearerToken = null;
  let currentUserId = boot.default_user || 'p001';
  let currentUser = null;
  let securities = [];
  let watchlist = [];
  let historyEntries = [];
  let activeSecurity = 'HAG US Equity';
  let activeView = 'DES';
  let activeGpRange = '3M';
  let activeHpDays = 30;
  let histNavIdx = -1;
  let histDraft = '';

  const elActivePill = document.getElementById('active-sec-pill');
  const elCmdForm = document.getElementById('cmd-form');
  const elCmdInput = document.getElementById('cmd-input');
  const elUserBadge = document.getElementById('user-badge');
  const elUserSwitch = document.getElementById('user-switch-input');
  const elBtnUserSwitch = document.getElementById('btn-user-switch');
  const elClock = document.getElementById('clock-readout');
  const elSecFilter = document.getElementById('sec-filter');
  const elSecCount = document.getElementById('sec-count');
  const elSecTbody = document.getElementById('sec-tbody');
  const elBannerSec = document.getElementById('banner-sec');
  const elBannerName = document.getElementById('banner-name');
  const elBannerFn = document.getElementById('banner-fn');
  const elBannerActions = document.getElementById('banner-actions');
  const elMainBody = document.getElementById('main-body');
  const elMonCount = document.getElementById('mon-count');
  const elRailMonForm = document.getElementById('rail-mon-form');
  const elRailMonInput = document.getElementById('rail-mon-input');
  const elRailMonTbody = document.getElementById('rail-mon-tbody');
  const elRailHistList = document.getElementById('rail-hist-list');
  const elBtnClearHist = document.getElementById('btn-clear-hist');
  const elStatusMsg = document.getElementById('status-msg');
  const elFkeyGroup = document.getElementById('fkey-group');
  const elBtnEquityKey = document.getElementById('btn-equity-key');

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v !== null && v !== undefined) {
          node.setAttribute(k, String(v));
        }
      }
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function svgEl(tag, attrs, text) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v !== null && v !== undefined) {
          node.setAttribute(k, String(v));
        }
      }
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function setStatus(msg, kind) {
    elStatusMsg.textContent = msg;
    elStatusMsg.className = 'status-msg' + (kind ? ' ' + kind : '');
  }

  function fmtNum(val, decimals) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return '--';
    return Number(val).toFixed(decimals === undefined ? 2 : decimals);
  }

  function fmtInt(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return '--';
    return Math.round(Number(val)).toLocaleString('en-US');
  }

  function fmtSigned(val, suffix) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return '--';
    const n = Number(val);
    const sign = n > 0 ? '+' : '';
    return sign + n.toFixed(2) + (suffix || '');
  }

  function deltaClass(val) {
    const n = Number(val);
    if (n > 0) return 'up';
    if (n < 0) return 'down';
    return 'flat';
  }

  function fmtCompact(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return '--';
    if (n >= 1e9) return '$' + (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return '$' + (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return '$' + (n / 1e3).toFixed(1) + 'K';
    return '$' + n.toFixed(0);
  }

  function extractError(body, status) {
    if (body && body.error && body.error.message) return body.error.message;
    if (body && typeof body.detail === 'string') return body.detail;
    return 'HTTP ' + status + ' error';
  }

  async function mintToken(userId) {
    const res = await fetch('./_emulator/tokens', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: userId }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.access_token) {
      throw new Error(extractError(data, res.status));
    }
    return data.access_token;
  }

  async function api(method, relPath, body, tokenOverride) {
    const headers = { Accept: 'application/json' };
    const tok = tokenOverride !== undefined ? tokenOverride : bearerToken;
    if (tok) {
      headers.Authorization = 'Bearer ' + tok;
    }
    const opts = { method, headers };
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(relPath, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(extractError(data, res.status));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function inWatchlist(ticker) {
    const t = String(ticker || '').toUpperCase().split(' ')[0];
    return watchlist.some((item) => item.ticker === t);
  }

  function updateFkeyHighlight() {
    elFkeyGroup.querySelectorAll('.fkey[data-fn]').forEach((btn) => {
      btn.classList.toggle('active', btn.getAttribute('data-fn') === activeView);
    });
  }

  function renderSecurities() {
    const needle = elSecFilter.value.trim().toLowerCase();
    const filtered = securities.filter((s) => {
      if (!needle) return true;
      return (
        s.ticker.toLowerCase().includes(needle) ||
        s.bbg_ticker.toLowerCase().includes(needle) ||
        s.name.toLowerCase().includes(needle)
      );
    });
    elSecCount.textContent = filtered.length + '/' + securities.length;
    const frag = document.createDocumentFragment();
    const activeTicker = activeSecurity.split(' ')[0];
    if (!filtered.length) {
      const tr = el('tr');
      const td = el('td', { colspan: '3', class: 'muted' }, 'No matching securities.');
      tr.appendChild(td);
      frag.appendChild(tr);
    } else {
      for (const s of filtered) {
        const tr = el('tr', {
          class: s.ticker === activeTicker ? 'selected' : '',
          tabindex: '0',
          'data-ticker': s.ticker,
        });
        const tdSym = el('td');
        const star = inWatchlist(s.ticker) ? '★ ' : '';
        tdSym.appendChild(el('span', { class: 'sym' }, star + s.ticker));
        tdSym.appendChild(el('span', { class: 'issuer-sub' }, s.name));
        const tdPx = el('td', { class: 'num amber-txt' }, fmtNum(s.last_price, 2));
        const tdChg = el('td', { class: 'num ' + deltaClass(s.change_pct) }, fmtSigned(s.change_pct, '%'));
        tr.appendChild(tdSym);
        tr.appendChild(tdPx);
        tr.appendChild(tdChg);
        const openRow = () => {
          const fn = activeView === 'GP' || activeView === 'HP' ? activeView : 'DES';
          runCommand(s.bbg_ticker + ' ' + fn);
        };
        tr.addEventListener('click', openRow);
        tr.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault();
            openRow();
          }
        });
        frag.appendChild(tr);
      }
    }
    elSecTbody.replaceChildren(frag);
  }

  function renderRailWatchlist() {
    elMonCount.textContent = String(watchlist.length);
    const frag = document.createDocumentFragment();
    if (!watchlist.length) {
      const tr = el('tr');
      tr.appendChild(el('td', { colspan: '4', class: 'muted' }, 'Watchlist empty.'));
      frag.appendChild(tr);
    } else {
      for (const item of watchlist) {
        const tr = el('tr');
        tr.appendChild(el('td', { class: 'sym' }, item.ticker));
        tr.appendChild(el('td', { class: 'num amber-txt' }, fmtNum(item.last_price, 2)));
        tr.appendChild(el('td', { class: 'num ' + deltaClass(item.change_pct) }, fmtSigned(item.change_pct, '%')));
        const tdAct = el('td', { class: 'num' });
        const delBtn = el('button', { type: 'button', class: 'btn-del', title: 'Remove from MON' }, '×');
        delBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          removeWatchlistTicker(item.ticker);
        });
        tdAct.appendChild(delBtn);
        tr.appendChild(tdAct);
        tr.addEventListener('click', () => runCommand(item.bbg_ticker + ' DES'));
        frag.appendChild(tr);
      }
    }
    elRailMonTbody.replaceChildren(frag);
    renderSecurities();
  }

  function renderRailHistory() {
    const frag = document.createDocumentFragment();
    const recent = [...historyEntries].reverse();
    if (!recent.length) {
      frag.appendChild(el('li', { class: 'hist-item muted' }, 'No commands yet.'));
    } else {
      for (const entry of recent.slice(0, 40)) {
        const li = el('li', { class: 'hist-item', title: 'Click to re-run: ' + entry.command });
        li.appendChild(el('span', { class: 'hist-cmd' }, entry.command));
        li.appendChild(el('span', { class: 'hist-meta' }, entry.view || 'CMD'));
        li.addEventListener('click', () => runCommand(entry.command));
        frag.appendChild(li);
      }
    }
    elRailHistList.replaceChildren(frag);
  }

  function renderBanner(secLabel, nameLabel, fnLabel, securityObj) {
    elBannerSec.textContent = secLabel;
    elBannerName.textContent = nameLabel;
    elBannerFn.textContent = fnLabel;
    elActivePill.textContent = activeSecurity;

    const frag = document.createDocumentFragment();
    if (securityObj && securityObj.ticker) {
      for (const fn of ['DES', 'GP', 'HP']) {
        const b = el('button', { type: 'button', class: 'btn-mini' }, fn);
        b.addEventListener('click', () => runCommand(securityObj.bbg_ticker + ' ' + fn));
        frag.appendChild(b);
      }
      const watched = inWatchlist(securityObj.ticker);
      const monBtn = el(
        'button',
        { type: 'button', class: 'btn-mini' },
        watched ? '-MON' : '+MON'
      );
      monBtn.addEventListener('click', () => {
        if (watched) {
          removeWatchlistTicker(securityObj.ticker);
        } else {
          addWatchlistTicker(securityObj.ticker);
        }
      });
      frag.appendChild(monBtn);
    }
    elBannerActions.replaceChildren(frag);
  }

  function renderDesView(sec) {
    renderBanner(sec.bbg_ticker, sec.name, 'DES · Security Description', sec);
    const root = document.createDocumentFragment();

    const strip = el('div', { class: 'quote-strip' });
    const kpis = [
      ['LAST', fmtNum(sec.last_price, 2) + ' ' + sec.currency, 'amber-txt'],
      ['CHG / CHG%', fmtSigned(sec.change) + ' (' + fmtSigned(sec.change_pct, '%') + ')', deltaClass(sec.change)],
      ['BID × SIZE', fmtNum(sec.bid_price, 2) + ' × ' + fmtInt(sec.bid_size), ''],
      ['ASK × SIZE', fmtNum(sec.ask_price, 2) + ' × ' + fmtInt(sec.ask_size), ''],
      ['OPEN / PREV', fmtNum(sec.open_price, 2) + ' / ' + fmtNum(sec.prev_close, 2), ''],
      ['DAY RANGE', fmtNum(sec.low_price, 2) + ' – ' + fmtNum(sec.high_price, 2), ''],
      ['VOLUME', fmtInt(sec.volume), 'cyan-txt'],
    ];
    for (const [label, val, cls] of kpis) {
      const box = el('div', { class: 'kpi-box' });
      box.appendChild(el('div', { class: 'kpi-lbl' }, label));
      box.appendChild(el('div', { class: 'kpi-val ' + cls }, val));
      strip.appendChild(box);
    }
    root.appendChild(strip);

    const grid = el('div', { class: 'des-grid' });

    const left = el('section', { class: 'card' });
    left.appendChild(el('div', { class: 'card-title' }, '1) Issuer & Corporate Profile'));
    const lkv = el('div', { class: 'kv-grid' });
    const leftPairs = [
      ['Issuer', sec.name],
      ['Legal Name', sec.legal_name],
      ['Industry', sec.industry],
      ['Headquarters', sec.headquarters],
      ['Employees', fmtInt(sec.employees)],
      ['Annual Revenue', fmtCompact(sec.annual_revenue)],
      ['Website', sec.website],
      ['Status / Rating', sec.status + ' / ' + sec.rating],
      ['Last Trade', sec.last_trade_time],
    ];
    for (const [k, v] of leftPairs) {
      lkv.appendChild(el('div', { class: 'kv-k' }, k));
      lkv.appendChild(el('div', { class: 'kv-v' }, v || '--'));
    }
    left.appendChild(lkv);
    if (sec.description) {
      left.appendChild(el('div', { class: 'desc-text' }, sec.description));
    }

    const right = el('section', { class: 'card' });
    right.appendChild(el('div', { class: 'card-title' }, '2) Identifiers & Valuation Metrics'));
    const rkv = el('div', { class: 'kv-grid' });
    const rightPairs = [
      ['BBG Ticker', sec.bbg_ticker],
      ['FIGI', sec.figi],
      ['ISIN', sec.isin],
      ['CUSIP', sec.cusip],
      ['Exchange / CCY', sec.exchange + ' (' + sec.currency + ')'],
      ['Market Cap', fmtCompact(sec.market_cap)],
      ['Shares Out', fmtInt(sec.shares_outstanding)],
      ['P/E Ratio / EPS', fmtNum(sec.pe_ratio, 1) + 'x / $' + fmtNum(sec.eps, 2)],
      ['Div Yield / Beta', fmtNum(sec.dividend_yield, 2) + '% / ' + fmtNum(sec.beta, 2)],
      ['52W Range', fmtNum(sec.week_52_low, 2) + ' – ' + fmtNum(sec.week_52_high, 2)],
      ['30D Avg Volume', fmtInt(sec.avg_volume_30d)],
    ];
    for (const [k, v] of rightPairs) {
      rkv.appendChild(el('div', { class: 'kv-k' }, k));
      rkv.appendChild(el('div', { class: 'kv-v' }, v || '--'));
    }
    right.appendChild(rkv);

    grid.appendChild(left);
    grid.appendChild(right);
    root.appendChild(grid);
    elMainBody.replaceChildren(root);
  }

  function renderGpView(payload) {
    const sec = payload.security;
    const bars = payload.bars || [];
    const summary = payload.summary || {};
    activeGpRange = payload.range || activeGpRange;
    renderBanner(sec.bbg_ticker, sec.name, 'GP · Price Graph (' + activeGpRange + ')', sec);

    const root = document.createDocumentFragment();

    const toolbar = el('div', { class: 'toolbar-row' });
    const leftGroup = el('div', { class: 'fkey-group' });
    for (const rng of ['1M', '3M', '6M', '1Y']) {
      const btn = el(
        'button',
        { type: 'button', class: 'fkey' + (activeGpRange === rng ? ' active' : '') },
        rng
      );
      btn.addEventListener('click', () => runCommand(sec.bbg_ticker + ' GP ' + rng));
      leftGroup.appendChild(btn);
    }
    toolbar.appendChild(leftGroup);
    toolbar.appendChild(
      el(
        'span',
        { class: 'muted' },
        'AMBER: CLOSE  ·  CYAN: SMA-10  ·  BARS: VOLUME  ·  POINTS: ' + bars.length
      )
    );
    root.appendChild(toolbar);

    const strip = el('div', { class: 'quote-strip' });
    const kpis = [
      ['LAST CLOSE', fmtNum(sec.last_price, 2), 'amber-txt'],
      ['PERIOD RETURN', fmtSigned(summary.period_return_pct, '%'), deltaClass(summary.period_return_pct)],
      ['PERIOD HIGH', fmtNum(summary.period_high, 2), 'up'],
      ['PERIOD LOW', fmtNum(summary.period_low, 2), 'down'],
      ['AVG VOLUME', fmtInt(summary.avg_volume), 'cyan-txt'],
    ];
    for (const [label, val, cls] of kpis) {
      const box = el('div', { class: 'kpi-box' });
      box.appendChild(el('div', { class: 'kpi-lbl' }, label));
      box.appendChild(el('div', { class: 'kpi-val ' + cls }, val));
      strip.appendChild(box);
    }
    root.appendChild(strip);

    const wrap = el('div', { class: 'chart-wrap' });
    const readout = el('div', { class: 'chart-readout', id: 'gp-readout' });
    const updateReadout = (b) => {
      readout.replaceChildren(
        el('span', { class: 'amber-txt' }, 'DATE ' + b.date),
        el('span', null, 'O ' + fmtNum(b.open, 2)),
        el('span', { class: 'up' }, 'H ' + fmtNum(b.high, 2)),
        el('span', { class: 'down' }, 'L ' + fmtNum(b.low, 2)),
        el('span', { class: 'amber-txt' }, 'C ' + fmtNum(b.close, 2)),
        el('span', { class: 'cyan-txt' }, 'SMA10 ' + fmtNum(b.sma_10, 2)),
        el('span', { class: 'muted' }, 'VOL ' + fmtInt(b.volume))
      );
    };
    if (bars.length) {
      updateReadout(bars[bars.length - 1]);
    } else {
      readout.textContent = 'No price bars available.';
    }
    wrap.appendChild(readout);

    if (bars.length >= 2) {
      const W = 780;
      const H = 300;
      const padL = 12;
      const padR = 64;
      const padT = 14;
      const priceH = 195;
      const volTop = 222;
      const volH = 54;
      const plotW = W - padL - padR;

      let minP = Infinity;
      let maxP = -Infinity;
      let maxVol = 1;
      for (const b of bars) {
        if (b.low < minP) minP = b.low;
        if (b.high > maxP) maxP = b.high;
        if (b.volume > maxVol) maxVol = b.volume;
      }
      if (maxP <= minP) {
        maxP = minP + 1;
      }
      const spanP = maxP - minP;
      const xOf = (idx) => padL + (idx / (bars.length - 1)) * plotW;
      const yOf = (p) => padT + ((maxP - p) / spanP) * priceH;

      const svg = svgEl('svg', {
        class: 'chart-svg',
        viewBox: '0 0 ' + W + ' ' + H,
        role: 'img',
        'aria-label': sec.bbg_ticker + ' historical price chart',
      });

      // Horizontal price grid + right-axis labels
      for (let g = 0; g <= 4; g++) {
        const y = padT + (g / 4) * priceH;
        const pVal = maxP - (g / 4) * spanP;
        svg.appendChild(svgEl('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#221c10', 'stroke-width': '1' }));
        svg.appendChild(
          svgEl('text', { x: W - padR + 6, y: y + 3, fill: '#b87314', 'font-size': '10' }, pVal.toFixed(2))
        );
      }

      // Volume baseline + bars
      svg.appendChild(
        svgEl('line', { x1: padL, y1: volTop, x2: W - padR, y2: volTop, stroke: '#2b2416', 'stroke-width': '1' })
      );
      const barW = Math.max(2, plotW / bars.length - 1.5);
      for (let i = 0; i < bars.length; i++) {
        const b = bars[i];
        const vh = Math.max(2, (b.volume / maxVol) * volH);
        const cx = xOf(i);
        const fill = b.change >= 0 ? '#114d2c' : '#571c1e';
        svg.appendChild(
          svgEl('rect', {
            x: (cx - barW / 2).toFixed(1),
            y: (volTop + volH - vh).toFixed(1),
            width: barW.toFixed(1),
            height: vh.toFixed(1),
            fill,
          })
        );
      }

      // Area under close line
      const closePts = bars.map((b, i) => xOf(i).toFixed(1) + ',' + yOf(b.close).toFixed(1));
      const areaPts =
        padL.toFixed(1) + ',' + (padT + priceH).toFixed(1) + ' ' +
        closePts.join(' ') + ' ' +
        (padL + plotW).toFixed(1) + ',' + (padT + priceH).toFixed(1);
      svg.appendChild(svgEl('polygon', { points: areaPts, fill: 'rgba(255, 159, 28, 0.14)' }));

      // SMA-10 cyan line
      const smaPts = bars
        .map((b, i) => (b.sma_10 !== null && b.sma_10 !== undefined ? xOf(i).toFixed(1) + ',' + yOf(b.sma_10).toFixed(1) : null))
        .filter(Boolean);
      if (smaPts.length >= 2) {
        svg.appendChild(
          svgEl('polyline', {
            points: smaPts.join(' '),
            fill: 'none',
            stroke: '#4cc9f0',
            'stroke-width': '1.2',
            'stroke-dasharray': '3,2',
          })
        );
      }

      // Amber close line
      svg.appendChild(
        svgEl('polyline', {
          points: closePts.join(' '),
          fill: 'none',
          stroke: '#ff9f1c',
          'stroke-width': '2',
        })
      );

      // Last price highlight dot
      const lastIdx = bars.length - 1;
      svg.appendChild(
        svgEl('circle', {
          cx: xOf(lastIdx).toFixed(1),
          cy: yOf(bars[lastIdx].close).toFixed(1),
          r: '3.5',
          fill: '#ffbe3b',
        })
      );

      // Date axis ticks
      const tickCount = Math.min(5, bars.length);
      for (let t = 0; t < tickCount; t++) {
        const idx = Math.round((t / (tickCount - 1)) * (bars.length - 1));
        const x = xOf(idx);
        svg.appendChild(
          svgEl(
            'text',
            { x: x.toFixed(1), y: H - 6, fill: '#9b8a6b', 'font-size': '10', 'text-anchor': t === 0 ? 'start' : t === tickCount - 1 ? 'end' : 'middle' },
            bars[idx].date
          )
        );
      }

      // Hover crosshair + invisible hit strips
      const cross = svgEl('line', {
        x1: '0',
        y1: padT,
        x2: '0',
        y2: volTop + volH,
        stroke: '#ffd166',
        'stroke-width': '1',
        'stroke-dasharray': '2,2',
        visibility: 'hidden',
      });
      svg.appendChild(cross);

      const sliceW = plotW / bars.length;
      for (let i = 0; i < bars.length; i++) {
        const b = bars[i];
        const cx = xOf(i);
        const hit = svgEl('rect', {
          x: Math.max(padL, cx - sliceW / 2).toFixed(1),
          y: padT,
          width: Math.max(4, sliceW).toFixed(1),
          height: volTop + volH - padT,
          fill: 'transparent',
        });
        hit.addEventListener('mouseenter', () => {
          cross.setAttribute('x1', cx.toFixed(1));
          cross.setAttribute('x2', cx.toFixed(1));
          cross.setAttribute('visibility', 'visible');
          updateReadout(b);
        });
        svg.appendChild(hit);
      }
      svg.addEventListener('mouseleave', () => {
        cross.setAttribute('visibility', 'hidden');
        updateReadout(bars[bars.length - 1]);
      });

      wrap.appendChild(svg);
    }

    root.appendChild(wrap);
    elMainBody.replaceChildren(root);
  }

  function renderHpView(payload) {
    const sec = payload.security;
    const rows = payload.rows || [];
    const summary = payload.summary || {};
    activeHpDays = payload.days || activeHpDays;
    renderBanner(sec.bbg_ticker, sec.name, 'HP · Historical Prices (' + rows.length + 'D)', sec);

    const root = document.createDocumentFragment();

    const toolbar = el('div', { class: 'toolbar-row' });
    const leftGroup = el('div', { class: 'fkey-group' });
    for (const d of [10, 30, 60, 120]) {
      const btn = el(
        'button',
        { type: 'button', class: 'fkey' + (activeHpDays === d ? ' active' : '') },
        d + 'D'
      );
      btn.addEventListener('click', () => runCommand(sec.bbg_ticker + ' HP ' + d));
      leftGroup.appendChild(btn);
    }
    toolbar.appendChild(leftGroup);
    toolbar.appendChild(
      el(
        'span',
        { class: 'muted' },
        'HIGH ' + fmtNum(summary.period_high, 2) + ' · LOW ' + fmtNum(summary.period_low, 2) +
          ' · RET ' + fmtSigned(summary.period_return_pct, '%') + ' · AVG VOL ' + fmtInt(summary.avg_volume)
      )
    );
    root.appendChild(toolbar);

    const tbl = el('table', { class: 'bbg-table' });
    const thead = el('thead');
    const hdrRow = el('tr');
    for (const [label, isNum] of [
      ['DATE', false],
      ['OPEN', true],
      ['HIGH', true],
      ['LOW', true],
      ['CLOSE', true],
      ['CHG', true],
      ['CHG %', true],
      ['VOLUME', true],
    ]) {
      hdrRow.appendChild(el('th', { class: isNum ? 'num' : '' }, label));
    }
    thead.appendChild(hdrRow);
    tbl.appendChild(thead);

    const tbody = el('tbody');
    for (const r of rows) {
      const tr = el('tr');
      tr.appendChild(el('td', { class: 'amber-txt' }, r.date));
      tr.appendChild(el('td', { class: 'num' }, fmtNum(r.open, 2)));
      tr.appendChild(el('td', { class: 'num up' }, fmtNum(r.high, 2)));
      tr.appendChild(el('td', { class: 'num down' }, fmtNum(r.low, 2)));
      tr.appendChild(el('td', { class: 'num amber-txt' }, fmtNum(r.close, 2)));
      tr.appendChild(el('td', { class: 'num ' + deltaClass(r.change) }, fmtSigned(r.change)));
      tr.appendChild(el('td', { class: 'num ' + deltaClass(r.change_pct) }, fmtSigned(r.change_pct, '%')));
      tr.appendChild(el('td', { class: 'num cyan-txt' }, fmtInt(r.volume)));
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    root.appendChild(tbl);
    elMainBody.replaceChildren(root);
  }

  function renderMonView(payload) {
    watchlist = payload.items || [];
    renderRailWatchlist();
    renderBanner('MON', 'Personal Security Monitor', 'MON · Watchlist (' + watchlist.length + ')', null);

    const root = document.createDocumentFragment();
    const toolbar = el('div', { class: 'toolbar-row' });
    const form = el('form', { class: 'inline-form' });
    const inp = el('input', {
      type: 'text',
      class: 'filter-input',
      style: 'width:210px',
      placeholder: 'Add ticker (e.g. HAG005 US Equity)',
      'aria-label': 'Add security to watchlist',
    });
    const addBtn = el('button', { type: 'submit', class: 'btn-mini' }, 'ADD TO MON');
    form.appendChild(inp);
    form.appendChild(addBtn);
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      const val = inp.value.trim();
      if (val) {
        addWatchlistTicker(val).then(() => {
          inp.value = '';
        });
      }
    });
    toolbar.appendChild(form);
    const upCount = watchlist.filter((i) => i.change > 0).length;
    const dnCount = watchlist.filter((i) => i.change < 0).length;
    toolbar.appendChild(
      el(
        'span',
        { class: 'muted' },
        'TRACKED: ' + watchlist.length + ' · UP: ' + upCount + ' · DOWN: ' + dnCount
      )
    );
    root.appendChild(toolbar);

    const tbl = el('table', { class: 'bbg-table' });
    const thead = el('thead');
    const htr = el('tr');
    for (const [label, isNum] of [
      ['SECURITY', false],
      ['ISSUER', false],
      ['EXCH', false],
      ['LAST', true],
      ['CHG', true],
      ['CHG %', true],
      ['BID', true],
      ['ASK', true],
      ['VOLUME', true],
      ['ACTIONS', true],
    ]) {
      htr.appendChild(el('th', { class: isNum ? 'num' : '' }, label));
    }
    thead.appendChild(htr);
    tbl.appendChild(thead);

    const tbody = el('tbody');
    if (!watchlist.length) {
      const tr = el('tr');
      tr.appendChild(
        el('td', { colspan: '10', class: 'muted' }, 'No securities in monitor. Add one above or run MON ADD HAG.')
      );
      tbody.appendChild(tr);
    } else {
      for (const item of watchlist) {
        const tr = el('tr');
        tr.appendChild(el('td', { class: 'sym' }, item.bbg_ticker));
        tr.appendChild(el('td', null, item.name));
        tr.appendChild(el('td', { class: 'muted' }, item.exchange));
        tr.appendChild(el('td', { class: 'num amber-txt' }, fmtNum(item.last_price, 2)));
        tr.appendChild(el('td', { class: 'num ' + deltaClass(item.change) }, fmtSigned(item.change)));
        tr.appendChild(el('td', { class: 'num ' + deltaClass(item.change_pct) }, fmtSigned(item.change_pct, '%')));
        tr.appendChild(el('td', { class: 'num' }, fmtNum(item.bid_price, 2)));
        tr.appendChild(el('td', { class: 'num' }, fmtNum(item.ask_price, 2)));
        tr.appendChild(el('td', { class: 'num cyan-txt' }, fmtInt(item.volume)));

        const tdAct = el('td', { class: 'num' });
        for (const fn of ['DES', 'GP', 'HP']) {
          const b = el('button', { type: 'button', class: 'btn-mini', style: 'margin-right:3px' }, fn);
          b.addEventListener('click', (ev) => {
            ev.stopPropagation();
            runCommand(item.bbg_ticker + ' ' + fn);
          });
          tdAct.appendChild(b);
        }
        const rem = el('button', { type: 'button', class: 'btn-del' }, 'DEL');
        rem.addEventListener('click', (ev) => {
          ev.stopPropagation();
          removeWatchlistTicker(item.ticker);
        });
        tdAct.appendChild(rem);
        tr.appendChild(tdAct);
        tr.addEventListener('click', () => runCommand(item.bbg_ticker + ' DES'));
        tbody.appendChild(tr);
      }
    }
    tbl.appendChild(tbody);
    root.appendChild(tbl);
    elMainBody.replaceChildren(root);
  }

  function renderHelpView(payload) {
    renderBanner('HELP', 'Terminal Command Reference', 'HELP · Offline Manual', null);
    const root = document.createDocumentFragment();
    const grid = el('div', { class: 'help-grid' });

    const cmdCard = el('section', { class: 'card' });
    cmdCard.appendChild(el('div', { class: 'card-title' }, 'Command Mnemonics'));
    const tbl = el('table', { class: 'bbg-table' });
    const tb = el('tbody');
    for (const c of payload.commands || []) {
      const tr = el('tr');
      tr.appendChild(el('td', { class: 'sym' }, c.syntax));
      tr.appendChild(el('td', null, c.description));
      tr.addEventListener('click', () => {
        if (c.example) runCommand(c.example);
      });
      tb.appendChild(tr);
    }
    tbl.appendChild(tb);
    cmdCard.appendChild(tbl);

    const keyCard = el('section', { class: 'card' });
    keyCard.appendChild(el('div', { class: 'card-title' }, 'Keyboard Shortcuts & Examples'));
    const ktbl = el('table', { class: 'bbg-table' });
    const ktb = el('tbody');
    for (const sc of payload.shortcuts || []) {
      const tr = el('tr');
      tr.appendChild(el('td', { class: 'cyan-txt' }, sc.key));
      tr.appendChild(el('td', null, sc.action));
      ktb.appendChild(tr);
    }
    ktbl.appendChild(ktb);
    keyCard.appendChild(ktbl);

    const exWrap = el('div', { style: 'margin-top:8px' });
    exWrap.appendChild(el('div', { class: 'card-title' }, 'Click To Execute'));
    for (const ex of payload.examples || []) {
      const b = el('button', { type: 'button', class: 'ex-btn' }, ex);
      b.addEventListener('click', () => runCommand(ex));
      exWrap.appendChild(b);
    }
    keyCard.appendChild(exWrap);

    grid.appendChild(cmdCard);
    grid.appendChild(keyCard);
    root.appendChild(grid);
    elMainBody.replaceChildren(root);
  }

  function renderHistoryView(payload) {
    historyEntries = payload.entries || [];
    renderRailHistory();
    renderBanner('HISTORY', 'User Command Log', 'HIST · ' + historyEntries.length + ' Entries', null);
    const root = document.createDocumentFragment();

    const toolbar = el('div', { class: 'toolbar-row' });
    toolbar.appendChild(el('span', { class: 'muted' }, 'Click any command to re-execute it.'));
    const clr = el('button', { type: 'button', class: 'btn-del' }, 'CLEAR HISTORY');
    clr.addEventListener('click', () => clearHistory());
    toolbar.appendChild(clr);
    root.appendChild(toolbar);

    const tbl = el('table', { class: 'bbg-table' });
    const thead = el('thead');
    const htr = el('tr');
    for (const h of ['#', 'EXECUTED AT', 'COMMAND', 'VIEW', 'SECURITY']) {
      htr.appendChild(el('th', null, h));
    }
    thead.appendChild(htr);
    tbl.appendChild(thead);

    const tbody = el('tbody');
    const rev = [...historyEntries].reverse();
    for (let i = 0; i < rev.length; i++) {
      const e = rev[i];
      const tr = el('tr');
      tr.appendChild(el('td', { class: 'muted' }, String(rev.length - i)));
      tr.appendChild(el('td', { class: 'muted' }, e.executed_at));
      tr.appendChild(el('td', { class: 'amber-txt' }, e.command));
      tr.appendChild(el('td', { class: 'cyan-txt' }, e.view || '--'));
      tr.appendChild(el('td', { class: 'sym' }, e.security || '--'));
      tr.addEventListener('click', () => runCommand(e.command));
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    root.appendChild(tbl);
    elMainBody.replaceChildren(root);
  }

  function renderSecfView(payload) {
    const items = payload.securities || [];
    renderBanner('SECF', 'Security Finder', 'SECF · ' + items.length + ' Matches', null);
    const root = document.createDocumentFragment();
    const tbl = el('table', { class: 'bbg-table' });
    const thead = el('thead');
    const htr = el('tr');
    for (const [h, isNum] of [
      ['SECURITY', false],
      ['ISSUER', false],
      ['INDUSTRY', false],
      ['LAST', true],
      ['CHG %', true],
      ['VOLUME', true],
    ]) {
      htr.appendChild(el('th', { class: isNum ? 'num' : '' }, h));
    }
    thead.appendChild(htr);
    tbl.appendChild(thead);

    const tbody = el('tbody');
    for (const s of items) {
      const tr = el('tr');
      tr.appendChild(el('td', { class: 'sym' }, s.bbg_ticker));
      tr.appendChild(el('td', null, s.name));
      tr.appendChild(el('td', { class: 'muted' }, s.industry));
      tr.appendChild(el('td', { class: 'num amber-txt' }, fmtNum(s.last_price, 2)));
      tr.appendChild(el('td', { class: 'num ' + deltaClass(s.change_pct) }, fmtSigned(s.change_pct, '%')));
      tr.appendChild(el('td', { class: 'num cyan-txt' }, fmtInt(s.volume)));
      tr.addEventListener('click', () => runCommand(s.bbg_ticker + ' DES'));
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    root.appendChild(tbl);
    elMainBody.replaceChildren(root);
  }

  async function refreshWatchlist() {
    const res = await api('GET', './v1/watchlist');
    watchlist = res.items || [];
    renderRailWatchlist();
    return res;
  }

  async function refreshHistory() {
    const res = await api('GET', './v1/history');
    historyEntries = res.entries || [];
    renderRailHistory();
    return res;
  }

  async function addWatchlistTicker(rawTicker) {
    try {
      const res = await api('POST', './v1/watchlist', { ticker: rawTicker });
      watchlist = res.items || [];
      renderRailWatchlist();
      setStatus('Added ' + res.added + ' to MON watchlist.', 'ok');
      if (activeView === 'MON') {
        renderMonView(res);
      } else if (activeView === 'DES') {
        const cur = securities.find((s) => s.bbg_ticker === activeSecurity);
        if (cur) renderBanner(cur.bbg_ticker, cur.name, 'DES · Security Description', cur);
      }
    } catch (err) {
      setStatus('MON ADD failed: ' + err.message, 'err');
    }
  }

  async function removeWatchlistTicker(ticker) {
    try {
      const res = await api('DELETE', './v1/watchlist/' + encodeURIComponent(ticker));
      watchlist = res.items || [];
      renderRailWatchlist();
      setStatus('Removed ' + res.removed + ' from MON watchlist.', 'ok');
      if (activeView === 'MON') {
        renderMonView(res);
      } else if (activeView === 'DES') {
        const cur = securities.find((s) => s.bbg_ticker === activeSecurity);
        if (cur) renderBanner(cur.bbg_ticker, cur.name, 'DES · Security Description', cur);
      }
    } catch (err) {
      setStatus('MON DEL failed: ' + err.message, 'err');
    }
  }

  async function clearHistory() {
    try {
      await api('DELETE', './v1/history');
      historyEntries = [];
      histNavIdx = -1;
      renderRailHistory();
      if (activeView === 'HISTORY') {
        renderHistoryView({ entries: [] });
      }
      setStatus('Command history cleared.', 'ok');
    } catch (err) {
      setStatus('Clear history failed: ' + err.message, 'err');
    }
  }

  async function runCommand(rawCmd) {
    const cmd = String(rawCmd || '').trim();
    if (!cmd) return;
    setStatus('Executing: ' + cmd + ' ...');
    try {
      const res = await api('POST', './v1/commands', {
        command: cmd,
        active_security: activeSecurity,
      });
      activeView = res.view || activeView;
      if (res.security) {
        activeSecurity = res.security;
      }
      elActivePill.textContent = activeSecurity;
      updateFkeyHighlight();
      elCmdInput.value = '';
      histNavIdx = -1;
      histDraft = '';

      if (res.view === 'DES') {
        renderDesView(res.data);
      } else if (res.view === 'GP') {
        renderGpView(res.data);
      } else if (res.view === 'HP') {
        renderHpView(res.data);
      } else if (res.view === 'MON') {
        renderMonView(res.data);
      } else if (res.view === 'HELP') {
        renderHelpView(res.data);
      } else if (res.view === 'HISTORY') {
        renderHistoryView(res.data);
      } else if (res.view === 'SECF') {
        renderSecfView(res.data);
      }

      if (res.history) {
        historyEntries = res.history;
        renderRailHistory();
      } else {
        await refreshHistory();
      }
      renderSecurities();
      setStatus(res.message || ('OK: ' + cmd), 'ok');
    } catch (err) {
      setStatus('ERR: ' + err.message, 'err');
    }
  }

  async function openSession(userId) {
    setStatus('Authenticating ' + userId + ' via ./_emulator/tokens ...');
    const nextToken = await mintToken(userId);
    const session = await api('GET', './v1/session', undefined, nextToken);
    bearerToken = nextToken;
    currentUser = session.user;
    currentUserId = currentUser.id;
    elUserBadge.textContent = currentUser.id + ' · ' + currentUser.display_name;
    elUserSwitch.value = currentUser.id;
    elClock.textContent = (session.terminal_time || '').slice(0, 19).replace('T', ' ') + ' UTC';

    const secResp = await api('GET', './v1/securities');
    securities = secResp.securities || [];
    if (securities.length) {
      activeSecurity = securities[0].bbg_ticker;
    }
    await refreshWatchlist();
    await refreshHistory();
    renderSecurities();

    if (securities.length) {
      await runCommand(activeSecurity + ' DES');
    } else {
      await runCommand('HELP');
    }
  }

  // Event wiring
  elCmdForm.addEventListener('submit', (ev) => {
    ev.preventDefault();
    runCommand(elCmdInput.value);
  });

  elCmdInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      if (!historyEntries.length) return;
      if (histNavIdx === -1) {
        histDraft = elCmdInput.value;
        histNavIdx = historyEntries.length - 1;
      } else if (histNavIdx > 0) {
        histNavIdx -= 1;
      }
      elCmdInput.value = historyEntries[histNavIdx].command;
    } else if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      if (histNavIdx === -1) return;
      if (histNavIdx < historyEntries.length - 1) {
        histNavIdx += 1;
        elCmdInput.value = historyEntries[histNavIdx].command;
      } else {
        histNavIdx = -1;
        elCmdInput.value = histDraft;
      }
    } else if (ev.key === 'Escape') {
      ev.preventDefault();
      elCmdInput.value = '';
      histNavIdx = -1;
    }
  });

  elSecFilter.addEventListener('input', () => renderSecurities());

  elRailMonForm.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const val = elRailMonInput.value.trim();
    if (val) {
      addWatchlistTicker(val).then(() => {
        elRailMonInput.value = '';
      });
    }
  });

  elBtnClearHist.addEventListener('click', () => clearHistory());

  elBtnUserSwitch.addEventListener('click', () => {
    const target = elUserSwitch.value.trim();
    if (!target) return;
    openSession(target).catch((err) => {
      setStatus('User switch failed: ' + err.message, 'err');
    });
  });

  elUserSwitch.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      elBtnUserSwitch.click();
    }
  });

  elFkeyGroup.querySelectorAll('.fkey[data-cmd]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const cmd = btn.getAttribute('data-cmd');
      if (cmd) runCommand(cmd);
    });
  });

  elBtnEquityKey.addEventListener('click', () => {
    const val = elCmdInput.value.trim();
    elCmdInput.value = (val ? val + ' ' : '') + 'US Equity ';
    elCmdInput.focus();
  });

  window.addEventListener('keydown', (ev) => {
    const tag = (ev.target && ev.target.tagName) || '';
    const inInput = tag === 'INPUT' || tag === 'TEXTAREA';
    if (ev.key === '/' && !inInput) {
      ev.preventDefault();
      elCmdInput.focus();
      elCmdInput.select();
    } else if (ev.key === 'Escape' && !inInput) {
      ev.preventDefault();
      elCmdInput.focus();
    } else if (ev.key === 'F1') {
      ev.preventDefault();
      runCommand('HELP');
    } else if (ev.key === 'F2') {
      ev.preventDefault();
      runCommand('DES');
    } else if (ev.key === 'F3') {
      ev.preventDefault();
      runCommand('GP');
    } else if (ev.key === 'F4') {
      ev.preventDefault();
      runCommand('HP');
    } else if (ev.key === 'F5') {
      ev.preventDefault();
      runCommand('MON');
    } else if (ev.key === 'F6') {
      ev.preventDefault();
      runCommand('HISTORY');
    } else if (ev.key === 'F8') {
      ev.preventDefault();
      elBtnEquityKey.click();
    }
  });

  // Boot automatically as first synthetic active employee
  openSession(currentUserId).catch((err) => {
    elUserBadge.textContent = 'UNAUTHENTICATED';
    setStatus('Startup auth failed: ' + err.message, 'err');
  });
})();
</script>
</body>
</html>
"""


def render_terminal_html(default_user: str) -> str:
    """Render the offline amber-on-black Bloomberg Terminal desktop shell."""
    boot_json = json.dumps({"default_user": default_user}).replace("<", "\\u003c")
    return _HTML_TEMPLATE.replace("__BOOT_JSON__", boot_json)
