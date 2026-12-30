// The 3D view of a section: piles and king piles coloured by utilisation, plates as panels, orbit / pan /
// zoom (orthographic, no library). gl3d.js draws the solids; the labels, pins, arrows and marks are
// written over them here. Without WebGL 2 the solids are drawn flat, furthest first, on the same canvas.

import { painter, rgba } from "./gl3d.js";
import { span } from "./heat3d.js";

const WALL_TYPES = ["sheet_pile_wall", "diaphragm_wall"];

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

const HEAT = [
  [0, [46, 157, 87]], // very safe: green
  [0.5, [214, 190, 44]], // yellow
  [0.75, [238, 138, 42]], // orange
  [1.0, [214, 48, 39]], // at the limit: red
];
const UNSAFE = [127, 0, 0];
const GREY = [170, 176, 184];
const HEAD_COVER = 0.05; // m: pile heads are drawn ending this far under the top of the concrete
const OUT_ALPHA = 0.35; // piles left out of the design

export function heat(u) {
  if (u == null || !isFinite(u)) return `rgb(${GREY})`;
  if (u > 1.0) return `rgb(${UNSAFE})`;
  for (let i = 1; i < HEAT.length; i++) {
    const [u1, c1] = HEAT[i];
    const [u0, c0] = HEAT[i - 1];
    if (u <= u1) {
      const t = (Math.max(u, 0) - u0) / (u1 - u0);
      return `rgb(${c0.map((c, k) => Math.round(c + t * (c1[k] - c))).join(",")})`;
    }
  }
  return `rgb(${HEAT[HEAT.length - 1][1]})`;
}

export function legendHtml(title = "Utilisation", extra = "") {
  const stops = HEAT.map(([u, c]) => `rgb(${c}) ${u * 90}%`).join(", ");
  return `<div class="heat-legend"><span>${title}</span>
    <div class="bar" style="background:linear-gradient(90deg, ${stops}, rgb(${UNSAFE}) 91%, rgb(${UNSAFE}))"></div>
    <div class="ticks"><span>0</span><span style="left:45%">0.5</span><span style="left:67.5%">0.75</span><span style="left:90%">1.0</span></div>
    <div class="grey"><i style="background:rgb(${UNSAFE})"></i> above 1.0: unsafe</div>
    <div class="grey"><i style="background:rgb(${GREY})"></i> ${extra ? "no crack check here (inside a steel casing) or not designed yet" : "not designed yet"}</div>
    <div class="grey"><i style="background:rgba(150,158,168,0.22);border:1px solid rgba(150,158,168,0.6)"></i> no colour on a slab or beam: over a pile head or king pile, where the results are FE peaks in the connection and are left out (bending is taken at its face)</div>${extra}</div>`;
}

export function crackLegendHtml() {
  return legendHtml(
    "Crack width w<sub>k</sub> / limit (QP)",
    `<div class="grey"><svg class="crack-mark" width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M5 1 L9 5 L5 9 L8 13"/></svg> w<sub>k</sub> over half the limit</div>
    <p>Worst of the QP combinations at each point, with the bars designed there (EN 1992-1-1 7.3.4). Beams: the tension face in vertical bending; slabs: the worst of the four bar layers. Open an element to see its crack pictures.</p>`
  );
}

// Tension zones: one colour per state (validated for colour-blind separation; tooltips name the state).
const TENSION = { none: "#c9e3cf", bottom: "#2563eb", top: "#d9730d", both: "#a3389f", whole: "#9f1d1d" };

// A corner berth's part is designed turned onto the quay's axis (triton/alignment.py): its box and
// bands come in that turned frame, and are turned back to plan here.
function turnBack(items, turn) {
  const a = (-turn.deg * Math.PI) / 180;
  const c = Math.cos(a), s = Math.sin(a);
  const [px, py] = turn.pivot;
  const back = (p) => {
    const dx = p[0] - px, dy = p[1] - py;
    return [px + c * dx - s * dy, py + s * dx + c * dy, p[2]];
  };
  for (const it of items) {
    if (it.pts) it.pts = it.pts.map(back);
    if (it.a) it.a = back(it.a);
    if (it.b) it.b = back(it.b);
    if (it.at) it.at = back(it.at);
  }
}

// State of a tension code (see triton/design/tension.py): [colour key, words].
export function tensionState(kind, code, dir = "x") {
  if (code == null) return null;
  if (kind === "pile") {
    if (code & 4) return ["whole", code & 1 ? "whole section in tension in some combinations, one side in others" : "whole section in tension"];
    if (code & 2) return ["both", "one side in tension; the side changes between combinations"];
    if (code & 1) return ["bottom", "one side in tension from bending"];
    return ["none", "all in compression"];
  }
  const b = kind === "slab" && dir === "y" ? (code >> 3) & 7 : code & 7;
  if (b & 4) return ["whole", "whole section in tension (net axial tension)"];
  if ((b & 3) === 3) return ["both", "bottom in tension in some combinations, top in others"];
  if (b & 1) return ["bottom", "bottom face in tension"];
  if (b & 2) return ["top", "top face in tension"];
  return ["none", "no tension"];
}

export function tensionLegendHtml() {
  const row = (k, text) => `<div class="grey"><i style="background:${TENSION[k]}"></i> ${text}</div>`;
  return `<div class="heat-legend tension-legend"><span>Tension zones</span>
    ${row("bottom", "Bottom face in tension · piles: one side in tension")}
    ${row("top", "Top face in tension")}
    ${row("both", "Bottom in some combinations, top in others · piles: the tension side changes")}
    ${row("whole", "Whole section in tension (net axial tension)")}
    ${row("none", "No tension: the whole section is in compression")}
    <div class="grey"><i style="background:rgb(${GREY})"></i> no result for this combination</div>
    <p>Stresses of the uncracked concrete, N/A ± M/W, from the ULS and QP results; tension below 0.1 MPa is ignored.
    Beams show vertical bending; slabs one bar direction at a time.</p></div>`;
}

// Displacement: pale to dark blue, apart from the utilisation colours.
const DEFORM = [
  [0, [158, 202, 225]],
  [0.5, [49, 130, 189]],
  [1, [8, 48, 107]],
];

function ramp(stops, u) {
  const t = Math.max(0, Math.min(1, u || 0));
  for (let i = 1; i < stops.length; i++) {
    const [u1, c1] = stops[i];
    const [u0, c0] = stops[i - 1];
    if (t <= u1) {
      const f = (t - u0) / (u1 - u0);
      return `rgb(${c0.map((c, k) => Math.round(c + f * (c1[k] - c))).join(",")})`;
    }
  }
  return `rgb(${stops[stops.length - 1][1]})`;
}

// Cost and reinforcement ratio: the lowest value in the view green, the highest red (heat3d.js).
function rampLegendHtml(title, [lo, hi], unit, note) {
  const stops = HEAT.map(([u, c]) => `rgb(${c}) ${u * 100}%`).join(", ");
  const f = (v) => Math.round(v).toLocaleString("en-GB");
  return `<div class="heat-legend"><span>${title}</span>
    <div class="bar" style="background:linear-gradient(90deg, ${stops})"></div>
    <div class="ticks"><span>${f(lo)}</span><span style="left:auto;right:0">${f(hi)}</span></div>
    <div class="grey">${unit}: lowest in the view green, highest red</div>
    <div class="grey"><i style="background:rgb(${GREY})"></i> ${note}</div></div>`;
}

const fmt1 = (v) => (Math.abs(v) >= 10 ? v.toFixed(0) : v.toFixed(1));

// Straining actions: the analysis programs' contour colours, least value blue to largest red.
const ACTION_RAMP = [
  [0, [43, 87, 178]],
  [0.25, [52, 176, 214]],
  [0.5, [74, 176, 92]],
  [0.75, [240, 196, 48]],
  [1, [214, 48, 39]],
];
const fmtAct = (v) =>
  v == null ? "–" : v.toLocaleString("en-GB", { maximumFractionDigits: Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 10 ? 1 : 2 });

const OWN_MODES = ["actions", "governing", "strips", "stations"];
const STRIP_FILL = ["rgb(70,130,196)", "rgb(226,160,90)", "rgb(205,205,205)", "rgb(120,170,110)"];
export const STATION_TINTS = ["46,125,196", "217,115,13", "22,150,120", "142,84,190", "200,60,90", "120,120,40"];

// Where a square of a deck designed in strips lies (as triton/design/slabs.py locate()): its distance
// along the strips s, the across coordinate t, its strip (column on a pile line, field between, or
// between the two when the strips leave a gap) and its station (-1 outside them). x, y in the frame
// the deck was designed in.
export function stripCell(sd, x, y) {
  const alongX = sd.along === "X";
  const s = ((alongX ? x : y) - sd.origin) * sd.sign, t = alongX ? y : x;
  const lines = [...sd.lines].sort((a, b) => a - b);
  let strip = { kind: "field", at: t };
  if (lines.length) {
    const k = lines.reduce((b, L, i) => (Math.abs(t - L) < Math.abs(t - lines[b]) ? i : b), 0);
    if (Math.abs(t - lines[k]) <= sd.column_width_m / 2 + 1e-6) strip = { kind: "column", at: lines[k] };
    else if (lines.length > 1) {
      const mids = lines.slice(1).map((L, i) => (L + lines[i]) / 2);
      const m = mids.reduce((b, M) => (Math.abs(t - M) < Math.abs(t - b) ? M : b), mids[0]);
      strip = Math.abs(t - m) <= sd.field_width_m / 2 + 1e-6 ? { kind: "field", at: m } : { kind: "between" };
    }
  }
  const b = sd.stations || [];
  let st = -1;
  for (let i = 0; i < b.length - 1; i++) if (s >= b[i] - 1e-9 && s < b[i + 1] + 1e-9) { st = i; break; }
  // A corner zone designed on its own: out of the strips (its squares listed by the Design tab).
  if (sd.corner?.cells?.has(`${x},${y}`)) strip = { kind: "corner" };
  return { s, t, strip, st };
}

// A square cut where a strip's or a station's edge crosses it, each piece coloured for what it is: the
// strips and stations are drawn at their true widths, not rounded to whole squares. [[x0, x1, y0, y1,
// category, cell]] in the frame the deck was designed in, or null when the square is all one thing.
export function cellPieces(sd, x, y, size, strips, cat) {
  const h = size / 2;
  const alongX = sd.along === "X";
  // Strips: cut across (t); stations: cut along (the stations' distances turned into x or y).
  const cutX = strips ? !alongX : alongX;
  const lo = (cutX ? x : y) - h, hi = (cutX ? x : y) + h;
  let edges;
  if (strips) {
    const lines = [...sd.lines].sort((a, b) => a - b);
    const mids = lines.slice(1).map((L, i) => (L + lines[i]) / 2);
    edges = [...lines.flatMap((L) => [L - sd.column_width_m / 2, L + sd.column_width_m / 2]), ...mids.flatMap((M) => [M - sd.field_width_m / 2, M + sd.field_width_m / 2])];
  } else edges = (sd.stations || []).map((b) => sd.origin + sd.sign * b);
  const cuts = [lo, ...edges.filter((e) => e > lo + 0.02 && e < hi - 0.02).sort((a, b) => a - b), hi];
  if (cuts.length === 2) return null;
  const out = [];
  for (let i = 0; i < cuts.length - 1; i++) {
    const m = (cuts[i] + cuts[i + 1]) / 2;
    const c = cutX ? stripCell(sd, m, y) : stripCell(sd, x, m);
    const k = cat(c);
    const last = out[out.length - 1];
    if (last && last[4] === k) (cutX ? (last[1] = cuts[i + 1]) : (last[3] = cuts[i + 1]));
    else out.push(cutX ? [cuts[i], cuts[i + 1], y - h, y + h, k, c] : [x - h, x + h, cuts[i], cuts[i + 1], k, c]);
  }
  return out.length > 1 ? out : null;
}

function zoneWords(sd, c, strips) {
  const across = sd.along === "X" ? "Y" : "X";
  if (strips && c.strip.kind === "corner")
    return `corner zone, designed on its own: the wedge round the corner and ${sd.corner.length} m more each side, per 1 m square with no strips (uniform), in this part's bar directions`;
  if (strips)
    return c.strip.kind === "column"
      ? `column strip on the pile line at ${across} ${c.strip.at.toFixed(1)}, ${sd.column_width_m} m wide`
      : c.strip.kind === "field"
        ? `field strip between the pile lines, centred at ${across} ${c.strip.at.toFixed(1)}, ${sd.field_width_m} m wide`
        : "between the strips: the field strip's bars, its moments not taken in the strip's peak";
  const b = sd.stations;
  return c.st < 0
    ? "outside the stations (the edge left out)"
    : `station S${c.st + 1}: ${b[c.st]} to ${b[c.st + 1]} m from the ${sd.from}, ${(b[c.st + 1] - b[c.st]).toFixed(2)} m wide`;
}

function zonesLegendHtml(view, list) {
  if (!list.length) return "";
  const sd = list[0].sd;
  const sw = (c) => `<i style="display:inline-block;width:12px;height:12px;border-radius:3px;background:${c};margin-right:4px;vertical-align:-1px"></i>`;
  if (view === "strips")
    return `<div class="heat-legend"><span>Column and field strips (reinforcement in ${esc(sd.along)} direction, M${sd.along === "X" ? "11" : "22"})</span>
      <p>${sw(STRIP_FILL[0])}column strip (C) on each pile line, ${sd.column_width_m} m wide · ${sw(STRIP_FILL[1])}field strip (F) between them, ${sd.field_width_m} m wide · ${sw(STRIP_FILL[2])}outside the strips' widths: the deck's edges past the outer pile lines, and gaps where pile lines are further apart than a column and a field strip (they take the nearest field strip's bars, their moments not counted in it)${list.some((q) => q.sd.corner) ? ` · ${sw(STRIP_FILL[3])}corner zone, designed on its own (the wedge round the corner and ${list.find((q) => q.sd.corner).sd.corner.length} m more each side, uniform, no strips)` : ""} · rings: piles · ${sw("rgba(150,158,168,0.22)")}no colour: deck not designed here (the 2 m left out at each end of the berth, set on the Sections tab)</p>
      <p>At each station every column strip is designed together, and every field strip, from the ${sd.across === "peak" ? "peak" : "average"} moment across the strip's width. Tap a square for its strip.</p></div>`;
  // Every part of a corner on the same stations: listed once.
  const same = list.length > 1 && list.every((q) => JSON.stringify(q.sd.stations.slice(1, -1)) === JSON.stringify(sd.stations.slice(1, -1)));
  const shown = same ? [{ key: "Every part (the same stations)", sd }] : list;
  return `<div class="heat-legend"><span>Stations along ${esc(sd.along)}, from the ${esc(sd.from)}</span><p>${shown
    .map(({ key, sd: q }) => `${list.length > 1 ? `<b>${esc(key)}:</b> ` : ""}${q.stations.slice(0, -1)
      .map((b0, i) => `${sw(`rgb(${STATION_TINTS[i % STATION_TINTS.length]})`)}S${i + 1} ${b0} to ${q.stations[i + 1]} m`).join(" · ")}`).join("<br>")}</p>
    <p>Each station takes the worst cut inside it, and every square of it gets that station's bars. At a corner the stations run round the corner zone, measured square to each part, so they meet at the line halving the corner. Rings: piles. ${sw("rgba(150,158,168,0.22)")}No colour: deck not designed here (the 2 m left out at each end of the berth, set on the Sections tab). Tap a square for its station.</p></div>`;
}

// The groups a governing pin is in: each station it holds a check of ("Part 2 · Station 4.00 to 8.00"),
// or "Other checks" (bars across the strips, punching, piles and walls).
function govGroups(p) {
  const out = new Set();
  for (const l of p.lines) {
    const m = /^Station [^,:]+ to [^,:]+/.exec(l.title);
    out.add(`${p.part ? `${p.part} · ` : ""}${m ? m[0] : "Other checks"}`);
  }
  return [...out];
}

function governingListHtml(g, pick = "") {
  if (!g) return `<div class="heat-legend"><p>Loading the governing points…</p></div>`;
  if (g.error) return `<div class="heat-legend"><p>${esc(g.error)}</p></div>`;
  if (!g.points?.length) return `<div class="heat-legend"><p>No governing points recorded for this element.</p></div>`;
  // Part by part, the stations in order, then the other checks.
  const order = (x) => {
    const [part, what] = x.includes(" · ") ? x.split(" · ") : ["", x];
    const st = /^Station ([-\d.,]+)/.exec(what);
    return [part, st ? parseFloat(st[1].replace(/,/g, "")) : 1e9];
  };
  const groups = [...new Set(g.points.flatMap(govGroups))].sort((a, b) => {
    const [pa, sa] = order(a), [pb, sb] = order(b);
    return pa === pb ? sa - sb : pa < pb ? -1 : 1;
  });
  const shown = g.points.filter((p) => !pick || govGroups(p).includes(pick));
  const stations = groups.some((x) => x.includes("Station "));
  const select = groups.length > 1
    ? `<label class="gov-pick">Show <select data-gov-pick><option value="">every point</option>${groups
      .map((x) => `<option value="${esc(x)}"${x === pick ? " selected" : ""}>${esc(x)}</option>`).join("")}</select></label>`
    : "";
  return `<div class="heat-legend gov-list"><span>Governing points: where each check is taken (most utilised first)</span>
    ${stations ? `<p>The deck in stations and strips: for each station, the pin of its bottom bars and of its top bars (the worse of its column and field strips) and of its shear. The bars across the strips, and punching for each pile type, are pinned once for the deck.</p>` : ""}
    ${select}<ol>${shown
    .map((p) => `<li value="${p.n}"><b>${p.part ? `${esc(p.part)} · ` : ""}X ${p.at[0]}, Y ${p.at[1]}, z ${p.at[2]} m</b>${p.lines
      .map((l) => `<div>${esc(l.title)}: ${esc(l.text)}</div>`).join("")}</li>`).join("")}</ol>
    <p>Pins: red over 1.0, amber 0.95 to 1.0, blue below. The squares are coloured by the bending and crack
    utilisation of their bars, so a shear or punching pin can stand on a lighter square. Hover or tap a pin for its values.</p></div>`;
}

function actionsLegendHtml(a, range) {
  if (!a) return `<div class="heat-legend"><span>Straining actions</span><p>Loading the Plaxis results…</p></div>`;
  if (a.error) return `<div class="heat-legend"><span>Straining actions</span><p>${esc(a.error)}</p></div>`;
  const act = a.actions.find((x) => x.key === a.action) || { label: a.action, unit: "", what: "" };
  const env = { env_abs: "envelope max & min (the larger in size, with its sign)", env_max: "envelope max", env_min: "envelope min" }[a.case];
  const title = `${act.label}, ${act.what} (${act.unit}): ${env || a.case}`;
  if (!range) return `<div class="heat-legend"><span>${esc(title)}</span><p>No results for this element in this case.</p></div>`;
  const [lo, hi] = range;
  if (hi - lo < 1e-9) return `<div class="heat-legend act-legend"><span>${esc(title)}</span><p>The same all over: ${fmtAct(lo)} ${esc(act.unit)}.</p></div>`;
  const stops = ACTION_RAMP.map(([t, c]) => `rgb(${c}) ${t * 100}%`).join(", ");
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => `<span style="left:${t * 100}%">${fmtAct(lo + t * (hi - lo))}</span>`).join("");
  const z = lo < 0 && hi > 0 ? (-lo / (hi - lo)) * 100 : null;
  const cell = a.kind === "frame" ? `${a.size} m steps down each member` : `${a.size} m squares on the plate`;
  return `<div class="heat-legend act-legend"><span>${esc(title)}</span>
    <div class="bar" style="background:linear-gradient(90deg, ${stops})">${z == null ? "" : `<i class="zero" style="left:${z}%" title="zero"></i>`}</div>
    <div class="ticks">${ticks}</div>
    <div class="grey">Least ${fmtAct(lo)} ${esc(act.unit)}, largest ${fmtAct(hi)} ${esc(act.unit)}${z == null ? "" : "; the white mark on the scale is zero"}.</div>
    <p>Plaxis values and signs (N as Plaxis gives it, not turned for concrete), with this section's load multipliers and working zone.
    Shown in ${cell}: each shows its node value of largest size, with its sign. Where the Plaxis mesh is coarser than the squares, a square with no node takes the nearest square's value (the readout says so).
    ${a.regions ? "Black lines: the parts the element is designed in, each named." : ""} ${a.combinations.length > a.design.length ? "Envelopes leave out the QP combinations; pick QP as a load case to see it." : ""}
    Hover, or tap on a phone, to read a value.</p></div>`;
}

// A plate whose Plaxis local axis points against the global one: said over the values, with the actions it
// turns the sign of and whether the one shown is one of them.
function reversedHtml(scene) {
  const [r1, r2] = [1, 2].map((k) => (scene.arrows || []).some((a) => a.reversed && a.label.startsWith(`${k} `)));
  if (!r1 && !r2) return "";
  const names = (r1 && r2 ? "Q13 and Q23" : `M12, N12 and ${r1 ? "Q13" : "Q23"}`);
  const which = [r1 && "1", r2 && "2"].filter(Boolean).join(" and ");
  const to = (scene.arrows || []).filter((a) => a.reversed).map((a) => a.short.split("= ")[1]).join(" and ");
  return `<div class="v3d-note"><b>Local axis ${which} of ${esc(scene.selected)} points to ${esc(to)} in this Plaxis model.</b>
    The picture shows Plaxis's own values. Read along +X and +Y, ${names} change sign; M11, M22, N1 and N2 do not. The design already allows for it.</div>`;
}

// A box as six shaded faces, drawn among the lines (fenders, bollards, blocks).
function solid(items, box, color, tip) {
  const [x0, x1] = box.X;
  const [y0, y1] = box.Y;
  const [z0, z1] = box.Z;
  const shade = (f) => {
    const c = color.match(/\w\w/g).map((h) => Math.round(parseInt(h, 16) * f));
    return `rgb(${c.join(",")})`;
  };
  // Square to a corner berth's face: its own plan corners, in order round it.
  const plan = box.plan || [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
  if (box.plan) {
    const at = (i, z) => [plan[i][0], plan[i][1], z];
    const sides = [0, 1, 2, 3].map((i) => [at(i, z0), at((i + 1) % 4, z0), at((i + 1) % 4, z1), at(i, z1), i % 2 ? 0.68 : 0.8]);
    const all = [[at(0, z1), at(1, z1), at(2, z1), at(3, z1), 1.0], ...sides, [at(0, z0), at(1, z0), at(2, z0), at(3, z0), 0.55]];
    for (const [a, b, c, d, f] of all) items.push({ kind: "quad", pts: [a, b, c, d], fill: shade(f), base: 0, stroke: false, site: true, tip });
    return;
  }
  const faces = [
    [[x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1], 1.0],
    [[x0, y0, z0], [x1, y0, z0], [x1, y0, z1], [x0, y0, z1], 0.8],
    [[x0, y1, z0], [x1, y1, z0], [x1, y1, z1], [x0, y1, z1], 0.8],
    [[x0, y0, z0], [x0, y1, z0], [x0, y1, z1], [x0, y0, z1], 0.68],
    [[x1, y0, z0], [x1, y1, z0], [x1, y1, z1], [x1, y0, z1], 0.68],
    [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0], 0.55],
  ];
  for (const [a, b, c, d, f] of faces) items.push({ kind: "quad", pts: [a, b, c, d], fill: shade(f), base: 0, stroke: false, site: true, tip });
}

// An element drawn extruded: its box's faces cut into tiles (so they sort among the piles), each face
// wound anticlockwise seen from outside so the faces turned away are left out when drawn.
const TILE = 2.5;
const AXES = { X: ["Y", "Z"], Y: ["Z", "X"], Z: ["X", "Y"] };
function extruded(box, color, common) {
  const tiles = [];
  const faces = {};
  const shade = { Z1: 1.0, Z0: 0.55, X0: 0.8, X1: 0.8, Y0: 0.68, Y1: 0.68 };
  for (const a of ["X", "Y", "Z"]) {
    const [u, v] = AXES[a];
    const cut = (k) => {
      const [lo, hi] = box[k];
      const n = Math.max(1, Math.ceil((hi - lo) / TILE - 1e-9));
      return Array.from({ length: n + 1 }, (_, i) => lo + ((hi - lo) * i) / n);
    };
    const us = cut(u);
    const vs = cut(v);
    for (const side of [0, 1]) {
      const c = color.match(/\w\w/g).map((h) => Math.round(parseInt(h, 16) * shade[a + side]));
      const fill = `rgb(${c.join(",")})`;
      const grid = [];
      for (let i = 1; i < us.length; i++) {
        const row = [];
        for (let j = 1; j < vs.length; j++) {
          const p = (uu, vv) => {
            const q = { [a]: box[a][side], [u]: uu, [v]: vv };
            return [q.X, q.Y, q.Z];
          };
          const pts = [p(us[i - 1], vs[j - 1]), p(us[i], vs[j - 1]), p(us[i], vs[j]), p(us[i - 1], vs[j])];
          const it = { kind: "quad", pts: side ? pts : pts.reverse(), fill, base: 0, stroke: false, cull: true, ...common };
          tiles.push(it);
          row.push(it);
        }
        grid.push(row);
      }
      faces[a + side] = { u, v, us, vs, grid };
    }
  }
  return { tiles, faces };
}

export function deformedLegendHtml(d) {
  const stops = DEFORM.map(([u, c]) => `rgb(${c}) ${u * 100}%`).join(", ");
  const max = fmt1(d.max_mm);
  const extra = [...(d.notes || []), ...(d.missing?.length ? [`No results for ${d.combination}: ${d.missing.join(", ")}.`] : [])];
  return `<div class="heat-legend"><span>Displacement, ${d.combination.replace(/</g, "&lt;")} (estimate)</span>
    <div class="bar" style="background:linear-gradient(90deg, ${stops})"></div>
    <div class="ticks"><span>0</span><span style="left:50%">${fmt1(d.max_mm / 2)}</span><span style="left:100%;white-space:nowrap">${max} mm</span></div>
    <p>The whole structure moved by the Design tab's estimate (curvature M / EI integrated twice down each pile and wall,
    held as set there: ${d.settings?.toe === "tied" ? "tied at the deck" : d.settings?.toe === "firm_soil" ? "held at the toe and the firm soil level" : "fixed at the toe"}),
    ${d.settings?.baseline ? `the movement after ${d.settings.baseline.replace(/</g, "&lt;")},` : "the total movement,"} enlarged by the scale shown.
    The deck moves sideways with the pile heads (${fmt1(d.deck_shift_mm[0])} mm in X, ${fmt1(d.deck_shift_mm[1])} mm in Y) and bends
    between the supports of each 1 m strip. The soil's face against the wall follows the wall; the ground's own movement is not
    in the estimate. Not a Plaxis displacement result. Faint: the structure as built.</p>${extra.map((t) => `<p class="grey">${t.replace(/</g, "&lt;")}</p>`).join("")}</div>`;
}

// Yaw from the sea side: the berth's frame says where the sea is (X+ when it is not known). The plan
// always has Plaxis X down the screen.
const PRESETS = {
  "3D": { yaw: 0.7, pitch: 0.42, sea: true },
  Plan: { yaw: 0, pitch: Math.PI / 2 - 1e-4 },
  "From the sea": { yaw: 0, pitch: 0.12, sea: true },
  "Along the quay": { yaw: Math.PI / 2, pitch: 0.12, sea: true },
};
const ICON = (d) => `<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
const extent = (pts) => {
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (const p of pts) for (let k = 0; k < 3; k++) {
    if (p[k] < lo[k]) lo[k] = p[k];
    if (p[k] > hi[k]) hi[k] = p[k];
  }
  return pts.length ? { lo, hi } : { lo: [0, 0, 0], hi: [1, 1, 1] };
};

// Why a slab square shows the squares round it (triton/design/slabs.py GAP_WHY).
export const GAP_WHY = {
  pile: "Over a pile head: the results inside the pile are FE peaks in the connection and are left out, so this square shows the worst of the squares round it (the pile faces, where the bars are designed)",
  "no node": "No Plaxis node falls in this square (the Plaxis mesh is coarser than the 1 m grid here), so it shows the worst of the squares round it",
};

const square = (x, y, z, h) => [[x - h, y - h, z], [x + h, y - h, z], [x + h, y + h, z], [x - h, y + h, z]];

const areaOf = (pts) => Math.abs(pts.reduce((s, p, i) => { const q = pts[(i + 1) % pts.length]; return s + p[0] * q[1] - q[0] * p[1]; }, 0)) / 2;

// A convex panel cut to a convex outline (both anticlockwise in plan).
function clipTo(pts, poly) {
  let out = pts;
  poly.forEach(([x0, y0], i) => {
    const [x1, y1] = poly[(i + 1) % poly.length];
    const side = (p) => (x1 - x0) * (p[1] - y0) - (y1 - y0) * (p[0] - x0);
    const next = [];
    out.forEach((p, k) => {
      const q = out[(k + 1) % out.length];
      const a = side(p), b = side(q);
      if (a >= 0) next.push(p);
      if (a * b < 0) next.push(p.map((v, j) => v + ((q[j] - v) * a) / (a - b)));
    });
    out = next;
  });
  return out;
}

// How far a plan point is from a corner berth's quay face (inland +), from the straight nearest to it.
function faceOffset(face, fr, p) {
  const land = fr.across === "X" ? [fr.inland, 0] : [0, fr.inland];
  let best = [Infinity, 0];
  for (let i = 1; i < face.length; i++) {
    const [a, b] = [face[i - 1], face[i]];
    const L = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1e-9;
    const t = [(b[0] - a[0]) / L, (b[1] - a[1]) / L];
    let n = [-t[1], t[0]];
    if (n[0] * land[0] + n[1] * land[1] < 0) n = [-n[0], -n[1]];
    const s = (p[0] - a[0]) * t[0] + (p[1] - a[1]) * t[1];
    const d = (p[0] - a[0]) * n[0] + (p[1] - a[1]) * n[1];
    const past = Math.max(i > 1 ? -s : 0, 0) + Math.max(i < face.length - 1 ? s - L : 0, 0);
    const gap = Math.hypot(past, d);
    if (gap < best[0]) best = [gap, d];
  }
  return best[1];
}

// Plan distance from a point to a plate's box (0 inside it).
function plateGap(p, x0, y0) {
  let [x, y] = [x0, y0];
  if (p.turn) {
    // A corner berth's part: its box is in its turned frame (turnBack's inverse brings the point in).
    const a = (p.turn.deg * Math.PI) / 180;
    const [px, py] = p.turn.pivot;
    const dx = x0 - px, dy = y0 - py;
    [x, y] = [px + Math.cos(a) * dx - Math.sin(a) * dy, py + Math.sin(a) * dx + Math.cos(a) * dy];
  }
  return Math.hypot(Math.max(p.X[0] - x, 0, x - p.X[1]), Math.max(p.Y[0] - y, 0, y - p.Y[1]));
}

export class View3D {
  constructor(host, { height = 460, compact = false, legend = true, onSite = null, deformed = null, modes = null, actions = null, governing = null } = {}) {
    this.host = host;
    // async ({element, case, action}) => the element's straining actions (the Design tab's views only)
    this.loadActions = actions;
    // async ({element}) => where the element's design is governed (the Design tab's views only)
    this.loadGoverning = governing;
    this.actCase = "env_abs";
    this.actAction = "";
    this.modes = modes; // the colour choices this view offers (default: all)
    this.legend = legend;
    this.onSite = onSite; // (changes) => saved to the section's site settings
    this.loadDeformed = deformed; // async (combination) => the section's deformed shape
    this.def = null;
    this.phase = 0;
    this.labels = !compact;
    host.classList.add("view3d");
    host.innerHTML = `<div class="v3d-bar">${Object.keys(PRESETS)
      .map((k) => `<button class="quiet" data-preset="${k}">${k}</button>`)
      .join("")}
      <span class="v3d-mode"><select data-mode aria-label="Colour by"><option value="util">Utilisation</option>
      <option value="tension">Tension zones</option><option value="crack">Crack width (QP)</option>
      <option value="cost">Cost</option><option value="rebar">Reinforcement ratio</option>
      <option value="actions">Straining actions</option><option value="governing">Governing points</option>
      <option value="strips">Column and field strips</option><option value="stations">Stations</option></select>
      <select data-case aria-label="Load case or envelope" hidden></select>
      <select data-action aria-label="Straining action" hidden></select>
      <select data-combo aria-label="Combination" hidden></select>
      <select data-dir aria-label="Slab bar direction" hidden><option value="x">Slabs: reinforcement in X direction (M11)</option>
      <option value="y">Slabs: reinforcement in Y direction (M22)</option></select></span></div>
      <div class="v3d-bar v3d-site"><label class="toggle"><input type="checkbox" data-labels ${this.labels ? "checked" : ""}> Labels</label>
      <label class="toggle"><input type="checkbox" data-show="extrude"> Extrude elements</label>
      <label class="toggle">Soil <select data-soil aria-label="Soil">
      <option value="hidden">Hidden</option><option value="half">50%</option><option value="full">Full</option></select></label>
      <label class="toggle"><input type="checkbox" data-show="water"> Water</label><details class="v3d-levels" hidden><summary>Levels</summary><span class="v3d-waters" data-waters></span></details>
      <label class="toggle"><input type="checkbox" data-show="furniture"> Fenders and bollards</label>
      <label class="toggle"><input type="checkbox" data-show="crane"> STS crane</label>
      <label class="toggle" data-exrow>Existing <select data-existing aria-label="Existing structure">
      <option value="show">Show</option><option value="see_through">See-through</option><option value="hidden">Hide</option></select></label>
      <span class="v3d-def" ${deformed ? "" : "hidden"}><select data-def aria-label="Deformed shape"><option value="">Deformed shape: off</option></select>
      <select data-scale aria-label="Displacement scale" hidden><option value="auto">Scale: auto</option>
      ${[1, 10, 50, 100, 200, 500, 1000, 2000].map((k) => `<option value="${k}">× ${k}</option>`).join("")}</select>
      <button class="quiet" data-anim hidden>Animate</button><span class="status" data-defstat></span></span></div>
      <div class="v3d-stage" style="--v3d-h:${height}px"><canvas></canvas>
      <div class="v3d-tools"><button type="button" data-zoom="1.35" title="Zoom in" aria-label="Zoom in">${ICON("M10 4v12M4 10h12")}</button>
      <button type="button" data-zoom="0.74" title="Zoom out" aria-label="Zoom out">${ICON("M4 10h12")}</button>
      <button type="button" data-fit title="Fit view" aria-label="Fit view">${ICON("M3 7V3h4M13 3h4v4M17 13v4h-4M7 17H3v-4M7.5 7.5h5v5h-5z")}</button>
      <button type="button" data-cut title="Cut through the quay" aria-label="Cut through the quay" aria-pressed="false" ${painter() ? "" : "hidden"}>${ICON("M3 14l7 3 7-3M3 6l7-3 7 3-7 3zM3 6v8M17 6v8M10 9v8")}</button>
      <button type="button" data-save title="Save the picture" aria-label="Save the picture">${ICON("M10 3v9M6 9l4 4 4-4M4 17h12")}</button>
      <button type="button" data-full title="Full screen" aria-label="Full screen" aria-pressed="false">${ICON("M12 3h5v5M17 3l-6 6M8 17H3v-5M3 17l6-6")}</button></div>
      <div class="v3d-cut" hidden><select data-cutway aria-label="Cut direction"><option value="along">Section across the quay</option>
      <option value="across">Section along the quay</option></select>
      <input type="range" min="0" max="1000" value="500" data-cutat aria-label="Where the cut is"><button type="button" class="quiet" data-cutflip>Other side</button><output data-cutout></output></div>
      <div class="v3d-tip" hidden></div></div><div class="v3d-legend"></div>`;
    this.canvas = host.querySelector("canvas");
    this.tip = host.querySelector(".v3d-tip");
    this.cam = { ...PRESETS["3D"], scale: 1, panX: 0, panY: 0 };
    this.items = [];
    this.preset = "3D";
    host.querySelectorAll("[data-preset]").forEach((b) => (b.onclick = () => this._go(b.dataset.preset)));
    host.querySelectorAll("[data-zoom]").forEach((b) => (b.onclick = () => this._glide(() => this._zoom(Number(b.dataset.zoom), this.w / 2, this.h / 2))));
    host.querySelector("[data-full]").onclick = () => this._full(!host.classList.contains("full"));
    host.querySelector("[data-save]").onclick = () => this._savePicture();
    this._wireCut();
    host.querySelector("[data-fit]").onclick = () => this._glide(() => this.fit(this.fitExtra || []));
    host.querySelector("[data-labels]").onchange = (e) => {
      this.labels = e.target.checked;
      this.draw();
    };
    const prefs = View3D.prefs;
    for (const key of ["mode", "combo", "dir"]) {
      host.querySelector(`[data-${key}]`).onchange = (e) => {
        // Straining actions stay on this view only: each one fetches its element's results.
        const own = OWN_MODES.includes(e.target.value);
        if (key === "mode") this.ownMode = own ? e.target.value : null;
        if (key !== "mode" || !own) prefs[key] = e.target.value;
        this._controls();
        this._build();
        this.draw();
      };
    }
    host.querySelector("[data-case]").onchange = (e) => {
      this.actCase = e.target.value;
      this._loadActions();
    };
    host.querySelector("[data-action]").onchange = (e) => {
      this.actAction = e.target.value;
      this._loadActions();
    };
    host.querySelector("[data-soil]").onchange = (e) => this._site({ soil: e.target.value });
    host.querySelector("[data-existing]").onchange = (e) => this._site({ existing: e.target.value });
    host.querySelectorAll("[data-show]").forEach((b) => (b.onchange = () => this._site({ [b.dataset.show]: b.checked })));
    host.querySelector("[data-def]").onchange = (e) => this._deform(e.target.value);
    host.querySelector("[data-scale]").onchange = (e) => {
      View3D.prefs.defScale = e.target.value;
      this.draw();
    };
    host.querySelector("[data-anim]").onclick = () => this._animate(!this.anim);
    this._wire();
    new ResizeObserver(() => {
      // The same view in a box of another size (full screen, the phone turned): kept in proportion.
      const was = [this.w, this.h];
      this._size();
      if (this.scene && was[0] && (was[0] !== this.w || was[1] !== this.h)) {
        const [a, b] = this.span || [1, 1];
        const f = Math.min(this.w / a, this.h / b) / Math.min(was[0] / a, was[1] / b);
        this.cam.scale *= f;
        this.cam.panX *= f;
        this.cam.panY *= f;
      }
      this.draw();
    }).observe(this.canvas);
    this.redraw = () => (this.canvas.isConnected ? this.draw() : painter()?.again.delete(this.redraw));
    painter()?.again.add(this.redraw);
  }

  // Where the eye is for the sea side: the angle in plan from the structure out to sea.
  _seaYaw() {
    const fr = this.scene?.site?.frame;
    if (!fr) return 0;
    return fr.across === "X" ? (fr.inland > 0 ? Math.PI : 0) : fr.inland > 0 ? -Math.PI / 2 : Math.PI / 2;
  }

  _face(name) {
    const p = PRESETS[name];
    this.preset = name;
    this.cam.yaw = p.yaw + (p.sea ? this._seaYaw() : 0);
    this.cam.pitch = p.pitch;
  }

  _go(name) {
    this._glide(() => {
      this._face(name);
      this.fit(this.fitExtra || []);
    });
  }

  // Moves the camera there over a third of a second, so the eye keeps its place.
  _glide(change) {
    const from = { ...this.cam };
    this.quietDraw = true;
    change();
    this.quietDraw = false;
    const to = { ...this.cam };
    this.gliding = null;
    if (!painter() || matchMedia("(prefers-reduced-motion: reduce)").matches) return this.draw();
    const turn = Math.atan2(Math.sin(to.yaw - from.yaw), Math.cos(to.yaw - from.yaw));
    const start = performance.now();
    const me = (this.gliding = {});
    const step = () => {
      if (this.gliding !== me) return;
      const t = Math.min(1, (performance.now() - start) / 320);
      const e = 1 - (1 - t) ** 3;
      for (const k of ["pitch", "panX", "panY"]) this.cam[k] = from[k] + (to[k] - from[k]) * e;
      this.cam.scale = from.scale * (to.scale / from.scale) ** e;
      this.cam.yaw = from.yaw + turn * e;
      if (t >= 1) {
        Object.assign(this.cam, to);
        this.gliding = null;
      }
      this.draw();
      if (t < 1) requestAnimationFrame(step);
    };
    step();
  }

  // One drawing a frame however many times the pointer moved.
  _soon() {
    if (this.waiting) return;
    this.waiting = requestAnimationFrame(() => {
      this.waiting = 0;
      this.draw();
    });
  }

  _zoom(f, x, y) {
    const to = Math.max(0.05, Math.min(2000, this.cam.scale * f));
    f = to / this.cam.scale;
    this.cam.scale = to;
    this.cam.panX -= (x - this.w / 2 - this.cam.panX) * (f - 1);
    this.cam.panY -= (y - this.h / 2 - this.cam.panY) * (f - 1);
  }

  // The view over the whole window (a phone's browser has no full screen for a part of a page).
  _full(on) {
    this.host.classList.toggle("full", on);
    document.documentElement.classList.toggle("v3d-full", on);
    const b = this.host.querySelector("[data-full]");
    b.setAttribute("aria-pressed", on);
    b.title = b.ariaLabel = on ? "Close full screen" : "Full screen";
    if (on && !this.onKey) {
      this.onKey = (e) => {
        if (!this.canvas.isConnected) this._unkey();
        else if (e.key === "Escape") this._full(false);
      };
      // Another tab opened from under it: the page scrolls again.
      window.addEventListener("hashchange", (this.onLeave = () => this._full(false)));
      window.addEventListener("keydown", this.onKey);
    } else if (!on) this._unkey();
  }

  _unkey() {
    document.documentElement.classList.remove("v3d-full");
    window.removeEventListener("keydown", this.onKey);
    window.removeEventListener("hashchange", this.onLeave);
    this.onKey = null;
  }

  _savePicture() {
    this.pixelRatio = Math.max(2, window.devicePixelRatio || 1);
    this.draw();
    this.canvas.toBlob((blob) => {
      this.pixelRatio = null;
      this.draw();
      if (!blob) return;
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `Triton 3D ${this.scene?.selected || "section"} ${this.preset || "view"}.png`.replace(/[^\w. ()-]+/g, "-");
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    });
  }

  // A cut through the structure, moved with a slider: what stands before it is taken away.
  _wireCut() {
    const q = (x) => this.host.querySelector(x);
    this.cut = null;
    const read = () => {
      this.cut = { way: q("[data-cutway]").value, t: Number(q("[data-cutat]").value) / 1000, flip: this.cut?.flip || false };
      this.draw();
    };
    q("[data-cut]").onclick = () => {
      const on = !this.cut;
      q(".v3d-cut").hidden = !on;
      q("[data-cut]").setAttribute("aria-pressed", on);
      if (on) read();
      else {
        this.cut = null;
        this.draw();
      }
    };
    q("[data-cutway]").onchange = read;
    q("[data-cutat]").oninput = read;
    q("[data-cutflip]").onclick = () => {
      this.cut.flip = !this.cut.flip;
      this.draw();
    };
  }

  // The cut as a plane, [x, y, z, w]: what is kept has dot(xyz, p) >= w. The side towards the eye goes.
  cutPlane() {
    if (!this.cut || !this.bounds) return null;
    const { lo, hi } = this.bounds;
    const fr = this.scene?.site?.frame;
    const along = fr ? (fr.along === "X" ? 0 : 1) : hi[1] - lo[1] >= hi[0] - lo[0] ? 1 : 0;
    const k = this.cut.way === "along" ? along : 1 - along;
    const at = lo[k] + (hi[k] - lo[k]) * this.cut.t;
    const eye = this._basis().toward[k] > 0 ? -1 : 1;
    const side = this.cut.flip ? -eye : eye;
    const out = this.host.querySelector("[data-cutout]");
    const text = `${"XY"[k]} ${at.toFixed(1)} m`;
    if (out.textContent !== text) out.textContent = text;
    const n = [0, 0, 0];
    n[k] = side;
    return [...n, side * at];
  }

  // Site switches: drawn at once, and kept on the section (never a design input).
  _site(change) {
    Object.assign(this.siteView, change);
    if ("water" in change) this.host.querySelector(".v3d-levels").hidden = !change.water || !((this.scene?.site?.water || []).length > 1);
    this.onSite?.(change);
    this._build();
    this.draw();
  }

  _siteControls() {
    const site = this.scene?.site;
    const bar = this.host.querySelector(".v3d-site");
    if (!site?.soil) {
      bar.querySelectorAll("label").forEach((l) => (l.hidden = !l.querySelector("[data-labels]")));
      return;
    }
    this.host.querySelector("[data-soil]").value = this.siteView.soil;
    this.host.querySelector("[data-existing]").value = this.siteView.existing || "see_through";
    this.host.querySelector("[data-exrow]").hidden = !site.existing;
    // Several named water levels: a switch for each.
    const waters = this.host.querySelector("[data-waters]");
    const hidden = new Set(this.siteView.water_hidden || []);
    const list = site.water || [];
    waters.innerHTML = list.length > 1
      ? list.map((w, i) => `<label class="toggle"><input type="checkbox" data-water="${i}" ${hidden.has(w.name) ? "" : "checked"}>
        ${w.name.replace(/</g, "&lt;")} (${w.level} m)</label>`).join("")
      : "";
    this.host.querySelector(".v3d-levels").hidden = !this.siteView.water || list.length < 2;
    waters.querySelectorAll("[data-water]").forEach((b) => (b.onchange = () => {
      const off = list.filter((w, i) => !waters.querySelector(`[data-water="${i}"]`).checked).map((w) => w.name);
      this._site({ water_hidden: off });
    }));
    this.host.querySelectorAll("[data-show]").forEach((b) => {
      b.checked = !!this.siteView[b.dataset.show];
      b.closest("label").hidden = (b.dataset.show === "crane" && !site.crane) || (b.dataset.show === "furniture" && !site.furniture?.length);
    });
  }

  // The deformed shape for a combination ("" for none), loaded once per combination.
  async _deform(combo) {
    View3D.prefs.defCombo = combo;
    const stat = this.host.querySelector("[data-defstat]");
    this.def = null;
    if (combo && this.loadDeformed) {
      const began = Date.now();
      const tick = () => (stat.textContent = `Working out the deformed shape… ${Math.round((Date.now() - began) / 1000)} s`);
      tick();
      const timer = setInterval(tick, 1000);
      try {
        this.def = await this.loadDeformed(combo);
        stat.textContent = "";
      } catch (e) {
        stat.textContent = e.message;
      } finally {
        clearInterval(timer);
      }
    } else stat.textContent = "";
    this._defControls();
    this._controls();
    this._build();
    this.draw();
  }

  _defControls() {
    const sel = this.host.querySelector("[data-def]");
    const combos = this.def?.combinations || this.combos || [];
    if (combos.length) this.combos = combos;
    sel.innerHTML = `<option value="">Deformed shape: off</option>${(this.combos || [View3D.prefs.defCombo].filter(Boolean))
      .map((c) => `<option value="${c.replace(/"/g, "&quot;")}">Deformed: ${c.replace(/</g, "&lt;")}</option>`).join("")}`;
    sel.value = this.def ? this.def.combination : "";
    const on = !!this.def;
    this.host.querySelector("[data-scale]").hidden = !on;
    this.host.querySelector("[data-scale]").value = View3D.prefs.defScale;
    this.host.querySelector("[data-anim]").hidden = !on;
    if (!on) this._animate(false);
  }

  _animate(on) {
    this.anim = on;
    const b = this.host.querySelector("[data-anim]");
    b.textContent = on ? "Stop" : "Animate";
    if (!on) {
      this.phase = 0;
      this.draw();
      return;
    }
    let last = performance.now();
    const step = (t) => {
      if (!this.anim || !document.body.contains(this.canvas)) return (this.anim = false);
      this.phase += ((t - last) / 2000) * 2 * Math.PI; // one cycle in 2 s
      last = t;
      this.draw();
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  // scene: { elements: [{element, type, kind, lines?, box?}], bands: {element: [[x,y,z,u]]},
  //          selected: name|null, arrows: [{from:[x,y,z], dir:[x,y,z], label}], focus: name|null }
  //          tension: {element: {kind, points, combinations, codes}} for the "Tension zones" mode
  //          crack: {element: [[x,y,z,wk/limit,size?]]} for the "Crack width" mode
  setScene(scene) {
    this.scene = scene;
    this.siteView = { ...(scene.site?.site || {}) };
    this._siteControls();
    if (this.loadDeformed && !this.combos) {
      // The combinations to pick from, and the shape picked before on this page.
      this.combos = [];
      if (View3D.prefs.defCombo) this._deform(View3D.prefs.defCombo);
      else
        this.loadDeformed("")
          .then((d) => {
            this.combos = d?.combinations || [];
            this._defControls();
          })
          .catch(() => {});
    }
    this._controls();
    this._build();
    if (!this.placed) this._face(this.preset);
    this.placed = true;
    this.fit();
  }

  // New cost or reinforcement values (the Costing tab's inputs changed): redrawn from the same camera.
  setValues(patch) {
    if (!this.scene) return;
    Object.assign(this.scene, patch);
    this._controls();
    this.update(this.scene);
  }

  // The site (seabed, water, soil, furniture) once it has loaded, drawn from the same camera: the
  // element is shown first, as the site can take a while after an update.
  setSite(site) {
    if (!this.scene || !site) return;
    this.siteView = { ...(site.site || {}) };
    this.update({ ...this.scene, site });
    // Now the sea's side is known: turned to it unless the user has already turned the view.
    if (this.preset && PRESETS[this.preset].sea && this._seaYaw()) {
      this._face(this.preset);
      this.fit();
    }
    this._siteControls();
  }

  // A new scene drawn from the same camera and centre (an animation's next frame).
  update(scene) {
    const keep = this.center && { center: this.center, bounds: this.bounds, size: this.size };
    this.scene = scene;
    this._build();
    if (keep) Object.assign(this, keep);
    this.draw();
  }

  _controls() {
    const prefs = View3D.prefs;
    const tz = Object.values(this.scene?.tension || {});
    const combos = [...new Set(tz.flatMap((t) => t.combinations || []))];
    if (prefs.combo && !combos.includes(prefs.combo)) prefs.combo = "";
    const ck = Object.values(this.scene?.crack || {}).filter((b) => b?.length);
    const rb = Object.values(this.scene?.rebar || {}).filter((b) => b?.length);
    const has = { util: true, tension: tz.length > 0, crack: ck.length > 0, cost: !!this.scene?.cost, rebar: rb.length > 0, actions: !!this.loadActions,
      governing: !!this.loadGoverning, strips: this._strips().length > 0, stations: this._strips().length > 0 };
    const modes = this.modes || Object.keys(has).filter((k) => !OWN_MODES.includes(k) || has[k]);
    const mode = this.host.querySelector("[data-mode]");
    for (const o of mode.options) {
      o.hidden = !modes.includes(o.value);
      o.disabled = o.hidden || !has[o.value];
    }
    mode.disabled = [...mode.options].filter((o) => !o.disabled).length < 2;
    mode.title = mode.disabled ? "Run the design to see the other colours" : "";
    this.view = this.ownMode && has[this.ownMode]
      ? this.ownMode
      : modes.includes(prefs.mode) && has[prefs.mode] && !OWN_MODES.includes(prefs.mode) ? prefs.mode : modes.find((m) => has[m]) || modes[0];
    this.range = this.view === "cost"
      ? span(Object.values(this.scene.cost?.values || {}).map((v) => v.value))
      : this.view === "rebar"
        ? span(rb.flat().map((r) => r[3]))
        : null;
    mode.value = this.view;
    const on = this.view === "tension";
    const combo = this.host.querySelector("[data-combo]");
    combo.innerHTML = `<option value="">Envelope of all combinations</option>${combos
      .map((c) => `<option value="${c.replace(/"/g, "&quot;")}">${c.replace(/</g, "&lt;")}</option>`)
      .join("")}`;
    combo.value = prefs.combo;
    combo.hidden = !on;
    const dir = this.host.querySelector("[data-dir]");
    dir.value = prefs.dir;
    dir.hidden = !on || !tz.some((t) => t.kind === "slab");
    const acting = this.view === "actions";
    const cs = this.host.querySelector("[data-case]");
    const as = this.host.querySelector("[data-action]");
    cs.hidden = as.hidden = !acting;
    const govern = this.view === "governing";
    const zoning = this.view === "strips" || this.view === "stations";
    this.host.classList.toggle("acting", acting || govern || zoning); // the site switches have nothing to show then
    if (govern) this._loadGoverning();
    if (acting) {
      const a = this.act?.actions ? this.act : null;
      const opt = (v, t, title = "") => `<option value="${esc(v)}"${title ? ` title="${esc(title)}"` : ""}>${esc(t)}</option>`;
      cs.innerHTML = opt("env_abs", "Envelope max & min") + opt("env_max", "Envelope max") + opt("env_min", "Envelope min") +
        (a ? `<optgroup label="Load case">${a.combinations.map((c) => opt(c, c)).join("")}</optgroup>` : "");
      cs.value = this.actCase;
      as.innerHTML = a ? a.actions.map((x) => opt(x.key, `${x.label} (${x.unit})`, x.what)).join("") : opt("", "Loading…");
      as.value = a ? a.action : "";
      as.disabled = !a;
      this._loadActions();
    }
    this.host.querySelector(".v3d-legend").innerHTML = acting
      ? reversedHtml(this.scene) + actionsLegendHtml(this.act, this.actRange)
      : govern
      ? legendHtml() + governingListHtml(this.gov, this.govPick)
      : zoning
      ? zonesLegendHtml(this.view, this._strips())
      : this.def
      ? deformedLegendHtml(this.def)
      : on
      ? tensionLegendHtml()
      : this.view === "crack"
        ? crackLegendHtml()
        : this.view === "cost"
          ? this.range
            ? rampLegendHtml("Cost", this.range, this.scene.cost.unit, this.scene.cost.note || "no cost yet")
            : `<div class="heat-legend"><span>Cost</span><p>${esc(this.scene.cost?.note || "No costs yet.")}</p></div>`
          : this.view === "rebar"
            ? rampLegendHtml("Reinforcement ratio", this.range || [0, 0], "kg of bars and links per m³ of concrete (hover for the % of steel)",
              "steel sections (no bars), or not designed yet. Piles zone by zone, slabs square by square (bars only), beams and infills as one value")
            : this.legend
          ? legendHtml()
          : "";
    const out = Object.entries(this.scene.outside || {}).filter(([, w]) => w.piles?.length);
    if (out.length && !acting && !govern && !zoning && this.legend)
      this.host.querySelector(".v3d-legend").insertAdjacentHTML("beforeend", `<div class="heat-legend"><div class="grey"><i style="background:rgba(${GREY},${OUT_ALPHA});border:1px solid rgba(${GREY},0.8)"></i> pale piles: outside the deck and beams, left out of the design (${out.map(([n, w]) => `${esc(n)}: ${w.piles.length}`).join(", ")})</div></div>`);
    const arrows = govern ? [] : (this.scene.arrows || []).filter((x) => x.short);
    if (arrows.length)
      this.host.querySelector(".v3d-legend").insertAdjacentHTML("beforeend", `<div class="heat-legend"><span>Local axes of ${esc(this.scene.selected || "")} (the arrows on the picture; the X Y Z key in the corner shows where Plaxis's X and Y point)</span><p>${arrows.map((x) => esc(x.label)).join("<br>")}</p></div>`);
    const gp = this.host.querySelector("[data-gov-pick]");
    if (gp)
      gp.onchange = () => {
        this.govPick = gp.value;
        this._controls();
        this._build();
        this.draw();
      };
    this.onMode?.(this.view);
  }

  // Whether the design left this pile out, standing outside the model's deck and beams (design/edges.py).
  _leftOut(element, x, y) {
    return !!this.scene.outside?.[element]?.piles?.some(([a, b]) => Math.hypot(a - x, b - y) < 0.05);
  }

  // A plate's 1 m squares with the ones the results leave out inside it: a row no Plaxis node falls in, and
  // the squares the line halving a corner cuts. Each shows the worse of the squares beside it.
  _whole(e, rows) {
    if (!rows?.length || !rows[0][4] || !e.box) return rows || [];
    const kept = (this.wholes ||= new WeakMap()).get(rows);
    if (kept) return kept;
    const size = rows[0][4], [x0, y0] = rows[0];
    const at = new Map(rows.map((r) => [`${Math.round((r[0] - x0) / size)},${Math.round((r[1] - y0) / size)}`, r]));
    const get = (i, j) => at.get(`${i},${j}`);
    const add = new Map();
    const poly = e.outline;
    const inside = (x, y) => !poly || poly.every(([ax, ay], i) => {
      const [bx, by] = poly[(i + 1) % poly.length];
      return (bx - ax) * (y - ay) - (by - ay) * (x - ax) >= 0;
    });
    for (const key of at.keys()) {
      const [i, j] = key.split(",").map(Number);
      for (const [di, dj] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        const [a, b] = [i + di, j + dj], to = `${a},${b}`;
        if (at.has(to) || add.has(to)) continue;
        const x = x0 + a * size, y = y0 + b * size;
        const across = get(a + di, b + dj) || get(a + 2 * di, b + 2 * dj);
        if (!(inside(x, y) ? across : poly && areaOf(clipTo(square(x, y, 0, size / 2), poly)) > 0.12 * size * size)) continue;
        const near = [[1, 0], [-1, 0], [0, 1], [0, -1]].map(([p, q]) => get(a + p, b + q)).filter((r) => r && r[3] != null);
        if (near.length < (inside(x, y) ? 1 : 2)) continue; // a lone neighbour is the model's outer end
        const worst = near.reduce((p, q) => (q[3] > p[3] ? q : p));
        add.set(to, Object.assign([...worst], { 0: +x.toFixed(3), 1: +y.toFixed(3), 5: "no node" }));
      }
    }
    const out = add.size ? [...rows, ...add.values()] : rows;
    this.wholes.set(rows, out);
    return out;
  }

  // Bands of an element as [x, y, z, value, size?] and how to paint a value.
  _source(e) {
    const src = this._bands(e);
    return e.type === "slab" && !["strips", "stations"].includes(this.view) ? { ...src, bands: this._whole(e, src.bands) } : src;
  }

  _bands(e) {
    const k = e.key || e.element;
    const ramp = (u) => {
      const r = this.range;
      return u == null || !r ? `rgb(${GREY})` : heat(r[1] > r[0] ? (u - r[0]) / (r[1] - r[0]) : 0.5);
    };
    if (this.view === "cost") {
      // One value over the element: its cost per metre of berth.
      const c = this.scene.cost?.values?.[e.element];
      const b = this.scene.bands?.[k] || [];
      return { bands: c?.value == null ? [] : b.map((r) => [r[0], r[1], r[2], c.value, r[4], r[5]]), color: ramp, words: () => c.tip };
    }
    if (this.view === "rebar") {
      return {
        bands: this.scene.rebar?.[k] || [],
        color: ramp,
        words: (u, r) => (u == null ? "no bars here" : `${Math.round(u)} kg/m³ of reinforcement${r?.[6] != null ? `, ${r[6].toFixed(2)}% steel by volume` : ""}`),
      };
    }
    if (this.view === "crack") {
      const pct = (u) => `crack width ${Math.round(u * 100)}% of the limit (worst QP combination)`;
      return { bands: this.scene.crack?.[e.key || e.element] || [], color: heat, words: pct };
    }
    if (this.view === "strips" || this.view === "stations") {
      const sd = this.scene.strips?.[k];
      if (!sd) return { bands: [], color: heat, words: null };
      const strips = this.view === "strips";
      const cat = (c) => (strips ? { column: 0, field: 1, between: 2, corner: 3 }[c.strip.kind] : c.st < 0 ? null : c.st);
      const bands = this._whole(e, this.scene.bands?.[k]).map((r) => {
        const c = stripCell(sd, r[0], r[1]);
        return [r[0], r[1], r[2], cat(c), r[4], r[5], c, c.strip.kind === "corner" ? null : cellPieces(sd, r[0], r[1], r[4], strips, cat)];
      });
      return {
        bands,
        color: (u) => (u == null ? `rgb(${GREY})` : strips ? STRIP_FILL[u] : `rgb(${STATION_TINTS[u % STATION_TINTS.length]})`),
        words: (u, r) => zoneWords(sd, r[6], strips),
      };
    }
    if (this.view !== "tension") {
      return { bands: this.scene.bands?.[e.key || e.element] || [], color: heat, words: null };
    }
    const t = this.scene.tension?.[e.key || e.element];
    if (!t) return { bands: [], color: heat, words: null };
    const { combo, dir } = View3D.prefs;
    const codes = t.codes?.[combo] ?? null;
    const bands = t.points.map((p, i) => {
      const ch = codes ? codes[i] : " ";
      return [p[0], p[1], p[2], ch && ch !== " " ? ch.charCodeAt(0) - 48 : null, p[3], p[4]];
    });
    const state = (v) => tensionState(t.kind, v, dir);
    return {
      bands,
      color: (v) => (v == null ? `rgb(${GREY})` : TENSION[state(v)[0]]),
      words: (v) => (v == null ? "no result" : state(v)[1]) + ` (${combo || "envelope"})`,
    };
  }

  _build() {
    const { selected } = this.scene;
    const stage = this.scene.stage;
    // A construction stage: only what is built so far.
    // Straining actions: the element on its own, nothing else drawn.
    const acting = this.view === "actions";
    const govern = this.view === "governing" || this.view === "strips" || this.view === "stations";
    const elements = acting ? [] : govern ? this.scene.elements.filter((e) => e.element === selected) : stage ? this.scene.elements.filter((e) => stage.elements[e.element]) : this.scene.elements;
    const sizes = this.siteView?.extrude !== false ? this.scene.site?.sizes || null : null;
    this.tops = {};
    let items = [];
    for (const e of elements) {
      const faded = selected && e.element !== selected;
      const src = this._source(e);
      const first = items.length;
      if (e.lines) {
        // A king pile whose nodes sit a centimetre apart in the model is one pile, not two in one place.
        const near = (x, y) => e.lines.find((l) => Math.hypot(l[0] - x, l[1] - y) < 0.05) || [x, y];
        const twins = e.lines.some((l) => near(l[0], l[1]) !== l);
        const b = twins ? src.bands.map((r) => { const l = near(r[0], r[1]); return Object.assign([...r], { 0: l[0], 1: l[1] }); }) : src.bands;
        const byPos = new Map();
        for (const row of b) {
          const [x, y, z, u] = row;
          if (this.view !== "util" && u == null) continue;
          const k = `${x.toFixed(2)},${y.toFixed(2)}`;
          if (!byPos.has(k)) byPos.set(k, []);
          byPos.get(k).push([z, u, row]);
        }
        const width = e.type === "combi_wall" ? 6 : 4;
        const lines = twins
          ? e.lines.filter((l) => near(l[0], l[1]) === l).map((l) => { const all = e.lines.filter((q) => near(q[0], q[1]) === l); return [l[0], l[1], Math.max(...all.map((q) => q[2])), Math.min(...all.map((q) => q[3]))]; })
          : e.lines;
        // Piles outside the model's deck and beams are left out of the design: drawn pale, and never named first.
        const named = Math.max(lines.findIndex(([x, y]) => !this._leftOut(e.element, x, y)), 0);
        lines.forEach(([x, y, top, bottom], i) => {
          if (this._leftOut(e.element, x, y)) {
            items.push({ kind: "line", a: [x, y, top], b: [x, y, bottom], color: `rgb(${GREY})`, width, faded, alpha: OUT_ALPHA, element: e.element,
              tip: `${e.element} at X ${x}, Y ${y}: left out of the design (it stands outside the deck and beams)` });
            if (i === named && !e.nolabel) items.push({ kind: "label", at: [x, y, top], text: e.element, faded, element: e.element });
            return;
          }
          const segs = (byPos.get(`${x.toFixed(2)},${y.toFixed(2)}`) || []).sort((a, c) => c[0] - a[0]);
          if (!segs.length) {
            items.push({ kind: "line", a: [x, y, top], b: [x, y, bottom], color: e.tint || `rgb(${GREY})`, width: e.thin ? 1.5 : width, faded, element: e.element, tip: e.tip, thin: e.thin });
          } else {
            // Undesigned ends (above the top level, below the last result) stay grey.
            const hi = Math.min(top, segs[0][0] + 0.25);
            if (top > hi + 0.01) items.push({ kind: "line", a: [x, y, top], b: [x, y, hi], color: `rgb(${GREY})`, width, faded, element: e.element });
            // Each band reaches halfway to its neighbours, so the pile reads as one continuous line.
            segs.forEach(([z, u, row], k) => {
              // A small overlap hides the seams between bands.
              const up = k ? (z + segs[k - 1][0]) / 2 + 0.04 : Math.min(z + 0.25, top);
              const down = k < segs.length - 1 ? (z + segs[k + 1][0]) / 2 - 0.04 : Math.max(z - 0.25, bottom);
              const what = src.words ? src.words(u, row) : u == null ? "not designed here" : `utilisation ${u > 10 ? "> 10, unsafe by far" : u.toFixed(2)}`;
              items.push({ kind: "line", a: [x, y, up], b: [x, y, down], color: src.color(u), width, faded, cap: "butt",
                element: e.element, tip: `${e.element} at X ${x}, Y ${y}, z ${z.toFixed(1)} m: ${what}` });
            });
            const last = segs[segs.length - 1][0] - 0.25;
            if (last > bottom + 0.01) items.push({ kind: "line", a: [x, y, last], b: [x, y, bottom], color: `rgb(${GREY})`, width, faded, element: e.element });
          }
          if (i === named && !e.nolabel) items.push({ kind: "label", at: [x, y, top], text: e.element, faded, element: e.element });
        });
      } else if (e.box && WALL_TYPES.includes(e.type) && (e.plan || (painter() && sizes?.[e.element]?.t && e.type === "sheet_pile_wall"))) {
        this._wall(items, e, src, sizes?.[e.element]?.t || 0, faded);
      } else if (e.box) {
        const { X, Y, Z } = e.box;
        const flat = ["X", "Y", "Z"].find((a) => e.box[a][1] - e.box[a][0] < 0.05) || "Z";
        const c = { X, Y, Z };
        const at = (a, b) => {
          const p = {};
          const [u, v] = ["X", "Y", "Z"].filter((k) => k !== flat);
          p[flat] = c[flat][0];
          p[u] = c[u][a];
          p[v] = c[v][b];
          return [p.X, p.Y, p.Z];
        };
        items.push({ kind: "quad", pts: [at(0, 0), at(1, 0), at(1, 1), at(0, 1)], faded, element: e.element, under: true, tip: e.tip,
          fill: e.tint ? `${e.tint}55` : e.type === "sheet_pile_wall" ? "rgba(120,130,145,0.30)" : "rgba(150,158,168,0.22)" });
        const b = src.bands;
        if (b.length && flat === "Z") {
          // Beams: 0.5 m bands along the beam, across its full width.
          const along = Y[1] - Y[0] >= X[1] - X[0] ? "Y" : "X";
          const across = along === "Y" ? "X" : "Y";
          for (const row of b) {
            const [x, y, z, u, size, why] = row;
            if (size && u == null) {
              // Slabs: a cell with no result, drawn outlined so it reads as left out, not as a gap.
              if (this.view !== "util") continue;
              const h = size / 2 - 0.04;
              items.push({ kind: "quad", pts: [[x - h, y - h, z], [x + h, y - h, z], [x + h, y + h, z], [x - h, y + h, z]],
                faded, element: e.element, fill: "rgba(150,158,168,0.35)", stroke: "rgba(110,118,128,0.8)",
                tip: `${e.element} at X ${x}, Y ${y}: ${why === "pile" ? "over a pile head: the results inside the pile are FE peaks in the connection and are left out; bending is taken at the pile face" : "no Plaxis node in this cell: nothing to design here; the basic mesh runs through it"}` });
              continue;
            }
            if (size && row[7]) {
              // Strips and stations: a square cut where an edge crosses it.
              for (const [x0, x1, y0, y1, k, c] of row[7])
                items.push({ kind: "quad", pts: [[x0 - 0.01, y0 - 0.01, z], [x1 + 0.01, y0 - 0.01, z], [x1 + 0.01, y1 + 0.01, z], [x0 - 0.01, y1 + 0.01, z]],
                  faded, element: e.element, fill: src.color(k), stroke: false, tip: `${e.element}: ${src.words(k, [0, 0, 0, k, 0, 0, c])}` });
              continue;
            }
            if (size) {
              // Slabs: square cells of the zone grid. A square with no result of its own (over a pile head,
              // or no Plaxis node in it) shows the worst of the squares round it; those over a pile are outlined.
              const h = size / 2 + 0.01;
              const what = src.words ? src.words(u, row) : `bending needs ${Math.round(u * 100)}% of the bars`;
              items.push({ kind: "quad", pts: [[x - h, y - h, z], [x + h, y - h, z], [x + h, y + h, z], [x - h, y + h, z]],
                faded, element: e.element, fill: src.color(u), stroke: why === "pile" && this.view !== "strips" && this.view !== "stations",
                tip: `${e.element} at X ${x}, Y ${y}: ${what}${why ? `. ${GAP_WHY[why] || ""}` : ""}` });
              continue;
            }
            const s0 = (along === "Y" ? y : x) - 0.27;
            const s1 = s0 + 0.54;
            const pt = (sv, tv) => (along === "Y" ? [tv, sv, z] : [sv, tv, z]);
            const [t0, t1] = c[across];
            items.push({ kind: "quad", pts: [pt(s0, t0), pt(s1, t0), pt(s1, t1), pt(s0, t1)], faded, element: e.element,
              fill: src.color(u), stroke: false,
              tip: `${e.element} at ${along} ${(along === "Y" ? y : x).toFixed(1)} m: ${src.words ? src.words(u, row) : `utilisation ${u > 10 ? "> 10, unsafe by far" : u.toFixed(2)}`}` });
          }
        } else if (b.length) {
          // Walls: 0.5 m bands down the wall, along its full length.
          const along = ["X", "Y"].find((a) => a !== flat);
          const [a0, a1] = c[along];
          const w = c[flat][0];
          const pt = (sv, zv) => (along === "Y" ? [w, sv, zv] : [sv, w, zv]);
          // Each band reaches halfway to its neighbours, so the wall reads as one surface.
          const lv = b.filter((q) => q[3] != null).sort((p, q) => q[2] - p[2]);
          lv.forEach((row, k) => {
            const [, , z, u] = row;
            const up = k ? (z + lv[k - 1][2]) / 2 + 0.02 : Math.min(z + 0.25, c.Z[1]);
            const down = k < lv.length - 1 ? (z + lv[k + 1][2]) / 2 - 0.02 : Math.max(z - 0.25, c.Z[0]);
            items.push({ kind: "quad", pts: [pt(a0, down), pt(a1, down), pt(a1, up), pt(a0, up)], faded,
              element: e.element, fill: src.color(u), stroke: false,
              tip: `${e.element} at z ${z.toFixed(1)} m: ${src.words ? src.words(u, row) : `utilisation ${u > 10 ? "> 10, unsafe by far" : u.toFixed(2)}`}` });
          });
        }
        const mid = ["X", "Y", "Z"].map((a) => (c[a][0] + c[a][1]) / 2);
        items.push({ kind: "label", at: mid, text: e.key || e.element, faded, element: e.element });
        if (sizes?.[e.element]?.t) this._extrude(items, first, e, sizes[e.element], faded);
      }
      if (e.lines && sizes?.[e.element]?.round && !e.thin)
        for (const it of items.slice(first)) if (it.kind === "line") Object.assign(it, { size: sizes[e.element].round, cap: "butt" });
      if (e.turn) turnBack(items.slice(first), e.turn);
    }
    items = this._capHeads(items, elements);
    if (this.view === "strips" || this.view === "stations") this._zoneLabels(items, elements);
    // A deck's own view, whatever it shows: where the piles are under it, so the picture can be read.
    const decks = this.scene.elements.filter((e) => e.element === selected && e.type === "slab" && e.box && this.scene.focus === selected);
    if (decks.length) {
      const z = Math.max(...decks.map((e) => (acting ? null : this.tops[e.key || e.element]) ?? e.box.Z[1])) + 0.02;
      for (const p of this.scene.elements)
        if (p.type === "pile" && p.lines) for (const [x, y] of p.lines) items.push({ kind: "ring", at: [x, y, z], r: (this.scene.site?.sizes?.[p.element]?.round || 1) / 2, element: p.element,
          ...(this._leftOut(p.element, x, y) ? { alpha: OUT_ALPHA, tip: `${p.element} at X ${x}, Y ${y}: left out of the design` } : { tip: `${p.element} at X ${x}, Y ${y}` }) });
    }
    if (this.view === "crack") {
      for (const e of elements) {
        const faded = selected && e.element !== selected;
        // Slab cells are small and many: one mark per 3 m block, at its widest crack.
        const blocks = new Map();
        const top = this.tops[e.key || e.element];
        for (const [x, y, z, u, size] of this.scene.crack?.[e.key || e.element] || []) {
          if (!(u >= 0.5)) continue;
          const key = size ? `${Math.floor(x / 3)},${Math.floor(y / 3)}` : `${x},${y},${z}`;
          const was = blocks.get(key);
          if (!was || u > was.u) blocks.set(key, { u, at: [x, y, top ?? z] });
        }
        const first = items.length;
        for (const { at, u } of blocks.values()) items.push({ kind: "mark", at, u, faded, element: e.element });
        if (e.turn) turnBack(items.slice(first), e.turn);
      }
    }
    if (acting) this._actionItems(items);
    if (govern) {
      for (const it of items) if (it.kind === "label") it.force = true; // each part's name
      for (const p of (this.view === "governing" && this.gov?.points) || []) {
        if (this.govPick && !govGroups(p).includes(this.govPick)) continue;
        items.push({ kind: "pin", at: p.at, n: p.n, level: p.utilisation > 1 ? "clash" : p.utilisation >= 0.95 ? "warn" : "gov", element: selected,
          tip: `${p.n}. ${selected}${p.part ? ` · ${p.part}` : ""} at X ${p.at[0]}, Y ${p.at[1]}, z ${p.at[2]} m\n` +
            p.lines.map((l) => `${l.title}: ${l.text}`).join("\n") });
      }
    }
    // The local axes stay off the governing points: their labels hid the pins.
    if (!govern) for (const a of this.scene.arrows || []) items.push({ kind: "arrow", ...a });
    // Extra lines a tab adds (a pile cast above its cut-off, its head broken down) and pins (clashes).
    for (const x of this.scene.extras || []) items.push({ kind: "line", width: 4, cap: "butt", ...x });
    for (const p of this.scene.pins || []) items.push({ kind: "pin", ...p });
    // Solids a tab adds (the construction sequence's equipment and workers).
    for (const b of this.scene.solids || []) solid(items, b.box, b.color, b.tip);
    if (this.def && !acting && !govern) {
      // The structure as it stands stays faint behind its deformed shape.
      for (const it of items) if (it.element && it.kind !== "label") it.ghost = true;
      this._deformedItems(items);
    }
    if (this.scene.site?.soil && !acting && !govern) {
      this._siteItems(items);
      if (this.siteView.soil === "full") items = this._bury(items);
    }
    this.items = items;
    const pts = [];
    const focus = this.scene.focus;
    for (const it of items) {
      if (it.site || (focus && it.element && it.element !== focus)) continue;
      if (it.kind === "line") pts.push(it.a, it.b);
      if (it.kind === "quad") pts.push(...it.pts);
    }
    if (!pts.length) for (const it of items) if (it.kind === "line" && !it.site) pts.push(it.a, it.b);
    const { lo, hi } = extent(pts);
    this.center = lo.map((l, k) => (l + hi[k]) / 2);
    this.bounds = { lo, hi };
    this.size = Math.max(...hi.map((h, k) => h - lo[k]), 1);
  }

  // The picked case (or envelope) and action of this view's element, from the server.
  async _loadActions() {
    if (!this.loadActions || !this.scene?.selected) return;
    const q = { element: this.scene.selected, case: this.actCase, action: this.actAction };
    const k = JSON.stringify(q);
    if (this.actKey === k) return;
    this.actKey = k;
    const first = !this.act?.values;
    let got;
    try {
      got = await this.loadActions(q);
    } catch (err) {
      got = { error: err?.message || String(err) };
    }
    if (this.actKey !== k) return; // another pick meanwhile
    this.act = got;
    this.actRange = got.values ? span(got.values) : null;
    if (got.values) {
      this.actCase = got.case;
      this.actAction = got.action;
      this.actKey = JSON.stringify({ ...q, case: got.case, action: got.action });
    }
    if (this.view !== "actions") return;
    this._controls();
    this._build();
    if (first) this.fit();
    else this.draw();
  }

  // Where the element's design is governed, from the server (once per view).
  // The selected deck's parts designed in column and field strips and stations: [{key, sd}].
  _strips() {
    const sel = this.scene?.selected;
    return Object.entries(this.scene?.strips || {})
      .filter(([k]) => k === sel || k.startsWith(`${sel} · `))
      .map(([key, sd]) => ({ key, sd }));
  }

  // Each station's name (S1, S2, ...) at the deck's edge, or C / F on each strip at the rear end.
  _zoneLabels(items, elements) {
    // In plan, the middle of each part: a corner's station names go on the side of a part away from
    // the other parts, not piled up at the corner.
    const toPlan = (e, p) => {
      const it = { at: [...p] };
      if (e.turn) turnBack([it], e.turn);
      return it.at;
    };
    const mids = {};
    for (const { key } of this._strips()) {
      const e = elements.find((x) => (x.key || x.element) === key);
      const cells = this.scene.bands?.[key] || [];
      if (!e || !cells.length) continue;
      const m = [0, 1].map((k) => cells.reduce((sum, r) => sum + r[k], 0) / cells.length);
      mids[key] = toPlan(e, [m[0], m[1], 0]);
    }
    for (const { key, sd } of this._strips()) {
      const e = elements.find((x) => (x.key || x.element) === key);
      const cells = this.scene.bands?.[key] || [];
      if (!e || !cells.length) continue;
      const others = Object.entries(mids).filter(([k]) => k !== key).map(([, m]) => m);
      const ax = sd.along === "X" ? 0 : 1;
      const ts = cells.map((r) => r[1 - ax]);
      const ss = cells.map((r) => (r[ax] - sd.origin) * sd.sign);
      const z = cells[0][2];
      const first = items.length;
      const at = (sv, tv) => {
        const a = sd.origin + sd.sign * sv;
        return ax === 0 ? [a, tv, z] : [tv, a, z];
      };
      if (this.view === "stations") {
        let tTop = Math.max(...ts) + 0.8;
        if (others.length) {
          const sMid = (sd.stations[0] + sd.stations[sd.stations.length - 1]) / 2;
          const far = (tv) => {
            const p = toPlan(e, at(sMid, tv));
            return Math.min(...others.map((m) => Math.hypot(p[0] - m[0], p[1] - m[1])));
          };
          const tLow = Math.min(...ts) - 0.8;
          if (far(tLow) > far(tTop)) tTop = tLow;
        }
        sd.stations.slice(0, -1).forEach((b0, i) =>
          items.push({ kind: "label", at: at((b0 + sd.stations[i + 1]) / 2, tTop), text: `S${i + 1}`, force: true, element: e.element }));
      } else {
        const sEnd = Math.max(...ss) + 0.8;
        const lines = [...sd.lines].sort((a, b) => a - b);
        const marks = [...lines.map((L) => [L, "C"]), ...lines.slice(1).map((L, i) => [(L + lines[i]) / 2, "F"])].sort((p, q) => p[0] - q[0]);
        let last = -1e9;
        for (const [t, text] of marks) {
          if (t - last < 1.2) continue; // strips closer than the letters: one letter
          last = t;
          items.push({ kind: "label", at: at(sEnd, t), text, force: true, element: e.element });
        }
      }
      if (e.turn) turnBack(items.slice(first), e.turn);
    }
  }

  async _loadGoverning() {
    if (!this.loadGoverning || !this.scene?.selected || this.govKey === this.scene.selected) return;
    this.govKey = this.scene.selected;
    try {
      this.gov = await this.loadGoverning({ element: this.scene.selected });
    } catch (err) {
      this.gov = { error: err?.message || String(err) };
    }
    if (this.view !== "governing") return;
    this._controls();
    this._build();
    this.draw();
  }

  // The element coloured by one straining action: frames 0.5 m steps down each member, plates square
  // cells on the plate. Each piece's readout gives its value, and the case it comes from.
  _actionItems(items) {
    const a = this.act;
    const name = this.scene.selected;
    if (!a?.values) return;
    const r = this.actRange;
    const col = (v) => (v == null || !r ? `rgb(${GREY})` : ramp(ACTION_RAMP, r[1] > r[0] ? (v - r[0]) / (r[1] - r[0]) : 0.5));
    const act = a.actions.find((x) => x.key === a.action) || { label: a.action, unit: "" };
    const env = !a.combinations.includes(a.case);
    const f = (v) => `${fmtAct(v)} ${act.unit}`;
    const words = (i) => {
      const v = a.values[i];
      if (v == null) return `no ${act.label} result here`;
      if (env) return `${act.label} ${f(v)}, from ${a.source?.[i] || "?"} (envelope max ${fmtAct(a.hi[i])}, min ${fmtAct(a.lo[i])})`;
      const spread = a.lo[i] !== a.hi[i] ? ` (from ${fmtAct(a.lo[i])} to ${fmtAct(a.hi[i])} here)` : "";
      return `${act.label} ${f(v)} in ${a.case}${spread}`;
    };
    const where = (i) => (a.regions ? ` [${a.regions[i]}]` : "") + (a.filled?.[i] != null ? ". No Plaxis node in this square (the mesh is coarser here): the nearest square's value" : "");
    const n = (v) => +v.toFixed(2);
    if (a.kind === "frame") {
      const by = new Map();
      a.points.forEach((p, i) => {
        const k = `${p[0]},${p[1]}`;
        if (!by.has(k)) by.set(k, []);
        by.get(k).push(i);
      });
      let labelled = false;
      for (const idx of by.values()) {
        idx.sort((i, j) => a.points[j][2] - a.points[i][2]);
        idx.forEach((i, k) => {
          const [x, y, z] = a.points[i];
          const up = k ? (z + a.points[idx[k - 1]][2]) / 2 + 0.03 : z + a.size / 2;
          const down = k < idx.length - 1 ? (z + a.points[idx[k + 1]][2]) / 2 - 0.03 : z - a.size / 2;
          items.push({ kind: "line", a: [x, y, up], b: [x, y, down], color: col(a.values[i]), width: 7, cap: "butt", element: name,
            tip: `${name} at X ${n(x)}, Y ${n(y)}, z ${z.toFixed(2)} m: ${words(i)}${where(i)}` });
        });
        if (!labelled) {
          const [x, y, z] = a.points[idx[0]];
          items.push({ kind: "label", at: [x, y, z + a.size / 2], text: name, element: name });
          labelled = true;
        }
      }
      return;
    }
    const h = a.size / 2;
    const flat = a.flat || "Z";
    const [u, v] = ["X", "Y", "Z"].filter((k) => k !== flat);
    const ax = { X: 0, Y: 1, Z: 2 };
    let top = null;
    a.points.forEach((p, i) => {
      if (a.values[i] == null) return;
      const at = (du, dv) => {
        const q = [...p];
        q[ax[u]] += du;
        q[ax[v]] += dv;
        return q;
      };
      items.push({ kind: "quad", pts: [at(-h, -h), at(h, -h), at(h, h), at(-h, h)], fill: col(a.values[i]), stroke: false, element: name,
        tip: `${name} at X ${n(p[0])}, Y ${n(p[1])}, Z ${n(p[2])}: ${words(i)}${where(i)}` });
      if (!top || p[2] > top[2]) top = p;
    });
    if (top) items.push({ kind: "label", at: top, text: name, element: name });
    if (a.regions) this._regionItems(items, a, u, v, ax);
  }

  // A corner berth: a line round each design part (Part 1, Part 2, the corner zone) and its name.
  _regionItems(items, a, u, v, ax) {
    const s = a.size;
    const key = (p) => `${Math.round((p[ax[u]] - s / 2) / s)},${Math.round((p[ax[v]] - s / 2) / s)}`;
    const at = new Map(a.points.map((p, i) => [key(p), i]));
    const mid = {};
    a.points.forEach((p, i) => {
      const r = a.regions[i];
      const m = (mid[r] ||= { n: 0, sum: [0, 0, 0] });
      m.n++;
      p.forEach((c, k) => (m.sum[k] += c));
      const [iu, iv] = key(p).split(",").map(Number);
      // Each side of the square that borders another part (or nothing): one edge of the outline.
      for (const [du, dv] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
        const j = at.get(`${iu + du},${iv + dv}`);
        if (j != null && a.regions[j] === r) continue;
        if (j != null && j < i) continue; // a shared edge drawn once
        const h = s / 2;
        const corner = (cu, cv) => {
          const q = [...p];
          q[ax[u]] += cu;
          q[ax[v]] += cv;
          q[ax[a.flat || "Z"]] += 0.02;
          return q;
        };
        const e = du ? [corner(du * h, -h), corner(du * h, h)] : [corner(-h, dv * h), corner(h, dv * h)];
        items.push({ kind: "line", a: e[0], b: e[1], color: j == null ? "rgba(40,40,40,0.55)" : "#111", width: j == null ? 1.2 : 2.6, cap: "round" });
      }
    });
    for (const [r, m] of Object.entries(mid))
      items.push({ kind: "label", at: m.sum.map((c) => c / m.n), text: r, force: true, element: this.scene.selected });
  }

  // A wall drawn along its line in plan: a corner berth's wall turns with the quay (e.plan, from the
  // server), and a sheet pile wall shows its folds when it is drawn with its real depth.
  _wall(items, e, src, t, faded) {
    const { X, Y, Z } = e.box;
    const run = e.plan || (X[1] - X[0] >= Y[1] - Y[0]
      ? [[X[0], (Y[0] + Y[1]) / 2], [X[1], (Y[0] + Y[1]) / 2]]
      : [[(X[0] + X[1]) / 2, Y[0]], [(X[0] + X[1]) / 2, Y[1]]]);
    const sheet = e.type === "sheet_pile_wall";
    // Faces in plan: [x0, y0, x1, y1, shade], for the drawing only (a pair of piles about 1.3 m wide).
    const faces = [];
    for (let i = 1; i < run.length; i++) {
      const [p, q] = [run[i - 1], run[i]];
      const L = Math.hypot(q[0] - p[0], q[1] - p[1]);
      if (L < 1e-6) continue;
      const u = [(q[0] - p[0]) / L, (q[1] - p[1]) / L], n = [-u[1], u[0]];
      const at = (s, d) => [p[0] + s * u[0] + d * n[0], p[1] + s * u[1] + d * n[1]];
      const h = t / 2;
      if (sheet && t && painter()) {
        const w = L / Math.max(1, Math.round(L / 1.3));
        for (let s = 0; s < L - 1e-6; s += w) {
          const c = [[0, 0], [0.12, h], [0.38, h], [0.62, -h], [0.88, -h], [1, 0]].map(([f, d]) => at(s + f * w, d));
          [0.86, 1, 0.8, 0.94, 0.86].forEach((k, j) => faces.push([...c[j], ...c[j + 1], k]));
        }
      } else for (const d of t ? [-h, h] : [0]) faces.push([...at(0, d), ...at(L, d), 1]);
    }
    const lv = src.bands.filter((r) => r[3] != null).sort((p, q) => q[2] - p[2]);
    const bands = lv.map((row, k) => ({
      up: k ? (row[2] + lv[k - 1][2]) / 2 : Math.min(row[2] + 0.25, Z[1]),
      down: k < lv.length - 1 ? (row[2] + lv[k + 1][2]) / 2 : Math.max(row[2] - 0.25, Z[0]),
      color: src.color(row[3]),
      tip: `${e.element} at z ${row[2].toFixed(1)} m: ${src.words ? src.words(row[3], row) : `utilisation ${row[3] > 10 ? "> 10, unsafe by far" : row[3].toFixed(2)}`}`,
    }));
    const bare = { color: e.tint || (sheet ? "#8a939e" : "#c6cacf"), tip: e.tip };
    if (!bands.length) bands.push({ up: Z[1], down: Z[0], ...bare });
    else {
      if (bands[0].up < Z[1] - 0.01) bands.unshift({ up: Z[1], down: bands[0].up, ...bare });
      const end = bands[bands.length - 1];
      if (end.down > Z[0] + 0.01) bands.push({ up: end.down, down: Z[0], ...bare });
    }
    for (const b of bands) {
      const c = rgba(b.color);
      for (const [x0, y0, x1, y1, k] of faces)
        items.push({ kind: "quad", pts: [[x0, y0, b.down], [x1, y1, b.down], [x1, y1, b.up], [x0, y0, b.up]], stroke: false, faded, element: e.element,
          fill: `rgb(${[0, 1, 2].map((i) => Math.round(c[i] * k)).join(",")})`, tip: b.tip });
    }
    const m = run[Math.floor((run.length - 1) / 2)], m2 = run[Math.floor((run.length - 1) / 2) + 1];
    items.push({ kind: "label", at: [(m[0] + m2[0]) / 2, (m[1] + m2[1]) / 2, Z[1]], text: e.key || e.element, faded, element: e.element });
  }

  // A corner berth's part with its real plan shape: the deck ends where the model does, and the parts
  // meet on the line halving the corner. The colours are cut to it too.
  _prism(items, own, e, c, sz, faded) {
    let poly = e.outline;
    if (sz.w) {
      // A beam as wide as it is, whatever its nodes span.
      const k = c.X[1] - c.X[0] <= c.Y[1] - c.Y[0] ? 0 : 1;
      const mid = (e.box["XY"[k]][0] + e.box["XY"[k]][1]) / 2, f = sz.w / Math.max(e.box["XY"[k]][1] - e.box["XY"[k]][0], 0.1);
      poly = poly.map((p) => (k ? [p[0], mid + (p[1] - mid) * f] : [mid + (p[0] - mid) * f, p[1]]));
    }
    const [lo, hi] = c.Z;
    const base = rgba(e.tint || "#c6cacf");
    const fill = (k) => `rgb(${[0, 1, 2].map((i) => Math.round(base[i] * k)).join(",")})`;
    const common = { kind: "quad", stroke: false, capped: true, faded, element: e.element, tip: e.tip };
    items.push({ ...common, pts: poly.map(([x, y]) => [x, y, hi]), fill: fill(1) });
    items.push({ ...common, pts: [...poly].reverse().map(([x, y]) => [x, y, lo]), fill: fill(0.55) });
    poly.forEach(([x0, y0], i) => {
      const [x1, y1] = poly[(i + 1) % poly.length];
      const L = Math.hypot(x1 - x0, y1 - y0) || 1;
      items.push({ ...common, pts: [[x0, y0, lo], [x1, y1, lo], [x1, y1, hi], [x0, y0, hi]], fill: fill(0.7 + (0.12 * Math.abs(y1 - y0)) / L) });
    });
    for (const it of own) {
      if (it.kind === "label") {
        const m = [0, 1].map((k) => poly.reduce((s, p) => s + p[k], 0) / poly.length);
        items.push({ ...it, at: [...m, hi] });
      } else if (it.kind === "quad" && !it.under) {
        const pts = clipTo(it.pts, poly);
        if (pts.length > 2) items.push({ ...it, pts: pts.map((p) => [p[0], p[1], hi + 0.004]) });
      }
    }
  }

  // A plate element drawn with its real thickness (site3d.sizes): its colour bands move onto the
  // top face (walls: both faces), each drawn with the tile it lies on.
  _extrude(items, first, e, sz, faded) {
    const own = items.splice(first);
    const c = { X: [...e.box.X], Y: [...e.box.Y], Z: [...e.box.Z] };
    const flat = ["X", "Y", "Z"].find((a) => c[a][1] - c[a][0] < 0.05) || "Z";
    const mid = (c[flat][0] + c[flat][1]) / 2;
    let t = sz.t;
    if (flat === "Z") {
      const hi = sz.top ?? (sz.at === "top" ? c.Z[1] : mid + t / 2);
      c.Z = [hi - t, hi];
      if (sz.w) {
        const across = c.X[1] - c.X[0] <= c.Y[1] - c.Y[0] ? "X" : "Y";
        const m = (c[across][0] + c[across][1]) / 2;
        c[across] = [m - sz.w / 2, m + sz.w / 2];
      }
      this.tops[e.key || e.element] = hi;
    } else {
      if (sz.w) t = sz.w; // a beam drawn as an upright plate: its width across
      c[flat] = [mid - t / 2, mid + t / 2];
    }
    const steel = e.type === "sheet_pile_wall";
    if (e.outline && flat === "Z" && painter()) return this._prism(items, own, e, c, sz, faded);
    const { tiles, faces } = extruded(c, e.tint || (steel ? "#8a939e" : "#c6cacf"), { faded, element: e.element, tip: e.tip });
    items.push(...tiles);
    const lift = 0.004;
    for (const it of own) {
      if (it.kind === "label") {
        if (flat === "Z") it.at = [it.at[0], it.at[1], c.Z[1]];
        items.push(it);
        continue;
      }
      if (it.kind !== "quad" || it.under) continue;
      const sides = flat === "Z" ? [1] : [0, 1];
      for (const side of sides) {
        const k = flat === "X" ? 0 : flat === "Y" ? 1 : 2;
        const at = c[flat][side] + (side ? lift : -lift);
        // Cut at the tiles' edges: a band as long as the wall is drawn piece by piece, each piece with
        // the tile it lies on, so no nearer tile covers it.
        const f = faces[flat + side];
        const ax = { X: 0, Y: 1, Z: 2 };
        const span = (key) => [Math.min(...it.pts.map((p) => p[ax[key]])), Math.max(...it.pts.map((p) => p[ax[key]]))];
        const [u0, u1] = span(f.u);
        const [v0, v1] = span(f.v);
        for (let i = 1; i < f.us.length; i++) {
          const a0 = Math.max(u0, f.us[i - 1]), a1 = Math.min(u1, f.us[i]);
          if (a1 - a0 <= 1e-6) continue;
          for (let j = 1; j < f.vs.length; j++) {
            const b0 = Math.max(v0, f.vs[j - 1]), b1 = Math.min(v1, f.vs[j]);
            if (b1 - b0 <= 1e-6) continue;
            const pt = (uu, vv) => {
              const q = [0, 0, 0];
              q[k] = at;
              q[ax[f.u]] = uu;
              q[ax[f.v]] = vv;
              return q;
            };
            items.push({ ...it, pts: [pt(a0, b0), pt(a1, b0), pt(a1, b1), pt(a0, b1)], on: f.grid[i - 1][j - 1] });
          }
        }
      }
    }
  }

  // Where furniture sits: the drawn top of the slab or beam under a plan point (the nearest one for
  // what hangs off the face), so it rests on the concrete whether the elements are extruded or not.
  _seat() {
    const plates = [];
    for (const e of this.scene.elements) {
      if (!e.box || e.box.Z[1] - e.box.Z[0] >= 0.05) continue;
      plates.push({ X: e.box.X, Y: e.box.Y, turn: e.turn, top: this.tops[e.key || e.element] ?? e.box.Z[1] });
    }
    if (!plates.length) return () => 0;
    const cope = this.scene.site.levels.cope;
    return (x, y) => {
      const on = plates.filter((p) => plateGap(p, x, y) < 0.05);
      const top = on.length ? Math.max(...on.map((p) => p.top)) : plates.reduce((b, p) => (plateGap(p, x, y) < plateGap(b, x, y) ? p : b)).top;
      return top - cope;
    };
  }

  // Pile heads end inside the concrete drawn over them. The model joins piles and plates at the plate's
  // level, which is the top of concrete when the plates are modelled there (or above it, when an
  // element's own top level is set lower), so the heads would show through the deck.
  _capHeads(items, elements) {
    const plates = elements.filter((e) => e.box && this.tops[e.key || e.element] != null).map((e) => ({ ...e.box, turn: e.turn, top: this.tops[e.key || e.element] }));
    if (!plates.length) return items;
    const caps = new Map();
    const cap = (x, y, r) => {
      const k = `${x},${y}`;
      if (!caps.has(k)) caps.set(k, Math.min(...plates.filter((p) => plateGap(p, x, y) < r).map((p) => p.top - HEAD_COVER)));
      return caps.get(k);
    };
    return items.filter((it) => {
      if (it.kind !== "line" || !it.size) return true;
      const top = cap(it.a[0], it.a[1], it.size / 2);
      if (it.a[2] > top) it.a = [it.a[0], it.a[1], top];
      return it.a[2] > it.b[2];
    });
  }

  // The deformed shape (triton/deformed.py): each pile and king pile, the sheet pile wall's strips and
  // the deck's strips, drawn at their displaced positions (m; scaled when drawn).
  _deformedItems(items) {
    const d = this.def;
    const max = Math.max(d.max_mm, 1e-6);
    const col = (mm) => ramp(DEFORM, Math.abs(mm) / max);
    const m = (v) => v / 1000;
    const f1 = (v) => fmt1(v);
    for (const mb of d.members || []) {
      const pts = mb.points;
      const top = pts[pts.length - 1];
      const head = `head ${f1(top[1])} mm in X, ${f1(top[2])} mm in Y`;
      for (let i = 1; i < pts.length; i++) {
        const [z0, x0, y0] = pts[i - 1];
        const [z1, x1, y1] = pts[i];
        items.push({ kind: "line", a: [mb.x, mb.y, z0], b: [mb.x, mb.y, z1], da: [m(x0), m(y0), 0], db: [m(x1), m(y1), 0],
          color: col(Math.hypot(x1, y1)), width: mb.kind === "combi_wall" ? 5 : mb.kind === "sheet_pile_wall" || mb.kind === "diaphragm_wall" ? 1.5 : 3.5, deformed: true, cap: "butt",
          size: this.siteView?.extrude !== false ? this.scene.site?.sizes?.[mb.element]?.round : 0,
          tip: `${mb.element} at X ${mb.x}, Y ${mb.y}, z ${z1.toFixed(1)} m: ${f1(x1)} mm in X, ${f1(y1)} mm in Y (${head}; ${d.combination}, estimate)` });
      }
    }
    for (const w of d.walls || []) {
      for (const st of w.strips) {
        const at = (z) => (w.across === "X" ? [w.position, st.at, z] : [st.at, w.position, z]);
        const du = (u) => (w.across === "X" ? [m(u), 0, 0] : [0, m(u), 0]);
        for (let i = 1; i < st.points.length; i++) {
          const [z0, u0] = st.points[i - 1];
          const [z1, u1] = st.points[i];
          items.push({ kind: "line", a: at(z0), b: at(z1), da: du(u0), db: du(u1), color: col(u1), width: 1.5, deformed: true,
            tip: `${w.element}, 1 m strip at ${w.along} ${st.at} m, z ${z1.toFixed(1)} m: ${f1(u1)} mm across the wall (${d.combination}, estimate)` });
        }
      }
    }
    const [sx, sy] = (d.deck_shift_mm || [0, 0]).map(m);
    for (const p of d.plates || []) {
      for (const st of p.strips) {
        const at = (s) => (p.along === "X" ? [s, st.at, p.z] : [st.at, s, p.z]);
        for (let i = 1; i < st.points.length; i++) {
          const [s0, w0] = st.points[i - 1];
          const [s1, w1] = st.points[i];
          const size = Math.hypot(d.deck_shift_mm[0], d.deck_shift_mm[1], w1);
          items.push({ kind: "line", a: at(s0), b: at(s1), da: [sx, sy, m(w0)], db: [sx, sy, m(w1)], color: col(size), width: 1.5,
            deformed: true, tip: `${p.element} at ${p.along} ${s1.toFixed(1)} m, ${p.across} ${st.at} m: ${f1(w1)} mm up, moved ${f1(d.deck_shift_mm[0])} mm in X and ${f1(d.deck_shift_mm[1])} mm in Y with the pile heads (${d.combination}, estimate)` });
        }
      }
    }
  }

  // How far the front wall moves at a level (m in X and Y), from the king piles, else the sheet pile
  // wall or the diaphragm wall: the soil against the wall follows it.
  _wallMove() {
    const d = this.def;
    if (!d) return null;
    const bins = new Map();
    const add = (z, ux, uy) => {
      const k = Math.round(z * 2) / 2;
      const b = bins.get(k) || [0, 0, 0];
      bins.set(k, [b[0] + ux, b[1] + uy, b[2] + 1]);
    };
    for (const mb of d.members || []) if (mb.kind === "combi_wall") for (const [z, ux, uy] of mb.points) add(z, ux, uy);
    if (!bins.size)
      for (const mb of d.members || []) if (mb.kind === "sheet_pile_wall" || mb.kind === "diaphragm_wall") for (const [z, ux, uy] of mb.points) add(z, ux, uy);
    if (!bins.size)
      for (const w of d.walls || [])
        for (const st of w.strips) for (const [z, u] of st.points) add(z, w.across === "X" ? u : 0, w.across === "Y" ? u : 0);
    if (!bins.size) return null;
    const lv = [...bins.entries()].sort((a, b) => a[0] - b[0]).map(([z, [x, y, n]]) => [z, x / n / 1000, y / n / 1000]);
    return (z) => {
      if (z <= lv[0][0] || z >= lv[lv.length - 1][0]) {
        const e = z <= lv[0][0] ? lv[0] : lv[lv.length - 1];
        return [e[1], e[2], 0];
      }
      const i = lv.findIndex((p) => p[0] >= z);
      const [za, xa, ya] = lv[i - 1];
      const [zb, xb, yb] = lv[i];
      const t = (z - za) / (zb - za);
      return [xa + t * (xb - xa), ya + t * (yb - ya), 0];
    };
  }

  // Seabed, soil, water, furniture and the STS crane (triton/site3d.py), as the section's switches say.
  _siteItems(items) {
    const S = this.scene.site;
    const v = this.siteView;
    const stage = this.scene.stage;
    // A construction stage: the seabed before or after the dredging.
    const L = stage?.seabed != null ? { ...S.levels, seabed: Math.min(stage.seabed, S.levels.ground) } : S.levels;
    const move = this._wallMove();
    const still = [0, 0, 0];
    const alpha = v.soil === "full" ? 0.92 : v.soil === "half" ? 0.22 : 0;
    const quad = (pts, fill, base, dpts, tip) =>
      items.push({ kind: "quad", pts, fill, base, dpts, stroke: false, site: true, tip });
    const up = (c, z) => [c[0], c[1], z];
    if (alpha) {
      const top = `rgba(181,150,105,${alpha})`;
      const side = `rgba(146,116,78,${alpha})`;
      for (let b of S.soil) {
        for (const run of b.runs || [{ corners: b.corners, open: [true, true] }]) {
        const [c0, c1, c2, c3] = run.corners; // c0, c1 on the sea side; c2, c3 inland
        const wall = b.part === "sea" ? [c2, c3] : [c0, c1];
        const dz = (c, z) => (move && wall.includes(c) ? move(z) : still);
        const face = (p, q, z0, z1) =>
          quad([up(p, z0), up(q, z0), up(q, z1), up(p, z1)], side, -4e6, [dz(p, z0), dz(q, z0), dz(q, z1), dz(p, z1)]);
        if (b.part === "sea" && stage) b = { ...b, top: L.seabed };
        quad([c0, c1, c2, c3].map((c) => up(c, b.top)), top, -4e6, [c0, c1, c2, c3].map((c) => dz(c, b.top)),
          b.part === "sea" ? `Seabed at ${L.seabed} m` : `Soil behind the wall at ${L.ground} m (${L.ground_from})`);
        if (run.open[0]) face(c3, c0, b.bottom, b.top);
        if (run.open[1]) face(c1, c2, b.bottom, b.top);
        if (b.part === "sea") face(c0, c1, b.bottom, b.top);
        else {
          face(c2, c3, b.bottom, b.top);
          // The soil's face against the wall, in bands so it can follow the wall's deformed shape.
          const n = Math.max(1, Math.ceil((b.top - L.seabed) / 1.0));
          for (let i = 0; i < n; i++) {
            const z0 = L.seabed + ((b.top - L.seabed) * i) / n;
            face(c0, c1, z0, L.seabed + ((b.top - L.seabed) * (i + 1)) / n);
          }
        }
        }
      }
    }
    const shown = v.water ? (S.water || []).filter((w) => !(v.water_hidden || []).includes(w.name)) : [];
    shown.forEach((wl, i) => {
      // Highest first: each level a plane, the sea's sides up to the highest one shown.
      (wl.runs || [{ corners: wl.corners, open: [true, true] }]).forEach((run, part) => {
      const [c0, c1, c2, c3] = run.corners;
      const w = wl.level;
      const dz = (c) => (move && (c === c2 || c === c3) ? move(w) : still);
      const a = Math.max(0.16, 0.3 - 0.05 * i);
      quad([c0, c1, c2, c3].map((c) => up(c, w)), `rgba(56,132,200,${a})`, -3e6 + i, [c0, c1, c2, c3].map(dz), `${wl.name}: ${w} m`);
      items.push({ kind: "line", a: up(c0, w), b: up(c1, w), color: "rgba(30,90,160,0.8)", width: 1.5, site: true, tip: `${wl.name}: ${w} m` });
      // Tidal levels lie close together: their labels spread along the sea edge so they do not overlap.
      const f = shown.length > 1 ? i / shown.length : 0;
      const spot = [c0[0] + f * (c1[0] - c0[0]), c0[1] + f * (c1[1] - c0[1])];
      if (shown.length > 1 && !part) items.push({ kind: "label", at: up(spot, w), text: `${wl.name} ${w} m`, site: true });
      if (i) return;
      const bed = L.seabed;
      for (const [p, q] of [[c0, c1], ...(run.open[0] ? [[c3, c0]] : []), ...(run.open[1] ? [[c1, c2]] : [])])
        quad([up(p, bed), up(q, bed), up(q, w), up(p, w)], "rgba(56,132,200,0.12)", -3e6);
      });
    });
    if (S.existing && v.existing !== "hidden") this._existingItems(items, S.existing, v.existing === "show" ? 1 : 0.3, stage);
    const seat = this._seat();
    const lower = (p, dz) => [p[0], p[1], p[2] + dz];
    // A construction stage: only the furniture installed so far (stage.furniture: the kinds; true on an
    // older stage), the ones of the work under way only up to where it has got along the berth, and the
    // STS crane shifted out to sea while it is being pushed off its ship.
    const fr = S.frame;
    const sOf = (x, y) => (fr ? ({ X: x, Y: y })[fr.along] - fr.start : 0);
    const has = (k) => !stage || stage.furniture === true || (Array.isArray(stage.furniture) && stage.furniture.includes(k));
    const upTo = (k, x, y) => !stage?.furniture_upto || !stage.furniture_upto.kinds.includes(k) || sOf(x, y) <= stage.furniture_upto.s;
    if (v.furniture) {
      for (const f of S.furniture || []) {
        if (!has(f.kind)) continue;
        if (f.line) {
          if (!upTo(f.kind, f.line[0][0], f.line[0][1])) continue;
          const dz = seat(f.line[0][0], f.line[0][1]);
          items.push({ kind: "line", a: lower(f.line[0], dz), b: lower(f.line[1], dz), color: "#b45309", width: 2, site: true, tip: f.label });
          continue;
        }
        if (!upTo(f.kind, (f.box.X[0] + f.box.X[1]) / 2, (f.box.Y[0] + f.box.Y[1]) / 2)) continue;
        const dz = seat((f.box.X[0] + f.box.X[1]) / 2, (f.box.Y[0] + f.box.Y[1]) / 2);
        const color = f.kind === "fenders" ? (/panel/.test(f.label) ? "#d4a017" : "#2f3337")
          : f.kind === "fender_blocks" ? "#aab0b8" : f.kind === "bollards" ? "#4b5563"
          : f.kind === "crane_stoppers" ? "#b91c1c" : f.kind === "tie_downs" ? "#0f766e" : f.kind === "storm_pins" ? "#7c3aed" : "#6b7280";
        solid(items, { ...f.box, Z: [f.box.Z[0] + dz, f.box.Z[1] + dz] }, color, f.label);
      }
      if (has("crane_rails"))
        for (const r of S.rails || []) {
          const dz = seat((r.line[0][0] + r.line[1][0]) / 2, (r.line[0][1] + r.line[1][1]) / 2);
          let b = r.line[1];
          const lim = stage?.furniture_upto?.kinds.includes("crane_rails") ? stage.furniture_upto.s : null;
          if (lim != null && fr) {
            const s0 = sOf(r.line[0][0], r.line[0][1]);
            const s1 = sOf(b[0], b[1]);
            if (lim <= s0) continue;
            const k = Math.min(1, (lim - s0) / (s1 - s0 || 1));
            b = r.line[0].map((c, i) => c + (r.line[1][i] - c) * k);
          }
          items.push({ kind: "line", a: lower(r.line[0], dz), b: lower(b, dz), color: "#374151", width: 2.5, site: true, tip: r.label });
        }
    }
    if (v.crane && S.crane && has("sts_crane")) {
      const [x, y] = S.crane.lines[0][0]; // the foot of a sea-side leg
      const dz = seat(x, y);
      // Out to sea by crane_shift m (on its ship), and up by crane_lift m (the ship's deck above the rail).
      const sea = { X: 0, Y: 0 };
      if (fr && stage?.crane_shift) sea[fr.across] = -fr.inland * stage.crane_shift;
      const up = stage?.crane_lift || 0;
      const move = (p) => [p[0] + sea.X, p[1] + sea.Y, p[2] + dz + up];
      for (const [a, b] of S.crane.lines)
        items.push({ kind: "line", a: move(a), b: move(b), color: "#1d4ed8", width: 2.5, site: true, tip: S.crane.label });
    }
  }

  // The existing structure (triton/existing.py): solid or see-through; what the demolition takes away
  // is gone from that stage of the construction sequence on.
  _existingItems(items, ex, alpha, stage) {
    const COLOR = { capping_beam: "#a8a29e", slab: "#b8b2aa", anchor: "#a8a29e", combi_wall: "#6b7280", piles: "#8d99a6", tie_rods: "#c2410c",
      blocks: "#9ca3af", quarry_run: "#a3824f", warehouse: "#94a3b8" };
    for (let o of ex.objects || []) {
      if (stage?.demolished && o.removed_by === "demolition") continue;
      if (stage?.demolish_t != null && o.removed_by === "demolition" && o.shape === "box") {
        // Being demolished: what is left, from the breaker along the berth.
        const a = this.scene.site.frame.along;
        const [lo, hi] = o.box[a];
        const cut = lo + stage.demolish_t * (hi - lo);
        if (cut >= hi - 1e-6) continue;
        o = { ...o, box: { ...o.box, [a]: [cut, hi] } };
      }
      const color = COLOR[o.part] || "#9ca3af";
      const tip = `${o.label} (existing)`;
      const first = items.length;
      if (o.shape === "line") {
        items.push({ kind: "line", a: o.a, b: o.b, color, width: o.part === "tie_rods" ? 1.5 : 3, size: o.part === "tie_rods" ? null : o.size,
          cap: "butt", site: true, tip });
      } else if (o.shape === "box") {
        solid(items, o.box, color, tip);
      } else if (o.shape === "faces") {
        o.faces.forEach((pts, i) => {
          const f = [1.0, 0.8, 0.68, 0.55][i % 4];
          const c = color.match(/\w\w/g).map((h) => Math.round(parseInt(h, 16) * f));
          items.push({ kind: "quad", pts, fill: `rgb(${c.join(",")})`, base: 0, stroke: false, site: true, tip });
        });
      }
      for (const it of items.slice(first)) Object.assign(it, { alpha, existing: true });
    }
  }

  // Full soil: the parts of the piles and walls in the ground are drawn faint.
  _bury(items) {
    const S = this.scene.site;
    const fr = S.frame;
    const L = S.levels;
    const ground = (p) => {
      if (S.face) return faceOffset(S.face, fr, p) < S.wall.d + 0.5 ? L.seabed : L.ground;
      const d = ((fr.across === "X" ? p[0] : p[1]) - fr.face) * fr.inland;
      return d < S.wall.d + 0.5 ? L.seabed : L.ground;
    };
    const out = [];
    const focus = this.scene.focus; // an element's own view: the element itself stays clear
    for (const it of items) {
      if (it.site || (it.kind !== "line" && it.kind !== "quad") || (focus && it.element === focus)) {
        out.push(it);
        continue;
      }
      if (it.kind === "quad") {
        const g = ground(it.pts[0]);
        // The same object: colour bands find the extruded tile they lie on by it.
        if (it.pts.every((p) => p[2] <= g + 1e-6)) it.buried = true;
        out.push(it);
        continue;
      }
      const g = ground(it.a);
      const [za, zb] = [it.a[2], it.b[2]];
      if (Math.min(za, zb) >= g - 1e-6) out.push(it);
      else if (Math.max(za, zb) <= g + 1e-6) out.push({ ...it, buried: true });
      else {
        const t = (g - za) / (zb - za);
        const at = (p, q) => p.map((x, k) => x + t * (q[k] - x));
        const mid = at(it.a, it.b);
        const dmid = it.da ? at(it.da, it.db) : undefined;
        out.push({ ...it, b: mid, db: dmid, buried: za < g }, { ...it, a: mid, da: dmid, buried: zb < g });
      }
    }
    return out;
  }

  // How much the displacements are enlarged: auto draws the largest as 6% of the model's size.
  _defScale() {
    if (!this.def) return 0;
    const pick = View3D.prefs.defScale;
    if (pick !== "auto") return Number(pick) || 1;
    const big = Math.max(this.def.max_mm / 1000, 1e-9);
    const raw = (0.06 * this.size) / big;
    const p = 10 ** Math.floor(Math.log10(raw));
    return [1, 2, 5, 10].map((k) => k * p).filter((k) => k <= raw).pop() || p;
  }

  _basis() {
    const { yaw, pitch } = this.cam;
    const right = [-Math.sin(yaw), Math.cos(yaw), 0];
    const up = [-Math.sin(pitch) * Math.cos(yaw), -Math.sin(pitch) * Math.sin(yaw), Math.cos(pitch)];
    const toward = [Math.cos(pitch) * Math.cos(yaw), Math.cos(pitch) * Math.sin(yaw), Math.sin(pitch)];
    return { right, up, toward };
  }

  _project(p) {
    const d = [p[0] - this.center[0], p[1] - this.center[1], p[2] - this.center[2]];
    const { right, up, toward } = this._basis();
    const dot = (a) => a[0] * d[0] + a[1] * d[1] + a[2] * d[2];
    const s = this.cam.scale;
    return [this.w / 2 + this.cam.panX + dot(right) * s, this.h / 2 + this.cam.panY - dot(up) * s, dot(toward)];
  }

  // extra: more points to keep in view (the construction sequence's ship and crane).
  fit(extra = this.fitExtra || []) {
    this._size();
    const { lo, hi } = this.bounds;
    const corners = [...extra];
    for (const x of [lo[0], hi[0]]) for (const y of [lo[1], hi[1]]) for (const z of [lo[2], hi[2]]) corners.push([x, y, z]);
    this.cam.scale = 1;
    this.cam.panX = this.cam.panY = 0;
    const sp = corners.map((c) => this._project(c));
    const wx = Math.max(...sp.map((p) => p[0])) - Math.min(...sp.map((p) => p[0]));
    const wy = Math.max(...sp.map((p) => p[1])) - Math.min(...sp.map((p) => p[1]));
    this.span = [Math.max(wx, 1e-6), Math.max(wy, 1e-6)];
    this.cam.scale = 0.82 * Math.min(this.w / Math.max(wx, 1e-6), this.h / Math.max(wy, 1e-6));
    if (extra.length) {
      // Centred on everything to keep in view, not on the structure.
      const mx = (Math.max(...sp.map((p) => p[0])) + Math.min(...sp.map((p) => p[0]))) / 2 - this.w / 2;
      const my = (Math.max(...sp.map((p) => p[1])) + Math.min(...sp.map((p) => p[1]))) / 2 - this.h / 2;
      this.cam.panX = -mx * this.cam.scale;
      this.cam.panY = -my * this.cam.scale;
    }
    if (!this.quietDraw) this.draw();
  }

  _size() {
    const r = this.canvas.getBoundingClientRect();
    const dpr = this.pixelRatio || window.devicePixelRatio || 1; // pixelRatio: sharper for a recording
    this.w = r.width || 600;
    this.h = r.height || 400;
    if (this.canvas.width !== Math.round(this.w * dpr) || this.canvas.height !== Math.round(this.h * dpr)) {
      this.canvas.width = Math.round(this.w * dpr);
      this.canvas.height = Math.round(this.h * dpr);
    }
    this.dpr = dpr;
  }

  draw() {
    if (!this.scene) return;
    this._size();
    const ctx = this.canvas.getContext("2d");
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.clearRect(0, 0, this.w, this.h);
    const css = getComputedStyle(this.host);
    // A solid background, so a recorded video is not black behind the model.
    const bg = getComputedStyle(this.canvas).backgroundColor;
    ctx.fillStyle = bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent" ? bg : css.getPropertyValue("--panel").trim() || "#fff";
    ctx.fillRect(0, 0, this.w, this.h);
    const ink = css.getPropertyValue("--text").trim() || "#1d1d1b";
    const muted = css.getPropertyValue("--muted").trim() || "#6b6b66";
    // A little sky, so the picture has an up and a down.
    if (this.cam.pitch < 1.4) {
      const sky = ctx.createLinearGradient(0, 0, 0, this.h);
      sky.addColorStop(0, "rgba(120,170,215,0.20)");
      sky.addColorStop(0.65, "rgba(120,170,215,0)");
      ctx.fillStyle = sky;
      ctx.fillRect(0, 0, this.w, this.h);
    }
    const drawn = [];
    const k = this._defScale() * (this.anim ? Math.sin(this.phase) : 1);
    const P = (p, d) => this._project(d && k ? [p[0] + d[0] * k, p[1] + d[1] * k, p[2] + d[2] * k] : p);
    this.move = k;
    this.hits = [];
    const solids = painter()?.render(this, k);
    this.solid = !!solids;
    if (solids) ctx.drawImage(solids, 0, 0, this.w, this.h);
    for (const it of solids ? [] : this.items) {
      if (it.kind === "line") {
        const a = P(it.a, it.da);
        const b = P(it.b, it.db);
        drawn.push({ it, depth: (a[2] + b[2]) / 2, a, b });
      } else if (it.kind === "quad") {
        const ps = it.pts.map((p, i) => P(p, it.dpts?.[i]));
        if (it.cull) {
          // An extruded face turned away from the eye (screen y runs down): not drawn.
          let area = 0;
          ps.forEach((p, i) => {
            const q = ps[(i + 1) % ps.length];
            area += p[0] * q[1] - q[0] * p[1];
          });
          it.hidden = area > -1e-9;
          if (it.hidden) continue;
        }
        if (it.on?.hidden) continue;
        // Panels behind lines; the soil and the water behind every panel; solids among the lines.
        const base = it.base ?? (it.under ? -2e6 : -1e6);
        const depth = ps.reduce((s, p) => s + p[2], 0) / ps.length + base;
        it.depth = depth;
        drawn.push({ it, depth, ps });
      }
    }
    // Colour bands on an extruded face: drawn just after the tile they lie on.
    for (const d of drawn) if (d.it.on?.depth != null) d.depth = d.it.on.depth + 1e-3;
    if (this.def) {
      const stat = this.host.querySelector("[data-defstat]");
      const text = `× ${Math.round(this._defScale()).toLocaleString()} · largest ${fmt1(this.def.max_mm)} mm`;
      if (stat.textContent !== text && !stat.textContent.startsWith("Working")) stat.textContent = text;
    }
    drawn.sort((p, q) => p.depth - q.depth);
    for (const d of drawn) {
      ctx.globalAlpha = d.it.faded ? 0.18 : d.it.buried ? 0.12 : d.it.ghost ? 0.22 : d.it.alpha ?? 1;
      if (d.it.kind === "quad") {
        ctx.beginPath();
        d.ps.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
        ctx.closePath();
        ctx.fillStyle = d.it.fill;
        ctx.fill();
        if (d.it.stroke !== false) {
          ctx.strokeStyle = muted;
          ctx.lineWidth = 1;
          ctx.stroke();
        }
        if (d.it.tip && !d.it.faded && !d.it.ghost) this.hits.push(d);
      } else {
        ctx.beginPath();
        ctx.moveTo(d.a[0], d.a[1]);
        ctx.lineTo(d.b[0], d.b[1]);
        ctx.strokeStyle = d.it.color;
        // Extruded piles and king piles: as wide as their diameter.
        ctx.lineWidth = d.it.size ? Math.max(d.it.width, d.it.size * this.cam.scale) : d.it.width;
        // Faint lines in pieces would show their round ends overlapping as dots.
        ctx.lineCap = d.it.buried || d.it.ghost ? "butt" : d.it.cap || "round";
        ctx.stroke();
        if (d.it.tip && !d.it.faded && !d.it.ghost) this.hits.push(d);
      }
    }
    ctx.globalAlpha = 1;
    this._mark(ctx, P, ink);
    // Piles under a deck: a ring at each pile head, over the colours.
    for (const it of this.items) {
      if (it.kind !== "ring") continue;
      const [px, py] = this._project(it.at);
      // The pile's own size, lying on the deck; never too small to see.
      const r = Math.max(it.r || 0.5, 3.5 / this.cam.scale);
      ctx.globalAlpha = it.alpha ?? 1;
      ctx.beginPath();
      for (let i = 0; i < 24; i++) {
        const t = (i * Math.PI) / 12;
        const q = this._project([it.at[0] + r * Math.cos(t), it.at[1] + r * Math.sin(t), it.at[2]]);
        if (i) ctx.lineTo(q[0], q[1]);
        else ctx.moveTo(q[0], q[1]);
      }
      ctx.closePath();
      ctx.fillStyle = "rgba(255,255,255,0.45)";
      ctx.fill();
      ctx.strokeStyle = ink;
      ctx.lineWidth = 1.6;
      ctx.stroke();
      this.hits.push({ it, a: [px, py], b: [px, py] });
    }
    // Pins on top: a clash or a warning at a point.
    for (const it of this.items) {
      if (it.kind !== "pin") continue;
      const [px, py] = this._project(it.at);
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(px, py, it.n ? 10 : 6, 0, 2 * Math.PI);
      ctx.fillStyle = it.level === "clash" ? "#dc2626" : it.level === "gov" ? "#1e3a8a" : "#d97706";
      ctx.fill();
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 2;
      ctx.stroke();
      if (it.n) {
        ctx.fillStyle = "#fff";
        ctx.font = "600 11px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(String(it.n), px, py + 0.5);
        ctx.textAlign = "start";
        ctx.textBaseline = "alphabetic";
      }
      if (it.tip) this.hits.push({ it, a: [px, py], b: [px, py] });
    }
    // Crack marks on top: a small zigzag where wk is over half the limit.
    ctx.lineCap = ctx.lineJoin = "round";
    const marked = [];
    const marks = this.items.filter((it) => it.kind === "mark").sort((p, q) => (p.faded - q.faded) || q.u - p.u);
    for (const it of marks) {
      const [px, py] = this._project(it.at);
      // Marks closer than 18 px on screen would pile up: the first one stands for them.
      if (marked.some(([mx, my]) => Math.abs(mx - px) < 18 && Math.abs(my - py) < 18)) continue;
      marked.push([px, py]);
      ctx.globalAlpha = it.faded ? 0.18 : 1;
      const zig = () => {
        ctx.beginPath();
        ctx.moveTo(px - 2, py - 6);
        ctx.lineTo(px + 2, py - 2);
        ctx.lineTo(px - 2, py + 2);
        ctx.lineTo(px + 1, py + 6);
      };
      zig();
      ctx.strokeStyle = "rgba(255,255,255,0.9)";
      ctx.lineWidth = 3.5;
      ctx.stroke();
      zig();
      ctx.strokeStyle = ink;
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    const boxes = this._labels(ctx, ink, muted); // the labels drawn, so the next one moves clear of them
    for (const it of this.items) if (it.kind === "arrow") this._arrow(ctx, it, ink, boxes);
    if (!this.scene.caption?.length) this._axesKey(ctx, ink);
    // A caption on the picture itself (a recorded video carries it).
    const cap = this.scene.caption;
    if (cap?.length) {
      ctx.font = "600 15px system-ui, sans-serif";
      const w = Math.max(...cap.map((c, i) => (ctx.font = i ? "12px system-ui, sans-serif" : "600 15px system-ui, sans-serif", ctx.measureText(c).width)));
      ctx.globalAlpha = 0.88;
      ctx.fillStyle = getComputedStyle(this.host).getPropertyValue("--panel").trim() || "#fff";
      ctx.fillRect(10, 10, w + 20, 18 + cap.length * 18);
      ctx.globalAlpha = 1;
      ctx.fillStyle = ink;
      cap.forEach((c, i) => {
        ctx.font = i ? "12px system-ui, sans-serif" : "600 15px system-ui, sans-serif";
        ctx.fillText(c, 20, 32 + i * 18);
      });
    }
  }

  // What the pointer is on, outlined.
  _mark(ctx, P, ink) {
    const it = this.hot;
    if (!it || !this.items.includes(it)) return;
    ctx.beginPath();
    if (it.kind === "quad") {
      it.pts.map((p, i) => P(p, it.dpts?.[i])).forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
      ctx.closePath();
    } else if (it.kind === "line") {
      const [a, b] = [P(it.a, it.da), P(it.b, it.db)];
      const n = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
      const r = Math.max(it.width || 1, (it.size || 0) * this.cam.scale) / 2 + 1;
      const [x, y] = [(-(b[1] - a[1]) / n) * r, ((b[0] - a[0]) / n) * r];
      [[a[0] + x, a[1] + y], [b[0] + x, b[1] + y], [b[0] - x, b[1] - y], [a[0] - x, a[1] - y]].forEach((p, i) => (i ? ctx.lineTo(...p) : ctx.moveTo(...p)));
      ctx.closePath();
    } else return;
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 3.5;
    ctx.stroke();
    ctx.strokeStyle = ink;
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }

  // Names on small plates, none over another: each tries a few places round its point (joined to it by a
  // thin line when it moved), and is left out when there is no room until the view is closer.
  _labels(ctx, ink, muted) {
    const boxes = [];
    // The column of buttons over the picture's right edge: no name goes under it.
    const tools = this.host.querySelector(".v3d-tools");
    if (tools?.offsetHeight) for (let y = tools.offsetTop; y < tools.offsetTop + tools.offsetHeight; y += 18) boxes.push([tools.offsetLeft, y, tools.offsetWidth]);
    const panel = getComputedStyle(this.host).getPropertyValue("--panel").trim() || "#fff";
    const list = this.items.filter((it) => it.kind === "label" && !it.faded && (this.labels || it.force));
    const cut = this.cutPlane();
    const rank = (it) => (it.element === this.scene.selected ? 0 : it.force ? 1 : it.site ? 3 : 2);
    list.sort((p, q) => rank(p) - rank(q));
    ctx.font = "600 12px system-ui, sans-serif";
    for (const it of list) {
      if (cut && cut[0] * it.at[0] + cut[1] * it.at[1] + cut[2] * it.at[2] < cut[3]) continue;
      const p = this._project(it.at);
      if (p[0] < 0 || p[1] < 0 || p[0] > this.w || p[1] > this.h) continue;
      const w = ctx.measureText(it.text).width + 10;
      // Short names (C, F, S1) sit on their point; the longer ones beside it.
      const spots = it.text.length <= 3
        ? [[-w / 2, -9]]
        : [[6, -22], [-w - 6, -22], [6, 6], [-w - 6, 6], [6, -42], [-w - 6, -42], [6, -62], [-w - 6, -62], [6, 26], [-w - 6, 26], [6, -82], [-w - 6, -82]];
      const place = spots.map(([dx, dy]) => [p[0] + dx, p[1] + dy]).find(([x, y]) =>
        x >= 2 && y >= 2 && x + w <= this.w - 2 && y + 18 <= this.h - 2 && !boxes.some((b) => x < b[0] + b[2] + 3 && x + w + 3 > b[0] && y < b[1] + 20 && y + 20 > b[1]));
      if (!place) continue;
      const [x, y] = place;
      boxes.push([x, y, w]);
      if (it.text.length > 3) {
        ctx.strokeStyle = muted;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(p[0], p[1]);
        ctx.lineTo(Math.max(x, Math.min(x + w, p[0])), y > p[1] ? y : y + 18);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(p[0], p[1], 2, 0, 2 * Math.PI);
        ctx.fillStyle = ink;
        ctx.fill();
      }
      ctx.globalAlpha = 0.86;
      ctx.fillStyle = panel;
      ctx.beginPath();
      ctx.roundRect(x, y, w, 18, 5);
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.fillStyle = ink;
      ctx.fillText(it.text, x + 5, y + 13);
    }
    return boxes;
  }

  _arrow(ctx, a, ink, boxes = []) {
    const len = this.size * 0.22;
    const from = this._project(a.from);
    const to = this._project(a.from.map((v, k) => v + a.dir[k] * len));
    const dx = to[0] - from[0];
    const dy = to[1] - from[1];
    const n = Math.hypot(dx, dy);
    ctx.strokeStyle = ctx.fillStyle = ink;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(from[0], from[1]);
    ctx.lineTo(to[0], to[1]);
    ctx.stroke();
    if (n > 4) {
      const ux = dx / n, uy = dy / n;
      ctx.beginPath();
      ctx.moveTo(to[0], to[1]);
      ctx.lineTo(to[0] - 10 * ux - 5 * uy, to[1] - 10 * uy + 5 * ux);
      ctx.lineTo(to[0] - 10 * ux + 5 * uy, to[1] - 10 * uy - 5 * ux);
      ctx.closePath();
      ctx.fill();
    } else {
      // Pointing straight at the viewer: a dot.
      ctx.beginPath();
      ctx.arc(to[0], to[1], 4, 0, 2 * Math.PI);
      ctx.fill();
    }
    ctx.font = "600 12px system-ui, sans-serif";
    // The short name on the picture (a long one pushed off the edge hid its own arrow); the key under
    // the picture says what each carries.
    const text = a.short || a.label;
    const w = ctx.measureText(text).width;
    const lx = Math.max(4, Math.min(this.w - w - 4, to[0] + (n > 4 ? (dx / n) * 8 : 8) - (dx < -4 ? w : 0)));
    let ly = Math.max(14, Math.min(this.h - 4, to[1] + (n > 4 ? (dy / n) * 12 : -8) + 4));
    const hit = () => boxes.some((b) => lx < b[0] + b[2] && lx + w > b[0] && ly - 12 < b[1] + 16 && ly + 4 > b[1]);
    for (let k = 0; k < 6 && hit(); k++) ly = ly + 18 > this.h - 4 ? ly - 36 : ly + 18;
    boxes.push([lx, ly - 12, w]);
    ctx.fillStyle = getComputedStyle(this.host).getPropertyValue("--panel").trim() || "#fff";
    ctx.globalAlpha = 0.85;
    ctx.fillRect(lx - 3, ly - 12, w + 6, 16);
    ctx.globalAlpha = 1;
    ctx.fillStyle = ink;
    ctx.fillText(text, lx, ly);
  }

  // Plaxis's X, Y and Z in the lower left corner, turning with the camera, so the plan's way up is never
  // taken for Y.
  _axesKey(ctx, ink) {
    const { right, up } = this._basis();
    const len = 22, ox = len + 18, oy = this.h - len - 18;
    ctx.globalAlpha = 0.85;
    ctx.fillStyle = getComputedStyle(this.host).getPropertyValue("--panel").trim() || "#fff";
    ctx.beginPath();
    ctx.arc(ox, oy, len + 14, 0, 2 * Math.PI);
    ctx.fill();
    ctx.globalAlpha = 1;
    ctx.font = "700 12px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    [["X", [1, 0, 0]], ["Y", [0, 1, 0]], ["Z", [0, 0, 1]]].forEach(([name, u]) => {
      const dx = u[0] * right[0] + u[1] * right[1] + u[2] * right[2];
      const dy = -(u[0] * up[0] + u[1] * up[1] + u[2] * up[2]);
      const n = Math.hypot(dx, dy);
      ctx.strokeStyle = ctx.fillStyle = ink;
      if (n < 0.2) {
        // Pointing at the viewer: a dot with the letter beside it.
        ctx.beginPath();
        ctx.arc(ox, oy, 3, 0, 2 * Math.PI);
        ctx.fill();
        ctx.fillText(name, ox + 9, oy + 9);
        return;
      }
      const tx = ox + dx * len, ty = oy + dy * len;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(ox, oy);
      ctx.lineTo(tx, ty);
      ctx.stroke();
      const ux = dx / n, uy = dy / n;
      ctx.beginPath();
      ctx.moveTo(tx, ty);
      ctx.lineTo(tx - 6 * ux - 3 * uy, ty - 6 * uy + 3 * ux);
      ctx.lineTo(tx - 6 * ux + 3 * uy, ty - 6 * uy - 3 * ux);
      ctx.closePath();
      ctx.fill();
      ctx.fillText(name, ox + ux * (len + 8), oy + uy * (len + 8));
    });
    ctx.textAlign = "start";
    ctx.textBaseline = "alphabetic";
  }

  _wire() {
    const c = this.canvas;
    const down = new Map(); // the pointers on the picture
    let from = null; // where a one-pointer drag began
    let pair = null; // two fingers: their middle and distance when last seen
    let moved = false;
    const spot = (e) => {
      const r = c.getBoundingClientRect();
      return [e.clientX - r.left, e.clientY - r.top];
    };
    const two = () => {
      const [p, q] = [...down.values()];
      return { x: (p[0] + q[0]) / 2, y: (p[1] + q[1]) / 2, d: Math.hypot(p[0] - q[0], p[1] - q[1]) || 1 };
    };
    c.addEventListener("pointerdown", (e) => {
      this.gliding = null;
      down.set(e.pointerId, spot(e));
      try {
        c.setPointerCapture(e.pointerId);
      } catch { /* the finger already left */ }
      if (down.size === 1) {
        moved = false;
        from = { at: spot(e), pan: e.shiftKey || e.button === 2 || e.button === 1, cam: { ...this.cam } };
      } else {
        from = null;
        moved = true;
        pair = down.size === 2 ? two() : null;
      }
    });
    c.addEventListener("pointermove", (e) => {
      if (!down.has(e.pointerId)) {
        if (e.pointerType === "mouse") this._point(spot(e));
        return;
      }
      down.set(e.pointerId, spot(e));
      if (pair && down.size === 2) {
        // Two fingers: closer or apart zooms, together moves.
        const now = two();
        this.cam.panX += now.x - pair.x;
        this.cam.panY += now.y - pair.y;
        this._zoom(now.d / pair.d, now.x, now.y);
        pair = now;
        this.tip.hidden = true;
        return this._soon();
      }
      if (!from) return;
      const [x, y] = spot(e);
      const dx = x - from.at[0], dy = y - from.at[1];
      if (!moved && Math.hypot(dx, dy) < (e.pointerType === "mouse" ? 3 : 7)) return;
      moved = true;
      this.tip.hidden = true;
      if (from.pan) {
        this.cam.panX = from.cam.panX + dx;
        this.cam.panY = from.cam.panY + dy;
      } else {
        this.preset = null;
        this.cam.yaw = from.cam.yaw - dx * 0.008;
        this.cam.pitch = Math.max(this.lowest ?? -0.5, Math.min(Math.PI / 2 - 1e-4, from.cam.pitch + dy * 0.008));
      }
      this._soon();
    });
    const up = (e) => {
      if (!down.delete(e.pointerId)) return;
      // A tap (no drag): read the value under the finger, as a mouse does on hover.
      if (e.type === "pointerup" && !moved) this._hover(...spot(e));
      from = pair = null;
      if (down.size === 1) from = { at: [...down.values()][0], pan: false, cam: { ...this.cam } }; // the finger left goes on turning
      if (down.size === 2) pair = two();
    };
    c.addEventListener("pointerup", up);
    c.addEventListener("pointercancel", up);
    c.addEventListener("pointerleave", (e) => {
      if (e.pointerType !== "mouse" || down.size) return;
      this.pointed = null;
      this._unhover();
    });
    c.addEventListener("contextmenu", (e) => e.preventDefault());
    c.addEventListener("dblclick", (e) => {
      const [x, y] = spot(e);
      this._glide(() => this._zoom(2, x, y));
    });
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      this.gliding = null;
      this._zoom(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015)), ...spot(e));
      this._soon();
    }, { passive: false });
  }

  // The mouse over the picture: read once a frame.
  _point(at) {
    const first = !this.pointed;
    this.pointed = at;
    if (first)
      requestAnimationFrame(() => {
        const p = this.pointed;
        this.pointed = null;
        if (p) this._hover(...p);
      });
  }

  _unhover() {
    this.tip.hidden = true;
    if (this.hot) {
      this.hot = null;
      this._soon();
    }
  }

  // The element, or what stands by it, at a point of the view.
  _hover(x, y) {
    let best = null;
    let band = null; // lines drawn over a beam win over its bands
    let bd = 8;
    for (const d of this.hits || []) {
      if (d.ps) {
        // A band of a beam: inside its outline.
        let inside = false;
        for (let i = 0, j = d.ps.length - 1; i < d.ps.length; j = i++) {
          const [xi, yi] = d.ps[i];
          const [xj, yj] = d.ps[j];
          if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
        }
        if (inside) band = d;
        continue;
      }
      const [ax, ay] = d.a;
      const [bx, by] = d.b;
      const l2 = (bx - ax) ** 2 + (by - ay) ** 2 || 1;
      const t = Math.max(0, Math.min(1, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / l2));
      const dist = Math.hypot(x - (ax + t * (bx - ax)), y - (ay + t * (by - ay)));
      if (dist < bd) {
        bd = dist;
        best = d;
      }
    }
    best = best || band;
    if (!best && this.solid) {
      const it = painter()?.pick(this, x, y, this.move);
      if (it) best = { it };
    }
    const text = best && (best.it.tip || (best.it.element ? `${best.it.element}: not designed here` : ""));
    if (!text) return this._unhover();
    if (this.hot !== best.it) {
      this.hot = best.it;
      this._soon();
    }
    // The first part in bold: what and where; then its value.
    const cut = /^(.{3,90}?): /.exec(text);
    this.tip.innerHTML = cut ? `<b>${esc(cut[1])}</b>\n${esc(text.slice(cut[0].length))}` : esc(text);
    this.tip.hidden = false;
    // Beside the pointer, inside the picture.
    const w = this.tip.offsetWidth, h = this.tip.offsetHeight;
    this.tip.style.left = `${Math.max(4, x + 14 + w > this.w ? x - w - 14 : x + 14)}px`;
    this.tip.style.top = `${Math.max(4, y + 16 + h > this.h ? y - h - 14 : y + 16)}px`;
  }
}
// Arrows showing which way each action of an element acts, from the workbook's direction check.
export function directionArrows(el, finding) {
  // A corner berth's turned part: the arrows stand on its box turned back to plan; Plaxis's local
  // axes stay global, so their directions do not turn.
  const list = _directionArrows(el, finding);
  if (el?.turn) {
    const items = list.map((a) => ({ at: a.from }));
    turnBack(items, el.turn);
    list.forEach((a, k) => (a.from = items[k].at));
  }
  return list;
}

function _directionArrows(el, finding) {
  if (!el || !finding) return [];
  const unit = { X: [1, 0, 0], Y: [0, 1, 0], Z: [0, 0, 1] };
  if (el.lines && finding.kind === "beam") {
    const [x, y, top] = el.lines[0];
    const from = [x, y, top];
    const loc = finding.local; // {"2": "X", "3": "Y"} when found
    const a2 = loc?.["2"] || "X";
    const a3 = loc?.["3"] || "Y";
    return [
      { from, dir: [0, 0, -1], short: "1", label: "1 (along the pile): N" },
      { from, dir: unit[a2], short: `2 = ${a2}`, label: `2 → ${a2}: Q12; M3 bends in ${a2}–Z` },
      { from, dir: unit[a3], short: `3 = ${a3}`, label: `3 → ${a3}: Q13; M2 bends in ${a3}–Z` },
    ];
  }
  if (el.box && finding.kind === "plate") {
    const b = el.box;
    const mid = ["X", "Y", "Z"].map((a) => (b[a][0] + b[a][1]) / 2);
    const one = finding.local["1"];
    const two = finding.local["2"];
    const normal = ["X", "Y", "Z"].find((a) => a !== one && a !== two);
    // Which way along its line each axis points (the workbook check reads it from the results).
    const [s1, s2] = finding.directions || [1, 1];
    const way = (a, s) => (s < 0 ? `−${a}` : a);
    const point = (a, s) => unit[a].map((v) => v * s);
    return [
      { from: mid, dir: point(one, s1), short: `1 = ${way(one, s1)}`, reversed: s1 < 0, label: `1 → ${way(one, s1)}: N1, Q13; M11 → reinforcement in ${one} direction` },
      { from: mid, dir: point(two, s2), short: `2 = ${way(two, s2)}`, reversed: s2 < 0, label: `2 → ${way(two, s2)}: N2, Q23; M22 → reinforcement in ${two} direction` },
      { from: mid, dir: unit[normal], short: `3 = ${normal}`, label: `3 → ${normal}: out of plane` },
    ];
  }
  return [];
}

// The bars of a pile head (Clashes tab) as round bars, turned and zoomed like the section's view.
// bars: [{a, b, color, size, tip}] in mm; reach: half the size of what to show; middle: its centre.
export function barsView(canvas, bars, reach, middle, slab) {
  const v = Object.create(View3D.prototype);
  const tip = document.createElement("div");
  tip.className = "v3d-tip";
  tip.hidden = true;
  canvas.parentElement.append(tip);
  Object.assign(v, { canvas, tip, host: canvas.parentElement, scene: {}, center: middle, cam: { yaw: 0.8, pitch: 0.5, scale: 1, panX: 0, panY: 0 }, lowest: -1.5 });
  v.items = [{ kind: "quad", pts: slab.pts, fill: slab.fill, stroke: false }, ...bars.map((b) => ({ kind: "line", width: 1.2, ...b }))];
  v.draw = () => {
    v._size();
    const ctx = canvas.getContext("2d");
    ctx.setTransform(v.dpr, 0, 0, v.dpr, 0, 0);
    ctx.clearRect(0, 0, v.w, v.h);
    const got = painter()?.render(v);
    v.solid = !!got;
    if (got) ctx.drawImage(got, 0, 0, v.w, v.h);
    else {
      v.hits = bars.map((it) => ({ it, a: v._project(it.a), b: v._project(it.b) })).sort((p, q) => p.a[2] + p.b[2] - q.a[2] - q.b[2]);
      ctx.lineCap = "round";
      for (const { it, a, b } of v.hits) {
        ctx.beginPath();
        ctx.moveTo(a[0], a[1]);
        ctx.lineTo(b[0], b[1]);
        ctx.strokeStyle = it.color;
        ctx.lineWidth = Math.max(1.2, it.size * v.cam.scale);
        ctx.stroke();
      }
    }
    v._mark(ctx, (p) => v._project(p), getComputedStyle(canvas).color || "#111");
  };
  v._wire();
  const fit = () => {
    v._size();
    v.cam.scale = (0.68 * Math.min(v.w, v.h)) / (2 * reach);
  };
  fit();
  let was = v.w;
  new ResizeObserver(() => {
    v._size();
    if (v.w !== was) fit();
    was = v.w;
    v.draw();
  }).observe(canvas);
  v.redraw = () => (canvas.isConnected ? v.draw() : painter()?.again.delete(v.redraw));
  painter()?.again.add(v.redraw);
  v.draw();
  return v;
}

// Shared by every view on the page, so a choice made in one view carries to the next.
View3D.prefs = { mode: "util", combo: "", dir: "x", defCombo: "", defScale: "auto" };
