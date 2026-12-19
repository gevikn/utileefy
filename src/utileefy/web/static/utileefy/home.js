// Home: search the shelf, and drop files to see the tools that fit them.
"use strict";

(() => {
  const { PAGE, $, el, plural, countOf, toolsFor, stage, acceptDrops, carry, glyph, statusNode } = U;

  // ── search ──────────────────────────────────────────────────────────────
  const find = $("#find");
  const bySlug = Object.fromEntries(PAGE.catalogue.map((t) => [t.slug, t]));
  find.addEventListener("input", () => {
    const words = find.value.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    for (const li of document.querySelectorAll(".tool-list li")) {
      const hay = bySlug[li.dataset.slug]?.search ?? "";
      const hit = words.every((w) => hay.includes(w));
      li.hidden = !hit;
      shown += hit;
    }
    for (const col of document.querySelectorAll(".shelf-col")) {
      for (const title of col.querySelectorAll(".shelf-title")) {
        const list = title.nextElementSibling;
        const any = [...list.children].some((li) => !li.hidden);
        title.hidden = list.hidden = !any;
      }
    }
    $("#no-match").hidden = shown > 0;
  });

  // ── drop: stage, group by kind, offer the fitting tools ────────────────
  const dropped = $("#dropped");
  const groups = dropped.querySelector(".dropped-groups");
  let items = [];

  function render() {
    dropped.hidden = items.length === 0;
    const kinds = [...new Set(items.map((i) => (i.status === "uploading" ? "_pending" : i.kind || "_none")))];
    groups.replaceChildren(...kinds.map((kind) => {
      const mine = items.filter((i) => (i.status === "uploading" ? "_pending" : i.kind || "_none") === kind);
      const files = el("ul", { className: "mini-files" }, ...mine.map((i) =>
        el("li", {}, i.thumb ? el("img", { src: i.thumb, alt: "" }) : glyph(i.name),
          el("span", { className: "mini-name", textContent: i.name }),
          statusNode(i, "mini-sub"))));
      if (kind === "_pending") {
        return el("div", { className: "dropped-group" }, el("h3", { textContent: `Reading ${plural(mine.length, "file")}…` }), files);
      }
      if (kind === "_none") {
        return el("div", { className: "dropped-group" },
          el("h3", { textContent: `${plural(mine.length, "file")} utileefy can't work with yet` }), files);
      }
      const tools = toolsFor(kind).filter((t) => mine.length >= t.min_inputs);
      const links = el("div", { className: "dropped-tools" }, ...tools.map((t) => {
        const b = el("button", { type: "button", className: "chip-tool", textContent: t.title, title: t.blurb });
        b.addEventListener("click", () => carry(mine, t.url));
        return b;
      }));
      return el("div", { className: "dropped-group" },
        el("h3", { textContent: countOf(kind, mine.length) }),
        files, links);
    }));
  }

  function add(files) {
    if (!files.length) return;
    stage(files, (fresh) => { items.push(...fresh); render(); dropped.scrollIntoView({ behavior: "smooth", block: "start" }); }, render);
  }

  acceptDrops(document.body, add);
  $("#home-files").addEventListener("change", (ev) => { add([...ev.target.files]); ev.target.value = ""; });
  $("#dropped-clear").addEventListener("click", () => { items = []; render(); });
})();
