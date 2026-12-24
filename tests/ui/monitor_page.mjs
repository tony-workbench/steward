// The monitor ("/", ui/app.js) on the real page code against a live server (tests/test_frontend.py
// starts it): every screen is drawn and checked for "null" or "undefined" on the page, for empty states
// that say why, for every word index.html marks having an English entry, and for the page being in
// English only (no Chinese character anywhere, no language switch).
// Usage: node monitor_page.mjs APP_JS BASE_URL MODE (MODE: "empty" before any run, "full" after one,
// "demo" on the finished sandbox week).
import { loadPage, at } from "./dom.mjs";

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
  // what opens on a click has a real button in it, so the keyboard reaches it
  for (const id of ["mail-list", "runs"]) check(p.ids[id].all().some((e) => e.tag === "button" && cls("opener")(e)), `#${id} opens with a button`);
  const emails = (await p.api("GET", "/api/v1/emails?limit=300")).emails;
  check(emails.length > 0, "the run wrote emails to show");
}
check(p.alerts.length === 0, "no error popped up: " + p.alerts.join("; "));
// The week picture names its days with the day of the month ("Mon 30"); the static sample site sets
// STEWARD_NO_DATES and gets the weekday only. On a phone (or a tablet, a screen up to 1060px wide) the picture is drawn
// stacked: the ten days, the two trays and every meeting lie inside a picture 420 wide.
if (mode === "demo") {
  // a meeting still to come can be moved or cancelled from a list too, not only by dragging it
  await p.RENDER.meetings();
  const lists = p.ids["cal-week"].all().filter(cls("slot-change"));
  check(lists.length > 0, "the meetings to come have a list to change them: " + lists.length);
  check(lists.every((e) => e.getAttribute("aria-label") && e.kids.length >= 11 && e.kids.at(-1).value === "cancel"), "with the days to move to, and cancel last");
  const names = (page) => page.week.svg.querySelectorAll("text.wk-dayname").map((e) => e.textContent);
  check(names(p).length === 10 && names(p).every((n) => /^[A-Za-z]{3} \d{1,2}$/.test(n)), "the days are named with their day of the month: " + names(p));
  check(p.week.svg.getAttribute("viewBox") === "0 0 1100 600", "a wide screen gets the wide picture");
  // the sample site's page: a phone's width, and the flag its stand-in sets
  const phone = await loadPage(appJs, base, { matchMedia: (q) => ({ matches: /max-width/.test(q) }), STEWARD_NO_DATES: true });
  await sleep(300);  // the page's own first draw
  await phone.pollStatus();
  await phone.renderWeek();
  await phone.pollWeek();
  const svg = phone.week.svg, wide = Number(svg.getAttribute("viewBox").split(" ")[2]);
  check(wide === 420 && svg.classList.contains("narrow"), "a phone gets the stacked picture: " + svg.getAttribute("viewBox"));
  const inside = (x, w) => x >= 0 && x + w <= wide;
  const boxes = [...svg.querySelectorAll("rect.wk-cell"), ...svg.querySelectorAll("rect.wk-traybox")];
  check(boxes.length === 12 && boxes.every((r) => inside(Number(r.attrs.x), Number(r.attrs.width))), "the ten days and both trays fit the phone's picture");
  const blocks = svg.querySelectorAll("g.wk-block");
  check(blocks.length > 0 && blocks.every((b) => inside(at(b).x, Number(b.querySelector("rect.wk-slot").attrs.width))), "every meeting fits it too: " + blocks.length);
  const marks = svg.querySelectorAll("g.wk-bounced");
  check(marks.length > 0 && marks.every((m) => inside(at(m).x, 24)), "and the stopped emails stay inside their tray");
  check(names(phone).length === 10 && names(phone).every((n) => /^[A-Za-z]{3}$/.test(n)), "with STEWARD_NO_DATES the days are named by weekday only: " + names(phone));
  phone.showStep(phone.week.beats.length, false);
  const times = (page) => page.week.svg.querySelectorAll("text.wk-time").map((e) => e.textContent);
  check(times(phone).length > 0 && times(phone).every((t) => t === ""), "and no meeting shows its hour: " + times(phone));
  check(/^[A-Za-z]{3}$/.test(phone.ids["week-clock"].textContent), "and the clock too, without the hour: " + phone.ids["week-clock"].textContent);
  p.showStep(p.week.beats.length, false);
  check(/^[A-Za-z]{3} \d{1,2}, \d/.test(p.ids["week-clock"].textContent), "the app's clock keeps the day of the month: " + p.ids["week-clock"].textContent);
}
console.log(failed.length ? `${failed.length} failed` : `all passed (${mode})`);
process.exit(failed.length ? 1 : 0);
