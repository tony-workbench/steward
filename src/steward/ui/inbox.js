// The approval inbox, for a phone: what waits for your yes (with the slip, the evidence and what each
// button allows), what was stopped and can be released, every permission you gave and can take back,
// and the week in four numbers. Every button calls the Steward API (/api/v1/...); nothing is decided
// here. The page is in English only.
"use strict";

if (location.search.includes("k=")) history.replaceState(null, "", location.pathname + location.hash);  // the page key was for the server
const TOKEN = (document.querySelector('meta[name="steward-token"]') || {}).content || "";

const T = {
  en: {
    title: "Approvals", page_title: "Steward approvals", tab_pending: "Waiting", tab_held: "Stopped", tab_grants: "Permissions",
    tab_week: "This week",
    empty_pending: "Nothing waits for you. Steward asks here when someone it does not know wants a meeting.",
    empty_held: "Nothing was stopped. Mail that looks like fraud is held here, unsent, until you release it.",
    empty_grants: "You haven't given any permissions yet. When you approve a person or a conversation, it shows up here.",
    empty_week: "No mail handled in the last 7 days. The numbers fill in as Steward reads your inbox.",
    slip_do: "Steward will", slip_with: "With", slip_asked: "They asked for", slip_calendar: "Your calendar",
    slip_scope: "Scope", slip_days: "For how long", facts_n: "What the email shows ({n})",
    slip_thread: "Gmail conversation", slip_rounds: "Rounds", rounds_n: "Up to {n} rounds of suggested times, then it hands back to you",
    rounds_once: "None: their next email asks you again", days_n: "{n} days, or until the meeting is booked",
    an_email: "an email",
    original: "(original)", err_generic: "That did not work: {msg}. Reload the page and try again.", colon: ": ",
    in_thread: "Reply in an existing thread", new_thread: "New conversation", history: "Sender", domain: "Domain",
    reply_to: "Replies go to a different domain", auth: "SPF / DKIM / DMARC", asks: "Asks for",
    links: "Links to", attachments: "Attachments",
    ONCE: "Only this once", BOOK: "Approve this conversation", ALWAYS: "Always for this person",
    PROPOSE: "Offer free times", IGNORE: "Decline", NEVER: "Never this sender", days_for: "days", more: "More options",
    days_label: "“Always for this person” lasts", days_default: "(leave empty: until you revoke it)",
    confirm_tap: "Tap again to confirm", confirm_key: "Press again to confirm",
    answered: "Sent. Steward acts on it at its next run, and you can still undo a reply before it goes out.",
    why: "Why it was stopped", why_n: "Why it was stopped ({n})", release: "Release", released: "Released: the Stopped label comes off. Nothing is sent.",
    already: "Released", revoke: "Revoke", revoke_all: "Revoke all", revoked: "Revoked.",
    confirm_all: "Turn off every permission and stop every task?", state_on: "on", state_off: "off",
    state_expired: "expired", state_ended: "ended", until: "until", days_left: "{n} days left",
    what_book: "Book meetings with {who} and answer them, without asking you.",
    what_never: "Never answer {who} and never ask you about them.",
    what_task: "Schedule one meeting with {who}, in one Gmail conversation{subject}.", from_env: "Set in .env: change it there",
    revoked_all: "Everything is off. Lines set in .env stay until you edit .env.",
    handled_for_you: "Handled for you", asked_you: "Asked you", stopped: "Stopped", left_for_you: "Left for you",
    revoked_or_undone: "Revoked or undone by you", emails: "{n} emails in the last 7 days", error: "That did not work:",
    offer_title: "Approve from now on?", people_at: "people with an {who} address",
    offer_q: "You approved {who} {n} times in a row. Approve {who} from now on, without asking?",
    offer_note: "Only your yes changes anything. You can revoke it under Permissions.",
    offer_yes: "Yes, from now on", offer_no: "No, keep asking", offer_sent: "Saved. The next run applies it.",
    offer_waiting: "Answer saved; the next run applies it.",
    noticed_title: "What Steward noticed", noticed_sub: "From the mail you sent in the last {days} days. Nothing changes until you say yes.",
    noticed_person: "You wrote to them {n} times in {days} days.", noticed_person_q: "Book their meetings without asking?",
    noticed_org: "You wrote to {p} people there {n} times in {days} days.",
    noticed_org_q: "Book meetings with anyone with an {who} address, without asking? This covers everyone at {who}, not only the people you wrote to.",
    noticed_yes: "Yes", noticed_no: "No, keep asking",
    load_failed: "Could not load the approvals; trying again in 15 seconds.",
    day_title: "{date} on your calendar", that_day: "That day", day_busy: "busy", day_asked: "they asked", day_free: "free",
    day_clash: "taken", day_close: "too close",
    day_sr: "{date}: busy {busy}; {time} is {state}.", day_sr_clear: "{date}: nothing else booked; {time} is {state}.", day_sr_plain: "{date}: the time they asked for is {state}.", day_and: " and ",
    day_sr_free: "free", day_sr_clash: "taken", day_sr_close: "too close to another meeting",
    key_title: "What your answer opens",
    door_reply: "One reply", door_thread: "This conversation", door_person: "All their emails", door_others: "Anyone else",
    door_open: "open", door_locked: "locked", door_barred: "blocked",
    say_ONCE: "Opens one reply to {who}. No back and forth: their next email asks you again.",
    say_BOOK: "Opens this conversation only: up to {n} rounds over {d} days, then it hands back to you.",
    say_PROPOSE: "Opens this conversation to offer free times: up to {n} rounds over {d} days.",
    say_ALWAYS: "Opens every conversation with {who}: their meetings are booked without asking, {until}.",
    until_days: "for {d} days or until you revoke it", until_revoke: "until you revoke it",
    say_IGNORE: "Opens nothing. Steward does not answer this one.",
    say_NEVER: "Locks {who} out: never answered, never asked about again.",
    key_given: "Key handed over: it is under Permissions, where you can take it back.",
    email_waits: "It's quiet hours, so the email asking you goes out at {at}. You can answer here now.",
    vs_all: "One “Allow” at sign-in", vs_one: "Steward's key for one request", vs_read: "Read", vs_every: "every email",
    vs_send: "Send", vs_anyone: "to anyone, as you", vs_delete: "Delete", vs_anything: "anything", vs_cal: "Calendar",
    vs_every_event: "every event", vs_here: "in this conversation",
  },
};

const S = (k) => T.en[k] ?? k;
function V(v) { return String(v ?? ""); }  // a server value, as the server wrote it
const fill = (text, vars) => String(text).replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));

// Why an email was stopped: the server writes each reason (steward/signals.py and steward/policy.py).
function reason(r) { return [String(r ?? ""), true]; }

// What the API answers when it refuses (steward/api.py).
function errText(e) { return S("error") + " " + String((e && e.message) || e || ""); }

// "Thu Dec 10, 10 AM": the time asked for, as the server wrote it in the owner's time zone.
function askedFor(text) { return text || ""; }

function el(tag, cls, ...kids) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  for (const k of kids) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}

// A small line icon, drawn in SVG; where the page has no SVG (a test stand-in), nothing.
const ICONS = {
  shield: "M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6l8-3z M9.5 9.5l5 5 M14.5 9.5l-5 5",
  key: "M10.5 13.5a4 4 0 1 1-5.66 5.66a4 4 0 0 1 5.66-5.66z M10.5 13.5L20 4 M17 7l2.5 2.5 M14.5 9.5l2 2",
  lock: "M6 11h12v9H6z M8.5 11V8a3.5 3.5 0 0 1 7 0v3",
  check: "M5 12.5l4.5 4.5L19 7.5",
  bar: "M6 6l12 12 M18 6L6 18",
  repeat: "M4 12a8 8 0 0 1 14-5.3L20 9 M20 4v5h-5 M20 12a8 8 0 0 1-14 5.3L4 15 M4 20v-5h5",
};
function icon(name) {
  if (typeof document.createElementNS !== "function") return null;
  const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
  path.setAttribute("d", ICONS[name]); path.setAttribute("fill", "none"); path.setAttribute("stroke", "currentColor");
  path.setAttribute("stroke-width", "1.8"); path.setAttribute("stroke-linecap", "round"); path.setAttribute("stroke-linejoin", "round");
  svg.append(path);
  return svg;
}

// A card's first line: a round badge (the person's initial, or an icon) and who it is about.
function head(badge, ...lines) {
  const a = el("span", "avatar", badge);
  a.setAttribute("aria-hidden", "true");
  return el("div", "head", a, el("div", "", ...lines));
}
const initial = (name) => (String(name || "").trim().match(/[\p{L}\p{N}]/u) || ["?"])[0].toUpperCase();

async function api(method, path, body) {
  const opts = { method, headers: { "X-Steward-Token": TOKEN }, cache: "no-store" };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || String(r.status));
  return data;
}

let toastTimer;
function toast(msg) {
  const t = document.getElementById("toast");
  t.hidden = false; t.textContent = msg;  // shown first, so screen readers announce the text
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 4000);
}

async function act(button, fn, done) {
  button.disabled = true;
  try { await fn(); toast(done); await load().catch(loadFailed); }
  catch (e) { button.disabled = false; toast(errText(e)); render(); }  // a refused revoke shows the key as it was
}

function empty(key) { return el("p", "empty", S(key)); }

// --- waiting for your yes ---------------------------------------------------------------------
// What the email shows, as chips under one line that opens them. Folded away unless something is red:
// green = good news, amber = worth a look, red = a reason to stop, grey = plain fact.
function factsList(f) {
  if (!f || !Object.keys(f).length) return null;
  const ul = el("ul", "facts");
  let n = 0, bad = false;
  const li = (text, tone) => { n += 1; if (tone === "bad") bad = true; ul.append(el("li", tone || "", text)); };
  const c = S("colon"), sep = ", ";
  li(f.in_thread ? S("in_thread") : S("new_thread"));
  // A first-time sender is why Steward asks at all: worth a look, not a sign of fraud.
  if (f.sender_history) li(`${S("history")}${c}${V(f.sender_history)}`, f.sender_history === "first time" ? "warn" : "ok");
  if (f.domain) {
    const d = String(f.domain);
    // Only a domain you already deal with is good news; a new or public one is worth a look; a look-alike is bad.
    li(`${S("domain")}${c}${V(d)}`, d.startsWith("look-alike") ? "bad" : /^one you deal with/.test(d) ? "ok" : "warn");
  }
  if (f.reply_to_elsewhere) li(S("reply_to"), "bad");
  if (f.auth) {
    const vals = ["spf", "dkim", "dmarc"].map((k) => V(f.auth[k]));
    li(`${S("auth")}${c}${vals.join(" / ")}`, vals.some((v) => /fail/.test(v)) ? "bad" : vals.every((v) => v === "pass") ? "ok" : "");
  }
  if ((f.asks_for || []).length) li(`${S("asks")}${c}${f.asks_for.map(V).join(sep)}`, "bad");
  if ((f.links_elsewhere || []).length) li(`${S("links")}${c}${f.links_elsewhere.join(", ")}`);
  if (f.attachments) li(`${S("attachments")}${c}${f.attachments}`);
  const box = el("details", "chips facts-box", el("summary", "label", fill(S("facts_n"), { n })), ul);
  if (bad) box.open = true;
  return box;
}

// The slip, short: only what the header, the day strip and the buttons do not already say.
function slipBox(slip, q, hasDay) {
  if (!slip) return null;
  const dl = el("dl", "slip");
  let rows = 0;
  const row = (k, v) => { if (v !== "" && v !== undefined && v !== null) { rows += 1; dl.append(el("dt", "", S(k)), el("dd", "", String(v))); } };
  if (!q.slips) row("slip_do", V(slip.do));  // with answers to pick from, each button says what it allows
  if (slip.with && slip.with !== q.sender) row("slip_with", slip.with);  // the header already names the sender
  if (slip.subject && slip.subject !== aboutLine(q)) row("slip_thread", `“${slip.subject}”`);  // the header already shows the subject
  if (!hasDay) { row("slip_asked", askedFor(slip.asked_for)); row("slip_calendar", V(slip.calendar)); }  // else the day strip shows both
  if (!q.slips) {  // a single slip: show its scope here; with answers to pick from, each button shows its own
    row("slip_scope", V(slip.scope));
    if (typeof slip.rounds === "number") row("slip_rounds", slip.rounds > 0 ? fill(S("rounds_n"), { n: slip.rounds }) : S("rounds_once"));
    if (typeof slip.days === "number" && slip.rounds !== 0) row("slip_days", fill(S("days_n"), { n: slip.days }));
  }
  // What it never does is not written here: the doors under "What your answer opens" show it (Anyone else: locked).
  return rows ? dl : null;
}

// The day of the asked-for time as one bar, from the snapshot Steward took when it asked: busy blocks
// in grey, the time they asked for in green (free) or amber (taken or too close). Times are the owner's,
// read off the ISO text, so the bar shows the same clock as the slip whatever the viewer's time zone.
// Screen readers get the same day as one sentence; the bar, axis and legend are hidden from them.
const minutesOf = (iso) => { const m = String(iso || "").match(/T(\d\d):(\d\d)/); return m ? Number(m[1]) * 60 + Number(m[2]) : null; };
function clockOf(min) {
  const h = Math.floor(min / 60), m = min % 60;
  return `${h % 12 || 12}${m ? ":" + String(m).padStart(2, "0") : ""} ${h < 12 ? "AM" : "PM"}`;
}
function rangeOf(from, to) {  // "9:30–10:30 AM", "11 AM–1 PM"
  const [x, xm] = clockOf(from).split(" "), [y, ym] = clockOf(to).split(" ");
  return xm === ym ? `${x}–${y} ${ym}` : `${x} ${xm}–${y} ${ym}`;
}
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
// The static sample site shows no calendar dates or clock times (its stand-in sets STEWARD_NO_DATES): a day
// reads as its weekday, its bar has no hours, and a permission's end is the days left.
const noDates = () => typeof STEWARD_NO_DATES !== "undefined" && !!STEWARD_NO_DATES;
function dateOf(iso) {  // "Thu Dec 3", from the date part of the ISO text
  const m = String(iso || "").match(/^(\d{4})-(\d\d)-(\d\d)/);
  if (!m) return "";
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  if (noDates()) return d.toLocaleDateString("en", { weekday: "long", timeZone: "UTC" });  // "Thursday"
  return `${WEEKDAYS[d.getUTCDay()]} ${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}`;
}
const hide = (e) => { e.setAttribute("aria-hidden", "true"); return e; };
function dayStrip(day) {
  if (!day) return null;
  const a = minutesOf(day.start), b = minutesOf(day.end);
  if (a === null || b === null || b <= a) return null;
  const at = (m) => `${Math.max(0, Math.min(100, ((m - a) / (b - a)) * 100)).toFixed(2)}%`;
  const span = (cls, from, to, label) => {
    const s = el("span", cls, label || null);
    if (s.style) { s.style.left = at(from); s.style.width = `calc(${at(to)} - ${at(from)})`; }
    return s;
  };
  const bar = el("div", "daybar"), busy = [];
  for (const [s, e] of day.busy || []) {
    const from = minutesOf(s), to = minutesOf(e);
    if (from !== null && to !== null && to > from) { bar.append(span("busy", from, to)); busy.push(rangeOf(from, to)); }
  }
  const ask = day.asked || {}, from = minutesOf(ask.start);
  let tone = "";
  if (from !== null) {
    const state = String(ask.state || "");
    tone = state === "free" ? "free" : state.startsWith("too close") ? "close" : "clash";
    bar.append(span("asked " + tone, from, from + (ask.minutes || 30), S("day_asked")));  // the axis already says the hour
  }
  const axis = el("div", "dayaxis");
  if (!noDates()) for (let m = Math.ceil(a / 60) * 60; m <= b; m += 120) { const t = el("span", "", clockOf(m)); if (t.style) t.style.left = at(m); axis.append(t); }
  const legend = el("div", "daylegend", el("span", "k busy", S("day_busy")),
    tone ? el("span", "k asked " + tone, S("day_" + tone)) : null);  // the marker itself says "they asked"
  const date = dateOf(day.start);
  const strip = el("div", "daystrip", el("div", "label", date ? fill(S("day_title"), { date }) : S("day_title").replace("{date}", S("that_day"))));
  if (tone) {
    const vars = { date: date || S("that_day"), busy: busy.join(S("day_and")), time: clockOf(from), state: S("day_sr_" + tone) };
    strip.append(el("p", "sr-only", fill(S(noDates() ? "day_sr_plain" : busy.length ? "day_sr" : "day_sr_clear"), vars)));
  }
  strip.append(hide(bar), ...(noDates() ? [] : [hide(axis)]), hide(legend));
  return strip;
}

function aboutLine(q) {  // the email's subject; the question's id stays on the card (data-qid), not in the text
  const m = String(q.about || "").match(/^Steward question (\S+): ([\s\S]*)$/);
  if (!m) return q.about || "";
  return m[2] === "an email" ? S("an_email") : m[2];
}

// How far an answer reaches (the server's scope), under a button whose own words do not say it:
// "Offer free times" / "this conversation", "Decline" / "this email only". A label that names its reach
// ("Approve this conversation", "Only this once", "Always for this person", "Never this sender") stands alone.
const NAMES_ITS_REACH = ["ONCE", "ALWAYS", "NEVER"];
function scopeLine(answer, label, scope) {
  const a = String(label).toLowerCase(), b = String(scope || "").toLowerCase().trim();
  return !b || NAMES_ITS_REACH.includes(answer) || a.includes(b) ? "" : String(scope).trim();
}

// --- the key: what an answer opens, drawn as four doors -------------------------------------------
// One reply, this conversation, the person's other emails, anyone else. Pointing at an answer (mouse
// or keyboard focus) previews the doors it would open; a first tap selects it, which also says it in
// words for screen readers, and a second tap sends it. "Anyone else" never opens. Pressing a yes hands
// the key to the Permissions tab. With reduced motion the doors change state without moving.
const DOORS = ["reply", "thread", "person", "others"];
const OPENS = { ONCE: ["reply"], BOOK: ["reply", "thread"], PROPOSE: ["reply", "thread"], ALWAYS: ["reply", "thread", "person"], IGNORE: [], NEVER: [] };
const seen = { cards: new Set(), grants: null, held: null, limits: new Set(), heldOpened: false, active: null };
const gone = {};  // qid -> when its answer was accepted: the card has left for Permissions and is not drawn again
let slides = 0;  // how many new cards this render has already slid in, so each waits for the one before
// The static demo pins the clock to its sample data (STEWARD_NOW, in milliseconds).
const nowMs = () => (typeof STEWARD_NOW === "number" ? STEWARD_NOW : Date.now());
const shown = {};  // qid -> the answer selected (or the main one), kept across the 15-second refresh
const armed = {};  // qid -> { answer, how }: the answer waiting for its second tap
const moreOpen = {};  // qid -> true while "More options" is open, kept across the refresh
const still = () => typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
const later = (fn) => (typeof requestAnimationFrame === "function" ? requestAnimationFrame(() => requestAnimationFrame(fn)) : fn());

// One door: a frame with a leaf that swings open, its name, an optional line under it, and its state
// in words, so the state is never told by colour alone.
function doorEl(name, label, sub) {
  const d = el("div", "door " + name, el("span", "frame", el("span", "leaf", icon("lock")), el("span", "inside", icon("check"))),
    el("b", "", label), sub ? el("small", "", sub) : null, el("span", "st", ""));
  d.dataset.door = name; d.dataset.label = label;
  d.setAttribute("role", "img");
  return d;
}
function setDoor(d, state) {  // "open", "locked" or "barred"
  d.classList.toggle("open", state === "open");
  d.classList.toggle("barred", state === "barred");
  const st = d.querySelector(".st"), word = S("door_" + state);
  if (st) st.textContent = word;
  d.setAttribute("aria-label", `${d.dataset.label}: ${word}`);
}

function keyMap() {
  const map = el("div", "keymap");
  const doors = el("div", "doors");
  DOORS.forEach((d, i) => {
    const door = doorEl(d, S("door_" + d));
    if (door.style) door.style.transitionDelay = "0ms";
    door.dataset.i = String(i);
    doors.append(door);
  });
  const key = hide(el("span", "keytok", icon("key")));
  const say = el("p", "say");
  say.setAttribute("aria-live", "polite");
  map.append(el("div", "label", S("key_title")), el("div", "keyrow", key), doors, say);
  return map;
}

function sayText(q, answer, days) {
  const sl = (q.slips && q.slips[answer]) || q.slip || {};
  const d = days && Number(days.value) > 0 ? Number(days.value) : 0;
  const until = d ? fill(S("until_days"), { d }) : S("until_revoke");
  return fill(S("say_" + answer), { who: q.name || q.sender, n: sl.rounds ?? 3, d: sl.days ?? 14, until });
}

// Draws what `answer` opens. `announce` is true only for a deliberate selection: then the sentence
// under the doors is read out; a preview (hover, focus, a refresh) changes it silently.
function showKey(map, q, answer, announce) {
  if (!map) return;
  const open = OPENS[answer] || [], barred = answer === "NEVER";
  map.dataset.showing = answer;
  let i = 0;
  for (const door of map.querySelectorAll(".door")) {
    const on = open.includes(door.dataset.door), bar = barred && door.dataset.door !== "others";
    if (door.style) door.style.transitionDelay = on ? `${120 * i++}ms` : "0ms";
    setDoor(door, on ? "open" : bar ? "barred" : "locked");
  }
  const last = open.length ? DOORS.indexOf(open[open.length - 1]) : 0;  // nothing opens: the key waits at the first door
  const key = map.querySelector(".keytok");
  if (key) {
    key.classList.toggle("away", !open.length);
    key.classList.toggle("red", barred);
    map.dataset.last = String(last);
    if (key.style) { key.style.left = keyLeft(map, last); later(() => { key.style.left = keyLeft(map, last); }); }  // again once on screen
  }
  const say = map.querySelector(".say");
  if (!say) return;
  const text = sayText(q, answer, map.days);
  say.setAttribute("aria-live", announce ? "polite" : "off");
  if (announce && say.textContent === text) { say.textContent = ""; later(() => { say.textContent = text; }); }
  else say.textContent = text;
}

// Where the key stands: over the middle of door `i`. Measured when the doors are on screen (their
// columns follow their names' widths); a quarter of the row per door otherwise.
function keyLeft(map, i) {
  const row = map.querySelector(".keyrow"), door = map.querySelectorAll(".door")[i];
  if (row && door && typeof row.getBoundingClientRect === "function") {
    const r = row.getBoundingClientRect(), d = door.getBoundingClientRect();
    if (r.width > 0) return `${(((d.left + d.width / 2 - r.left) / r.width) * 100).toFixed(2)}%`;
  }
  return `${i * 25 + 12.5}%`;
}

if (typeof addEventListener === "function") addEventListener("resize", () => {
  for (const map of document.querySelectorAll(".keymap")) {
    const key = map.querySelector(".keytok");
    if (key && key.style) key.style.left = keyLeft(map, Number(map.dataset.last) || 0);
  }
});

// The answered card shrinks toward the Permissions tab; resolves when it has gone.
function leave(card) {
  const tab = document.getElementById("tab-grants");
  if (!tab || still() || typeof card.animate !== "function" || typeof card.getBoundingClientRect !== "function") return Promise.resolve();
  const a = card.getBoundingClientRect(), b = tab.getBoundingClientRect();
  const dx = b.left + b.width / 2 - (a.left + a.width / 2), dy = b.top + b.height / 2 - (a.top + a.height / 2);
  return card.animate([{ transform: "none", opacity: 1 }, { transform: `translate(${dx}px, ${dy}px) scale(.08)`, opacity: 0 }],
    { duration: 520, easing: "cubic-bezier(.5,0,.3,1)", fill: "forwards" }).finished.catch(() => {});
}

// The key flies from the card to the Permissions tab, which glows once.
function handOver(map) {
  const tab = document.getElementById("tab-grants"), key = map && map.querySelector(".keytok");
  if (!tab || !key || still() || typeof key.getBoundingClientRect !== "function") return;
  const a = key.getBoundingClientRect(), b = tab.getBoundingClientRect();
  const fly = key.cloneNode(true);
  fly.className = "keytok flying";
  Object.assign(fly.style, { left: `${a.left}px`, top: `${a.top}px`, transitionDelay: "0ms" });
  document.body.append(fly);
  const dx = b.left + b.width / 2 - (a.left + a.width / 2), dy = b.top + b.height / 2 - (a.top + a.height / 2);
  const run = fly.animate([{ transform: "translate(0,0) scale(1)", opacity: 1 },
    { transform: `translate(${dx * .5}px,${dy * .5 - 60}px) scale(1.5) rotate(-20deg)`, opacity: 1, offset: .5 },
    { transform: `translate(${dx}px,${dy}px) scale(.6) rotate(0deg)`, opacity: .2 }], { duration: 900, easing: "cubic-bezier(.5,0,.3,1)" });
  run.onfinish = () => { fly.remove(); tab.classList.remove("glow"); void tab.offsetWidth; tab.classList.add("glow"); };
}

// The first "Why not just click Allow?" note gets the same doors, for the same four things: one Allow
// at sign-in opens all four for everyone; Steward's key opens sending in one conversation, nothing else.
function allowVsKey() {
  const four = [["read", S("vs_read"), S("vs_every")], ["send", S("vs_send"), S("vs_anyone")], ["delete", S("vs_delete"), S("vs_anything")],
    ["cal", S("vs_cal"), S("vs_every_event")]];
  const row = (cls, title, sub, open) => {
    const g = el("div", "doors");
    for (const [name, label, all] of four) {
      const d = doorEl(name, label, sub(name, all));
      setDoor(d, open(name) ? "open" : "locked");
      g.append(d);
    }
    return el("div", "row " + cls, el("b", "title", title), g);
  };
  return el("div", "allow-vs",
    row("all", S("vs_all"), (name, all) => all, () => true),
    row("one", S("vs_one"), (name) => (name === "send" ? S("vs_here") : ""), (name) => name === "send"));
}
function mountAllowVs() {
  const d = typeof document.querySelector === "function" && (document.querySelector(".why details") || document.querySelector(".faq details"));
  if (!d || !d.querySelector || d.querySelector(".allow-vs")) return;
  const box = allowVsKey();
  d.append(box);
  d.addEventListener("toggle", () => {  // replay: doors shut, then swing open one by one
    if (!d.open || still()) return;
    const open = [...box.querySelectorAll(".door.open")];
    open.forEach((x) => { x.classList.remove("open"); x.style.transitionDelay = "0ms"; });
    later(() => open.forEach((x, i) => { x.style.transitionDelay = `${150 * i}ms`; x.classList.add("open"); }));
  });
}

const YESES = ["ONCE", "BOOK", "PROPOSE", "ALWAYS"];

function questionCard(q) {
  const card = el("article", "card ask");
  card.dataset.qid = q.qid;
  card.append(head(initial(q.name || q.sender), el("div", "who", q.name ? `${q.name} <${q.sender}>` : q.sender), el("div", "sub", aboutLine(q))));
  if (q.email === "waiting" && q.asks_at) card.append(el("p", "waits", fill(S("email_waits"), { at: V(q.asks_at) })));
  const strip = dayStrip(q.day);
  const slip = slipBox(q.slips && (q.slips.ONCE || q.slips.BOOK || q.slips.PROPOSE) || q.slip, q, !!strip);
  if (slip) card.append(slip);
  if (strip) card.append(strip);
  const facts = factsList(q.facts);
  if (facts) card.append(facts);

  // The doors and the answers, together: what an answer opens sits right above the buttons.
  const map = keyMap();
  const btns = el("div", "btns");
  const yeses = (q.options || []).filter((o) => YESES.includes(o));
  const primary = yeses.includes("BOOK") ? "BOOK" : yeses[0] || (q.options || [])[0];  // the one answer drawn as the main button
  const look = (o) => (o === primary ? " primary" : o === "NEVER" ? " danger" : o === "IGNORE" ? " quiet" : "");
  let days = null;
  if ((q.options || []).includes("ALWAYS")) {  // how long "Always for this person" lasts; the sentence above follows it
    days = el("input", "days"); days.type = "number"; days.min = "1"; days.max = "365";
    map.days = days;
  }
  const buttons = [];
  const options = q.options || [];
  const inView = options.length <= 3 ? options : options.filter((o) => o === primary || o === "IGNORE");
  const more = options.length > inView.length ? el("details", "more", el("summary", "", S("more"))) : null;
  const moreBtns = el("div", "btns");
  const arm = (b, o, how) => {  // mark `b` as selected: the next tap on it sends
    armed[q.qid] = { answer: o, how };
    for (const x of buttons) {
      x.classList.remove("armed");
      for (const c of x.querySelectorAll(".confirm")) c.remove();
    }
    b.classList.add("armed");
    b.append(el("span", "confirm", S(how === "touch" || how === "pen" ? "confirm_tap" : "confirm_key")));
  };
  for (const o of q.options || []) {
    const yes = YESES.includes(o);
    const scope = scopeLine(o, S(o), V((q.scopes || {})[o] || ""));
    const b = el("button", "btn " + (yes ? "yes" : "no") + look(o), S(o), scope ? el("span", "scope", scope) : null);
    b.type = "button"; b.dataset.answer = o;
    buttons.push(b);
    let via = null;  // how the press started: "mouse", "touch", "pen", or nothing (keyboard)
    b.addEventListener("pointerdown", (e) => { via = e.pointerType || null; });
    b.addEventListener("mouseenter", () => showKey(map, q, o, false));
    b.addEventListener("focus", () => showKey(map, q, o, false));
    b.addEventListener("click", () => {
      const how = via; via = null;
      if (more && more.contains && more.contains(b)) moreOpen[q.qid] = true;
      // A mouse has already shown the doors on hover, so one click sends. A tap or a key press
      // first selects the answer and says what it opens; pressing the same answer again sends it.
      if (how !== "mouse" && !(armed[q.qid] && armed[q.qid].answer === o)) {
        shown[q.qid] = o; arm(b, o, how); showKey(map, q, o, true);
        return;
      }
      const body = { answer: o };
      if (o === "ALWAYS" && days && days.value) body.days = Number(days.value);
      shown[q.qid] = o; showKey(map, q, o, false);
      const gives = OPENS[o] && OPENS[o].length;
      act(b, async () => {
        await api("POST", `/api/v1/questions/${q.qid}/answer`, body); delete armed[q.qid];
        if (gives) { handOver(map); await leave(card); gone[q.qid] = Date.now(); }  // only once it is given
      },
        gives ? S("key_given") : S("answered"));
    });
    (inView.includes(o) ? btns : moreBtns).append(b);
  }
  const decide = el("div", "decide", map, btns);
  if (more) {
    more.append(moreBtns);
    more.open = !!moreOpen[q.qid] || (armed[q.qid] && !inView.includes(armed[q.qid].answer)) || false;
    more.addEventListener("toggle", () => { moreOpen[q.qid] = more.open; });
    decide.append(more);
  }
  decide.addEventListener("mouseleave", () => showKey(map, q, shown[q.qid] || primary, false));  // a preview ends where it started
  const kept = armed[q.qid] && buttons.find((x) => x.dataset.answer === armed[q.qid].answer);
  if (kept) arm(kept, armed[q.qid].answer, armed[q.qid].how);  // the refresh keeps a half-made choice
  if (days) {
    days.addEventListener("input", () => { if (map.dataset.showing === "ALWAYS") showKey(map, q, "ALWAYS", false); });
    const hint = el("span", "sub", S("days_default"));
    hint.id = `days-hint-${q.qid}`;
    days.setAttribute("aria-describedby", hint.id);
    (more || decide).append(el("label", "days-row", S("days_label") + " ", days, " " + S("days_for") + " ", hint));
  }
  card.append(decide);
  // A card seen for the first time: every door closed, then the main answer's doors open one by one.
  const first = !seen.cards.has(q.qid);
  seen.cards.add(q.qid);
  if (first) slideIn(card);
  if (first && !still()) { showKey(map, q, "IGNORE", false); map.classList.add("intro"); later(() => { map.classList.remove("intro"); showKey(map, q, shown[q.qid] || primary, false); }); }
  else showKey(map, q, shown[q.qid] || primary, false);
  return card;
}

function slideIn(card) {
  card.classList.add("slide");
  card.style.animationDelay = `${90 * slides++}ms`;
}

function offerCard(o) {  // asked once, after three approvals in a row; only a yes changes anything
  const card = el("article", "card offer" + (o.origin === "noticed" ? " noticed" : ""));
  card.dataset.offer = o.id;
  if (!seen.cards.has(o.id)) { seen.cards.add(o.id); slideIn(card); }
  const words = o.origin === "noticed" ? [["yes", "noticed_yes"], ["no", "noticed_no"]] : [["yes", "offer_yes"], ["no", "offer_no"]];
  if (o.origin === "noticed") {  // a starting key, with the count of emails the owner sent as its evidence
    const org = o.kind === "organisation", vars = { who: V(o.who), n: Number(o.sent) || 0, days: Number(o.days) || 0, p: (o.people || []).length };
    card.append(head(icon("key"), el("div", "who", V(o.who)), el("div", "sub evidence", fill(S(org ? "noticed_org" : "noticed_person"), vars))),
      el("div", "", fill(S(org ? "noticed_org_q" : "noticed_person_q"), vars)), el("div", "sub", o.waiting ? S("offer_waiting") : S("offer_note")));
  } else {
    const who = o.kind === "organisation" ? fill(S("people_at"), { who: V(o.who) }) : o.who;
    card.append(head(icon("repeat"), el("div", "who", S("offer_title"))), el("div", "", S("offer_q").replaceAll("{who}", who).replace("{n}", String(o.approvals))),
      el("div", "sub", o.waiting ? S("offer_waiting") : S("offer_note")));
  }
  const btns = el("div", "btns");
  for (const [word, key] of words) {
    const b = el("button", "btn " + (word === "yes" ? "yes primary" : "no quiet"), S(key));
    b.type = "button"; b.dataset.offerAnswer = word; b.disabled = !!o.waiting;
    b.addEventListener("click", () => act(b, () => api("POST", `/api/v1/offers/${o.id}/answer`, { answer: word }), S("offer_sent")));
    btns.append(b);
  }
  card.append(btns);
  return card;
}

// What Steward noticed: at most three starting keys from the owner's Sent mail, under one short heading.
function noticedBox(offers) {
  const days = Number((offers[0] || {}).days) || 30;
  const box = el("section", "noticed", el("h2", "", S("noticed_title")), el("p", "sub", fill(S("noticed_sub"), { days })), ...offers.map(offerCard));
  box.setAttribute("aria-label", S("noticed_title"));
  return box;
}

// --- stopped -------------------------------------------------------------------------------
function heldCard(h) {
  const card = el("article", "card stopped" + (seen.held && !seen.held.has(h.email_id) ? " arrived" : ""));
  if (tab === "held" && !seen.heldOpened) { card.classList.add("arrived"); card.style.animationDelay = `${90 * slides++}ms`; }
  card.dataset.email = h.email_id;
  card.append(head(icon("shield"), el("div", "who", h.from_name ? `${h.from_name} <${h.sender}>` : h.sender), el("div", "sub", h.subject || "")));
  const ul = el("ul", "facts reasons");
  for (const r of h.reasons || []) {
    const [text, known] = reason(r);
    ul.append(el("li", "bad", text, known ? null : el("span", "orig", " " + S("original"))));
  }
  if ((h.kinds || []).length) {  // the kinds as chips; the full sentences are one tap away
    const chips = el("ul", "facts");
    for (const k of h.kinds) chips.append(el("li", "bad", k));
    card.append(el("div", "chips", chips), el("details", "facts-box", el("summary", "label", fill(S("why_n"), { n: (h.reasons || []).length })), ul));
  } else card.append(el("div", "label", S("why")), ul);
  const b = el("button", "btn", h.released ? S("already") : S("release"));
  b.type = "button"; b.dataset.release = h.email_id; b.disabled = !!h.released;
  b.addEventListener("click", () => act(b, () => api("POST", `/api/v1/held/${encodeURIComponent(h.email_id)}/release`), S("released")));
  card.append(el("div", "btns", b));
  return card;
}

// --- permissions ---------------------------------------------------------------------------
function grantText(g) {  // built here from the structured fields
  const subject = !g.subject ? "" : ` (“${g.subject}”)`;
  if (g.kind === "task") return S("what_task").replace("{who}", g.who).replace("{subject}", subject);
  return S(g.kind === "never" ? "what_never" : "what_book").replace("{who}", g.who);
}

function grantCard(g) {
  const card = el("article", "card grant" + (g.state === "on" ? " live" : " dead") + (seen.grants && !seen.grants.has(g.id) ? " landed" : ""));
  card.dataset.grant = g.id;
  const state = el("span", "state" + (g.state === "on" ? " on" : ""), T.en["state_" + g.state] ? S("state_" + g.state) : V(g.state));
  const end = g.state === "on" && g.until ? Date.parse(g.until + "T23:59:59") : NaN;
  const ends = !g.until ? "" : !noDates() ? ` · ${S("until")} ${g.until}`
    : isNaN(end) ? "" : ` · ${fill(S("days_left"), { n: Math.ceil(Math.max(0, end - nowMs()) / 86400000) })}`;
  card.append(head(icon("key"), el("div", "who", g.who || ""), el("div", "sub", `${V(g.scope || "")} · `, state, ends)), el("div", "", grantText(g)));
  if (!isNaN(end)) {  // the bar is full at 30 days or more and empty at the end date
    const left = Math.max(0, end - nowMs()), share = Math.min(1, left / (30 * 86400000)), bar = el("i", "");
    const line = el("div", "limit" + (share < 0.2 ? " short" : ""), bar);
    line.setAttribute("role", "img");
    line.setAttribute("aria-label", fill(S("days_left"), { n: Math.ceil(left / 86400000) }));
    bar.style.transform = `scaleX(${share.toFixed(3)})`;
    if (tab === "grants" && !seen.limits.has(g.id)) {  // drains to where it stands, once, when first on screen
      seen.limits.add(g.id);
      if (!still() && typeof bar.animate === "function") bar.animate([{ transform: "scaleX(1)" }, { transform: `scaleX(${share.toFixed(3)})` }], { duration: 900, easing: "ease-out" });
    }
    card.append(line);
  }
  if (g.revoke) {
    const b = el("button", "btn no danger", S("revoke"));
    b.type = "button"; b.dataset.revoke = g.id;
    b.addEventListener("click", () => { card.classList.add("revoking"); act(b, () => api(g.revoke.method, g.revoke.path, g.revoke.body), S("revoked")); });
    card.append(el("div", "btns", b));
  } else if (g.source === ".env") card.append(el("div", "sub", S("from_env")));
  return card;
}

// --- the week ------------------------------------------------------------------------------
function weekPanel(w) {
  if (!w || !w.emails) return [empty("empty_week")];
  const nums = el("div", "nums");
  for (const k of ["handled_for_you", "asked_you", "stopped", "left_for_you"]) nums.append(el("div", "num " + k, el("b", "", String(w[k] ?? 0)), el("span", "", S(k))));
  return [el("p", "sub", fill(S("emails"), { n: w.emails })), nums,
    el("p", "sub", `${S("revoked_or_undone")}${S("colon")}${w.revoked_or_undone ?? 0}`)];
}

// --- the page ------------------------------------------------------------------------------
const data = { questions: [], offers: [], held: [], grants: [], week: null };
let tab = "pending";

function render() {
  if (document.documentElement) document.documentElement.lang = "en";
  document.title = S("page_title");
  document.getElementById("title").textContent = S("title");
  for (const qid of Object.keys(gone)) if (!data.questions.some((q) => q.qid === qid) || Date.now() - gone[qid] > 20000) delete gone[qid];
  const questions = data.questions.filter((q) => !gone[q.qid]);
  const counts = { pending: questions.length + data.offers.filter((o) => !o.waiting).length, held: data.held.filter((h) => !h.released).length,
    grants: data.grants.filter((g) => g.state === "on").length };
  const grew = seen.active !== null && counts.grants > seen.active;  // a new permission: its tab's count pops once
  seen.active = counts.grants;
  slides = 0;
  for (const t of ["pending", "held", "grants", "week"]) {
    const b = document.getElementById("tab-" + t);
    b.replaceChildren(S("tab_" + t), ...(counts[t] ? [el("span", "n " + t + (t === "grants" && grew ? " pop" : ""), String(counts[t]))] : []));
    b.classList.toggle("on", t === tab);
    b.setAttribute("aria-selected", String(t === tab));
    b.setAttribute("tabindex", t === tab ? "0" : "-1");  // one stop for the tab list; arrows move inside it
    document.getElementById(t).hidden = t !== tab;
  }
  const noticed = data.offers.filter((o) => o.origin === "noticed"), learned = data.offers.filter((o) => o.origin !== "noticed");
  const q = [...questions.map(questionCard), ...learned.map(offerCard), ...(noticed.length ? [noticedBox(noticed)] : [])];  // real questions first
  slides = 0;
  const h = data.held.map(heldCard), g = data.grants.map(grantCard);
  if (tab === "held") seen.heldOpened = true;
  document.getElementById("pending").replaceChildren(...(q.length ? q : [empty("empty_pending")]));
  document.getElementById("held").replaceChildren(...(h.length ? h : [empty("empty_held")]));
  const all = el("button", "btn no danger", S("revoke_all"));
  all.type = "button"; all.setAttribute("id", "revoke-all");
  all.addEventListener("click", () => {
    if (typeof confirm === "function" && !confirm(S("confirm_all"))) return;
    document.getElementById("grants").querySelectorAll(".card.grant").forEach((c, i) => {
      if (c.style) c.style.animationDelay = `${i * 140}ms`;
      c.classList.add("revoking");
    });
    act(all, () => api("POST", "/api/v1/grants/revoke-all"), S("revoked_all"));
  });
  document.getElementById("grants").replaceChildren(...(g.length ? [...g, el("div", "btns", all)] : [empty("empty_grants")]));
  document.getElementById("week").replaceChildren(...weekPanel(data.week));
  seen.grants = new Set(data.grants.map((x) => x.id));  // later renders animate only what is new
  seen.held = new Set(data.held.map((x) => x.email_id));
}

// Loading and failing are shown on the page itself: "Loading…" until the first answer, and a line in red
// above the panels whenever a refresh fails, gone again at the next one that works.
function loadFailed(e) {
  const pending = document.getElementById("pending");
  if (pending && pending.getAttribute("aria-busy") === "true") {
    pending.removeAttribute("aria-busy");
    pending.replaceChildren(el("p", "load-error", S("load_failed")));
  }
  let line = document.getElementById("load-error");
  if (!line) {
    line = el("p", "load-error"); line.id = "load-error"; line.setAttribute("role", "alert");
    const main = document.querySelector("main");
    if (main) main.prepend(line);
  }
  line.textContent = S("load_failed") + " " + String((e && e.message) || e || "");
  line.hidden = false;
}

// An older poll must never restore a question after the owner answered it.
let generation = 0;
async function load() {
  const current = ++generation;
  let results;
  try {
    results = await Promise.all([api("GET", "/api/v1/questions?status=open"), api("GET", "/api/v1/offers?status=open"),
    api("GET", "/api/v1/held"), api("GET", "/api/v1/grants"), api("GET", "/api/v1/summary?days=7")]);
  } catch (error) {
    if (current !== generation) return;
    throw error;
  }
  if (current !== generation) return;
  const [q, o, h, g, w] = results;
  data.questions = q.questions || []; data.offers = o.offers || []; data.held = h.held || []; data.grants = g.grants || []; data.week = w;
  const line = document.getElementById("load-error");
  if (line) line.hidden = true;
  const pending = document.getElementById("pending");
  if (pending) pending.removeAttribute("aria-busy");
  redraw();
}
// The cards are drawn anew every few seconds: the button the keyboard was on gets the focus back.
function redraw() {
  const was = document.activeElement, panel = document.getElementById(tab);
  const all = () => [...panel.querySelectorAll("button, summary, input")];
  const at = was && was !== document.body && panel.contains(was) ? all().indexOf(was) : -1, text = at < 0 ? "" : was.textContent;
  render();
  if (at < 0 || panel.contains(was)) return;
  const now = all(), same = now[at] && now[at].textContent === text ? now[at] : now.find((e) => e.textContent === text);
  if (same) same.focus({ preventScroll: true });
}

const TABS = ["pending", "held", "grants", "week"];
for (const t of TABS) {
  const b = document.getElementById("tab-" + t);
  b.addEventListener("click", () => { tab = t; render(); });
  b.addEventListener("keydown", (e) => {  // a tab list: left and right arrows, Home and End move between tabs
    const i = TABS.indexOf(t), to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    tab = TABS[(to + TABS.length) % TABS.length]; render();
    const next = document.getElementById("tab-" + tab);
    if (next && next.focus) next.focus();
  });
}
// The "?" in the header opens and closes the two notes on why Steward asks.
const help = document.getElementById("help"), why = document.getElementById("why");
if (help && why) help.addEventListener("click", () => {
  why.hidden = !why.hidden;
  help.setAttribute("aria-expanded", String(!why.hidden));
  if (!why.hidden) for (const d of why.querySelectorAll("details")) d.open = true;
});
mountAllowVs();
const ready = load().catch(loadFailed);
setInterval(() => { load().catch(loadFailed); }, 15000);
