/* Procedural UI synthesis for any provider collection:
 * Table, Kanban Board, Tree/File Explorer, Timeline/Feed, Directory Cards, JSON,
 * interactive SVG Entity-Relationship Graph, and Schema-driven Record Forms.
 */

import {
  BASE,
  api,
  apiJson,
  copyText,
  esc,
  formatBytes,
  formatDate,
  formatNumber,
  statusTone,
  summarizeScalar,
  toast,
} from "./api.js";
import { icons, viewIcon } from "./icons.js";

function renderCell(val, col, item) {
  if (val === null || val === undefined || val === "") {
    return '<span class="muted">—</span>';
  }
  const kind = col.kind;
  if (kind === "fk" && item.links_out) {
    const matches = item.links_out.filter((l) => l.field === col.key);
    if (matches.length) {
      return matches
        .slice(0, 3)
        .map(
          (l) =>
            `<button type="button" class="chip link fk-jump" data-coll="${esc(l.target_collection)}" data-key="${esc(l.target_key)}" title="Open ${esc(l.target_collection)} / ${esc(l.target_key)}">${icons.link}<span>${esc(l.target_title)}</span></button>`
        )
        .join(" ");
    }
  }
  if (kind === "boolean") {
    const b = Boolean(val);
    return `<span class="status-pill ${b ? "ok" : "err"}">${b ? "true" : "false"}</span>`;
  }
  if (kind === "status" || kind === "enum") {
    const s = summarizeScalar(val);
    return `<span class="status-pill ${statusTone(s)}">${esc(s)}</span>`;
  }
  if (kind === "datetime") {
    return `<span class="mono small">${esc(formatDate(val))}</span>`;
  }
  if (kind === "currency") {
    const n = Number(val);
    if (!Number.isNaN(n)) {
      return `<span class="mono num">${esc(n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }))}</span>`;
    }
  }
  if (kind === "number") {
    return `<span class="mono num">${esc(formatNumber(val))}</span>`;
  }
  if (kind === "id") {
    return `<span class="mono small">${esc(summarizeScalar(val))}</span>`;
  }
  if (kind === "email") {
    return `<span class="mono small">${esc(String(val))}</span>`;
  }
  if (kind === "url") {
    const s = String(val);
    return `<span class="mono small muted" title="${esc(s)}">${esc(s.length > 42 ? s.slice(0, 39) + "…" : s)}</span>`;
  }
  if (kind === "blob") {
    const count = item.blobs ? item.blobs.length : 1;
    return `<span class="chip info">${icons.file}<span>${count} blob${count > 1 ? "s" : ""}</span></span>`;
  }
  const text = summarizeScalar(val);
  const clipped = text.length > 90 ? text.slice(0, 87) + "…" : text;
  return esc(clipped);
}

function renderTableView(data, viewState) {
  const { spec, items } = data;
  const cols = spec.columns.length
    ? spec.columns
    : [{ key: spec.id_field, label: "Key", kind: "id", target_collection: null }];

  if (!items.length) {
    return `<div class="panel"><div class="empty-hint">No records match the current search or filters.</div></div>`;
  }

  return `
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            ${cols
              .map((c) => {
                const activeSort = viewState.sort === c.key;
                const arrow = activeSort ? (viewState.dir === "desc" ? " ↓" : " ↑") : "";
                return `<th class="sortable" data-sort="${esc(c.key)}">${esc(c.label)}${arrow}</th>`;
              })
              .join("")}
            <th style="width:72px">Links</th>
          </tr>
        </thead>
        <tbody>
          ${items
            .map((item) => {
              const rec = item.record && typeof item.record === "object" ? item.record : {};
              const linkCount = (item.links_out || []).length;
              const blobCount = (item.blobs || []).length;
              return `<tr class="clickable rec-open" data-key="${esc(item.key)}">
                ${cols
                  .map((c) => {
                    const v = c.key === "_store_key" ? item.key : rec[c.key];
                    return `<td>${renderCell(v, c, item)}</td>`;
                  })
                  .join("")}
                <td class="num small muted">
                  ${linkCount ? `<span class="chip" title="${linkCount} linked records">${icons.link}${linkCount}</span>` : ""}
                  ${blobCount ? `<span class="chip info" title="${blobCount} blobs">${icons.file}${blobCount}</span>` : ""}
                </td>
              </tr>`;
            })
            .join("")}
        </tbody>
      </table>
      ${renderPagination(data)}
    </div>
  `;
}

function renderBoardView(data, viewState) {
  const { spec, items } = data;
  const groupCandidates = spec.fields.filter(
    (f) => !f.internal && (f.kind === "status" || f.kind === "enum" || f.kind === "boolean") && f.distinct_count >= 1 && f.distinct_count <= 14
  );
  const groupField =
    viewState.groupBy && spec.fields.some((f) => f.key === viewState.groupBy)
      ? viewState.groupBy
      : spec.status_field || (groupCandidates[0] && groupCandidates[0].key);

  if (!groupField) {
    return `<div class="panel"><div class="empty-hint">No categorical field available to group into a board. Switch to Table view.</div></div>`;
  }

  const buckets = new Map();
  for (const item of items) {
    const rec = item.record && typeof item.record === "object" ? item.record : {};
    const raw = rec[groupField];
    const label = raw === null || raw === undefined || raw === "" ? "(none)" : summarizeScalar(raw);
    if (!buckets.has(label)) buckets.set(label, []);
    buckets.get(label).push(item);
  }

  const selector =
    groupCandidates.length > 1
      ? `<div class="btn-row" style="margin-bottom:10px"><span class="small muted">Group columns by</span>
          <select id="boardGroupSelect">${groupCandidates
            .map((f) => `<option value="${esc(f.key)}" ${f.key === groupField ? "selected" : ""}>${esc(f.label)}</option>`)
            .join("")}</select></div>`
      : "";

  return `
    ${selector}
    <div class="board-wrap">
      ${Array.from(buckets.entries())
        .map(
          ([lane, laneItems]) => `
        <div class="board-col">
          <div class="board-col-head">
            <span class="status-pill ${statusTone(lane)}">${esc(lane)}</span>
            <span class="count-pill">${laneItems.length}</span>
          </div>
          <div class="board-col-cards">
            ${laneItems
              .map((item) => {
                const rec = item.record && typeof item.record === "object" ? item.record : {};
                const ts = spec.timestamp_field ? rec[spec.timestamp_field] : null;
                const amt = spec.amount_field ? rec[spec.amount_field] : null;
                const fk = (item.links_out || [])[0];
                return `
                  <div class="board-card rec-open" data-key="${esc(item.key)}">
                    <div class="board-card-title">${esc(item.title)}</div>
                    ${item.subtitle ? `<div class="board-card-sub">${esc(item.subtitle)}</div>` : ""}
                    <div class="board-card-foot">
                      <span class="mono">${esc(item.key.length > 18 ? item.key.slice(0, 15) + "…" : item.key)}</span>
                      ${amt !== null && amt !== undefined ? `<span class="chip mono">${esc(formatNumber(amt))}</span>` : ""}
                      ${fk ? `<span class="chip">${esc(fk.target_title)}</span>` : ""}
                      ${ts ? `<span class="mono" style="margin-left:auto">${esc(formatDate(ts).slice(0, 10))}</span>` : ""}
                    </div>
                  </div>`;
              })
              .join("")}
          </div>
        </div>`
        )
        .join("")}
    </div>
  `;
}

function renderTreeView(data) {
  const { spec, items } = data;
  if (!items.length) {
    return `<div class="panel"><div class="empty-hint">No items to display in tree view.</div></div>`;
  }

  // Mode A: Self-referential parent FK tree
  if (spec.parent_field) {
    const byKey = new Map(items.map((it) => [it.key, it]));
    const children = new Map();
    const roots = [];
    for (const it of items) {
      const rec = it.record && typeof it.record === "object" ? it.record : {};
      let parentVal = rec[spec.parent_field];
      if (parentVal && typeof parentVal === "object") {
        parentVal = parentVal.id || parentVal.Id || parentVal.page_id || parentVal.value || null;
      }
      const pKey = parentVal !== null && parentVal !== undefined ? String(parentVal) : null;
      if (pKey && pKey !== it.key && byKey.has(pKey)) {
        if (!children.has(pKey)) children.set(pKey, []);
        children.get(pKey).push(it);
      } else {
        roots.push(it);
      }
    }

    const renderBranch = (node, depth = 0) => {
      const kids = children.get(node.key) || [];
      const hasKids = kids.length > 0;
      const rec = node.record && typeof node.record === "object" ? node.record : {};
      const st = spec.status_field ? rec[spec.status_field] : null;
      return `
        <div class="${depth === 0 ? "tree-root" : "tree-node"}">
          <div class="tree-row rec-open" data-key="${esc(node.key)}">
            <span class="tree-toggle">${hasKids ? icons.folder : icons.file}</span>
            <span class="tree-label">${esc(node.title)}</span>
            ${node.subtitle ? `<span class="small muted truncate">${esc(node.subtitle)}</span>` : ""}
            <span class="tree-meta">
              ${st ? `<span class="status-pill ${statusTone(st)}">${esc(summarizeScalar(st))}</span>` : ""}
              ${hasKids ? `<span class="count-pill">${kids.length}</span>` : ""}
              <span class="mono">${esc(node.key.length > 20 ? node.key.slice(0, 17) + "…" : node.key)}</span>
            </span>
          </div>
          ${kids.map((k) => renderBranch(k, depth + 1)).join("")}
        </div>`;
    };
    return `<div class="tree-panel">${roots.map((r) => renderBranch(r, 0)).join("")}</div>`;
  }

  // Mode B: Hierarchical path/key tree (S3 keys, VFS paths, Drive folders, etc.)
  const pField = spec.path_field || spec.title_field;
  const root = { name: "/", folders: new Map(), files: [] };
  for (const it of items) {
    const rec = it.record && typeof it.record === "object" ? it.record : {};
    const rawPath = String((pField && rec[pField]) || it.title || it.key).replace(/^\/+/, "");
    const sep = rawPath.includes("/") ? "/" : rawPath.includes(":") ? ":" : "/";
    const parts = rawPath.split(sep).filter(Boolean);
    let cur = root;
    for (let i = 0; i < parts.length - 1; i++) {
      const seg = parts[i];
      if (!cur.folders.has(seg)) {
        cur.folders.set(seg, { name: seg, folders: new Map(), files: [] });
      }
      cur = cur.folders.get(seg);
    }
    cur.files.push({ label: parts[parts.length - 1] || it.title, item: it });
  }

  const countFiles = (dir) => {
    let n = dir.files.length;
    for (const sub of dir.folders.values()) n += countFiles(sub);
    return n;
  };

  const renderDir = (dir, depth = 0) => {
    const folderHtml = Array.from(dir.folders.values())
      .sort((a, b) => a.name.localeCompare(b.name))
      .map(
        (sub) => `
        <details open class="${depth === 0 ? "tree-root" : "tree-node"}">
          <summary class="tree-row" style="list-style:none">
            <span class="tree-toggle">${icons.folder}</span>
            <span class="tree-label">${esc(sub.name)}</span>
            <span class="tree-meta"><span class="count-pill">${countFiles(sub)}</span></span>
          </summary>
          ${renderDir(sub, depth + 1)}
        </details>`
      )
      .join("");

    const fileHtml = dir.files
      .map(({ label, item }) => {
        const blobCount = (item.blobs || []).length;
        return `
          <div class="${depth === 0 ? "tree-root" : "tree-node"}">
            <div class="tree-row rec-open" data-key="${esc(item.key)}">
              <span class="tree-toggle">${icons.file}</span>
              <span class="tree-label">${esc(label)}</span>
              <span class="tree-meta">
                ${blobCount ? `<span class="chip info">blob</span>` : ""}
                <span class="mono">${esc(item.key.length > 22 ? item.key.slice(0, 19) + "…" : item.key)}</span>
              </span>
            </div>
          </div>`;
      })
      .join("");
    return folderHtml + fileHtml;
  };

  return `<div class="tree-panel">${renderDir(root, 0)}${renderPagination(data)}</div>`;
}

function renderTimelineView(data) {
  const { spec, items } = data;
  if (!items.length) {
    return `<div class="panel"><div class="empty-hint">No timeline entries match the current filter.</div></div>`;
  }
  const tsField = spec.timestamp_field;
  const sorted = [...items].sort((a, b) => {
    const va = tsField && a.record ? formatDate(a.record[tsField]) : "";
    const vb = tsField && b.record ? formatDate(b.record[tsField]) : "";
    return vb.localeCompare(va);
  });

  let lastDay = "";
  const blocks = [];
  for (const item of sorted) {
    const rec = item.record && typeof item.record === "object" ? item.record : {};
    const formattedTs = tsField ? formatDate(rec[tsField]) : "";
    const day = formattedTs.slice(0, 10) || "Undated";
    if (day !== lastDay) {
      lastDay = day;
      blocks.push(`<div class="timeline-date mono">${esc(day)}</div>`);
    }
    const bodyText = spec.body_field ? summarizeScalar(rec[spec.body_field]) : "";
    const st = spec.status_field ? rec[spec.status_field] : null;
    blocks.push(`
      <div class="timeline-item rec-open" data-key="${esc(item.key)}">
        <div class="timeline-top">
          <span class="timeline-title">${esc(item.title)}</span>
          <span class="timeline-time">${esc(formattedTs || item.key)}</span>
        </div>
        ${bodyText ? `<div class="timeline-body">${esc(bodyText.slice(0, 320))}</div>` : item.subtitle ? `<div class="small secondary" style="margin-bottom:6px">${esc(item.subtitle)}</div>` : ""}
        <div class="btn-row">
          ${st ? `<span class="status-pill ${statusTone(st)}">${esc(summarizeScalar(st))}</span>` : ""}
          ${(item.links_out || [])
            .slice(0, 3)
            .map(
              (l) =>
                `<button type="button" class="chip link fk-jump" data-coll="${esc(l.target_collection)}" data-key="${esc(l.target_key)}">${icons.link}<span>${esc(l.target_title)}</span></button>`
            )
            .join("")}
          ${(item.blobs || []).length ? `<span class="chip info">${icons.file}${item.blobs.length} attachment</span>` : ""}
        </div>
      </div>
    `);
  }
  return `<div class="timeline-list">${blocks.join("")}</div><div class="panel" style="margin-top:10px">${renderPagination(data)}</div>`;
}

function renderDirectoryView(data) {
  const { spec, items } = data;
  if (!items.length) {
    return `<div class="panel"><div class="empty-hint">No directory entries match the current filter.</div></div>`;
  }
  return `
    <div class="directory-grid">
      ${items
        .map((item) => {
          const rec = item.record && typeof item.record === "object" ? item.record : {};
          const initials = (item.title || item.key)
            .split(/[\s._-]+/)
            .filter(Boolean)
            .slice(0, 2)
            .map((s) => s[0].toUpperCase())
            .join("");
          const email = spec.email_field ? rec[spec.email_field] : null;
          const st = spec.status_field ? rec[spec.status_field] : null;
          return `
            <div class="dir-card rec-open" data-key="${esc(item.key)}">
              <div class="avatar">${esc(initials || "#")}</div>
              <div class="dir-body">
                <div class="dir-name" title="${esc(item.title)}">${esc(item.title)}</div>
                <div class="dir-sub" title="${esc(email || item.subtitle)}">${esc(email || item.subtitle || item.key)}</div>
                <div class="dir-meta">
                  ${st ? `<span class="status-pill ${statusTone(st)}">${esc(summarizeScalar(st))}</span>` : ""}
                  ${(item.links_out || []).length ? `<span class="chip">${icons.link}${item.links_out.length}</span>` : ""}
                  <span class="chip mono">${esc(item.key.length > 14 ? item.key.slice(0, 12) + "…" : item.key)}</span>
                </div>
              </div>
            </div>`;
        })
        .join("")}
    </div>
    <div class="panel" style="margin-top:10px">${renderPagination(data)}</div>
  `;
}

function renderJsonView(data) {
  const raw = JSON.stringify(
    data.items.map((i) => i.record),
    null,
    2
  );
  return `
    <div class="panel">
      <div class="panel-head">
        <h4>Raw wire records (${data.items.length} of ${data.filtered})</h4>
        <button class="btn sm" id="copyJsonBtn">${icons.copy}<span>Copy JSON</span></button>
      </div>
      <div class="panel-body tight">
        <pre class="code-block" style="border:0;border-radius:0">${esc(raw)}</pre>
      </div>
      ${renderPagination(data)}
    </div>
  `;
}

function renderPagination(data) {
  const start = data.filtered ? data.offset + 1 : 0;
  const end = Math.min(data.offset + data.items.length, data.filtered);
  const hasPrev = data.offset > 0;
  const hasNext = data.offset + data.limit < data.filtered;
  return `
    <div class="pagination-bar">
      <span class="num">Showing ${start}–${end} of ${formatNumber(data.filtered)} filtered (${formatNumber(data.total)} total)</span>
      <div class="btn-row">
        <button class="btn sm" id="pagePrev" ${hasPrev ? "" : "disabled"}>Previous</button>
        <button class="btn sm" id="pageNext" ${hasNext ? "" : "disabled"}>Next</button>
      </div>
    </div>
  `;
}

/* Interactive SVG Entity-Relationship Graph for all collections of one provider */
export function renderSchemaMap(dataModel, onSelectCollection) {
  const colls = dataModel.collections.filter((c) => !c.internal);
  const rels = dataModel.relations || [];
  if (!colls.length) {
    return `<div class="panel"><div class="empty-hint">This provider has no public collections in its store.</div></div>`;
  }

  // Deterministic grid/layered layout that scales cleanly inside the pane
  const colsPerRow = Math.max(2, Math.min(3, Math.ceil(Math.sqrt(colls.length))));
  const nodeW = 178;
  const nodeH = 52;
  const gapX = 52;
  const gapY = 58;
  const pad = 26;

  const pos = new Map();
  colls.forEach((c, idx) => {
    const col = idx % colsPerRow;
    const row = Math.floor(idx / colsPerRow);
    const x = pad + col * (nodeW + gapX);
    const y = pad + row * (nodeH + gapY);
    pos.set(c.name, { x, y, cx: x + nodeW / 2, cy: y + nodeH / 2, spec: c });
  });

  const rows = Math.ceil(colls.length / colsPerRow);
  const svgW = pad * 2 + colsPerRow * nodeW + (colsPerRow - 1) * gapX + 44;
  const svgH = pad * 2 + rows * nodeH + (rows - 1) * gapY;

  // Group parallel edges between the same directed pair so labels never stack/collide
  const groupedEdges = new Map();
  for (const r of rels) {
    if (!pos.has(r.from_collection) || !pos.has(r.to_collection)) continue;
    const pairKey = `${r.from_collection}->${r.to_collection}`;
    if (!groupedEdges.has(pairKey)) {
      groupedEdges.set(pairKey, { from: r.from_collection, to: r.to_collection, self_ref: r.self_ref, fields: [] });
    }
    groupedEdges.get(pairKey).fields.push(r.field);
  }

  // Track placed label boxes to stagger any remaining close midpoints
  const placedLabels = [];
  const edgePaths = [];
  const edgeLabels = [];

  for (const edge of groupedEdges.values()) {
    const a = pos.get(edge.from);
    const b = pos.get(edge.to);
    const rawLabel = edge.fields.length <= 2 ? edge.fields.join(", ") : `${edge.fields[0]} +${edge.fields.length - 1}`;
    const label = rawLabel.length > 26 ? rawLabel.slice(0, 24) + "…" : rawLabel;
    const pillW = Math.max(40, label.length * 6.5 + 14);
    const pillH = 16;

    if (edge.self_ref) {
      const x = a.x + nodeW;
      const y = a.y + 12;
      edgePaths.push(
        `<path class="er-edge" data-from="${esc(edge.from)}" data-to="${esc(edge.to)}" d="M ${x} ${y} C ${x + 32} ${y - 18}, ${x + 32} ${y + 32}, ${x} ${y + 24}" marker-end="url(#er-arrow)"><title>${esc(edge.from)}.${esc(edge.fields.join(", "))} → ${esc(edge.to)}</title></path>`
      );
      const lx = Math.min(svgW - pillW / 2 - 6, x + 22);
      const ly = y + 12;
      edgeLabels.push(
        `<g class="er-edge-label-grp" data-from="${esc(edge.from)}" data-to="${esc(edge.to)}"><rect class="er-edge-bg" x="${lx - pillW / 2}" y="${ly - pillH / 2}" width="${pillW}" height="${pillH}"/><text class="er-edge-label" x="${lx}" y="${ly + 3.5}" text-anchor="middle">${esc(label)}</text></g>`
      );
      continue;
    }

    const hasReverse = groupedEdges.has(`${edge.to}->${edge.from}`);
    const dx = b.cx - a.cx;
    const dy = b.cy - a.cy;
    const len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len;
    const ny = dx / len;
    const curveOffset = hasReverse ? 24 : 14;
    const mx = (a.cx + b.cx) / 2 + nx * curveOffset;
    const my = (a.cy + b.cy) / 2 + ny * curveOffset;

    edgePaths.push(`<path class="er-edge" data-from="${esc(edge.from)}" data-to="${esc(edge.to)}" d="M ${a.cx} ${a.cy} Q ${mx} ${my} ${b.cx} ${b.cy}" marker-end="url(#er-arrow)"><title>${esc(edge.from)}.${esc(edge.fields.join(", "))} → ${esc(edge.to)}</title></path>`);

    // Quadratic Bézier midpoint at t=0.5
    let lx = 0.25 * a.cx + 0.5 * mx + 0.25 * b.cx;
    let ly = 0.25 * a.cy + 0.5 * my + 0.25 * b.cy;
    for (const prev of placedLabels) {
      if (Math.abs(lx - prev.x) < (pillW + prev.w) / 2 + 4 && Math.abs(ly - prev.y) < 18) {
        ly += 19;
      }
    }
    placedLabels.push({ x: lx, y: ly, w: pillW });
    edgeLabels.push(
      `<g class="er-edge-label-grp" data-from="${esc(edge.from)}" data-to="${esc(edge.to)}"><rect class="er-edge-bg" x="${lx - pillW / 2}" y="${ly - pillH / 2}" width="${pillW}" height="${pillH}"/><text class="er-edge-label" x="${lx}" y="${ly + 3.5}" text-anchor="middle">${esc(label)}</text></g>`
    );
  }
  const edgesSvg = edgePaths.join("");
  const labelsSvg = edgeLabels.join("");

  const nodesSvg = colls
    .map((c) => {
      const p = pos.get(c.name);
      return `
        <g class="er-node" data-coll="${esc(c.name)}" transform="translate(${p.x}, ${p.y})">
          <rect width="${nodeW}" height="${nodeH}"></rect>
          <text class="er-name" x="12" y="23">${esc(c.name.length > 22 ? c.name.slice(0, 20) + "…" : c.name)}</text>
          <text class="er-count" x="12" y="41">${formatNumber(c.count)} records · ${esc(c.default_view)}</text>
        </g>`;
    })
    .join("");

  const container = document.createElement("div");
  container.innerHTML = `
    <div class="panel">
      <div class="panel-head">
        <h3>Procedural Entity-Relationship Map</h3>
        <span class="small muted">${colls.length} collections · ${rels.length} proven foreign-key links (hover a node to inspect edges, click to open)</span>
      </div>
      <div class="panel-body tight">
        <div class="er-wrap" style="border:0;margin:0;border-radius:0">
          <svg class="er-svg" viewBox="0 0 ${svgW} ${svgH}">
            <defs>
              <marker id="er-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--border-strong)"/>
              </marker>
            </defs>
            ${edgesSvg}
            ${nodesSvg}
            ${labelsSvg}
          </svg>
        </div>
      </div>
    </div>

    ${
      rels.length
        ? `<div class="panel">
            <div class="panel-head"><h4>Proven Foreign-Key Relationships (${rels.length})</h4></div>
            <div class="panel-body tight">
              <table class="data-table">
                <thead><tr><th>Source Collection</th><th>Field</th><th>Target Collection</th><th class="num">Matches</th></tr></thead>
                <tbody>
                  ${rels
                    .map(
                      (r) => `
                    <tr>
                      <td><button type="button" class="chip link er-jump" data-coll="${esc(r.from_collection)}">${esc(r.from_collection)}</button></td>
                      <td class="mono small">${esc(r.field)}</td>
                      <td><button type="button" class="chip link er-jump" data-coll="${esc(r.to_collection)}">${esc(r.to_collection)}</button>${r.self_ref ? ' <span class="chip">hierarchy</span>' : ""}</td>
                      <td class="mono num">${formatNumber(r.match_count)}</td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>
          </div>`
        : ""
    }
  `;

  const allNodes = Array.from(container.querySelectorAll(".er-node"));
  const allEdges = Array.from(container.querySelectorAll(".er-edge"));
  const allLabels = Array.from(container.querySelectorAll(".er-edge-label-grp"));

  function highlightNode(name) {
    if (!name) {
      allNodes.forEach((n) => n.classList.remove("active", "dim"));
      allEdges.forEach((e) => e.classList.remove("active", "dim"));
      allLabels.forEach((l) => l.classList.remove("active"));
      return;
    }
    const connected = new Set([name]);
    allEdges.forEach((e) => {
      const hit = e.dataset.from === name || e.dataset.to === name;
      e.classList.toggle("active", hit);
      e.classList.toggle("dim", !hit);
      if (hit) {
        connected.add(e.dataset.from);
        connected.add(e.dataset.to);
      }
    });
    allLabels.forEach((l) => {
      l.classList.toggle("active", l.dataset.from === name || l.dataset.to === name);
    });
    allNodes.forEach((n) => {
      n.classList.toggle("active", n.dataset.coll === name);
      n.classList.toggle("dim", !connected.has(n.dataset.coll));
    });
  }

  allNodes.forEach((el) => {
    el.addEventListener("mouseenter", () => highlightNode(el.dataset.coll));
    el.addEventListener("mouseleave", () => highlightNode(null));
    el.addEventListener("click", () => onSelectCollection(el.dataset.coll));
  });
  container.querySelectorAll(".er-jump").forEach((el) => {
    el.addEventListener("click", () => onSelectCollection(el.dataset.coll));
  });
  return container;
}

/* Field Schema Inspector Panel for the active collection */
export function renderFieldSchemaTable(spec, onJumpCollection) {
  const wrap = document.createElement("div");
  wrap.className = "panel";
  wrap.innerHTML = `
    <div class="panel-head">
      <h4>Inferred Schema — ${esc(spec.name)} (${spec.fields.length} fields)</h4>
      <span class="small muted">Primary key: <code>${esc(spec.id_field)}</code> · Default view: <strong>${esc(spec.default_view)}</strong></span>
    </div>
    <div class="panel-body tight">
      <table class="data-table">
        <thead>
          <tr><th>Field</th><th>Inferred Kind</th><th>Wire Types</th><th>Relation / Notes</th><th>Samples</th></tr>
        </thead>
        <tbody>
          ${spec.fields
            .map(
              (f) => `
            <tr>
              <td class="mono small">${esc(f.key)}${f.nullable ? ' <span class="muted">?</span>' : ""}</td>
              <td><span class="chip ${f.kind === "fk" ? "info" : f.kind === "blob" ? "mcp" : ""}">${esc(f.kind)}</span></td>
              <td class="mono small muted">${esc(f.types.join(" | "))}</td>
              <td>
                ${f.target_collection ? `<button type="button" class="chip link schema-jump" data-coll="${esc(f.target_collection)}">${icons.link}<span>${esc(f.target_collection)}</span></button>` : ""}
                ${f.is_blob ? '<span class="chip info">BlobStore sha256</span>' : ""}
                ${f.internal ? '<span class="chip">internal</span>' : ""}
              </td>
              <td class="small muted mono">${esc((f.sample_values || []).slice(0, 3).join(", "))}</td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>
  `;
  wrap.querySelectorAll(".schema-jump").forEach((b) => {
    b.addEventListener("click", () => onJumpCollection(b.dataset.coll));
  });
  return wrap;
}

/* Procedural Record Form (Create or Edit) derived from CollectionSpec */
export function buildProceduralRecordForm({ providerName, spec, initialKey = null, initialRecord = null, onSaved, onCancel }) {
  const isEdit = initialRecord !== null;
  const recordObj = isEdit ? structuredClone(initialRecord) : {};
  let mode = "form";

  const root = document.createElement("div");
  const editableFields = (spec.fields || []).filter((f) => !f.internal);

  function render() {
    root.innerHTML = `
      <div class="btn-row" style="margin-bottom:12px">
        <div class="segmented">
          <button type="button" class="seg-btn ${mode === "form" ? "active" : ""}" data-m="form">Structured form</button>
          <button type="button" class="seg-btn ${mode === "json" ? "active" : ""}" data-m="json">Raw JSON</button>
        </div>
        <span class="small muted" style="margin-left:auto">${isEdit ? `Key: ${esc(initialKey)}` : `Collection: ${esc(spec.name)}`}</span>
      </div>
      <form id="procRecordForm" class="form-grid">
        ${
          mode === "form"
            ? (!isEdit
                ? `<div class="form-field">
                    <label>Store Key (optional — defaults to <code>${esc(spec.id_field)}</code>)</label>
                    <input type="text" name="__store_key" placeholder="Auto-generated if left blank">
                  </div>`
                : "") +
              editableFields
                .slice(0, 32)
                .map((f) => {
                  const val = recordObj[f.key];
                  if (f.kind === "boolean") {
                    return `<div class="form-field">
                      <label><input type="checkbox" data-field="${esc(f.key)}" data-kind="boolean" ${val ? "checked" : ""}> ${esc(f.label)} <span class="mono muted small">(${esc(f.key)})</span></label>
                    </div>`;
                  }
                  if ((f.kind === "status" || f.kind === "enum") && f.sample_values && f.sample_values.length) {
                    const opts = Array.from(new Set([...f.sample_values, ...(val ? [String(val)] : [])]));
                    return `<div class="form-field">
                      <label>${esc(f.label)} <span class="mono muted small">(${esc(f.key)})</span></label>
                      <select data-field="${esc(f.key)}" data-kind="string">
                        <option value="">(unset)</option>
                        ${opts.map((o) => `<option value="${esc(o)}" ${String(val ?? "") === String(o) ? "selected" : ""}>${esc(o)}</option>`).join("")}
                      </select>
                    </div>`;
                  }
                  if (f.kind === "object" || f.kind === "array") {
                    const str = val !== undefined ? JSON.stringify(val, null, 2) : f.kind === "array" ? "[]" : "{}";
                    return `<div class="form-field">
                      <label>${esc(f.label)} <span class="mono muted small">(${esc(f.key)} · JSON ${esc(f.kind)})</span></label>
                      <textarea rows="3" data-field="${esc(f.key)}" data-kind="json">${esc(str)}</textarea>
                    </div>`;
                  }
                  if (f.kind === "longtext") {
                    return `<div class="form-field">
                      <label>${esc(f.label)} <span class="mono muted small">(${esc(f.key)})</span></label>
                      <textarea rows="3" data-field="${esc(f.key)}" data-kind="string">${esc(val ?? "")}</textarea>
                    </div>`;
                  }
                  if (f.kind === "number" || f.kind === "currency") {
                    return `<div class="form-field">
                      <label>${esc(f.label)} <span class="mono muted small">(${esc(f.key)})</span></label>
                      <input type="number" step="any" data-field="${esc(f.key)}" data-kind="number" value="${val !== null && val !== undefined ? esc(val) : ""}">
                    </div>`;
                  }
                  return `<div class="form-field">
                    <label>${esc(f.label)} <span class="mono muted small">(${esc(f.key)}${f.target_collection ? ` → ${esc(f.target_collection)}` : ""})</span></label>
                    <input type="text" data-field="${esc(f.key)}" data-kind="string" value="${esc(val ?? "")}" placeholder="${esc((f.sample_values || [])[0] || "")}">
                  </div>`;
                })
                .join("")
            : `<div class="form-field">
                <label>Record JSON</label>
                <textarea rows="18" id="rawRecordJson">${esc(JSON.stringify(recordObj, null, 2))}</textarea>
              </div>`
        }
        <div class="btn-row" style="padding-top:6px">
          <button type="submit" class="btn primary">${isEdit ? "Save changes" : "Create record"}</button>
          <button type="button" class="btn" id="cancelFormBtn">Cancel</button>
        </div>
      </form>
    `;

    root.querySelectorAll(".seg-btn[data-m]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (mode === "form") syncFromForm();
        else syncFromJson();
        mode = btn.dataset.m;
        render();
      });
    });

    root.querySelector("#cancelFormBtn").addEventListener("click", () => onCancel && onCancel());

    root.querySelector("#procRecordForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        if (mode === "form") syncFromForm();
        else syncFromJson();
        const keyInput = root.querySelector('input[name="__store_key"]');
        const explicitKey = isEdit ? initialKey : keyInput ? keyInput.value.trim() || null : null;
        const res = await apiJson(
          `/_emulator/ui/api/providers/${encodeURIComponent(providerName)}/collections/${encodeURIComponent(spec.name)}/record`,
          "PUT",
          { key: explicitKey, record: recordObj }
        );
        toast(isEdit ? "Record updated" : "Record created", "ok");
        onSaved && onSaved(res);
      } catch (err) {
        toast(`Save failed: ${err.message}`, "err");
      }
    });
  }

  function syncFromForm() {
    root.querySelectorAll("[data-field]").forEach((el) => {
      const k = el.dataset.field;
      const kind = el.dataset.kind;
      if (kind === "boolean") {
        recordObj[k] = el.checked;
      } else if (kind === "number") {
        if (el.value === "") delete recordObj[k];
        else recordObj[k] = Number(el.value);
      } else if (kind === "json") {
        if (el.value.trim()) {
          recordObj[k] = JSON.parse(el.value);
        }
      } else {
        if (el.value === "" && !(k in recordObj)) return;
        recordObj[k] = el.value;
      }
    });
  }

  function syncFromJson() {
    const raw = root.querySelector("#rawRecordJson");
    if (!raw) return;
    const parsed = JSON.parse(raw.value);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("Record must be a JSON object");
    }
    for (const k of Object.keys(recordObj)) delete recordObj[k];
    Object.assign(recordObj, parsed);
  }

  render();
  return root;
}

/* Top-level procedural Data Explorer tab for one provider */
export async function renderProceduralDataTab(container, blueprint, state, callbacks) {
  const providerName = blueprint.provider.name;
  const dm = blueprint.data_model;
  const publicColls = dm.collections.filter((c) => !c.internal);
  const internalColls = dm.collections.filter((c) => c.internal);

  if (!state.collection || (state.collection !== "__schema__" && state.collection !== "__meta__" && !dm.collections.some((c) => c.name === state.collection))) {
    state.collection = (publicColls[0] && publicColls[0].name) || (internalColls[0] && internalColls[0].name) || "__schema__";
    state.viewMode = null;
    state.q = "";
    state.filters = {};
    state.sort = null;
    state.dir = "asc";
    state.offset = 0;
  }

  container.innerHTML = `
    <div class="data-split">
      <div class="coll-rail">
        <div class="coll-rail-head">
          <span>Collections (${publicColls.length})</span>
          <span class="small muted">${dm.blobs_count ? `${dm.blobs_count} blobs` : ""}</span>
        </div>
        <div class="coll-list" id="collRailList">
          ${publicColls
            .map(
              (c) => `
            <button type="button" class="coll-btn ${state.collection === c.name ? "active" : ""}" data-coll="${esc(c.name)}">
              <span class="coll-btn-left">${viewIcon(c.default_view)}<span class="coll-btn-name">${esc(c.name)}</span></span>
              <span class="count-pill">${formatNumber(c.count)}</span>
            </button>`
            )
            .join("")}
          <div class="coll-divider"></div>
          <button type="button" class="coll-btn ${state.collection === "__schema__" ? "active" : ""}" data-coll="__schema__">
            <span class="coll-btn-left">${icons.graph}<span class="coll-btn-name">Schema &amp; ER Map</span></span>
            <span class="count-pill">${dm.relations.length}</span>
          </button>
          <button type="button" class="coll-btn ${state.collection === "__meta__" ? "active" : ""}" data-coll="__meta__">
            <span class="coll-btn-left">${icons.layers}<span class="coll-btn-name">store.meta</span></span>
            <span class="count-pill">${Object.keys(dm.meta || {}).length}</span>
          </button>
          ${
            internalColls.length
              ? `<div class="coll-divider"></div>
                 <div class="small muted" style="padding:4px 8px;font-weight:600">Internal (${internalColls.length})</div>
                 ${internalColls
                   .map(
                     (c) => `
                   <button type="button" class="coll-btn ${state.collection === c.name ? "active" : ""}" data-coll="${esc(c.name)}">
                     <span class="coll-btn-left">${icons.key}<span class="coll-btn-name">${esc(c.name)}</span></span>
                     <span class="count-pill">${formatNumber(c.count)}</span>
                   </button>`
                   )
                   .join("")}`
              : ""
          }
        </div>
      </div>
      <div class="coll-main" id="collMainPane">
        <div class="skeleton-block"></div>
      </div>
    </div>
  `;

  container.querySelectorAll("#collRailList .coll-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.collection = btn.dataset.coll;
      state.viewMode = null;
      state.q = "";
      state.filters = {};
      state.sort = null;
      state.dir = "asc";
      state.offset = 0;
      state.showSchema = false;
      callbacks.onHashSync && callbacks.onHashSync();
      renderProceduralDataTab(container, blueprint, state, callbacks);
    });
  });

  const pane = container.querySelector("#collMainPane");

  if (state.collection === "__schema__") {
    pane.innerHTML = "";
    pane.appendChild(
      renderSchemaMap(dm, (targetColl) => {
        state.collection = targetColl;
        state.viewMode = null;
        state.offset = 0;
        renderProceduralDataTab(container, blueprint, state, callbacks);
      })
    );
    return;
  }

  if (state.collection === "__meta__") {
    const metaKeys = Object.keys(dm.meta || {});
    pane.innerHTML = metaKeys.length
      ? `<div class="panel">
           <div class="panel-head"><h3>store.meta scalars &amp; indexes (${metaKeys.length})</h3></div>
           <div class="panel-body tight"><pre class="code-block" style="border:0;border-radius:0">${esc(JSON.stringify(dm.meta, null, 2))}</pre></div>
         </div>`
      : `<div class="panel"><div class="empty-hint">No entries in <code>ctx.store.meta</code> for ${esc(providerName)}.</div></div>`;
    return;
  }

  // Fetch live collection data
  const params = new URLSearchParams();
  if (state.q) params.set("q", state.q);
  if (state.filters && Object.keys(state.filters).length) params.set("filters", JSON.stringify(state.filters));
  if (state.sort) {
    params.set("sort", state.sort);
    params.set("dir", state.dir || "asc");
  }
  params.set("offset", String(state.offset || 0));
  params.set("limit", state.viewMode === "board" || state.viewMode === "tree" ? "200" : "80");

  let data;
  try {
    data = await api(
      `/_emulator/ui/api/providers/${encodeURIComponent(providerName)}/collections/${encodeURIComponent(state.collection)}?${params}`
    );
  } catch (err) {
    pane.innerHTML = `<div class="panel"><div class="empty-hint">Failed to load collection: ${esc(err.message)}</div></div>`;
    return;
  }

  const spec = data.spec;
  const activeView = state.viewMode && spec.supported_views.includes(state.viewMode) ? state.viewMode : spec.default_view;
  state.viewMode = activeView;

  const viewLabels = { table: "Table", board: "Board", tree: "Tree", timeline: "Timeline", directory: "Cards", json: "JSON" };

  pane.innerHTML = `
    <div class="view-toolbar">
      <strong style="font-size:14px">${esc(spec.name)}</strong>
      <span class="count-pill">${formatNumber(data.filtered)}${data.filtered !== data.total ? ` / ${formatNumber(data.total)}` : ""}</span>
      <div class="segmented" role="tablist" aria-label="View mode">
        ${spec.supported_views
          .map(
            (v) =>
              `<button type="button" class="seg-btn ${activeView === v ? "active" : ""}" data-view="${v}" title="Switch to ${viewLabels[v] || v} view">${viewIcon(v)}<span>${viewLabels[v] || v}</span></button>`
          )
          .join("")}
      </div>
      <div class="input-with-icon" style="flex:1;min-width:170px;max-width:290px">
        <span class="input-icon">${icons.search}</span>
        <input type="search" id="collSearchInput" value="${esc(state.q || "")}" placeholder="Search ${esc(spec.name)}…">
      </div>
      <button type="button" class="btn sm ${state.showSchema ? "primary" : ""}" id="toggleSchemaBtn">${icons.layers}<span>Schema</span></button>
      <button type="button" class="btn sm primary" id="newRecordBtn">${icons.plus}<span>New record</span></button>
    </div>
    ${
      spec.facets && spec.facets.length
        ? `<div class="facet-bar">
            ${spec.facets
              .map(
                (facet) => `
              <div class="facet-group">
                <span class="facet-label">${esc(facet.label)}:</span>
                ${facet.values
                  .slice(0, 7)
                  .map((fv) => {
                    const active = state.filters[facet.key] === String(fv.value);
                    return `<button type="button" class="facet-chip ${active ? "active" : ""}" data-fkey="${esc(facet.key)}" data-fval="${esc(fv.value)}">${esc(fv.value)} <span class="num" style="opacity:.7">${fv.count}</span></button>`;
                  })
                  .join("")}
              </div>`
              )
              .join("")}
            ${
              Object.keys(state.filters).length
                ? `<button type="button" class="btn sm ghost" id="clearFacetsBtn">Clear filters</button>`
                : ""
            }
          </div>`
        : ""
    }
    <div id="schemaInlineSlot"></div>
    <div id="collectionViewSlot"></div>
  `;

  if (state.showSchema) {
    pane.querySelector("#schemaInlineSlot").appendChild(
      renderFieldSchemaTable(spec, (targetColl) => {
        state.collection = targetColl;
        state.viewMode = null;
        state.offset = 0;
        renderProceduralDataTab(container, blueprint, state, callbacks);
      })
    );
  }

  const slot = pane.querySelector("#collectionViewSlot");
  if (activeView === "board") slot.innerHTML = renderBoardView(data, state);
  else if (activeView === "tree") slot.innerHTML = renderTreeView(data);
  else if (activeView === "timeline") slot.innerHTML = renderTimelineView(data);
  else if (activeView === "directory") slot.innerHTML = renderDirectoryView(data);
  else if (activeView === "json") slot.innerHTML = renderJsonView(data);
  else slot.innerHTML = renderTableView(data, state);

  // Wire toolbar interactions
  pane.querySelectorAll(".seg-btn[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.viewMode = btn.dataset.view;
      state.offset = 0;
      renderProceduralDataTab(container, blueprint, state, callbacks);
    });
  });

  let searchTimer = null;
  const searchEl = pane.querySelector("#collSearchInput");
  searchEl.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.q = searchEl.value;
      state.offset = 0;
      renderProceduralDataTab(container, blueprint, state, callbacks);
    }, 220);
  });

  pane.querySelectorAll(".facet-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const k = chip.dataset.fkey;
      const v = chip.dataset.fval;
      if (state.filters[k] === v) delete state.filters[k];
      else state.filters[k] = v;
      state.offset = 0;
      renderProceduralDataTab(container, blueprint, state, callbacks);
    });
  });

  const clearBtn = pane.querySelector("#clearFacetsBtn");
  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      state.filters = {};
      state.offset = 0;
      renderProceduralDataTab(container, blueprint, state, callbacks);
    });
  }

  pane.querySelector("#toggleSchemaBtn").addEventListener("click", () => {
    state.showSchema = !state.showSchema;
    renderProceduralDataTab(container, blueprint, state, callbacks);
  });

  pane.querySelector("#newRecordBtn").addEventListener("click", () => {
    callbacks.onCreateRecord && callbacks.onCreateRecord(spec);
  });

  const boardGroupSel = slot.querySelector("#boardGroupSelect");
  if (boardGroupSel) {
    boardGroupSel.addEventListener("change", () => {
      state.groupBy = boardGroupSel.value;
      renderProceduralDataTab(container, blueprint, state, callbacks);
    });
  }

  slot.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const k = th.dataset.sort;
      if (state.sort === k) state.dir = state.dir === "asc" ? "desc" : "asc";
      else {
        state.sort = k;
        state.dir = "asc";
      }
      renderProceduralDataTab(container, blueprint, state, callbacks);
    });
  });

  slot.querySelectorAll(".fk-jump").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      callbacks.onOpenRecord(providerName, btn.dataset.coll, btn.dataset.key);
    });
  });

  slot.querySelectorAll(".rec-open").forEach((el) => {
    el.addEventListener("click", () => {
      callbacks.onOpenRecord(providerName, spec.name, el.dataset.key);
    });
  });

  const copyBtn = slot.querySelector("#copyJsonBtn");
  if (copyBtn) {
    copyBtn.addEventListener("click", () => {
      copyText(JSON.stringify(data.items.map((i) => i.record), null, 2), "Copied records JSON");
    });
  }

  const prevBtn = slot.querySelector("#pagePrev");
  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      state.offset = Math.max(0, (state.offset || 0) - data.limit);
      renderProceduralDataTab(container, blueprint, state, callbacks);
    });
  }
  const nextBtn = slot.querySelector("#pageNext");
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      state.offset = (state.offset || 0) + data.limit;
      renderProceduralDataTab(container, blueprint, state, callbacks);
    });
  }
}
