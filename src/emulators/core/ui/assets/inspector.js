/* Slide-over Inspector Drawer:
 * - Procedural Record Inspector (properties, outbound FK chips, inbound backlinks, World links,
 *   inline Blob previewer, Edit form / JSON editor, Delete)
 * - Read-only Python Source Viewer (for clicking route/action file:line)
 * - Request / Webhook JSON Inspector
 */

import { BASE, api, copyText, esc, formatBytes, formatDate, statusTone, summarizeScalar, toast } from "./api.js";
import { icons } from "./icons.js";
import { buildProceduralRecordForm } from "./procedural.js";

export function closeDrawer() {
  document.getElementById("drawer").classList.add("hidden");
  document.getElementById("drawerBackdrop").classList.add("hidden");
  document.getElementById("drawerBody").innerHTML = "";
}

function openDrawerShell(title, subtitle = "", actionsHtml = "") {
  const drawer = document.getElementById("drawer");
  const backdrop = document.getElementById("drawerBackdrop");
  document.getElementById("drawerTitle").textContent = title;
  document.getElementById("drawerSubtitle").textContent = subtitle;
  document.getElementById("drawerActions").innerHTML = actionsHtml;
  drawer.classList.remove("hidden");
  backdrop.classList.remove("hidden");
  return document.getElementById("drawerBody");
}

export async function openRecordInspector({ providerName, collection, key, onOpenRecord, onTraceEntity, onMutated }) {
  const body = openDrawerShell(`${collection} / ${key}`, `${providerName} · loading…`);
  body.innerHTML = `<div class="skeleton-block"></div><div class="skeleton-block short"></div>`;

  let detail;
  try {
    detail = await api(
      `/_emulator/ui/api/providers/${encodeURIComponent(providerName)}/collections/${encodeURIComponent(collection)}/record?key=${encodeURIComponent(key)}`
    );
  } catch (err) {
    body.innerHTML = `<div class="empty-hint">Could not load record: ${esc(err.message)}</div>`;
    return;
  }

  let tab = "overview";

  function renderDetail() {
    document.getElementById("drawerTitle").textContent = detail.title || detail.key;
    document.getElementById("drawerSubtitle").textContent = `${providerName} / ${detail.collection} · key ${detail.key}`;
    document.getElementById("drawerActions").innerHTML = `
      <button type="button" class="btn sm" id="drawerCopyBtn" title="Copy record JSON">${icons.copy}<span>JSON</span></button>
      <button type="button" class="btn sm danger-outline" id="drawerDeleteBtn" title="Delete record">${icons.trash}</button>
    `;

    document.getElementById("drawerCopyBtn").onclick = () => copyText(JSON.stringify(detail.record, null, 2), "Copied record JSON");
    document.getElementById("drawerDeleteBtn").onclick = async () => {
      if (!confirm(`Delete record "${detail.key}" from ${providerName}.${detail.collection}?`)) return;
      try {
        await api(
          `/_emulator/ui/api/providers/${encodeURIComponent(providerName)}/collections/${encodeURIComponent(detail.collection)}/record?key=${encodeURIComponent(detail.key)}`,
          { method: "DELETE" }
        );
        toast("Record deleted", "ok");
        closeDrawer();
        onMutated && onMutated();
      } catch (err) {
        toast(`Delete failed: ${err.message}`, "err");
      }
    };

    const rec = detail.record && typeof detail.record === "object" ? detail.record : {};
    const outMap = new Map();
    for (const l of detail.links_out || []) {
      if (!outMap.has(l.field)) outMap.set(l.field, []);
      outMap.get(l.field).push(l);
    }

    body.innerHTML = `
      <div class="segmented" style="margin-bottom:14px">
        <button type="button" class="seg-btn ${tab === "overview" ? "active" : ""}" data-dt="overview">Inspector</button>
        <button type="button" class="seg-btn ${tab === "edit" ? "active" : ""}" data-dt="edit">${icons.edit}<span>Edit</span></button>
        <button type="button" class="seg-btn ${tab === "json" ? "active" : ""}" data-dt="json">${icons.json}<span>Raw JSON</span></button>
      </div>
      <div id="drawerTabSlot"></div>
    `;

    body.querySelectorAll(".seg-btn[data-dt]").forEach((btn) => {
      btn.addEventListener("click", () => {
        tab = btn.dataset.dt;
        renderDetail();
      });
    });

    const slot = body.querySelector("#drawerTabSlot");

    if (tab === "edit") {
      slot.appendChild(
        buildProceduralRecordForm({
          providerName,
          spec: detail.spec || { name: detail.collection, id_field: "id", fields: [] },
          initialKey: detail.key,
          initialRecord: detail.record,
          onSaved: () => {
            onMutated && onMutated();
            openRecordInspector({ providerName, collection, key, onOpenRecord, onTraceEntity, onMutated });
          },
          onCancel: () => {
            tab = "overview";
            renderDetail();
          },
        })
      );
      return;
    }

    if (tab === "json") {
      slot.innerHTML = `<pre class="code-block">${esc(JSON.stringify(detail.record, null, 2))}</pre>`;
      return;
    }

    // Overview tab: Blobs + World links + Properties + Outbound/Inbound Relations
    const parts = [];

    if (detail.world_links && detail.world_links.length) {
      parts.push(`
        <div class="panel">
          <div class="panel-head"><h4>Linked World Entities</h4></div>
          <div class="panel-body">
            <div class="btn-row">
              ${detail.world_links
                .map(
                  (wl) =>
                    `<button type="button" class="chip link trace-world" data-q="${esc(wl.subtitle && wl.subtitle.includes("@") ? wl.subtitle : wl.title)}">${icons.globe}<span>${esc(wl.section)}: ${esc(wl.title)}</span></button>`
                )
                .join("")}
            </div>
          </div>
        </div>
      `);
    }

    if (detail.blobs && detail.blobs.length) {
      parts.push(
        detail.blobs
          .map((b, idx) => {
            const url = `${BASE}/_emulator/ui/api/providers/${encodeURIComponent(providerName)}/blobs/${encodeURIComponent(b.sha256)}`;
            let preview = `<a class="btn sm" href="${url}?download=1" target="_blank">${icons.download}<span>Download (${formatBytes(b.size)})</span></a>`;
            if (b.preview_kind === "image") {
              preview = `<img src="${url}" alt="Blob preview">`;
            } else if (b.preview_kind === "pdf") {
              preview = `<iframe src="${url}" title="PDF preview"></iframe>`;
            } else if (b.preview_kind === "audio") {
              preview = `<audio controls src="${url}"></audio>`;
            } else if (b.preview_kind === "video") {
              preview = `<video controls src="${url}"></video>`;
            } else if (b.preview_kind === "text") {
              preview = `<pre class="code-block" id="blobText-${idx}">Loading text preview…</pre>`;
            }
            return `
              <div class="blob-box">
                <div class="blob-head">
                  <span><strong>${esc(b.field)}</strong> · <span class="mono">${esc(b.media_type)}</span> · ${formatBytes(b.size)}</span>
                  <a class="btn sm" href="${url}?download=1">${icons.download}<span>Download</span></a>
                </div>
                <div class="blob-preview">${preview}</div>
              </div>`;
          })
          .join("")
      );
    }

    // Properties KV table
    const fieldSpecs = new Map(((detail.spec && detail.spec.fields) || []).map((f) => [f.key, f]));
    const rows = Object.entries(rec)
      .map(([k, v]) => {
        const fspec = fieldSpecs.get(k);
        const fks = outMap.get(k);
        let rendered;
        if (fks && fks.length) {
          rendered = fks
            .map(
              (l) =>
                `<button type="button" class="chip link drawer-fk" data-coll="${esc(l.target_collection)}" data-key="${esc(l.target_key)}">${icons.link}<span>${esc(l.target_collection)}: ${esc(l.target_title)}</span></button>`
            )
            .join(" ");
        } else if (v === null || v === undefined) {
          rendered = '<span class="muted">null</span>';
        } else if (typeof v === "boolean") {
          rendered = `<span class="status-pill ${v ? "ok" : "err"}">${v}</span>`;
        } else if (fspec && fspec.kind === "datetime") {
          rendered = `<span class="mono">${esc(formatDate(v))}</span> <span class="muted small">(${esc(String(v))})</span>`;
        } else if (fspec && (fspec.kind === "status" || fspec.kind === "enum")) {
          rendered = `<span class="status-pill ${statusTone(v)}">${esc(summarizeScalar(v))}</span>`;
        } else if (typeof v === "object") {
          rendered = `<pre class="code-block" style="max-height:180px;padding:7px 9px">${esc(JSON.stringify(v, null, 2))}</pre>`;
        } else {
          rendered = `<span style="white-space:pre-wrap">${esc(String(v))}</span>`;
        }
        return `<tr><td class="kv-key">${esc(k)}</td><td class="kv-val">${rendered}</td></tr>`;
      })
      .join("");

    parts.push(`
      <div class="panel">
        <div class="panel-head"><h4>Fields (${Object.keys(rec).length})</h4></div>
        <div class="panel-body tight"><table class="kv-table">${rows}</table></div>
      </div>
    `);

    // Inbound backlinks
    if (detail.links_in && detail.links_in.length) {
      parts.push(`
        <div class="panel">
          <div class="panel-head"><h4>Referenced By (${detail.links_in.reduce((a, b) => a + b.count, 0)} records)</h4></div>
          <div class="panel-body">
            ${detail.links_in
              .map(
                (grp) => `
              <div style="margin-bottom:10px">
                <div class="small muted" style="margin-bottom:4px"><strong>${esc(grp.source_collection)}</strong>.<code>${esc(grp.field)}</code> (${grp.count})</div>
                <div class="btn-row">
                  ${grp.records
                    .slice(0, 12)
                    .map(
                      (r) =>
                        `<button type="button" class="chip link drawer-fk" data-coll="${esc(grp.source_collection)}" data-key="${esc(r.key)}">${icons.link}<span>${esc(r.title)}</span></button>`
                    )
                    .join("")}
                </div>
              </div>`
              )
              .join("")}
          </div>
        </div>
      `);
    }

    slot.innerHTML = parts.join("");

    // Load any inline text blobs
    (detail.blobs || []).forEach(async (b, idx) => {
      if (b.preview_kind !== "text") return;
      const el = slot.querySelector(`#blobText-${idx}`);
      if (!el) return;
      try {
        const resp = await fetch(`${BASE}/_emulator/ui/api/providers/${encodeURIComponent(providerName)}/blobs/${encodeURIComponent(b.sha256)}`);
        const text = await resp.text();
        el.textContent = text.slice(0, 16000) + (text.length > 16000 ? "\n… (truncated)" : "");
      } catch (err) {
        el.textContent = `Could not load preview: ${err.message}`;
      }
    });

    slot.querySelectorAll(".drawer-fk").forEach((btn) => {
      btn.addEventListener("click", () => {
        onOpenRecord(providerName, btn.dataset.coll, btn.dataset.key);
      });
    });

    slot.querySelectorAll(".trace-world").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeDrawer();
        onTraceEntity && onTraceEntity(btn.dataset.q);
      });
    });
  }

  renderDetail();
}

export function openCreateRecordDrawer({ providerName, spec, onCreated }) {
  const body = openDrawerShell(`New ${spec.name} record`, `${providerName} · procedural form`);
  body.innerHTML = "";
  body.appendChild(
    buildProceduralRecordForm({
      providerName,
      spec,
      onSaved: (res) => {
        closeDrawer();
        onCreated && onCreated(res);
      },
      onCancel: closeDrawer,
    })
  );
}

export async function openSourceViewer(relFile, line = 1) {
  const body = openDrawerShell(relFile, `Line ${line} · read-only implementation view`);
  body.innerHTML = `<div class="skeleton-block"></div>`;
  try {
    const data = await api(`/_emulator/ui/api/source?file=${encodeURIComponent(relFile)}&line=${line}&context=65`);
    document.getElementById("drawerSubtitle").textContent = `${data.file} · lines ${data.start_line}–${data.end_line} of ${data.total_lines}`;
    body.innerHTML = `
      <div class="panel">
        <div class="panel-body tight" style="overflow:auto">
          <table class="source-table">
            <tbody>
              ${data.lines
                .map(
                  (l) => `
                <tr class="${l.num === data.focus_line ? "focus-line" : ""}">
                  <td class="ln">${l.num}</td>
                  <td class="code-line">${esc(l.text)}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  } catch (err) {
    body.innerHTML = `<div class="empty-hint">Could not load source: ${esc(err.message)}</div>`;
  }
}

export function openJsonDrawer(title, subtitle, obj, actions = []) {
  const body = openDrawerShell(title, subtitle);
  const actionsWrap = document.getElementById("drawerActions");
  actionsWrap.innerHTML = `<button type="button" class="btn sm" id="drawerCopyRaw">${icons.copy}<span>Copy</span></button>`;
  document.getElementById("drawerCopyRaw").onclick = () => copyText(JSON.stringify(obj, null, 2), "Copied JSON");
  for (const act of actions) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `btn sm ${act.primary ? "primary" : ""}`;
    b.textContent = act.label;
    b.onclick = () => act.onClick();
    actionsWrap.appendChild(b);
  }
  body.innerHTML = `<pre class="code-block" style="max-height:none">${esc(JSON.stringify(obj, null, 2))}</pre>`;
}
