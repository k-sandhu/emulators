/* Main Emulators Workbench coordinator:
 * Hash routing, categorized sidebar, command palette / cross-provider tracer,
 * shared clock popover, theme switching, and per-provider procedural workspace shell.
 */

import { api, apiJson, esc, formatNumber, toast } from "./api.js";
import { renderControlPlaneTab, renderTrafficView } from "./control.js";
import { icons } from "./icons.js";
import { renderActionsTab, renderBlueprintDocsTab, renderMcpTab, renderRoutesTab } from "./implementation.js";
import { closeDrawer, openCreateRecordDrawer, openJsonDrawer, openRecordInspector } from "./inspector.js";
import { renderProceduralDataTab } from "./procedural.js";
import { renderOverviewPage, renderWorldPage } from "./world.js";

const appState = {
  overview: null,
  worldPeople: [],
  blueprints: new Map(), // provider -> blueprint
  dataStates: new Map(), // provider -> {collection, viewMode, q, filters, sort, dir, offset, showSchema, groupBy}
  playgroundDrafts: new Map(), // provider -> draft
  collapsedCats: new Set(),
  sidebarQuery: "",
  sidebarProfile: "",
  route: { kind: "overview", provider: null, tab: "data", sub: null },
};

function getDataState(provider) {
  if (!appState.dataStates.has(provider)) {
    appState.dataStates.set(provider, {
      collection: null,
      viewMode: null,
      q: "",
      filters: {},
      sort: null,
      dir: "asc",
      offset: 0,
      showSchema: false,
      groupBy: null,
    });
  }
  return appState.dataStates.get(provider);
}

/* --- Chrome Initialization ----------------------------------------------------------- */
function initChromeIcons() {
  document.getElementById("brandIcon").innerHTML = icons.logo;
  document.getElementById("toggleSidebar").innerHTML = icons.menu;
  document.getElementById("searchIcon").innerHTML = icons.search;
  document.getElementById("sidebarSearchIcon").innerHTML = icons.search;
  document.getElementById("paletteIcon").innerHTML = icons.search;
  document.getElementById("clockIcon").innerHTML = icons.clock;
  document.getElementById("closeDrawer").innerHTML = icons.close;
  syncThemeIcon();
}

function syncThemeIcon() {
  const isDark = document.documentElement.dataset.theme === "dark";
  document.getElementById("themeBtn").innerHTML = isDark ? icons.sun : icons.moon;
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("emulators-theme", next);
  syncThemeIcon();
}

/* --- Hash Routing -------------------------------------------------------------------- */
function parseHash() {
  const raw = (location.hash || "#overview").replace(/^#\/?/, "");
  const parts = raw.split("/").map((p) => decodeURIComponent(p));
  if (!parts[0] || parts[0] === "overview") {
    return { kind: "overview", provider: null, tab: null, sub: null };
  }
  if (parts[0] === "world") {
    return { kind: "world", provider: null, tab: null, sub: parts[1] || null };
  }
  if (parts[0] === "traffic") {
    return { kind: "traffic", provider: null, tab: null, sub: null };
  }
  if (parts[0] === "p" && parts[1]) {
    return { kind: "provider", provider: parts[1], tab: parts[2] || "data", sub: parts[3] || null };
  }
  // Backwards-compatible legacy hash: #<provider>
  if (appState.overview && appState.overview.providers.some((p) => p.name === parts[0])) {
    return { kind: "provider", provider: parts[0], tab: "data", sub: null };
  }
  return { kind: "overview", provider: null, tab: null, sub: null };
}

function navigate(hash) {
  if (location.hash === hash) renderRoute();
  else location.hash = hash;
}

/* --- Overview & Sidebar -------------------------------------------------------------- */
async function refreshOverview() {
  appState.overview = await api("/_emulator/ui/api/overview");
  const ov = appState.overview;
  const disc = ov.totals.discovered_providers || ov.totals.providers;
  const countLabel = ov.totals.providers < disc ? `${ov.totals.providers}/${disc} providers` : `${ov.totals.providers} providers`;
  document.getElementById("hubMeta").textContent = `${countLabel} · ${ov.seed_mode}`;
  document.getElementById("trafficBadge").textContent = String(ov.totals.requests);
  updateClockUI(ov.clock);

  const profSel = document.getElementById("profileFilter");
  const prevVal = profSel.value;
  profSel.innerHTML =
    `<option value="">All profiles (${ov.totals.providers})</option>` +
    Object.entries(ov.profiles)
      .map(([name, members]) => `<option value="${esc(name)}">@${esc(name)} (${members.length})</option>`)
      .join("");
  profSel.value = prevVal;

  renderSidebar();
}

function updateClockUI(clk) {
  if (!clk) return;
  const iso = clk.now || "";
  document.getElementById("clockLabel").textContent = `${iso.slice(0, 10)} ${iso.slice(11, 16)}${clk.frozen ? " (frozen)" : ""}`;
  document.getElementById("clockFull").textContent = iso;
  const pill = document.getElementById("clockStatePill");
  pill.textContent = clk.frozen ? "frozen" : "live";
  pill.className = `status-pill ${clk.frozen ? "warn" : "ok"}`;
}

function renderSidebar() {
  const ov = appState.overview;
  if (!ov) return;
  const q = appState.sidebarQuery.trim().toLowerCase();
  const prof = appState.sidebarProfile;
  const profMembers = prof ? new Set(ov.profiles[prof] || []) : null;

  const grouped = new Map();
  for (const cat of ov.categories) grouped.set(cat, []);
  let shown = 0;

  for (const p of ov.providers) {
    if (profMembers && !profMembers.has(p.name)) continue;
    if (
      q &&
      !p.name.toLowerCase().includes(q) &&
      !p.title.toLowerCase().includes(q) &&
      !p.hosts.some((h) => h.toLowerCase().includes(q)) &&
      !p.category.toLowerCase().includes(q)
    ) {
      continue;
    }
    if (!grouped.has(p.category)) grouped.set(p.category, []);
    grouped.get(p.category).push(p);
    shown++;
  }

  const listEl = document.getElementById("providerList");
  const activeProv = appState.route.kind === "provider" ? appState.route.provider : null;
  const chunks = [];

  for (const [cat, items] of grouped.entries()) {
    if (!items.length) continue;
    const collapsed = !q && appState.collapsedCats.has(cat);
    chunks.push(`
      <div class="cat-group">
        <button type="button" class="cat-header" data-cat="${esc(cat)}">
          <span>${esc(cat)}</span>
          <span class="num">${items.length}</span>
        </button>
        ${
          collapsed
            ? ""
            : items
                .map(
                  (p) => `
              <a class="prov-item ${activeProv === p.name ? "active" : ""}" href="#p/${encodeURIComponent(p.name)}/data">
                <span class="prov-item-main">
                  <span class="prov-item-name">${esc(p.name)}</span>
                  <span class="prov-item-title">${esc(p.title)}</span>
                </span>
                <span class="prov-item-badges">
                  ${p.fault_count ? `<span class="dot fault" title="${p.fault_count} active fault(s)"></span>` : ""}
                  ${p.request_count ? `<span class="dot req" title="${p.request_count} request(s)"></span>` : ""}
                  <span class="count-pill" title="${p.total_records} seeded records">${formatNumber(p.total_records)}</span>
                </span>
              </a>`
                )
                .join("")
        }
      </div>
    `);
  }

  listEl.innerHTML = chunks.join("") || `<div class="empty-hint">No providers match filter.</div>`;
  document.getElementById("sidebarFooter").innerHTML = `<span>${shown} of ${ov.totals.providers} systems</span><span>${formatNumber(ov.totals.records)} records</span>`;

  listEl.querySelectorAll(".cat-header").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cat = btn.dataset.cat;
      if (appState.collapsedCats.has(cat)) appState.collapsedCats.delete(cat);
      else appState.collapsedCats.add(cat);
      renderSidebar();
    });
  });

  listEl.querySelectorAll(".prov-item").forEach((a) => {
    a.addEventListener("click", () => document.getElementById("sidebar").classList.remove("open"));
  });
}

/* --- Per-Provider Procedural Workspace ----------------------------------------------- */
async function loadBlueprint(providerName, force = false) {
  if (!force && appState.blueprints.has(providerName)) {
    return appState.blueprints.get(providerName);
  }
  const bp = await api(`/_emulator/ui/api/providers/${encodeURIComponent(providerName)}/blueprint`);
  appState.blueprints.set(providerName, bp);
  return bp;
}

async function renderProviderWorkspace(providerName, tab, subCollection) {
  const main = document.getElementById("main");
  main.innerHTML = `<div class="skeleton-block"></div><div class="skeleton-block short"></div>`;

  let bp;
  try {
    bp = await loadBlueprint(providerName, true);
  } catch (err) {
    main.innerHTML = `<div class="panel"><div class="empty-hint">Could not load provider <code>${esc(providerName)}</code>: ${esc(err.message)}</div></div>`;
    return;
  }

  const prov = bp.provider;
  const dm = bp.data_model;
  const impl = bp.implementation;
  const mcp = bp.mcp;
  const rt = bp.runtime;
  const totalRecords = dm.collections.filter((c) => !c.internal).reduce((a, c) => a + c.count, 0);

  const tabs = [
    { id: "data", label: "Data", count: totalRecords },
    { id: "routes", label: "Routes", count: impl.route_count },
    { id: "mcp", label: "MCP", count: mcp.available ? mcp.toolCount : 0 },
    { id: "actions", label: "Actions", count: impl.actions.length },
    { id: "traffic", label: "Traffic", count: rt.request_count },
    { id: "control", label: "Control", count: rt.fault_count + rt.webhook_count },
    { id: "docs", label: "Docs", count: impl.modules.length },
  ];
  const activeTab = tabs.some((t) => t.id === tab) ? tab : "data";

  main.innerHTML = `
    <div class="page-header">
      <div>
        <h1 class="page-title">${esc(prov.title)} <span class="mono muted" style="font-size:14px;font-weight:500">${esc(prov.name)}</span></h1>
        ${prov.description ? `<p class="page-desc">${esc(prov.description)}</p>` : ""}
        <div class="header-meta">
          ${prov.hosts.slice(0, 3).map((h) => `<span class="chip mono">${esc(h)}</span>`).join("")}
          ${prov.hosts.length > 3 ? `<span class="chip muted">+${prov.hosts.length - 3} hosts</span>` : ""}
          ${prov.default_port ? `<span class="chip mono">:${prov.default_port}</span>` : ""}
          ${
            mcp.available
              ? `<span class="chip ${mcp.matchesOfficial ? "mcp" : ""}">MCP ${esc(mcp.officialStatus)} (${mcp.toolCount})</span>`
              : ""
          }
          ${dm.relations.length ? `<span class="chip info">${dm.relations.length} inferred relations</span>` : ""}
        </div>
      </div>
      <div class="header-actions">
        <button type="button" class="btn sm" id="provRefreshBtn">${icons.refresh}<span>Refresh</span></button>
        <button type="button" class="btn sm danger-outline" id="provResetBtn">Reset ${esc(prov.name)}</button>
      </div>
    </div>

    <div class="tab-bar" role="tablist">
      ${tabs
        .map(
          (t) =>
            `<button type="button" class="tab-btn ${t.id === activeTab ? "active" : ""}" data-tab="${t.id}">
              <span>${esc(t.label)}</span>
              ${t.count ? `<span class="badge-count">${formatNumber(t.count)}</span>` : ""}
            </button>`
        )
        .join("")}
    </div>

    <div id="provTabBody"></div>
  `;

  main.querySelector("#provRefreshBtn").onclick = async () => {
    await refreshOverview();
    await renderProviderWorkspace(providerName, activeTab, getDataState(providerName).collection);
  };
  main.querySelector("#provResetBtn").onclick = async () => {
    await apiJson(`/${encodeURIComponent(providerName)}/_emulator/reset`, "POST", {});
    toast(`Reset ${providerName} to seeded state`, "ok");
    await refreshOverview();
    await renderProviderWorkspace(providerName, activeTab, null);
  };
  main.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      navigate(`#p/${encodeURIComponent(providerName)}/${btn.dataset.tab}`);
    });
  });

  const body = main.querySelector("#provTabBody");

  const openRec = (pName, collName, key) => {
    openRecordInspector({
      providerName: pName,
      collection: collName,
      key,
      onOpenRecord: (np, nc, nk) => openRec(np, nc, nk),
      onTraceEntity: (query) => openPalette(query),
      onMutated: async () => {
        await refreshOverview();
        if (activeTab === "data") {
          const freshBp = await loadBlueprint(providerName, true);
          await renderProceduralDataTab(body, freshBp, getDataState(providerName), dataCallbacks(freshBp));
        }
      },
    });
  };

  const dataCallbacks = (curBp) => ({
    onOpenRecord: openRec,
    onCreateRecord: (spec) => {
      openCreateRecordDrawer({
        providerName,
        spec,
        onCreated: async () => {
          await refreshOverview();
          const freshBp = await loadBlueprint(providerName, true);
          await renderProceduralDataTab(body, freshBp, getDataState(providerName), dataCallbacks(freshBp));
        },
      });
    },
    onHashSync: () => {
      const ds = getDataState(providerName);
      if (ds.collection && !ds.collection.startsWith("__")) {
        history.replaceState(null, "", `#p/${encodeURIComponent(providerName)}/data/${encodeURIComponent(ds.collection)}`);
      }
    },
  });

  if (activeTab === "data") {
    const ds = getDataState(providerName);
    if (subCollection) ds.collection = subCollection;
    await renderProceduralDataTab(body, bp, ds, dataCallbacks(bp));
  } else if (activeTab === "routes") {
    renderRoutesTab(body, bp, appState.worldPeople, appState.playgroundDrafts.get(providerName) || null, () => {
      refreshOverview();
    });
  } else if (activeTab === "mcp") {
    renderMcpTab(body, bp, appState.worldPeople, () => refreshOverview());
  } else if (activeTab === "actions") {
    renderActionsTab(body, bp, async () => {
      await refreshOverview();
      await loadBlueprint(providerName, true);
    });
  } else if (activeTab === "traffic") {
    await renderTrafficView(body, {
      provider: providerName,
      onReplay: (entry) => {
        closeDrawer();
        appState.playgroundDrafts.set(providerName, {
          method: entry.method,
          path: entry.path + (entry.query ? `?${entry.query}` : ""),
          mode: "host",
          host: (entry.host || "").split(":")[0],
          auth_mode: "mint_user",
          auth_user: (appState.worldPeople.find((p) => !p.is_external && p.active) || {}).id || "",
          headers: "{}",
          body: entry.body ? (typeof entry.body === "string" ? entry.body : JSON.stringify(entry.body, null, 2)) : "",
        });
        navigate(`#p/${encodeURIComponent(providerName)}/routes`);
      },
      onInjectFault: async (pName, path, method) => {
        await apiJson(`/${encodeURIComponent(pName)}/_emulator/faults`, "POST", {
          path: `^${path.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`,
          method,
          status: 503,
          times: 1,
        });
        toast(`Added 503 fault rule on ${method} ${path}`, "ok");
        closeDrawer();
        await refreshOverview();
      },
    });
  } else if (activeTab === "control") {
    await renderControlPlaneTab(body, bp, appState.worldPeople, {
      onReload: async () => {
        await refreshOverview();
        await renderProviderWorkspace(providerName, "control", null);
      },
    });
  } else if (activeTab === "docs") {
    renderBlueprintDocsTab(body, bp);
  }
}

/* --- Route Dispatcher ---------------------------------------------------------------- */
async function renderRoute() {
  appState.route = parseHash();
  const r = appState.route;
  document.querySelectorAll(".top-nav-item").forEach((a) => {
    a.classList.toggle("active", a.dataset.top === r.kind);
  });
  renderSidebar();

  const main = document.getElementById("main");
  if (r.kind === "overview") {
    renderOverviewPage(main, appState.overview, {
      onNavigate: navigate,
      onOpenPalette: openPalette,
      onRefreshOverview: async () => {
        await refreshOverview();
        renderRoute();
      },
    });
  } else if (r.kind === "world") {
    await renderWorldPage(main, r.sub, {
      onOpenPalette: openPalette,
      onOpenJson: openJsonDrawer,
    });
  } else if (r.kind === "traffic") {
    await renderTrafficView(main, {
      provider: null,
      onCountUpdate: (n) => {
        document.getElementById("trafficBadge").textContent = String(n);
      },
      onReplay: (entry) => {
        closeDrawer();
        appState.playgroundDrafts.set(entry.provider, {
          method: entry.method,
          path: entry.path + (entry.query ? `?${entry.query}` : ""),
          mode: "host",
          host: (entry.host || "").split(":")[0],
          auth_mode: "mint_user",
          auth_user: (appState.worldPeople.find((p) => !p.is_external && p.active) || {}).id || "",
          headers: "{}",
          body: entry.body ? (typeof entry.body === "string" ? entry.body : JSON.stringify(entry.body, null, 2)) : "",
        });
        navigate(`#p/${encodeURIComponent(entry.provider)}/routes`);
      },
      onInjectFault: async (pName, path, method) => {
        await apiJson(`/${encodeURIComponent(pName)}/_emulator/faults`, "POST", {
          path: `^${path.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`,
          method,
          status: 503,
          times: 1,
        });
        toast(`Added 503 fault on ${pName} ${method} ${path}`, "ok");
        closeDrawer();
        await refreshOverview();
      },
    });
  } else if (r.kind === "provider" && r.provider) {
    await renderProviderWorkspace(r.provider, r.tab, r.sub);
  }
}

/* --- Command Palette / Cross-Provider Entity Tracer ---------------------------------- */
let paletteTimer = null;

function openPalette(initialQuery = "") {
  const backdrop = document.getElementById("paletteBackdrop");
  const input = document.getElementById("paletteInput");
  backdrop.classList.remove("hidden");
  input.value = initialQuery;
  input.focus();
  input.select();
  runPaletteSearch(initialQuery);
}

function closePalette() {
  document.getElementById("paletteBackdrop").classList.add("hidden");
}

async function runPaletteSearch(query) {
  const box = document.getElementById("paletteResults");
  const q = query.trim();
  const ov = appState.overview;

  if (!q) {
    const samplePeople = appState.worldPeople.filter((p) => !p.is_external && p.active).slice(0, 4);
    box.innerHTML = `
      <div class="palette-section">Quick Trace Examples</div>
      ${samplePeople
        .map(
          (p) => `
        <button type="button" class="palette-item quick-trace" data-q="${esc(p.email)}">
          <div class="palette-item-main">
            <div class="palette-item-title">${esc(p.display_name)}</div>
            <div class="palette-item-sub mono">${esc(p.email)} · ${esc(p.job_title)}</div>
          </div>
          <span class="chip">Trace</span>
        </button>`
        )
        .join("")}
      <div class="palette-section">Jump to Provider</div>
      ${(ov ? ov.providers.slice(0, 8) : [])
        .map(
          (p) => `
        <button type="button" class="palette-item jump-prov" data-p="${esc(p.name)}">
          <div class="palette-item-main">
            <div class="palette-item-title">${esc(p.name)} — ${esc(p.title)}</div>
            <div class="palette-item-sub">${esc(p.hosts.join(", "))}</div>
          </div>
          <span class="count-pill">${formatNumber(p.total_records)}</span>
        </button>`
        )
        .join("")}
    `;
    box.querySelectorAll(".quick-trace").forEach((b) => (b.onclick = () => openPalette(b.dataset.q)));
    box.querySelectorAll(".jump-prov").forEach((b) => (b.onclick = () => { closePalette(); navigate(`#p/${encodeURIComponent(b.dataset.p)}/data`); }));
    return;
  }

  // Instant provider matches
  const ql = q.toLowerCase();
  const provMatches = (ov ? ov.providers : []).filter(
    (p) => p.name.toLowerCase().includes(ql) || p.title.toLowerCase().includes(ql) || p.hosts.some((h) => h.toLowerCase().includes(ql))
  ).slice(0, 6);

  box.innerHTML = `<div class="empty-hint">Tracing "${esc(q)}" across World and ${ov ? ov.totals.providers : ""} providers…</div>`;

  let res;
  try {
    res = await api(`/_emulator/ui/api/search?q=${encodeURIComponent(q)}&limit=6`);
  } catch (err) {
    box.innerHTML = `<div class="empty-hint">Search failed: ${esc(err.message)}</div>`;
    return;
  }

  const parts = [];
  if (provMatches.length) {
    parts.push(`<div class="palette-section">Providers (${provMatches.length})</div>`);
    parts.push(
      provMatches
        .map(
          (p) => `
        <button type="button" class="palette-item pal-prov" data-p="${esc(p.name)}">
          <div class="palette-item-main">
            <div class="palette-item-title">${esc(p.name)} — ${esc(p.title)}</div>
            <div class="palette-item-sub mono">${esc(p.hosts.slice(0, 3).join(", "))}</div>
          </div>
          <span class="chip">${esc(p.category)}</span>
        </button>`
        )
        .join("")
    );
  }

  if (res.world_hits.length) {
    parts.push(`<div class="palette-section">Shared World (${res.world_hits.length})</div>`);
    parts.push(
      res.world_hits
        .slice(0, 8)
        .map(
          (w) => `
        <button type="button" class="palette-item pal-world" data-sec="${esc(w.section)}">
          <div class="palette-item-main">
            <div class="palette-item-title">${esc(w.title)} <span class="chip">${esc(w.section)}</span></div>
            <div class="palette-item-sub">${esc(w.matched_field)}: ${esc(w.snippet)}</div>
          </div>
          <span class="mono small muted">${esc(w.id)}</span>
        </button>`
        )
        .join("")
    );
  }

  if (res.provider_hits.length) {
    parts.push(`<div class="palette-section">Cross-Provider Record Matches (${res.provider_hits.length} systems)</div>`);
    for (const grp of res.provider_hits) {
      for (const h of grp.hits.slice(0, 4)) {
        parts.push(`
          <button type="button" class="palette-item pal-rec" data-p="${esc(grp.provider)}" data-c="${esc(h.collection)}" data-k="${esc(h.key)}">
            <div class="palette-item-main">
              <div class="palette-item-title">${esc(h.title)} <span class="chip">${esc(grp.provider)} · ${esc(h.collection)}</span></div>
              <div class="palette-item-sub">${esc(h.matched_field)}: ${esc(h.snippet)}</div>
            </div>
            <span class="mono small muted">${esc(h.key.length > 16 ? h.key.slice(0, 14) + "…" : h.key)}</span>
          </button>
        `);
      }
    }
  }

  box.innerHTML = parts.join("") || `<div class="empty-hint">No matches found for "${esc(q)}".</div>`;

  box.querySelectorAll(".pal-prov").forEach((b) => {
    b.onclick = () => {
      closePalette();
      navigate(`#p/${encodeURIComponent(b.dataset.p)}/data`);
    };
  });
  box.querySelectorAll(".pal-world").forEach((b) => {
    b.onclick = () => {
      closePalette();
      navigate(`#world/${encodeURIComponent(b.dataset.sec)}`);
    };
  });
  box.querySelectorAll(".pal-rec").forEach((b) => {
    b.onclick = async () => {
      const p = b.dataset.p;
      const c = b.dataset.c;
      const k = b.dataset.k;
      closePalette();
      const ds = getDataState(p);
      ds.collection = c;
      navigate(`#p/${encodeURIComponent(p)}/data/${encodeURIComponent(c)}`);
      openRecordInspector({
        providerName: p,
        collection: c,
        key: k,
        onOpenRecord: (np, nc, nk) =>
          openRecordInspector({ providerName: np, collection: nc, key: nk, onTraceEntity: openPalette }),
        onTraceEntity: openPalette,
        onMutated: () => refreshOverview(),
      });
    };
  });
}

/* --- Clock Popover & Global Events --------------------------------------------------- */
function wireEvents() {
  document.getElementById("themeBtn").onclick = toggleTheme;
  document.getElementById("toggleSidebar").onclick = () => document.getElementById("sidebar").classList.toggle("open");
  document.getElementById("closeDrawer").onclick = closeDrawer;
  document.getElementById("drawerBackdrop").onclick = closeDrawer;
  document.getElementById("openSearch").onclick = () => openPalette("");

  document.getElementById("paletteBackdrop").addEventListener("click", (e) => {
    if (e.target.id === "paletteBackdrop") closePalette();
  });
  document.getElementById("paletteInput").addEventListener("input", (e) => {
    clearTimeout(paletteTimer);
    paletteTimer = setTimeout(() => runPaletteSearch(e.target.value), 180);
  });

  document.getElementById("providerFilter").addEventListener("input", (e) => {
    appState.sidebarQuery = e.target.value;
    renderSidebar();
  });
  document.getElementById("profileFilter").addEventListener("change", (e) => {
    appState.sidebarProfile = e.target.value;
    renderSidebar();
  });

  // Clock popover
  const pop = document.getElementById("clockPopover");
  document.getElementById("clockBtn").onclick = async () => {
    pop.classList.toggle("hidden");
    if (!pop.classList.contains("hidden")) {
      updateClockUI(await api("/_emulator/clock"));
    }
  };
  document.addEventListener("click", (e) => {
    if (!pop.classList.contains("hidden") && !pop.contains(e.target) && !document.getElementById("clockBtn").contains(e.target)) {
      pop.classList.add("hidden");
    }
  });
  pop.querySelectorAll("[data-advance]").forEach((btn) => {
    btn.onclick = async () => {
      const clk = await apiJson("/_emulator/clock", "POST", { advance_seconds: Number(btn.dataset.advance) });
      updateClockUI(clk);
      toast(`Clock advanced to ${clk.now.slice(0, 19)}`, "ok");
    };
  });
  document.getElementById("clockFreezeBtn").onclick = async () => {
    const clk = await apiJson("/_emulator/clock", "POST", { freeze: true });
    updateClockUI(clk);
    toast("Clock frozen", "ok");
  };
  document.getElementById("clockUnfreezeBtn").onclick = async () => {
    const clk = await apiJson("/_emulator/clock", "POST", { unfreeze: true });
    updateClockUI(clk);
    toast("Clock resumed", "ok");
  };
  document.getElementById("clockSetBtn").onclick = async () => {
    const raw = document.getElementById("clockFreezeAt").value.trim();
    if (!raw) return;
    try {
      const clk = await apiJson("/_emulator/clock", "POST", { freeze_at: raw });
      updateClockUI(clk);
      toast(`Clock frozen at ${clk.now}`, "ok");
    } catch (err) {
      toast(`Invalid timestamp: ${err.message}`, "err");
    }
  };

  // Global reset
  document.getElementById("resetAllBtn").onclick = async () => {
    if (!confirm("Reset every provider store, journal, fault rule, and the shared clock to seeded state?")) return;
    await apiJson("/_emulator/reset", "POST", {});
    appState.blueprints.clear();
    toast("All providers and clock reset", "ok");
    await refreshOverview();
    await renderRoute();
  };

  // Global keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openPalette("");
    } else if (e.key === "Escape") {
      closePalette();
      closeDrawer();
      pop.classList.add("hidden");
    }
  });

  window.addEventListener("hashchange", renderRoute);
}

/* --- Boot ---------------------------------------------------------------------------- */
async function boot() {
  initChromeIcons();
  wireEvents();
  try {
    const [, peopleResp] = await Promise.all([refreshOverview(), api("/_emulator/ui/api/world/people")]);
    appState.worldPeople = peopleResp.people || [];
    await renderRoute();
  } catch (err) {
    document.getElementById("main").innerHTML = `
      <div class="panel">
        <div class="empty-hint">Failed to initialize Emulators Workbench: ${esc(err.message)}</div>
      </div>
    `;
  }
}

boot();
