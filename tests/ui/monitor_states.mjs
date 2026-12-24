// Two parts of the monitor ("/", ui/app.js) on the real page code against a live server that
// tests/test_monitor_states.py sets up: the alert banner, and the Settings > AI service dialog.
// Usage:
//   node monitor_states.mjs APP_JS BASE_URL banner '{"has": [...], "once": [...], "shown": true}'
//     the banner shows each "has" text, each "once" text exactly one time, and is hidden or not as "shown" says
//   node monitor_states.mjs APP_JS BASE_URL settings '{"provider": "...", "base_url": "...", "model": "...", "api_key": "...", "system_prefix": "..."}'
//     opening the dialog fills the five fields from GET /api/v1/model (the key masked); closing clears the key
//   node monitor_states.mjs APP_JS BASE_URL check '{"form": {...}, "result": "...", "models": 2, "label": "..."}'
//     Check Connection & Save saves the form as it is, then checks, then (on success) asks for the model list
import { loadPage } from "./dom.mjs";

const [appJs, base, mode, raw] = process.argv.slice(2);
const want = JSON.parse(raw || "{}");
const failed = [];
function check(ok, what) { if (!ok) { failed.push(what); console.log("FAIL " + what); } }
const count = (text, part) => text.split(part).length - 1;

const p = await loadPage(appJs, base);

if (mode === "banner") {
  await p.pollStatus();
  const b = p.ids.banner, text = b.textContent;
  console.log("banner: " + text);
  check(b.hidden === !want.shown, `the banner is ${want.shown ? "shown" : "hidden"}`);
  for (const part of want.has || []) check(text.includes(part), "the banner says: " + part);
  for (const part of want.once || []) check(count(text, part) === 1, `the banner says once (not ${count(text, part)} times): ` + part);
  check(!/null|undefined|\[object /.test(text), "the banner shows no null/undefined");
} else if (mode === "settings" || mode === "check") {
  // The DOM stand-in has no <dialog> methods: a minimal stub, as a browser's would behave.
  const dlg = p.ids["model-dialog"];
  dlg.open = false;
  dlg.showModal = function () { this.open = true; };
  dlg.close = function () { if (!this.open) return; this.open = false; this.dispatch("close"); };
  const FIELDS = { provider: "ai-provider", base_url: "ai-address", model: "ai-model", api_key: "ai-key", system_prefix: "ai-prefix" };
  p.ids["ai-key"].value = "left over from before";
  await p.ids["model-btn"].onclick();
  check(dlg.open, "the AI service button opens the dialog");
  const gets = p.calls.filter((c) => c.method === "GET" && c.path === "/api/v1/model");
  check(gets.length >= 1, "opening the dialog asks GET /api/v1/model");
  if (mode === "settings") {
    for (const [name, id] of Object.entries(FIELDS)) check(p.ids[id].value === want[name], `${name} is ${want[name]}: ${p.ids[id].value}`);
    const key = p.ids["ai-key"].value;
    check(key.startsWith("•".repeat(8)) && key.length === 12, "the key is eight dots and four characters");
    check(p.ids["model-label"].textContent.includes("AI service"), "the button says AI service: " + p.ids["model-label"].textContent);
    // The key never moves to another service or host: the field is emptied, and comes back with the saved service.
    const savedAddress = p.ids["ai-address"].value;
    p.ids["ai-provider"].value = "gemini"; p.ids["ai-provider"].onchange();
    check(p.ids["ai-key"].value === "", "choosing another service empties the key field");
    p.ids["ai-provider"].value = want.provider; p.ids["ai-provider"].onchange();
    check(p.ids["ai-key"].value === key && p.ids["ai-address"].value === savedAddress, "going back to the saved service brings its address and masked key back");
    p.ids["ai-address"].value = "https://api.openai.example/v1"; p.ids["ai-address"].onchange();
    check(p.ids["ai-key"].value === "", "an address on another host empties the masked key");
    p.ids["ai-key"].value = key; p.ids["ai-address"].value = savedAddress.replace(/:\d+\//, ":1/"); p.ids["ai-address"].onchange();
    check(p.ids["ai-key"].value === "", "the same host on another port empties it too");
    p.ids["ai-key"].value = key; p.ids["ai-address"].value = savedAddress.replace("/v1", "/other/v1"); p.ids["ai-address"].onchange();
    check(p.ids["ai-key"].value === key, "another path on the same host keeps it");
    p.ids["model-close"].onclick();
    check(!dlg.open, "Done closes the dialog");
    check(p.ids["ai-key"].value === "", "closing the dialog clears the key field");
    check(!p.calls.some((c) => c.method === "POST"), "opening and closing the dialog saves nothing");
  } else {
    if (want.pick) {  // choosing a service brings its usual address and model, never a key
      p.ids["ai-provider"].value = want.pick.provider;
      p.ids["ai-provider"].onchange();
      check(p.ids["ai-address"].value === want.pick.base_url, `picking ${want.pick.provider} fills its address: ${p.ids["ai-address"].value}`);
      check(p.ids["ai-model"].value === want.pick.model, `picking ${want.pick.provider} fills its model: ${p.ids["ai-model"].value}`);
    }
    for (const [name, id] of Object.entries(FIELDS)) p.ids[id].value = want.form[name];
    const from = p.calls.length;
    await p.ids["ai-check"].onclick();
    const sent = p.calls.slice(from).filter((c) => c.path.startsWith("/api/v1/model")).map((c) => c.method + " " + c.path);
    const order = ["POST /api/v1/model", "POST /api/v1/model/check"].concat(want.models === undefined ? [] : ["GET /api/v1/model/models"]);
    check(JSON.stringify(sent) === JSON.stringify(order), "the button saves, then checks" + (want.models === undefined ? "" : ", then lists the models") + ": " + sent.join(", "));
    const saved = p.calls.slice(from).find((c) => c.method === "POST" && c.path === "/api/v1/model");
    check(JSON.stringify(saved && saved.body) === JSON.stringify(want.form), "the form is saved as it is: " + JSON.stringify(saved && saved.body));
    check(p.ids["ai-result"].textContent === want.result, `the result says "${want.result}": ${p.ids["ai-result"].textContent}`);
    check(p.ids["ai-models"].kids.length === (want.models || 0), `the Model field is offered ${want.models || 0} models: ${p.ids["ai-models"].kids.length}`);
    if (want.form.api_key) check(p.ids["ai-key"].value === "•".repeat(8) + want.form.api_key.slice(-4), "after the save the key field holds only the masked key");
    check(p.ids["model-label"].textContent === want.label, `the button says "${want.label}": ${p.ids["model-label"].textContent}`);
    check(p.ids["ai-check"].disabled === false, "the button can be pressed again");
  }
} else {
  check(false, "unknown mode " + mode);
}
check(p.alerts.length === 0, "no error popped up: " + p.alerts.join("; "));
console.log(failed.length ? `${failed.length} failed` : `all passed (${mode})`);
process.exit(failed.length ? 1 : 0);
