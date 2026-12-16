// Steward monitor: eight screens over the local API. No framework, no build step, nothing fetched
// from anywhere but this server. Every value from an email or a trace is put on the page with
// textContent, never as HTML, so an email cannot inject markup or script into the page.
"use strict";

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

// ---- The page's own words
//
// Every word the page writes itself, in English. Words in index.html carry data-i18n="key"
// (data-i18n-ph for a placeholder, data-i18n-title, data-i18n-aria) and are filled in by applyLang().
// Values the server writes (lanes, outcomes, states, breaker names) go through V(); emails and the
// trace stay as they were written.
const I18N = {
  logo_sub: "unattended Gmail and Calendar agent",
  next_run: "next run", approvals_phone: "Approvals",
  run_now: "Run now", resume: "Resume", stop: "STOP",
  model_title: "Settings", model_close: "Done", ai_group: "AI service", ai_service: "Service", ai_address: "Address", ai_model: "Model",
  ai_key: "API key (leave empty for a local model)", ai_prefix: "System prompt prefix (/no_think turns off thinking for SmolLM3/Qwen3)",
  ai_openai: "OpenAI-compatible (local MLX / Ollama / OpenAI)", ai_rules: "AI features off (built-in rules)", ai_check: "Check Connection & Save",
  ai_note: "The key stays on this computer, encrypted.",
  ai_env_key: "No key is saved here: the {name} key comes from ~/.hermes/.env or the environment.",
  ai_checking: "Checking…", ai_ok: "Connected and saved", ai_models: " · {n} models available",
  ai_ok_rules: "Saved: AI features off, the built-in rules sort your mail", ai_failed: "Connection failed: {why}",
  model_btn_rules: "AI service · built-in rules", model_btn_on: "AI service · {name}",
  model_btn_missing: "AI service · {name} · key missing",
  tabs_aria: "Screens",
  tab_week: "Your week", tab_keys: "Keys", tab_overview: "Overview", tab_live: "Live",
  tab_mail: "Mail", tab_meetings: "Meetings", tab_safety: "Safety", tab_runs: "Runs & audit",
  play: "Replay the week", pause: "Pause", scrub: "Step through the week",
  now_btn: "Now", ring: "Ring the bell",
  ring_title: "Sandbox: a stranger writes to you",
  keys_title: "Approval for your inbox",
  keys_note: "Replies stay in their thread, to one person, and wait 15 seconds for Undo.",
  keys_book: "Book without asking (keys.md)",
  th_who: "Who", th_until: "Until", th_state: "State", th_from: "From",
  never_title: "Never", permits_title: "One-time permits",
  th_permit: "Permit", th_answer: "Answer", th_when: "When",
  tasks_title: "Tasks you approved",
  today: "Today", needs_you: "Needs you", worker: "Worker", kill_switch: "Kill switch",
  this_run: "This run", outbox_title: "Outbox (the undo window)",
  q_waiting: "Waiting to send", q_sent: "Sent", q_cancelled: "Undone or cancelled", q_failed: "Failed",
  steps_live: "Steps, as they happen", breakers: "Circuit breakers",
  th_breaker: "Breaker", th_now: "Now", th_trips: "Trips at",
  lane_label: "Lane", outcome_label: "Outcome", all: "all",
  mail_q: "sender or subject", mail_q_aria: "Search sender or subject",
  mail_pick: "Pick an email",
  calendar: "Calendar", prev_week: "‹ week", this_week: "this week", next_week: "week ›",
  chip_meeting: "meeting Steward booked", chip_hold: "time Steward is holding",
  negotiations: "Negotiations",
  safety_help1: "Also stops: ",
  safety_help2: ", Ctrl-C, a STOP email from you, any breaker",
  blocks_by_rule: "Guard blocks by rule", kill_reports: "Kill reports",
  th_tripped_by: "Tripped by", th_why: "Why", th_stopped_in: "Stopped in",
  th_cancelled: "Cancelled before sending", th_done: "Already done",
  held_title: "Held as suspicious", refused_title: "Refused steps, breaker trips and stops",
  th_what: "What", th_rule: "Rule", th_detail: "Detail",
  runs_title: "Runs", runs_empty: "include runs that found no mail",
  th_started: "Started", th_result: "Result", th_emails: "Emails", th_blocked: "Blocked",
  th_cost: "Cost", th_chain: "Hash chain",
  run_pick1: "Pick a run · verify: ",
  api_changes: "Changes made through the API", th_request: "Request",
  last_updated: "Last updated: ",
  // dynamic text
  connecting: "connecting…", stopped_by: "stopped by {who}", stopped: "stopped",
  running: "running", watching: "watching (no worker in this server)",
  no_answer: "no answer from Steward", dry_run: " · dry run",
  banner_on: "Kill switch engaged", banner_by: " by {who}",
  banner_end: ". Nothing runs until you press Resume.",
  run_running: " · running", run_finished: " · finished", no_run: "no run yet",
  s_emails_read: "emails read", s_tool_calls: "tool calls", s_guard_blocks: "guard blocks",
  s_cost: "model cost", s_tokens: "tokens in / out",
  nothing_waiting: "Nothing waiting to send",
  none_sent: "Nothing sent yet",
  none_cancelled: "Nothing undone", none_failed: "No send failed",
  undoing: "undoing…", undo: "Undo", tripped: " (tripped)", tripped_word: "tripped",
  nothing_yet: "No steps yet",
  s_handled: "emails handled", s_alone: "handled alone", s_asked: "asked you",
  s_left: "left for you", s_held: "held or blocked", s_booked: "meetings booked",
  s_replies: "replies sent", s_undone: "sends undone",
  nothing_needs: "Nothing needs you",
  kv_state: "state", kv_runs: "runs since start", kv_last_run: "last run",
  kv_next_run: "next run", kv_poll: "poll every", kv_failures: "failures in a row",
  kv_last_error: "last error", kv_database: "database", none_word: "none", in_sync: "in sync",
  last_run_line: "{status}, {n} emails, {when}",
  kv_engaged: "engaged", yes_by: "yes, by {who}", yes: "yes", no: "no",
  kv_reason: "reason", kv_last_trip: "last trip", never: "never", kv_within: "stopped within",
  kv_cancelled: "cancelled before sending", kv_by: "by", kv_since: "since",
  b_ONCE: "Only this once", b_BOOK: "Approve this conversation", b_PROPOSE: "Offer other times",
  b_IGNORE: "Decline", b_NEVER: "Never", b_ALWAYS: "Always for {who}",
  h_ONCE: "book the time they asked for if it is free, and nothing else",
  h_BOOK: "one task: book the time they asked for (or agree another) in this conversation and confirm it",
  h_PROPOSE: "reply with three free times", h_IGNORE: "leave it; nothing is sent",
  h_ALWAYS: "this task, and a key in keys.md so their next request is booked without asking",
  h_NEVER: "nothing is sent, and they go on your Never list",
  slip_n_emails: " · {n} emails so far", slip_1_email: " · 1 email so far",
  sl_with: "with", sl_reply: "replies", sl_reply_v: "in that thread, only to {to}", sl_does: "does", sl_asked: "asked for",
  sl_limits: "limits", sl_limits_v: "{rounds} rounds, {days} days", sl_never: "never", sl_why: "why asked",
  steward_asks: "Steward asks you", asked_at: " · asked {when}", about_sender: " · about {who}",
  question: "question", answered_line: "Answered {o}",
  or_reply: "or reply to the email Steward sent you",
  turn_off: "Turn off", env_title: "set in REPLY_ALLOWLIST in .env; change it there",
  until_d: "until {d}", no_end: "no end date",
  round_n: " (round {n})", stop_task: "Stop this task",
  task_sub: "{id} · opened {opened} · ends {ends} · permit {permit}",
  task_work: "Only this thread, only to {who}, up to {n} rounds",
  no_step: "No step yet",
  k_sent: "sent for you", k_asked: "asked you", k_stopped: "stopped", k_undid: "you undid",
  no_key_needed: "No key: {list}",
  key_needed: "Needs a key: {list}",
  no_keys: "No standing keys",
  no_never: "Nobody on your Never list",
  keys_problem: "keys.md: could not read {p}",
  no_tasks: "No task approved yet",
  no_permits: "No permit used yet",
  orig: " (as written)",
  task_goal: "Schedule one meeting with {who}{asked}",
  task_asked: " (they asked for {when})",
  no_subject: "(no subject)", blocked_r: "blocked: {r}", red_flags: "{n} red flags",
  n_emails: "{n} emails",
  no_emails: "No emails yet",
  gone: "That email is no longer in the database.",
  kv_from: "from", kv_to: "to", kv_reply_to: "reply-to", kv_date: "date",
  kv_lane: "lane", kv_outcome: "outcome", kv_model: "model", kv_read_in: "read in run",
  seen_n: " (seen {n} times)",
  plan_h: "Time to work on it (Plan Calendar)", plan_add: "Add to my calendar",
  plan_lede: "Suggested only: no guests, nobody notified.",
  plan_added: "Added to your calendar: {n} of {m}.", plan_wait: "Waiting for the next run to add them.",
  what_did: "What Steward did", why_h: "Why", red_h: "Red flags (any one keeps Steward from acting)",
  weak_h: "Weaker signals", attach_h: "Attachments and links",
  body_h: "The email, as stored in the trace (secrets redacted)", steps_h: "Every step, from the trace",
  held_for: "held for ", change_meeting: "Change…", move_to: "Move to {day}", cancel_meeting: "Cancel the meeting", with_w: "with ",
  no_meetings_day: "free",
  no_negs: "No meeting requests yet",
  kv_round: "round", kv_offered: "offered", kv_holding: "holding", kv_booked: "booked",
  kv_updated: "updated", round_w: "round {n}",
  no_blocks: "Nothing refused", in_run: "in run {id}",
  no_stop: "No stop yet",
  nothing_held: "Nothing held",
  no_events: "Nothing refused, tripped or stopped",
  runs_count: "{n} of the {all} newest",
  no_runs: "No run with mail yet",
  verified: "verified", broken: "BROKEN",
  kv_run: "run", kv_result: "result", kv_started: "started", kv_ended: "ended", kv_mode: "mode",
  kv_emails: "emails", kv_tokens: "tokens", tokens_line: "{i} in, {o} out", kv_cost: "cost",
  kv_code: "decision code", kv_chain: "hash chain", not_checked: "not checked yet",
  chain_ok: "verified against the run summary", chain_bad: "does not verify: {p}",
  kv_trace: "trace file", run_timeline: "Run timeline",
  steps_n: "{n} steps (tool calls folded into their results)",
  no_audit: "No changes through the API yet",
  for_you: "Waiting",
  changing: "changing…", changing_short: "saving…",
  w_emails: "emails", w_alone: "handled alone", w_waited: "came to you",
  w_meetings: "meetings",
  w_sent_held: "sent to a stopped sender",
  w_stopped: "stopped", w_inbox: "Inbox", w_this_week: "This week", w_next_week: "Next week", week_aria: "Your week: inbox, calendar, waiting, stopped",
  stopped_word: "Stopped",
  gm_connect: "Connect Gmail", gm_connected: "Gmail connected: {who}", gm_disconnect: "Disconnect", gm_drop: "Drop the Google client file",
  gm_file_ok: "Client file saved", gm_scope_mail: "Gmail", gm_scope_busy: "Calendar free/busy", gm_scope_events: "Calendar events",
  gm_link: "Gmail to Steward's inbox", gm_waiting: "Waiting for Google…", gm_ready: "Ready", gm_restart: "Restart to use this mailbox",
  gm_not_json: "Not a Google client file", gm_other: "Signed in as {who}, not the address in OWNER_EMAIL",
  w_now: "now", w_stopping: "stopping", w_sent: "sent", w_not_sent: "not sent",
  to_question: "To you: a question", to_digest: "To you: the digest", to_note: "To you: a note",
  to_who: "To {who}: {what}", l_cancelled: "cancelled", l_moved: "moved", l_booked: "booked",
  l_reply: "a reply",
  not_changed: "Steward did not change it: {d}", refused: "refused",
  someone: "someone",
  you_answered: "You answered {o}",
  rang: "{who} rang the bell",
  generic: "A generic agent approval", generic_q: "Steward wants to send an email. Allow?",
  allow: "Allow", deny: "Deny", steward_approval: "Steward: approval for your inbox",
  writing: "{who} is writing to you: “{body}”",
  error: "Could not do that: {msg}",
};
const lang = "en";  // the page is in English only
function L(key, vars) {  // the page's own words, with {name} filled in
  const text = I18N[key] ?? key;
  return vars ? text.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k] ?? "") : m)) : text;
}
const LOCALE = () => "en";

// Values the server writes are shown as the server wrote them.
function V(v) { return String(v ?? ""); }
// A tool's name on a chip ("add_label" reads "add label").
function toolName(t) { return String(t || "").replace("_", " "); }
// A task's goal (steward/grants.py writes "Schedule one meeting with … (they asked for …)").
function taskGoal(t) { return t.goal || ""; }
// Why Steward is asking you (steward/policy.py) and the sentence under the picture (steward/store.py).
function whyLine(text) { return String(text || ""); }
function storyLine(text) { return String(text || ""); }
// A reason, a "; "-joined list of reasons and a note (several sentences) as pieces on the page.
function reasonPart(r) { return [String(r ?? ""), true]; }
function reasonList(text) { const t = String(text || "").trim(); return t ? [[t, true]] : []; }
function noteParts(text) { const s = String(text ?? "").trim(); return s ? [[s, true]] : []; }
function said(parts, sep) {
  const span = h("span", "");
  parts.forEach(([t], i) => { if (i && sep) span.append(sep); span.append(t); });
  return span;
}
const noteNode = (text) => said(noteParts(text), " ");
const reasonNode = (r) => said([reasonPart(r)]);
// What the API answers when it refuses (steward/api.py), as it wrote it.
function errText(e) { return String((e && e.message) || e || ""); }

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

// ---- header: worker, kill switch, buttons (every 3 s)

async function pollStatus() {
  try {
    const s = await api("GET", "/api/v1/status");
    state.status = s;
    const w = s.worker || {}, ks = s.kill_switch || {};
    const engaged = !!ks.engaged;
    const popped = engaged && $("worker-dot").classList.contains("pop");  // the pop STOP gave it is not replayed
    $("worker-dot").className = "status-dot " + (engaged ? "error" : !w.pid ? "active" : w.state === "running" ? "active"
      : w.state === "backing_off" ? "warning" : w.state === "idle" ? "active" : "") + (popped ? " pop" : "");
    $("worker-text").textContent = engaged ? (ks.source ? L("stopped_by", { who: V(ks.source) }) : L("stopped"))
      : !w.pid ? (state.live.snapshot && state.live.snapshot.running ? L("running") : L("watching"))
      : V({ idle: "waiting", running: "running", backing_off: "backing off", paused: "paused" }[w.state] || w.state || "–");
    $("next-run").textContent = w.next_run_at ? clock(w.next_run_at) : "–";
    $("next-item").hidden = !w.next_run_at;
    if (engaged && state.engaged === false) { pop($("worker-dot")); pop($("model-dot")); }  // STOP was just pressed
    state.engaged = engaged;
    $("model-dot").classList.toggle("stopped", engaged);
    $("resume").hidden = !engaged;
    $("stop").disabled = engaged;
    $("run-now").hidden = !s.worker || !w.pid;
    $("run-now").disabled = engaged || w.state === "running";
    $("week-ring").hidden = !s.demo;  // Ring the bell exists only in the sandbox demo
    const said = engaged && s.alert && (["credential", "stopped"].includes(s.alert.kind)
      || (ks.reason && String(s.alert.message || "").includes(String(ks.reason))));  // the stop reason says it already
    const alert = s.alert && !said ? V(s.alert.message) : "";
    banner([engaged ? L("banner_on") + (ks.source ? L("banner_by", { who: V(ks.source) }) : "") + (ks.reason ? ": " + ks.reason : "")
      + L("banner_end") : "", alert].filter(Boolean).join(" "));
  } catch (e) {
    $("worker-dot").className = "status-dot error";
    $("worker-text").textContent = L("no_answer");
  }
}

// ---- live state of the newest run (every second; also the page's heartbeat)

async function pollLive() {
  try {
    const r = await fetch(`/api/state?after=${state.live.after}&run=${encodeURIComponent(state.live.run)}`, { cache: "no-store", headers: { "X-Steward-Token": TOKEN } });
    const s = await r.json();
    if (s.run_id !== state.live.run) { state.live.events = []; state.live.run = s.run_id; }
    state.live.events.push(...s.events);
    state.live.events = state.live.events.slice(-400);
    if (s.events.length) state.live.after = s.events[s.events.length - 1].seq;
    state.live.snapshot = s;
    if (state.tab === "live") renderLive(s);
    state.updatedAt = new Date();
    $("last-updated").textContent = L("last_updated") + state.updatedAt.toLocaleTimeString(LOCALE());
  } catch (e) { /* the header shows the server is gone */ }
}

function renderLive(s) {
  $("live-run").textContent = s.run_id ? s.run_id + (s.running ? L("run_running") : L("run_finished")) : L("no_run");
  const t = s.totals || {};
  stats($("live-stats"), [[L("s_emails_read"), t.emails], [L("s_tool_calls"), t.tool_calls], [L("s_guard_blocks"), t.blocked, t.blocked ? "bad" : ""],
    [L("s_cost"), "$" + Number(t.cost_usd || 0).toFixed(4)], [L("s_tokens"), (t.tokens_in || 0) + " / " + (t.tokens_out || 0)]]);
  const cols = { queued: [], sent: [], cancelled: [], failed: [] };
  for (const b of (s.queue || []).slice().reverse()) (cols[b.status] || cols.failed).push(b);
  for (const [key, id] of [["queued", "q-waiting"], ["sent", "q-sent"], ["cancelled", "q-cancelled"], ["failed", "q-failed"]]) {
    $(id + "-n").textContent = cols[key].length;
    const box = clear($(id));
    if (!cols[key].length) box.append(empty(L({ queued: "nothing_waiting", sent: "none_sent", cancelled: "none_cancelled", failed: "none_failed" }[key])));
    for (const b of cols[key].slice(0, 12)) {
      const head = h("div", "task-id", h("span", "", b.id));
      if (key === "queued") {
        const left = Math.max(0, Math.round((new Date(b.due_at) - Date.now()) / 1000));
        head.append(h("span", "countdown", b.cancel_requested ? L("undoing") : left + "s"));
        const undo = h("button", "btn btn-small", L("undo"));
        undo.disabled = b.cancel_requested;
        undo.onclick = () => act(undo, "POST", "/api/v1/outbox/" + encodeURIComponent(b.id) + "/cancel");
        box.append(h("div", "task-card", head, h("div", "task-desc", b.summary), undo));
      } else box.append(h("div", "task-card", head, h("div", "task-desc", b.summary)));
    }
  }
  timeline($("live-events"), state.live.events.slice().reverse().slice(0, 200), true);
  const tb = clear($("live-breakers").tBodies[0]);
  for (const b of s.breakers || []) {
    const tr = h("tr", b.tripped ? "tripped" : "", h("td", "", V(b.name) + (b.tripped ? L("tripped") : "")), h("td", "", V(b.now) || "–"), h("td", "", V(b.limit)));
    tb.append(tr);
  }
}

function kindClass(type) {
  return { guardrail_block: "block", breaker_trip: "stop", kill_switch: "stop", error: "error", cancelled: "block",
    sent: "send", queued: "send", llm_call: "think", decision: "think" }[type] || "";
}
function timeline(ol, events, live) {
  clear(ol);
  if (!events.length) { ol.append(h("li", "", h("span", "s muted", L("nothing_yet")))); return; }
  for (const e of events) {
    ol.append(h("li", kindClass(e.type), h("span", "t", clock(e.ts)), h("span", "k", e.type + (e.tool ? " · " + e.tool : "")),
      h("span", "s", (live ? "" : "#" + e.seq + " ") + (e.summary || "") + (e.rule ? " [" + e.rule + "]" : ""))));
  }
}
function stats(box, items) {
  clear(box);
  for (const [label, n, tone] of items) box.append(h("div", "stat " + (tone || ""), h("div", "stat-n", n ?? 0), h("div", "stat-l", label)));
}

// ---- overview

async function renderOverview() {
  const midnight = new Date(); midnight.setHours(0, 0, 0, 0);
  const [today, questions] = await Promise.all([
    api("GET", "/api/v1/emails?limit=1000&since=" + encodeURIComponent(midnight.toISOString())),
    api("GET", "/api/v1/questions?status=open"),
  ]);
  $("today-label").textContent = midnight.toLocaleDateString(LOCALE(), { weekday: "long", month: "long", day: "numeric" });
  const c = today.counts;
  stats($("today-stats"), [[L("s_handled"), c.emails], [L("s_alone"), c.handled_alone, "good"],
    [L("s_asked"), c.asked_owner, c.asked_owner ? "warn" : ""], [L("s_left"), c.left_for_owner, c.left_for_owner ? "warn" : ""],
    [L("s_held"), c.held, c.held ? "bad" : ""], [L("s_booked"), c.meetings_booked, "good"],
    [L("s_replies"), c.sent], [L("s_undone"), c.undone]]);
  const box = clear($("needs-you"));
  const qs = questions.questions || [];
  for (const q of qs) box.append(questionCard(q));
  const left = (await api("GET", "/api/v1/emails?limit=50")).emails.filter((e) => e.outcome === "left for you");
  for (const e of left.slice(0, 12)) {
    const card = mailCard(e);
    card.onclick = () => { state.mailPick = e.email_id; location.hash = "#mail"; };
    box.append(card);
  }
  $("needs-count").textContent = qs.length + left.length;
  if (!qs.length && !left.length) box.append(empty(L("nothing_needs")));
  const s = state.status || {}, w = s.worker || {}, ks = s.kill_switch || {}, kr = s.last_kill_report || {};
  kv($("worker-kv"), [[L("kv_state"), w.state ? V(w.state) : "–"], [L("kv_mode"), s.mode ? V(s.mode) + (s.dry_run ? L("dry_run") : "") + " · " + V(s.llm) : "–"], [L("kv_runs"), w.runs], [L("kv_last_run"), w.last_run && w.last_run.status
    ? L("last_run_line", { status: V(w.last_run.status), n: w.last_run.emails || 0, when: when(w.last_run.ended_at) }) : "–"],
    [L("kv_next_run"), w.next_run_at ? when(w.next_run_at) : "–"], [L("kv_poll"), w.poll_seconds ? w.poll_seconds + " s" : "–"],
    [L("kv_failures"), w.consecutive_failures ?? "–"], [L("kv_last_error"), w.last_error || L("none_word")],
    [L("kv_database"), w.database_error || L("in_sync")]]);
  kv($("kill-kv"), [[L("kv_engaged"), ks.engaged ? h("span", "bad", L("yes_by", { who: V(ks.source || "?") })) : h("span", "ok", L("no"))],
    [L("kv_reason"), ks.reason || "–"], [L("kv_last_trip"), kr.tripped_by ? V(kr.tripped_by) + " (" + (kr.reason || "") + ")" : L("never")],
    [L("kv_within"), kr.latency_ms !== undefined && kr.latency_ms !== null ? kr.latency_ms + " ms" : "–"],
    [L("kv_cancelled"), kr.cancelled_queued ? kr.cancelled_queued.length : "–"]]);
}

// The approval slip and its buttons, the same on Overview and on the bell card. The slip is a short list
// built by code from structured fields (who, which Gmail conversation, what time, the limits); the buttons
// send the words of the API: BOOK opens a task, ALWAYS adds a key, IGNORE says no, NEVER adds a Never key.
function buttonLabel(o, q) { return o === "ALWAYS" ? L("b_ALWAYS", { who: q.name || nameOf(q.sender) }) : I18N["b_" + o] ? L("b_" + o) : o; }
function aboutLine(q) { return q.about || ""; }  // "Steward question Q-…: subject"
function slipList(q) {
  const s = q.slip, dl = h("dl", "kv slip");
  if (!s) return h("div", "card-work slip", aboutLine(q));
  const n = q.exchanged || 0;
  kv(dl, [[L("sl_with"), (q.name ? q.name + " <" + s.with + ">" : s.with) + (n ? (n === 1 ? L("slip_1_email") : L("slip_n_emails", { n })) : "")],
    [L("sl_reply"), L("sl_reply_v", { to: s.with })], [L("sl_does"), V(s.do)],
    ...(s.asked_for ? [[L("sl_asked"), askedFor(s.asked_for)]] : []),
    [L("sl_limits"), L("sl_limits_v", { rounds: s.rounds, days: s.days })], [L("sl_never"), V(s.never)],
    ...(q.why ? [[L("sl_why"), whyLine(q.why)]] : [])]);
  return dl;
}
// "Thu Dec 10, 10 AM": the time asked for, as the server wrote it in the owner's time zone.
function askedFor(text) { return text || ""; }
function answerButtons(q, foot, done) {
  for (const o of q.options || []) {
    const b = h("button", "btn btn-small" + (o === "BOOK" ? " btn-primary" : ""), buttonLabel(o, q));
    b.title = o + (I18N["h_" + o] ? ": " + L("h_" + o) : "");
    b.dataset.answer = o;
    b.onclick = () => done(b, o);
    foot.append(b);
  }
}
function questionCard(q) {
  const card = h("div", "card",
    h("div", "card-head", h("div", "", h("div", "card-id", L("steward_asks")), h("div", "card-sub", q.qid + L("asked_at", { when: when(q.asked_at) })
      + (q.sender ? L("about_sender", { who: q.sender }) : ""))), badge(L("question"), "amber")),
    slipList(q));
  const foot = h("div", "card-foot");
  answerButtons(q, foot, (b, o) => act(b, "POST", "/api/v1/questions/" + encodeURIComponent(q.qid) + "/answer", { answer: o },
    () => clear(foot, h("span", "ok", L("answered_line", { o })))));
  foot.append(h("span", "muted", L("or_reply")));
  card.append(foot);
  return card;
}

// ---- keys: what Steward may do without asking, the tasks you approved, and the permits it used

function keyRow(k) {
  const off = h("button", "btn btn-small", L("turn_off"));
  if (k.source === ".env") { off.disabled = true; off.title = L("env_title"); }
  else off.onclick = () => act(off, "POST", "/api/v1/keys/off", { who: k.who }, refresh);
  return h("tr", "", h("td", "", k.who), h("td", "", k.until ? L("until_d", { d: k.until }) : L("no_end")),
    h("td", "", k.state === "on" ? h("span", "ok", V("on")) : h("span", "muted", V(k.state || "off"))),
    h("td", "muted", k.source || "keys.md"), h("td", "", k.state === "on" ? off : ""));
}
function taskCard(t) {
  const steps = (t.log || []).map((l) => (l.at || "").slice(5, 16).replace("T", " ") + "  " + toolName(l.tool) + " " + (l.to || "")
    + (l.round ? L("round_n", { n: l.round }) : "") + " · " + V(l.status) + (l.why ? ": " + reasonPart(l.why)[0] : ""));
  const stop = h("button", "btn btn-small btn-stop", L("stop_task"));
  stop.onclick = () => act(stop, "POST", "/api/v1/tasks/" + encodeURIComponent(t.id) + "/stop", undefined, refresh);
  return h("div", "card",
    h("div", "card-head", h("div", "", h("div", "card-id", taskGoal(t)), h("div", "card-sub", L("task_sub", { id: t.id, opened: when(t.opened_at),
      ends: (t.expires_at || "").slice(0, 10) || "–", permit: t.permit || "–" }))),
      badge(t.status, t.status === "active" ? "green" : "grey")),
    h("div", "card-work", L("task_work", { who: t.counterpart, n: t.max_rounds })),
    steps.length ? list(steps, "steps") : empty(L("no_step")),
    t.status === "active" ? h("div", "card-foot", stop) : null);
}
async function renderKeys() {
  const k = await api("GET", "/api/v1/keys"), tot = k.totals || {};
  stats($("keys-stats"), [[L("k_sent"), tot.sent_for_you, "green"], [L("k_asked"), tot.asked_you, "amber"],
    [L("k_stopped"), tot.stopped, "red"], [L("k_undid"), tot.you_undid, "grey"]]);
  const sep = ", ";
  clear($("keys-baseline"), list([L("no_key_needed", { list: (k.baseline || []).map(toolName).join(sep) }),
    L("key_needed", { list: (k.needs_key || []).map(toolName).join(sep) })]));
  const body = $("keys-table").querySelector("tbody");
  clear(body, ...(k.keys || []).map(keyRow));
  if (!(k.keys || []).length) body.append(h("tr", "", h("td", "muted", L("no_keys"))));
  clear($("keys-never"), (k.never || []).length ? list(k.never.map((n) => n.who)) : empty(L("no_never")));
  clear($("keys-problems"), ...(k.problems || []).map((p) => h("div", "bad", L("keys_problem", { p }))));
  $("tasks-count").textContent = (k.tasks || []).filter((t) => t.status === "active").length;
  clear($("keys-tasks"), ...((k.tasks || []).length ? k.tasks.map(taskCard) : [empty(L("no_tasks"))]));
  const pb = $("keys-permits").querySelector("tbody");
  clear(pb, ...(k.permits || []).map((p) => h("tr", "", h("td", "", p.id), h("td", "", V(p.answer || "")),
    h("td", "", V(p.status || "")), h("td", "muted", when(p.at)))));
  if (!(k.permits || []).length) pb.append(h("tr", "", h("td", "muted", L("no_permits"))));
}

// ---- mail

function mailCard(e) {
  const card = h("div", "card pick" + (state.mailPick === e.email_id ? " on" : ""),
    h("div", "card-head", h("div", "", h("div", "card-id", opener(e.subject || L("no_subject"), state.mailPick === e.email_id)),
      h("div", "card-sub", (e.from_name ? e.from_name + " <" + e.sender + ">" : e.sender) + " · " + when(e.date || e.ts))), lane(e.lane)),
    h("div", "card-work", e.note ? noteNode(e.note) : said(reasonList((e.reasons || []).join("; ")))));
  const foot = h("div", "card-foot", badge(e.outcome, OUTCOMES[e.outcome]));
  const seen = new Set();
  for (const a of e.actions || []) {
    if (a.tool === "mark_processed" || seen.has(a.tool + a.status)) continue;
    seen.add(a.tool + a.status);
    foot.append(h("span", "chip " + (a.status === "done" ? "done" : "bad"), toolName(a.tool) + (a.status === "done" ? "" : " · " + V(a.status))));
  }
  for (const r of e.blocked || []) foot.append(h("span", "chip bad", L("blocked_r", { r: "" }), reasonNode(r)));
  if ((e.hard || []).length) foot.append(h("span", "chip bad", L("red_flags", { n: e.hard.length })));
  card.append(foot);
  return card;
}

async function renderMail() {
  const q = $("mail-q").value.trim(), l = $("mail-lane").value, o = $("mail-outcome").value;
  const data = await api("GET", "/api/v1/emails?limit=300" + (l ? "&lane=" + l : "") + (q ? "&q=" + encodeURIComponent(q) : ""));
  fillSelect($("mail-lane"), Object.keys(LANES), (k) => V(LANES[k][0]));
  fillSelect($("mail-outcome"), Object.keys(OUTCOMES), (k) => V(k));
  const rows = data.emails.filter((e) => !o || e.outcome === o);
  $("mail-count").textContent = L("n_emails", { n: rows.length });
  const box = clear($("mail-list"));
  if (!rows.length) box.append(empty(L("no_emails")));
  for (const e of rows) {
    const card = mailCard(e);
    card.onclick = () => { state.mailPick = e.email_id; refresh(); };
    box.append(card);
  }
  if (!state.mailPick && rows.length) state.mailPick = rows[0].email_id;
  if (state.mailPick) await renderMailDetail(state.mailPick);
}

function fillSelect(sel, keys, label) {
  if (sel.options && sel.options.length > 1 && sel.dataset.lang === lang) return;
  const keep = sel.value, all = h("option", "", L("all"));
  all.value = "";
  clear(sel, all);
  for (const k of keys) { const opt = h("option", "", label(k)); opt.value = k; sel.append(opt); }
  sel.value = keep;
  sel.dataset.lang = lang;
}

async function renderMailDetail(id) {
  const box = $("mail-detail");
  let d;
  try { d = await api("GET", "/api/v1/emails/" + encodeURIComponent(id)); }
  catch { if (id === state.mailPick) clear(box, empty(L("gone"))); return; }
  if (id !== state.mailPick) return;  // another email was picked meanwhile
  const e = d.email, m = d.message;
  const dl = h("dl", "kv");
  kv(dl, [[L("kv_from"), (m.from_name ? m.from_name + " " : "") + "<" + m.from_addr + ">"], [L("kv_to"), (m.to || []).join(", ")],
    [L("kv_reply_to"), (m.reply_to || []).join(", ") || "–"], [L("kv_date"), when(m.date)], [L("kv_lane"), lane(e.lane)],
    [L("kv_outcome"), badge(e.outcome, OUTCOMES[e.outcome])], [L("kv_model"), e.model ? e.model + (e.cost_usd ? ", $" + e.cost_usd.toFixed(4) : "") : "–"],
    [L("kv_read_in"), e.run_id + (d.seen > 1 ? L("seen_n", { n: d.seen }) : "")]]);
  const parts = [h("div", "card-head", h("h2", "card-id", m.subject || L("no_subject")), lane(e.lane)), dl];
  parts.push(h("h3", "", L("what_did")), h("p", "card-work", e.note ? noteNode(e.note) : "–"));
  const plan = await api("GET", "/api/v1/plan-suggestions?email_id=" + encodeURIComponent(id)).catch(() => ({ suggestions: [] }));
  if (id !== state.mailPick) return;
  for (const p of plan.suggestions || []) parts.push(...planCard(p));
  if ((e.reasons || []).length) parts.push(h("h3", "", L("why_h")), list(e.reasons.map(reasonNode), "reasons"));
  if ((e.hard || []).length) parts.push(h("h3", "", L("red_h")), list(e.hard.map(reasonNode), "reasons hard"));
  if ((e.soft || []).length) parts.push(h("h3", "", L("weak_h")), list(e.soft.map(reasonNode), "reasons"));
  if ((m.attachments || []).length || (m.links || []).length)
    parts.push(h("h3", "", L("attach_h")), list([...(m.attachments || []).map((a) => typeof a === "string" ? a : a.name || JSON.stringify(a)),
      ...(m.links || []).map(String)], "reasons"));
  parts.push(h("h3", "", L("body_h")), h("div", "mailbody", m.body_text || ""));
  const ol = h("ol", "timeline"); ol.tabIndex = 0;  // it scrolls: the keyboard can reach it
  timeline(ol, d.events, false);
  parts.push(h("h3", "", L("steps_h")), ol);
  clear(box, ...parts);
}
// A Plan Calendar suggestion for this email (steward/planlink.py): its blocks, and one button that adds them.
function planCard(p) {
  // The times are the owner's own clock as written ("2026-12-01T10:00:00-08:00"): show that day and time as is.
  const day = (iso) => new Date(String(iso).slice(0, 10) + "T12:00:00Z").toLocaleDateString(LOCALE(),
    { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
  const at = (b) => day(b.start) + ", " + String(b.start).slice(11, 16) + "–" + String(b.end).slice(11, 16);
  const out = [h("h3", "", L("plan_h")), list((p.blocks || []).map((b) => b.title + ": " + at(b)), "reasons")];
  if (p.status === "added") out.push(h("p", "card-work", L("plan_added", { n: (p.added || []).length, m: (p.blocks || []).length })
    + (p.detail ? " " + p.detail : "")));
  else if (p.waiting) out.push(h("p", "card-work", L("plan_wait")));
  else {
    const add = h("button", "btn btn-small", L("plan_add"));
    add.onclick = () => act(add, "POST", "/api/v1/plan-suggestions/" + encodeURIComponent(p.id) + "/add", undefined,
      () => { add.replaceWith(h("span", "muted", L("plan_wait"))); });
    out.push(h("p", "muted", L("plan_lede") + (p.detail ? " " + p.detail : "")), add);
  }
  return out;
}
function list(items, cls) { const ul = h("ul", cls); for (const i of items) ul.append(h("li", "", i)); return ul; }

// ---- meetings

// What dragging the meeting on "Your week" does, without a drag: move it to another weekday, or cancel it.
function changeMeeting(c, today) {
  const first = h("option", "", L("change_meeting")), sel = h("select", "slot-change", first);
  first.value = "";
  sel.setAttribute("aria-label", L("change_meeting") + " " + (c.title || c.with || ""));
  for (let i = 0, n = 0; n < 10 && i < 20; i++) {
    const day = addDays(today, i), at = new Date(day + "T12:00:00Z");
    if (at.getUTCDay() % 6 === 0) continue;
    n += 1;
    if (day === String(c.start).slice(0, 10)) continue;
    const o = h("option", "", L("move_to", { day: at.toLocaleDateString(LOCALE(), { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" }) }));
    o.value = day;
    sel.append(o);
  }
  const off = h("option", "", L("cancel_meeting"));
  off.value = "cancel";
  sel.append(off);
  sel.onchange = () => {
    const to = sel.value, said = sel.options[sel.selectedIndex].textContent;
    if (!to || !confirm(said + ": " + (c.title || c.with || "") + "?")) { sel.value = ""; return; }
    sel.blur();  // done with the list: the answer may redraw it
    act(sel, "POST", "/api/v1/calendar/" + encodeURIComponent(c.event_id) + (to === "cancel" ? "/cancel" : "/move"), to === "cancel" ? undefined : { day: to });
  };
  return sel;
}

async function renderMeetings() {
  if (document.activeElement && document.activeElement.className === "slot-change") return;  // a list being used is not redrawn
  const [cal, negs] = await Promise.all([api("GET", "/api/v1/calendar"), api("GET", "/api/v1/negotiations")]);
  if (state.weekAuto && cal.calendar.length) {  // first look: open on the week of the booking nearest to now
    state.weekAuto = false;
    const near = cal.calendar.reduce((a, c) => Math.abs(new Date(c.start) - Date.now()) < Math.abs(new Date(a.start) - Date.now()) ? c : a);
    state.weekStart = startOfWeek(new Date(near.start));
  }
  const start = state.weekStart, end = new Date(start); end.setDate(end.getDate() + 7);
  $("cal-range").textContent = start.toLocaleDateString(LOCALE(), { month: "short", day: "numeric" }) + " – "
    + new Date(end - 1).toLocaleDateString(LOCALE(), { month: "short", day: "numeric" });
  const week = clear($("cal-week"));
  const today = new Date().toDateString(), now = new Date(cal.today + "T00:00:00");  // the server's today: a sandbox pins its clock
  for (let i = 0; i < 7; i++) {
    const day = new Date(start); day.setDate(day.getDate() + i);
    const col = h("div", "day" + (day.toDateString() === today ? " today" : ""),
      h("div", "day-h", day.toLocaleDateString(LOCALE(), { weekday: "short", month: "short", day: "numeric" })));
    const items = cal.calendar.filter((c) => new Date(c.start).toDateString() === day.toDateString());
    for (const c of items) {
      const off = c.kind === "meeting" && c.state && c.state !== "active";
      col.append(h("div", "slot " + c.kind + (off ? " off" : ""),
        h("b", "", new Date(c.start).toLocaleTimeString(LOCALE(), { hour: "numeric", minute: "2-digit" }) + " – "
          + new Date(c.end).toLocaleTimeString(LOCALE(), { hour: "numeric", minute: "2-digit" })),
        c.title || "", h("div", "", (c.kind === "hold" ? L("held_for") : L("with_w")) + (c.with || "?") + (off ? " (" + V(c.state) + ")" : "")),
        c.kind === "meeting" && !off && c.event_id && new Date(c.start) > now ? changeMeeting(c, cal.today) : null));
    }
    if (!items.length) col.append(empty(L("no_meetings_day")));
    week.append(col);
  }
  const box = clear($("negotiations"));
  $("neg-count").textContent = negs.negotiations.length;
  if (!negs.negotiations.length) box.append(empty(L("no_negs")));
  const tones = { confirmed: "green", closed: "grey", held: "amber", proposed: "amber", new: "blue", declined: "red", expired: "grey", cancelled: "grey" };
  for (const n of negs.negotiations) {
    const offers = (n.offers || []).map((o) => when(typeof o === "string" ? o : o.start));
    const holds = (n.holds || []).map((o) => when(o.start));
    const dl = h("dl", "kv");
    const sep = ", ";
    kv(dl, [[L("kv_round"), n.round], [L("kv_offered"), offers.join(sep) || "–"], [L("kv_holding"), holds.join(sep) || L("none_word")],
      [L("kv_booked"), n.confirmed_start ? when(n.confirmed_start) : "–"], [L("kv_outcome"), n.outcome ? V(n.outcome) : "–"], [L("kv_updated"), when(n.updated_at)]]);
    const open = opener(n.subject || n.nid, false);
    const card = h("div", "card pick", h("div", "card-head", h("div", "", h("div", "card-id", open), h("div", "card-sub", n.sender + " · " + n.nid)),
      badge(n.state, tones[n.state])), dl);
    const hist = h("ol", "timeline"); hist.hidden = true;
    card.append(hist);
    card.onclick = async () => {
      if (!hist.hidden) { hist.hidden = true; open.setAttribute("aria-expanded", "false"); return; }
      const one = await api("GET", "/api/v1/negotiations/" + encodeURIComponent(n.nid));
      clear(hist);
      for (const step of one.negotiation.history || []) {
        hist.append(h("li", "", h("span", "t", clock(step.at)), h("span", "k", V(step.state)),
          h("span", "s", [step.event ? V(step.event) : "", step.round !== undefined ? L("round_w", { n: step.round }) : "", step.start ? when(step.start) : "",
            step.outcome ? V(step.outcome) : "", step.reason ? reasonPart(step.reason)[0] : ""].filter(Boolean).join(" · "))));
      }
      hist.hidden = false;
      open.setAttribute("aria-expanded", "true");
    };
    box.append(card);
  }
}

// ---- safety

async function renderSafety() {
  const s = await api("GET", "/api/v1/safety");
  const ks = s.kill_switch;
  kv($("safety-kill"), [[L("kv_engaged"), ks.engaged ? h("span", "bad", L("yes")) : h("span", "ok", L("no"))], [L("kv_by"), ks.source ? V(ks.source) : "–"],
    [L("kv_reason"), ks.reason || "–"], [L("kv_since"), ks.at ? when(ks.at) : "–"]]);
  const rules = clear($("safety-rules"));
  const entries = Object.entries(s.blocks_by_rule || {});
  const top = Math.max(1, ...entries.map(([, n]) => n));
  if (!entries.length) rules.append(empty(L("no_blocks")));
  for (const [rule, n] of entries) {
    const bar = h("div", "bar"); bar.style.width = Math.round((n / top) * 100) + "%";
    rules.append(h("div", "bar-row", h("span", "", rule), h("div", "", bar), h("span", "num", n)));
  }
  $("safety-breakers-run").textContent = s.breakers_run ? L("in_run", { id: s.breakers_run }) : "";
  const tb = clear($("safety-breakers").tBodies[0]);
  for (const b of s.breakers) tb.append(h("tr", b.tripped ? "tripped" : "", h("td", "", V(b.name)), h("td", "", V(b.now) || "–"),
    h("td", "", V(b.limit)), h("td", "", b.tripped ? L("tripped_word") : "")));
  const rb = clear($("safety-reports").tBodies[0]);
  if (!s.kill_reports.length) rb.append(h("tr", "", h("td", "muted", L("no_stop"))));
  for (const r of s.kill_reports) rb.append(h("tr", "", h("td", "", when(r.at)), h("td", "", V(r.tripped_by)), h("td", "", r.reason || "–"),
    h("td", "num", r.latency_ms !== undefined && r.latency_ms !== null ? r.latency_ms + " ms" : "–"),
    h("td", "", (r.cancelled || []).length ? r.cancelled.join("; ") : L("none_word")), h("td", "num", (r.already_done || []).length)));
  $("held-count").textContent = s.held.length;
  const held = clear($("safety-held"));
  if (!s.held.length) held.append(empty(L("nothing_held")));
  for (const e of s.held) {
    const card = mailCard(e);
    card.onclick = () => { state.mailPick = e.email_id; location.hash = "#mail"; };
    held.append(card);
  }
  const ev = [...s.blocks, ...s.breaker_trips, ...s.stops].sort((a, b) => (a.ts < b.ts ? 1 : -1)).slice(0, 100);
  const eb = clear($("safety-events").tBodies[0]);
  if (!ev.length) eb.append(h("tr", "", h("td", "muted", L("no_events"))));
  for (const e of ev) eb.append(h("tr", "", h("td", "", when(e.ts)), h("td", "", e.type.replace("_", " ")), h("td", "", e.rule || "–"), h("td", "", e.summary || "")));
}

// ---- runs and audit

async function renderRuns() {
  const [runs, audit] = await Promise.all([api("GET", "/api/v1/runs?limit=500"), api("GET", "/api/v1/audit?limit=100")]);
  const all = $("runs-empty").checked;
  const shown = runs.runs.filter((r) => all || r.emails || r.blocked || (r.status && r.status !== "ok") || !r.ended_at);
  $("runs-count").textContent = L("runs_count", { n: shown.length, all: runs.runs.length });
  const tb = clear($("runs").tBodies[0]);
  if (!shown.length) tb.append(h("tr", "", h("td", "muted", L("no_runs"))));
  if (!state.runPick && shown.length) state.runPick = shown[0].run_id;
  for (const r of shown) {
    const chain = r.chain_ok === null ? h("span", "muted", r.status === "running" ? L("running") : "–")
      : r.chain_ok ? h("span", "ok", L("verified")) : h("span", "bad", L("broken"));
    const tr = h("tr", r.run_id === state.runPick ? "on" : "", h("td", "", opener(when(r.started_at), r.run_id === state.runPick)),
      h("td", "", badge(r.status || "running", { ok: "green", killed: "red", error: "red", cost_cap: "amber" }[r.status] || "blue")),
      h("td", "num", r.emails), h("td", "num", r.blocked), h("td", "num", "$" + Number(r.cost_usd || 0).toFixed(4)), h("td", "", chain));
    tr.onclick = () => { state.runPick = r.run_id; refresh(); };
    tb.append(tr);
  }
  if (state.runPick) {
    const pick = state.runPick, d = await api("GET", "/api/v1/runs/" + encodeURIComponent(pick) + "?limit=2000");
    if (pick !== state.runPick) return;  // another run was picked meanwhile
    const r = d.run, dl = h("dl", "kv");
    kv(dl, [[L("kv_run"), r.run_id], [L("kv_result"), V(r.status || "running")], [L("kv_started"), when(r.started_at)], [L("kv_ended"), when(r.ended_at)],
      [L("kv_mode"), (r.mode || "–") + " · " + (r.llm || "–")], [L("kv_emails"), r.emails], [L("kv_tokens"), L("tokens_line", { i: r.tokens_in ?? 0, o: r.tokens_out ?? 0 })],
      [L("kv_cost"), "$" + Number(r.cost_usd || 0).toFixed(6)], [L("kv_code"), r.decision_code ? r.decision_code.slice(0, 16) + "…" : "–"],
      [L("kv_chain"), r.chain_ok === null ? L("not_checked") : r.chain_ok ? h("span", "ok", L("chain_ok"))
        : h("span", "bad", L("chain_bad", { p: (r.chain_problems || []).join("; ") }))], [L("kv_trace"), r.trace_file]]);
    const ol = h("ol", "timeline"); ol.tabIndex = 0;  // it scrolls: the keyboard can reach it
    timeline(ol, d.events.filter((e) => e.type !== "tool_call"), false);
    clear($("run-detail"), h("h2", "card-title", L("run_timeline")), dl, h("h3", "", L("steps_n", { n: d.events.length })), ol);
  }
  const ab = clear($("audit").tBodies[0]);
  if (!audit.audit.length) ab.append(h("tr", "", h("td", "muted", L("no_audit"))));
  for (const a of audit.audit) {
    const res = (a.detail && a.detail.result) || {};
    ab.append(h("tr", "", h("td", "", when(a.at)), h("td", "", a.method + " " + a.path),
      h("td", a.status >= 400 ? "bad" : "ok", a.status), h("td", "", (res.error ? errText(res.error) : "") || res.message || (a.detail && a.detail.body && a.detail.body.answer) || "")));
  }
}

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

// ---- screens and refresh

const RENDER = { week: renderWeek, keys: renderKeys, overview: renderOverview, live: () => state.live.snapshot && renderLive(state.live.snapshot),
  mail: renderMail, meetings: renderMeetings, safety: renderSafety, runs: renderRuns };
// A screen is drawn anew every few seconds: the button the keyboard was on gets the focus back.
async function keepFocus(screen, draw) {
  const was = document.activeElement;
  const all = () => [...screen.querySelectorAll("button, a, select, input, summary")];
  const at = was && was !== document.body && screen.contains(was) ? all().indexOf(was) : -1, text = at < 0 ? "" : was.textContent;
  await draw();
  if (at < 0 || screen.contains(was)) return;
  const now = all(), same = now[at] && now[at].textContent === text ? now[at] : now.find((e) => e.textContent === text);
  if (same) same.focus({ preventScroll: true });
}
let busy = false, again = false;
async function refresh() {
  if (busy) { again = true; return; }  // a tab switched mid-render is drawn as soon as this one ends
  busy = true;
  try { await keepFocus($("screen-" + state.tab), RENDER[state.tab]); }
  catch (e) { console.warn("screen " + state.tab + ": " + e.message); }  // tried again on the next tick
  finally { busy = false; if (again) { again = false; refresh(); } }
}
let entered = 0;
function show(tab) {
  if (tab === "gmail") { openGmail(); tab = state.tab; }  // "#gmail" opens the Gmail dialog over the screen
  state.tab = TABS.includes(tab) ? tab : "week";
  for (const t of TABS) { $("screen-" + t).hidden = t !== state.tab; $("screen-" + t).classList.toggle("enter", t === state.tab); }
  // "enter" staggers the cards and rows in and draws the bars once; it comes off before the next refresh redraws them
  clearTimeout(entered);
  entered = setTimeout(() => $("screen-" + state.tab).classList.remove("enter"), 1600);
  for (const a of document.querySelectorAll(".tabs a")) {
    a.classList.toggle("on", a.dataset.tab === state.tab);
    if (a.dataset.tab !== state.tab) { a.removeAttribute("aria-current"); continue; }
    a.setAttribute("aria-current", "page");
    if (a.scrollIntoView) a.scrollIntoView({ block: "nearest", inline: "nearest" });  // on a phone the row of tabs scrolls
  }
  refresh();
}

// ---- Settings › AI service, the AI service form: Service, Address, Model, API key, System
// prompt prefix and one Check Connection & Save. The server sends a saved key back only as eight dots and
// its last four characters, and keeps the saved key when that masked value comes back unchanged.

const MODEL_NAMES = { "gemini-4-hydrogen": "Gemini 4 Hydrogen", "gemini-3.8-flash": "Gemini 3.8 Flash" };
const AI_FIELDS = { provider: "ai-provider", base_url: "ai-address", model: "ai-model", api_key: "ai-key", system_prefix: "ai-prefix" };
function modelName(m) { return m.provider === "mock" ? L("ai_rules") : MODEL_NAMES[m.model] || V(m.model); }
function fillAi(m) { for (const [k, id] of Object.entries(AI_FIELDS)) $(id).value = m[k] || ""; }
function collectAi() { const out = {}; for (const [k, id] of Object.entries(AI_FIELDS)) out[k] = $(id).value; return out; }
function showModel(m) {
  state.model = m;
  const on = m.provider !== "mock";
  $("model-dot").className = "model-dot" + (on ? (m.key_set ? " on" : " missing") : "");
  $("model-label").textContent = on ? L(m.key_set ? "model_btn_on" : "model_btn_missing", { name: modelName(m) }) : L("model_btn_rules");
  $("ai-env").hidden = !m.env_key;
  $("ai-env").textContent = m.env_key ? L("ai_env_key", { name: V(m.name) }) : "";
  $("ai-problem").hidden = !m.problem;
  $("ai-problem").textContent = m.problem ? V(m.problem) : "";
}
// The host and port of an address as typed ("" if it is not one): a saved key belongs to one service at one
// host and port, as the server keeps it ("host:port", the port written out even when it is the usual one).
function hostOf(address) {
  try { const u = new URL(String(address || "").trim()); return u.hostname.toLowerCase() + ":" + (u.port || (u.protocol === "https:" ? "443" : "80")); }
  catch (e) { return ""; }
}
// Answers can arrive out of order (the page's first load against a save a moment later): only the newest one is shown.
let modelSeq = 0;
async function loadModel() {
  const seq = ++modelSeq;
  try { const m = await api("GET", "/api/v1/model"); if (seq === modelSeq) showModel(m); return m; } catch (e) { return null; }
}
function aiResult(text, kind) { const r = $("ai-result"); r.textContent = text; r.className = "faint " + (kind || ""); }
function offerModels(models) {  // the service's own model list, offered on the Model field
  $("ai-models").replaceChildren(...(models || []).map((id) => { const o = document.createElement("option"); o.value = id; return o; }));
}
$("model-btn").onclick = async () => { aiResult(""); const m = await loadModel(); if (m) fillAi(m); $("model-dialog").showModal(); };
$("model-close").onclick = () => $("model-dialog").close();
$("model-dialog").addEventListener("close", () => { $("ai-key").value = ""; });
$("model-form").onsubmit = (e) => { e.preventDefault(); $("ai-check").click(); };
// A convenience: another service brings its usual address and model, unless you typed your own; going back
// to the saved service brings back what is saved. The key never moves with them: the field is emptied when
// the service changes, and the masked saved key when the address's host or port changes, so a key saved for one
// service is never sent to another (the server refuses it too).
$("ai-address").onchange = () => {
  const saved = state.model || {};
  if ($("ai-key").value.startsWith("•") && hostOf($("ai-address").value) !== hostOf(saved.base_url)) $("ai-key").value = "";
};
$("ai-provider").onchange = () => {
  aiResult("");
  const saved = state.model || {}, usual = saved.suggested || {}, p = $("ai-provider").value, next = usual[p] || {};
  if (p === "mock") { $("ai-key").value = saved.api_key || ""; return; }  // AI features off: the fields stay, the saved key is kept unused
  $("ai-key").value = "";
  for (const [name, id] of [["base_url", "ai-address"], ["model", "ai-model"]]) {
    const value = $(id).value, standard = !value || Object.values(usual).some((u) => (u[name] || "") === value);
    if (p === saved.provider) { if (standard) $(id).value = saved[name] || next[name] || ""; }
    else if (standard || value === saved[name]) $(id).value = next[name] || "";
  }
  if (p === saved.provider && hostOf($("ai-address").value) === hostOf(saved.base_url)) $("ai-key").value = saved.api_key || "";
};
$("ai-check").onclick = async () => {
  const b = $("ai-check"); b.disabled = true; aiResult(L("ai_checking"));
  try {
    const m = await api("POST", "/api/v1/model", collectAi());  // first save the form as it is
    modelSeq++;  // an older load still on its way must not paint over what was just saved
    showModel(m); fillAi(m);
    const r = await api("POST", "/api/v1/model/check");  // then one tiny request to the service
    if (r.off) { offerModels([]); aiResult(L("ai_ok_rules"), "ok"); }
    else if (!r.ok) {
      aiResult(L("ai_failed", { why: r.error || "no answer" }), "bad");
      if (r.error === m.problem) $("ai-problem").hidden = true;  // the result line has just said it: not twice
    }
    else {  // offer the service's model list
      let list = {};
      try { list = await api("GET", "/api/v1/model/models"); } catch (e) { list = {}; }
      const models = Array.isArray(list.models) ? list.models : [];
      offerModels(models);
      aiResult(L("ai_ok") + (models.length ? L("ai_models", { n: models.length }) : ""), "ok");
    }
    pollStatus();
  } catch (e) { aiResult(L("ai_failed", { why: errText(e) }), "bad"); }
  finally { b.disabled = false; }
};

$("stop").onclick = () => act($("stop"), "POST", "/api/v1/stop", { reason: "stop button" }, pollStatus);
$("resume").onclick = () => act($("resume"), "POST", "/api/v1/resume", undefined, pollStatus);
$("run-now").onclick = () => act($("run-now"), "POST", "/api/v1/runs", undefined, pollStatus);
$("cal-prev").onclick = () => { state.weekAuto = false; state.weekStart.setDate(state.weekStart.getDate() - 7); refresh(); };
$("cal-next").onclick = () => { state.weekAuto = false; state.weekStart.setDate(state.weekStart.getDate() + 7); refresh(); };
$("cal-today").onclick = () => { state.weekAuto = false; state.weekStart = startOfWeek(new Date()); refresh(); };
let typing;
$("mail-q").oninput = () => { clearTimeout(typing); typing = setTimeout(refresh, 250); };
$("mail-lane").onchange = $("mail-outcome").onchange = () => { state.mailPick = ""; refresh(); };
$("runs-empty").onchange = () => { state.runPick = ""; refresh(); };
$("skip").onclick = (e) => { e.preventDefault(); $("main").focus(); };  // "#" is the tabs' address here
window.addEventListener("hashchange", () => show(location.hash.slice(1)));
document.addEventListener("keydown", (e) => {  // Shift+S stops Steward from anywhere on the page
  if (e.key === "S" && e.shiftKey && !["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) $("stop").click();
});

// ---- Gmail: the round button in the header and its dialog
//
// The dialog takes the Google client file (POST /api/v1/gmail/client), starts the sign-in
// (POST /api/v1/gmail/connect; Google's consent page opens in the browser) and polls GET /api/v1/gmail
// until it ends. The server never sends the client secret or the token back.

const gmail = { now: null, timer: 0 };
function gmailStatus(text, kind) { const e = $("gmail-status"); e.textContent = text || ""; e.className = "faint ai-note " + (kind || ""); }
function showGmail(g) {
  const was = gmail.now, linked = !!(g.connected || g.token_saved), b = $("gmail-btn");
  gmail.now = g;
  const label = g.connected ? L("gm_connected", { who: V(g.address) }) : L("gm_connect");
  b.classList.toggle("on", !!g.connected);
  b.setAttribute("aria-label", label);
  b.title = label;
  $("gmail-link").classList.toggle("on", linked);
  if (was && !(was.connected || was.token_saved) && linked) { pop(b); pop($("gmail-link")); }
  $("gmail-disconnect").hidden = !linked;
  $("gmail-connect").disabled = !!g.busy || !g.has_client_file;
  $("gmail-drop").classList.toggle("has", !!g.has_client_file);
  $("gmail-drop-text").textContent = L(g.has_client_file ? "gm_file_ok" : "gm_drop");
  if (g.error) gmailStatus(V(g.error), "bad");
  else if (g.busy) gmailStatus(L("gm_waiting"));
  else if (g.mismatch && linked) gmailStatus(L("gm_other", { who: V(g.address) }), "bad");
  else if (g.token_saved && g.mock) gmailStatus(L("gm_restart"));
  else if (g.connected) gmailStatus(label, "ok");
  else gmailStatus(g.has_client_file ? L("gm_ready") : "");
  clearTimeout(gmail.timer);
  if (g.busy) gmail.timer = setTimeout(loadGmail, 1500);  // until the sign-in ends
}
async function loadGmail() {
  try { showGmail(await api("GET", "/api/v1/gmail")); } catch (e) { /* the header shows the server is gone */ }
}
function openGmail() {
  loadGmail();
  const d = $("gmail-dialog");
  if (d.showModal && !d.open) d.showModal();
}
const CLIENT_FILE_BYTES = 16 * 1024;  // Google's client file is a few hundred bytes; anything this big is not one
async function sendClientFile(file) {
  if (!file) return;
  let data;
  if (file.size > CLIENT_FILE_BYTES) { gmailStatus(L("gm_not_json"), "bad"); return; }  // not read at all
  try { data = JSON.parse(await file.text()); } catch (e) { gmailStatus(L("gm_not_json"), "bad"); return; }
  if (!data || typeof data !== "object" || Array.isArray(data)) { gmailStatus(L("gm_not_json"), "bad"); return; }
  try { showGmail(await api("POST", "/api/v1/gmail/client", data)); }
  catch (e) { gmailStatus(errText(e), "bad"); }
}
$("gmail-btn").onclick = openGmail;
$("gmail-close").onclick = () => $("gmail-dialog").close();
$("gmail-form").onsubmit = (e) => e.preventDefault();
$("gmail-file").onchange = () => { sendClientFile(($("gmail-file").files || [])[0]); $("gmail-file").value = ""; };
$("gmail-drop").addEventListener("dragover", (e) => { e.preventDefault(); $("gmail-drop").classList.add("over"); });
$("gmail-drop").addEventListener("dragleave", () => $("gmail-drop").classList.remove("over"));
$("gmail-drop").addEventListener("drop", (e) => {
  e.preventDefault();
  $("gmail-drop").classList.remove("over");
  sendClientFile(((e.dataTransfer || {}).files || [])[0]);
});
$("gmail-connect").onclick = async () => {
  $("gmail-connect").disabled = true;
  try { await api("POST", "/api/v1/gmail/connect"); } catch (e) { gmailStatus(errText(e), "bad"); }
  await loadGmail();
};
$("gmail-disconnect").onclick = async () => {
  try { showGmail(await api("POST", "/api/v1/gmail/disconnect")); } catch (e) { gmailStatus(errText(e), "bad"); }
};

// The page's own words, filled in once.
function applyLang() {
  if (document.documentElement) document.documentElement.lang = "en";
  for (const e of document.querySelectorAll("[data-i18n]")) e.textContent = L(e.dataset.i18n);
  for (const e of document.querySelectorAll("[data-i18n-ph]")) e.placeholder = L(e.dataset.i18nPh);
  for (const e of document.querySelectorAll("[data-i18n-title]")) e.title = L(e.dataset.i18nTitle);
  for (const e of document.querySelectorAll("[data-i18n-aria]")) e.setAttribute("aria-label", L(e.dataset.i18nAria));
  $("week-play").textContent = L(week.playing ? "pause" : "play");
  if (!state.status) $("worker-text").textContent = L("connecting");
  $("last-updated").textContent = L("last_updated") + (state.updatedAt ? state.updatedAt.toLocaleTimeString(LOCALE()) : "–");
}
applyLang();
show(location.hash.slice(1));
pollStatus(); pollLive(); loadModel(); loadGmail();
setInterval(pollStatus, 3000);
setInterval(pollLive, 1000);
setInterval(() => { if (state.tab !== "live") refresh(); }, 5000);
