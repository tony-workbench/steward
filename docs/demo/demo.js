// The demo site's stand-in for the Steward server. inbox.js (copied unchanged from src/steward/ui)
// calls fetch("/api/v1/..."); this file answers those calls in the browser from data.json, which
// scripts/export_demo_site.py captured from a real mock-mode run. Every answer below is a body the real
// API gave in that run; pressing a button moves the page to the state the run reached after the same
// press (the demo applies "the next run" at once). Nothing leaves the browser. State is kept in
// localStorage when the browser allows it, and in memory when it does not.
"use strict";

(function () {
  const KEY = "steward-demo-state-v1";
  const realFetch = window.fetch.bind(window);
  let data = null, state = null;

  const clone = (x) => JSON.parse(JSON.stringify(x));

  // The sample pages show no calendar dates. In the text the run wrote, "Thu Dec 3, 11 AM" reads "Thu, 11 AM",
  // a date by itself ("due Dec 5") reads as its weekday, and "until 2026-12-30" is left out. Fields that are
  // only a date or a time stamp are kept as they are: the page's scripts read them.
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const MONTH = "(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\\.?";
  const DAY = "((?:Mon|Tues?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)(?:day)?)";
  const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  function noDates(x, year) {
    if (Array.isArray(x)) return x.map((v) => noDates(v, year));
    if (x && typeof x === "object") return Object.fromEntries(Object.entries(x).map(([k, v]) => [k, noDates(v, year)]));
    if (typeof x !== "string" || /^\d{4}-\d\d-\d\d(T[\d:.+Z-]*)?$/.test(x)) return x;
    return x.replace(new RegExp("\\b" + DAY + ",? " + MONTH + " \\d{1,2}(?:, \\d{4})?\\b", "g"), "$1")
      .replace(new RegExp("\\b" + MONTH + " (\\d{1,2})\\b", "g"), (all, m, d) => DAYS[new Date(Date.UTC(year, MONTHS.indexOf(m.slice(0, 3)), Number(d))).getUTCDay()] || all)
      .replace(/,? until \d{4}-\d\d-\d\d/g, "");
  }
  window.STEWARD_NO_DATES = true;  // inbox.js then names a day by its weekday and a permission's end by the days left
  window.stewardNoDates = (x, now) => noDates(x, new Date(now || (data && data.virtual_now) || Date.now()).getFullYear());  // away.js uses it too
  const ready = realFetch("data.json", { cache: "no-store" }).then((r) => r.json()).then((d) => {
    data = d;
    window.STEWARD_NOW = Date.parse(d.virtual_now);  // inbox.js reads time limits against the sample data's clock
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(KEY) || "null"); } catch (e) { saved = null; }
    state = saved && saved.stamp === stamp() ? saved : fresh();
    return state;
  });

  function stamp() { return String(data.virtual_now) + "|" + String(data.state.summary.since); }
  function fresh() {
    const s = clone(data.state);
    return { stamp: stamp(), questions: s.questions.questions, offers: s.offers.offers, held: s.held.held,
      grants: s.grants.grants, baseline: s.grants.baseline, summary: s.summary, revoked: 0, answered: {} };
  }
  function save() { try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (e) { /* storage blocked: memory only */ } }

  function reply(status, body) {
    body = window.stewardNoDates(body);
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }
  class Refused extends Error { constructor(status, msg) { super(msg); this.status = status; } }

  // Every revoke result the run captured, by grant id: what the grant looked like after its Revoke.
  function revokeResults() {
    const out = Object.assign({}, data.actions.revoke || {});
    for (const q of Object.values(data.answers || {})) for (const v of Object.values(q)) Object.assign(out, v.revoke || {});
    return out;
  }
  function applyRevoke(id) {
    const i = state.grants.findIndex((g) => g.id === id);
    if (i < 0) throw new Refused(404, id.startsWith("task:") ? "no such task, or it is not active" : "no such key in keys.md");
    const g = state.grants[i];
    if (!g.revoke) throw new Refused(409, id.startsWith("task:") ? "no such task, or it is not active" : "no such key in keys.md");
    const known = revokeResults()[id];
    if (known && known.grant_after === null) { state.grants.splice(i, 1); return known; }
    const after = known && known.grant_after ? clone(known.grant_after)
      : Object.assign(clone(g), { revoke: null, state: g.kind === "task" ? "stopped by you" : "off" });
    after.until = g.until;  // keep this grant's own end date (a key's days may differ from the run's)
    state.grants[i] = after;
    return known;
  }
  const activeCount = () => state.grants.filter((g) => g.state === "on").length;

  function addDays(iso, days) {
    const d = new Date(String(iso).slice(0, 10) + "T00:00:00Z");
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
  }

  const routes = [
    ["GET", /^\/api\/v1\/questions$/, () => ({ questions: state.questions })],
    ["GET", /^\/api\/v1\/offers$/, () => ({ offers: state.offers })],
    ["GET", /^\/api\/v1\/held$/, () => ({ held: state.held })],
    ["GET", /^\/api\/v1\/grants$/, () => ({ grants: state.grants, active: activeCount(), problems: [], baseline: state.baseline })],
    ["GET", /^\/api\/v1\/summary$/, () => Object.assign({}, state.summary, { revoked_or_undone: (state.summary.revoked_or_undone || 0) + state.revoked })],
    ["POST", /^\/api\/v1\/questions\/([^/]+)\/answer$/, (m, body) => {
      const qid = decodeURIComponent(m[1]);
      const q = state.questions.find((x) => x.qid === qid);
      if (!q) throw state.answered[qid] ? new Refused(409, "the question is answered, not open") : new Refused(404, "no such question");
      const word = String(body.answer || "").trim().toUpperCase();
      if (!(q.options || []).includes(word)) throw new Refused(400, "answer must be one of " + (q.options || []).join(", "));
      const days = body.days;
      if (days !== undefined && days !== null && (word !== "ALWAYS" || !Number.isInteger(days) || days < 1 || days > 365)) {
        throw new Refused(400, "days is a whole number from 1 to 365, with ALWAYS only");
      }
      const v = ((data.answers || {})[qid] || {})[word];
      if (!v) throw new Refused(409, "this answer is not part of the sample");
      const response = clone(v.response);
      const sent = word === "ALWAYS" ? (days || null) : null;
      if ("days" in response) response.days = sent;
      for (const g of v.grants_added || []) {
        const add = clone(g);
        if (word === "ALWAYS" && add.kind === "book" && add.until) {  // the key lasts the days pressed (none: no end)
          add.until = sent ? addDays(data.virtual_now, sent) : null;
          add.what = add.what.replace(/, until \d{4}-\d{2}-\d{2}\.$/, "") .replace(/\.$/, "") + (add.until ? `, until ${add.until}.` : ".");
        }
        const at = state.grants.findIndex((x) => x.id === add.id);
        if (at >= 0) state.grants[at] = add; else state.grants.unshift(add);
      }
      for (const g of v.grants_changed || []) {
        const at = state.grants.findIndex((x) => x.id === g.id);
        if (at >= 0) state.grants[at] = clone(g);
      }
      const base = data.state.summary;
      for (const k of ["emails", "handled_for_you", "asked_you", "stopped", "left_for_you"]) {
        state.summary[k] = (state.summary[k] || 0) + ((v.summary_after || {})[k] - (base[k] || 0) || 0);
      }
      state.questions = state.questions.filter((x) => x.qid !== qid);
      state.answered[qid] = word;
      return [v.status || 202, response];
    }],
    ["POST", /^\/api\/v1\/offers\/([^/]+)\/answer$/, (m, body) => {
      const o = state.offers.find((x) => x.id === decodeURIComponent(m[1]));
      if (!o) throw new Refused(404, "no such offer");
      if (o.waiting) throw new Refused(409, "this offer already has an answer waiting for the next run");
      const word = String(body.answer || "").toLowerCase();
      if (!["yes", "no"].includes(word)) throw new Refused(400, "answer must be yes or no");
      o.waiting = true;
      return [202, { accepted: true, next: "the next run applies it" + (word === "yes" ? "; the key is in force from the run after" : "") }];
    }],
    ["POST", /^\/api\/v1\/held\/([^/]+)\/release$/, (m) => {
      const id = decodeURIComponent(m[1]);
      const h = state.held.find((x) => x.email_id === id);
      if (!h) throw new Refused(404, "Steward did not stop that email");
      if (h.released) throw new Refused(409, "already released");
      h.released = true;
      const known = (data.actions.release || {})[id];
      return [known ? known.status : 202, known ? known.response : { releasing: id, next: "the next run takes the Stopped label off it" }];
    }],
    ["POST", /^\/api\/v1\/keys\/off$/, (m, body) => {
      const who = String(body.who || "").trim().toLowerCase();
      const known = applyRevoke("key:" + who);
      state.revoked += 1;
      return [200, known ? known.response : { off: who, next: "from the next run Steward asks you about them again" }];
    }],
    ["POST", /^\/api\/v1\/tasks\/([^/]+)\/stop$/, (m) => {
      const tid = decodeURIComponent(m[1]);
      const known = applyRevoke("task:" + tid);
      state.revoked += 1;
      return [known ? known.status : 202, known ? known.response
        : { stopping: tid, next: "the next run takes no further step under it; press STOP to halt everything at once" }];
    }],
    ["POST", /^\/api\/v1\/grants\/revoke-all$/, () => {
      const keys = state.grants.filter((g) => g.kind === "book" && g.state === "on" && g.revoke).map((g) => g.who);
      const tasks = state.grants.filter((g) => g.kind === "task" && g.state === "on" && g.revoke).map((g) => g.id.slice(5));
      for (const w of keys) applyRevoke("key:" + w);
      for (const t of tasks) applyRevoke("task:" + t);
      state.revoked += 1;
      const known = data.actions.revoke_all || { status: 200, response: {} };
      return [known.status, Object.assign({}, known.response, { keys_off: keys, tasks_stopping: tasks, approvals_dropped: [], still_in_env: [] })];
    }],
  ];

  async function handle(method, path, body) {
    await ready;
    for (const [mth, rx, fn] of routes) {
      const m = path.match(rx);
      if (!m || mth !== method) continue;
      try {
        const out = fn(m, body || {});
        if (method !== "GET") save();
        return Array.isArray(out) ? reply(out[0], out[1]) : reply(200, out);
      } catch (e) {
        if (e instanceof Refused) return reply(e.status, { error: e.message });
        throw e;
      }
    }
    return reply(404, { error: "no such endpoint", see: "this page answers only the approval page's routes" });
  }

  window.fetch = function (input, opts) {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    const at = url.pathname.indexOf("/api/v1/");
    if (at < 0) return realFetch(input, opts);
    const method = String((opts && opts.method) || "GET").toUpperCase();
    let body = {};
    try { body = opts && opts.body ? JSON.parse(opts.body) : {}; } catch (e) { body = {}; }
    return handle(method, url.pathname.slice(at), body);
  };

  window.stewardDemoReset = function () {
    try { localStorage.removeItem(KEY); } catch (e) { /* storage blocked */ }
    location.reload();
  };
  document.addEventListener("DOMContentLoaded", () => {
    const b = document.getElementById("demo-reset");
    if (b) b.addEventListener("click", () => window.stewardDemoReset());
    // The Gmail button plays a connect and says so: no request is made, no account is involved.
    const g = document.getElementById("gmail-btn"), said = document.getElementById("gmail-sim");
    if (g && said) g.addEventListener("click", () => {
      if (g.classList.contains("busy")) return;
      const on = !g.classList.contains("on");
      g.classList.remove("pop");
      g.classList.add("busy");
      setTimeout(() => {
        g.classList.remove("busy");
        g.classList.toggle("on", on);
        if (on) g.classList.add("pop");
        g.setAttribute("aria-label", on ? "Gmail connected (simulated)" : "Connect Gmail (simulated)");
        said.textContent = on ? "Simulated" : "";
      }, 700);
    });
  });
})();
