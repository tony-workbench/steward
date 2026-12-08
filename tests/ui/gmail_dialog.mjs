// The Gmail dialog of the monitor ("/", ui/app.js) on the real page code against a live server that
// tests/test_gmail_connect.py sets up with a made-up sign-in: a client file that is not JSON or is too
// big is refused before anything is sent, a good one is uploaded, a refused one shows the server's own
// sentence, Connect polls until the sign-in ends, and Disconnect forgets it.
// Usage: node gmail_dialog.mjs APP_JS BASE_URL '{"client": {...}, "signed_in_as": "..."}'
import { loadPage } from "./dom.mjs";

const [appJs, base, raw] = process.argv.slice(2);
const want = JSON.parse(raw);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const failed = [];
function check(ok, what) { console.log((ok ? "ok   " : "FAIL ") + what); if (!ok) failed.push(what); }
async function until(ok, ms = 10000) { const end = Date.now() + ms; while (Date.now() < end) { if (ok()) return true; await sleep(50); } return false; }

const p = await loadPage(appJs, base);
const id = (name) => p.ids[name], status = () => id("gmail-status").textContent;
const sent = (method, path) => p.calls.filter((c) => c.method === method && c.path === path);
const posts = () => p.calls.filter((c) => c.method === "POST");
// The DOM stand-in has no <dialog> methods: a minimal stub, as a browser's would behave.
const dlg = id("gmail-dialog");
dlg.open = false;
dlg.showModal = function () { this.open = true; };
dlg.close = function () { this.open = false; };
// A file as the browser gives it to the page: a size, and text() to read it.
function file(text, size) { const f = { size: size ?? text.length, read: 0, text: async () => { f.read++; return text; } }; return f; }
function choose(f) { id("gmail-file").files = [f]; id("gmail-file").onchange(); }

await sleep(300);
id("gmail-btn").onclick();
check(dlg.open && await until(() => sent("GET", "/api/v1/gmail").length >= 2), "the Gmail button opens the dialog and asks for the status");
await sleep(100);
check(id("gmail-connect").disabled && id("gmail-disconnect").hidden && id("gmail-drop-text").textContent === "Drop the Google client file" && status() === "",
  "with no client file, Connect is off and nothing is said");

const notJson = file("{not json");
choose(notJson);
check(await until(() => status() === "Not a Google client file") && notJson.read === 1 && !posts().length, "a file that is not JSON is refused and nothing is sent");
id("gmail-status").textContent = "";
const list = file("[1, 2]");
choose(list);
check(await until(() => status() === "Not a Google client file") && !posts().length, "JSON that is not an object is refused too");
id("gmail-status").textContent = "";
const big = file(JSON.stringify(want.client), 16 * 1024 + 1);
choose(big);
check(await until(() => status() === "Not a Google client file") && big.read === 0 && !posts().length, "a file over 16 KB is refused without being read");

choose(file(JSON.stringify({ web: want.client.installed })));
check(await until(() => /Web application/.test(status())) && !/fetch/i.test(status()), "a refused upload shows the server's own sentence: " + status());
check(id("gmail-connect").disabled, "Connect stays off");

choose(file(JSON.stringify(want.client), 16 * 1024));
check(await until(() => status() === "Ready"), "a good client file is uploaded and the dialog says Ready");
const upload = sent("POST", "/api/v1/gmail/client").pop();
check(JSON.stringify(upload.body) === JSON.stringify(want.client), "the file is sent as it is");
check(!id("gmail-connect").disabled && id("gmail-drop-text").textContent === "Client file saved" && id("gmail-drop").classList.contains("has") && id("gmail-disconnect").hidden,
  "Connect is on, the drop area says the file is saved, and there is nothing to disconnect yet");
check(id("gmail-file").value === "", "the file field is emptied, so the same file can be chosen again");

const before = sent("GET", "/api/v1/gmail").length;
id("gmail-connect").onclick();
check(id("gmail-connect").disabled, "Connect turns off as soon as it is pressed");
check(await until(() => status() === "Waiting for Google…") && sent("POST", "/api/v1/gmail/connect").length === 1 && id("gmail-connect").disabled,
  "the sign-in starts once and the dialog waits for Google");
const other = `Signed in as ${want.signed_in_as}, not the address in OWNER_EMAIL`;
check(await until(() => status() === other), "when the sign-in ends the dialog says which account signed in, as it is not the owner's: " + status());
check(sent("GET", "/api/v1/gmail").length >= before + 2, "it asked for the status again by itself until then");
check(!id("gmail-connect").disabled && !id("gmail-disconnect").hidden && id("gmail-link").classList.contains("on") && id("gmail-link").classList.contains("pop"),
  "Connect is on again, Disconnect is offered, and the link lights up with one pop");
const quiet = sent("GET", "/api/v1/gmail").length;
await sleep(1800);
check(sent("GET", "/api/v1/gmail").length === quiet, "the polling stops when the sign-in has ended");

await id("gmail-disconnect").onclick();
check(sent("POST", "/api/v1/gmail/disconnect").length === 1 && id("gmail-disconnect").hidden && !id("gmail-link").classList.contains("on") && status() === "Ready",
  "Disconnect forgets the sign-in: the button goes, the link goes dark, and the dialog says Ready");
id("gmail-close").onclick();
check(!dlg.open, "Done closes the dialog");
const text = JSON.stringify(p.calls.filter((c) => c.method === "GET")) + status();
check(!text.includes(want.client.installed.client_secret), "the secret is in no request but the upload, and never on the page");
check(p.alerts.length === 0, "no error popped up");
console.log(failed.length ? `${failed.length} failed` : "all passed");
process.exit(failed.length ? 1 : 0);
