// Steward monitor: eight screens over the local API. No framework, no build step, nothing fetched
// from anywhere but this server. Every value from an email or a trace is put on the page with
// textContent, never as HTML, so an email cannot inject markup or script into the page.
//
// The page's script is six plain files, loaded in this order by index.html; each one's names are
// there for the ones after it: helpers.js (this one: the constants, the page's state, small helpers),
// words.js (every word the page writes), screens.js (the header and seven screens), week.js (the
// "Your week" picture), settings.js (the AI service and Gmail dialogs), app.js (which screen shows,
// the timed refresh, the buttons, and the start).
"use strict";

if (location.search.includes("k=")) history.replaceState(null, "", location.pathname + location.hash);  // the page key was for the server
const TOKEN = document.querySelector('meta[name="steward-token"]').content;
const TABS = ["week", "keys", "overview", "live", "mail", "meetings", "safety", "runs"];
const LANES = {
  meeting_request: ["meeting request", "blue"], negotiation: ["negotiation", "blue"],
  meeting_change: ["meeting change", "blue"], follow_up: ["follow-up", "blue"],
  action_needed: ["needs you", "amber"], suspicious: ["suspicious", "red"], fyi: ["filed", "grey"],
};
const OUTCOMES = {
  "meeting booked": "green", "meeting changed": "green", replied: "green", filed: "grey",
  "asked you": "amber", "left for you": "amber", "waiting to send": "amber", undone: "grey", held: "red",
};

const state = {
  tab: "week", live: { run: "", after: 0, events: [] }, status: null,
  mailPick: "", runPick: "", weekStart: startOfWeek(new Date()), weekAuto: true,
};

// ---- small helpers

const $ = (id) => document.getElementById(id);
function h(tag, cls, ...kids) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  for (const k of kids) if (k !== null && k !== undefined && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}
// A card or row that opens on a click: its title is a real button, so the keyboard reaches it too. The click
// bubbles to the card's own onclick.
function opener(text, open) { const b = h("button", "opener", text); b.type = "button"; b.setAttribute("aria-expanded", String(!!open)); return b; }
function clear(e, ...kids) { e.replaceChildren(...kids.filter((k) => k !== null && k !== undefined && k !== false && k !== "")); return e; }
function when(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  if (isNaN(d)) return String(iso);
  return d.toLocaleString(LOCALE(), { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}
function clock(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleTimeString(LOCALE(), { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function badge(text, tone) { return h("span", "badge " + (tone || ""), V(text)); }
function lane(l) { const [t, tone] = LANES[l] || [l || "–", "grey"]; return badge(t, tone); }
function empty(text) { return h("div", "empty", text); }
function kv(dl, pairs) {
  clear(dl);
  for (const [k, v] of pairs) dl.append(h("dt", "", k), h("dd", "", v === null || v === undefined || v === "" ? "–" : v));
}
function startOfWeek(d) {
  const s = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  s.setDate(s.getDate() - ((s.getDay() + 6) % 7));
  return s;
}
function banner(text) { const b = $("banner"); b.textContent = text || ""; b.hidden = !text; }

async function api(method, path, body) {
  const opts = { method, headers: { "X-Steward-Token": TOKEN }, cache: "no-store" };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  const type = r.headers.get("Content-Type") || "";
  const data = type.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.error) || r.status + "");
  return data;
}
async function act(button, method, path, body, done) {
  button.disabled = true;
  try { const r = await api(method, path, body); if (done) done(r); }
  catch (e) { alert(errText(e)); }
  finally { button.disabled = false; refresh(); }
}
