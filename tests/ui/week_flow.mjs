// The demo, step by step, on the real page code against a live sandbox server (tests/test_week_page.py
// starts it): play the week, drag a meeting to another day and out of the calendar, Undo a letter in
// the outbox list, ring the bell and answer BOOK, then STOP with a letter waiting.
// Usage: node week_flow.mjs APP_JS BASE_URL. Prints one line per check; exits 1 if any failed.
import { at, loadPage } from "./dom.mjs";

const [appJs, base] = process.argv.slice(2);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const failed = [];
function check(ok, what) { console.log((ok ? "ok   " : "FAIL ") + what); if (!ok) failed.push(what); }

const p = await loadPage(appJs, base);
const posts = () => p.calls.filter((c) => c.method === "POST");
const text = (el, cls) => el.all().filter((e) => e.classList.contains(cls)).map((e) => e.textContent);
const figures = () => p.week.layers.blocks.kids.map((g) => ({ g, name: text(g, "wk-name")[0], time: text(g, "wk-time")[0], id: g.dataset.id, ...at(g) }));
const fig = (name) => figures().find((f) => f.name === name);
const dayAt = (f) => f && p.gridDays().find((d) => { const r = p.dayBox(d); return f.x >= r.x && f.x < r.x + r.w && f.y >= r.y && f.y < r.y + r.h; });
const centre = (day) => { const r = p.dayBox(day); return { x: r.x + r.w / 2, y: r.y + r.h / 2 }; };
const letters = () => p.week.layers.air.kids.map((g) => ({ g, label: text(g, "wk-summary")[0], word: text(g, "wk-mark")[0], undo: g.all().find((e) => e.classList.contains("wk-undo")) }));
const letter = (label) => letters().find((l) => l.label === label);
async function until(ok, ms = 30000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { await p.pollStatus(); await p.pollWeek(); if (ok()) return true; await sleep(250); }
  return false;
}
async function drag(f, to) {
  f.g.dispatch("pointerdown", { clientX: f.x, clientY: f.y });
  f.g.dispatch("pointermove", { clientX: (f.x + to.x) / 2, clientY: (f.y + to.y) / 2 });
  f.g.dispatch("pointermove", { clientX: to.x, clientY: to.y });
  f.g.dispatch("pointerup", { clientX: to.x, clientY: to.y });
  await sleep(300);
}
function stat(label) {
  const box = p.ids["week-stats"].all();
  const i = box.findIndex((e) => e.classList.contains("stat-l") && e.textContent === label);
  const n = box.slice(0, i).reverse().find((e) => e.classList.contains("stat-n"));
  return n ? n.textContent : null;
}
function button(root, label) { return root.all().find((e) => e.tag === "button" && (e.textContent === label || (e.dataset && e.dataset.answer === label))); }

await sleep(300);
await p.pollStatus();
await p.renderWeek();

// 1. Playing the week: Sam waits in the Waiting tray, then the whole week plays to the live calendar.
const sam = p.week.beats.findIndex((b) => b.pile === "asked_owner" && /Sam/.test(b.who));
p.showStep(sam + 1, false);
await sleep(20);
const waits = (name) => p.week.layers.trays.all().some((e) => e.classList.contains("wk-who") && e.textContent === name);
const drawn = (cls) => text(p.week.layers.trays, "wk-count").length && p.week.layers.trays.all().find((e) => e.classList.contains(cls));
check(waits("Sam"), "Sam waits in the Waiting tray while Steward asks you");
check(p.ids["week-caption"].textContent === p.week.beats[sam].text, "the caption is the story line of that beat");
p.week.speed = 40;
p.ids["week-play"].onclick();
check(p.week.playing && p.ids["week-play"].textContent === "Pause", "Play starts the week, and the button becomes Pause");
check(await until(() => p.week.live, 20000), "the week plays to the end and the picture shows the calendar now");
check(p.ids["week-caption"].textContent === "", "the live picture has no caption");
check(stat("emails") === "22" && stat("stopped") === "3" && stat("sent to a stopped sender") === "0",
  "the counters end at 22 emails, 3 stopped, 0 sent to a stopped sender");
check(drawn("on-badge").textContent === "22" && drawn("on-green").textContent === stat("handled alone")
  && p.week.layers.trays.all().filter((e) => e.classList.contains("wk-bounced")).length === 3,
  "the inbox tile counts 22, the green lane ends at the handled count, and the Stopped tray holds 3");
check(stat("meetings") === "8" && ["Lee", "Alex", "Morgan", "Taylor"].every((n) => dayAt(fig(n)) === "2026-12-07"),
  "8 meetings, with Lee, Alex, Morgan and Taylor on Monday next week");

// 2. A past day takes no drop; Lee dragged to Wednesday and Alex out of the calendar ask for exactly that.
await drag(fig("Morgan"), centre("2026-12-01"));
check(!posts().some((c) => c.path.startsWith("/api/v1/calendar/")), "a meeting dropped on a past day sends nothing");
const lee = fig("Lee"), alex = fig("Alex");
await drag(lee, centre("2026-12-09"));
check(posts().some((c) => c.path === `/api/v1/calendar/${lee.id}/move` && c.body && c.body.day === "2026-12-09"), "dragging Lee to Wednesday asks to move it to 2026-12-09");
await drag(alex, { x: 200, y: 560 });
check(posts().some((c) => c.path === `/api/v1/calendar/${alex.id}/cancel`), "dragging Alex out of the calendar asks to cancel it");
check(await until(() => /^\d+s$/.test((letter("To Lee: moved") || {}).word || "") && (letter("To Alex: cancelled") || {}).undo),
  "both letters wait in the outbox list with a countdown and Undo");
check(letter("To Lee: moved").g.all().some((e) => e.classList.contains("wk-drain")), "a waiting letter has a bar for the seconds left");
check(fig("Lee") && fig("Lee").time === "changing…", "Lee shows changing… while the letter waits");

// 3. Undo catches Lee's letter; Alex's goes, and Alex leaves the calendar.
letter("To Lee: moved").undo.dispatch("click");
await sleep(200);
check(posts().some((c) => /^\/api\/v1\/outbox\/[\w-]+\/cancel$/.test(c.path)), "Undo cancels that one send");
check(await until(() => (letter("To Lee: moved") || {}).word === "not sent" && dayAt(fig("Lee")) === "2026-12-07"), "Lee's letter is not sent and Lee stays on Monday");
check(await until(() => (letter("To Alex: cancelled") || {}).word === "sent" && !fig("Alex")), "Alex's letter goes and Alex leaves the calendar");

// 4. The bell: a stranger writes, Steward asks you in a card over the picture, you answer BOOK, the meeting appears.
check(!p.ids["week-ring"].hidden, "Ring the bell is shown in the sandbox demo");
p.ids["week-ring"].onclick();
await sleep(300);
check(posts().some((c) => c.path === "/api/v1/demo/visitor"), "Ring the bell has a stranger write to you");
const bell = p.ids["week-bell"];
check(await until(() => !bell.hidden && button(bell, "BOOK")), "Steward asks you, with BOOK, PROPOSE and IGNORE");
check(["PROPOSE", "IGNORE", "NEVER"].every((o) => button(bell, o)) && /Robin Vale rang the bell/.test(bell.textContent) && /Tue Dec 8, 11 AM/.test(bell.textContent),
  "the question says who rang and the time they asked for");
check(button(bell, "Approve this conversation") && button(bell, "Only this once") && button(bell, "Decline") && /Robin Vale <[\w.@-]+>/.test(bell.textContent)
  && /in that thread, only to [\w.@-]+/.test(bell.textContent) && /3 rounds, \d+ days/.test(bell.textContent) && /never\s*write to anyone else/i.test(bell.textContent),
  "the approval slip names the conversation, the one person and the limits, with plain buttons");
check(/Steward wants to send an email\. Allow\?/.test(bell.textContent), "the demo shows the generic approval beside Steward's slip");
check(waits("Robin"), "Robin waits in the Waiting tray");
await button(bell, "BOOK").onclick();
check(posts().some((c) => /^\/api\/v1\/questions\/[\w-]+\/answer$/.test(c.path) && c.body.answer === "BOOK") && /You answered BOOK/.test(bell.textContent),
  "BOOK is sent once and the card says so");
check(await until(() => letter("To Robin: booked")), "the booking waits as a letter to Robin");
check(await until(() => dayAt(fig("Robin")) === "2026-12-08" && bell.hidden), "Robin appears on Tuesday and the bell is quiet again");

// 5. STOP with a letter waiting: the picture dims, the letter is not sent, Taylor stays where it was.
await drag(fig("Taylor"), centre("2026-12-10"));
check(await until(() => (letter("To Taylor: moved") || {}).undo), "Taylor's move waits in the outbox list");
await p.ids.stop.onclick();
check(await until(() => p.week.svg.classList.contains("stopped") && (letter("To Taylor: moved") || {}).word === "not sent", 10000), "STOP dims the picture and the letter is not sent");
check(dayAt(fig("Taylor")) === "2026-12-07" && p.ids["worker-dot"].classList.contains("pop") && p.ids["worker-dot"].classList.contains("error"),
  "Taylor stays on Monday and the status dot turns red with one pop");
await p.ids.resume.onclick();
check(await until(() => !p.week.svg.classList.contains("stopped"), 10000), "Resume lights the picture again");

const allowed = [/^\/api\/v1\/calendar\/[\w-]+\/(move|cancel)$/, /^\/api\/v1\/outbox\/[\w-]+\/cancel$/, /^\/api\/v1\/questions\/[\w-]+\/answer$/,
  /^\/api\/v1\/demo\/visitor$/, /^\/api\/v1\/(stop|resume)$/];
check(posts().every((c) => allowed.some((r) => r.test(c.path))), "the page sends nothing but those requests");
check(p.alerts.length === 0, "no error popped up");
console.log(failed.length ? `${failed.length} failed` : "all passed");
process.exit(failed.length ? 1 : 0);
