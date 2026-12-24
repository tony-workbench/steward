// The approval inbox's loading and error states (ui/inbox.js under Node with tests/ui/dom.mjs, no server):
// "Loading…" until the first answer, a line saying the load failed when the API cannot be reached, and that
// line gone again once a refresh works. Run by tests/test_inbox_page.py; argv: inbox.html, inbox.js.
import fs from "node:fs";
import vm from "node:vm";
import { El, Node } from "./dom.mjs";

const [, , htmlPath, js] = process.argv;
const fail = (m) => { console.error("FAIL: " + m); process.exit(1); };
const ok = (c, m) => { if (!c) fail(m); };
const html = fs.readFileSync(htmlPath, "utf8");
const ids = {};
for (const m of html.matchAll(/<(\w+)([^>]*)\sid="([\w-]+)"([^>]*)>([^<]*)/g)) {
  const e = new El(m[1]); ids[m[3]] = e;
  if (/\shidden/.test(m[2] + m[4])) e.hidden = true;
  const busy = (m[2] + m[4]).match(/aria-busy="(\w+)"/); if (busy) e.setAttribute("aria-busy", busy[1]);
  if (m[5].trim()) e.append(m[5].trim());
}
ids.pending.append(ids.loading);
const main = new El("main");
let up = false;
const replies = { questions: { questions: [] }, offers: { offers: [] }, held: { held: [] }, grants: { grants: [] }, summary: { emails: 0 } };
const ctx = {
  document: { querySelector: (s) => (s === "main" ? main : s.startsWith("meta") ? { content: "t" } : null),
    getElementById: (id) => ids[id] || (main.all().find((e) => e.id === id) || null), createElement: (t) => new El(t) },
  location: { hash: "", search: "", pathname: "/inbox" }, history: { replaceState() {} },
  Node, console, JSON, Promise, Object, String, Number, Array, Error, Intl, Date, RegExp,
  setTimeout: () => 0, setInterval: () => 0, confirm: () => true,
  fetch: async (path) => {
    if (!up) throw new Error("Failed to fetch");
    const key = path.split("?")[0].split("/").pop();
    return { ok: true, status: 200, json: async () => replies[key] };
  },
};
vm.createContext(ctx);
ok(ids.pending.textContent === "Loading…" && ids.pending.getAttribute("aria-busy") === "true", "the waiting panel says Loading… before any data");
vm.runInContext(fs.readFileSync(js, "utf8") + "\n;globalThis.inbox = { ready, load, T, data };", ctx);
await ctx.inbox.ready;
const line = main.all().find((e) => e.id === "load-error");
ok(line && !line.hidden && line.getAttribute("role") === "alert", "a failed load shows a line that is announced");
ok(line.textContent.startsWith(ctx.inbox.T.en.load_failed), "the line says the approvals could not be loaded");
ok(ids.pending.textContent === ctx.inbox.T.en.load_failed && ids.pending.getAttribute("aria-busy") === null,
  "the waiting panel no longer says Loading… once the load failed");
up = true;
await ctx.inbox.load();
ok(line.hidden, "the error line goes once a refresh works");
ok(ids.pending.textContent === ctx.inbox.T.en.empty_pending, "the panel then shows what the API answered");
ok(/<details>[\s\S]*Why not just click "Allow"\?[\s\S]*<details>[\s\S]*Why does email need its own approvals\?/.test(html),
  "the page answers the two questions at the top");
ok(/id="toast" role="status" aria-live="polite"/.test(html), "messages are announced");
const goodFetch = ctx.fetch;
for (const lateFailure of [false, true]) {
  let resume;
  const delayed = new Promise(resolve => { resume = resolve; });
  ctx.fetch = async path => {
    if (!path.includes("summary")) return goodFetch(path);
    await delayed;
    if (lateFailure) throw new Error("stale error");
    return {ok:true, json:async () => ({emails:99})};
  };
  const stale = ctx.inbox.load();
  ctx.fetch = goodFetch;
  await ctx.inbox.load();
  resume();
  await stale;
  ok(ctx.inbox.data.week.emails === 0, "a stale response cannot replace the new snapshot");
}
console.log("OK states");
