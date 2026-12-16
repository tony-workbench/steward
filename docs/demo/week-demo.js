// The week picture's stand-in for the Steward server. week.html is the app's own page and app.js is
// the app's own script, both unchanged; app.js calls fetch("/api/v1/..."), and this file answers those
// calls in the browser from week.json, which scripts/export_demo_site.py captured after a real sandbox
// week (python -m steward simulate --week). Reading works as in the app: Replay, the scrubber and the
// speed. Nothing can be written: every POST is refused, so a dragged meeting goes back where it was.
// Nothing leaves the browser.
"use strict";

(function () {
  const realFetch = window.fetch.bind(window);
  const week = realFetch("week.json", { cache: "no-store" }).then((r) => r.json());
  // The newest run's live state (GET /api/state): no run is under way on a static page.
  const IDLE = { run_id: "", running: false, events: [], queue: [], breakers: [], totals: {} };

  // The sample pages show no calendar dates. In the text the run wrote, "Thu Dec 3, 11 AM" reads "Thu, 11 AM",
  // a date by itself ("due Dec 5") reads as its weekday, and "until 2026-12-30" is left out. Fields that are
  // only a date or a time stamp are kept as they are: the page's scripts read them.
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const MONTH = "(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\\.?";
  const DAY = "((?:Mon|Tues?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)(?:day)?)";
  const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  function noDates(x, year) {
    if (Array.isArray(x)) return x.map((v) => noDates(v, year));
    if (x && typeof x === "object") return Object.fromEntries(Object.entries(x).map(([k, v]) => [k, noDates(v, year)]));
    if (typeof x !== "string" || /^\d{4}-\d\d-\d\d(T[\d:.+Z-]*)?$/.test(x)) return x;
    return x.replace(new RegExp("\\b" + DAY + ",? " + MONTH + " \\d{1,2}(?:, \\d{4})?\\b", "g"), "$1")
      .replace(new RegExp("\\b" + MONTH + " (\\d{1,2})\\b", "g"), (all, m, d) => DAYS[new Date(Date.UTC(year, MONTHS.indexOf(m.slice(0, 3)), Number(d))).getUTCDay()] || all)
      .replace(/,? until \d{4}-\d\d-\d\d/g, "");
  }
  window.STEWARD_NO_DATES = true;  // app.js then names a day by its weekday only: "Mon", not "Mon 30"

  function reply(status, body) {
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }
  window.fetch = async function (input, opts) {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    const at = url.pathname.indexOf("/api/");
    if (at < 0) return realFetch(input, opts);
    const path = url.pathname.slice(at), method = String((opts && opts.method) || "GET").toUpperCase();
    if (method !== "GET") return reply(405, { error: "This sample week is read-only: nothing was changed." });
    if (path === "/api/state") return reply(200, IDLE);
    const got = (await week).get || {};
    const year = Number(String((got["/api/v1/calendar"] || {}).today || "").slice(0, 4)) || new Date().getFullYear();
    return path in got ? reply(200, noDates(got[path], year)) : reply(404, { error: "not part of the sample week" });
  };

  const $ = (id) => document.getElementById(id);

  // Inside the demo page the frame is as tall as the picture, so it never scrolls by itself.
  function fit() {
    let frame = null;
    try { frame = window.frameElement; } catch (e) { frame = null; }  // a page opened from a file may not ask
    if (frame) frame.style.height = Math.ceil(document.documentElement.getBoundingClientRect().height) + "px";
  }

  // The picture opens on the finished week (its last step, through the app's own scrubber), so nothing
  // is blank before a press; "Replay the week" plays it again from the first email.
  function finishWhenDrawn(tries) {
    const scrub = $("week-scrub"), drawn = document.querySelector("#week-stage svg") && Number(scrub.max) > 0;
    if (!drawn) { if (tries > 0) setTimeout(() => finishWhenDrawn(tries - 1), 200); return; }
    if ($("week-play").textContent === "Pause") return;  // already pressed
    scrub.value = scrub.max;
    scrub.dispatchEvent(new Event("input"));
  }

  window.addEventListener("load", () => {
    fit();
    if (typeof ResizeObserver === "function") new ResizeObserver(fit).observe(document.documentElement);
    finishWhenDrawn(50);
  });
})();
