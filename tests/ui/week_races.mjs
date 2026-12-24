// The "Your week" screen when things happen at the same time, on the real page code against a live
// sandbox server (tests/test_week_page.py starts it): a scrub or Now during Play, a poll that answers
// during a drag, a drag the browser cancels, Undo across redraws, reduced motion, and a calendar whose
// today is two weeks after the story began.
// Usage: node week_races.mjs APP_JS BASE_URL. Prints one line per check; exits 1 if any failed.
import { at, loadPage } from "./dom.mjs";

const [appJs, base] = process.argv.slice(2);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const failed = [];
function check(ok, what) { console.log((ok ? "ok   " : "FAIL ") + what); if (!ok) failed.push(what); }

// A page whose requests can be held back (`net.gate`, a promise the calendar answer waits for) and whose
// calendar can say another today (`net.today`). `motion` gives it animation frames, as a browser has.
async function open({ motion = false, reduced = false } = {}) {
  const net = { calls: [], gate: null, today: "" };
  const extra = {
    fetch: async (path, o = {}) => {
      net.calls.push({ method: o.method || "GET", path, body: o.body ? JSON.parse(o.body) : undefined });
      const r = await fetch(base + path, o);
      if (path !== "/api/v1/calendar") return r;
      const data = await r.json();
      if (net.gate) await net.gate;
      if (net.today) data.today = net.today;
      return { ok: r.ok, status: r.status, headers: r.headers, json: async () => data };
    },
  };
  if (motion) Object.assign(extra, { requestAnimationFrame: (fn) => setTimeout(() => fn(Date.now()), 5), performance: { now: () => Date.now() } });
  if (reduced) extra.matchMedia = (q) => ({ matches: /reduced-motion/.test(q) });
  const p = await loadPage(appJs, base, extra);
  await sleep(300);
  await p.pollStatus();
  await p.renderWeek();
  return { p, net };
}
const text = (el, cls) => el.all().filter((e) => e.classList.contains(cls)).map((e) => e.textContent);
function tools(p, net) {
  const figures = () => p.week.layers.blocks.kids.map((g) => ({ g, name: text(g, "wk-name")[0], time: text(g, "wk-time")[0], id: g.dataset.id, ...at(g) }));
  const letters = () => p.week.layers.air.kids.map((g) => ({ g, label: text(g, "wk-summary")[0], word: text(g, "wk-mark")[0], undo: g.all().find((e) => e.classList.contains("wk-undo")) }));
  return {
    figures, letters, fig: (name) => figures().find((f) => f.name === name), letter: (label) => letters().find((l) => l.label === label),
    centre: (day) => { const r = p.dayBox(day); return { x: r.x + r.w / 2, y: r.y + r.h / 2 }; },
    posts: () => net.calls.filter((c) => c.method === "POST"),
    until: async (ok, ms = 30000) => { const end = Date.now() + ms; while (Date.now() < end) { await p.pollStatus(); await p.pollWeek(); if (ok()) return true; await sleep(250); } return false; },
  };
}

// 1. With motion, a replay step draws 640 ms after its dot starts. A scrub in that time is not painted over.
{
  const { p, net } = await open({ motion: true });
  const t = tools(p, net), n = p.week.beats.length;
  p.showStep(n - 1, false);
  check(t.figures().length > 0, "the end of the week has meetings on it");
  p.ids["week-play"].onclick();
  check(p.week.playing && p.week.step === n && p.week.draw, "Play shows the last beat, with its draw still to come");
  p.ids["week-scrub"].value = 0;
  p.ids["week-scrub"].oninput();
  check(!p.week.playing && t.figures().length === 0, "a scrub to the start during Play shows the empty week at once");
  await sleep(900);
  check(t.figures().length === 0 && p.week.step === 0 && p.ids["week-clock"].textContent === "", "the late draw of the played beat does not paint over the scrub");

  // 2. Now during Play: the live calendar, and the replay's late draw does not come back over it.
  p.showStep(n - 2, false);
  p.ids["week-play"].onclick();
  check(p.week.playing && p.week.draw, "Play again, with a draw still to come");
  p.ids["week-live"].onclick();
  check(!p.week.playing && p.week.live && !p.week.draw, "Now stops the replay and drops its pending draw");
  await sleep(900);
  check(p.week.live && p.ids["week-clock"].textContent === "now" && p.ids["week-caption"].textContent === "", "the clock says now, with no caption");
  check(t.figures().some((f) => f.g.classList.contains("drag")), "the blocks are the live ones (next week's can be dragged)");

  // Pause in the middle of a step shows that step's end state at once, not later.
  p.showStep(n - 2, false);
  const before = t.figures().length;
  p.ids["week-play"].onclick();
  p.ids["week-play"].onclick();
  check(!p.week.playing && !p.week.draw && t.figures().length === Object.keys(p.fold(n - 1).items).length && p.week.step === n - 1,
    `Pause draws the beat it stopped on (${before} blocks before, ${t.figures().length} now)`);
}

// 3. Reduced motion: a played step is drawn in its end state at once, with nothing left to fire.
{
  const { p, net } = await open({ motion: true, reduced: true });
  const t = tools(p, net), n = p.week.beats.length;
  p.showStep(0, false);
  p.showStep(n, true);
  check(!p.week.draw && t.figures().length === Object.keys(p.fold(n).items).length && t.figures().length > 0,
    "with reduced motion a played step is drawn at once, in its end state");
  check(p.week.layers.fly.kids.length === 0, "and no dot runs along the lane");
}

// 4. A story that began two weeks before today: Now shows this week and the next, a replay the story's weeks.
{
  const { p, net } = await open();
  const t = tools(p, net);
  net.today = "2026-12-16";
  await p.pollWeek();
  const days = () => p.week.cells.map((c) => c.dataset.day), names = () => p.week.cells.map((c) => text(c, "wk-dayname")[0]);
  check(days()[0] === "2026-12-14" && days()[9] === "2026-12-25" && names()[0] === "Mon 14" && names()[9] === "Fri 25",
    "Now shows the fortnight of today: " + days()[0] + " to " + days()[9]);
  check(t.figures().length === 0, "meetings of the weeks before are not drawn into it");
  check(p.dayBox("2026-12-15").past && !p.dayBox("2026-12-16").past && p.dayBox("2026-12-16").today && !p.dayBox("2026-12-17").past,
    "in Now, past is before today, and today is marked");
  check(p.week.cells[1].classList.contains("past") && p.week.cells[2].classList.contains("today") && !p.week.cells[2].classList.contains("past"),
    "the cells are drawn so");
  p.showStep(p.week.beats.length, false);
  check(days()[0] === "2026-11-30" && days()[9] === "2026-12-11" && t.figures().length > 0, "a replay shows the story's own two weeks, with its meetings");
  net.today = "";
  await p.goLive();
  check(days()[0] === "2026-11-30" && p.dayBox("2026-12-04").past && !p.dayBox("2026-12-07").past, "back in Now on the server's own today");
  const gets = () => net.calls.filter((c) => c.path.startsWith("/api/v1/story")).length, read = gets();
  await p.pollWeek(); await p.pollWeek();
  check(gets() === read, "the story is not read again on every poll");
  p.week.storyAt = Date.now() - 31000;
  await p.pollWeek();
  check(gets() === read + 1, "it is read again after 30 seconds");
  p.state.status.totals.runs += 1;
  await p.pollWeek();
  check(gets() === read + 2, "and when a run has ended since");

  // 5. A poll that answers while a block is in the hand does not take the block away.
  const lee = t.fig("Lee");
  let release;
  net.gate = new Promise((r) => { release = r; });
  const poll = p.pollWeek();
  lee.g.dispatch("pointerdown", { clientX: lee.x, clientY: lee.y });
  lee.g.dispatch("pointermove", { clientX: lee.x + 40, clientY: lee.y + 10 });
  net.gate = null;
  release();
  await poll;
  check(p.week.drag && p.week.drag.g === lee.g && p.week.layers.blocks.kids.includes(lee.g) && lee.g.classList.contains("lifted"),
    "a poll that answers during a drag leaves the dragged block in place");
  check(lee.g.getAttribute("transform") === `translate(${lee.x} ${lee.y}) translate(40 10)`, "and where the pointer has it");

  // 6. The browser cancels the drag: the block goes back, nothing is asked for, later moves do nothing.
  lee.g.dispatch("pointercancel", { clientX: lee.x + 40, clientY: lee.y + 10 });
  await sleep(200);
  check(!p.week.drag && !t.posts().length, "pointercancel ends the drag and asks for nothing");
  check(lee.g.getAttribute("transform") === `translate(${lee.x} ${lee.y})` && !lee.g.classList.contains("lifted"), "the block is back where it was");
  lee.g.dispatch("pointermove", { clientX: 900, clientY: 300 });
  lee.g.dispatch("pointerup", { clientX: 900, clientY: 300 });
  await sleep(200);
  check(!t.posts().length && !p.week.cells.some((c) => c.classList.contains("drop")), "a move or a release after that does nothing");
  const morgan = t.fig("Morgan");
  morgan.g.dispatch("pointerdown", { clientX: morgan.x, clientY: morgan.y });
  morgan.g.dispatch("pointermove", { clientX: 200, clientY: 560 });
  check(p.week.svg.classList.contains("drop-out"), "a block dragged outside is marked for cancelling");
  morgan.g.dispatch("lostpointercapture", {});
  await sleep(200);
  check(!p.week.drag && !p.week.svg.classList.contains("drop-out") && !t.posts().length, "losing the pointer capture ends the drag too, and cancels no meeting");

  // 7. A real move, then Undo: the same Undo element stays through the redraws and its click is sent.
  const again = t.fig("Lee"), to = t.centre("2026-12-09");
  again.g.dispatch("pointerdown", { clientX: again.x, clientY: again.y });
  again.g.dispatch("pointermove", { clientX: to.x, clientY: to.y });
  again.g.dispatch("pointerup", { clientX: to.x, clientY: to.y });
  again.g.dispatch("lostpointercapture", {});  // a browser sends this after the release
  await sleep(300);
  check(t.posts().filter((c) => c.path === `/api/v1/calendar/${again.id}/move`).length === 1, "a drag to Wednesday asks once to move Lee");
  check(await t.until(() => (t.letter("To Lee: moved") || {}).undo), "the letter waits with Undo");
  const undo = t.letter("To Lee: moved").undo, row = t.letter("To Lee: moved").g, first = t.letter("To Lee: moved").word;
  await sleep(1100);
  await p.pollWeek(); await p.pollWeek();
  const later = t.letter("To Lee: moved");
  check(later.undo === undo && later.g === row, "after two more redraws Undo is the same element, not a new one");
  check(/^\d+s$/.test(first) && /^\d+s$/.test(later.word) && parseInt(later.word) < parseInt(first), `only the seconds changed (${first} to ${later.word})`);
  undo.dispatch("click");
  await sleep(300);
  check(t.posts().some((c) => /^\/api\/v1\/outbox\/[\w-]+\/cancel$/.test(c.path)), "the click on Undo is sent");
  check(await t.until(() => (t.letter("To Lee: moved") || {}).word === "not sent" && !(t.letter("To Lee: moved") || {}).undo), "the letter is not sent, and Undo is gone");
  check(p.alerts.length === 0, "no error popped up");
}

console.log(failed.length ? `${failed.length} failed` : "all passed");
process.exit(failed.length ? 1 : 0);
