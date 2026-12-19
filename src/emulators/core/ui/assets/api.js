/* HTTP API client and safe formatting helpers for Emulators Workbench. */

export const BASE = location.pathname.replace(/\/_emulator\/ui\/?$/, "");

export function esc(val) {
  return String(val ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[c]));
}

export async function api(path, opts = {}) {
  const resp = await fetch(BASE + path, opts);
  const text = await resp.text();
  let data = text;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!resp.ok) {
    const msg =
      (data && typeof data === "object" && (data.error?.message || data.error || data.detail || data.message)) ||
      `HTTP ${resp.status}`;
    const err = new Error(String(msg));
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

export async function apiJson(path, method, body) {
  return api(path, {
    method,
    headers: { "content-type": "application/json" },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
}

export function toast(message, tone = "") {
  const stack = document.getElementById("toasts");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = `toast ${tone}`;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

export function formatNumber(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  return Number(n).toLocaleString();
}

export function formatBytes(bytes) {
  if (bytes === null || bytes === undefined) return "—";
  const b = Number(bytes);
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatDate(val) {
  if (val === null || val === undefined || val === "") return "—";
  let d = null;
  if (typeof val === "number") {
    d = new Date(val > 1e11 ? val : val * 1000);
  } else if (typeof val === "string") {
    if (/^\d{10}(?:\.\d+)?$/.test(val)) {
      d = new Date(Number(val) * 1000);
    } else if (/^\d{4}-\d{2}-\d{2}/.test(val)) {
      d = new Date(val);
    }
  }
  if (!d || Number.isNaN(d.getTime())) return String(val);
  const iso = d.toISOString();
  if (typeof val === "string" && /^\d{4}-\d{2}-\d{2}$/.test(val)) return val;
  return `${iso.slice(0, 10)} ${iso.slice(11, 19)}`;
}

export function statusTone(val) {
  const s = String(val ?? "").toLowerCase();
  if (/(^|_)(ok|open|active|paid|succeeded|completed|delivered|verified|approved|resolved|healthy|merged|running|accepted|true|public|live|won|published|enabled|final|acceptable)($|_)/.test(s)) {
    return "ok";
  }
  if (/(^|_)(pending|draft|in_progress|working|processing|queued|trialing|partial|paused|scheduled|medium|warm|stat|high|in_lab|received|tentative|on_hold)($|_)/.test(s)) {
    return "warn";
  }
  if (/(^|_)(failed|error|closed|canceled|cancelled|overdue|void|rejected|critical|urgent|declined|past_due|disputed|revoked|false|deleted|suspended|expired|inactive|departed|escalated)($|_)/.test(s)) {
    return "err";
  }
  return "info";
}

export function httpStatusClass(code) {
  const n = Number(code);
  if (n >= 200 && n < 300) return "ok";
  if (n >= 300 && n < 400) return "info";
  if (n >= 400 && n < 500) return "warn";
  if (n >= 500) return "err";
  return "";
}

export function methodTag(method) {
  const m = String(method || "GET").toUpperCase();
  const known = ["GET", "POST", "PUT", "PATCH", "DELETE", "WS"].includes(m) ? m : "OTHER";
  return `<span class="method-tag method-${known}">${esc(m)}</span>`;
}

export function copyText(text, label = "Copied to clipboard") {
  if (navigator.clipboard) {
    navigator.clipboard.writeText(text).then(() => toast(label, "ok")).catch(() => toast("Copy failed", "err"));
  }
}

export function summarizeScalar(val) {
  if (val === null || val === undefined) return "";
  if (typeof val === "string") return val;
  if (typeof val === "number" || typeof val === "boolean") return String(val);
  if (Array.isArray(val)) {
    if (!val.length) return "[]";
    if (val.every((x) => typeof x === "string" || typeof x === "number")) {
      return val.slice(0, 4).join(", ") + (val.length > 4 ? ` (+${val.length - 4})` : "");
    }
    return `[${val.length} items]`;
  }
  if (typeof val === "object") {
    for (const k of ["plain_text", "name", "Name", "displayName", "title", "email", "value", "reference", "id"]) {
      if (typeof val[k] === "string" && val[k]) return val[k];
    }
    const keys = Object.keys(val);
    return `{${keys.slice(0, 3).join(", ")}${keys.length > 3 ? ", …" : ""}}`;
  }
  return String(val);
}

/* Lightweight safe Markdown renderer for docs/providers/<name>.md */
export function renderMarkdown(md) {
  if (!md) return '<p class="muted">No provider documentation file available.</p>';
  const lines = md.replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let i = 0;

  const inline = (s) => {
    let t = esc(s);
    t = t.replace(/`([^`]+)`/g, "<code>$1</code>");
    t = t.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    t = t.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    t = t.replace(/\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    t = t.replace(/\[([^\]]+)\]\(([^)]+)\)/g, "<span>$1</span>");
    return t;
  };

  while (i < lines.length) {
    const line = lines[i];
    if (line.startsWith("```")) {
      const code = [];
      i++;
      while (i < lines.length && !lines[i].startsWith("```")) {
        code.push(lines[i]);
        i++;
      }
      i++;
      out.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`);
      continue;
    }
    if (/^#{1,4}\s+/.test(line)) {
      const level = line.match(/^#+/)[0].length;
      out.push(`<h${level}>${inline(line.slice(level).trim())}</h${level}>`);
      i++;
      continue;
    }
    if (/^---+$/.test(line.trim())) {
      out.push("<hr>");
      i++;
      continue;
    }
    if (line.startsWith("|") && i + 1 < lines.length && /^\|[\s:|-]+\|$/.test(lines[i + 1].trim())) {
      const header = line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].startsWith("|")) {
        rows.push(lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
        i++;
      }
      out.push(
        `<table><thead><tr>${header.map((h) => `<th>${inline(h)}</th>`).join("")}</tr></thead><tbody>${rows
          .map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`)
          .join("")}</tbody></table>`
      );
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ""));
        i++;
      }
      out.push(`<ul>${items.map((it) => `<li>${inline(it)}</li>`).join("")}</ul>`);
      continue;
    }
    if (!line.trim()) {
      i++;
      continue;
    }
    const para = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].startsWith("#") &&
      !lines[i].startsWith("```") &&
      !lines[i].startsWith("|") &&
      !/^\s*[-*]\s+/.test(lines[i])
    ) {
      para.push(lines[i]);
      i++;
    }
    out.push(`<p>${inline(para.join(" "))}</p>`);
  }
  return `<div class="md-prose">${out.join("")}</div>`;
}
