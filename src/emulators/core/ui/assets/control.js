/* Control Plane Views:
 * - Global & Per-Provider Live Request Traffic Journal (with Replay & Fault Shortcut)
 * - Fault Injection Rules (with quick presets)
 * - Webhooks Delivery Journal & Flush
 * - Token Minter (with World employee picker)
 * - Snapshots Save/Restore & Seed JSON Export/Import
 */

import { BASE, api, apiJson, copyText, esc, formatNumber, httpStatusClass, methodTag, statusTone, toast } from "./api.js";
import { icons } from "./icons.js";
import { openJsonDrawer } from "./inspector.js";

/* --- 1. Traffic Journal (Global or Scoped to One Provider) --------------------------- */
export async function renderTrafficView(container, { provider = null, onReplay, onInjectFault, onCountUpdate }) {
  let method = "";
  let statusClass = "";
  let faultOnly = false;
  let q = "";
  let liveTimer = null;

  container.innerHTML = `
    <div class="view-toolbar">
      <strong style="font-size:14px">${provider ? `${esc(provider)} requests` : "Global Request Journal"}</strong>
      <div class="input-with-icon" style="flex:1;min-width:170px;max-width:300px">
        <span class="input-icon">${icons.search}</span>
        <input type="search" id="trSearch" placeholder="Filter by path, host, or query…">
      </div>
      <select id="trMethod">
        <option value="">All methods</option>
        <option>GET</option><option>POST</option><option>PUT</option><option>PATCH</option><option>DELETE</option>
      </select>
      <select id="trStatus">
        <option value="">All statuses</option>
        <option value="2">2xx OK</option>
        <option value="3">3xx Redirect</option>
        <option value="4">4xx Client error</option>
        <option value="5">5xx Server error</option>
      </select>
      <label class="small" style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
        <input type="checkbox" id="trFaultOnly"> Faults only
      </label>
      <label class="small" style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
        <input type="checkbox" id="trLive"> Auto-refresh (2s)
      </label>
      <button type="button" class="btn sm" id="trRefresh">${icons.refresh}<span>Refresh</span></button>
      ${provider ? `<button type="button" class="btn sm danger-outline" id="trClear">Clear log</button>` : ""}
    </div>
    <div id="trStatsSlot"></div>
    <div id="trTableSlot"><div class="skeleton-block"></div></div>
  `;

  async function load() {
    if (!document.body.contains(container)) {
      if (liveTimer) clearInterval(liveTimer);
      return;
    }
    const params = new URLSearchParams({ limit: "250" });
    if (provider) params.set("provider", provider);
    if (method) params.set("method", method);
    if (statusClass) params.set("status_class", statusClass);
    if (faultOnly) params.set("fault_only", "1");
    if (q) params.set("q", q);

    const data = await api(`/_emulator/ui/api/traffic?${params}`);
    if (onCountUpdate && !provider) onCountUpdate(data.count);
    const st = data.stats;
    container.querySelector("#trStatsSlot").innerHTML = `
      <div class="stat-strip">
        <div class="stat-cell"><div class="stat-label">Matched Requests</div><div class="stat-value">${formatNumber(data.count)}</div></div>
        <div class="stat-cell"><div class="stat-label">2xx OK</div><div class="stat-value" style="color:var(--ok)">${formatNumber(st.ok)}</div></div>
        <div class="stat-cell"><div class="stat-label">4xx Client</div><div class="stat-value" style="color:var(--warn)">${formatNumber(st.client_err)}</div></div>
        <div class="stat-cell"><div class="stat-label">5xx Server</div><div class="stat-value" style="color:var(--err)">${formatNumber(st.server_err)}</div></div>
        <div class="stat-cell"><div class="stat-label">Faults / Quotas</div><div class="stat-value" style="color:var(--err)">${formatNumber(st.faults)}</div></div>
      </div>
    `;

    const slot = container.querySelector("#trTableSlot");
    if (!data.requests.length) {
      slot.innerHTML = `<div class="panel"><div class="empty-hint">No captured requests yet. Send a request via the <strong>API Playground</strong>, run an <strong>MCP tool</strong>, or point your SDK at the emulator.</div></div>`;
      return;
    }

    slot.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>Time</th>
              ${provider ? "" : "<th>Provider</th>"}
              <th>Method</th>
              <th>Host &amp; Path</th>
              <th>Status</th>
              <th class="num">Latency</th>
            </tr>
          </thead>
          <tbody>
            ${data.requests
              .map(
                (r, idx) => `
              <tr class="clickable tr-row" data-idx="${idx}">
                <td class="mono small muted">${esc((r.time || "").slice(11, 23))}</td>
                ${provider ? "" : `<td><span class="chip">${esc(r.provider)}</span></td>`}
                <td>${methodTag(r.method)}</td>
                <td class="mono small">
                  <span class="muted">${esc(r.host)}</span>${esc(r.path)}${r.query ? `<span class="muted">?${esc(r.query)}</span>` : ""}
                </td>
                <td>
                  <span class="status-pill ${httpStatusClass(r.status)} mono">${r.status ?? "—"}</span>
                  ${r.fault ? `<span class="chip err">${esc(r.fault)}</span>` : ""}
                </td>
                <td class="mono num small muted">${r.duration_ms} ms</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;

    slot.querySelectorAll(".tr-row").forEach((tr) => {
      tr.addEventListener("click", () => {
        const entry = data.requests[Number(tr.dataset.idx)];
        openJsonDrawer(
          `${entry.method} ${entry.path}`,
          `${entry.provider} · HTTP ${entry.status} · ${entry.duration_ms} ms`,
          entry,
          [
            {
              label: "Replay in Playground",
              primary: true,
              onClick: () => onReplay && onReplay(entry),
            },
            {
              label: "Inject fault on path",
              onClick: () => onInjectFault && onInjectFault(entry.provider, entry.path, entry.method),
            },
          ]
        );
      });
    });
  }

  let searchTimer = null;
  container.querySelector("#trSearch").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      q = e.target.value;
      load();
    }, 200);
  });
  container.querySelector("#trMethod").addEventListener("change", (e) => {
    method = e.target.value;
    load();
  });
  container.querySelector("#trStatus").addEventListener("change", (e) => {
    statusClass = e.target.value;
    load();
  });
  container.querySelector("#trFaultOnly").addEventListener("change", (e) => {
    faultOnly = e.target.checked;
    load();
  });
  container.querySelector("#trLive").addEventListener("change", (e) => {
    if (liveTimer) clearInterval(liveTimer);
    if (e.target.checked) liveTimer = setInterval(load, 2000);
  });
  container.querySelector("#trRefresh").addEventListener("click", load);
  const clearBtn = container.querySelector("#trClear");
  if (clearBtn) {
    clearBtn.addEventListener("click", async () => {
      await api(`/${encodeURIComponent(provider)}/_emulator/requests`, { method: "DELETE" });
      toast("Request journal cleared", "ok");
      load();
    });
  }

  await load();
}

/* --- 2. Provider Control Plane (Faults, Webhooks, Tokens, Snapshots, Seed) ----------- */
export async function renderControlPlaneTab(container, blueprint, worldPeople, callbacks) {
  const provName = blueprint.provider.name;
  const [faultsResp, webhooksResp] = await Promise.all([
    api(`/${encodeURIComponent(provName)}/_emulator/faults`),
    api(`/${encodeURIComponent(provName)}/_emulator/webhooks`),
  ]);
  const faults = faultsResp.faults || [];
  const deliveries = webhooksResp.deliveries || [];
  const snapshots = blueprint.runtime.snapshots || [];

  container.innerHTML = `
    <div class="impl-split">
      <div>
        <!-- Fault Injection -->
        <div class="panel">
          <div class="panel-head">
            <h4>Fault &amp; Latency Injection (${faults.length})</h4>
            ${faults.length ? `<button type="button" class="btn sm danger-outline" id="cpClearFaults">Clear all</button>` : ""}
          </div>
          <div class="panel-body">
            <div class="btn-row" style="margin-bottom:10px">
              <span class="small muted">Quick presets:</span>
              <button type="button" class="btn sm preset-fault" data-status="429" data-delay="0" data-times="1">429 Rate Limit (1x)</button>
              <button type="button" class="btn sm preset-fault" data-status="503" data-delay="0" data-times="2">503 Outage (2x)</button>
              <button type="button" class="btn sm preset-fault" data-status="" data-delay="1500" data-times="3">+1500ms Latency (3x)</button>
              <button type="button" class="btn sm preset-fault" data-status="401" data-delay="0" data-times="1">401 Expired Token (1x)</button>
            </div>
            <form id="cpFaultForm" class="btn-row" style="margin-bottom:12px">
              <input type="text" id="cpFPath" value=".*" placeholder="path regex" style="flex:2;min-width:140px" class="mono">
              <select id="cpFMethod" style="width:94px">
                <option value="">Any</option><option>GET</option><option>POST</option><option>PUT</option><option>PATCH</option><option>DELETE</option>
              </select>
              <input type="number" id="cpFStatus" value="429" placeholder="status" style="width:78px">
              <input type="number" id="cpFTimes" value="1" placeholder="times" style="width:68px">
              <input type="number" id="cpFDelay" value="0" placeholder="delay ms" style="width:88px">
              <button type="submit" class="btn primary">Add rule</button>
            </form>
            ${
              faults.length
                ? `<table class="data-table">
                    <thead><tr><th>ID</th><th>Method</th><th>Path Regex</th><th>Status</th><th>Delay</th><th>Remaining</th><th></th></tr></thead>
                    <tbody>
                      ${faults
                        .map(
                          (f) => `
                        <tr>
                          <td class="mono small">${esc(f.id)}</td>
                          <td>${f.method ? methodTag(f.method) : '<span class="muted">ANY</span>'}</td>
                          <td class="mono small">${esc(f.path)}</td>
                          <td>${f.status ? `<span class="status-pill err mono">${f.status}</span>` : "—"}</td>
                          <td class="mono small">${f.delay_ms || 0} ms</td>
                          <td class="mono num">${f.times === null ? "∞" : f.times} <span class="muted">(${f.hits} hits)</span></td>
                          <td><button type="button" class="btn sm ghost del-fault" data-id="${esc(f.id)}">${icons.trash}</button></td>
                        </tr>`
                        )
                        .join("")}
                    </tbody>
                  </table>`
                : `<div class="small muted">No active fault rules on ${esc(provName)}.</div>`
            }
          </div>
        </div>

        <!-- Webhooks -->
        <div class="panel">
          <div class="panel-head">
            <h4>Webhook Deliveries (${deliveries.length})</h4>
            <div class="btn-row">
              <button type="button" class="btn sm" id="cpFlushWebhooks">Flush pending</button>
              ${deliveries.length ? `<button type="button" class="btn sm danger-outline" id="cpClearWebhooks">Clear</button>` : ""}
            </div>
          </div>
          <div class="panel-body tight">
            ${
              deliveries.length
                ? `<table class="data-table">
                    <thead><tr><th>Created</th><th>Event</th><th>URL</th><th>Status</th><th class="num">Resp</th></tr></thead>
                    <tbody>
                      ${deliveries
                        .slice()
                        .reverse()
                        .map(
                          (d, idx) => `
                        <tr class="clickable wh-row" data-idx="${idx}">
                          <td class="mono small muted">${esc((d.created_at || "").slice(11, 19))}</td>
                          <td class="mono small">${esc(d.event_type)}</td>
                          <td class="mono small truncate">${esc(d.url)}</td>
                          <td><span class="status-pill ${statusTone(d.status)}">${esc(d.status)}</span></td>
                          <td class="mono num">${esc(d.response_status ?? d.error ?? "—")}</td>
                        </tr>`
                        )
                        .join("")}
                    </tbody>
                  </table>`
                : `<div class="empty-hint">No outgoing webhook deliveries logged yet for ${esc(provName)}.</div>`
            }
          </div>
        </div>
      </div>

      <div>
        <!-- Token Minter -->
        <div class="panel">
          <div class="panel-head"><h4>Mint Access Token</h4></div>
          <div class="panel-body">
            <form id="cpMintForm" class="form-grid">
              <div class="form-field">
                <label>Delegated World User</label>
                <select id="cpTokUser">
                  <option value="">(App-only / no user)</option>
                  ${worldPeople
                    .filter((p) => !p.is_external)
                    .map(
                      (p) =>
                        `<option value="${esc(p.id)}">${esc(p.display_name)} — ${esc(p.email)} (${esc(p.id)}${p.is_admin ? " · admin" : ""})</option>`
                    )
                    .join("")}
                </select>
              </div>
              <div class="form-field">
                <label>Scopes (space-separated, optional)</label>
                <input type="text" id="cpTokScopes" placeholder="e.g. Mail.Read Files.ReadWrite.All">
              </div>
              <div class="btn-row">
                <label class="small" style="display:inline-flex;align-items:center;gap:5px"><input type="checkbox" id="cpTokApp"> App-only grant</label>
                <button type="submit" class="btn primary" style="margin-left:auto">${icons.key}<span>Mint token</span></button>
              </div>
            </form>
            <div id="cpTokOut" style="margin-top:10px"></div>
          </div>
        </div>

        <!-- Snapshots & Seed Import/Export -->
        <div class="panel">
          <div class="panel-head"><h4>Snapshots &amp; Seed State</h4></div>
          <div class="panel-body">
            <div class="inline-form" style="margin-bottom:10px">
              <input type="text" id="cpSnapName" placeholder="Snapshot name (e.g. before-sync)">
              <button type="button" class="btn primary" id="cpSaveSnap">Save snapshot</button>
            </div>
            ${
              snapshots.length
                ? `<div class="btn-row" style="margin-bottom:12px">
                    ${snapshots
                      .map((s) => `<button type="button" class="btn sm restore-snap" data-s="${esc(s)}">Restore ${esc(s)}</button>`)
                      .join("")}
                  </div>`
                : `<div class="small muted" style="margin-bottom:12px">No named snapshots saved yet.</div>`
            }
            <div class="btn-row" style="border-top:1px solid var(--border);padding-top:10px">
              <a class="btn sm" href="${BASE}/${encodeURIComponent(provName)}/_emulator/seed/export" target="_blank">${icons.download}<span>Export seed JSON</span></a>
              <button type="button" class="btn sm danger-outline" id="cpResetProv">Reset ${esc(provName)}</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  `;

  container.querySelectorAll(".preset-fault").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const rule = {
        path: ".*",
        status: btn.dataset.status ? Number(btn.dataset.status) : null,
        delay_ms: Number(btn.dataset.delay || 0),
        times: Number(btn.dataset.times || 1),
      };
      await apiJson(`/${encodeURIComponent(provName)}/_emulator/faults`, "POST", rule);
      toast("Fault rule added", "ok");
      callbacks.onReload();
    });
  });

  container.querySelector("#cpFaultForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const rule = {
      path: container.querySelector("#cpFPath").value.trim() || ".*",
      method: container.querySelector("#cpFMethod").value || null,
      status: container.querySelector("#cpFStatus").value ? Number(container.querySelector("#cpFStatus").value) : null,
      times: container.querySelector("#cpFTimes").value ? Number(container.querySelector("#cpFTimes").value) : null,
      delay_ms: Number(container.querySelector("#cpFDelay").value || 0),
    };
    await apiJson(`/${encodeURIComponent(provName)}/_emulator/faults`, "POST", rule);
    toast("Fault rule added", "ok");
    callbacks.onReload();
  });

  const clearF = container.querySelector("#cpClearFaults");
  if (clearF) {
    clearF.onclick = async () => {
      await api(`/${encodeURIComponent(provName)}/_emulator/faults`, { method: "DELETE" });
      toast("Fault rules cleared", "ok");
      callbacks.onReload();
    };
  }
  container.querySelectorAll(".del-fault").forEach((b) => {
    b.onclick = async () => {
      await api(`/${encodeURIComponent(provName)}/_emulator/faults/${encodeURIComponent(b.dataset.id)}`, { method: "DELETE" });
      callbacks.onReload();
    };
  });

  container.querySelector("#cpFlushWebhooks").onclick = async () => {
    const r = await apiJson(`/${encodeURIComponent(provName)}/_emulator/webhooks/flush`, "POST", {});
    toast(`Flushed ${r.flushed || 0} queued webhook(s)`, "ok");
    callbacks.onReload();
  };
  const clearWh = container.querySelector("#cpClearWebhooks");
  if (clearWh) {
    clearWh.onclick = async () => {
      await api(`/${encodeURIComponent(provName)}/_emulator/webhooks`, { method: "DELETE" });
      callbacks.onReload();
    };
  }
  const revDeliveries = deliveries.slice().reverse();
  container.querySelectorAll(".wh-row").forEach((tr) => {
    tr.onclick = () => {
      const d = revDeliveries[Number(tr.dataset.idx)];
      openJsonDrawer(`Webhook: ${d.event_type}`, `${d.status} · ${d.url}`, d);
    };
  });

  container.querySelector("#cpMintForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const user = container.querySelector("#cpTokUser").value || null;
    const scopes = container.querySelector("#cpTokScopes").value.split(/\s+/).filter(Boolean);
    const appOnly = container.querySelector("#cpTokApp").checked || !user;
    try {
      const tok = await apiJson(`/${encodeURIComponent(provName)}/_emulator/tokens`, "POST", {
        user,
        scopes,
        app_only: appOnly,
      });
      const tokenStr = tok.access_token || tok.token || "";
      container.querySelector("#cpTokOut").innerHTML = `
        <div class="btn-row" style="margin-bottom:6px">
          <span class="status-pill ok">Minted</span>
          ${tokenStr ? `<button type="button" class="btn sm" id="cpCopyTok">${icons.copy}<span>Copy access_token</span></button>` : ""}
        </div>
        <pre class="code-block" style="max-height:180px">${esc(JSON.stringify(tok, null, 2))}</pre>
      `;
      const copyBtn = container.querySelector("#cpCopyTok");
      if (copyBtn) copyBtn.onclick = () => copyText(tokenStr, "Copied access token");
    } catch (err) {
      toast(`Mint failed: ${err.message}`, "err");
    }
  });

  container.querySelector("#cpSaveSnap").onclick = async () => {
    const name = container.querySelector("#cpSnapName").value.trim();
    const res = await apiJson(`/${encodeURIComponent(provName)}/_emulator/snapshots`, "POST", name ? { name } : {});
    toast(`Saved snapshot "${res.name}"`, "ok");
    callbacks.onReload();
  };
  container.querySelectorAll(".restore-snap").forEach((b) => {
    b.onclick = async () => {
      await apiJson(`/${encodeURIComponent(provName)}/_emulator/snapshots/${encodeURIComponent(b.dataset.s)}/restore`, "POST", {});
      toast(`Restored snapshot "${b.dataset.s}"`, "ok");
      callbacks.onReload();
    };
  });
  container.querySelector("#cpResetProv").onclick = async () => {
    await apiJson(`/${encodeURIComponent(provName)}/_emulator/reset`, "POST", {});
    toast(`Reset ${provName} to seeded state`, "ok");
    callbacks.onReload();
  };
}
