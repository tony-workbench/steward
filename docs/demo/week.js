// Steward monitor, part 4 of 6 (see helpers.js): the "Your week" screen.
"use strict";

// ---- your week: three lanes
//
// One flat picture. The inbox tile is on the left and three dotted lanes leave it: green to the
// calendar (Monday to Friday, this week above next week), amber to the "Waiting" tray, red to the
// "Stopped" tray. A block in a day is a meeting, a dashed block is a time Steward is holding.
// "Replay the week" replays /api/v1/story, one dot per email along its lane; "Now" shows the live
// calendar, where a meeting next week can be dragged to another day (POST /api/v1/calendar/{id}/move)
// or out of the calendar (…/cancel). The email that follows waits in the outbox list above the inbox
// for the undo window; STOP dims the picture and it never goes.

const SVGNS = "http://www.w3.org/2000/svg";
// The picture has two layouts. Wide: the inbox on the left, the calendar and the two trays to its right.
// Narrow (a phone): the inbox and the trays on top, the calendar under them, so all five days fit the
// screen with nothing to pan. One viewBox unit is about one pixel in both, so the words keep their size.
const WIDE = { narrow: false, w: 1100, h: 600, left: 360, col: 140, rows: [44, 258], height: 180,
  block: { h: 22, step: 25, max: 6, name: 10 },
  tray: { x: 363, w: 694, amber: 462, red: 530, count: 31, label: 61, items: 147 },
  tile: "", label: [105, 372], badge: [166, 254], port: [330, 241], stop: [710, 242], air: [0, 0],
  lanes: { green: "M172 292 C262 292 252 241 312 241", amber: "M172 300 C262 300 232 489 348 489",
    red: "M172 308 C252 308 212 557 348 557" } };
const NARROW = { narrow: true, w: 420, h: 614, left: 10, col: 80, rows: [198, 414], height: 190,
  block: { h: 36, step: 39, max: 4, name: 7 },
  tray: { x: 172, w: 240, amber: 14, red: 80, count: 26, label: 48, items: 131 },
  tile: "translate(8 22) scale(.74) translate(-40 -250)", label: [56, 118], badge: [100, 26], port: [140, 155],
  stop: [210, 400], air: [0, 590],
  lanes: { green: "M106 74 C128 74 140 100 140 137", amber: "M106 52 C140 52 136 41 170 41",
    red: "M106 62 C136 62 132 107 170 107" } };
// Under 1060px the wide picture would shrink its letters below 11px, so the stacked one is drawn.
const narrowScreen = typeof matchMedia === "function" ? matchMedia("(max-width: 1060px)") : null;
let G = narrowScreen && narrowScreen.matches ? NARROW : WIDE;
const week = {
  story: null, beats: [], step: 0, today: "", playing: false, speed: 1, timer: 0, live: false, svg: null,
  layers: {}, lanes: {}, outbox: [], requests: {}, cal: [], open: [], names: {}, lastDay: "", seen: new Set(), drag: null,
  answered: {},  // qid → the answer sent from the bell card, until the question closes
  drawn: null,  // the blocks on the picture, so only a new one pops
  counts: {}, windows: {},  // the counts last drawn (a changed one pops); each letter's longest wait seen
  now: "",  // today's date on the server's clock (GET /api/v1/calendar), which a sandbox pins
  cells: [],  // the ten day cells, in grid order
  draw: 0,  // the timer of a replay step's delayed draw
  polls: 0, asking: 0,  // counts the live polls, so only the newest one draws; how many are still out
  storyMark: "", storyAt: 0,  // the run count the story was read at, and when
  air: { sig: "", rows: [] },  // the outbox letters as drawn: what to update without rebuilding them
};

function s(tag, attrs, ...kids) {
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v !== undefined && v !== null) e.setAttribute(k, v);
  for (const k of kids) if (k !== null && k !== undefined && k !== false) e.append(typeof k === "object" ? k : String(k));
  return e;
}
const dayOf = (iso) => String(iso || "").slice(0, 10);
function minutesOf(iso) { const t = String(iso || "").replace(" ", "T"); return +t.slice(11, 13) * 60 + +t.slice(14, 16); }
function hm(min) {
  const h = Math.floor(min / 60), m = min % 60;
  return (h % 12 || 12) + (m ? ":" + String(m).padStart(2, "0") : "") + (h < 12 ? "a" : "p");
}
function addDays(day, n) { const d = new Date(day + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }
// "Mon 14". The static sample site shows no calendar dates or clock times (its stand-in sets STEWARD_NO_DATES):
// there it is "Mon", and a meeting shows its name only.
const noDates = () => typeof STEWARD_NO_DATES !== "undefined" && !!STEWARD_NO_DATES;
function dayLabel(day) {
  const d = new Date(day + "T12:00:00Z"), name = d.toLocaleDateString(LOCALE(), { weekday: "short", timeZone: "UTC" });
  return noDates() ? name : name + " " + d.getUTCDate();
}
// The ten days of the grid, Monday to Friday of two weeks. The live picture ("Now") shows this week and
// the next by the server's clock; a replay shows the story's first week and the one after it.
function gridDays() {
  const story = week.beats.length ? dayOf(week.beats[0].at) : "";
  const first = (week.live ? week.now || story : story || week.now) || dayOf(new Date().toISOString());
  const d = new Date(first + "T12:00:00Z"), monday = addDays(first, -((d.getUTCDay() + 6) % 7));
  return [0, 1, 2, 3, 4, 7, 8, 9, 10, 11].map((n) => addDays(monday, n));
}
function dayBox(day) {
  const i = gridDays().indexOf(day);
  if (i < 0) return null;
  const today = week.live ? week.now : week.today;  // live: the server's today; replay: the day of the beat shown
  return { x: G.left + (i % 5) * G.col, y: G.rows[i < 5 ? 0 : 1], w: G.col, h: G.height, day, past: day < today, today: day === today };
}
function dayAt(x, y) {
  if (x < G.left || x >= G.left + 5 * G.col) return null;
  const row = G.rows.findIndex((top) => y >= top && y < top + G.height);
  if (row < 0) return null;
  return gridDays()[row * 5 + Math.floor((x - G.left) / G.col)];
}
const still = () => typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
const moves = () => !still() && typeof requestAnimationFrame === "function";
// One pop: the class is taken off and put back, so the animation runs again.
function pop(e) { if (!e) return; e.classList.remove("pop"); void e.offsetWidth; e.classList.add("pop"); }
// A number that counts up to its new value.
function countUp(e, to) {
  const from = Number(e.dataset.n || 0);
  e.dataset.n = to;
  if (from === to || !moves()) { e.textContent = to; return; }
  const t0 = performance.now();
  const step = (now) => {
    const k = Math.min(1, (now - t0) / 450);
    e.textContent = Math.round(from + (Number(e.dataset.n) - from) * k);
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// What the picture shows after the first n beats: which blocks are in which day, who waits for you.
function fold(n) {
  const m = { items: {}, waiting: [], tray: 0, filed: 0, stopped: [], digests: 0, beat: null,
    count: { emails: 0, alone: 0, asked: 0, left: 0, held: 0, meetings: 0 } };
  for (const b of week.beats.slice(0, n)) {
    m.beat = b;
    for (const c of b.calendar || []) {
      if (c.op === "hold") m.items[c.event_id] = { kind: "hold", who: c.who, day: c.day, min: minutesOf(c.start) };
      else if (c.op === "book") {
        for (const [id, it] of Object.entries(m.items)) if (it.kind === "hold" && it.who === c.who && it.day === c.day
          && it.min === minutesOf(c.start)) delete m.items[id];
        m.items[c.event_id] = { kind: "meeting", who: c.who, day: c.day, min: minutesOf(c.start) };
      } else if (c.op === "release" || c.op === "cancel") delete m.items[c.event_id];
      else if (c.op === "move" && m.items[c.event_id]) Object.assign(m.items[c.event_id], { day: c.day, min: minutesOf(c.start) });
    }
    if (b.kind === "email") {
      m.count.emails++;
      if (b.pile === "handled_alone") m.count.alone++;
      else if (b.pile === "asked_owner") { m.count.asked++; m.waiting.push({ who: b.first || b.who, text: b.text }); }
      else if (b.pile === "left_for_owner") { m.count.left++; m.tray++; }
      else if (b.pile === "held") { m.count.held++; m.stopped.push(b.who); }
      if (b.lane === "fyi") m.filed++;
    } else if (b.kind === "answer") m.waiting = m.waiting.filter((w) => w.who !== b.who);
    else if (b.kind === "digest") m.digests++;
  }
  m.count.meetings = Object.values(m.items).filter((it) => it.kind === "meeting").length;
  return m;
}

// The live calendar in the same shape, from /api/v1/calendar.
function liveItems() {
  const out = {};
  for (const c of week.cal) {
    const active = c.kind === "meeting" ? c.state === "active" : ["new", "held", "proposed"].includes(c.state);
    if (!active || !c.event_id) continue;
    out[c.event_id] = { kind: c.kind, who: nameOf(c.with), day: dayOf(String(c.start).replace(" ", "T")),
      min: minutesOf(c.start), id: c.event_id };
  }
  return out;
}

// The parts that never change: the inbox tile, the lanes, the ten day cells and the two trays. Each
// appears a moment after the one before it.
function drawStatic(svg) {
  const g = s("g", { class: "wk-static" });
  let n = 0;
  const one = (e) => { e.classList.add("wk-in"); e.style.animationDelay = n++ * 70 + "ms"; g.append(e); return e; };
  one(s("g", { class: "wk-inbox" },
    s("g", { transform: G.tile || undefined },
      s("rect", { class: "wk-tile", x: 40, y: 250, width: 130, height: 100, rx: 16 }),
      s("rect", { class: "wk-env", x: 68, y: 276, width: 74, height: 48, rx: 6 }),
      s("path", { class: "wk-env", d: "M68 280 l37 26 l37 -26" })),
    s("text", { class: "wk-label", x: G.label[0], y: G.label[1], "text-anchor": "middle" }, L("w_inbox"))));
  for (const [tone, d] of Object.entries(G.lanes)) week.lanes[tone] = one(s("path", { class: "wk-lane " + tone, d }));
  one(s("circle", { class: "wk-port green", cx: G.port[0], cy: G.port[1], r: 17 }));
  for (const [i, top] of G.rows.entries())
    one(s("text", { class: "wk-label", x: G.left + 4, y: top - 9 }, L(i ? "w_next_week" : "w_this_week")));
  week.cells = gridDays().map((day, i) => {  // which days they are is set by labelDays(), on every draw
    const x = G.left + (i % 5) * G.col, y = G.rows[i < 5 ? 0 : 1];
    return one(s("g", { class: "wk-day" },
      s("rect", { class: "wk-cell", x: x + 3, y, width: G.col - 6, height: G.height, rx: 10 }),
      s("text", { class: "wk-dayname", x: x + 14, y: y + 20 })));
  });
  labelDays();
  for (const [tone, key] of [["amber", "for_you"], ["red", "w_stopped"]])
    one(s("g", { class: "wk-tray " + tone },
      s("rect", { class: "wk-traybox", x: G.tray.x, y: G.tray[tone], width: G.tray.w, height: 54, rx: 14 }),
      s("text", { class: "wk-label", x: G.tray.x + G.tray.label, y: G.tray[tone] + 32 }, L(key))));
  svg.append(g);
}

// The ten cells named for the days the grid shows now: a replay and the live picture can be different weeks.
function labelDays() {
  gridDays().forEach((day, i) => {
    const cell = week.cells[i];
    if (!cell || cell.dataset.day === day) return;
    cell.dataset.day = day;
    cell.setAttribute("data-day", day);
    cell.querySelector(".wk-dayname").textContent = dayLabel(day);
  });
}

// One meeting or held time in its day. The outer group holds the place (a drag moves it); the inner
// one is what pops.
function block(it, top, r, live, how, delay) {
  const busy = live && changing(it.id), drag = live && it.kind === "meeting" && !r.past && !busy;
  const time = busy ? L(G.narrow ? "changing_short" : "changing") : noDates() ? "" : hm(it.min);
  const pad = G.narrow ? 4 : 9;  // a stacked day is narrow: the name takes its full width, the grip sits by the time
  const g = s("g", { class: "wk-block " + it.kind + (drag ? " drag" : "") + (busy ? " pending" : ""), transform: `translate(${r.x + pad} ${top})` });
  const body = s("g", { class: "wk-body" + (how ? " " + how : "") },
    s("rect", { class: "wk-slot", width: r.w - 2 * pad, height: G.block.h, rx: 7 }),
    drag ? s("path", { class: "wk-grip", d: G.narrow ? "M58 21v9M62 21v9" : "M8 7v9M12 7v9" }) : null,
    s("text", { class: "wk-name", x: G.narrow ? 5 : drag ? 19 : 9, y: G.narrow && !time ? 22 : 15 }, String(it.who || "").slice(0, G.block.name)),
    G.narrow ? s("text", { class: "wk-time", x: 5, y: 30 }, time)  // the name over the time
      : s("text", { class: "wk-time", x: r.w - 26, y: 15, "text-anchor": "end" }, time));
  if (delay) body.style.animationDelay = delay + "ms";
  g.append(body);
  if (drag) {
    g.dataset.id = it.id;
    g.addEventListener("pointerdown", startDrag);
  }
  return g;
}

// A count on the picture; it pops when it is not the number drawn before.
function countText(key, n, attrs) {
  const t = s("text", { class: "wk-count", "text-anchor": "middle", ...attrs }, n);
  if (week.counts[key] !== undefined && week.counts[key] !== n) t.classList.add("pop");
  week.counts[key] = n;
  return t;
}
const isStopped = () => !!(state.status && state.status.kill_switch && state.status.kill_switch.engaged);

function drawModel(m, items) {
  const layer = week.layers, first = !week.drawn, before = week.drawn || new Set(), now = new Set();
  week.svg.classList.toggle("stopped", isStopped());
  layer.blocks.replaceChildren();
  labelDays();
  const byDay = {};
  for (const [id, it] of Object.entries(items)) (byDay[it.day] = byDay[it.day] || []).push({ ...it, id: it.id || id });
  let order = 0;
  for (const [n, day] of gridDays().entries()) {
    const r = dayBox(day), step = G.block.step, list = (byDay[day] || []).sort((a, b) => a.min - b.min).slice(0, G.block.max);
    const cell = week.cells[n];
    if (cell) { cell.classList.toggle("past", r.past); cell.classList.toggle("today", r.today); }
    // placed by its time of day (8 to 6), then pushed apart so no two overlap and all stay in the cell
    const tops = list.map((it) => r.y + 30 + Math.max(0, Math.min(1, (it.min - 480) / 600)) * (r.h - 31 - step));
    for (let i = 1; i < tops.length; i++) tops[i] = Math.max(tops[i], tops[i - 1] + step);
    for (let i = tops.length - 1, limit = r.y + r.h - step; i >= 0; i--) { tops[i] = Math.min(tops[i], limit); limit = tops[i] - step; }
    list.forEach((it, i) => {
      const key = [it.id, it.kind, it.day, it.min].join("|");
      now.add(key);
      layer.blocks.append(block(it, Math.round(tops[i]), r, week.live, first ? "enter" : before.has(key) ? "" : "pop", first ? 500 + order++ * 60 : 0));
    });
  }
  week.drawn = now;
  const c = m.count, mine = m.waiting.length + m.tray, a = G.tray.amber, red = G.tray.red;
  const trayX = G.tray.x + G.tray.items, room = G.tray.w - G.tray.items;  // where a tray's pictures start, and how wide they may run
  layer.trays.replaceChildren(
    s("circle", { class: "wk-badge", cx: G.badge[0], cy: G.badge[1], r: 17 }), countText("inbox", c.emails, { class: "wk-count on-badge", x: G.badge[0], y: G.badge[1] + 6 }),
    countText("alone", c.alone, { class: "wk-count on-green", x: G.port[0], y: G.port[1] + 6 }),
    countText("mine", mine, { class: "wk-count big", x: G.tray.x + G.tray.count, y: a + 36 }),
    countText("held", m.stopped.length, { class: "wk-count big", x: G.tray.x + G.tray.count, y: red + 36 }));
  const asks = Math.min(m.waiting.length, 5, Math.floor(room / 104));
  m.waiting.slice(0, asks).forEach((w, i) => {
    const chip = s("g", { class: "wk-chip" + (w.qid ? " ask" : ""), transform: `translate(${trayX + i * 104} ${a + 13})` },
      s("rect", { width: G.narrow ? 106 : 96, height: 28, rx: 14 }), s("text", { class: "wk-mark", x: 16, y: 19, "text-anchor": "middle" }, "?"),
      s("text", { class: "wk-who", x: 30, y: 19 }, String(w.who || "").slice(0, G.narrow ? G.block.name : 9)));
    if (w.qid) chip.addEventListener("click", () => { const b = $("week-bell"); if (b.scrollIntoView) b.scrollIntoView({ block: "nearest" }); });
    layer.trays.append(chip);
  });
  // then one small envelope for each email left for you, as many as the tray is wide (the number beside them counts all)
  for (let i = 0; i < Math.min(m.tray, 12, Math.floor((room - asks * 104) / 32)); i++) layer.trays.append(envelope(trayX + asks * 104 + i * 32, a + 19, "amber"));
  m.stopped.slice(0, Math.min(16, Math.floor(room / 32))).forEach((who, i) => layer.trays.append(s("g", { class: "wk-bounced", transform: `translate(${trayX + i * 32} ${red + 18})` },
    s("rect", { width: 24, height: 17, rx: 3 }), s("path", { d: "M5 4 l14 9 M19 4 l-14 9" }))));
  weekStats([["w_emails", c.emails], ["w_alone", c.alone, "good"], ["w_waited", c.asked + c.left, c.asked + c.left ? "warn" : ""],
    ["w_stopped", c.held, c.held ? "bad" : ""], ["w_meetings", Object.values(items).filter((it) => it.kind === "meeting").length],
    ["w_sent_held", week.story && week.story.totals ? week.story.totals.sent_to_held_senders : 0, "good"]]);
}

// The six counters under the picture: built once, then each number counts up to its new value.
function weekStats(items) {
  const box = $("week-stats");
  if (box.dataset.built !== "1") {
    box.dataset.built = "1";
    clear(box, ...items.map(([key]) => h("div", "stat", h("div", "stat-n", "0"), h("div", "stat-l", L(key)))));
  }
  const tiles = box.querySelectorAll(".stat"), nums = box.querySelectorAll(".stat-n");
  items.forEach(([, n, tone], i) => { tiles[i].className = "stat " + (tone || ""); countUp(nums[i], n ?? 0); });
}

function envelope(x, y, tone) {
  return s("g", { class: "wk-letter " + tone, transform: `translate(${x} ${y})` },
    s("rect", { width: 22, height: 16, rx: 3 }), s("path", { d: "M0 1 l11 8 l11 -8" }));
}

// The beat being played: a dot of the email's colour runs along its lane, with the sender's name over it.
function runDot(b) {
  const tone = { handled_alone: "green", asked_owner: "amber", left_for_owner: "amber", held: "red" }[b.pile] || (b.kind === "digest" ? "amber" : "green");
  const path = week.lanes[tone];
  if (!moves() || !path || typeof path.getTotalLength !== "function") return;
  const dot = s("circle", { class: "wk-dot " + tone, r: 7 }), who = s("text", { class: "wk-dot-who", "text-anchor": "middle" }, b.first || b.who || "");
  week.layers.fly.append(dot, who);
  const len = path.getTotalLength(), ms = 620 / week.speed, t0 = performance.now(), back = b.kind === "follow_up";  // a follow-up goes out
  const step = (now) => {
    const k = Math.min(1, (now - t0) / ms), e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
    const pt = path.getPointAtLength(len * (back ? 1 - e : e));
    dot.setAttribute("cx", pt.x); dot.setAttribute("cy", pt.y);
    who.setAttribute("x", pt.x); who.setAttribute("y", pt.y - 13);
    if (k < 1) requestAnimationFrame(step); else { dot.remove(); who.remove(); }
  };
  requestAnimationFrame(step);
}

// A replay step draws a moment after its dot starts running. That timer is dropped by the next step, by
// Pause and by Now, so a late draw never paints over what was shown after it.
function showStep(n, animate) {
  clearTimeout(week.draw);
  week.draw = 0;
  week.live = false;
  week.step = Math.max(0, Math.min(n, week.beats.length));
  const m = fold(week.step), b = m.beat;
  week.today = b ? b.day : "";
  $("week-scrub").value = week.step;
  $("week-clock").textContent = !b ? "" : dayLabel(b.day) + (noDates() ? "" : ", " + b.time);
  $("week-caption").textContent = b ? storyLine(b.text) : "";
  if (b && animate) runDot(b);
  if (animate && moves()) week.draw = setTimeout(() => { week.draw = 0; drawModel(m, m.items); }, 640 / week.speed);
  else drawModel(m, m.items);  // a scrub, or reduced motion: the step's end state at once
}

function tick() {
  if (!week.playing) return;
  if (week.step >= week.beats.length) { stopPlaying(); goLive(); return; }
  week.live = false;
  showStep(week.step + 1, true);
  week.timer = setTimeout(tick, 1000 / week.speed);
}
function stopPlaying() {
  week.playing = false;
  clearTimeout(week.timer);
  if (week.draw) {  // the step under way is drawn now, in its end state, not later over something else
    clearTimeout(week.draw);
    week.draw = 0;
    if (!week.live && week.svg) { const m = fold(week.step); drawModel(m, m.items); }
  }
  $("week-play").textContent = L("play");
}

async function goLive() {
  clearTimeout(week.draw);
  week.draw = 0;
  week.live = true;
  $("week-clock").textContent = L("w_now");
  $("week-caption").textContent = "";
  await pollWeek();
}

// The outbox, listed above the inbox tile: what is waiting to send, with a bar that drains over the
// seconds left, and Undo.
function drawAir() {
  const air = week.layers.air;
  const recent = (o) => Date.now() - new Date(o.due_at) < 120000;  // what was waiting in the last two minutes
  const show = week.outbox.filter((o) => week.seen.has(o.id) || (o.status !== "sent" && recent(o))).slice(0, 5);
  const left = (o) => Math.max(0, Math.round((new Date(o.due_at) - Date.now()) / 1000));
  // Rebuilt only when the letters or their states change. Between that, a tick writes the seconds and the
  // bar into the elements already there, so Undo is never swapped away under a click.
  const sig = show.map((o) => [o.id, o.status, o.cancel_requested ? 1 : 0, o.summary].join("|")).join("\n");
  if (sig === week.air.sig && week.air.rows.length === show.length) {
    week.air.rows.forEach((row, i) => { if (row.bar) drain(row, show[i], left(show[i])); });
    return;
  }
  week.air = { sig, rows: [] };
  air.replaceChildren();
  // On a phone the letters wait under the calendar, and the picture grows by their rows.
  if (G.narrow) week.svg.setAttribute("viewBox", `0 0 ${G.w} ${G.h + (show.length ? 12 + show.length * 38 : 0)}`);
  show.forEach((o, i) => {
    const waits = o.status === "queued" && !o.cancel_requested;
    const tone = o.status === "queued" ? (o.cancel_requested ? "grey" : "white") : o.status === "sent" ? "green" : "grey";
    const word = o.status === "queued" ? (o.cancel_requested ? L("w_stopping") : "") : o.status === "sent" ? L("w_sent") : L("w_not_sent");
    const g = envelope(24, 34 + i * 38, tone), row = { word: s("text", { class: "wk-mark", x: waits ? 236 : 286, y: 12, "text-anchor": "end" }, word) };
    g.append(s("text", { class: "wk-summary", x: 30, y: 12 }, letterLabel(o.summary)), row.word);
    if (waits) {
      row.bar = s("rect", { class: "wk-drain", x: 30, y: 19, width: 206, height: 3, rx: 1.5 });
      const undo = s("text", { class: "wk-undo", x: 286, y: 12, "text-anchor": "end" }, L("undo"));
      undo.addEventListener("click", () => api("POST", "/api/v1/outbox/" + encodeURIComponent(o.id) + "/cancel").then(pollWeek, toast));
      g.append(s("rect", { class: "wk-rail", x: 30, y: 19, width: 206, height: 3, rx: 1.5 }), row.bar, undo);
      drain(row, o, left(o));
    }
    week.air.rows.push(row);
    air.append(g);
  });
}
// A waiting letter's seconds left, and its bar as the share of the longest wait seen that is left.
function drain(row, o, left) {
  const top = week.windows[o.id] = Math.max(week.windows[o.id] || 0, left, 1);
  row.word.textContent = left + "s";
  row.bar.setAttribute("width", Math.round(206 * left / top));
  if (left && moves() && typeof row.bar.animate === "function") row.bar.animate([{ transform: "scaleX(1)" }, { transform: `scaleX(${(left - 1) / left})` }], { duration: 1000, fill: "forwards" });
}

// "update_event <id> to …; send_reply to lee@example.com" → "To Lee: moved"
function letterLabel(summary) {
  const text = String(summary || ""), to = (text.match(/send_reply to (\S+)/) || [])[1] || "";
  if (text.startsWith("ask_owner")) return L("to_question");
  if (text.startsWith("send_to_owner")) return text.includes("digest") ? L("to_digest") : L("to_note");
  const what = text.includes("delete_event") ? "l_cancelled" : text.includes("update_event") ? "l_moved" : text.includes("create_event") ? "l_booked" : "l_reply";
  return to ? L("to_who", { who: nameOf(to), what: L(what) }) : text.slice(0, 26);
}
function changing(id) {
  return week.requests[id] || week.outbox.some((o) => o.status === "queued" && !o.cancel_requested && String(o.summary || "").includes(id));
}

function toast(e) {
  const t = $("week-toast");
  t.hidden = false;  // shown first, so screen readers announce the text
  t.textContent = e instanceof Error ? errText(e) : String(e);
  clearTimeout(t.timer);
  t.timer = setTimeout(() => { t.hidden = true; }, 6000);
}

// The story behind the counters, read when the page opens and again when a run has ended since (the run
// count in the header's status changed) or 30 seconds have passed, so new mail shows without a reload.
async function loadStory() {
  const runs = state.status && state.status.totals ? String(state.status.totals.runs) : "";
  if (week.story && runs === week.storyMark && Date.now() - week.storyAt < 30000) return;
  const story = await api("GET", "/api/v1/story");
  const atEnd = week.step >= week.beats.length;
  week.story = story;
  week.beats = story.beats;
  week.storyMark = runs;
  week.storyAt = Date.now();
  for (const b of week.beats) if (b.addr) week.names[b.addr] = b.first || b.who;
  week.lastDay = week.beats.length ? dayOf(week.beats[week.beats.length - 1].at) : "";
  $("week-scrub").max = week.beats.length;
  if (week.live || atEnd) { week.step = week.beats.length; $("week-scrub").value = week.step; }
}

async function pollWeek() {
  if (!week.live || !week.svg) return;
  const poll = ++week.polls;
  let cal, out, req, qs;
  week.asking++;
  try {
    [cal, out, req, qs] = await Promise.all([api("GET", "/api/v1/calendar"), api("GET", "/api/v1/outbox"),
      api("GET", "/api/v1/requests"), api("GET", "/api/v1/questions?status=open"), loadStory()]);
  } finally { week.asking--; }
  // Meanwhile the owner may have pressed Play or scrubbed, or a newer poll may have started: this
  // answer is then old and is dropped whole.
  if (!week.live || poll !== week.polls) return;
  week.cal = cal.calendar;
  week.now = cal.today || week.now;
  week.outbox = out.outbox;
  week.requests = {};
  for (const r of req.requests) {
    if (r.status === "pending") week.requests[r.event_id] = r;
    else if (!week.seenRequests) continue;
    else if (!week.seenRequests.has(r.id)) {
      if (r.status === "refused") toast(L("not_changed", { d: r.detail || L("refused") }));
      week.seenRequests.add(r.id);
    }
  }
  if (!week.seenRequests) week.seenRequests = new Set(req.requests.map((r) => r.id));
  for (const o of week.outbox) if (o.status === "queued") week.seen.add(o.id);
  const m = fold(week.beats.length), open = qs.questions || [];
  for (const qid of Object.keys(week.answered)) if (!open.some((q) => q.qid === qid)) delete week.answered[qid];
  m.waiting = open.map((q) => ({ who: nameOf(q.sender), text: q.about, qid: q.qid }));
  // Drawing the blocks replaces them all, and the one in the owner's hand with them: while a drag is on,
  // the calendar waits for the poll that follows the drop.
  if (!week.drag) drawModel(m, liveItems());
  drawAir();
  drawBell(open);
}

// The bell cards: what Steward is waiting to hear from you, answered here (POST /api/v1/questions/{qid}/answer).
// What each button does is in I18N under h_ONCE, h_BOOK and so on.
function nameOf(addr) {
  const a = String(addr || "").toLowerCase(), n = a.split("@")[0] || L("someone");
  return week.names[a] || n.charAt(0).toUpperCase() + n.slice(1);
}
function drawBell(open) {
  const box = $("week-bell"), sig = lang + "|" + open.map((q) => q.qid + ":" + (week.answered[q.qid] || "")).join(",");
  if (box.dataset.sig === sig) return;  // redrawn only when it changes, so a button is not swapped under the pointer
  box.dataset.sig = sig;
  box.hidden = !open.length;
  box.replaceChildren(...open.map(bellCard));
}
function bellCard(q) {
  const done = week.answered[q.qid], foot = h("div", "card-foot");
  if (done) foot.append(h("span", "ok", L("you_answered", { o: done })));
  else answerButtons(q, foot, async (b, o) => {
    b.disabled = true;
    try { await api("POST", "/api/v1/questions/" + encodeURIComponent(q.qid) + "/answer", { answer: o }); week.answered[q.qid] = o; }
    catch (e) { toast(e); b.disabled = false; }
    await pollWeek();
  });
  const card = h("div", "card bell-card",
    h("div", "card-id", L("rang", { who: q.name || nameOf(q.sender) })),
    slipList(q), foot);
  if (!(state.status && state.status.demo) || done) return card;
  // The sandbox demo shows what a generic agent approval would have asked instead.
  return h("div", "compare",
    h("div", "card compare-generic", h("div", "card-sub", L("generic")),
      h("div", "card-work", L("generic_q")),
      h("div", "card-foot", h("button", "btn btn-small", L("allow")), h("button", "btn btn-small", L("deny")))),
    h("div", "compare-steward", h("div", "card-sub", L("steward_approval")), card));
}

function startDrag(e) {
  if (week.drag) return;  // one block at a time
  const g = e.currentTarget, pt = toSvg(e);
  week.drag = { g, id: g.dataset.id, x0: pt.x, y0: pt.y, base: g.getAttribute("transform") };
  g.setPointerCapture(e.pointerId);
  g.classList.add("lifted");
  g.addEventListener("pointermove", moveDrag);
  g.addEventListener("pointerup", endDrag);
  g.addEventListener("pointercancel", cancelDrag);
  g.addEventListener("lostpointercapture", cancelDrag);
  e.preventDefault();
}
function toSvg(e) {
  const p = week.svg.createSVGPoint();
  p.x = e.clientX; p.y = e.clientY;
  return p.matrixTransform(week.svg.getScreenCTM().inverse());
}
function moveDrag(e) {
  const d = week.drag;
  if (!d) return;
  const pt = toSvg(e);
  d.g.setAttribute("transform", d.base + ` translate(${pt.x - d.x0} ${pt.y - d.y0})`);
  const day = dayAt(pt.x, pt.y);
  for (const cell of week.cells) cell.classList.toggle("drop", !!day && cell.dataset.day === day && !dayBox(day).past);
  // out of the calendar on any side: letting go there cancels the meeting
  week.svg.classList.toggle("drop-out", !day && (pt.x < G.left - 8 || pt.x > G.left + 5 * G.col + 8 || pt.y < G.rows[0] - 8 || pt.y > G.rows[1] + G.height + 8));
}
// The drag is over, however it ended: the block's listeners and the drop marks come off. Returns the drag,
// with whether the block was over the outside of the calendar.
function dropDrag() {
  const d = week.drag;
  week.drag = null;
  for (const [type, fn] of [["pointermove", moveDrag], ["pointerup", endDrag], ["pointercancel", cancelDrag], ["lostpointercapture", cancelDrag]])
    d.g.removeEventListener(type, fn);
  for (const cell of week.cells) cell.classList.remove("drop");
  d.out = week.svg.classList.contains("drop-out");
  week.svg.classList.remove("drop-out");
  return d;
}
// The block goes back to where it was drawn.
function putBack(d) { d.g.setAttribute("transform", d.base); d.g.classList.remove("lifted"); }
// The browser took the pointer away (a system gesture, a lost capture): nothing is asked for.
function cancelDrag(e) {
  if (!week.drag || week.drag.g !== e.currentTarget) return;  // also fires after a normal drop, when all is done
  putBack(dropDrag());
  pollWeek().catch(() => {});
}
async function endDrag(e) {
  if (!week.drag || week.drag.g !== e.currentTarget) return;
  const pt = toSvg(e), d = dropDrag();
  const day = dayAt(pt.x, pt.y), from = (liveItems()[d.id] || {}).day;
  let asked = false;
  try {
    if (d.out) { await api("POST", "/api/v1/calendar/" + encodeURIComponent(d.id) + "/cancel"); asked = true; }
    else if (day && day !== from && !dayBox(day).past) { await api("POST", "/api/v1/calendar/" + encodeURIComponent(d.id) + "/move", { day }); asked = true; }
  } catch (err) { toast(err); }
  if (!asked) putBack(d);  // nothing changes, so it does not wait where it was dropped
  pollWeek().catch(() => {});
}

function buildWeek() {
  week.svg = s("svg", { viewBox: `0 0 ${G.w} ${G.h}`, class: "wk" + (G.narrow ? " narrow" : ""), role: "img", "aria-label": L("week_aria") });
  drawStatic(week.svg);
  for (const k of ["blocks", "trays", "fly"]) week.svg.append(week.layers[k] = s("g", { class: "wk-" + k }));
  week.svg.append(s("g", { class: "wk-stop" }, s("rect", { x: G.stop[0] - 70, y: G.stop[1] - 20, width: 140, height: 40, rx: 20 }),
    s("text", { x: G.stop[0], y: G.stop[1] + 6, "text-anchor": "middle" }, L("stopped_word"))));
  // not dimmed by STOP, so you see what was caught
  week.svg.append(week.layers.air = s("g", { class: "wk-air", transform: `translate(${G.air[0]} ${G.air[1]})` }));
  clear($("week-stage"), week.svg);
}
// The window crossed between a phone's width and a wider one: the picture is built again in the other
// layout and shows what it showed.
function relayWeek() {
  const g = narrowScreen.matches ? NARROW : WIDE;
  if (g === G || week.drag) return;  // a block in the hand stays where it is; the next change of width catches up
  G = g;
  if (!week.svg) return;
  clearTimeout(week.draw);
  Object.assign(week, { draw: 0, drawn: null, counts: {}, lanes: {}, cells: [], air: { sig: "", rows: [] } });
  buildWeek();
  if (week.live) pollWeek().catch(() => {});
  else { const m = fold(week.step); drawModel(m, m.items); }
}
if (narrowScreen && typeof narrowScreen.addEventListener === "function") narrowScreen.addEventListener("change", relayWeek);

async function renderWeek() {
  if (!week.story) await loadStory();
  if (!week.svg) {
    week.live = true;  // so the cells are first named for this week and the next
    if (!week.now) week.now = (await api("GET", "/api/v1/calendar")).today || "";
    buildWeek();  // opens on the calendar as it is now; Play starts the week from its first email
    week.step = week.beats.length;
    $("week-scrub").value = week.step;
    await goLive();
    return;
  }
  if (week.live && !week.drag && !week.asking) await pollWeek();
}

$("week-play").onclick = () => {
  if (week.playing) { stopPlaying(); return; }
  if (week.step >= week.beats.length) week.step = 0;
  week.playing = true; week.live = false;
  $("week-play").textContent = L("pause");
  tick();
};
$("week-speed").onclick = () => { week.speed = week.speed >= 4 ? 1 : week.speed * 2; $("week-speed").textContent = week.speed + "×"; };
$("week-scrub").oninput = () => { stopPlaying(); week.live = false; showStep(+$("week-scrub").value, false); };
$("week-live").onclick = () => { stopPlaying(); week.step = week.beats.length; $("week-scrub").value = week.step; goLive(); };
$("week-ring").onclick = async () => {  // sandbox demo only: the next stranger writes to you
  const b = $("week-ring");
  b.disabled = true;
  try {
    const r = await api("POST", "/api/v1/demo/visitor");
    toast(L("writing", { who: r.who, body: r.body }));
    if (!week.live) { stopPlaying(); week.step = week.beats.length; $("week-scrub").value = week.step; await goLive(); }
  } catch (e) { toast(e); }
  setTimeout(() => { b.disabled = false; }, 1500);
};
// The timed poll waits for the one before it: on a slow server each would otherwise replace the last
// and none would ever draw.
setInterval(() => { if (state.tab === "week" && week.live && !week.drag && !week.asking) pollWeek().catch(() => {}); }, 1000);
