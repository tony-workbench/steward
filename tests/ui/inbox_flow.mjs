// The approval inbox (ui/inbox.js) under Node against a live Steward server: it loads the page the
// server really serves, presses its buttons and checks which API calls they send and what the page
// then shows, in English (the only language). Run by tests/test_inbox_page.py; argv: inbox.js, base URL,
// and "full" (a question, a stopped email and a permission are waiting) or "empty".
import fs from "node:fs";
import vm from "node:vm";
import { El, Node } from "./dom.mjs";

const [, , js, base, mode] = process.argv;
const fail = (m) => { console.error("FAIL: " + m); process.exit(1); };
const ok = (c, m) => { if (!c) fail(m); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const html = await (await fetch(base + "/inbox?k=" + (process.env.STEWARD_PAGE_KEY || ""))).text();
const token = (html.match(/<meta name="steward-token" content="([^"]+)"/) || [])[1];
ok(token && token !== "__TOKEN__", "the page carries its token");
ok(/name="viewport"/.test(html), "the page is set up for a phone");
const ids = {};
for (const m of html.matchAll(/<(\w+)([^>]*)\sid="([\w-]+)"/g)) {
  const e = new El(m[1]); ids[m[3]] = e; if (/\shidden/.test(m[0])) e.hidden = true;
  const d = m[0].match(/data-tab="(\w+)"/); if (d) e.dataset.tab = d[1];
}
const calls = [];
let open = 0;  // requests the page still waits for
const document = {
  querySelector: (s) => (s.startsWith("meta") ? { content: token } : null),
  getElementById: (id) => ids[id] || null, createElement: (t) => new El(t),
};
const ctx = {
  document, location: { hash: "", search: "", pathname: "/inbox" }, history: { replaceState() {} }, Node, console, JSON, Promise, Object, String, Number, Array, Error, encodeURIComponent, Intl, Date, RegExp,
  setTimeout: (f, ms) => (ms > 1000 ? 0 : setTimeout(f, ms)), setInterval: () => 0, confirm: () => true,
  fetch: (path, o = {}) => { calls.push({ method: o.method || "GET", path, body: o.body ? JSON.parse(o.body) : undefined }); open += 1; return fetch(base + path, o).finally(() => { open -= 1; }); },
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(js, "utf8") + "\n;globalThis.inbox = { T, ready, load, render, data, errText, askedFor, factsList };", ctx);
const P = ctx.inbox;
await P.ready;
const text = (e) => e.textContent;
const btn = (root, pred) => root.all().filter((e) => e.tag === "button").find(pred);
const posts = () => calls.filter((c) => c.method === "POST");
// Until the page has had every answer it asked for, and no new request follows.
const settle = async () => { for (let quiet = 0, i = 0; quiet < 3 && i < 600; i++) { await sleep(25); quiet = open ? 0 : quiet + 1; } };

// Nothing on the page reads "null" or "undefined" (a real DOM writes a null child as the text "null").
const tabs = ["pending", "held", "grants", "week"];
function noJunk(lang) {
  for (const id of [...tabs, ...tabs.map((t) => "tab-" + t), "title"])
    ok(!/null|undefined|NaN|\[object /.test(text(ids[id])), `${lang}: #${id} shows no null/undefined: ${text(ids[id])}`);
  for (const t of tabs) ok(text(ids["tab-" + t]).startsWith(P.T.en["tab_" + t]), `${lang}: tab ${t} is labelled`);
}
// The page is in English only.
ok(Object.keys(P.T).join() === "en", "one language: English");

if (mode === "empty") {
  for (const lang of ["en"]) {
    P.render();
    for (const [panel, key] of [["pending", "empty_pending"], ["held", "empty_held"], ["grants", "empty_grants"], ["week", "empty_week"]]) {
      ok(text(ids[panel]) === P.T[lang][key], `${lang}: ${panel} explains why it is empty`);
      ok(P.T[lang][key].length > 20, `${lang}: ${panel}'s empty text says more than "nothing"`);
      ok(!/todo|lorem|xxx|placeholder/i.test(P.T[lang][key]), `${lang}: ${panel}'s empty text is no placeholder`);
      ids["tab-" + panel].click();
      ok(!ids[panel].hidden, `${lang}: the ${panel} tab opens its panel`);
    }
    noJunk(lang);
    for (const t of tabs) ok(text(ids["tab-" + t]) === P.T[lang]["tab_" + t], `${lang}: an empty tab shows its name only: ${text(ids["tab-" + t])}`);
  }
  ok(posts().length === 0, "an empty page sends nothing");
  console.log("OK empty");
  process.exit(0);
}

if (mode === "offer") {  // the offer after three approvals in a row, answered with one tap
  for (const lang of ["en"]) {
    P.render();
    const o = ids.pending.all().find((e) => e.dataset && e.dataset.offer);
    ok(o, lang + ": the offer waits with the questions");
    ok(text(o).includes(P.T[lang].offer_title) && text(o).includes("ana@fabrikam.example") && text(o).includes("3"),
      lang + ": it says who and how many times: " + text(o));
    ok(text(o).includes(P.T[lang].offer_note), lang + ": it says only a yes changes anything");
  }
  const o = ids.pending.all().find((e) => e.dataset && e.dataset.offer);
  btn(o, (b) => b.dataset.offerAnswer === "yes").click(); await settle();
  ok(posts().at(-1).path === `/api/v1/offers/${o.dataset.offer}/answer` && posts().at(-1).body.answer === "yes", "Yes calls the API");
  const again = ids.pending.all().find((e) => e.dataset && e.dataset.offer === o.dataset.offer);
  ok(btn(again, () => true).disabled && text(again).includes(P.T.en.offer_waiting), "after Yes it shows the answer is saved");
  console.log("OK offer");
  process.exit(0);
}

if (mode === "noticed") {  // What Steward noticed: starting keys from the Sent mail, with the counts as evidence
  P.render();
  const box = ids.pending.all().find((e) => e.tag === "section" && e.classList.contains("noticed"));
  ok(box, "the noticed offers sit together under Waiting");
  ok(box.all().some((e) => e.tag === "h2" && text(e) === P.T.en.noticed_title), "under the heading: " + P.T.en.noticed_title);
  const cards = box.all().filter((e) => e.dataset && e.dataset.offer);
  ok(cards.length >= 1 && cards.length <= 3, "at most three: " + cards.length);
  const ana = cards.find((c) => text(c).includes("ana@fabrikam.example"));
  ok(ana && text(ana).includes("You wrote to them 6 times in 30 days.") && text(ana).includes("Book their meetings without asking?"),
    "the count is the evidence: " + (ana && text(ana)));
  ok(text(ana).split("ana@fabrikam.example").length === 2, "the address is said once, in the card's first line: " + text(ana));
  ok(!/null|undefined|NaN/.test(text(box)), "no null/undefined: " + text(box));
  const no = btn(ana, (b) => b.dataset.offerAnswer === "no");
  ok(text(no) === "No, keep asking" && text(btn(ana, (b) => b.dataset.offerAnswer === "yes")) === "Yes", "Yes and No, keep asking");
  no.click(); await settle();
  ok(posts().at(-1).path === `/api/v1/offers/${ana.dataset.offer}/answer` && posts().at(-1).body.answer === "no", "No, keep asking calls the API with no");
  const again = ids.pending.all().find((e) => e.dataset && e.dataset.offer === ana.dataset.offer);
  ok(btn(again, () => true).disabled && text(again).includes(P.T.en.offer_waiting), "after the answer it shows it is saved");
  console.log("OK noticed");
  process.exit(0);
}

// 1. Waiting: the slip, the evidence and one button per answer, each with its scope.
P.render();
const card = ids.pending.querySelector("article.card");
ok(card, "a question waits");
ok(ids.pending.kids[0] === card, "real questions come first under Waiting");
const t = text(card);
for (const want of ["sam@outside.example.org", "Coffee next week?",
  "What the email shows (", "Sender: ", "Domain: ", "SPF / DKIM / DMARC: pass / pass / pass", "“Always for this person” lasts"])
  ok(t.includes(want), "the card shows " + want);
const strip = card.querySelector("div.daystrip");
if (strip) {  // the day strip shows the asked-for time and the calendar, so the slip does not say them again
  ok(!t.includes("They asked for") && !t.includes("Your calendar"), "with a day strip the slip does not repeat the time: " + t);
  ok(/^\w{3} \w{3} \d+ on your calendar$/.test(text(strip.kids[0])), "the strip is titled with its date: " + text(strip.kids[0]));
  const sr = strip.querySelector("p.sr-only");
  ok(sr && /: (busy .+|nothing else booked); \d.* is /.test(text(sr)), "screen readers get the day as one sentence: " + (sr && text(sr)));
  ok(["daybar", "dayaxis", "daylegend"].every((c) => strip.querySelector("div." + c).getAttribute("aria-hidden") === "true"), "the bar itself is hidden from them");
  ctx.STEWARD_NO_DATES = true;  // what the sample site's stand-in sets: the weekday stays, the date and the hours go
  P.render();
  const bare = text(ids.pending.querySelector("article.card").querySelector("div.daystrip"));
  ok(/^\w+day on your calendar/.test(bare) && !/\d|AM|PM|null/.test(bare), "without dates the strip has no date, hour or stray text: " + bare);
  delete ctx.STEWARD_NO_DATES;
  P.render();
} else for (const want of ["They asked for", "Your calendar"]) ok(t.includes(want), "without a day strip the slip shows " + want);
const factsBox = card.querySelector("details.facts-box");
ok(factsBox && !factsBox.open, "the evidence is folded away when nothing in it is red");
ok(P.factsList({ in_thread: false, reply_to_elsewhere: true }).open === true, "the evidence opens by itself when something in it is red");
ok(t.split("Coffee next week?").length === 2, "the subject is said once: " + t);
ok(!t.includes("It will never") && !t.includes("write to anyone else"), "the limit is drawn by the doors (Anyone else: locked), not written again in the slip: " + t);
ok(!/thread \S+\.eml|\.eml/.test(t), "no internal thread id on the card: " + t);
ok(!t.includes("Steward question Q-"), "the card does not show the question's id: " + t);
ok(!t.includes("Scope"), "the slip describes the request; each button says what it allows: " + t);
const answers = card.all().filter((e) => e.dataset.answer).map((e) => e.dataset.answer);
ok(JSON.stringify(answers) === JSON.stringify(["BOOK", "IGNORE", "ONCE", "ALWAYS", "PROPOSE", "NEVER"]), "one button per answer: " + answers);
const moreBox = card.querySelector("details.more");
ok(moreBox && !moreBox.open, "the other answers wait under More options");
ok(JSON.stringify(moreBox.all().filter((e) => e.dataset.answer).map((e) => e.dataset.answer)) === JSON.stringify(["ONCE", "ALWAYS", "PROPOSE", "NEVER"]),
  "in view: the main answer and Decline only");
ok(btn(card, (b) => b.dataset.answer === "BOOK").className.includes("primary"), "Approve this conversation is the main button");
ok(text(btn(card, (b) => b.dataset.answer === "ONCE")) === "Only this once",
  "ONCE says its name only; the sentence above the buttons says what it opens: " + text(btn(card, (b) => b.dataset.answer === "ONCE")));
// No button says the same thing twice: a label that names its reach stands alone; the others add the reach.
const said = (o) => text(btn(card, (b) => b.dataset.answer === o));
ok(said("BOOK") === "Approve this conversation", "BOOK names the conversation once: " + said("BOOK"));
ok(said("ALWAYS") === "Always for this person" && said("NEVER") === "Never this sender", "ALWAYS and NEVER say their names only");
ok(said("PROPOSE") === "Offer free times" + "this conversation", "PROPOSE adds how far it reaches: " + said("PROPOSE"));
ok(said("IGNORE") === "Decline" + "this email only", "Decline adds that it is for this email only: " + said("IGNORE"));
for (const o of answers) {
  const words = said(o).toLowerCase().match(/[a-z]+/g);
  ok(new Set(words).size === words.length, o + " repeats no word: " + said(o));
}
ok(text(ids["tab-pending"]).includes("1"), "the tab counts what waits");
noJunk("en");
const say = card.querySelector("p.say");
ok(say.getAttribute("aria-live") && /up to \d+ rounds over \d+ days/.test(text(say)), "the main answer's rounds and days are said once, above the buttons: " + text(say));
ok(card.all().filter((e) => e.dataset.answer).every((b) => !/rounds/.test(text(b))), "and not again under every button");
const doors = card.querySelectorAll("div.door").map((d) => d.getAttribute("aria-label"));
ok(JSON.stringify(doors) === JSON.stringify(["One reply: open", "This conversation: open", "All their emails: locked", "Anyone else: locked"]),
  "each door says its state to a screen reader: " + doors);
ok(ids["tab-pending"].getAttribute("aria-selected") === "true" && ids["tab-held"].getAttribute("aria-selected") === "false", "the open tab is marked selected");

// 2. Stopped: the reasons and Release, which sends one call and then shows Released.
ids["tab-held"].click();
ok(!ids.held.hidden && ids.pending.hidden, "the Stopped tab shows its panel");
const held = ids.held.querySelector("article.card");
ok(held && held.querySelector("ul.facts").kids.length > 0, "a stopped email shows why it was stopped");
const rel = btn(held, (b) => b.dataset.release);
const heldId = rel.dataset.release;
rel.click(); await settle();
const r = posts().at(-1);
ok(r.path === `/api/v1/held/${encodeURIComponent(heldId)}/release`, "Release calls the API: " + r.path);
ok(text(ids.toast).startsWith("Released"), "the page says what Release did");
const after = ids.held.all().find((e) => e.dataset.release === heldId);
ok(after.disabled && text(after) === "Released", "a released email is marked, not offered again");

// 5. Answer: a first tap only selects (the doors and the sentence change, nothing is sent); a second
// tap on the same answer sends exactly that answer.
ids["tab-pending"].click();
const before = posts().length;
const always = btn(ids.pending, (b) => b.dataset.answer === "ALWAYS");
always.click(); await sleep(50);
ok(posts().length === before, "a single tap sends nothing");
ok(/again to confirm/.test(text(always)), "the tapped answer asks for a second tap: " + text(always));
const say2 = ids.pending.querySelector("p.say");
ok(say2.getAttribute("aria-live") === "polite" && /until you revoke it/.test(text(say2)), "the selection is said in words: " + text(say2));
const once = btn(ids.pending, (b) => b.dataset.answer === "ONCE");
once.click(); await sleep(50);
ok(posts().length === before && !/again to confirm/.test(text(always)) && /again to confirm/.test(text(once)), "tapping another answer moves the selection");
once.click(); await settle();
ok(JSON.stringify(posts().at(-1).body) === JSON.stringify({ answer: "ONCE" }), "ONCE sends ONCE");
ok(posts().at(-1).path.endsWith("/answer"), "to the question's answer endpoint");

// 3. Permissions: each one in plain words, with Revoke; then Revoke all.
ids["tab-grants"].click();
const key = ids.grants.all().find((e) => e.dataset.grant === "key:ana@example.net");
ok(key && text(key).includes("Book meetings with ana@example.net"), "a key says what it allows and for whom");
ok(text(key).includes("all their emails") && text(key).includes("until 2099-12-31"), "a key says its scope and end");
btn(key, (b) => b.dataset.revoke).click(); await settle();
ok(posts().at(-1).path === "/api/v1/keys/off" && posts().at(-1).body.who === "ana@example.net", "Revoke calls the API");
const keyAfter = ids.grants.all().find((e) => e.dataset.grant === "key:ana@example.net");
ok(text(keyAfter).includes("off") && !btn(keyAfter, () => true), "a revoked key shows off, with no button");
const all = ids.grants.all().find((e) => e.attrs.id === "revoke-all");
ok(all, "Revoke all is there");
all.click(); await settle();
ok(posts().at(-1).path === "/api/v1/grants/revoke-all", "Revoke all calls the API");

// 4. This week: four numbers that add up to the emails.
ids["tab-week"].click();
const nums = ids.week.querySelectorAll("div.num").map((n) => Number(text(n.kids[0])));
ok(nums.length === 4, "four numbers");
ok(nums.reduce((a, b) => a + b, 0) === P.data.week.emails, "they add up to the emails handled");

// 6. English only: no language switch, no Chinese anywhere on the page.
const CJK = /[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]/;
ok(!ids.lang, "there is no language switch");
for (const t of ["pending", "held", "grants", "week"]) {
  ids["tab-" + t].click();
  ok(!CJK.test(text(ids[t])), "the " + t + " tab has no Chinese");
}
ok(P.errText(new Error("already released")) === "Could not do that: already released" || P.errText(new Error("already released")).endsWith("already released"),
  "a refusal from the API keeps its words: " + P.errText(new Error("already released")));
ok(P.askedFor("Thu Dec 10, 10 AM", "2026-12-10T10:00:00") === "Thu Dec 10, 10 AM", "the time asked for reads as the server wrote it");
ok(calls.every((c) => c.path.startsWith("/api/v1/")), "every call goes to the API");
console.log("OK full", posts().length, "changes");
