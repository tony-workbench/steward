// Steward monitor, part 3 of 6 (see helpers.js): the header and the screens other than "Your week".
"use strict";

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
