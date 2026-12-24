// A small stand-in for the browser, enough to run the monitor's own scripts under Node against a
// running Steward server: elements, SVG, classes, events, pointer capture and fetch. It has no
// layout or paint, so it checks what the page does (which requests it sends, what it draws and
// where), not how it looks. Used by tests/test_week_page.py.
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

export class Node {}
export class Text extends Node { constructor(t) { super(); this.t = t; } }
export class El extends Node {
  constructor(tag, ns) {
    super();
    Object.assign(this, { tag, ns, attrs: {}, kids: [], style: {}, dataset: {}, parent: null, hidden: false, disabled: false, _ev: {} });
    const self = this;
    this.classList = {
      add: (c) => self._cls(c, true), remove: (c) => self._cls(c, false),
      toggle: (c, on) => self._cls(c, on === undefined ? !self.classList.contains(c) : !!on),
      contains: (c) => (self.attrs.class || "").split(/\s+/).includes(c),
    };
  }
  _cls(c, on) { const l = new Set((this.attrs.class || "").split(/\s+/).filter(Boolean)); on ? l.add(c) : l.delete(c); this.attrs.class = [...l].join(" "); return on; }
  set className(v) { this.attrs.class = v; } get className() { return this.attrs.class || ""; }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return this.attrs[k] ?? null; }
  removeAttribute(k) { delete this.attrs[k]; }
  prepend(...ks) { const old = this.kids; this.kids = []; this.append(...ks); for (const k of old) if (!this.kids.includes(k)) this.kids.push(k); }
  // As in a browser, anything that is not a node becomes text: null is written as "null" and undefined
  // as "undefined", so a page that passes either shows it (tests look for exactly that).
  append(...ks) { for (const k of ks) { const n = k instanceof Node ? k : new Text(String(k)); if (n.parent) n.remove(); n.parent = this; this.kids.push(n); } }
  replaceChildren(...ks) { for (const k of this.kids) k.parent = null; this.kids = []; this.append(...ks); }
  remove() { if (this.parent) this.parent.kids = this.parent.kids.filter((k) => k !== this); this.parent = null; }
  set textContent(v) { this.kids = [new Text(String(v))]; } get textContent() { return this.kids.map((k) => k.t ?? k.textContent).join(""); }
  addEventListener(type, fn, opts) { (this._ev[type] = this._ev[type] || []).push({ fn, once: !!(opts && opts.once) }); }
  removeEventListener(type, fn) { this._ev[type] = (this._ev[type] || []).filter((l) => l.fn !== fn); }
  dispatch(type, ev = {}) {
    const e = { type, currentTarget: this, target: this, preventDefault() {}, stopPropagation() {}, pointerId: 1, ...ev };
    for (const l of [...(this._ev[type] || [])]) { if (l.once) this.removeEventListener(type, l.fn); l.fn(e); }
    if (type === "click" && this.onclick) return this.onclick(e);
  }
  click() { return this.dispatch("click"); }
  setPointerCapture() {}
  getScreenCTM() { return { inverse: () => ({}) }; }  // no layout: page and SVG coordinates are the same
  createSVGPoint() { return { x: 0, y: 0, matrixTransform() { return { x: this.x, y: this.y }; } }; }
  contains(e) { return e === this || this.all().includes(e); }
  all() { const r = []; for (const k of this.kids) if (k instanceof El) r.push(k, ...k.all()); return r; }
  _match(sel) {
    const m = sel.match(/^([a-z]*)((?:\.[\w-]+)*)(?:\[data-(\w+)="([^"]*)"\])?$/);
    if (!m) return false;
    if (m[1] && this.tag !== m[1]) return false;
    if (!m[2].split(".").filter(Boolean).every((c) => this.classList.contains(c))) return false;
    return !m[3] || this.dataset[m[3]] === m[4];
  }
  querySelectorAll(sel) { const last = sel.trim().split(/\s+/).pop(); return this.all().filter((e) => e._match(last)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

// The translate(x y) a block or letter was drawn at.
export function at(el) {
  const m = String(el.getAttribute("transform") || "").match(/translate\(([-\d.]+)[ ,]+([-\d.]+)\)/);
  return m ? { x: +m[1], y: +m[2] } : null;
}

// Loads the page's scripts with the ids the served page really has (an id the page does not have is null, as in
// a browser). Every request the page makes goes to the server and is recorded in `calls`. `extra` adds
// globals (localStorage, for a language the page should open in).
export async function loadPage(appJs, base, extra = {}) {
  const html = await (await fetch(base + "/?k=" + (process.env.STEWARD_PAGE_KEY || ""))).text();
  const token = (html.match(/<meta name="steward-token" content="([^"]+)"/) || [])[1];
  if (!token) throw new Error("the page has no steward-token meta");
  const ids = {};
  for (const m of html.matchAll(/<(\w+)[^>]*\sid="([\w-]+)"/g)) {
    const e = ids[m[2]] = new El(m[1]);
    if (/\shidden[\s>]/.test(m[0])) e.hidden = true;
    if (m[1] === "input" || m[1] === "select") e.value = "";
    if (m[1] === "table") { const tb = new El("tbody"); e.append(tb); e.tBodies = [tb]; }
  }
  const body = new El("body");
  const calls = [], alerts = [];
  const document = {
    querySelector: (sel) => (sel.startsWith("meta") ? { content: token } : null), querySelectorAll: () => [],
    addEventListener() {}, activeElement: body, body,
    getElementById: (id) => ids[id] || null, createElement: (t) => new El(t), createElementNS: (ns, t) => new El(t, ns),
  };
  const ctx = {
    document, window: { addEventListener() {} }, location: { hash: "#week", search: "", pathname: "/" }, history: { replaceState() {} }, Node, console, Date, Math, JSON, Promise, Set, Map,
    Object, String, Number, Array, Error, RegExp, Intl, URL, encodeURIComponent, isNaN, setTimeout, clearTimeout, setInterval: () => 0,
    alert: (m) => alerts.push(m),
    fetch: (path, o = {}) => { calls.push({ method: o.method || "GET", path, body: o.body ? JSON.parse(o.body) : undefined }); return fetch(base + path, o); },
  };
  Object.assign(ctx, extra);
  vm.createContext(ctx);
  // The page's script is several plain files (helpers.js ... app.js): each is run in the page's order, in
  // one context, as a browser runs the page's <script> tags; `appJs` names the last of them.
  const scripts = [...html.matchAll(/<script src="\/ui\/([\w.-]+\.js)"><\/script>/g)].map((m) => m[1]);
  if (!scripts.length || scripts[scripts.length - 1] !== path.basename(appJs)) throw new Error("the page does not end with " + path.basename(appJs) + ": " + scripts);
  for (const name of scripts) vm.runInContext(fs.readFileSync(path.join(path.dirname(appJs), name), "utf8"), ctx, { filename: name });
  vm.runInContext(`
;globalThis.page = { week, state, showStep, goLive, pollWeek, pollStatus, renderWeek, fold, dayBox, gridDays, G,
  RENDER, I18N, L, V, storyLine, whyLine, renderLive, pollLive, errText, api, noteParts, reasonPart, reasonList };`, ctx);
  return { ...ctx.page, ids, calls, alerts, ctx, html };
}
