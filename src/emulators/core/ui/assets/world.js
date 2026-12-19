/* Overview Command Center, Shared World Explorer, and Cross-Provider Entity Tracer. */

import { api, apiJson, esc, formatNumber, statusTone, summarizeScalar, toast } from "./api.js";
import { icons } from "./icons.js";

/* --- 1. Hub Overview Command Center -------------------------------------------------- */
export function renderOverviewPage(container, overview, callbacks) {
  const t = overview.totals;
  const byCat = new Map();
  for (const cat of overview.categories) byCat.set(cat, []);
  for (const p of overview.providers) {
    if (!byCat.has(p.category)) byCat.set(p.category, []);
    byCat.get(p.category).push(p);
  }

  let localFilter = "";
  let onlyMcpOfficial = false;

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">${esc(overview.world.org.name)} — Emulator Hub</h1>
        <p class="page-desc">
          Procedural workbench over every loaded API emulator, in-memory store, native MCP server, and the shared synthetic organization (<code>${esc(overview.world.org.domain)}</code>).
        </p>
        <div class="header-meta">
          <span class="chip mono">seed: ${esc(overview.seed)}</span>
          <span class="chip">mode: ${esc(overview.seed_mode)}</span>
          <span class="chip">plugin: ${esc(overview.data_plugin)}</span>
          <span class="chip mono">anchor: ${esc(overview.anchor.slice(0, 10))}</span>
          <span class="chip">webhooks: ${esc(overview.webhook_mode)}</span>
        </div>
      </div>
      <div class="header-actions">
        <button type="button" class="btn" id="ovOpenWorld">${icons.globe}<span>Inspect World</span></button>
        <button type="button" class="btn primary" id="ovOpenSearch">${icons.search}<span>Trace Entity</span></button>
      </div>
    </div>

    <div class="stat-strip">
      <div class="stat-cell">
        <div class="stat-label">Loaded Providers</div>
        <div class="stat-value">${formatNumber(t.providers)}${t.discovered_providers && t.providers < t.discovered_providers ? ` <span class="small muted" style="font-weight:500">/ ${formatNumber(t.discovered_providers)}</span>` : ""}</div>
        <div class="stat-sub">${Object.keys(overview.profiles).length} domain profiles</div>
      </div>
      <div class="stat-cell">
        <div class="stat-label">Seeded Records</div>
        <div class="stat-value">${formatNumber(t.records)}</div>
        <div class="stat-sub">${overview.world.active_employees_count} active employees in World</div>
      </div>
      <div class="stat-cell">
        <div class="stat-label">Native MCP Tools</div>
        <div class="stat-value">${formatNumber(t.mcp_tools)}</div>
        <div class="stat-sub">${t.mcp_official} official-parity / ${t.mcp_servers} servers</div>
      </div>
      <div class="stat-cell">
        <div class="stat-label">Live Traffic</div>
        <div class="stat-value">${formatNumber(t.requests)}</div>
        <div class="stat-sub">${t.faults} active fault rule${t.faults === 1 ? "" : "s"}</div>
      </div>
    </div>

    <div class="view-toolbar">
      <div class="input-with-icon" style="flex:1;min-width:200px;max-width:360px">
        <span class="input-icon">${icons.search}</span>
        <input type="search" id="ovProviderSearch" placeholder="Filter systems by name, host, collection, or domain…">
      </div>
      <label class="small" style="display:inline-flex;align-items:center;gap:6px;cursor:pointer">
        <input type="checkbox" id="ovOfficialOnly"> Official MCP parity only
      </label>
      <div class="btn-row" style="margin-left:auto">
        <select id="ovDataPackSelect" aria-label="Optional data pack">
          <option value="">Overlay optional data pack…</option>
          ${Object.entries(overview.data_packs)
            .map(([k, desc]) => `<option value="${esc(k)}" title="${esc(desc)}">${esc(k)}</option>`)
            .join("")}
        </select>
        <button type="button" class="btn sm" id="ovApplyPackBtn">Apply pack</button>
      </div>
    </div>

    <div id="ovCatalog"></div>
    <div id="ovEcosystem"></div>
  `;

  container.querySelector("#ovOpenWorld").onclick = () => callbacks.onNavigate("#world");
  container.querySelector("#ovOpenSearch").onclick = () => callbacks.onOpenPalette("");
  container.querySelector("#ovApplyPackBtn").onclick = async () => {
    const pack = container.querySelector("#ovDataPackSelect").value;
    if (!pack) return toast("Choose a data pack first", "err");
    try {
      const res = await apiJson(`/_emulator/ui/api/data-packs/${encodeURIComponent(pack)}/apply`, "POST", {});
      toast(`Applied data pack "${pack}" (${Object.keys(res.providers || {}).length} provider updated)`, "ok");
      callbacks.onRefreshOverview();
    } catch (err) {
      toast(`Failed to apply pack: ${err.message}`, "err");
    }
  };

  function renderCatalog() {
    const q = localFilter.trim().toLowerCase();
    const sections = [];
    for (const [cat, list] of byCat.entries()) {
      const matched = list.filter((p) => {
        if (onlyMcpOfficial && !p.mcp.matches_official) return false;
        if (!q) return true;
        return (
          p.name.toLowerCase().includes(q) ||
          p.title.toLowerCase().includes(q) ||
          (p.description || "").toLowerCase().includes(q) ||
          p.hosts.some((h) => h.toLowerCase().includes(q)) ||
          p.top_collections.some((c) => c.name.toLowerCase().includes(q)) ||
          cat.toLowerCase().includes(q)
        );
      });
      if (!matched.length) continue;
      sections.push(`
        <section class="domain-section">
          <h2 class="domain-heading">
            <span>${esc(cat)}</span>
            <span class="count-pill">${matched.length}</span>
          </h2>
          <div class="provider-grid">
            ${matched
              .map(
                (p) => `
              <a class="provider-tile" href="#p/${encodeURIComponent(p.name)}/data">
                <div class="provider-tile-top">
                  <span class="provider-tile-name">${esc(p.name)}</span>
                  <span class="mono small muted">${p.default_port ? `:${p.default_port}` : ""}</span>
                </div>
                <div class="small" style="font-weight:500">${esc(p.title)}</div>
                <div class="provider-tile-desc">${esc(p.description || p.hosts.join(", "))}</div>
                <div class="provider-tile-meta">
                  <span class="chip num">${formatNumber(p.total_records)} records · ${p.collection_count} colls</span>
                  ${
                    p.mcp.available
                      ? `<span class="chip ${p.mcp.matches_official ? "mcp" : ""}">MCP ${p.mcp.tool_count}</span>`
                      : ""
                  }
                  ${p.request_count ? `<span class="chip ok num">${p.request_count} req</span>` : ""}
                  ${p.fault_count ? `<span class="chip err num">${p.fault_count} fault</span>` : ""}
                </div>
              </a>`
              )
              .join("")}
          </div>
        </section>
      `);
    }
    container.querySelector("#ovCatalog").innerHTML =
      sections.join("") || `<div class="panel"><div class="empty-hint">No providers match "${esc(localFilter)}".</div></div>`;
  }

  container.querySelector("#ovProviderSearch").addEventListener("input", (e) => {
    localFilter = e.target.value;
    function renderEcosystem() {
    const eco = overview.ecosystem;
    const host = container.querySelector("#ovEcosystem");
    if (!eco || !host) return;
    const pkgs = eco.repo_packages || {};
    const allPlugins = [
      ...(pkgs.data_plugins || []).map((x) => ({ ...x, kind: "Data plugin" })),
      ...(pkgs.topology_plugins || []).map((x) => ({ ...x, kind: "Topology plugin" })),
      ...(pkgs.integration_plugins || []).map((x) => ({ ...x, kind: "Integration plugin" })),
      ...(pkgs.legacy_plugins || []).map((x) => ({ ...x, kind: "Legacy exchange" })),
    ];
    const unloaded = t.unloaded_providers || [];
    const parts = [];
    if (unloaded.length) {
      parts.push(`
        <div class="panel" style="border-color:var(--warn)">
          <div class="panel-head">
            <h4>Subset mode active (${unloaded.length} additional providers available)</h4>
            <span class="small muted">Start without <code>--providers</code> or <code>--profile</code> to load all ${formatNumber(t.discovered_providers)} systems</span>
          </div>
          <div class="panel-body">
            <div class="btn-row">${unloaded.map((n) => `<span class="chip mono">${esc(n)}</span>`).join("")}</div>
          </div>
        </div>
      `);
    }
    if (allPlugins.length || (eco.mcp_sidecars && eco.mcp_sidecars.length)) {
      parts.push(`
        <div class="panel">
          <div class="panel-head">
            <h4>Optional Companion Plugins &amp; Sidecars</h4>
            <span class="small muted">Active data plugin: <code>${esc(overview.data_plugin)}</code> · Installed plugins: ${eco.installed_data_plugins.length} data, ${eco.installed_topologies.length} topologies</span>
          </div>
          <div class="panel-body tight">
            <table class="data-table">
              <thead><tr><th>Package</th><th>Type</th><th>Entries / CLI</th><th>Description</th><th>Status</th></tr></thead>
              <tbody>
                ${allPlugins
                  .map(
                    (p) => `
                  <tr>
                    <td><div class="mono small">${esc(p.package)}</div><div class="small muted mono">${esc(p.path)}</div></td>
                    <td><span class="chip">${esc(p.kind)}</span></td>
                    <td class="mono small">${esc([...(p.entries || []), ...(p.scripts || [])].join(", ") || "—")}</td>
                    <td class="secondary">${esc(p.description)}</td>
                    <td><span class="status-pill ${p.installed ? "ok" : "info"}">${p.installed ? "installed" : "optional wheel"}</span></td>
                  </tr>`
                  )
                  .join("")}
                ${(eco.mcp_sidecars || [])
                  .map(
                    (s) => `
                  <tr>
                    <td class="mono small">${esc(s.package || s.provider)}</td>
                    <td><span class="chip mcp">Node MCP sidecar</span></td>
                    <td class="mono small">${esc(s.provider)} ${esc(s.version)}</td>
                    <td class="secondary">Pinned upstream Node MCP container in <code>docker/mcp/${esc(s.provider)}</code></td>
                    <td><span class="status-pill info">docker sidecar</span></td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      `);
    }
    host.innerHTML = parts.join("");
  }

  renderCatalog();
  renderEcosystem();
  });
  container.querySelector("#ovOfficialOnly").addEventListener("change", (e) => {
    onlyMcpOfficial = e.target.checked;
    function renderEcosystem() {
    const eco = overview.ecosystem;
    const host = container.querySelector("#ovEcosystem");
    if (!eco || !host) return;
    const pkgs = eco.repo_packages || {};
    const allPlugins = [
      ...(pkgs.data_plugins || []).map((x) => ({ ...x, kind: "Data plugin" })),
      ...(pkgs.topology_plugins || []).map((x) => ({ ...x, kind: "Topology plugin" })),
      ...(pkgs.integration_plugins || []).map((x) => ({ ...x, kind: "Integration plugin" })),
      ...(pkgs.legacy_plugins || []).map((x) => ({ ...x, kind: "Legacy exchange" })),
    ];
    const unloaded = t.unloaded_providers || [];
    const parts = [];
    if (unloaded.length) {
      parts.push(`
        <div class="panel" style="border-color:var(--warn)">
          <div class="panel-head">
            <h4>Subset mode active (${unloaded.length} additional providers available)</h4>
            <span class="small muted">Start without <code>--providers</code> or <code>--profile</code> to load all ${formatNumber(t.discovered_providers)} systems</span>
          </div>
          <div class="panel-body">
            <div class="btn-row">${unloaded.map((n) => `<span class="chip mono">${esc(n)}</span>`).join("")}</div>
          </div>
        </div>
      `);
    }
    if (allPlugins.length || (eco.mcp_sidecars && eco.mcp_sidecars.length)) {
      parts.push(`
        <div class="panel">
          <div class="panel-head">
            <h4>Optional Companion Plugins &amp; Sidecars</h4>
            <span class="small muted">Active data plugin: <code>${esc(overview.data_plugin)}</code> · Installed plugins: ${eco.installed_data_plugins.length} data, ${eco.installed_topologies.length} topologies</span>
          </div>
          <div class="panel-body tight">
            <table class="data-table">
              <thead><tr><th>Package</th><th>Type</th><th>Entries / CLI</th><th>Description</th><th>Status</th></tr></thead>
              <tbody>
                ${allPlugins
                  .map(
                    (p) => `
                  <tr>
                    <td><div class="mono small">${esc(p.package)}</div><div class="small muted mono">${esc(p.path)}</div></td>
                    <td><span class="chip">${esc(p.kind)}</span></td>
                    <td class="mono small">${esc([...(p.entries || []), ...(p.scripts || [])].join(", ") || "—")}</td>
                    <td class="secondary">${esc(p.description)}</td>
                    <td><span class="status-pill ${p.installed ? "ok" : "info"}">${p.installed ? "installed" : "optional wheel"}</span></td>
                  </tr>`
                  )
                  .join("")}
                ${(eco.mcp_sidecars || [])
                  .map(
                    (s) => `
                  <tr>
                    <td class="mono small">${esc(s.package || s.provider)}</td>
                    <td><span class="chip mcp">Node MCP sidecar</span></td>
                    <td class="mono small">${esc(s.provider)} ${esc(s.version)}</td>
                    <td class="secondary">Pinned upstream Node MCP container in <code>docker/mcp/${esc(s.provider)}</code></td>
                    <td><span class="status-pill info">docker sidecar</span></td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      `);
    }
    host.innerHTML = parts.join("");
  }

  renderCatalog();
  renderEcosystem();
  });

  function renderEcosystem() {
    const eco = overview.ecosystem;
    const host = container.querySelector("#ovEcosystem");
    if (!eco || !host) return;
    const pkgs = eco.repo_packages || {};
    const allPlugins = [
      ...(pkgs.data_plugins || []).map((x) => ({ ...x, kind: "Data plugin" })),
      ...(pkgs.topology_plugins || []).map((x) => ({ ...x, kind: "Topology plugin" })),
      ...(pkgs.integration_plugins || []).map((x) => ({ ...x, kind: "Integration plugin" })),
      ...(pkgs.legacy_plugins || []).map((x) => ({ ...x, kind: "Legacy exchange" })),
    ];
    const unloaded = t.unloaded_providers || [];
    const parts = [];
    if (unloaded.length) {
      parts.push(`
        <div class="panel" style="border-color:var(--warn)">
          <div class="panel-head">
            <h4>Subset mode active (${unloaded.length} additional providers available)</h4>
            <span class="small muted">Start without <code>--providers</code> or <code>--profile</code> to load all ${formatNumber(t.discovered_providers)} systems</span>
          </div>
          <div class="panel-body">
            <div class="btn-row">${unloaded.map((n) => `<span class="chip mono">${esc(n)}</span>`).join("")}</div>
          </div>
        </div>
      `);
    }
    if (allPlugins.length || (eco.mcp_sidecars && eco.mcp_sidecars.length)) {
      parts.push(`
        <div class="panel">
          <div class="panel-head">
            <h4>Optional Companion Plugins &amp; Sidecars</h4>
            <span class="small muted">Active data plugin: <code>${esc(overview.data_plugin)}</code> · Installed plugins: ${eco.installed_data_plugins.length} data, ${eco.installed_topologies.length} topologies</span>
          </div>
          <div class="panel-body tight">
            <table class="data-table">
              <thead><tr><th>Package</th><th>Type</th><th>Entries / CLI</th><th>Description</th><th>Status</th></tr></thead>
              <tbody>
                ${allPlugins
                  .map(
                    (p) => `
                  <tr>
                    <td><div class="mono small">${esc(p.package)}</div><div class="small muted mono">${esc(p.path)}</div></td>
                    <td><span class="chip">${esc(p.kind)}</span></td>
                    <td class="mono small">${esc([...(p.entries || []), ...(p.scripts || [])].join(", ") || "—")}</td>
                    <td class="secondary">${esc(p.description)}</td>
                    <td><span class="status-pill ${p.installed ? "ok" : "info"}">${p.installed ? "installed" : "optional wheel"}</span></td>
                  </tr>`
                  )
                  .join("")}
                ${(eco.mcp_sidecars || [])
                  .map(
                    (s) => `
                  <tr>
                    <td class="mono small">${esc(s.package || s.provider)}</td>
                    <td><span class="chip mcp">Node MCP sidecar</span></td>
                    <td class="mono small">${esc(s.provider)} ${esc(s.version)}</td>
                    <td class="secondary">Pinned upstream Node MCP container in <code>docker/mcp/${esc(s.provider)}</code></td>
                    <td><span class="status-pill info">docker sidecar</span></td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      `);
    }
    host.innerHTML = parts.join("");
  }

  renderCatalog();
  renderEcosystem();
}

/* --- 2. Shared Synthetic World Explorer ---------------------------------------------- */
export async function renderWorldPage(container, activeSection, callbacks) {
  container.innerHTML = `<div class="skeleton-block"></div><div class="skeleton-block short"></div>`;
  const summary = await api("/_emulator/ui/api/world");
  const org = summary.org;
  const sections = Object.entries(summary.sections || {});
  let currentSec = activeSection && summary.sections[activeSection] ? activeSection : "people";
  let q = "";
  let offset = 0;

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">${esc(org.name)} — Shared Synthetic World</h1>
        <p class="page-desc">
          Single deterministic source of truth projected into every emulator. Click <strong>Trace across providers</strong> on any entity to see how it appears across Microsoft, Google, Slack, GitHub, Salesforce, Stripe, QuickBooks, LIS, WMS, and S3.
        </p>
        <div class="header-meta">
          <span class="chip mono">${esc(org.domain)}</span>
          <span class="chip">${esc(org.industry)}</span>
          <span class="chip">${summary.offices.length} offices</span>
          <span class="chip">${summary.departments.length} departments</span>
          <span class="chip">${summary.active_employees_count} active employees</span>
          <span class="chip">${summary.external_people_count} external contacts</span>
        </div>
      </div>
    </div>

    <div class="data-split">
      <div class="coll-rail">
        <div class="coll-rail-head"><span>World Entities (${sections.length})</span></div>
        <div class="coll-list" id="worldSecList">
          <button type="button" class="coll-btn ${currentSec === "__org__" ? "active" : ""}" data-sec="__org__">
            <span class="coll-btn-left">${icons.globe}<span class="coll-btn-name">Organization &amp; IDs</span></span>
          </button>
          <div class="coll-divider"></div>
          ${sections
            .map(
              ([sec, count]) => `
            <button type="button" class="coll-btn ${currentSec === sec ? "active" : ""}" data-sec="${esc(sec)}">
              <span class="coll-btn-left"><span class="coll-btn-name">${esc(sec)}</span></span>
              <span class="count-pill">${formatNumber(count)}</span>
            </button>`
            )
            .join("")}
        </div>
      </div>
      <div class="coll-main" id="worldMainPane"></div>
    </div>
  `;

  async function loadSection() {
    container.querySelectorAll("#worldSecList .coll-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.sec === currentSec);
    });
    const pane = container.querySelector("#worldMainPane");
    if (currentSec === "__org__") {
      pane.innerHTML = `
        <div class="panel">
          <div class="panel-head"><h4>Organization &amp; Stable Vendor Tenant Identifiers</h4></div>
          <div class="panel-body tight">
            <table class="kv-table">
              ${Object.entries(org)
                .map(
                  ([k, v]) =>
                    `<tr><td class="kv-key">${esc(k)}</td><td class="kv-val mono small">${esc(typeof v === "object" ? JSON.stringify(v) : String(v))}</td></tr>`
                )
                .join("")}
            </table>
          </div>
        </div>
      `;
      return;
    }

    pane.innerHTML = `<div class="skeleton-block"></div>`;
    const params = new URLSearchParams({ section: currentSec, offset: String(offset), limit: "60" });
    if (q) params.set("q", q);
    const data = await api(`/_emulator/ui/api/world?${params}`);
    const items = data.items || [];
    const sampleKeys = items[0]
      ? Object.keys(items[0]).filter((k) => {
          const v = items[0][k];
          return v === null || typeof v !== "object";
        }).slice(0, 6)
      : [];

    pane.innerHTML = `
      <div class="view-toolbar">
        <strong>${esc(data.label)}</strong>
        <span class="count-pill">${formatNumber(data.filtered)}</span>
        <div class="input-with-icon" style="flex:1;max-width:300px">
          <span class="input-icon">${icons.search}</span>
          <input type="search" id="worldSearchInput" value="${esc(q)}" placeholder="Filter ${esc(currentSec)}…">
        </div>
      </div>
      <div class="table-wrap">
        ${
          items.length
            ? `<table class="data-table">
                <thead>
                  <tr>
                    ${sampleKeys.map((k) => `<th>${esc(k)}</th>`).join("")}
                    <th style="width:140px">Cross-System</th>
                  </tr>
                </thead>
                <tbody>
                  ${items
                    .map((item, idx) => {
                      const traceToken = item.email || item.name || item.title || item.sku || item.accession_number || item.number || item.id || "";
                      return `<tr class="clickable world-row" data-idx="${idx}">
                        ${sampleKeys
                          .map((k) => {
                            const v = item[k];
                            if (typeof v === "boolean") return `<td><span class="status-pill ${v ? "ok" : "err"}">${v}</span></td>`;
                            if (k === "status" || k === "stage" || k === "priority") return `<td><span class="status-pill ${statusTone(v)}">${esc(summarizeScalar(v))}</span></td>`;
                            return `<td class="${k === "id" || k === "email" ? "mono small" : ""}">${esc(summarizeScalar(v).slice(0, 72))}</td>`;
                          })
                          .join("")}
                        <td>
                          ${
                            traceToken
                              ? `<button type="button" class="btn sm trace-btn" data-q="${esc(traceToken)}">${icons.search}<span>Trace</span></button>`
                              : ""
                          }
                        </td>
                      </tr>`;
                    })
                    .join("")}
                </tbody>
              </table>`
            : `<div class="empty-hint">No items match "${esc(q)}".</div>`
        }
        <div class="pagination-bar">
          <span>Showing ${data.filtered ? offset + 1 : 0}–${Math.min(offset + items.length, data.filtered)} of ${formatNumber(data.filtered)}</span>
          <div class="btn-row">
            <button type="button" class="btn sm" id="wPrev" ${offset > 0 ? "" : "disabled"}>Previous</button>
            <button type="button" class="btn sm" id="wNext" ${offset + data.limit < data.filtered ? "" : "disabled"}>Next</button>
          </div>
        </div>
      </div>
    `;

    let timer = null;
    pane.querySelector("#worldSearchInput").addEventListener("input", (e) => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        q = e.target.value;
        offset = 0;
        loadSection();
      }, 220);
    });
    pane.querySelectorAll(".trace-btn").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        callbacks.onOpenPalette(btn.dataset.q);
      });
    });
    pane.querySelectorAll(".world-row").forEach((tr) => {
      tr.addEventListener("click", () => {
        const item = items[Number(tr.dataset.idx)];
        const label = item.display_name || item.name || item.title || item.subject || item.id || currentSec;
        callbacks.onOpenJson(label, `World · ${currentSec}`, item, [
          {
            label: "Trace across providers",
            primary: true,
            onClick: () => callbacks.onOpenPalette(item.email || item.name || item.title || item.id || ""),
          },
        ]);
      });
    });
    pane.querySelector("#wPrev").onclick = () => {
      offset = Math.max(0, offset - data.limit);
      loadSection();
    };
    pane.querySelector("#wNext").onclick = () => {
      offset += data.limit;
      loadSection();
    };
  }

  container.querySelectorAll("#worldSecList .coll-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      currentSec = btn.dataset.sec;
      q = "";
      offset = 0;
      loadSection();
    });
  });

  await loadSection();
}
