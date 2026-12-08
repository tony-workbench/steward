// The monitor ("/", ui/app.js) on the real page code against a live server (tests/test_frontend.py
// starts it): every screen is drawn and checked for "null" or "undefined" on the page, for empty states
// that say why, for every word index.html marks having an English entry, and for the page being in
// English only (no Chinese character anywhere, no language switch).
// Usage: node monitor_page.mjs APP_JS BASE_URL MODE (MODE: "empty" before any run, "full" after one,
// "demo" on the finished sandbox week).
import { loadPage } from "./dom.mjs";

const [appJs, base, mode] = process.argv.slice(2);
const failed = [];
function check(ok, what) { if (!ok) { failed.push(what); console.log("FAIL " + what); } }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const CJK = /[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]/;

const p = await loadPage(appJs, base, { localStorage: { getItem: () => "zh", setItem() {} } });
check(p.L("tab_week") === "Your week", "the page is in English, whatever was stored before");
check(!p.ids.lang, "there is no language switch");

// Every key is one English string, none a placeholder.
for (const [k, text] of Object.entries(p.I18N)) {
  check(typeof text === "string" && text.trim(), "an English string for " + k);
  check(!/\b(TODO|lorem|xxx|FIXME)\b/i.test(text) && !CJK.test(text), "no placeholder and no Chinese in " + k);
}
// Every word index.html marks has an entry.
const keys = [...p.html.matchAll(/data-i18n(?:-ph|-title|-aria)?="([\w-]+)"/g)].map((m) => m[1]);
check(keys.length > 50, "index.html marks its words: " + keys.length);
for (const k of keys) check(p.I18N[k], "index.html's " + k + " has an entry");
check(!CJK.test(p.html), "index.html has no Chinese");

const junk = /null|undefined|NaN|\[object /;
const SCREENS = ["week", "keys", "overview", "live", "mail", "meetings", "safety", "runs"];
await p.pollStatus();
await p.pollLive();
for (const t of SCREENS) {
  p.state.tab = t;
  try { await p.RENDER[t](); } catch (e) { check(false, `${t} draws without an error: ${e.stack || e}`); }
}
if (p.state.live.snapshot) p.renderLive(p.state.live.snapshot);
await sleep(50);
const roots = Object.entries(p.ids).filter(([, e]) => e.kids.length);
for (const [id, e] of roots) {
  check(!junk.test(e.textContent), `#${id} shows no null/undefined: ${e.textContent.slice(0, 200)}`);
  check(!CJK.test(e.textContent), `#${id} has no Chinese: ${e.textContent.slice(0, 200)}`);
}
const cls = (c) => (e) => e.classList && e.classList.contains(c);
const all = roots.flatMap(([, r]) => r.all());
const empties = all.filter((e) => cls("empty")(e) || (e.tag === "td" && cls("muted")(e) && e.parent && e.parent.kids.length === 1));
if (mode === "empty") check(empties.length >= 8, "an empty server shows its empty states: " + empties.length);
for (const e of empties) if (e.textContent !== "free") check(e.textContent.length >= 8, "an empty state says why: " + e.textContent);
if (mode !== "empty") {
  const emails = (await p.api("GET", "/api/v1/emails?limit=300")).emails;
  check(emails.length > 0, "the run wrote emails to show");
}
check(p.alerts.length === 0, "no error popped up: " + p.alerts.join("; "));
console.log(failed.length ? `${failed.length} failed` : `all passed (${mode})`);
process.exit(failed.length ? 1 : 0);
