// Shared by the home page and the tool pages: staging uploads, file chips,
// option fields, data tables, following a background run, and carrying files
// from one page to the next (so nothing is uploaded twice).
"use strict";

const U = (() => {
  const PAGE = JSON.parse(document.getElementById("page-data").textContent);
  const PREVIEW_EXTS = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "ico"]);

  const $ = (sel, root = document) => root.querySelector(sel);
  const el = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    for (const child of children) if (child != null) node.append(child);
    return node;
  };

  function extOf(name) {
    const dot = name.lastIndexOf(".");
    return dot < 0 ? "" : name.slice(dot + 1).toLowerCase();
  }
  function fmtSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }
  function fmtElapsed(seconds) {
    const s = Math.round(seconds);
    return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
  }
  function plural(n, one, many = `${one}s`) { return `${n} ${n === 1 ? one : many}`; }
  function csrfToken() {
    const m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }
  function kindLabel(kind) { return PAGE.kinds[kind] || "Other files"; }
  const NOUNS = {
    image: ["image", "images"], pdf: ["PDF", "PDFs"], markdown: ["Markdown file", "Markdown files"],
    media: ["recording", "recordings"], transcript: ["transcript", "transcripts"],
  };
  // "3 PDFs", "1 recording"
  function countOf(kind, n) {
    const [one, many] = NOUNS[kind] || ["file", "files"];
    return plural(n, one, many);
  }
  function toolsFor(kind) { return PAGE.catalogue.filter((t) => t.kind === kind); }

  // ── talking to the API ────────────────────────────────────────────────

  // fetch, but a 401 carrying {login} (the session ended) throws an Error with
  // .login and .status set, so every caller can offer "Sign in again".
  async function apiFetch(url, options) {
    const res = await fetch(url, options);
    if (res.status === 401) {
      const payload = await res.clone().json().catch(() => ({}));
      if (payload && payload.login) {
        const err = new Error(payload.error || "login required");
        err.login = payload.login;
        err.status = 401;
        throw err;
      }
    }
    return res;
  }
  function signInUrl(login) {
    const url = new URL(login, location.origin);
    url.searchParams.set("next", location.pathname + location.search);
    return url.pathname + url.search;
  }
  // "Signed out. Sign in again", returning to this page afterwards.
  function signedOutLink(login) {
    return el("a", { href: signInUrl(login), textContent: "Sign in again" });
  }
  function showSignedOut(node, login) {
    node.replaceChildren("Signed out. ", signedOutLink(login));
  }

  // ── staging: every file is uploaded once and comes back with kind + info ──

  const BATCH_FILES = 25;
  const BATCH_BYTES = 64 * 1024 * 1024;
  let nextId = 1;

  function makeItem(file) {
    return {
      id: nextId++, name: file.name, size: file.size, status: "uploading",
      thumb: PREVIEW_EXTS.has(extOf(file.name)) ? URL.createObjectURL(file) : null,
    };
  }

  // Stage *files*; onItems(items) fires at once with placeholders, onUpdate() after each batch.
  async function stage(files, onItems, onUpdate) {
    const pairs = [...files].filter((f) => !f.name.startsWith(".")).map((f) => [makeItem(f), f]);
    onItems(pairs.map(([item]) => item));
    while (pairs.length) {
      const batch = [];
      let bytes = 0;
      while (pairs.length && batch.length < BATCH_FILES && (!batch.length || bytes + pairs[0][1].size <= BATCH_BYTES)) {
        const pair = pairs.shift();
        batch.push(pair);
        bytes += pair[1].size;
      }
      const body = new FormData();
      for (const [item, file] of batch) body.append("files", file, item.name);
      try {
        const res = await apiFetch("/api/stage", { method: "POST", body, headers: { "X-CSRFToken": csrfToken() } });
        const payload = await res.json();
        if (!res.ok) throw new Error(payload.error || `Server answered ${res.status}`);
        payload.files.forEach((info, i) => {
          const item = batch[i][0];
          Object.assign(item, {
            token: info.token, kind: info.kind, summary: info.summary, details: info.details,
            status: info.error ? "unreadable" : "ready",
          });
          if (item.kind !== "image" && item.thumb) { URL.revokeObjectURL(item.thumb); item.thumb = null; }
        });
      } catch (err) {
        for (const [item] of batch) {
          Object.assign(item, err.login
            ? { status: "failed", summary: "Signed out", login: err.login }
            : { status: "failed", summary: `upload failed: ${err.message}` });
        }
      }
      onUpdate();
    }
  }

  // Walk dropped folders (DataTransfer) into a flat file list, hidden files skipped.
  async function filesFromDrop(dataTransfer) {
    const entries = [...dataTransfer.items].filter((i) => i.kind === "file")
      .map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null));
    if (!entries.length || !entries.every(Boolean)) return [...dataTransfer.files];
    const out = [];
    const readAll = (reader) => new Promise((resolve, reject) => {
      const all = [];
      const step = () => reader.readEntries((batch) => (batch.length ? (all.push(...batch), step()) : resolve(all)), reject);
      step();
    });
    async function walk(entry) {
      if (entry.name.startsWith(".")) return;
      if (entry.isFile) out.push(await new Promise((res, rej) => entry.file(res, rej)));
      else if (entry.isDirectory) {
        const kids = await readAll(entry.createReader());
        kids.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
        for (const kid of kids) await walk(kid);
      }
    }
    for (const entry of entries) await walk(entry);
    return out;
  }

  // Drops anywhere on the page call onFiles(files); the target gets .dragging meanwhile.
  function acceptDrops(target, onFiles) {
    let depth = 0;
    const external = (ev) => ev.dataTransfer && [...ev.dataTransfer.types].includes("Files");
    window.addEventListener("dragenter", (ev) => { if (external(ev)) { depth++; target.classList.add("dragging"); } });
    window.addEventListener("dragleave", (ev) => { if (external(ev) && --depth <= 0) { depth = 0; target.classList.remove("dragging"); } });
    window.addEventListener("dragover", (ev) => { if (external(ev)) ev.preventDefault(); });
    window.addEventListener("drop", async (ev) => {
      if (!external(ev)) return;
      ev.preventDefault();
      depth = 0;
      target.classList.remove("dragging");
      onFiles(await filesFromDrop(ev.dataTransfer));
    });
  }

  // ── carrying files to another tool page ────────────────────────────────

  const CARRY_KEY = "utileefy:carry";
  const CARRY_PARAMS_KEY = "utileefy:carry-params";
  // settings is optional: only a rerun carries the values a run used.
  function carry(items, url, settings) {
    const keep = items.filter((i) => i.token).map(({ name, size, token, kind, summary, details, thumb, fromResult }) =>
      ({ name, size, token, kind, summary, details, fromResult, thumb: thumb && !thumb.startsWith("blob:") ? thumb : null }));
    try {
      sessionStorage.setItem(CARRY_KEY, JSON.stringify(keep));
      if (settings) sessionStorage.setItem(CARRY_PARAMS_KEY, JSON.stringify(settings));
      else sessionStorage.removeItem(CARRY_PARAMS_KEY);
    } catch { /* private mode: files just don't carry */ }
    location.href = url;
  }
  function takeCarriedParams() {
    try {
      const raw = sessionStorage.getItem(CARRY_PARAMS_KEY);
      sessionStorage.removeItem(CARRY_PARAMS_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch { return null; }
  }
  function takeCarried() {
    try {
      const raw = sessionStorage.getItem(CARRY_KEY);
      sessionStorage.removeItem(CARRY_KEY);
      return raw ? JSON.parse(raw).map((i) => ({ ...i, id: nextId++, status: "ready" })) : [];
    } catch { return []; }
  }

  // ── rendering helpers ─────────────────────────────────────────────────

  function glyph(name) {
    return el("span", { className: "file-glyph", textContent: (extOf(name) || "?").slice(0, 4) });
  }

  function statusLine(item) {
    if (item.status === "uploading") return `uploading · ${fmtSize(item.size)}`;
    return [item.fromResult ? "from your last result" : null, item.summary || fmtSize(item.size)].filter(Boolean).join(" · ");
  }

  // The status line as a node: a signed-out item gets its sign-in link.
  function statusNode(item, className) {
    const node = el("span", { className });
    if (item.login) showSignedOut(node, item.login);
    else node.textContent = statusLine(item);
    return node;
  }

  function dataView(data) {
    const flat = data && typeof data === "object" && !Array.isArray(data) &&
      Object.values(data).every((v) => v === null || typeof v !== "object" || (Array.isArray(v) && v.every((x) => typeof x !== "object")));
    if (!flat) return el("pre", { className: "data-json", textContent: JSON.stringify(data, null, 2) });
    const table = el("table", { className: "data" });
    for (const [k, v] of Object.entries(data)) {
      const value = Array.isArray(v) ? v.join(" × ") : v === "" || v == null ? "—" : String(v);
      table.append(el("tr", {}, el("th", { scope: "row", textContent: k.replace(/_/g, " ") }), el("td", { textContent: value })));
    }
    return table;
  }

  function field(param) {
    const id = `f-${param.name}`;
    const label = param.name.replace(/_/g, " ");
    const nice = label.charAt(0).toUpperCase() + label.slice(1);
    const help = param.help ? el("small", { textContent: param.help }) : null;
    if (param.type === "bool") {
      const input = el("input", { type: "checkbox", id, name: param.name, checked: Boolean(param.default) });
      return el("label", { className: "field field-check", htmlFor: id }, input, el("span", {}, el("strong", { textContent: nice }), help));
    }
    let input;
    if (param.type === "choice") {
      input = el("select", { id, name: param.name });
      for (const c of param.choices) input.append(el("option", { value: c, textContent: c, selected: c === param.default }));
    } else if (param.type === "text") {
      input = el("textarea", { id, name: param.name, required: param.required, value: param.default ?? "" });
    } else {
      input = el("input", {
        id, name: param.name, required: param.required,
        type: param.type === "int" || param.type === "float" ? "number" : "text",
        step: param.type === "float" ? "any" : "1", value: param.default ?? "",
      });
    }
    return el("label", { className: "field" + (param.type === "text" ? " field-wide" : ""), htmlFor: id },
      el("strong", { textContent: nice + (param.required ? " (required)" : "") }), input, help);
  }

  // Poll a background run until it finishes; onUpdate(run, log) on every poll.
  async function followRun(url, onUpdate) {
    const log = [];
    for (;;) {
      await new Promise((r) => setTimeout(r, 700));
      const res = await apiFetch(`${url}?since=${log.length}`);
      const run = await res.json().catch(() => ({ state: "failed", error: `Server answered ${res.status}` }));
      if (!res.ok) throw new Error(run.error || `Server answered ${res.status}`);
      log.push(...run.log);
      onUpdate(run, log);
      if (run.state === "done") return run.result;
      if (run.state === "failed") throw new Error(run.error || "the run failed");
    }
  }

  return {
    PAGE, $, el, extOf, fmtSize, fmtElapsed, plural, countOf, csrfToken, kindLabel, toolsFor,
    apiFetch, showSignedOut, stage, acceptDrops, carry, takeCarried, takeCarriedParams, glyph, statusLine, statusNode, dataView, field, followRun,
  };
})();
