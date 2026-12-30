// The solid drawing behind every 3D view: WebGL 2 with a depth buffer, so what is nearer hides what is
// behind it, piles are round and a view with thousands of coloured squares turns smoothly. One hidden
// canvas serves every view on the page (browsers allow only a few), and each picture is copied into the
// view's own canvas, where the labels and pins are written over it. A browser without WebGL 2 gets the
// flat drawing in view3d.js instead.

const SIDES = 14;
const COLOURS = new Map();

// A CSS colour as [r, g, b, a], 0 to 255.
export function rgba(css) {
  let c = COLOURS.get(css);
  if (c) return c;
  let m;
  if (css[0] === "#") {
    const h = css.length === 4 ? css.slice(1).replace(/./g, "$&$&") : css.slice(1);
    c = [0, 2, 4, 6].map((i) => (i < h.length ? parseInt(h.slice(i, i + 2), 16) : 255));
  } else if ((m = /rgba?\(([^)]+)\)/.exec(css))) {
    const v = m[1].split(",").map(Number);
    c = [v[0], v[1], v[2], Math.round((v[3] ?? 1) * 255)];
  } else c = [150, 158, 168, 255];
  if (COLOURS.size > 5000) COLOURS.clear();
  COLOURS.set(css, c);
  return c;
}

const HEAD = `#version 300 es
precision highp float;
uniform vec3 uCentre, uRight, uUp, uToward;
uniform vec4 uView; // x: scale / (w/2), y: scale / (h/2), z: pan x, w: pan y (clip units)
uniform float uDepth, uMove;
out vec3 vWorld;
flat out vec4 vId;
flat out float vCap;
out vec4 vColour;
vec4 place(vec3 p) {
  vec3 d = p - uCentre;
  return vec4(dot(uRight, d) * uView.x + uView.z, dot(uUp, d) * uView.y + uView.w, -dot(uToward, d) / uDepth, 1.0);
}`;

const LINE_VS = `${HEAD}
uniform float uPixel; // m per pixel
layout(location = 0) in vec4 aMesh; // cos, sin, end (0 or 1), 1 on an end cap
layout(location = 1) in vec3 aA;
layout(location = 2) in vec3 aB;
layout(location = 3) in vec3 aDA;
layout(location = 4) in vec3 aDB;
layout(location = 5) in vec2 aSize; // radius in m, least width in pixels
layout(location = 6) in vec4 aColour;
layout(location = 7) in vec4 aId;
void main() {
  vec3 a = aA + aDA * uMove, b = aB + aDB * uMove;
  vec3 w = b - a;
  float n = length(w);
  w = n > 1e-6 ? w / n : vec3(0.0, 0.0, 1.0);
  vec3 u = normalize(cross(abs(w.z) > 0.9 ? vec3(1.0, 0.0, 0.0) : vec3(0.0, 0.0, 1.0), w));
  vec3 v = cross(w, u);
  float r = max(aSize.x, 0.5 * aSize.y * uPixel);
  vec3 side = aMesh.x * u + aMesh.y * v;
  vec3 at = mix(a, b, aMesh.z);
  gl_Position = place(at + side * r);
  vWorld = mix(aA, aB, aMesh.z) + side * r;
  vec3 normal = aMesh.w > 0.5 ? (aMesh.z > 0.5 ? w : -w) : side;
  // Brightest facing the eye (its true colour, as in the key), darker round the sides.
  float f = 0.6 + 0.4 * clamp(dot(normal, normalize(uToward + 0.35 * uUp - 0.25 * uRight)) * 1.1, 0.0, 1.0);
  vColour = vec4(aColour.rgb * f, aColour.a);
  vId = aId;
  vCap = 1.0;
}`;

const QUAD_VS = `${HEAD}
layout(location = 0) in vec3 aAt;
layout(location = 1) in vec3 aD;
layout(location = 2) in vec4 aColour;
layout(location = 3) in vec4 aId;
layout(location = 4) in float aCap;
void main() {
  gl_Position = place(aAt + aD * uMove);
  vWorld = aAt;
  vColour = aColour;
  vId = aId;
  vCap = aCap;
}`;

const FS = `#version 300 es
precision highp float;
uniform vec4 uCut; // what is kept: dot(xyz, p) >= w
uniform float uAlpha;
uniform int uPick;
in vec3 vWorld;
flat in vec4 vId;
flat in float vCap;
in vec4 vColour;
out vec4 colour;
void main() {
  if (dot(uCut.xyz, vWorld) < uCut.w) discard;
  if (uPick == 1) { colour = vId; return; }
  vec4 c = vColour;
  // Through a cut, the inside of a solid shows as its cut face.
  if (!gl_FrontFacing && vCap > 0.5 && dot(uCut.xyz, uCut.xyz) > 0.0) {
    float hatch = step(0.5, fract((gl_FragCoord.x + gl_FragCoord.y) / 9.0));
    c.rgb = mix(vec3(0.40, 0.44, 0.50), vec3(0.47, 0.51, 0.57), hatch);
  }
  float a = c.a * uAlpha;
  colour = vec4(c.rgb * a, a);
}`;

function program(gl, vs, fs) {
  const p = gl.createProgram();
  for (const [type, text] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
    const s = gl.createShader(type);
    gl.shaderSource(s, text);
    gl.compileShader(s);
    gl.attachShader(p, s);
  }
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || "the 3D drawing did not start");
  const at = {};
  for (const n of ["uCentre", "uRight", "uUp", "uToward", "uView", "uDepth", "uMove", "uPixel", "uCut", "uAlpha", "uPick"]) at[n] = gl.getUniformLocation(p, n);
  return { p, at };
}

const LINE_BYTES = 14 * 4 + 8;
const QUAD_BYTES = 6 * 4 + 12;
const REACH = 6; // px round the pointer looked at when picking

class Painter {
  constructor() {
    const canvas = document.createElement("canvas");
    const gl = canvas.getContext("webgl2", { antialias: true, alpha: true, premultipliedAlpha: true, stencil: false });
    if (!gl) throw new Error("no WebGL 2");
    this.canvas = canvas;
    this.gl = gl;
    this.held = new Map(); // view => its buffers
    this.lost = false;
    canvas.addEventListener("webglcontextlost", (e) => {
      // The phone took the graphics memory back (the app went to the background): made again when it returns.
      e.preventDefault();
      this.lost = true;
      this.held.clear();
    });
    canvas.addEventListener("webglcontextrestored", () => {
      this._start();
      this.lost = false;
      for (const f of this.again) f();
    });
    this.again = new Set();
    this._start();
  }

  _start() {
    const gl = this.gl;
    this.line = program(gl, LINE_VS, FS);
    this.quad = program(gl, QUAD_VS, FS);
    // One round bar, drawn once per line: its sides, then a fan at each end.
    const m = [];
    const at = (i) => [Math.cos((2 * Math.PI * i) / SIDES), Math.sin((2 * Math.PI * i) / SIDES)];
    for (let i = 0; i < SIDES; i++) {
      const [p, q] = [at(i), at(i + 1)];
      m.push(...p, 0, 0, ...q, 0, 0, ...q, 1, 0, ...p, 0, 0, ...q, 1, 0, ...p, 1, 0);
      m.push(0, 0, 1, 1, ...p, 1, 1, ...q, 1, 1, 0, 0, 0, 1, ...q, 0, 1, ...p, 0, 1);
    }
    this.mesh = gl.createBuffer();
    this.meshCount = m.length / 4;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.mesh);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(m), gl.STATIC_DRAW);
    const side = 2 * REACH + 1;
    this.pickFbo = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.pickFbo);
    const colour = gl.createRenderbuffer(), depth = gl.createRenderbuffer();
    gl.bindRenderbuffer(gl.RENDERBUFFER, colour);
    gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA8, side, side);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, colour);
    gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
    gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, side, side);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depth);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  }

  // Which batch a piece goes in: "solid"; "under" (a see-through panel); "site" (soil, water: drawn one by
  // one, furthest first); or a number, the strength a faint piece is drawn with.
  static batchOf(it, alpha) {
    if (it.faded) return 0.18;
    if (it.buried) return 0.12;
    if (it.ghost) return 0.22;
    if (it.alpha != null && it.alpha < 1) return it.alpha;
    if (alpha < 255) return it.site ? "site" : "under";
    return "solid";
  }

  // The view's items as buffers, kept until its items change.
  _load(view) {
    const had = this.held.get(view);
    if (had?.items === view.items) return had;
    if (had) this._drop(had);
    const gl = this.gl;
    const batches = new Map();
    let reach = 1;
    const c = view.center;
    const far = (p) => {
      const d = Math.abs(p[0] - c[0]) + Math.abs(p[1] - c[1]) + Math.abs(p[2] - c[2]);
      if (d > reach) reach = d;
    };
    view.items.forEach((it, i) => {
      if (it.kind !== "line" && it.kind !== "quad") return;
      const col = rgba(it.kind === "line" ? it.color : it.fill);
      const k = Painter.batchOf(it, col[3]);
      let b = batches.get(k);
      if (!b) batches.set(k, (b = { lines: [], quads: [] }));
      if (it.kind === "line") {
        far(it.a);
        far(it.b);
        b.lines.push([it, i + 1, col]);
      } else {
        for (const p of it.pts) far(p);
        b.quads.push([it, i + 1, col]);
        if (it.stroke !== false && k === "solid")
          it.pts.forEach((p, j) => b.lines.push([{ a: p, b: it.pts[(j + 1) % it.pts.length], width: 1 }, i + 1, [86, 92, 100, 255]]));
      }
    });
    const out = { items: view.items, reach: reach * 1.05 + 5, batches: new Map() };
    for (const [k, b] of batches) out.batches.set(k, { lines: this._lines(b.lines), quads: this._quads(b.quads) });
    this.held.set(view, out);
    return out;
  }

  _vao(data, set) {
    const gl = this.gl;
    const vao = gl.createVertexArray(), buf = gl.createBuffer();
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    set();
    gl.bindVertexArray(null);
    return { vao, buf };
  }

  _lines(list) {
    if (!list.length) return null;
    const gl = this.gl;
    const data = new ArrayBuffer(list.length * LINE_BYTES);
    const f = new Float32Array(data), u = new Uint8Array(data);
    const zero = [0, 0, 0];
    list.forEach(([it, id, col], i) => {
      const o = (i * LINE_BYTES) / 4;
      f.set(it.a, o);
      f.set(it.b, o + 3);
      f.set(it.da || zero, o + 6);
      f.set(it.db || zero, o + 9);
      f[o + 12] = (it.size || 0) / 2;
      f[o + 13] = it.width || 1;
      const q = i * LINE_BYTES + 56;
      u.set(col, q);
      u.set([id & 255, (id >> 8) & 255, (id >> 16) & 255, 255], q + 4);
    });
    const got = this._vao(data, () => {
      const spec = [[1, 3, gl.FLOAT, 0], [2, 3, gl.FLOAT, 12], [3, 3, gl.FLOAT, 24], [4, 3, gl.FLOAT, 36], [5, 2, gl.FLOAT, 48], [6, 4, gl.UNSIGNED_BYTE, 56], [7, 4, gl.UNSIGNED_BYTE, 60]];
      for (const [loc, n, type, off] of spec) {
        gl.enableVertexAttribArray(loc);
        gl.vertexAttribPointer(loc, n, type, type === gl.UNSIGNED_BYTE, LINE_BYTES, off);
        gl.vertexAttribDivisor(loc, 1);
      }
      gl.bindBuffer(gl.ARRAY_BUFFER, this.mesh);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 16, 0);
    });
    return { ...got, n: list.length };
  }

  _quads(list) {
    if (!list.length) return null;
    const gl = this.gl;
    // A panel of any number of corners (convex), as a fan of triangles.
    const starts = [];
    let n = 0;
    for (const [it] of list) {
      starts.push(n);
      n += (it.pts.length - 2) * 3;
    }
    const data = new ArrayBuffer(n * QUAD_BYTES);
    const f = new Float32Array(data), u = new Uint8Array(data);
    list.forEach(([it, id, col], i) => {
      const fan = [];
      for (let c = 2; c < it.pts.length; c++) fan.push(0, c - 1, c);
      fan.forEach((c, j) => {
        const at = (starts[i] + j) * QUAD_BYTES;
        f.set(it.pts[c], at / 4);
        if (it.dpts) f.set(it.dpts[c], at / 4 + 3);
        u.set(col, at + 24);
        u.set([id & 255, (id >> 8) & 255, (id >> 16) & 255, 255], at + 28);
        u[at + 32] = it.cull || it.capped ? 1 : 0;
      });
    });
    const got = this._vao(data, () => {
      for (const [loc, n, type, norm, off] of [[0, 3, gl.FLOAT, false, 0], [1, 3, gl.FLOAT, false, 12], [2, 4, gl.UNSIGNED_BYTE, true, 24], [3, 4, gl.UNSIGNED_BYTE, true, 28], [4, 1, gl.UNSIGNED_BYTE, false, 32]]) {
        gl.enableVertexAttribArray(loc);
        gl.vertexAttribPointer(loc, n, type, norm, QUAD_BYTES, off);
      }
    });
    return { ...got, n, starts, mids: list.map(([it]) => [0, 1, 2].map((k) => it.pts.reduce((s, p) => s + p[k], 0) / it.pts.length)) };
  }

  _drop(held) {
    for (const b of held.batches.values())
      for (const g of [b.lines, b.quads])
        if (g) {
          this.gl.deleteVertexArray(g.vao);
          this.gl.deleteBuffer(g.buf);
        }
  }

  _aim(view, held, move, pick) {
    const gl = this.gl;
    const { right, up, toward } = view._basis();
    const s = view.cam.scale;
    const cut = view.cutPlane?.() || [0, 0, 0, -1];
    for (const { p, at } of [this.line, this.quad]) {
      gl.useProgram(p);
      gl.uniform3fv(at.uCentre, view.center);
      gl.uniform3fv(at.uRight, right);
      gl.uniform3fv(at.uUp, up);
      gl.uniform3fv(at.uToward, toward);
      gl.uniform4f(at.uView, (2 * s) / view.w, (2 * s) / view.h, (2 * view.cam.panX) / view.w, (-2 * view.cam.panY) / view.h);
      gl.uniform1f(at.uDepth, held.reach + move * 1.5);
      gl.uniform1f(at.uMove, move);
      gl.uniform4fv(at.uCut, cut);
      gl.uniform1i(at.uPick, pick ? 1 : 0);
      gl.uniform1f(at.uAlpha, 1);
      if (at.uPixel) gl.uniform1f(at.uPixel, 1 / s);
    }
    return toward;
  }

  _batch(b, alpha = 1) {
    const gl = this.gl;
    if (b.quads) {
      gl.useProgram(this.quad.p);
      gl.uniform1f(this.quad.at.uAlpha, alpha);
      gl.bindVertexArray(b.quads.vao);
      gl.drawArrays(gl.TRIANGLES, 0, b.quads.n);
    }
    if (b.lines) {
      gl.useProgram(this.line.p);
      gl.uniform1f(this.line.at.uAlpha, alpha);
      gl.bindVertexArray(b.lines.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, this.meshCount, b.lines.n);
    }
  }

  // Draws the view at the size it has, and gives the canvas to copy from (null: the graphics are away).
  render(view, move = 0) {
    const gl = this.gl;
    if (this.lost || gl.isContextLost()) return null;
    for (const [v, h] of this.held)
      if (v !== view && !v.canvas.isConnected) {
        this._drop(h);
        this.held.delete(v);
      }
    const held = this._load(view);
    const W = Math.max(1, Math.round(view.w * view.dpr)), H = Math.max(1, Math.round(view.h * view.dpr));
    if (this.canvas.width !== W || this.canvas.height !== H) {
      this.canvas.width = W;
      this.canvas.height = H;
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, W, H);
    gl.depthMask(true);
    gl.colorMask(true, true, true, true);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LEQUAL);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    const toward = this._aim(view, held, move, false);
    const solid = held.batches.get("solid"), site = held.batches.get("site"), under = held.batches.get("under");
    const faint = [...held.batches].filter(([k]) => typeof k === "number");
    const ground = () => {
      // Soil and water: see-through, so furthest first and none hides another.
      if (!site) return;
      gl.enable(gl.BLEND);
      gl.depthMask(false);
      if (site.quads) {
        const order = site.quads.mids.map((m, i) => [m[0] * toward[0] + m[1] * toward[1] + m[2] * toward[2], i]).sort((a, b) => a[0] - b[0]);
        gl.useProgram(this.quad.p);
        gl.bindVertexArray(site.quads.vao);
        for (const [, i] of order) gl.drawArrays(gl.TRIANGLES, site.quads.starts[i], (site.quads.starts[i + 1] ?? site.quads.n) - site.quads.starts[i]);
      }
      if (site.lines) this._batch({ lines: site.lines });
      gl.depthMask(true);
      gl.disable(gl.BLEND);
    };
    // One element looked at in full soil: the soil goes behind it. Else it hides what is in it.
    const back = view.siteView?.soil === "full" && (view.scene?.focus || view.scene?.selected);
    if (back) ground();
    gl.disable(gl.BLEND);
    if (solid) this._batch(solid);
    if (!back) ground();
    if (under) {
      gl.enable(gl.BLEND);
      gl.depthMask(false);
      gl.enable(gl.POLYGON_OFFSET_FILL);
      gl.polygonOffset(1, 2);
      this._batch(under);
      gl.disable(gl.POLYGON_OFFSET_FILL);
      gl.depthMask(true);
    }
    if (faint.length) {
      // Their nearest faces only: first their depth alone, then their colour where it is that near.
      gl.disable(gl.BLEND);
      gl.colorMask(false, false, false, false);
      for (const [, b] of faint) this._batch(b);
      gl.colorMask(true, true, true, true);
      gl.enable(gl.BLEND);
      for (const [k, b] of faint) this._batch(b, k);
    }
    gl.disable(gl.BLEND);
    gl.bindVertexArray(null);
    return this.canvas;
  }

  // The item drawn at a point of the view (px), or the nearest one within a few px; null when none.
  pick(view, x, y, move = 0) {
    const gl = this.gl;
    if (this.lost || gl.isContextLost()) return null;
    const held = this._load(view);
    const side = 2 * REACH + 1;
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.pickFbo);
    gl.viewport(REACH - Math.round(x), REACH - Math.round(view.h - y), Math.round(view.w), Math.round(view.h));
    gl.disable(gl.BLEND);
    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LEQUAL);
    gl.depthMask(true);
    gl.clearColor(0, 0, 0, 0);
    this._aim(view, held, move, true);
    const px = new Uint8Array(side * side * 4);
    let found = null;
    // The structure first; the soil and the water only where there is nothing else.
    for (const keys of [["solid", "under", ...[...held.batches.keys()].filter((k) => typeof k === "number" && k > 0.25)], ["site"]]) {
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      for (const k of keys) if (held.batches.has(k)) this._batch(held.batches.get(k));
      gl.readPixels(0, 0, side, side, gl.RGBA, gl.UNSIGNED_BYTE, px);
      let near = 1e9;
      for (let j = 0; j < side; j++)
        for (let i = 0; i < side; i++) {
          const o = (j * side + i) * 4;
          const id = px[o] + px[o + 1] * 256 + px[o + 2] * 65536;
          const d = (i - REACH) ** 2 + (j - REACH) ** 2;
          if (id && d < near) {
            near = d;
            found = view.items[id - 1];
          }
        }
      if (found) break;
    }
    gl.bindVertexArray(null);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    return found;
  }
}

let shared;
// The page's one painter, or null where the browser has no WebGL 2.
export function painter() {
  if (shared === undefined) {
    try {
      shared = new Painter();
    } catch {
      shared = null;
    }
  }
  return shared;
}
