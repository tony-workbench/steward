// Steward monitor, part 2 of 6 (see helpers.js): the page's own words.
"use strict";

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
  keys_book: "Book without asking",
  th_who: "Who", th_until: "Until", th_state: "State", th_from: "From",
  never_title: "Never", permits_title: "One-time permits",
  th_permit: "Permit", th_answer: "Answer", th_when: "When",
  tasks_title: "Tasks you approved",
  today: "Today", needs_you: "Needs you", worker: "Worker", kill_switch: "Kill switch",
  this_run: "This run", outbox_title: "Waiting to send",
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
  running: "running", watching: "watching only",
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
  error: "That did not work: {msg}. Reload the page and try again.",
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
