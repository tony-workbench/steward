// Steward monitor, part 5 of 6 (see helpers.js): the two dialogs in the header, AI service and Gmail.
"use strict";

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
