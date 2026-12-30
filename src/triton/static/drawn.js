// "Check a drawing": the bars and links on an issued drawing, typed as they are, checked and never
// changed. One panel on every element's card: a switch (Triton designs it / Check the drawing), what
// fails and by how much, and the form, which starts from the design Triton has so that only what
// differs needs typing. The entry lives on the section (section.drawn[key], triton/drawn_inputs.py).

const COLOURS = { 10: "#7a8aa0", 12: "#2f9e62", 16: "#2b7bbb", 20: "#7b57c2", 25: "#d9730d", 32: "#c03a3a", 40: "#5b2a2a" };
const barColour = (d) => COLOURS[d] || "#444";
const WORST = 8; // findings shown at once, the furthest over its limit first
const LAYERS = [["bottom_x", "Bottom, in X direction"], ["bottom_y", "Bottom, in Y direction"], ["top_x", "Top, in X direction"], ["top_y", "Top, in Y direction"]];
const num = (k, name, unit, more = {}) => ({ k, name, unit, type: "number", ...more });
const pick = (k, name, options) => ({ k, name, type: "select", options });
const PILE_BARS = [num("row", "Row (1 outer)", ""), num("count", "Bars", ""), num("diameter", "Ø", "mm"), num("top", "From level", "m", { empty: "top" }), num("bottom", "To level", "m", { empty: "toe" })];
const PILE_LINKS = [num("diameter", "Link Ø", "mm"), num("spacing", "Spacing", "mm"), num("top", "From level", "m", { empty: "top" }), num("bottom", "To level", "m", { empty: "toe" })];
const LAYER_BARS = [num("layer", "Layer (1 outer)", ""), num("count", "Bars", ""), num("diameter", "Ø", "mm")];
const MESH = [num("diameter", "Ø", "mm"), num("spacing", "Spacing", "mm"), num("layers", "Layers", "")];
const STRIP = pick("strip", "Over", [["all", "every strip"], ["column", "column strips"], ["field", "field strips"]]);
const ALONG = [num("from_sea", "From", "m", { empty: "edge" }), num("to_sea", "To", "m", { empty: "edge" })];
const BERTH = [num("berth_from", "Along the berth, from", "m", { empty: "all" }), num("berth_to", "to", "m", { empty: "all" })];
const SLAB_BARS = [pick("layer", "Face and direction", LAYERS), num("diameter", "Ø", "mm"), num("spacing", "Spacing", "mm"),
  pick("level", "Position", [[0, "between mesh bars"], [1, "L1"], [2, "L2"], [3, "L3"], [4, "L4"]]), ...ALONG, STRIP, ...BERTH];
const SLAB_LINKS = [num("diameter", "Link Ø", "mm"), num("spacing_x", "Spacing in X", "mm"), num("spacing_y", "Spacing in Y", "mm"), ...ALONG, STRIP, ...BERTH];
const PUNCH = [{ k: "pile", name: "Pile", type: "text", empty: "every pile" }, num("legs", "Legs per perimeter", ""), num("diameter", "Ø", "mm"), num("perimeters", "Perimeters", ""), num("first", "First, from the pile face", "mm"), num("spacing", "Between perimeters", "mm")];
const NEW = {
  pileBars: { row: 1, count: 24, diameter: 25, top: null, bottom: null },
  pileLinks: { diameter: 12, spacing: 150, top: null, bottom: null },
  layer: { layer: 1, count: 10, diameter: 25 },
  slabBars: { layer: "bottom_x", diameter: 20, spacing: 150, level: 1, from_sea: null, to_sea: null, strip: "all", berth_from: null, berth_to: null },
  slabLinks: { diameter: 12, spacing_x: 150, spacing_y: 150, from_sea: null, to_sea: null, strip: "all", berth_from: null, berth_to: null },
  punching: { pile: "", diameter: 12, legs: 20, perimeters: 3, first: 250, spacing: 300 },
};
const clone = (x) => JSON.parse(JSON.stringify(x));
const get = (o, path) => path.split(".").reduce((v, k) => v?.[k], o);

export function drawnPanel(card, x, h) {
  const { esc, fmt, api, url, section, commit } = h;
  const key = x.key || x.element;
  const name = x.element;
  const found = x.drawn || x.infill?.drawn;
  const box = document.createElement("div");
  box.className = "drawn-box";
  if (found) card.classList.add("as-drawn");
  const stored = section().drawn?.[key] || section().drawn?.[name];
  const on = stored ? stored.use !== false : !!found;
  box.innerHTML = `<div class="drawn-switch" role="group" aria-label="How this element is worked">
      <button type="button" data-way="design" class="${on ? "" : "on"}"><b>Triton designs it</b><span>chooses the bars and links</span></button>
      <button type="button" data-way="drawn" class="${on ? "on" : ""}"><b>Check what's on a drawing</b><span>your bars exactly as drawn, nothing changed</span></button>
    </div>
    <div data-found>${found ? findingsHtml(found, { esc, fmt }) : ""}</div>
    <div data-form></div><p class="status" data-say></p>`;
  const say = (t) => (box.querySelector("[data-say]").textContent = t);
  const buttons = [...box.querySelectorAll("[data-way]")];
  const light = (way) => buttons.forEach((b) => b.classList.toggle("on", b.dataset.way === way));
  const form = box.querySelector("[data-form]");
  const store = async (entry, message) => {
    const s = section();
    s.drawn ??= {};
    s.drawn[key] = entry;
    say("Saving…");
    const errors = await commit([name]);
    say(errors || message);
  };
  const open = async (fresh = false) => {
    say("Filling in the form…");
    try {
      const r = await api(`${url()}/drawn?key=${encodeURIComponent(key)}${fresh ? "&fresh=true" : ""}`);
      say("");
      formOf(form, r.entry, x, { ...h, from: r.from, designed: !found, check: (e) => store({ ...e, use: true }, `Checking ${key} as drawn…`), refill: () => open(true) });
    } catch (e) {
      say(e.message);
    }
  };
  buttons[1].onclick = () => {
    light("drawn");
    if (form.innerHTML) form.innerHTML = "";
    else open();
  };
  buttons[0].onclick = () => {
    light("design");
    form.innerHTML = "";
    if (stored && stored.use !== false) store({ ...clone(stored), use: false }, `Designing ${key}…`);
    else say("");
  };
  if (found) {
    const edit = document.createElement("button");
    edit.className = "quiet";
    edit.textContent = "Change what's on the drawing";
    edit.onclick = () => (form.innerHTML ? (form.innerHTML = "") : open());
    box.querySelector("[data-found]").append(edit);
  }
  return box;
}

export function findingsHtml(found, { esc, fmt }) {
  const bad = found.findings.filter((f) => f.fails).sort((p, q) => (q.by_pct ?? Infinity) - (p.by_pct ?? Infinity) || 0);
  const notes = found.findings.filter((f) => !f.fails);
  const val = (v, u) => (v == null ? "–" : `${fmt(v, Math.abs(v) >= 100 ? 0 : 2)}${u ? ` ${esc(u)}` : ""}`);
  const by = (f) => (f.by_pct == null ? '<span class="by-bar full"></span><b>fails</b>' : `<span class="by-bar"><i style="width:${Math.min(f.by_pct, 100)}%"></i></span><b>${fmt(f.by_pct, f.by_pct < 10 ? 1 : 0)}% ${f.least ? "short" : "over"}</b>`);
  const table = (rows) => `<div class="scroll"><table class="findings"><tr><th>Check</th><th>Where</th><th>Drawing</th><th>Limit</th><th>By how much</th><th>Clause</th></tr>
    ${rows.map((f) => `<tr title="${esc(f.text)}"><td><b>${esc(f.check)}</b></td><td>${esc(f.where)}<div class="status">${esc(f.text)}</div></td><td>${val(f.has, f.unit)}</td><td>${f.limit == null ? "–" : `${f.least ? "≥" : "≤"} ${val(f.limit, f.unit)}`}</td><td class="by">${f.fails ? by(f) : "–"}</td><td>${esc(f.ref || "")}</td></tr>`).join("")}</table></div>`;
  const what = found.drawing ? `Drawing ${esc(found.drawing)}` : "The drawing";
  return `<div class="drawn-verdict ${bad.length ? "bad" : "good"}"><b>${what} ${bad.length ? `fails ${bad.length} check${bad.length === 1 ? "" : "s"}` : "passes every check"}.</b> Checked exactly as entered.</div>
    ${bad.length ? table(bad.slice(0, WORST)) : ""}
    ${bad.length > WORST ? `<details><summary>${bad.length - WORST} more, each less far over</summary>${table(bad.slice(WORST))}</details>` : ""}
    ${notes.length ? `<details><summary>${notes.length} note${notes.length === 1 ? "" : "s"} that ${notes.length === 1 ? "does" : "do"} not fail it</summary>${table(notes)}</details>` : ""}`;
}

// ---------------------------------------------------------------- the form
const cell = (c, v, path, esc) => {
  if (c.type === "select") return `<select data-f="${path}.${c.k}">${c.options.map(([o, t]) => `<option value="${o}" ${String(o) === String(v) ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>`;
  return `<input data-f="${path}.${c.k}" type="${c.type}" ${c.type === "number" ? 'step="any" data-num' : ""} value="${v == null ? "" : esc(String(v))}" placeholder="${esc(c.empty || "")}">`;
};
const table = (cols, rows, path, what, esc, fixed) => `<div class="scroll"><table class="drawn-table"><tr>${fixed ? "<th></th>" : ""}${cols.map((c) => `<th>${esc(c.name)}${c.unit ? ` <span>${c.unit}</span>` : ""}</th>`).join("")}${fixed ? "" : "<th></th>"}</tr>
  ${rows.map((r, i) => { const p = fixed ? fixed[i][0] : `${path}.${i}`; return `<tr>${fixed ? `<td><b>${esc(fixed[i][1])}</b></td>` : ""}${cols.map((c) => `<td>${cell(c, r?.[c.k], p, esc)}</td>`).join("")}${fixed ? "" : `<td><button type="button" class="quiet" data-del="${path}.${i}" title="Remove">✕</button></td>`}</tr>`; }).join("")}</table></div>
  ${what ? `<button type="button" class="quiet" data-add="${path}|${what[0]}">Add ${esc(what[1])}</button>` : ""}`;

function pages(e) {
  if (e.kind === "pile") {
    return [
      ["Bars", (esc) => `<p class="status">One line for each set of bars: its row, how many, and where they start and stop. Leave a level empty for the top or the toe.</p>${table(PILE_BARS, e.bars, "bars", ["pileBars", "bars"], esc)}
        <label class="check"><input type="checkbox" data-f="couplers" ${e.couplers ? "checked" : ""}> Joined with couplers, not laps</label>`],
      ["Links", (esc) => table(PILE_LINKS, e.links, "links", ["pileLinks", "links"], esc)],
    ];
  }
  if (e.kind === "slab") {
    return [
      ["Mesh", (esc) => `<p class="status">The bars that run over the whole deck.</p>${table(MESH, LAYERS.map(([k]) => e.mesh[k]), "", null, esc, LAYERS.map(([k, t]) => [`mesh.${k}`, t]))}`],
      ["Additional bars", (esc) => `<p class="status">Distances are from the front wall line, as the stations. Give the bars' own ends as drawn. L1 is the layer next to the mesh, L2 the one behind it.</p>${table(SLAB_BARS, e.bars, "bars", ["slabBars", "bars"], esc)}
        <label class="check"><input type="checkbox" data-f="check_ends" ${e.check_ends ? "checked" : ""}> Also check where the bars stop (anchorage, 8.4.3)</label>`],
      ["Shear links", (esc) => table(SLAB_LINKS, e.links, "links", ["slabLinks", "links"], esc)],
      ["Punching links", (esc) => `<p class="status">Links set out round the piles. Without any, the shear links that reach round a pile are counted.</p>${table(PUNCH, e.punching, "punching", ["punching", "links round a pile"], esc)}`],
    ];
  }
  const wall = e.kind === "wall";
  return e.zones.map((z, i) => {
    const p = `zones.${i}`;
    const one = (k, t, cols) => table(cols, [get(z, k)], "", null, (s) => esc(s), [[`${p}.${k}`, t]]);
    let esc = (s) => s;
    return [e.zones.length > 1 ? `Length ${i + 1}` : wall ? "Whole wall" : "Whole beam", (es) => {
      esc = es;
      const ends = wall
        ? [num("top", "From level", "m", { empty: "top" }), num("bottom", "To level", "m", { empty: "toe" })]
        : [num("start", "From, along the beam", "m", { empty: "start" }), num("end", "To", "m", { empty: "end" })];
      const range = table(ends, [z], "", null, es, [[p, "This length"]]);
      if (wall) {
        return `${range}${table(MESH, [z.front, z.back, z.horizontal, z.horizontal_back || z.horizontal], "", null, es, [[`${p}.front`, "Vertical, sea side"], [`${p}.back`, "Vertical, land side"], [`${p}.horizontal`, "Horizontal, sea side"], [`${p}.horizontal_back`, "Horizontal, land side"]])}
          ${optional(z.links, `${p}.links`, "Links", (path) => table([num("diameter", "Ø", "mm"), num("spacing", "Spacing up the wall", "mm"), num("leg_spacing", "Legs along the wall at", "mm")], [z.links], "", null, es, [[path, "Links"]]))}`;
      }
      return `${range}<div class="drawn-two"><div><h4>Top bars</h4>${table(LAYER_BARS, z.top, `${p}.top`, ["layer", "a layer"], es)}</div>
        <div><h4>Bottom bars</h4>${table(LAYER_BARS, z.bottom, `${p}.bottom`, ["layer", "a layer"], es)}</div></div>
        <h4>Sides, links and transverse bars</h4>${one("side", "Each side", [num("count", "Bars", ""), num("diameter", "Ø", "mm")])}
        ${one("links", "Links", [num("diameter", "Ø", "mm"), num("legs", "Vertical legs", ""), num("spacing", "Spacing", "mm")])}
        ${optional(z.across_top, `${p}.across_top`, "Transverse bars, top", (path) => table(MESH, [z.across_top], "", null, es, [[path, "Transverse, top"]]))}
        ${optional(z.across_bottom, `${p}.across_bottom`, "Transverse bars, bottom", (path) => table(MESH, [z.across_bottom], "", null, es, [[path, "Transverse, bottom"]]))}`;
    }];
  });
}
const optional = (v, path, text, inner) => `<label class="check"><input type="checkbox" data-opt="${path}" ${v ? "checked" : ""}> ${text}</label>${v ? inner(path) : ""}`;

function formOf(host, entry, x, h) {
  const { esc } = h;
  const e = clone(entry);
  if (e.kind === "wall") e.zones.forEach((z) => (z.horizontal_back ??= clone(z.horizontal)));
  let page = 0;
  const set = (path, v) => {
    const parts = path.split(".");
    const last = parts.pop();
    const at = parts.reduce((o, k) => o[k], e);
    at[last] = v;
  };
  const draw = () => {
    const ps = pages(e);
    page = Math.min(page, ps.length - 1);
    const lengths = e.kind === "beam" || e.kind === "wall";
    host.innerHTML = `<div class="drawn-form">
      <div class="row"><label>Drawing number <input data-f="drawing" type="text" value="${esc(e.drawing || "")}" placeholder="optional" style="width:220px"></label>
        <span class="status">${h.from === "saved" ? "What you entered last." : "Filled in from Triton's design: change what differs."} Sizes, cover, concrete and steel come from the element's inputs: set them there as the drawing shows. ${esc(sizeText(x, h.fmt))}</span></div>
      <div class="drawn-pages">${ps.map(([t], i) => `<button type="button" data-page="${i}" class="${i === page ? "on" : ""}">${esc(t)}</button>`).join("")}
        ${lengths ? `<button type="button" class="quiet" data-length>Add a length</button>${ps.length > 1 ? '<button type="button" class="quiet" data-drop>Remove this length</button>' : ""}` : ""}</div>
      <div class="drawn-page ${e.kind === "slab" ? "wide" : ""}"><div class="drawn-sketch" data-sketch></div><div>${ps[page][1](esc)}</div></div>
      <div class="row drawn-go">${page < ps.length - 1 ? '<button type="button" class="quiet" data-next>Next</button>' : ""}<button type="button" data-check>Check the drawing</button>
        ${h.designed ? '<button type="button" class="quiet" data-refill>Fill in again from Triton&#39;s design</button>' : ""}</div></div>`;
    sketch(host.querySelector("[data-sketch]"), e, page, x, h);
    wire();
  };
  const wire = () => {
    host.querySelectorAll("[data-f]").forEach((el) => {
      el.oninput = () => {
        // The site's number boxes are text boxes underneath: data-num says which hold a number.
        const typed = "num" in el.dataset || (el.tagName === "SELECT" && /^\d+$/.test(el.value));
        const v = el.type === "checkbox" ? el.checked : !typed ? el.value : el.value.trim() === "" ? null : Number(el.value.replace(/,/g, ""));
        if (typed && Number.isNaN(v)) return; // half typed, as a lone minus
        set(el.dataset.f, v);
        sketch(host.querySelector("[data-sketch]"), e, page, x, h);
      };
    });
    host.querySelectorAll("[data-page]").forEach((b) => (b.onclick = () => { page = Number(b.dataset.page); draw(); }));
    host.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => {
      const parts = b.dataset.del.split(".");
      const i = Number(parts.pop());
      get(e, parts.join(".")).splice(i, 1);
      draw();
    }));
    host.querySelectorAll("[data-add]").forEach((b) => (b.onclick = () => {
      const [path, what] = b.dataset.add.split("|");
      const list = get(e, path);
      const next = clone(list.at(-1) || NEW[what]);
      if (what === "layer") next.layer = list.length + 1;
      list.push(next);
      draw();
    }));
    host.querySelectorAll("[data-opt]").forEach((b) => (b.onchange = () => {
      const wall = b.dataset.opt.endsWith(".links");
      set(b.dataset.opt, b.checked ? (wall ? { diameter: 12, spacing: 200, leg_spacing: 300 } : { diameter: 20, spacing: 150, layers: 1 }) : null);
      draw();
    }));
    const on = (sel, f) => { const b = host.querySelector(sel); if (b) b.onclick = f; };
    on("[data-next]", () => { page += 1; draw(); });
    on("[data-length]", () => { e.zones.push(clone(e.zones.at(-1))); page = e.zones.length - 1; draw(); });
    on("[data-drop]", () => { e.zones.splice(page, 1); page = 0; draw(); });
    on("[data-refill]", h.refill);
    on("[data-check]", () => h.check(e));
  };
  draw();
}

function sizeText(x, fmt) {
  const d = x.design || x.infill || x;
  if (d.width_mm) return `Now: ${fmt(d.width_mm)} × ${fmt(d.depth_mm)} mm, cover ${fmt(d.cover_mm)} mm.`;
  if (d.section?.diameter_mm) return `Now: Ø${fmt(d.section.diameter_mm)} mm${d.section.cover_mm != null ? `, cover ${fmt(d.section.cover_mm)} mm` : ""}.`;
  if (d.thickness_mm) return `Now: ${fmt(d.thickness_mm)} mm thick, cover ${fmt(d.cover_top_mm)} mm top and ${fmt(d.cover_bottom_mm)} mm bottom.`;
  if (d.thickness) return `Now: ${fmt(d.thickness)} mm thick, cover ${fmt(d.cover)} mm.`;
  return "";
}

// ---------------------------------------------------------------- the picture of what is typed
function sketch(el, e, page, x, h) {
  if (!el) return;
  try {
    el.innerHTML = e.kind === "pile" ? pileSketch(e, x) : e.kind === "slab" ? slabSketch(e, x, page) : e.kind === "beam" ? beamSketch(e.zones[page], x) : wallSketch(e, x);
  } catch {
    el.innerHTML = ""; // half-typed numbers: drawn again at the next key
  }
}
const svg = (w, ht, body, label) => `<svg viewBox="0 0 ${w} ${ht}" role="img" aria-label="${label}">${body}</svg>`;
const text = (x, y, t, more = "") => `<text x="${x}" y="${y}" ${more}>${t}</text>`;

function levelsOf(x) {
  const d = x.design || x.infill || x;
  const runs = d.curtailment?.runs || [];
  const top = d.top ?? runs[0]?.top ?? 0;
  const bottom = d.toe ?? runs.at(-1)?.bottom ?? top - 20;
  return [top, bottom > top - 1 ? top - 20 : bottom];
}

function pileSketch(e, x) {
  const [top, toe] = levelsOf(x);
  const y = (z) => 14 + (226 * (top - Math.min(Math.max(z ?? top, toe), top))) / (top - toe);
  const sets = e.bars.map((b, i) => {
    const at = 130 + i * (90 / Math.max(e.bars.length, 1));
    return `<line x1="${at}" x2="${at}" y1="${y(b.top ?? top)}" y2="${y(b.bottom ?? toe)}" stroke="${barColour(b.diameter)}" stroke-width="4"><title>${b.count}Ø${b.diameter}</title></line>
      ${text(at + 4, y(b.top ?? top) + 11 + 10 * e.bars.slice(0, i).filter((q) => Math.abs(y(q.top ?? top) - y(b.top ?? top)) < 9).length, `${b.count}Ø${b.diameter}`, 'font-size="8.5" class="sk-tag"')}`;
  });
  const links = e.links.map((q) => {
    const a = y(q.top ?? top), b = y(q.bottom ?? toe);
    const n = Math.min(60, Math.max(2, Math.round((b - a) / Math.max(1.5, q.spacing / 40))));
    return `${Array.from({ length: n }, (_, i) => `<line x1="118" x2="232" y1="${a + ((b - a) * i) / n}" y2="${a + ((b - a) * i) / n}" class="sk-link"/>`).join("")}${text(238, (a + b) / 2, `Ø${q.diameter} @ ${q.spacing}`, 'font-size="9"')}`;
  });
  // The cage at the head.
  const head = e.bars.filter((b) => (b.top ?? top) >= top - 0.05);
  const rings = head.map((b) => { const r = 44 - 9 * (b.row - 1); return Array.from({ length: Math.min(b.count, 120) }, (_, i) => { const t = (2 * Math.PI * i) / b.count; return `<circle cx="${52 + r * Math.cos(t)}" cy="${66 + r * Math.sin(t)}" r="${Math.max(1.4, b.diameter / 13)}" fill="${barColour(b.diameter)}"/>`; }).join(""); });
  return svg(310, 256, `<circle cx="52" cy="66" r="50" class="sk-conc"/>${rings.join("")}${text(52, 132, "at the head", 'text-anchor="middle" font-size="10"')}
    <rect x="112" y="14" width="126" height="226" class="sk-conc"/>${links.join("")}${sets.join("")}
    ${text(108, 18, `${top.toFixed(1)}`, 'text-anchor="end" font-size="10"')}${text(108, 240, `${toe.toFixed(1)}`, 'text-anchor="end" font-size="10"')}`, "Bars and links down the pile");
}

function beamSketch(z, x) {
  const w = x.width_mm || 2000, d = x.depth_mm || 2000, c = x.cover_mm || 50;
  const s = Math.min(270 / w, 200 / d), W = w * s, H = d * s, x0 = (300 - W) / 2, y0 = 12;
  const inset = (c + z.links.diameter) * s;
  const face = (rows, up) => rows.map((b) => {
    const y = up ? y0 + inset + 5 + (b.layer - 1) * 9 : y0 + H - inset - 5 - (b.layer - 1) * 9;
    const n = Math.min(b.count, 150);
    return Array.from({ length: n }, (_, i) => `<circle cx="${x0 + inset + 5 + (n > 1 ? (i * (W - 2 * inset - 10)) / (n - 1) : 0)}" cy="${y}" r="${Math.max(1.3, b.diameter * s * 0.5)}" fill="${barColour(b.diameter)}"/>`).join("");
  }).join("");
  const side = Array.from({ length: Math.min(z.side.count, 60) }, (_, i) => [x0 + inset + 5, x0 + W - inset - 5].map((cx) => `<circle cx="${cx}" cy="${y0 + inset + ((i + 1) * (H - 2 * inset)) / (z.side.count + 1)}" r="${Math.max(1.3, z.side.diameter * s * 0.5)}" fill="${barColour(z.side.diameter)}"/>`).join("")).join("");
  const legs = Array.from({ length: Math.min(Math.max(z.links.legs, 2), 60) }, (_, i) => { const at = x0 + inset + (i * (W - 2 * inset)) / (Math.max(z.links.legs, 2) - 1); return `<line x1="${at}" x2="${at}" y1="${y0 + inset}" y2="${y0 + H - inset}" class="sk-link"/>`; }).join("");
  const say = (rows) => rows.map((b) => `${b.count}Ø${b.diameter}`).join(" + ");
  return svg(300, H + 52, `<rect x="${x0}" y="${y0}" width="${W}" height="${H}" class="sk-conc"/><rect x="${x0 + inset}" y="${y0 + inset}" width="${W - 2 * inset}" height="${H - 2 * inset}" class="sk-tie"/>${legs}${face(z.top, true)}${face(z.bottom, false)}${side}
    ${text(150, H + 28, `Top ${say(z.top)}, bottom ${say(z.bottom)}`, 'text-anchor="middle" font-size="10"')}${text(150, H + 42, `Ø${z.links.diameter}, ${z.links.legs} legs @ ${z.links.spacing}`, 'text-anchor="middle" font-size="10"')}`, "Cross-section of the beam as typed");
}

function slabSketch(e, x, page) {
  // A cut across the quay: the sea on the left, the additional bars over their own lengths.
  const sd = x.strip_design || {};
  const a = sd.start ?? 0, b = sd.end ?? Math.abs((x.box?.X?.[1] ?? 20) - (x.box?.X?.[0] ?? 0));
  const px = (s, d) => 16 + (468 * (Math.min(Math.max(s ?? d, a), b) - a)) / (b - a);
  const along = (sd.along || "X").toLowerCase();
  const strips = [["column", "Column strips"], ["field", "Field strips"]];
  const one = ([kind, title], n) => {
    const y0 = 20 + n * 118, H = 74;
    const place = (q) => q.strip === "all" || q.strip === kind;
    const bars = e.bars.filter((q) => q.layer.endsWith(along) && place(q)).map((q, i, all) => {
      const low = q.layer.startsWith("bottom");
      // Labels of bars over the same length, one above the other.
      const mid = (r) => (px(r.from_sea, a) + px(r.to_sea, b)) / 2;
      const n = all.slice(0, i).filter((r) => r.layer === q.layer && Math.abs(mid(r) - mid(q)) < 40).length;
      const y = low ? y0 + H - 9 - 6 * q.level : y0 + 9 + 6 * q.level;
      return `<line x1="${px(q.from_sea, a)}" x2="${px(q.to_sea, b)}" y1="${y}" y2="${y}" stroke="${barColour(q.diameter)}" stroke-width="3"><title>Ø${q.diameter} @ ${q.spacing}</title></line>${text((px(q.from_sea, a) + px(q.to_sea, b)) / 2, low ? y0 + H - 26 - 7 * n : y0 + 28 + 7 * n, `Ø${q.diameter}@${q.spacing}`, 'text-anchor="middle" font-size="7"')}`;
    }).join("");
    const links = e.links.filter(place).map((q) => { const l = px(q.from_sea, a), r = px(q.to_sea, b); return `<rect x="${l}" y="${y0 + 4}" width="${Math.max(r - l, 0)}" height="${H - 8}" class="sk-links ${page === 2 ? "on" : ""}"/>${page === 2 ? text((l + r) / 2, y0 + H / 2 + 3, `Ø${q.diameter}`, 'text-anchor="middle" font-size="10"') : ""}`; }).join("");
    const mesh = ["bottom", "top"].map((f) => { const y = f === "bottom" ? y0 + H - 7 : y0 + 7; const m = e.mesh[`${f}_${along}`]; return `<line x1="16" x2="484" y1="${y}" y2="${y}" stroke="${barColour(m.diameter)}" stroke-width="2"/>`; }).join("");
    const piles = (sd.pile_rows_m || []).map((r) => (kind === "column" ? `<rect x="${px(r) - 7}" y="${y0 + H}" width="14" height="14" class="sk-pile"/>` : "")).join("");
    return `${text(16, y0 - 6, title, 'font-size="11" font-weight="600"')}<rect x="16" y="${y0}" width="468" height="${H}" class="sk-conc"/>${piles}${links}${mesh}${bars}`;
  };
  const at = [];
  for (const s of [...(sd.stations || [a, b])].sort((p, q) => p - q)) if (!at.length || px(s) - px(at.at(-1)) > 22) at.push(s);
  const ticks = at.map((s) => text(px(s), 246, Number(s).toFixed(1).replace(/\.0$/, ""), 'text-anchor="middle" font-size="9"')).join("");
  return svg(500, 262, `${strips.map(one).join("")}${ticks}${text(250, 259, "m from the front wall line, the sea on the left", 'text-anchor="middle" font-size="10"')}`, "Cut across the deck with the bars as typed");
}

function wallSketch(e, x) {
  const [top, toe] = levelsOf(x);
  const y = (z) => 14 + (226 * (top - Math.min(Math.max(z, toe), top))) / (top - toe);
  const zones = e.zones.map((z) => {
    const a = y(z.top ?? top), b = y(z.bottom ?? toe);
    const bar = (at, m) => `<line x1="${at}" x2="${at}" y1="${a + 1}" y2="${b - 1}" stroke="${barColour(m.diameter)}" stroke-width="${3 * m.layers}"/>`;
    return `<line x1="100" x2="180" y1="${b}" y2="${b}" class="sk-link"/>${bar(112, z.front)}${bar(168, z.back)}
      ${text(94, (a + b) / 2, `Ø${z.front.diameter}@${z.front.spacing}`, 'text-anchor="end" font-size="10"')}${text(186, (a + b) / 2, `Ø${z.back.diameter}@${z.back.spacing}`, 'font-size="10"')}`;
  });
  return svg(280, 256, `<rect x="100" y="14" width="80" height="226" class="sk-conc"/>${zones.join("")}${text(94, 11, "sea side", 'text-anchor="end" font-size="10"')}${text(186, 11, "land side", 'font-size="10"')}
    ${text(140, 252, `${top.toFixed(1)} to ${toe.toFixed(1)} m`, 'text-anchor="middle" font-size="10"')}`, "Bars down the wall as typed");
}
