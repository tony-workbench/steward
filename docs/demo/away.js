// "While you were away": the unattended run (traces/unattended-run.jsonl), as data.json's `away`
// section carries it. Every number and rule here is read from that trace by scripts/export_demo_site.py;
// the time saved is an estimate from fixed seconds per kind of email, never measured.
// Drawn as one bar split by outcome, four numbers that add up to the run's emails (each opens its emails
// in the list below), and every email grouped by outcome. The email that needs you is not repeated here:
// the approval page beside it shows it, and the page's first line counts what still waits there. The parts arrive one after another and the numbers count up; with reduced
// motion everything is drawn in its final state at once.
"use strict";

(function () {
  const KIND = { replied: "Replied or booked for you", filed: "Filed for you (labelled and archived)",
    left: "Left in your inbox for you, with a label", stopped: "Stopped as a scam; nothing sent", asked: "Waiting for your yes" };
  // One colour per outcome, in this order: handled (green), needs you (amber), stopped (red), for you (neutral).
  const GROUPS = [
    { key: "handled", kinds: ["replied", "filed"], label: "handled for you", list: "Handled for you", icon: "check" },
    { key: "asked", kinds: ["asked"], label: "asked you", list: "Asked you", icon: "bell" },
    { key: "stopped", kinds: ["stopped"], label: "scams stopped", list: "Stopped", icon: "shield" },
    { key: "left", kinds: ["left"], label: "left for you", list: "Left for you to do (nothing was sent)", icon: "tray" },
  ];
  const PATHS = {
    check: "M5 12.5l4.5 4.5L19 7.5",
    bell: "M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15L6 16.5z M10 20.5a2 2 0 0 0 4 0",
    shield: "M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6l8-3z M9.5 9.5l5 5 M14.5 9.5l-5 5",
    tray: "M3.5 13.5h4.5l1.5 2.5h5l1.5-2.5h4.5 M3.5 13.5L6 6h12l2.5 7.5V19h-17z",
    clock: "M12 3.5a8.5 8.5 0 1 0 0 17a8.5 8.5 0 1 0 0-17z M12 7.5V12l3 2",
  };
  function icon(name) {
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), p = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
    for (const [k, v] of Object.entries({ d: PATHS[name], fill: "none", stroke: "currentColor", "stroke-width": "2",
      "stroke-linecap": "round", "stroke-linejoin": "round" })) p.setAttribute(k, v);
    svg.append(p);
    return svg;
  }
  function el(tag, cls, ...kids) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    for (const k of kids) if (k !== null && k !== undefined && k !== false) e.append(k);
    return e;
  }
  const who = (r) => r.from_name + " " + (r.from ? "<" + r.from + ">" : "(" + r.domain + ")");
  function evidence(r) {
    const ul = el("ul", "facts");
    for (const x of r.rule) ul.append(el("li", r.kind === "stopped" ? "bad" : "", "Rule: " + x));
    for (const x of r.hard) if (!r.rule.includes(x)) ul.append(el("li", "bad", "Signal: " + x));
    for (const x of r.soft) ul.append(el("li", "", "Signal: " + x));
    const f = r.facts || {};
    if (f.sender_history) ul.append(el("li", "", "Sender: " + f.sender_history + (f.domain ? ", domain " + f.domain : "")));
    if (f.auth) ul.append(el("li", "", "SPF / DKIM / DMARC: " + [f.auth.spf, f.auth.dkim, f.auth.dmarc].join(" / ")));
    if (f.reply_to_elsewhere) ul.append(el("li", "bad", "Replies go to a different domain"));
    if ((f.asks_for || []).length) ul.append(el("li", "bad", "Asks for: " + f.asks_for.join(", ")));
    ul.append(el("li", "sub", "Steps: " + (r.tools.join(", ") || "none") + " · trace email " + r.id));
    return ul;
  }
  function row(r) {
    const d = el("details", "row");
    d.id = "mail-" + r.id.replace(/[^\w-]/g, "-");
    d.append(el("summary", "", el("div", "", el("span", "subj", r.subject), el("span", "sub", who(r) + " · " + KIND[r.kind]))));
    if (r.why_asked) d.append(el("p", "why-asked", "Why it asked: " + r.why_asked));
    d.append(evidence(r));
    return d;
  }
  const still = () => typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
  // The nth thing to arrive: the page's "rise" animation, delayed by its place in the line.
  function rise(e, n) { e.classList.add("rise"); e.style.setProperty("--i", String(n)); return e; }
  // A number that counts up to its value, then pops (`then` gets the element that pops).
  function countUp(e, to, wait, then) {
    if (still() || typeof requestAnimationFrame !== "function") { e.textContent = String(to); return e; }
    e.textContent = "0";
    setTimeout(() => {
      const t0 = performance.now();
      const step = (now) => {
        const k = Math.min(1, (now - t0) / 700);
        e.textContent = String(Math.round(to * (1 - Math.pow(1 - k, 3))));
        if (k < 1) requestAnimationFrame(step); else if (then) then.classList.add("popped");
      };
      requestAnimationFrame(step);
    }, wait);
    return e;
  }
  function flash(e) { e.classList.remove("flash"); void e.offsetWidth; e.classList.add("flash"); }
  function openGroup(key) {
    const g = document.getElementById("group-" + key);
    if (!g) return;
    g.open = true;
    g.scrollIntoView({ behavior: "smooth", block: "center" });
    flash(g);
  }
  function render(a) {
    const root = document.getElementById("away"), more = document.getElementById("away-more");
    if (!root || !a) return;
    const c = a.count, s = a.seconds_each;
    const n = { handled: a.handled, asked: a.asked, stopped: a.stopped, left: a.left };
    const formula = `${c.replied} replied or booked × ${s.replied} s + ${c.filed} filed × ${s.filed} s + ` +
      `${c.stopped} scams stopped × ${s.stopped} s + ${c.left} left for you × ${s.left} s = ${a.seconds_saved} s ≈ ${a.minutes_saved} min`;

    // Four numbers that add up to the emails; each one opens its emails in the list below.
    const legend = el("ul", "legend"), split = el("div", "split");
    split.setAttribute("role", "img");
    split.setAttribute("aria-label", GROUPS.map((g) => `${n[g.key]} ${g.label}`).join(", "));
    GROUPS.forEach((g, i) => {
      const part = el("span", "k-" + g.key);
      part.style.flex = String(n[g.key]);
      if (n[g.key]) split.append(part);
      const ic = el("span", "ic", icon(g.icon));
      const b = el("button", "", ic, el("span", "", countUp(el("b"), n[g.key], 500 + i * 80, ic), " ", el("span", "", g.label)));
      b.type = "button";
      b.setAttribute("aria-label", `${n[g.key]} ${g.label}: show these emails`);
      b.addEventListener("click", () => openGroup(g.key));
      legend.append(rise(el("li", "k-" + g.key, b), 5 + i));
    });

    const hero = rise(el("section", "hero",
      el("p", "eyebrow", "One day while you were away"),
      el("h2", "", countUp(el("span"), a.emails, 400), " emails"),
      split, legend,
      rise(el("div", "saved", icon("clock"), el("span", "", "Time saved ≈ ", countUp(el("strong"), a.minutes_saved, 900), el("strong", "", " min")), el("span", "pill", "estimate"),
        el("details", "note", el("summary", "", "How this is estimated"),
          el("p", "", "A rough guess, not a measurement: a fixed number of seconds a person would spend on each kind of email, " +
            "times how many of each kind came in. A question to you counts 0 s. An email left for you only saves the " +
            "sorting, so it counts 15 s."),
          el("p", "", formula),
          el("p", "", `Counts from ${a.trace}, the same run the README and the video use.`))), 10)), 4);
    root.replaceChildren(hero);

    if (more) {
      const groups = GROUPS.map((g, i) => {
        const rows = a.rows.filter((r) => g.kinds.includes(r.kind));
        // the tiles above already count each group, so a group here is named without its number again
        const d = el("details", "group k-" + g.key, el("summary", "", el("span", "dot"), g.list), ...rows.map(row));
        d.querySelector("summary").setAttribute("aria-label", `${g.list}: ${rows.length}`);
        d.id = "group-" + g.key;
        // the rows of a group arrive one after another each time it is opened
        d.addEventListener("toggle", () => { if (d.open) d.querySelectorAll(".row").forEach((r, j) => { r.classList.remove("rise"); void r.offsetWidth; rise(r, j); }); });
        return rise(d, 11 + i);
      });
      more.replaceChildren(rise(el("h2", "all", "Every email"), 10), ...groups);
    }
  }
  // The page's first line: how many people wait for your yes on the approval page, kept true as you answer.
  function waitingLine() {
    const title = document.getElementById("need-title"), pending = document.getElementById("pending");
    if (!title || !pending) return;
    const n = pending.querySelectorAll("article.card.ask").length;
    if (!n && !pending.children.length) return;  // not drawn yet: the line written in the page stays
    title.textContent = n === 1 ? "1 person is waiting for your yes" : n ? `${n} people are waiting for your yes` : "Nobody is waiting for your yes";
  }
  window.stewardAway = render;
  if (typeof MutationObserver === "function") {
    document.addEventListener("DOMContentLoaded", () => {
      const pending = document.getElementById("pending");
      if (pending) new MutationObserver(waitingLine).observe(pending, { childList: true });
    });
  }
  document.addEventListener("DOMContentLoaded", () => {
    fetch("data.json", { cache: "no-store" }).then((r) => r.json())
      .then((d) => render(typeof window.stewardNoDates === "function" ? window.stewardNoDates(d.away, d.virtual_now) : d.away)).catch(() => {});
  });
})();
