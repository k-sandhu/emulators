"""Self-contained offline CCH Axcess Tax dense desktop workbench served at ``GET /ui``."""

from __future__ import annotations

_DESKTOP_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CCH Axcess Tax — Return Manager (Simulated)</title>
<style>
  :root {
    --navy: #1b365d;
    --navy-dark: #132744;
    --accent: #0076a8;
    --accent-hover: #005f88;
    --ribbon-bg: #f3f6f9;
    --panel-bg: #ffffff;
    --pane-alt: #f7f9fc;
    --border: #c5ced9;
    --border-soft: #dde3ea;
    --text: #1c2733;
    --text-muted: #526273;
    --row-hover: #eaf3f9;
    --row-selected: #d6ebf7;
    --computed-bg: #eef3f8;
    --severe: #b42318;
    --severe-bg: #fef3f2;
    --severe-bd: #fecdca;
    --warn: #b54708;
    --warn-bg: #fffaeb;
    --warn-bd: #fedf89;
    --info: #005f88;
    --info-bg: #eff8ff;
    --info-bd: #b2ddff;
    --ok: #067647;
    --ok-bg: #ecfdf3;
    --ok-bd: #abefc6;
    --font-ui: "Segoe UI", system-ui, -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
    --font-mono: "Cascadia Mono", Consolas, ui-monospace, SFMono-Regular, monospace;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    overflow: hidden;
    font-family: var(--font-ui);
    font-size: 12px;
    color: var(--text);
    background: #e6ecf2;
  }
  button, input, select, textarea {
    font-family: inherit;
    font-size: 12px;
    color: var(--text);
  }
  :focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: -1px;
  }
  .shell {
    display: flex;
    flex-direction: column;
    height: 100vh;
    width: 100vw;
  }
  /* Title bar */
  .titlebar {
    height: 34px;
    background: var(--navy);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 10px;
    flex-shrink: 0;
    border-bottom: 1px solid var(--navy-dark);
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
    font-size: 13px;
    letter-spacing: 0.1px;
  }
  .brand-mark {
    width: 18px;
    height: 18px;
    border-radius: 2px;
    background: var(--accent);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 10px;
    font-weight: 700;
  }
  .title-sub {
    color: #c2d4ea;
    font-weight: 400;
    font-size: 11px;
  }
  .sim-pill {
    background: #fef0c7;
    color: #7a2e0e;
    border: 1px solid #f79009;
    font-size: 10px;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 2px;
    letter-spacing: 0.4px;
  }
  .title-right {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .user-select {
    background: var(--navy-dark);
    color: #fff;
    border: 1px solid #48688f;
    border-radius: 2px;
    padding: 2px 6px;
    font-size: 11px;
  }
  .user-select option {
    background: #fff;
    color: var(--text);
  }
  /* Ribbon toolbar */
  .ribbon {
    min-height: 36px;
    background: var(--ribbon-bg);
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 3px;
    padding: 3px 8px;
    flex-shrink: 0;
  }
  .rb-sep {
    width: 1px;
    height: 22px;
    background: var(--border);
    margin: 0 5px;
  }
  .rb-btn {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 4px 8px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-weight: 500;
    color: var(--text);
    white-space: nowrap;
  }
  .rb-btn:hover:not(:disabled) {
    background: #e1ebf4;
    border-color: #aac3dc;
  }
  .rb-btn.primary {
    background: var(--accent);
    color: #fff;
    border-color: var(--accent-hover);
  }
  .rb-btn.primary:hover:not(:disabled) {
    background: var(--accent-hover);
  }
  .rb-btn.ready {
    background: var(--ok);
    color: #fff;
    border-color: #05603a;
  }
  .rb-btn.ready:hover:not(:disabled) {
    background: #05603a;
  }
  .rb-btn.danger {
    color: var(--severe);
  }
  .rb-btn.danger:hover:not(:disabled) {
    background: var(--severe-bg);
    border-color: var(--severe-bd);
  }
  .rb-btn:disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }
  .rb-kbd {
    font-size: 9px;
    font-family: var(--font-mono);
    color: var(--text-muted);
    background: #e6ecf2;
    border: 1px solid var(--border);
    border-radius: 2px;
    padding: 0 3px;
  }
  .rb-btn.primary .rb-kbd, .rb-btn.ready .rb-kbd {
    color: #e6f4fa;
    background: rgba(255,255,255,0.16);
    border-color: rgba(255,255,255,0.35);
  }
  /* Document tabs */
  .doctabs {
    height: 26px;
    background: #dbe3ec;
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: flex-end;
    padding: 0 6px;
    gap: 2px;
    flex-shrink: 0;
  }
  .doctab {
    height: 23px;
    padding: 0 10px;
    background: #edf1f6;
    border: 1px solid var(--border);
    border-bottom: none;
    border-radius: 2px 2px 0 0;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 11px;
    color: var(--text-muted);
  }
  .doctab.active {
    background: #fff;
    color: var(--navy);
    font-weight: 600;
    height: 24px;
    margin-bottom: -1px;
    border-top: 2px solid var(--accent);
  }
  /* Alert banner */
  .banner {
    padding: 5px 10px;
    font-size: 11px;
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-shrink: 0;
  }
  .banner.hidden { display: none; }
  .banner.error { background: var(--severe-bg); color: var(--severe); border-color: var(--severe-bd); }
  .banner.warn { background: var(--warn-bg); color: var(--warn); border-color: var(--warn-bd); }
  .banner.ok { background: var(--ok-bg); color: var(--ok); border-color: var(--ok-bd); }
  .banner.info { background: var(--info-bg); color: var(--info); border-color: var(--info-bd); }
  .banner-close {
    background: transparent;
    border: 0;
    color: inherit;
    font-weight: 700;
    cursor: pointer;
    padding: 0 4px;
  }
  /* Main body */
  .workspace {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
    background: var(--panel-bg);
  }
  .view {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
  }
  .view.hidden { display: none; }
  /* Return Manager */
  .filterbar {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px;
    padding: 6px 10px;
    background: var(--pane-alt);
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }
  .filterbar label {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: 11px;
    color: var(--text-muted);
  }
  .filterbar input[type="text"], .filterbar select {
    height: 24px;
    padding: 2px 6px;
    border: 1px solid var(--border);
    border-radius: 2px;
    background: #fff;
  }
  .kpi-strip {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(125px, 1fr));
    border-bottom: 1px solid var(--border);
    background: #f9fbfd;
    flex-shrink: 0;
  }
  .kpi {
    padding: 5px 10px;
    border-right: 1px solid var(--border-soft);
  }
  .kpi:last-child { border-right: none; }
  .kpi-label {
    font-size: 10px;
    text-transform: uppercase;
    color: var(--text-muted);
    letter-spacing: 0.3px;
  }
  .kpi-val {
    font-family: var(--font-mono);
    font-size: 13px;
    font-weight: 700;
    color: var(--navy);
    margin-top: 1px;
  }
  .kpi-val.severe { color: var(--severe); }
  .kpi-val.ok { color: var(--ok); }
  .grid-wrap {
    flex: 1;
    overflow: auto;
    min-height: 0;
  }
  table.dense {
    width: 100%;
    border-collapse: collapse;
    table-layout: auto;
  }
  table.dense thead th {
    position: sticky;
    top: 0;
    z-index: 2;
    background: #e9eff6;
    border-bottom: 1px solid var(--border);
    border-right: 1px solid var(--border-soft);
    text-align: left;
    padding: 5px 7px;
    font-weight: 600;
    font-size: 11px;
    color: var(--navy);
    white-space: nowrap;
    cursor: pointer;
    user-select: none;
  }
  table.dense thead th.num, table.dense tbody td.num {
    text-align: right;
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
  }
  table.dense tbody tr {
    border-bottom: 1px solid var(--border-soft);
    cursor: pointer;
  }
  table.dense tbody tr:nth-child(even) { background: #fbfcfe; }
  table.dense tbody tr:hover { background: var(--row-hover); }
  table.dense tbody tr.selected { background: var(--row-selected); }
  table.dense tbody td {
    padding: 4px 7px;
    border-right: 1px solid #eef2f6;
    white-space: nowrap;
  }
  .badge {
    display: inline-block;
    padding: 1px 6px;
    border-radius: 2px;
    font-size: 10px;
    font-weight: 600;
    border: 1px solid transparent;
  }
  .badge.progress { background: var(--info-bg); color: var(--info); border-color: var(--info-bd); }
  .badge.review { background: var(--warn-bg); color: var(--warn); border-color: var(--warn-bd); }
  .badge.ready { background: var(--ok-bg); color: var(--ok); border-color: var(--ok-bd); }
  .badge.severe { background: var(--severe-bg); color: var(--severe); border-color: var(--severe-bd); }
  .badge.warn { background: var(--warn-bg); color: var(--warn); border-color: var(--warn-bd); }
  .badge.info { background: var(--info-bg); color: var(--info); border-color: var(--info-bd); }
  .diag-pill {
    font-family: var(--font-mono);
    font-size: 10px;
    font-weight: 700;
    padding: 1px 4px;
    border-radius: 2px;
    margin-right: 2px;
  }
  .diag-pill.s { background: var(--severe-bg); color: var(--severe); border: 1px solid var(--severe-bd); }
  .diag-pill.w { background: var(--warn-bg); color: var(--warn); border: 1px solid var(--warn-bd); }
  .diag-pill.ok { background: var(--ok-bg); color: var(--ok); border: 1px solid var(--ok-bd); }
  /* Return Workbench */
  .wb-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 5px 10px;
    background: var(--pane-alt);
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
    gap: 10px;
  }
  .wb-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
    font-size: 13px;
    color: var(--navy);
  }
  .wb-meta {
    color: var(--text-muted);
    font-size: 11px;
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
  }
  .wb-split {
    flex: 1;
    min-height: 0;
    display: flex;
    overflow: hidden;
  }
  /* Left worksheet tree */
  .tree-pane {
    width: 242px;
    min-width: 200px;
    background: var(--pane-alt);
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    flex-shrink: 0;
  }
  .pane-head {
    height: 25px;
    background: #e9eff6;
    border-bottom: 1px solid var(--border);
    padding: 0 8px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-weight: 600;
    font-size: 11px;
    color: var(--navy);
    flex-shrink: 0;
  }
  .tree-body {
    flex: 1;
    overflow: auto;
    padding: 4px 0;
  }
  .tree-group {
    padding: 4px 8px 2px;
    font-size: 10px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.35px;
    color: var(--text-muted);
    display: flex;
    align-items: center;
    gap: 4px;
  }
  .tree-node {
    width: 100%;
    text-align: left;
    background: transparent;
    border: 0;
    border-left: 3px solid transparent;
    padding: 5px 8px 5px 16px;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 4px;
    font-size: 12px;
  }
  .tree-node:hover { background: var(--row-hover); }
  .tree-node.active {
    background: var(--row-selected);
    border-left-color: var(--accent);
    font-weight: 600;
    color: var(--navy);
  }
  .tree-code {
    font-family: var(--font-mono);
    font-size: 10px;
    color: var(--accent);
    margin-right: 4px;
  }
  .tree-left {
    display: flex;
    align-items: center;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tree-badges {
    display: flex;
    gap: 2px;
    flex-shrink: 0;
  }
  /* Center worksheet editor + bottom drawer */
  .editor-col {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .ws-scroll {
    flex: 1;
    min-height: 150px;
    overflow: auto;
    padding: 10px 14px;
    background: #fff;
  }
  .ws-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    border-bottom: 2px solid var(--navy);
    padding-bottom: 4px;
    margin-bottom: 8px;
  }
  .ws-head h2 {
    margin: 0;
    font-size: 14px;
    color: var(--navy);
  }
  .ws-desc {
    color: var(--text-muted);
    font-size: 11px;
    margin-bottom: 8px;
  }
  table.ws-table {
    width: 100%;
    max-width: 820px;
    border-collapse: collapse;
    border: 1px solid var(--border);
  }
  table.ws-table th {
    background: #e9eff6;
    border-bottom: 1px solid var(--border);
    border-right: 1px solid var(--border-soft);
    padding: 4px 8px;
    font-size: 11px;
    text-align: left;
    color: var(--navy);
  }
  table.ws-table td {
    border-bottom: 1px solid var(--border-soft);
    border-right: 1px solid var(--border-soft);
    padding: 3px 8px;
    vertical-align: middle;
  }
  table.ws-table td.line-col {
    width: 48px;
    font-family: var(--font-mono);
    font-weight: 600;
    color: var(--text-muted);
    background: #f7f9fc;
    text-align: center;
  }
  table.ws-table td.label-col {
    width: 46%;
  }
  table.ws-table td.input-col {
    padding: 2px 4px;
  }
  table.ws-table input[type="text"],
  table.ws-table input[type="number"],
  table.ws-table select,
  table.ws-table textarea {
    width: 100%;
    border: 1px solid #c9d2dd;
    border-radius: 1px;
    padding: 3px 6px;
    background: #fff;
  }
  table.ws-table input.num-input {
    text-align: right;
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
  }
  table.ws-table input.dirty,
  table.ws-table select.dirty,
  table.ws-table textarea.dirty {
    background: #fffbeb;
    border-color: #d97706;
  }
  table.ws-table input.diag-severe,
  table.ws-table select.diag-severe {
    border-color: var(--severe);
    background: var(--severe-bg);
  }
  table.ws-table input:disabled,
  table.ws-table select:disabled,
  table.ws-table textarea:disabled {
    background: #f2f4f7;
    color: #5d6c7b;
    cursor: not-allowed;
  }
  table.ws-table tr.computed-row td {
    background: var(--computed-bg);
    font-weight: 600;
    color: var(--navy);
  }
  table.ws-table td.computed-val {
    text-align: right;
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    padding-right: 10px;
  }
  .field-hint {
    font-size: 10px;
    color: var(--severe);
    margin-top: 1px;
  }
  .locked-note {
    background: var(--ok-bg);
    border: 1px solid var(--ok-bd);
    color: var(--ok);
    padding: 5px 8px;
    margin-bottom: 8px;
    max-width: 820px;
    font-size: 11px;
    font-weight: 600;
  }
  /* Bottom drawer (Diagnostics / Notes / Audit) */
  .drawer {
    height: 195px;
    min-height: 110px;
    border-top: 2px solid var(--border);
    display: flex;
    flex-direction: column;
    background: #fff;
    flex-shrink: 0;
  }
  .drawer.collapsed { height: 26px; min-height: 26px; }
  .drawer.collapsed .drawer-body { display: none; }
  .drawer-tabs {
    height: 26px;
    background: #e9eff6;
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 6px;
    flex-shrink: 0;
  }
  .dtabs-left {
    display: flex;
    gap: 2px;
    height: 100%;
    align-items: flex-end;
  }
  .dtab {
    height: 22px;
    padding: 0 10px;
    border: 1px solid transparent;
    border-bottom: none;
    background: transparent;
    cursor: pointer;
    font-size: 11px;
    color: var(--text-muted);
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }
  .dtab.active {
    background: #fff;
    border-color: var(--border);
    color: var(--navy);
    font-weight: 600;
    margin-bottom: -1px;
    height: 23px;
  }
  .drawer-body {
    flex: 1;
    overflow: auto;
    min-height: 0;
  }
  .note-form {
    display: flex;
    gap: 6px;
    padding: 6px 8px;
    background: var(--pane-alt);
    border-bottom: 1px solid var(--border-soft);
  }
  .note-form input[type="text"] {
    flex: 1;
    padding: 3px 6px;
    border: 1px solid var(--border);
    border-radius: 2px;
  }
  /* Status bar */
  .statusbar {
    height: 22px;
    background: #e4ebf2;
    border-top: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 10px;
    font-size: 11px;
    color: var(--text-muted);
    flex-shrink: 0;
    gap: 12px;
  }
  .status-left, .status-right {
    display: flex;
    align-items: center;
    gap: 12px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  /* Modal */
  .modal-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(19, 39, 68, 0.45);
    display: flex;
    align-items: center;
    justify-content: center;
    z-index: 50;
  }
  .modal-backdrop.hidden { display: none; }
  .modal {
    width: 440px;
    max-width: 94vw;
    background: #fff;
    border: 1px solid var(--navy);
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.25);
  }
  .modal-head {
    background: var(--navy);
    color: #fff;
    padding: 7px 10px;
    font-weight: 600;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .modal-body {
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .modal-body textarea, .modal-body select, .modal-body input {
    width: 100%;
    border: 1px solid var(--border);
    padding: 5px 7px;
    border-radius: 2px;
  }
  .modal-error {
    padding: 6px 8px;
    border: 1px solid var(--severe-bd);
    background: var(--severe-bg);
    color: var(--severe);
    font-size: 11px;
    border-radius: 2px;
  }
  .modal-error.warn {
    border-color: var(--warn-bd);
    background: var(--warn-bg);
    color: var(--warn);
  }
  .modal-error.hidden { display: none; }
  .modal-foot {
    padding: 8px 12px;
    background: var(--pane-alt);
    border-top: 1px solid var(--border);
    display: flex;
    justify-content: flex-end;
    gap: 6px;
  }
  .empty-state {
    padding: 28px;
    text-align: center;
    color: var(--text-muted);
  }
  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
  }
</style>
</head>
<body>
<div class="shell" id="app">
  <header class="titlebar">
    <div class="brand">
      <span class="brand-mark" aria-hidden="true">WK</span>
      <span>CCH Axcess Tax</span>
      <span class="title-sub">— Return Manager &amp; Worksheet Workbench</span>
      <span class="sim-pill">SIMULATED AMOUNTS — NO ACTUAL FILING</span>
    </div>
    <div class="title-right">
      <label class="sr-only" for="userSwitch">Active synthetic user</label>
      <select id="userSwitch" class="user-select" title="Switch delegated synthetic user">
        <option value="p001">p001 · Managing Partner (Admin)</option>
        <option value="p012">p012 · Tax Partner (Reviewer)</option>
        <option value="p013">p013 · Tax Manager (Reviewer)</option>
        <option value="p014">p014 · Senior Tax Associate (Preparer)</option>
        <option value="p015">p015 · Senior Tax Associate (Preparer)</option>
        <option value="p007">p007 · Senior Audit Associate (No Tax Access)</option>
      </select>
    </div>
  </header>

  <nav class="ribbon" aria-label="Main commands">
    <button type="button" class="rb-btn" id="btnManager">Return Manager <span class="rb-kbd">Alt+M</span></button>
    <span class="rb-sep" aria-hidden="true"></span>
    <button type="button" class="rb-btn primary" id="btnSave" disabled>Save Worksheet <span class="rb-kbd">Ctrl+S</span></button>
    <button type="button" class="rb-btn" id="btnCalc" disabled>Calculate <span class="rb-kbd">F9</span></button>
    <span class="rb-sep" aria-hidden="true"></span>
    <button type="button" class="rb-btn" id="btnSubmitReview" disabled>Submit Review</button>
    <button type="button" class="rb-btn" id="btnReview" disabled>Review</button>
    <button type="button" class="rb-btn ready" id="btnMarkReady" disabled>Mark Ready</button>
    <button type="button" class="rb-btn" id="btnReopen" disabled>Reopen</button>
    <span class="rb-sep" aria-hidden="true"></span>
    <button type="button" class="rb-btn" id="btnDiagnostics" disabled>Diagnostics <span class="rb-kbd">Alt+D</span></button>
    <button type="button" class="rb-btn" id="btnNewReturn">+ New Return</button>
    <button type="button" class="rb-btn" id="btnRefresh">Refresh</button>
    <button type="button" class="rb-btn danger" id="btnReset">Reset Demo</button>
  </nav>

  <div class="doctabs" role="tablist" aria-label="Workspace tabs">
    <button type="button" role="tab" class="doctab active" id="tabManager" aria-selected="true">Return Manager</button>
    <button type="button" role="tab" class="doctab" id="tabReturn" aria-selected="false" hidden>Return</button>
  </div>

  <div id="banner" class="banner hidden" role="alert" aria-live="polite">
    <span id="bannerText"></span>
    <button type="button" class="banner-close" id="bannerClose" aria-label="Dismiss message">×</button>
  </div>

  <main class="workspace">
    <!-- View 1: Return Manager Grid -->
    <section id="viewManager" class="view" aria-label="Return Manager">
      <div class="filterbar">
        <label>Search
          <input type="text" id="filterSearch" placeholder="Client, return ID, preparer..." size="26">
        </label>
        <label>Tax Year
          <select id="filterYear">
            <option value="">All</option>
            <option value="2025" selected>2025</option>
            <option value="2024">2024</option>
            <option value="2026">2026</option>
          </select>
        </label>
        <label>Form
          <select id="filterForm">
            <option value="">All</option>
            <option value="1120">1120</option>
            <option value="1120-S">1120-S</option>
            <option value="1065">1065</option>
            <option value="1040">1040</option>
          </select>
        </label>
        <label>Status
          <select id="filterStatus">
            <option value="">All</option>
            <option value="In Progress">In Progress</option>
            <option value="In Review">In Review</option>
            <option value="Ready for Filing">Ready for Filing</option>
          </select>
        </label>
        <label>
          <input type="checkbox" id="filterErrors"> Severe Errors Only
        </label>
      </div>
      <div class="kpi-strip" id="managerKpis"></div>
      <div class="grid-wrap" id="managerGridWrap">
        <table class="dense" id="managerTable" aria-label="Client tax returns">
          <thead>
            <tr>
              <th data-sort="id">Return ID</th>
              <th data-sort="client_name">Client Entity</th>
              <th data-sort="form_type">Form</th>
              <th data-sort="tax_year" class="num">Year</th>
              <th data-sort="status">Status</th>
              <th data-sort="gross_receipts" class="num">Gross Receipts (Sim.)</th>
              <th data-sort="taxable_income" class="num">Taxable Income (Sim.)</th>
              <th data-sort="total_simulated_tax" class="num">Est. Tax (Sim.)</th>
              <th data-sort="severe">Diagnostics</th>
              <th data-sort="preparer_name">Preparer</th>
              <th data-sort="reviewer_name">Reviewer</th>
            </tr>
          </thead>
          <tbody id="managerBody"></tbody>
        </table>
      </div>
    </section>

    <!-- View 2: Return Workbench with Worksheet Tree Editor -->
    <section id="viewReturn" class="view hidden" aria-label="Return Workbench">
      <div class="wb-header">
        <div>
          <div class="wb-title">
            <span id="wbReturnId"></span>
            <span id="wbClientName"></span>
            <span id="wbStatusBadge" class="badge progress"></span>
          </div>
          <div class="wb-meta" id="wbMeta"></div>
        </div>
        <div class="wb-meta" id="wbSummaryHint">Simulated flat proxy rates · No actual IRS/state filing</div>
      </div>
      <div class="kpi-strip" id="returnKpis"></div>
      <div class="wb-split">
        <aside class="tree-pane" aria-label="Worksheet navigation tree">
          <div class="pane-head">
            <span>Worksheet Tree</span>
            <span id="treeDirtyTag"></span>
          </div>
          <div class="tree-body" id="treeBody" role="tree"></div>
        </aside>
        <div class="editor-col">
          <div class="ws-scroll" id="wsScroll">
            <div id="wsContainer"></div>
          </div>
          <section class="drawer" id="drawer" aria-label="Diagnostics and audit drawer">
            <div class="drawer-tabs">
              <div class="dtabs-left" role="tablist">
                <button type="button" role="tab" class="dtab active" id="dtabDiags">Diagnostics</button>
                <button type="button" role="tab" class="dtab" id="dtabNotes">Review Notes</button>
                <button type="button" role="tab" class="dtab" id="dtabAudit">Audit Trail</button>
              </div>
              <button type="button" class="rb-btn" id="btnToggleDrawer" style="padding:1px 6px;font-size:10px;">Collapse</button>
            </div>
            <div class="drawer-body" id="drawerBody"></div>
          </section>
        </div>
      </div>
    </section>
  </main>

  <footer class="statusbar">
    <div class="status-left">
      <span id="stUser">Connecting...</span>
      <span id="stReturn"></span>
      <span id="stDirty"></span>
    </div>
    <div class="status-right">
      <span>Keys: Ctrl+S Save · F9 Calc · Alt+M Manager · Alt+D Diagnostics · Alt+1–6 Worksheets · ↑↓ Rows</span>
    </div>
  </footer>
</div>

<!-- Review Modal -->
<div class="modal-backdrop hidden" id="reviewModal" role="dialog" aria-modal="true" aria-labelledby="reviewModalTitle">
  <div class="modal">
    <div class="modal-head">
      <span id="reviewModalTitle">Record Reviewer Decision</span>
      <button type="button" class="banner-close" id="reviewClose" aria-label="Close">×</button>
    </div>
    <div class="modal-body">
      <label for="reviewDecision">Decision</label>
      <select id="reviewDecision">
        <option value="approve">Approve (Keep In Review, ready for Mark Ready)</option>
        <option value="request_changes">Request Changes (Return to In Progress)</option>
      </select>
      <label for="reviewNotes">Reviewer Notes</label>
      <textarea id="reviewNotes" rows="4" placeholder="Enter review observations or clearance notes..."></textarea>
      <div id="reviewError" class="modal-error hidden" role="alert" aria-live="polite"></div>
    </div>
    <div class="modal-foot">
      <button type="button" class="rb-btn" id="reviewCancel">Cancel</button>
      <button type="button" class="rb-btn primary" id="reviewConfirm">Submit Decision</button>
    </div>
  </div>
</div>

<!-- New Return Modal -->
<div class="modal-backdrop hidden" id="newReturnModal" role="dialog" aria-modal="true" aria-labelledby="newReturnTitle">
  <div class="modal">
    <div class="modal-head">
      <span id="newReturnTitle">Create New Simulated Return</span>
      <button type="button" class="banner-close" id="newReturnClose" aria-label="Close">×</button>
    </div>
    <div class="modal-body">
      <label for="nrClient">Client Entity</label>
      <select id="nrClient"></select>
      <label for="nrYear">Tax Year</label>
      <input type="number" id="nrYear" min="2000" max="2035" value="2026">
      <label for="nrForm">Form Type</label>
      <select id="nrForm">
        <option value="1120">1120 (C-Corp Proxy)</option>
        <option value="1120-S">1120-S (S-Corp Pass-Through Proxy)</option>
        <option value="1065">1065 (Partnership Pass-Through Proxy)</option>
        <option value="1040">1040 (Individual Proxy)</option>
      </select>
      <div id="newReturnError" class="modal-error hidden" role="alert" aria-live="polite"></div>
    </div>
    <div class="modal-foot">
      <button type="button" class="rb-btn" id="newReturnCancel">Cancel</button>
      <button type="button" class="rb-btn primary" id="newReturnConfirm">Create Return</button>
    </div>
  </div>
</div>

<script>
(() => {
  "use strict";

  // Bearer token lives strictly in closure memory — never persisted to browser storage.
  let bearerToken = null;
  let currentUser = null;
  let currentUserId = "p001";
  let clients = [];
  let returnsList = [];
  let selectedManagerIdx = 0;
  let sortKey = "id";
  let sortDir = 1;

  let activeReturn = null;
  let activeWorksheetId = "general.basic_info";
  let draftValues = {};
  let dirtyFields = new Set();
  let drawerTab = "diagnostics";
  let activeNotes = [];
  let activeAudit = [];
  let focusFieldPending = null;
  let sessionEpoch = 0;
  let managerReqSeq = 0;
  let returnReqSeq = 0;
  let activeAbortController = null;
  let managerAbortController = null;
  let returnAbortController = null;
  let searchTimer = null;

  const $ = (id) => document.getElementById(id);

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "class") node.className = String(v);
        else if (k === "text") node.textContent = String(v);
        else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
        else if (v === true) node.setAttribute(k, "");
        else node.setAttribute(k, String(v));
      }
    }
    for (const child of children) {
      if (child === null || child === undefined || child === false) continue;
      if (typeof child === "string" || typeof child === "number") {
        node.appendChild(document.createTextNode(String(child)));
      } else {
        node.appendChild(child);
      }
    }
    return node;
  }

  function fmtMoney(val) {
    const n = Number(val || 0);
    const abs = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return n < 0 ? "($" + abs + ")" : "$" + abs;
  }

  function fmtPct(val) {
    return Number(val || 0).toFixed(2) + "%";
  }

  function statusClass(status) {
    if (status === "Ready for Filing") return "ready";
    if (status === "In Review") return "review";
    return "progress";
  }

  function showBanner(kind, message) {
    const b = $("banner");
    b.className = "banner " + kind;
    $("bannerText").textContent = message;
  }

  function hideBanner() {
    $("banner").className = "banner hidden";
  }

  function showModalError(id, message, kind) {
    const node = $(id);
    node.textContent = message;
    node.className = "modal-error" + (kind === "warn" ? " warn" : "");
  }

  function hideModalError(id) {
    const node = $(id);
    node.textContent = "";
    node.className = "modal-error hidden";
  }

  function closeReview() {
    $("reviewModal").classList.add("hidden");
    hideModalError("reviewError");
  }

  function closeNr() {
    $("newReturnModal").classList.add("hidden");
    hideModalError("newReturnError");
  }

  function staleError() {
    const err = new Error("Request superseded.");
    err.isStale = true;
    return err;
  }

  function isAbortError(err) {
    return !!(err && (err.name === "AbortError" || err.isStale));
  }

  function abortPendingRequests() {
    if (activeAbortController) {
      activeAbortController.abort();
      activeAbortController = null;
    }
    if (managerAbortController) {
      managerAbortController.abort();
      managerAbortController = null;
    }
    if (returnAbortController) {
      returnAbortController.abort();
      returnAbortController = null;
    }
  }

  function confirmDiscardUnsaved(actionLabel) {
    if (dirtyFields.size === 0) return true;
    const count = dirtyFields.size;
    const label = actionLabel || "continue";
    const ok = window.confirm(
      "You have " + count + " unsaved worksheet edit" + (count === 1 ? "" : "s")
      + ". Discard unsaved changes and " + label + "?"
    );
    if (!ok) {
      showBanner(
        "warn",
        "Action cancelled to preserve " + count + " unsaved worksheet edit"
        + (count === 1 ? "" : "s") + ". Save Worksheet (Ctrl+S) first."
      );
    }
    return ok;
  }

  async function mintToken(userId, opts) {
    const o = opts || {};
    const epoch = o.epoch !== undefined ? o.epoch : sessionEpoch;
    if (epoch !== sessionEpoch) throw staleError();
    const fetchOpts = {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user: userId }),
    };
    if (o.signal) fetchOpts.signal = o.signal;
    const resp = await fetch("./_emulator/tokens", fetchOpts);
    if (epoch !== sessionEpoch) throw staleError();
    const data = await resp.json().catch(() => ({}));
    if (epoch !== sessionEpoch) throw staleError();
    if (!resp.ok) {
      throw new Error((data.error && data.error.message) || "Failed to authenticate user.");
    }
    bearerToken = data.access_token;
    currentUserId = userId;
  }

  async function api(method, relPath, body, opts) {
    const o = opts || {};
    const reqEpoch = o.epoch !== undefined ? o.epoch : sessionEpoch;
    if (reqEpoch !== sessionEpoch) throw staleError();
    if (!bearerToken) {
      await mintToken(currentUserId, { epoch: reqEpoch, signal: o.signal });
      if (reqEpoch !== sessionEpoch) throw staleError();
    }
    const headers = { Authorization: "Bearer " + bearerToken };
    const fetchOpts = { method, headers };
    if (o.signal) fetchOpts.signal = o.signal;
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      fetchOpts.body = JSON.stringify(body);
    }
    const resp = await fetch("./" + relPath.replace(/^\.?\//, ""), fetchOpts);
    if (reqEpoch !== sessionEpoch) throw staleError();
    const data = await resp.json().catch(() => ({}));
    if (reqEpoch !== sessionEpoch) throw staleError();
    if (!resp.ok) {
      const err = new Error((data.error && data.error.message) || ("HTTP " + resp.status));
      err.status = resp.status;
      err.code = data.error && data.error.code;
      err.details = data.error && data.error.details;
      throw err;
    }
    return data;
  }

  function updateRibbonState() {
    const hasRet = !!activeReturn;
    const isLocked = hasRet && activeReturn.status === "Ready for Filing";
    const caps = (currentUser && currentUser.capabilities) || {};
    const onReturnTab = !$("viewReturn").classList.contains("hidden");

    $("btnSave").disabled = !(onReturnTab && hasRet && !isLocked && dirtyFields.size > 0);
    $("btnCalc").disabled = !(onReturnTab && hasRet && !isLocked);
    $("btnSubmitReview").disabled = !(onReturnTab && hasRet && !isLocked && caps.submit_review);
    $("btnReview").disabled = !(onReturnTab && hasRet && !isLocked && caps.review);
    $("btnMarkReady").disabled = !(onReturnTab && hasRet && !isLocked && caps.mark_ready);
    $("btnReopen").disabled = !(onReturnTab && hasRet && activeReturn.status !== "In Progress" && caps.reopen);
    $("btnDiagnostics").disabled = !(onReturnTab && hasRet);
    $("btnNewReturn").disabled = !caps.create_return;

    const dirtyText = dirtyFields.size > 0 ? "Unsaved changes (" + dirtyFields.size + ")" : (hasRet ? "Saved" : "");
    $("stDirty").textContent = dirtyText;
    $("treeDirtyTag").textContent = dirtyFields.size > 0 ? "*" + dirtyFields.size : "";
    $("stUser").textContent = currentUser
      ? currentUser.display_name + " (" + currentUser.id + " · " + currentUser.role + ")"
      : "Unauthenticated";
    $("stReturn").textContent = hasRet
      ? activeReturn.id + " · v" + activeReturn.version + " · " + activeReturn.status
      : returnsList.length + " returns visible";
  }

  function switchTab(tab) {
    const isManager = tab === "manager";
    $("viewManager").classList.toggle("hidden", !isManager);
    $("viewReturn").classList.toggle("hidden", isManager);
    $("tabManager").classList.toggle("active", isManager);
    $("tabManager").setAttribute("aria-selected", String(isManager));
    $("tabReturn").classList.toggle("active", !isManager);
    $("tabReturn").setAttribute("aria-selected", String(!isManager));
    if (activeReturn) {
      $("tabReturn").hidden = false;
      $("tabReturn").textContent = activeReturn.id + " — " + activeReturn.client_name + (dirtyFields.size > 0 ? " *" : "");
    }
    updateRibbonState();
  }

  async function loadManager(opts) {
    const o = opts || {};
    const epoch = o.epoch !== undefined ? o.epoch : sessionEpoch;
    if (epoch !== sessionEpoch) return false;
    if (managerAbortController) managerAbortController.abort();
    const controller = new AbortController();
    managerAbortController = controller;
    const reqSeq = ++managerReqSeq;
    const params = new URLSearchParams();
    const yr = $("filterYear").value;
    const form = $("filterForm").value;
    const st = $("filterStatus").value;
    const q = $("filterSearch").value.trim();
    if (yr) params.set("tax_year", yr);
    if (form) params.set("form_type", form);
    if (st) params.set("status", st);
    if (q) params.set("search", q);
    if ($("filterErrors").checked) params.set("only_errors", "true");
    const qs = params.toString();
    try {
      const res = await api("GET", "api/v1/returns" + (qs ? "?" + qs : ""), undefined, {
        epoch,
        signal: controller.signal,
      });
      if (epoch !== sessionEpoch || reqSeq !== managerReqSeq) return false;
      returnsList = res.items || [];
      sortReturns();
      renderManagerKpis();
      renderManagerTable();
      updateRibbonState();
      return true;
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch || reqSeq !== managerReqSeq) return false;
      throw err;
    } finally {
      if (managerAbortController === controller) managerAbortController = null;
    }
  }

  function sortReturns() {
    returnsList.sort((a, b) => {
      let av = sortKey === "severe" ? (a.diagnostic_counts ? a.diagnostic_counts.severe : 0) : a[sortKey];
      let bv = sortKey === "severe" ? (b.diagnostic_counts ? b.diagnostic_counts.severe : 0) : b[sortKey];
      if (typeof av === "number" && typeof bv === "number") return (av - bv) * sortDir;
      return String(av || "").localeCompare(String(bv || "")) * sortDir;
    });
  }

  function renderManagerKpis() {
    const wrap = $("managerKpis");
    wrap.replaceChildren();
    const total = returnsList.length;
    const inProg = returnsList.filter((r) => r.status === "In Progress").length;
    const inRev = returnsList.filter((r) => r.status === "In Review").length;
    const ready = returnsList.filter((r) => r.status === "Ready for Filing").length;
    const severe = returnsList.filter((r) => r.diagnostic_counts && r.diagnostic_counts.severe > 0).length;
    const totTax = returnsList.reduce((acc, r) => acc + Number(r.total_simulated_tax || 0), 0);

    const items = [
      ["Visible Returns", String(total), ""],
      ["In Progress", String(inProg), ""],
      ["In Review", String(inRev), ""],
      ["Ready (Simulated)", String(ready), "ok"],
      ["With Severe Errors", String(severe), severe > 0 ? "severe" : "ok"],
      ["Total Est. Tax (Sim.)", fmtMoney(totTax), ""],
    ];
    for (const [label, val, cls] of items) {
      wrap.appendChild(el("div", { class: "kpi" },
        el("div", { class: "kpi-label", text: label }),
        el("div", { class: "kpi-val " + cls, text: val }),
      ));
    }
  }

  function renderManagerTable() {
    const tbody = $("managerBody");
    tbody.replaceChildren();
    if (returnsList.length === 0) {
      tbody.appendChild(el("tr", null,
        el("td", { colspan: "11", class: "empty-state", text: currentUser && currentUser.role === "viewer"
          ? "Access denied or no assigned tax returns for this user (fail-closed ACL)."
          : "No tax returns match the active filters." })
      ));
      return;
    }
    if (selectedManagerIdx >= returnsList.length) selectedManagerIdx = 0;
    returnsList.forEach((row, idx) => {
      const dc = row.diagnostic_counts || { severe: 0, warning: 0 };
      const diagCell = el("td", null);
      if (dc.severe > 0) diagCell.appendChild(el("span", { class: "diag-pill s", text: "S:" + dc.severe }));
      if (dc.warning > 0) diagCell.appendChild(el("span", { class: "diag-pill w", text: "W:" + dc.warning }));
      if (dc.severe === 0 && dc.warning === 0) diagCell.appendChild(el("span", { class: "diag-pill ok", text: "OK" }));

      const tr = el("tr", {
        class: idx === selectedManagerIdx ? "selected" : "",
        onclick: () => { selectedManagerIdx = idx; renderManagerTable(); },
        ondblclick: () => openReturn(row.id),
      },
        el("td", { style: "font-family:var(--font-mono);font-weight:600;color:var(--accent)", text: row.id }),
        el("td", { text: row.client_name }),
        el("td", { text: row.form_type }),
        el("td", { class: "num", text: String(row.tax_year) }),
        el("td", null, el("span", { class: "badge " + statusClass(row.status), text: row.status })),
        el("td", { class: "num", text: fmtMoney(row.gross_receipts) }),
        el("td", { class: "num", text: fmtMoney(row.taxable_income) }),
        el("td", { class: "num", text: fmtMoney(row.total_simulated_tax) }),
        diagCell,
        el("td", { text: row.preparer_name }),
        el("td", { text: row.reviewer_name }),
      );
      tbody.appendChild(tr);
    });
  }

  async function refreshNotesAndAudit(returnId, opts) {
    const o = opts || {};
    const epoch = o.epoch !== undefined ? o.epoch : sessionEpoch;
    if (epoch !== sessionEpoch || !activeReturn || activeReturn.id !== returnId) return false;
    const [notesRes, auditRes] = await Promise.all([
      api("GET", "api/v1/returns/" + encodeURIComponent(returnId) + "/notes", undefined, { epoch }),
      api("GET", "api/v1/returns/" + encodeURIComponent(returnId) + "/audit", undefined, { epoch }),
    ]);
    if (epoch !== sessionEpoch || !activeReturn || activeReturn.id !== returnId) return false;
    activeNotes = notesRes.items || [];
    activeAudit = auditRes.items || [];
    renderDrawer();
    return true;
  }

  async function openReturn(returnId, keepWorksheet, opts) {
    const o = opts || {};
    const epoch = o.epoch !== undefined ? o.epoch : sessionEpoch;
    if (epoch !== sessionEpoch) return false;
    if (!o.force && !confirmDiscardUnsaved(activeReturn && activeReturn.id === returnId ? "refresh this return" : "open another return")) {
      return false;
    }
    if (returnAbortController) returnAbortController.abort();
    const controller = new AbortController();
    returnAbortController = controller;
    const reqSeq = ++returnReqSeq;
    const signal = controller.signal;
    try {
      const [ret, notesRes, auditRes] = await Promise.all([
        api("GET", "api/v1/returns/" + encodeURIComponent(returnId), undefined, { epoch, signal }),
        api("GET", "api/v1/returns/" + encodeURIComponent(returnId) + "/notes", undefined, { epoch, signal }),
        api("GET", "api/v1/returns/" + encodeURIComponent(returnId) + "/audit", undefined, { epoch, signal }),
      ]);
      if (epoch !== sessionEpoch || reqSeq !== returnReqSeq) return false;
      activeReturn = ret;
      activeNotes = notesRes.items || [];
      activeAudit = auditRes.items || [];
      if (!keepWorksheet || !activeReturn.worksheets[activeWorksheetId]) {
        activeWorksheetId = "general.basic_info";
      }
      loadDraftFromActive();
      renderReturnWorkbench();
      switchTab("return");
      hideBanner();
      return true;
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch || reqSeq !== returnReqSeq) return false;
      showBanner("error", err.message);
      return false;
    } finally {
      if (returnAbortController === controller) returnAbortController = null;
    }
  }

  function loadDraftFromActive() {
    draftValues = Object.assign({}, (activeReturn && activeReturn.worksheets[activeWorksheetId]) || {});
    dirtyFields = new Set();
  }

  function renderReturnWorkbench() {
    if (!activeReturn) return;
    $("wbReturnId").textContent = activeReturn.id;
    $("wbClientName").textContent = activeReturn.legal_name;
    const badge = $("wbStatusBadge");
    badge.className = "badge " + statusClass(activeReturn.status);
    badge.textContent = activeReturn.status;

    const meta = $("wbMeta");
    meta.replaceChildren(
      el("span", { text: "Form " + activeReturn.form_type + " · TY" + activeReturn.tax_year }),
      el("span", { text: "Version v" + activeReturn.version }),
      el("span", { text: "Preparer: " + activeReturn.preparer_name }),
      el("span", { text: "Reviewer: " + activeReturn.reviewer_name }),
    );
    $("tabReturn").hidden = false;
    $("tabReturn").textContent = activeReturn.id + " — " + activeReturn.client_name + (dirtyFields.size > 0 ? " *" : "");

    renderReturnKpis();
    renderTree();
    renderWorksheet();
    renderDrawer();
    updateRibbonState();
  }

  function renderReturnKpis() {
    const s = activeReturn.summary;
    const c = activeReturn.diagnostic_counts;
    const wrap = $("returnKpis");
    wrap.replaceChildren();
    const cards = [
      ["Total Income (Sim.)", fmtMoney(s.total_income), ""],
      ["Total Deductions (Sim.)", fmtMoney(s.total_deductions), ""],
      ["Taxable Income (Sim.)", fmtMoney(s.taxable_income), ""],
      ["Fed. Tax (" + fmtPct(s.federal_rate_pct) + ")", fmtMoney(s.federal_tax_after_credits), ""],
      ["State Tax (" + (s.filing_state || "-") + " " + fmtPct(s.state_rate_pct) + ")", fmtMoney(s.state_tax), ""],
      ["Balance Due / (Refund)", fmtMoney(s.total_balance_due), ""],
      ["Diagnostics (S/W/I)", c.severe + " / " + c.warning + " / " + c.info, c.severe > 0 ? "severe" : "ok"],
    ];
    for (const [label, val, cls] of cards) {
      wrap.appendChild(el("div", { class: "kpi" },
        el("div", { class: "kpi-label", text: label }),
        el("div", { class: "kpi-val " + cls, text: val }),
      ));
    }
  }

  function renderTree() {
    const body = $("treeBody");
    body.replaceChildren();
    const schema = activeReturn.worksheet_schema || [];
    const bySection = {};
    for (const ws of schema) {
      if (!bySection[ws.section]) bySection[ws.section] = [];
      bySection[ws.section].push(ws);
    }
    const diags = activeReturn.diagnostics || [];
    for (const [section, nodes] of Object.entries(bySection)) {
      body.appendChild(el("div", { class: "tree-group", text: "▾ " + section }));
      for (const ws of nodes) {
        const sCount = diags.filter((d) => d.worksheet_id === ws.id && d.severity === "severe").length;
        const wCount = diags.filter((d) => d.worksheet_id === ws.id && d.severity === "warning").length;
        const badges = el("span", { class: "tree-badges" });
        if (sCount > 0) badges.appendChild(el("span", { class: "diag-pill s", text: String(sCount) }));
        if (wCount > 0) badges.appendChild(el("span", { class: "diag-pill w", text: String(wCount) }));
        const btn = el("button", {
          type: "button",
          role: "treeitem",
          class: "tree-node" + (ws.id === activeWorksheetId ? " active" : ""),
          onclick: () => selectWorksheet(ws.id),
        },
          el("span", { class: "tree-left" },
            el("span", { class: "tree-code", text: ws.code }),
            el("span", { text: ws.title }),
          ),
          badges,
        );
        body.appendChild(btn);
      }
    }
  }

  function selectWorksheet(wsId) {
    if (wsId === activeWorksheetId) return;
    if (!confirmDiscardUnsaved("switch worksheets")) return;
    activeWorksheetId = wsId;
    loadDraftFromActive();
    renderTree();
    renderWorksheet();
    updateRibbonState();
  }

  function renderWorksheet() {
    const container = $("wsContainer");
    container.replaceChildren();
    const spec = (activeReturn.worksheet_schema || []).find((w) => w.id === activeWorksheetId);
    if (!spec) return;

    const isLocked = activeReturn.status === "Ready for Filing";
    container.appendChild(el("div", { class: "ws-head" },
      el("h2", { text: spec.code + " — " + spec.title }),
      el("span", { style: "font-size:11px;color:var(--text-muted)", text: "Simulated Worksheet · " + activeReturn.form_type }),
    ));
    container.appendChild(el("div", { class: "ws-desc", text: spec.description }));
    if (isLocked) {
      container.appendChild(el("div", {
        class: "locked-note",
        text: "Return is marked Ready for Filing (simulated only; no actual e-file submitted). Use Reopen to make further edits.",
      }));
    }

    const severeByField = {};
    for (const d of (activeReturn.diagnostics || [])) {
      if (d.worksheet_id === spec.id && d.field && d.severity === "severe") {
        severeByField[d.field] = d.message;
      }
    }

    const table = el("table", { class: "ws-table" },
      el("thead", null,
        el("tr", null,
          el("th", { text: "Line" }),
          el("th", { text: "Description" }),
          el("th", { text: "Value (Simulated)" }),
        )
      )
    );
    const tbody = el("tbody");
    const original = activeReturn.worksheets[spec.id] || {};

    for (const field of spec.fields) {
      const val = draftValues[field.key];
      const errMsg = severeByField[field.key];
      let inputNode;
      const inputId = "fld-" + field.key;

      const onChanged = (newVal) => {
        draftValues[field.key] = newVal;
        if (String(newVal) !== String(original[field.key])) dirtyFields.add(field.key);
        else dirtyFields.delete(field.key);
        inputNode.classList.toggle("dirty", dirtyFields.has(field.key));
        updateRibbonState();
      };

      if (field.type === "select") {
        inputNode = el("select", { id: inputId, disabled: isLocked });
        for (const opt of field.options || []) {
          const o = el("option", { value: opt, text: opt });
          if (opt === val) o.selected = true;
          inputNode.appendChild(o);
        }
        inputNode.addEventListener("change", () => onChanged(inputNode.value));
      } else if (field.type === "boolean") {
        inputNode = el("input", { id: inputId, type: "checkbox", disabled: isLocked });
        inputNode.checked = !!val;
        inputNode.addEventListener("change", () => onChanged(inputNode.checked));
      } else if (field.type === "textarea") {
        inputNode = el("textarea", { id: inputId, rows: "3", disabled: isLocked });
        inputNode.value = val || "";
        inputNode.addEventListener("input", () => onChanged(inputNode.value));
      } else if (field.type === "currency" || field.type === "percent") {
        inputNode = el("input", {
          id: inputId,
          type: "number",
          step: "0.01",
          class: "num-input",
          disabled: isLocked,
          value: val !== undefined && val !== null ? String(val) : "0",
        });
        inputNode.addEventListener("input", () => {
          const parsed = inputNode.value === "" ? 0 : Number(inputNode.value);
          onChanged(Number.isFinite(parsed) ? parsed : inputNode.value);
        });
      } else {
        inputNode = el("input", {
          id: inputId,
          type: "text",
          disabled: isLocked,
          value: val || "",
        });
        inputNode.addEventListener("input", () => onChanged(inputNode.value));
      }

      if (errMsg) inputNode.classList.add("diag-severe");
      const inputCell = el("td", { class: "input-col" }, inputNode);
      if (errMsg) {
        inputCell.appendChild(el("div", { class: "field-hint", text: errMsg }));
      }
      tbody.appendChild(el("tr", null,
        el("td", { class: "line-col", text: field.line }),
        el("td", { class: "label-col" }, el("label", { for: inputId, text: field.label })),
        inputCell,
      ));
    }

    for (const comp of spec.computed || []) {
      const raw = activeReturn.summary[comp.key];
      const formatted = comp.key.endsWith("_pct") ? fmtPct(raw) : fmtMoney(raw);
      tbody.appendChild(el("tr", { class: "computed-row" },
        el("td", { class: "line-col", text: comp.line }),
        el("td", { class: "label-col", text: comp.label }),
        el("td", { class: "computed-val", text: formatted }),
      ));
    }

    table.appendChild(tbody);
    container.appendChild(table);

    if (focusFieldPending) {
      const target = document.getElementById("fld-" + focusFieldPending);
      if (target) {
        target.focus();
        target.scrollIntoView({ block: "center" });
      }
      focusFieldPending = null;
    }
  }

  function renderDrawer() {
    const dc = activeReturn.diagnostic_counts;
    $("dtabDiags").textContent = "Diagnostics (" + dc.severe + "S / " + dc.warning + "W / " + dc.info + "I)";
    $("dtabNotes").textContent = "Review Notes (" + activeNotes.length + ")";
    $("dtabAudit").textContent = "Audit Trail (" + activeAudit.length + ")";

    ["dtabDiags", "dtabNotes", "dtabAudit"].forEach((id) => $(id).classList.remove("active"));
    const body = $("drawerBody");
    body.replaceChildren();

    if (drawerTab === "diagnostics") {
      $("dtabDiags").classList.add("active");
      const table = el("table", { class: "dense" },
        el("thead", null, el("tr", null,
          el("th", { text: "Severity" }),
          el("th", { text: "Code" }),
          el("th", { text: "Worksheet" }),
          el("th", { text: "Field" }),
          el("th", { text: "Message (click to jump)" }),
        ))
      );
      const tbody = el("tbody");
      for (const d of activeReturn.diagnostics || []) {
        const cls = d.severity === "severe" ? "severe" : (d.severity === "warning" ? "warn" : "info");
        tbody.appendChild(el("tr", {
          tabindex: "0",
          onclick: () => jumpToDiagnostic(d),
          onkeydown: (e) => { if (e.key === "Enter") jumpToDiagnostic(d); },
        },
          el("td", null, el("span", { class: "badge " + cls, text: d.severity.toUpperCase() })),
          el("td", { style: "font-family:var(--font-mono)", text: d.code }),
          el("td", { text: d.worksheet_id }),
          el("td", { style: "font-family:var(--font-mono)", text: d.field || "—" }),
          el("td", { style: "white-space:normal", text: d.message }),
        ));
      }
      table.appendChild(tbody);
      body.appendChild(table);
    } else if (drawerTab === "notes") {
      $("dtabNotes").classList.add("active");
      const noteInput = el("input", { type: "text", placeholder: "Add review note on " + activeWorksheetId + "..." });
      const form = el("form", { class: "note-form" },
        noteInput,
        el("button", { type: "submit", class: "rb-btn primary", text: "Add Note" }),
      );
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!activeReturn) return;
        const text = noteInput.value.trim();
        if (!text) return;
        const epoch = sessionEpoch;
        const retId = activeReturn.id;
        const wsId = activeWorksheetId;
        try {
          await api("POST", "api/v1/returns/" + encodeURIComponent(retId) + "/notes", {
            text,
            worksheet_id: wsId,
          }, { epoch });
          if (epoch !== sessionEpoch || !activeReturn || activeReturn.id !== retId) return;
          noteInput.value = "";
          const refreshed = await refreshNotesAndAudit(retId, { epoch });
          if (refreshed && epoch === sessionEpoch) {
            showBanner("ok", "Review note saved.");
          }
        } catch (err) {
          if (isAbortError(err) || epoch !== sessionEpoch) return;
          showBanner("error", err.message);
        }
      });
      body.appendChild(form);
      if (activeNotes.length === 0) {
        body.appendChild(el("div", { class: "empty-state", text: "No review notes yet." }));
      } else {
        const table = el("table", { class: "dense" },
          el("thead", null, el("tr", null,
            el("th", { text: "Author" }),
            el("th", { text: "Worksheet" }),
            el("th", { text: "Note" }),
            el("th", { text: "Timestamp" }),
          ))
        );
        const tbody = el("tbody");
        for (const n of activeNotes) {
          tbody.appendChild(el("tr", null,
            el("td", { text: n.author_name }),
            el("td", { text: n.worksheet_id || "return" }),
            el("td", { style: "white-space:normal", text: n.text }),
            el("td", { style: "font-family:var(--font-mono);font-size:10px", text: n.created_at }),
          ));
        }
        table.appendChild(tbody);
        body.appendChild(table);
      }
    } else {
      $("dtabAudit").classList.add("active");
      const table = el("table", { class: "dense" },
        el("thead", null, el("tr", null,
          el("th", { text: "Event" }),
          el("th", { text: "Action" }),
          el("th", { text: "Actor" }),
          el("th", { text: "Detail" }),
          el("th", { text: "Timestamp" }),
        ))
      );
      const tbody = el("tbody");
      for (const ev of activeAudit) {
        tbody.appendChild(el("tr", null,
          el("td", { style: "font-family:var(--font-mono)", text: ev.id }),
          el("td", { text: ev.action }),
          el("td", { text: ev.actor_name }),
          el("td", { style: "white-space:normal", text: ev.detail }),
          el("td", { style: "font-family:var(--font-mono);font-size:10px", text: ev.timestamp }),
        ));
      }
      table.appendChild(tbody);
      body.appendChild(table);
    }
  }

  function jumpToDiagnostic(diag) {
    if (!diag) return;
    if (diag.worksheet_id === activeWorksheetId) {
      if (diag.field) {
        const target = document.getElementById("fld-" + diag.field);
        if (target) {
          target.focus();
          target.scrollIntoView({ block: "center" });
        }
      }
      return;
    }
    if (!confirmDiscardUnsaved("jump to diagnostic")) return;
    focusFieldPending = diag.field || null;
    activeWorksheetId = diag.worksheet_id;
    loadDraftFromActive();
    renderTree();
    renderWorksheet();
    updateRibbonState();
  }

  async function saveWorksheet() {
    if (!activeReturn || dirtyFields.size === 0) return;
    const epoch = sessionEpoch;
    const retId = activeReturn.id;
    const wsId = activeWorksheetId;
    const patch = { version: activeReturn.version, values: {} };
    for (const k of dirtyFields) patch.values[k] = draftValues[k];
    try {
      await api(
        "PUT",
        "api/v1/returns/" + encodeURIComponent(retId) + "/worksheets/" + encodeURIComponent(wsId),
        patch,
        { epoch },
      );
      if (epoch !== sessionEpoch) return;
      const reloaded = await openReturn(retId, true, { force: true, epoch });
      await loadManager({ epoch });
      if (reloaded && epoch === sessionEpoch && activeReturn) {
        showBanner("ok", "Worksheet " + wsId + " saved and recalculated (v" + activeReturn.version + ").");
      }
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch) return;
      showBanner("error", err.message);
    }
  }

  async function calcReturn() {
    if (!activeReturn || activeReturn.status === "Ready for Filing") return;
    if (!confirmDiscardUnsaved("recalculate")) return;
    const epoch = sessionEpoch;
    const retId = activeReturn.id;
    try {
      const res = await api(
        "POST",
        "api/v1/returns/" + encodeURIComponent(retId) + "/calculate",
        undefined,
        { epoch },
      );
      if (epoch !== sessionEpoch) return;
      const reloaded = await openReturn(retId, true, { force: true, epoch });
      if (reloaded && epoch === sessionEpoch) {
        showBanner("info", "Recalculated: Est. simulated tax " + fmtMoney(res.summary.total_simulated_tax)
          + " · " + res.diagnostic_counts.severe + " severe, " + res.diagnostic_counts.warning + " warning.");
      }
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch) return;
      showBanner("error", err.message);
    }
  }

  async function submitReview() {
    if (!activeReturn) return;
    if (!confirmDiscardUnsaved("submit for review")) return;
    const epoch = sessionEpoch;
    const retId = activeReturn.id;
    try {
      await api("POST", "api/v1/returns/" + encodeURIComponent(retId) + "/submit-review", {
        version: activeReturn.version,
      }, { epoch });
      if (epoch !== sessionEpoch) return;
      const reloaded = await openReturn(retId, true, { force: true, epoch });
      await loadManager({ epoch });
      if (reloaded && epoch === sessionEpoch) {
        showBanner("ok", retId + " submitted for review.");
      }
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch) return;
      showBanner("error", err.message);
    }
  }

  async function markReady() {
    if (!activeReturn) return;
    if (!confirmDiscardUnsaved("mark this return ready")) return;
    const epoch = sessionEpoch;
    const retId = activeReturn.id;
    try {
      await api("POST", "api/v1/returns/" + encodeURIComponent(retId) + "/mark-ready", {
        version: activeReturn.version,
      }, { epoch });
      if (epoch !== sessionEpoch) return;
      const reloaded = await openReturn(retId, true, { force: true, epoch });
      await loadManager({ epoch });
      if (reloaded && epoch === sessionEpoch) {
        showBanner("ok", retId + " marked Ready for Filing (simulated only; no actual filing performed).");
      }
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch) return;
      const detail = err.details && err.details.length
        ? " [" + err.details.map((d) => d.code).join(", ") + "]"
        : "";
      showBanner("error", err.message + detail);
      drawerTab = "diagnostics";
      $("drawer").classList.remove("collapsed");
      renderDrawer();
    }
  }

  async function reopenReturn() {
    if (!activeReturn) return;
    if (!confirmDiscardUnsaved("reopen this return")) return;
    const epoch = sessionEpoch;
    const retId = activeReturn.id;
    try {
      await api("POST", "api/v1/returns/" + encodeURIComponent(retId) + "/reopen", {
        version: activeReturn.version,
        reason: "Reopened from CCH desktop workbench.",
      }, { epoch });
      if (epoch !== sessionEpoch) return;
      const reloaded = await openReturn(retId, true, { force: true, epoch });
      await loadManager({ epoch });
      if (reloaded && epoch === sessionEpoch) {
        showBanner("info", retId + " reopened to In Progress.");
      }
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch) return;
      showBanner("error", err.message);
    }
  }

  async function resetDemo() {
    if (!confirmDiscardUnsaved("reset the demo state")) return;
    const resetEpoch = ++sessionEpoch;
    const targetUser = currentUserId;
    clearTimeout(searchTimer);
    abortPendingRequests();
    try {
      const resp = await fetch("./_emulator/reset", { method: "POST" });
      if (resetEpoch !== sessionEpoch) return;
      if (!resp.ok) throw new Error("Reset failed (HTTP " + resp.status + ").");
      const ok = await bootAs(targetUser);
      if (ok) {
        showBanner("ok", "Demo state reset to deterministic Halcyon seed.");
      }
    } catch (err) {
      if (isAbortError(err) || resetEpoch !== sessionEpoch) return;
      showBanner("error", err.message);
    }
  }

  async function bootAs(userId) {
    const epoch = ++sessionEpoch;
    clearTimeout(searchTimer);
    abortPendingRequests();
    const controller = new AbortController();
    activeAbortController = controller;
    const signal = controller.signal;

    bearerToken = null;
    currentUser = null;
    currentUserId = userId;
    clients = [];
    returnsList = [];
    activeReturn = null;
    activeNotes = [];
    activeAudit = [];
    draftValues = {};
    dirtyFields = new Set();
    closeReview();
    $("reviewNotes").value = "";
    closeNr();
    $("tabReturn").hidden = true;
    hideBanner();
    $("userSwitch").value = userId;
    switchTab("manager");
    renderManagerKpis();
    renderManagerTable();
    updateRibbonState();

    try {
      await mintToken(userId, { epoch, signal });
      const me = await api("GET", "api/v1/me", undefined, { epoch, signal });
      if (epoch !== sessionEpoch) return false;
      currentUser = me.user;
      $("userSwitch").value = userId;
      try {
        const cli = await api("GET", "api/v1/clients", undefined, { epoch, signal });
        if (epoch !== sessionEpoch) return false;
        clients = cli.items || [];
      } catch (cliErr) {
        if (isAbortError(cliErr) || epoch !== sessionEpoch) return false;
        clients = [];
      }
      const loaded = await loadManager({ epoch });
      return loaded && epoch === sessionEpoch;
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch) return false;
      showBanner("error", err.message);
      returnsList = [];
      renderManagerKpis();
      renderManagerTable();
      updateRibbonState();
      return false;
    } finally {
      if (activeAbortController === controller) activeAbortController = null;
    }
  }

  function openReviewModal() {
    if (!activeReturn) return;
    if (dirtyFields.size > 0) {
      const count = dirtyFields.size;
      showModalError(
        "reviewError",
        "Unsaved worksheet edit" + (count === 1 ? "" : "s") + " (" + count
        + ") present. Save Worksheet (Ctrl+S) first, or you will be asked to discard before submitting.",
        "warn",
      );
    } else {
      hideModalError("reviewError");
    }
    $("reviewModal").classList.remove("hidden");
  }

  function openNewReturnModal() {
    hideModalError("newReturnError");
    const sel = $("nrClient");
    sel.replaceChildren();
    for (const c of clients) {
      sel.appendChild(el("option", { value: c.id, text: c.id + " · " + c.legal_name }));
    }
    $("newReturnModal").classList.remove("hidden");
  }

  // Wire UI controls
  $("bannerClose").addEventListener("click", hideBanner);
  $("userSwitch").addEventListener("change", () => {
    const nextUser = $("userSwitch").value;
    if (nextUser === currentUserId) return;
    if (!confirmDiscardUnsaved("switch users")) {
      $("userSwitch").value = currentUserId;
      return;
    }
    bootAs(nextUser);
  });
  $("btnManager").addEventListener("click", () => switchTab("manager"));
  $("tabManager").addEventListener("click", () => switchTab("manager"));
  $("tabReturn").addEventListener("click", () => { if (activeReturn) switchTab("return"); });
  $("btnSave").addEventListener("click", saveWorksheet);
  $("btnCalc").addEventListener("click", calcReturn);
  $("btnSubmitReview").addEventListener("click", submitReview);
  $("btnReview").addEventListener("click", openReviewModal);
  $("btnMarkReady").addEventListener("click", markReady);
  $("btnReopen").addEventListener("click", reopenReturn);
  $("btnDiagnostics").addEventListener("click", () => {
    drawerTab = "diagnostics";
    $("drawer").classList.remove("collapsed");
    renderDrawer();
  });
  $("btnNewReturn").addEventListener("click", openNewReturnModal);
  $("btnRefresh").addEventListener("click", () => {
    if (!$("viewReturn").classList.contains("hidden") && activeReturn) openReturn(activeReturn.id, true);
    else loadManager().catch((e) => showBanner("error", e.message));
  });
  $("btnReset").addEventListener("click", resetDemo);

  $("btnToggleDrawer").addEventListener("click", () => {
    const collapsed = $("drawer").classList.toggle("collapsed");
    $("btnToggleDrawer").textContent = collapsed ? "Expand" : "Collapse";
  });
  $("dtabDiags").addEventListener("click", () => { drawerTab = "diagnostics"; $("drawer").classList.remove("collapsed"); renderDrawer(); });
  $("dtabNotes").addEventListener("click", () => { drawerTab = "notes"; $("drawer").classList.remove("collapsed"); renderDrawer(); });
  $("dtabAudit").addEventListener("click", () => { drawerTab = "audit"; $("drawer").classList.remove("collapsed"); renderDrawer(); });

  // Filters & sorting
  ["filterYear", "filterForm", "filterStatus", "filterErrors"].forEach((id) => {
    $(id).addEventListener("change", () => loadManager().catch((e) => {
      if (!isAbortError(e)) showBanner("error", e.message);
    }));
  });
  $("filterSearch").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadManager().catch((e) => {
      if (!isAbortError(e)) showBanner("error", e.message);
    }), 160);
  });
  document.querySelectorAll("#managerTable thead th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const k = th.getAttribute("data-sort");
      if (sortKey === k) sortDir *= -1;
      else { sortKey = k; sortDir = 1; }
      sortReturns();
      renderManagerTable();
    });
  });

  // Review modal
  $("reviewClose").addEventListener("click", closeReview);
  $("reviewCancel").addEventListener("click", closeReview);
  $("reviewConfirm").addEventListener("click", async () => {
    if (!activeReturn) return;
    hideModalError("reviewError");
    if (!confirmDiscardUnsaved("submit a review decision")) {
      showModalError(
        "reviewError",
        "Unsaved worksheet edits were preserved. Save or discard them before submitting a review decision.",
        "warn",
      );
      return;
    }
    const epoch = sessionEpoch;
    const retId = activeReturn.id;
    const btn = $("reviewConfirm");
    btn.disabled = true;
    try {
      await api("POST", "api/v1/returns/" + encodeURIComponent(retId) + "/review", {
        decision: $("reviewDecision").value,
        notes: $("reviewNotes").value.trim(),
        version: activeReturn.version,
      }, { epoch });
      if (epoch !== sessionEpoch) return;
      $("reviewNotes").value = "";
      closeReview();
      const reloaded = await openReturn(retId, true, { force: true, epoch });
      await loadManager({ epoch });
      if (reloaded && epoch === sessionEpoch) {
        showBanner("ok", "Reviewer decision recorded.");
      }
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch) return;
      if ($("reviewModal").classList.contains("hidden")) showBanner("error", err.message);
      else showModalError("reviewError", err.message);
    } finally {
      btn.disabled = false;
    }
  });

  // New Return modal
  $("newReturnClose").addEventListener("click", closeNr);
  $("newReturnCancel").addEventListener("click", closeNr);
  $("newReturnConfirm").addEventListener("click", async () => {
    hideModalError("newReturnError");
    const epoch = sessionEpoch;
    const btn = $("newReturnConfirm");
    btn.disabled = true;
    try {
      const created = await api("POST", "api/v1/returns", {
        client_id: $("nrClient").value,
        tax_year: Number($("nrYear").value),
        form_type: $("nrForm").value,
      }, { epoch });
      if (epoch !== sessionEpoch) return;
      closeNr();
      await loadManager({ epoch });
      if (epoch !== sessionEpoch) return;
      if (dirtyFields.size > 0) {
        showBanner("ok", "Created simulated return " + created.id + ". Current return stayed open to preserve unsaved edits.");
      } else {
        const opened = await openReturn(created.id, false, { force: true, epoch });
        if (opened && epoch === sessionEpoch) {
          showBanner("ok", "Created simulated return " + created.id + ".");
        }
      }
    } catch (err) {
      if (isAbortError(err) || epoch !== sessionEpoch) return;
      if ($("newReturnModal").classList.contains("hidden")) showBanner("error", err.message);
      else showModalError("newReturnError", err.message);
    } finally {
      btn.disabled = false;
    }
  });

  // Keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeReview();
      closeNr();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      if (activeReturn && !$("viewReturn").classList.contains("hidden")) {
        e.preventDefault();
        saveWorksheet();
      }
      return;
    }
    if (e.key === "F9") {
      if (!$("btnCalc").disabled) {
        e.preventDefault();
        calcReturn();
      }
      return;
    }
    if (e.altKey && e.key.toLowerCase() === "m") {
      e.preventDefault();
      switchTab("manager");
      return;
    }
    if (e.altKey && e.key.toLowerCase() === "d" && activeReturn) {
      e.preventDefault();
      drawerTab = "diagnostics";
      $("drawer").classList.remove("collapsed");
      renderDrawer();
      return;
    }
    if (e.altKey && /^[1-6]$/.test(e.key) && activeReturn) {
      e.preventDefault();
      const idx = Number(e.key) - 1;
      const schema = activeReturn.worksheet_schema || [];
      if (schema[idx]) selectWorksheet(schema[idx].id);
      return;
    }
    const tag = (e.target && e.target.tagName) || "";
    if (!$("viewManager").classList.contains("hidden") && !["INPUT", "SELECT", "TEXTAREA", "BUTTON"].includes(tag)) {
      if (e.key === "ArrowDown" && returnsList.length) {
        e.preventDefault();
        selectedManagerIdx = Math.min(returnsList.length - 1, selectedManagerIdx + 1);
        renderManagerTable();
      } else if (e.key === "ArrowUp" && returnsList.length) {
        e.preventDefault();
        selectedManagerIdx = Math.max(0, selectedManagerIdx - 1);
        renderManagerTable();
      } else if (e.key === "Enter" && returnsList[selectedManagerIdx]) {
        e.preventDefault();
        openReturn(returnsList[selectedManagerIdx].id);
      }
    }
  });

  // Auto-open as first synthetic employee (p001) using in-memory bearer token only.
  bootAs("p001");
})();
</script>
</body>
</html>
"""


def render_desktop_ui() -> str:
    """Return the self-contained offline CCH Axcess Tax desktop HTML document."""
    return _DESKTOP_HTML
