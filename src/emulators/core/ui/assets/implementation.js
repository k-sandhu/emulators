/* Implementation Explorer:
 * - Introspected HTTP/WS Routes + Live API Playground (Host & Prefix routing + Auto-Auth)
 * - Native MCP Server Explorer + Procedural JSON-Schema Tool Runner
 * - Control-Plane Actions Runner
 * - Provider Blueprint, Module Map, Credentials, and Rendered Docs / Known Gaps
 */

import {
  BASE,
  api,
  apiJson,
  copyText,
  esc,
  formatNumber,
  httpStatusClass,
  methodTag,
  renderMarkdown,
  toast,
} from "./api.js";
import { icons } from "./icons.js";
import { openSourceViewer } from "./inspector.js";

/* --- 1. Routes & API Playground ------------------------------------------------------ */
export function renderRoutesTab(container, blueprint, worldPeople, playgroundDraft, onTrafficChanged) {
  const prov = blueprint.provider;
  const routes = blueprint.implementation.routes || [];
  const docEndpoints = (blueprint.implementation.docs && blueprint.implementation.docs.documented_endpoints) || [];
  const hasCatchall = routes.some((r) => r.is_catchall) || routes.length <= 10;

  let filterText = "";
  let filterMethod = "";
  let showDocTable = hasCatchall && docEndpoints.length > routes.length;

  const defaultHost = prov.hosts.find((h) => !h.includes("*")) || (prov.hosts[0] || "localhost").replace("*", "halcyonadvisory");
  const draft = playgroundDraft || {
    method: (routes[0] && routes[0].methods[0]) || "GET",
    path: (routes[0] && routes[0].sample_path) || "/",
    mode: "host",
    host: defaultHost,
    auth_mode: "mint_user",
    auth_user: (worldPeople.find((p) => !p.is_external && p.active) || {}).id || "",
    headers: "{}",
    body: "",
  };

  container.innerHTML = `
    <div class="impl-split">
      <div>
        <div class="panel">
          <div class="panel-head">
            <div class="btn-row" style="flex:1">
              <div class="input-with-icon" style="flex:1;min-width:170px">
                <span class="input-icon">${icons.search}</span>
                <input type="search" id="routeFilterInput" placeholder="Filter ${routes.length} routes by path, group, or handler…">
              </div>
              <select id="routeMethodFilter" aria-label="Filter by HTTP method">
                <option value="">All methods</option>
                <option>GET</option><option>POST</option><option>PUT</option><option>PATCH</option><option>DELETE</option><option>WS</option>
              </select>
              ${
                docEndpoints.length
                  ? `<div class="segmented">
                      <button type="button" class="seg-btn ${!showDocTable ? "active" : ""}" data-rm="live">Live ASGI (${routes.length})</button>
                      <button type="button" class="seg-btn ${showDocTable ? "active" : ""}" data-rm="doc">Documented (${docEndpoints.length})</button>
                    </div>`
                  : ""
              }
            </div>
          </div>
          <div class="panel-body tight" id="routeListBody" style="max-height:72vh;overflow-y:auto"></div>
        </div>
      </div>

      <div class="sticky-pane">
        <div class="panel">
          <div class="panel-head">
            <h4>Live API Playground</h4>
            <a class="small" href="${BASE}/${encodeURIComponent(prov.name)}/_emulator/docs" target="_blank" rel="noopener">OpenAPI Docs ↗</a>
          </div>
          <div class="panel-body">
            <form id="pgForm" class="form-grid">
              <div class="pg-url-row">
                <select id="pgMethod">
                  ${["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "PROPFIND"].map((m) => `<option ${draft.method === m ? "selected" : ""}>${m}</option>`).join("")}
                </select>
                <input type="text" id="pgPath" class="mono" value="${esc(draft.path)}" placeholder="/v1/...">
                <button type="submit" class="btn primary" id="pgSendBtn">${icons.play}<span>Send</span></button>
              </div>
              <div class="pg-row-2">
                <select id="pgMode" title="Routing mode">
                  <option value="host" ${draft.mode === "host" ? "selected" : ""}>Real Vendor Host</option>
                  <option value="prefix" ${draft.mode === "prefix" ? "selected" : ""}>Gateway Prefix (/${esc(prov.name)})</option>
                </select>
                <select id="pgHost" title="Target vendor hostname">
                  ${(prov.hosts.length ? prov.hosts : ["localhost"])
                    .map((h) => {
                      const concrete = h.replace("*", "halcyonadvisory");
                      return `<option value="${esc(concrete)}" ${draft.host === concrete ? "selected" : ""}>${esc(concrete)}</option>`;
                    })
                    .join("")}
                </select>
              </div>
              <div class="pg-row-2">
                <select id="pgAuthMode" title="Authentication helper">
                  <option value="mint_user" ${draft.auth_mode === "mint_user" ? "selected" : ""}>Auto-mint Bearer (User)</option>
                  <option value="mint_app" ${draft.auth_mode === "mint_app" ? "selected" : ""}>Auto-mint Bearer (App-only)</option>
                  <option value="none" ${draft.auth_mode === "none" ? "selected" : ""}>No automatic auth</option>
                </select>
                <select id="pgAuthUser" title="Delegated World user">
                  ${worldPeople
                    .filter((p) => !p.is_external)
                    .map(
                      (p) =>
                        `<option value="${esc(p.id)}" ${draft.auth_user === p.id ? "selected" : ""}>${esc(p.display_name)} (${esc(p.id)}${p.is_admin ? " · admin" : ""}${!p.active ? " · departed" : ""})</option>`
                    )
                    .join("")}
                </select>
              </div>
              <div class="form-field">
                <label>Extra Headers (JSON object)</label>
                <textarea rows="2" id="pgHeaders" placeholder='{"Accept": "application/json"}'>${esc(draft.headers || "{}")}</textarea>
              </div>
              <div class="form-field">
                <label>Request Body (JSON or raw text)</label>
                <textarea rows="4" id="pgBody" placeholder='{"name": "example"}'>${esc(draft.body || "")}</textarea>
              </div>
            </form>
            <div id="pgResult" style="margin-top:12px"></div>
          </div>
        </div>
      </div>
    </div>
  `;

  function loadIntoPlayground(method, path) {
    const m = method.split(/[\s,/]+/)[0].toUpperCase();
    const mSel = container.querySelector("#pgMethod");
    if (!Array.from(mSel.options).some((o) => o.value === m)) {
      const opt = document.createElement("option");
      opt.value = m;
      opt.textContent = m;
      mSel.appendChild(opt);
    }
    mSel.value = m;
    container.querySelector("#pgPath").value = path;
    container.querySelector("#pgPath").focus();
  }

  function renderList() {
    const body = container.querySelector("#routeListBody");
    const q = filterText.trim().toLowerCase();

    if (showDocTable) {
      const filtered = docEndpoints.filter((e) => {
        if (filterMethod && !e.methods.toUpperCase().includes(filterMethod)) return false;
        if (q && !e.path.toLowerCase().includes(q) && !e.notes.toLowerCase().includes(q)) return false;
        return true;
      });
      if (!filtered.length) {
        body.innerHTML = `<div class="empty-hint">No documented endpoints match that filter.</div>`;
        return;
      }
      body.innerHTML = filtered
        .map(
          (e) => `
        <div class="route-row">
          <div style="display:flex;flex-wrap:wrap;gap:3px;min-width:56px">${e.methods
            .split(/[\s,/]+/)
            .filter(Boolean)
            .slice(0, 3)
            .map((m) => methodTag(m))
            .join("")}</div>
          <div class="route-info">
            <div class="route-path">${esc(e.path)}</div>
            ${e.notes ? `<div class="route-summary">${esc(e.notes)}</div>` : ""}
          </div>
          <div class="route-actions">
            <button type="button" class="btn sm try-doc-route" data-m="${esc(e.methods)}" data-p="${esc(e.path)}">Try</button>
          </div>
        </div>`
        )
        .join("");
      body.querySelectorAll(".try-doc-route").forEach((b) => {
        b.addEventListener("click", () => loadIntoPlayground(b.dataset.m, b.dataset.p));
      });
      return;
    }

    const filtered = routes.filter((r) => {
      if (filterMethod && !r.methods.includes(filterMethod)) return false;
      if (
        q &&
        !r.path.toLowerCase().includes(q) &&
        !r.group.toLowerCase().includes(q) &&
        !r.name.toLowerCase().includes(q) &&
        !r.summary.toLowerCase().includes(q)
      ) {
        return false;
      }
      return true;
    });

    if (!filtered.length) {
      body.innerHTML = `<div class="empty-hint">No routes match that filter.</div>`;
      return;
    }

    // Group by route.group
    const groups = new Map();
    for (const r of filtered) {
      if (!groups.has(r.group)) groups.set(r.group, []);
      groups.get(r.group).push(r);
    }

    body.innerHTML = Array.from(groups.entries())
      .map(
        ([grp, list]) => `
      <div style="padding:6px 12px;background:var(--bg-subtle);border-bottom:1px solid var(--border);font-size:12px;font-weight:600;color:var(--ink-secondary);display:flex;justify-content:space-between">
        <span>${esc(grp)}</span><span class="count-pill">${list.length}</span>
      </div>
      ${list
        .map(
          (r) => `
        <div class="route-row">
          <div style="display:flex;flex-direction:column;gap:3px">${r.methods.map((m) => methodTag(m)).join("")}</div>
          <div class="route-info">
            <div class="route-path">${esc(r.path)}${r.is_catchall ? ' <span class="chip warn">dispatcher</span>' : ""}</div>
            ${r.summary ? `<div class="route-summary">${esc(r.summary)}</div>` : ""}
            <div class="small muted" style="margin-top:3px">
              <code>${esc(r.name)}</code>
              ${r.query_params.length ? ` · query: ${r.query_params.slice(0, 5).map((qp) => `<code>${esc(qp.name)}</code>`).join(", ")}` : ""}
            </div>
          </div>
          <div class="route-actions">
            ${
              r.source_file
                ? `<button type="button" class="btn sm ghost view-src" data-file="${esc(r.source_file)}" data-line="${r.source_line || 1}" title="Inspect ${esc(r.source_file)}:${r.source_line || 1}">${icons.code}</button>`
                : ""
            }
            ${
              r.methods[0] !== "WS"
                ? `<button type="button" class="btn sm try-route" data-m="${esc(r.methods[0])}" data-p="${esc(r.sample_path)}">Try</button>`
                : ""
            }
          </div>
        </div>`
        )
        .join("")}`
      )
      .join("");

    body.querySelectorAll(".view-src").forEach((b) => {
      b.addEventListener("click", () => openSourceViewer(b.dataset.file, Number(b.dataset.line || 1)));
    });
    body.querySelectorAll(".try-route").forEach((b) => {
      b.addEventListener("click", () => loadIntoPlayground(b.dataset.m, b.dataset.p));
    });
  }

  container.querySelector("#routeFilterInput").addEventListener("input", (e) => {
    filterText = e.target.value;
    renderList();
  });
  container.querySelector("#routeMethodFilter").addEventListener("change", (e) => {
    filterMethod = e.target.value;
    renderList();
  });
  container.querySelectorAll(".seg-btn[data-rm]").forEach((btn) => {
    btn.addEventListener("click", () => {
      showDocTable = btn.dataset.rm === "doc";
      container.querySelectorAll(".seg-btn[data-rm]").forEach((b) => b.classList.toggle("active", b === btn));
      renderList();
    });
  });

  const authModeEl = container.querySelector("#pgAuthMode");
  const authUserEl = container.querySelector("#pgAuthUser");
  const syncAuthVisibility = () => {
    authUserEl.disabled = authModeEl.value !== "mint_user";
  };
  authModeEl.addEventListener("change", syncAuthVisibility);
  syncAuthVisibility();

  container.querySelector("#pgForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const resBox = container.querySelector("#pgResult");
    const sendBtn = container.querySelector("#pgSendBtn");
    sendBtn.disabled = true;
    resBox.innerHTML = `<div class="small muted">Sending request…</div>`;
    try {
      const headersText = container.querySelector("#pgHeaders").value.trim();
      const headers = headersText ? JSON.parse(headersText) : {};
      const payload = {
        method: container.querySelector("#pgMethod").value,
        path: container.querySelector("#pgPath").value.trim() || "/",
        mode: container.querySelector("#pgMode").value,
        host: container.querySelector("#pgHost").value,
        auth_mode: authModeEl.value,
        auth_user: authUserEl.value || null,
        headers,
        body: container.querySelector("#pgBody").value,
      };
      const out = await apiJson(`/_emulator/ui/api/providers/${encodeURIComponent(prov.name)}/playground`, "POST", payload);
      const formatted =
        out.body_kind === "json"
          ? JSON.stringify(out.body, null, 2)
          : out.body_kind === "empty"
            ? "(empty response body)"
            : typeof out.body === "string"
              ? out.body
              : JSON.stringify(out.body, null, 2);
      resBox.innerHTML = `
        ${out.request.mint_error ? `<div class="chip warn" style="margin-bottom:8px">${esc(out.request.mint_error)}</div>` : ""}
        <div class="btn-row" style="margin-bottom:8px">
          <span class="status-pill ${httpStatusClass(out.status)} mono">HTTP ${out.status}</span>
          <span class="mono small muted">${out.duration_ms} ms</span>
          <span class="small muted truncate" title="${esc(out.request.url)}">${esc(out.request.url)}</span>
          <button type="button" class="btn sm ghost" id="pgCopyResp" style="margin-left:auto">${icons.copy}</button>
        </div>
        <details style="margin-bottom:8px">
          <summary class="small muted" style="cursor:pointer">Response headers (${Object.keys(out.headers || {}).length})</summary>
          <pre class="code-block" style="max-height:140px;margin-top:6px">${esc(JSON.stringify(out.headers, null, 2))}</pre>
        </details>
        <pre class="code-block" style="max-height:360px">${esc(formatted)}</pre>
      `;
      resBox.querySelector("#pgCopyResp").onclick = () => copyText(formatted, "Copied response body");
      onTrafficChanged && onTrafficChanged();
    } catch (err) {
      resBox.innerHTML = `<div class="chip err">${esc(err.message)}</div>`;
    } finally {
      sendBtn.disabled = false;
    }
  });

  renderList();
}

/* --- 2. MCP Server & Procedural JSON-Schema Tool Runner ------------------------------ */
export function renderMcpTab(container, blueprint, worldPeople, onTrafficChanged) {
  const prov = blueprint.provider;
  const mcp = blueprint.mcp;
  if (!mcp || !mcp.available) {
    container.innerHTML = `<div class="panel"><div class="empty-hint">No native MCP server is registered for <code>${esc(prov.name)}</code>.</div></div>`;
    return;
  }

  let selectedTool = mcp.tools[0] || null;
  let searchQ = "";
  let delegatedUser = "";

  container.innerHTML = `
    <div class="panel">
      <div class="panel-body">
        <div class="btn-row" style="justify-content:space-between">
          <div>
            <strong>${esc(mcp.serverName)}</strong> <span class="mono small muted">v${esc(mcp.serverVersion)}</span>
            <span class="chip ${mcp.matchesOfficial ? "mcp" : ""}" style="margin-left:6px">${esc(mcp.officialStatus)}</span>
            <span class="chip">${mcp.toolCount} tools</span>
            <span class="chip">${mcp.resourceCount} resources</span>
            ${mcp.promptCount ? `<span class="chip">${mcp.promptCount} prompts</span>` : ""}
          </div>
          <div class="btn-row">
            <span class="small muted">Run as user:</span>
            <select id="mcpUserSelect">
              <option value="">Default (app / local test identity)</option>
              ${worldPeople
                .filter((p) => !p.is_external)
                .map((p) => `<option value="${esc(p.id)}">${esc(p.display_name)} (${esc(p.id)}${p.is_admin ? " · admin" : ""})</option>`)
                .join("")}
            </select>
          </div>
        </div>
        ${mcp.officialNotes ? `<p class="small secondary" style="margin:8px 0 0">${esc(mcp.officialNotes)}</p>` : ""}
        <div class="small muted" style="margin-top:6px">
          HTTP: <code>${esc(prov.prefix_url)}/_emulator/mcp</code> · Remote host: <code>https://${esc(prov.mcp_host)}/mcp</code> · stdio: <code>uv run emulators mcp ${esc(prov.name)}</code>
        </div>
      </div>
    </div>

    <div class="impl-split">
      <div class="panel">
        <div class="panel-head">
          <div class="input-with-icon" style="flex:1">
            <span class="input-icon">${icons.search}</span>
            <input type="search" id="mcpToolSearch" placeholder="Filter ${mcp.tools.length} MCP tools…">
          </div>
        </div>
        <div class="panel-body tight" id="mcpToolList" style="max-height:64vh;overflow-y:auto"></div>
      </div>

      <div class="sticky-pane" id="mcpRunnerPane"></div>
    </div>

    ${
      mcp.resources && mcp.resources.length
        ? `<div class="panel">
            <div class="panel-head"><h4>MCP Resources (${mcp.resources.length})</h4></div>
            <div class="panel-body tight">
              <table class="data-table">
                <thead><tr><th>URI</th><th>Name</th><th>Description</th><th style="width:90px"></th></tr></thead>
                <tbody>
                  ${mcp.resources
                    .map(
                      (r) => `
                    <tr>
                      <td class="mono small">${esc(r.uri)}</td>
                      <td>${esc(r.name)}</td>
                      <td class="secondary">${esc(r.description)}</td>
                      <td><button type="button" class="btn sm read-mcp-res" data-uri="${esc(r.uri)}">Read</button></td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
              <div id="mcpResOutput" style="padding:12px" class="hidden"></div>
            </div>
          </div>`
        : ""
    }
  `;

  container.querySelector("#mcpUserSelect").addEventListener("change", (e) => {
    delegatedUser = e.target.value;
  });

  function renderToolList() {
    const listEl = container.querySelector("#mcpToolList");
    const q = searchQ.trim().toLowerCase();
    const filtered = mcp.tools.filter(
      (t) => !q || t.name.toLowerCase().includes(q) || (t.description || "").toLowerCase().includes(q)
    );
    if (!filtered.length) {
      listEl.innerHTML = `<div class="empty-hint">No tools match "${esc(searchQ)}".</div>`;
      return;
    }
    listEl.innerHTML = filtered
      .map(
        (t) => `
      <div class="route-row" style="cursor:pointer;${selectedTool && selectedTool.name === t.name ? "background:var(--accent-soft)" : ""}" data-tool="${esc(t.name)}">
        <div class="route-info">
          <div class="route-path" style="color:${selectedTool && selectedTool.name === t.name ? "var(--accent)" : "inherit"}">${esc(t.name)}</div>
          <div class="route-summary">${esc(t.description || "")}</div>
        </div>
        <span class="count-pill">${Object.keys((t.inputSchema && t.inputSchema.properties) || {}).length} args</span>
      </div>`
      )
      .join("");
    listEl.querySelectorAll(".route-row[data-tool]").forEach((row) => {
      row.addEventListener("click", () => {
        selectedTool = mcp.tools.find((t) => t.name === row.dataset.tool) || null;
        renderToolList();
        renderRunner();
      });
    });
  }

  function renderRunner() {
    const pane = container.querySelector("#mcpRunnerPane");
    if (!selectedTool) {
      pane.innerHTML = `<div class="panel"><div class="empty-hint">Select an MCP tool to build its procedural form and execute it.</div></div>`;
      return;
    }
    const schema = selectedTool.inputSchema || { type: "object", properties: {}, required: [] };
    const props = schema.properties || {};
    const required = new Set(schema.required || []);
    const entries = Object.entries(props);

    pane.innerHTML = `
      <div class="panel">
        <div class="panel-head">
          <div>
            <h4 class="mono">${esc(selectedTool.name)}</h4>
          </div>
          <span class="chip mcp">tools/call</span>
        </div>
        <div class="panel-body">
          ${selectedTool.description ? `<p class="small secondary" style="margin:0 0 12px">${esc(selectedTool.description)}</p>` : ""}
          <form id="mcpToolForm" class="form-grid">
            ${
              entries.length
                ? entries
                    .map(([argName, spec]) => {
                      const isReq = required.has(argName);
                      const t = Array.isArray(spec.type) ? spec.type[0] : spec.type || "string";
                      const desc = spec.description ? `<span class="field-hint">${esc(spec.description)}</span>` : "";
                      const def = spec.default !== undefined ? spec.default : "";
                      if (spec.enum && Array.isArray(spec.enum)) {
                        return `<div class="form-field">
                          <label>${esc(argName)}${isReq ? '<span class="req-mark">*</span>' : ""} <span class="mono muted small">enum</span></label>
                          <select data-arg="${esc(argName)}" data-type="string" ${isReq ? "required" : ""}>
                            ${isReq ? "" : '<option value="">(optional)</option>'}
                            ${spec.enum.map((v) => `<option value="${esc(v)}" ${String(def) === String(v) ? "selected" : ""}>${esc(v)}</option>`).join("")}
                          </select>${desc}
                        </div>`;
                      }
                      if (t === "boolean") {
                        return `<div class="form-field">
                          <label><input type="checkbox" data-arg="${esc(argName)}" data-type="boolean" ${def ? "checked" : ""}> ${esc(argName)} <span class="mono muted small">boolean</span></label>${desc}
                        </div>`;
                      }
                      if (t === "integer" || t === "number") {
                        return `<div class="form-field">
                          <label>${esc(argName)}${isReq ? '<span class="req-mark">*</span>' : ""} <span class="mono muted small">${esc(t)}</span></label>
                          <input type="number" step="${t === "integer" ? "1" : "any"}" data-arg="${esc(argName)}" data-type="${esc(t)}" value="${esc(def)}" ${isReq ? "required" : ""}>${desc}
                        </div>`;
                      }
                      if (t === "array" || t === "object") {
                        return `<div class="form-field">
                          <label>${esc(argName)}${isReq ? '<span class="req-mark">*</span>' : ""} <span class="mono muted small">JSON ${esc(t)}</span></label>
                          <textarea rows="3" data-arg="${esc(argName)}" data-type="json" placeholder="${t === "array" ? '["item"]' : '{"key": "value"}'}">${def ? esc(JSON.stringify(def, null, 2)) : ""}</textarea>${desc}
                        </div>`;
                      }
                      return `<div class="form-field">
                        <label>${esc(argName)}${isReq ? '<span class="req-mark">*</span>' : ""} <span class="mono muted small">${esc(t)}</span></label>
                        <input type="text" data-arg="${esc(argName)}" data-type="string" value="${esc(def)}" ${isReq ? "required" : ""}>${desc}
                      </div>`;
                    })
                    .join("")
                : `<div class="small muted">This tool takes no arguments.</div>`
            }
            <div class="btn-row" style="padding-top:4px">
              <button type="submit" class="btn primary" id="mcpRunBtn">${icons.play}<span>Run tool</span></button>
            </div>
          </form>
          <div id="mcpToolOutput" style="margin-top:12px"></div>
        </div>
      </div>
    `;

    pane.querySelector("#mcpToolForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const outEl = pane.querySelector("#mcpToolOutput");
      const runBtn = pane.querySelector("#mcpRunBtn");
      runBtn.disabled = true;
      outEl.innerHTML = `<div class="small muted">Executing MCP tool…</div>`;
      try {
        const args = {};
        pane.querySelectorAll("[data-arg]").forEach((el) => {
          const k = el.dataset.arg;
          const t = el.dataset.type;
          if (t === "boolean") {
            if (el.checked || required.has(k)) args[k] = el.checked;
          } else if (t === "integer") {
            if (el.value !== "") args[k] = parseInt(el.value, 10);
          } else if (t === "number") {
            if (el.value !== "") args[k] = Number(el.value);
          } else if (t === "json") {
            if (el.value.trim()) args[k] = JSON.parse(el.value);
          } else {
            if (el.value !== "") args[k] = el.value;
          }
        });
        const headers = { "content-type": "application/json", accept: "application/json" };
        if (delegatedUser) headers["x-emulator-user"] = delegatedUser;
        const resp = await api(`/${encodeURIComponent(prov.name)}/_emulator/mcp`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            jsonrpc: "2.0",
            id: Date.now(),
            method: "tools/call",
            params: { name: selectedTool.name, arguments: args },
          }),
        });
        if (resp.error) {
          outEl.innerHTML = `<div class="chip err" style="margin-bottom:8px">JSON-RPC Error ${esc(resp.error.code)}: ${esc(resp.error.message)}</div>`;
        } else {
          const isErr = resp.result && resp.result.isError;
          const textBlocks = (resp.result && resp.result.content) || [];
          const combined = textBlocks.map((c) => c.text || JSON.stringify(c)).join("\n\n");
          outEl.innerHTML = `
            <div class="btn-row" style="margin-bottom:8px">
              <span class="status-pill ${isErr ? "err" : "ok"}">${isErr ? "Tool error" : "Success"}</span>
              <button type="button" class="btn sm ghost" id="mcpCopyOut" style="margin-left:auto">${icons.copy}</button>
            </div>
            <pre class="code-block" style="max-height:360px">${esc(combined || JSON.stringify(resp, null, 2))}</pre>
          `;
          outEl.querySelector("#mcpCopyOut").onclick = () => copyText(combined, "Copied tool result");
        }
        onTrafficChanged && onTrafficChanged();
      } catch (err) {
        outEl.innerHTML = `<div class="chip err">${esc(err.message)}</div>`;
      } finally {
        runBtn.disabled = false;
      }
    });
  }

  container.querySelector("#mcpToolSearch").addEventListener("input", (e) => {
    searchQ = e.target.value;
    renderToolList();
  });

  container.querySelectorAll(".read-mcp-res").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const box = container.querySelector("#mcpResOutput");
      box.classList.remove("hidden");
      box.innerHTML = `<div class="small muted">Reading ${esc(btn.dataset.uri)}…</div>`;
      try {
        const resp = await apiJson(`/${encodeURIComponent(prov.name)}/_emulator/mcp`, "POST", {
          jsonrpc: "2.0",
          id: Date.now(),
          method: "resources/read",
          params: { uri: btn.dataset.uri },
        });
        const txt = resp.result?.contents?.[0]?.text || JSON.stringify(resp, null, 2);
        box.innerHTML = `<pre class="code-block">${esc(txt)}</pre>`;
      } catch (err) {
        box.innerHTML = `<div class="chip err">${esc(err.message)}</div>`;
      }
    });
  });

  renderToolList();
  renderRunner();
}

/* --- 3. Control-Plane Actions Runner ------------------------------------------------- */
export function renderActionsTab(container, blueprint, onMutated) {
  const prov = blueprint.provider;
  const actions = blueprint.implementation.actions || [];
  if (!actions.length) {
    container.innerHTML = `<div class="panel"><div class="empty-hint">No custom simulation actions are registered for <code>${esc(prov.name)}</code>.</div></div>`;
    return;
  }

  let selected = actions[0];

  container.innerHTML = `
    <div class="impl-split">
      <div class="panel">
        <div class="panel-head"><h4>Registered Simulation Actions (${actions.length})</h4></div>
        <div class="panel-body tight" id="actionList"></div>
      </div>
      <div class="sticky-pane" id="actionRunner"></div>
    </div>
  `;

  function renderList() {
    const listEl = container.querySelector("#actionList");
    listEl.innerHTML = actions
      .map(
        (a) => `
      <div class="route-row" style="cursor:pointer;${selected.name === a.name ? "background:var(--accent-soft)" : ""}" data-act="${esc(a.name)}">
        <div class="route-info">
          <div class="route-path">${esc(a.name)}</div>
          ${a.summary ? `<div class="route-summary">${esc(a.summary)}</div>` : ""}
        </div>
        ${
          a.source_file
            ? `<button type="button" class="btn sm ghost act-src" data-file="${esc(a.source_file)}" data-line="${a.source_line || 1}" title="View implementation">${icons.code}</button>`
            : ""
        }
      </div>`
      )
      .join("");
    listEl.querySelectorAll(".route-row[data-act]").forEach((row) => {
      row.addEventListener("click", () => {
        selected = actions.find((a) => a.name === row.dataset.act) || actions[0];
        renderList();
        renderRunner();
      });
    });
    listEl.querySelectorAll(".act-src").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openSourceViewer(btn.dataset.file, Number(btn.dataset.line || 1));
      });
    });
  }

  function renderRunner() {
    const pane = container.querySelector("#actionRunner");
    pane.innerHTML = `
      <div class="panel">
        <div class="panel-head">
          <h4 class="mono">POST /_emulator/actions/${esc(selected.name)}</h4>
          ${
            selected.source_file
              ? `<button type="button" class="btn sm ghost" id="runnerActSrc">${icons.code}<span>Source</span></button>`
              : ""
          }
        </div>
        <div class="panel-body">
          ${selected.doc ? `<pre class="code-block" style="margin-bottom:12px;max-height:180px;white-space:pre-wrap">${esc(selected.doc)}</pre>` : ""}
          <form id="actForm" class="form-grid">
            <div class="form-field">
              <label>Payload (JSON object)</label>
              <textarea rows="6" id="actPayload">{}</textarea>
            </div>
            <div class="btn-row">
              <button type="submit" class="btn primary" id="actRunBtn">${icons.bolt}<span>Invoke action</span></button>
            </div>
          </form>
          <div id="actOutput" style="margin-top:12px"></div>
        </div>
      </div>
    `;
    const srcBtn = pane.querySelector("#runnerActSrc");
    if (srcBtn) {
      srcBtn.onclick = () => openSourceViewer(selected.source_file, selected.source_line || 1);
    }
    pane.querySelector("#actForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const outEl = pane.querySelector("#actOutput");
      const btn = pane.querySelector("#actRunBtn");
      btn.disabled = true;
      try {
        const body = JSON.parse(pane.querySelector("#actPayload").value || "{}");
        const res = await apiJson(`/${encodeURIComponent(prov.name)}/_emulator/actions/${encodeURIComponent(selected.name)}`, "POST", body);
        outEl.innerHTML = `<div class="status-pill ok" style="margin-bottom:8px">Completed</div><pre class="code-block">${esc(JSON.stringify(res, null, 2))}</pre>`;
        toast(`Action "${selected.name}" executed`, "ok");
        onMutated && onMutated();
      } catch (err) {
        outEl.innerHTML = `<div class="chip err">${esc(err.message)}</div>`;
      } finally {
        btn.disabled = false;
      }
    });
  }

  renderList();
  renderRunner();
}

/* --- 4. Blueprint, Implementation Modules & Docs ------------------------------------- */
export function renderBlueprintDocsTab(container, blueprint) {
  const prov = blueprint.provider;
  const impl = blueprint.implementation;
  const docs = impl.docs || {};
  const modules = impl.modules || [];
  const totalLines = modules.reduce((acc, m) => acc + (m.lines || 0), 0);

  container.innerHTML = `
    <div class="impl-split">
      <div>
        ${
          docs.known_gaps
            ? `<div class="panel" style="border-color:var(--warn)">
                <div class="panel-head"><h4>Known Gaps &amp; Scope Notes</h4></div>
                <div class="panel-body">${renderMarkdown(docs.known_gaps)}</div>
              </div>`
            : ""
        }
        <div class="panel">
          <div class="panel-head">
            <h4>Reference Documentation</h4>
            <span class="small muted">${(docs.files || []).join(", ") || "not on disk"}</span>
          </div>
          <div class="panel-body">${renderMarkdown(docs.markdown)}</div>
        </div>
      </div>

      <div class="sticky-pane">
        <div class="panel">
          <div class="panel-head"><h4>Wire Endpoints &amp; Test Credentials</h4></div>
          <div class="panel-body">
            <table class="kv-table" style="margin-bottom:10px">
              <tr><td class="kv-key">Vendor hosts</td><td class="kv-val">${prov.hosts.map((h) => `<span class="chip mono" style="margin:1px">${esc(h)}</span>`).join(" ")}</td></tr>
              <tr><td class="kv-key">Prefix base</td><td class="kv-val mono small">${esc(prov.prefix_url)}</td></tr>
              <tr><td class="kv-key">Dedicated port</td><td class="kv-val mono">${prov.default_port || "—"}</td></tr>
              <tr><td class="kv-key">Remote MCP host</td><td class="kv-val mono small">${esc(prov.mcp_host)}</td></tr>
              <tr><td class="kv-key">Profiles</td><td class="kv-val">${prov.profiles.length ? prov.profiles.map((p) => `<span class="chip">@${esc(p)}</span>`).join(" ") : '<span class="muted">none</span>'}</td></tr>
              ${
                prov.usage
                  ? `<tr><td class="kv-key">Usage plan</td><td class="kv-val"><span class="chip warn">${esc(prov.usage.default)}</span></td></tr>`
                  : ""
              }
            </table>
            <div class="small muted" style="margin-bottom:4px;font-weight:600">Test credentials</div>
            <pre class="code-block" style="max-height:240px">${esc(JSON.stringify(prov.credentials || {}, null, 2))}</pre>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head">
            <h4>Implementation Modules (${modules.length})</h4>
            <span class="mono small muted">${formatNumber(totalLines)} LOC</span>
          </div>
          <div class="panel-body tight">
            ${
              modules.length
                ? `<table class="data-table">
                    <thead><tr><th>Module</th><th class="num">Lines</th></tr></thead>
                    <tbody>
                      ${modules
                        .map(
                          (m) => `
                        <tr class="clickable mod-open" data-file="${esc(m.file)}">
                          <td>
                            <div class="mono small">${esc(m.name)}</div>
                            ${m.doc ? `<div class="small muted truncate">${esc(m.doc)}</div>` : ""}
                          </td>
                          <td class="mono num muted">${formatNumber(m.lines)}</td>
                        </tr>`
                        )
                        .join("")}
                    </tbody>
                  </table>`
                : `<div class="empty-hint">No module files discovered (custom runtime provider).</div>`
            }
          </div>
        </div>
      </div>
    </div>
  `;

  container.querySelectorAll(".mod-open").forEach((tr) => {
    tr.addEventListener("click", () => openSourceViewer(tr.dataset.file, 1));
  });
}
