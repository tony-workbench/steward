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

  function reply(status, body) {
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }
  window.fetch = async function (input, opts) {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    const at = url.pathname.indexOf("/api/");
    if (at < 0) return realFetch(input, opts);
    const path = url.pathname.slice(at), method = String((opts && opts.method) || "GET").toUpperCase();
    if (method !== "GET") return reply(405, { error: "This demo is read-only: nothing was changed." });
    if (path === "/api/state") return reply(200, IDLE);
    const got = (await week).get || {};
    return path in got ? reply(200, got[path]) : reply(404, { error: "not part of the demo" });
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
    // On a phone the picture is wider than the screen (week-demo.css): start on the calendar, not the inbox.
    const stage = $("week-stage");
    if (stage && stage.scrollWidth > stage.clientWidth) stage.scrollLeft = 296;
  }

  window.addEventListener("load", () => {
    fit();
    if (typeof ResizeObserver === "function") new ResizeObserver(fit).observe(document.documentElement);
    finishWhenDrawn(50);
  });
})();
