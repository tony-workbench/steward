// Steward monitor, part 6 of 6 (see helpers.js): which screen shows, the timed refresh, the header's
// buttons, and the start.
"use strict";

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

// ---- the header's and the screens' own buttons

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
document.addEventListener("keydown", (e) => {  // Alt+Shift+S stops Steward from anywhere on the page
  if (e.code === "KeyS" && e.shiftKey && e.altKey) { e.preventDefault(); $("stop").click(); }
});

// ---- start

applyLang();
show(location.hash.slice(1));
pollStatus(); pollLive(); loadModel(); loadGmail();
setInterval(pollStatus, 3000);
setInterval(pollLive, 1000);
setInterval(() => { if (state.tab !== "live") refresh(); }, 5000);
