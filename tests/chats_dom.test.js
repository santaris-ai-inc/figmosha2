// The chats screens of the plugin window, in a fake browser (jsdom): the list of the file's chats,
// one chat's thread, and the way between them. Which chat an event belongs to, what a window sends
// (always its own chat), and which screen the plugin opens on.
//
//     npm install --no-save jsdom      (once)
//     node tests/chats_dom.test.js
//
// JSDOM=/path/to/node_modules/jsdom picks a jsdom from another folder. Texts come from the page's
// own I18N table (tr), so a copy edit does not break a test.
const fs = require("fs");
const path = require("path");

let JSDOM, VirtualConsole;
try { ({ JSDOM, VirtualConsole } = require(process.env.JSDOM || "jsdom")); }
catch (e) {
  console.log("SKIP chats_dom.test.js: jsdom is not installed (npm install --no-save jsdom)");
  process.exit(0);
}

const HTML = fs.readFileSync(path.join(__dirname, "..", "plugin", "ui.html"), "utf8");
const DOC = "dTest";
const A = "c1aaaaaaa", B = "c2bbbbbbb", Z = "c3ccccccc";
const row = (id, o = {}) => Object.assign({ id, title: "Chat " + id.slice(1, 3), updated: 1700000000, state: "idle", phase: null, undo: null }, o);

let failed = 0;
function check(label, actual, expected) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected);
  const ok = a === e;
  if (!ok) failed++;
  console.log(`${ok ? "  ok  " : " FAIL "} ${label}${ok ? "" : `\n         got ${a}\n         want ${e}`}`);
}
const truthy = (label, v) => check(label, !!v, true);
const wait = (ms = 30) => new Promise((r) => setTimeout(r, ms));

// The harness is the one of chat_dom.test.js, cut down (no cross imports, one file per area).
async function open({ chats = [row(A), row(B)], last, mode = "chat", lastFirst = false } = {}) {
  const sent = [], posted = [], sockets = [], errors = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => errors.push(e.message));
  const dom = new JSDOM(HTML, {
    runScripts: "dangerously", virtualConsole: vc, url: "http://localhost/", pretendToBeVisual: true,
    beforeParse(w) {
      w.WebSocket = class {
        constructor(url) { this.url = url; this.readyState = 0; sockets.push(this); setTimeout(() => { this.readyState = 1; this.onopen && this.onopen(); }, 5); }
        send(d) { sent.push(JSON.parse(d)); }
        close() { this.readyState = 3; this.onclose && this.onclose(); }
      };
      w.WebSocket.CONNECTING = 0; w.WebSocket.OPEN = 1; w.WebSocket.CLOSING = 2; w.WebSocket.CLOSED = 3;
      w.parent.postMessage = (m) => posted.push(m.pluginMessage);
      w.ResizeObserver = class { observe() {} };
      w.Element.prototype.scrollIntoView = function () {};
    },
  });
  const w = dom.window, d = w.document;
  w.addEventListener("error", (e) => errors.push(e.message));
  const pm = (m) => w.dispatchEvent(new w.MessageEvent("message", { data: { pluginMessage: m } }));
  const ws = () => sockets[sockets.length - 1];
  const push = (event, chat) => ws().onmessage({ data: JSON.stringify({ type: "chat", doc: DOC, chat, event }) });
  const p = {
    w, d, sent, posted, errors, push, pm, ws,
    $: (s) => d.querySelector(s), $$: (s) => [...d.querySelectorAll(s)],
    tr: (key, vars) => w.eval("t")(key, vars),
    of: (t) => sent.filter((m) => m.type === t),
    code: (t) => posted.filter((m) => m && m.type === t),
    last: (t) => sent.filter((m) => m.type === t).pop(),
    row: (id) => d.querySelector(`.grow[data-id="${id}"]`),
    click: (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true })),
    view: () => (d.querySelector("#gList").hidden ? "thread" : "list"),
    thread: () => d.querySelector("#cMsgs").textContent,
    list: (cs) => push({ kind: "chats", current: cs[0] && cs[0].id, chats: cs, pen: null, running: 0 }),
    say: (text, id = 1, from = "claude") => ({ kind: "message", message: { id, from, text, t: 1700000000 } }),
    get: (expr) => w.eval(expr),
    type(text) { const i = d.querySelector("#cInput"); i.value = text; i.dispatchEvent(new w.Event("input", { bubbles: true })); },
    submit() { d.querySelector("#cCompose").requestSubmit(); },
  };
  await wait(20);
  pm({ type: "identity", name: "Banner", docSig: DOC });
  pm({ type: "ui-mode", mode });
  await wait();
  const sendLast = () => pm({ type: "chat-last", chat: last === undefined ? null : last });
  if (lastFirst) { sendLast(); await wait(); }
  p.list(chats);
  await wait();
  if (!lastFirst) { sendLast(); await wait(); }
  return p;
}

async function startup() {
  let p = await open();
  check("opens on the list", p.view(), "list");
  check("asks the bridge for the list, not for a chat", [p.of("chat-list").length > 0, p.of("chat-load").length], [true, 0]);
  check("shows a row per chat", p.$$(".grow").length, 2);
  check("the file name is in the list header", p.$("#gFile").textContent, "Banner");
  check("code.js is asked which chat was open", p.code("chat-last-get").length > 0, true);
  check("no script errors", p.errors, []);

  p = await open({ chats: [] });
  check("a file with no chats opens on the list", p.view(), "list");
  check("and says there are none", p.$("#gGroups").textContent.includes(p.tr("listEmptyH")), true);

  p = await open({ last: A });
  check("plugin closed on a thread: that chat opens again", [p.view(), p.last("chat-load").chat], ["thread", A]);
  p = await open({ last: A, lastFirst: true });
  check("same when code.js answers before the list arrives", [p.view(), p.last("chat-load").chat], ["thread", A]);
  p = await open({ last: null });
  check("code.js says none: the list", p.view(), "list");
  p = await open({ last: Z });
  check("the remembered chat is gone: the list", [p.view(), p.of("chat-load").length], ["list", 0]);
  p = await open({ chats: [], last: A });
  check("no chats at all beats the remembered one", p.view(), "list");
  p = await open({ last: A });
  p.pm({ type: "chat-last", chat: B });
  p.list([row(A), row(B)]);
  await wait();
  check("a later chat-last does not move a window already open", p.last("chat-load").chat, A);
}

async function navigation() {
  const p = await open();
  p.click(p.row(A));
  check("a row opens its chat", [p.view(), p.last("chat-load").chat], ["thread", A]);
  check("opening marks it seen", p.last("chat-seen").chat, A);
  check("code.js is told which chat is open", p.code("chat-view").pop().chat, A);
  p.push({ kind: "history", busy: false, activity: [], messages: [{ id: 1, from: "me", text: "hello A", t: 1 }] }, A);
  check("its history is the thread", p.thread().includes("hello A"), true);
  check("the header shows its title", p.$("#gTitle").textContent, "Chat 1a");

  p.push(p.say("B says hi"), B);
  check("another chat's message does not enter the open thread", p.thread().includes("B says hi"), false);
  p.push(p.say("A says hi", 2), A);
  check("the open chat's message does", p.thread().includes("A says hi"), true);
  p.push({ kind: "history", busy: true, activity: [], messages: [] }, B);
  check("another chat's history does not replace the thread", p.thread().includes("hello A"), true);

  p.click(p.$("#gBack"));
  check("back returns to the list", p.view(), "list");
  check("and asks for it again", p.of("chat-list").length >= 2, true);
  check("code.js is told the list shows", p.code("chat-view").pop().chat, null);
  check("the thread is left empty for the next chat", p.get("chat.messages.length"), 0);
  p.click(p.row(B));
  check("another row opens another chat", [p.last("chat-load").chat, p.thread().includes("hello A")], [B, false]);
  check("no script errors", p.errors, []);
}

async function listEvents() {
  const p = await open({ chats: [row(A, { title: "Idle one" }), row(B, { title: "Waiting", state: "needs_you" })] });
  const order = () => p.$$(".grow").map((r) => r.dataset.id);
  check("a chat that needs the designer comes first", order(), [B, A]);
  p.push({ kind: "chats", current: A, chats: [row(A, { title: "Idle one", state: "error" }), row(B, { title: "Waiting" })], pen: { holder: { id: "chat:" + A } }, running: 1 });
  check("a new list is drawn", order(), [A, B]);
  check("the pen is kept", p.get("pen.holder.id"), "chat:" + A);
  p.click(p.row(A));
  p.push({ kind: "chats", current: B, chats: [row(A, { state: "running" }), row(B)], pen: null, running: 0 });
  check("the file's current chat is not the open one", [p.view(), p.get("openId")], ["thread", A]);
  check("the header status follows the list", p.$("#gStatus").textContent, p.tr("hs_running"));
  p.push({ kind: "chats", current: B, chats: [row(B)], pen: null, running: 0 });
  check("the open chat deleted elsewhere: back to the list", p.view(), "list");
}

async function search() {
  const p = await open({ chats: [row(A, { title: "Banner colors" }), row(B, { title: "Icons" })] });
  check("search starts closed", p.$("#gSearch").hidden, true);
  p.click(p.$("#gSearchBtn"));
  check("the button opens it", p.$("#gSearch").hidden, false);
  const s = p.$("#gSearch"); s.value = "ICON"; s.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  check("typing narrows the list, any case", p.$$(".grow").map((r) => r.dataset.id), [B]);
  s.value = "nothing"; s.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  check("no match says so", p.$$(".grow").length === 0 && p.$("#gGroups").textContent.includes(p.tr("listNone")), true);
  p.click(p.$("#gSearchBtn"));
  check("closing it shows everything again", p.$$(".grow").length, 2);
}

async function explicitChat() {
  const p = await open();
  p.click(p.row(A));
  p.push({ kind: "history", busy: false, activity: [], messages: [{ id: 5, from: "claude", text: "ok", t: 1, remember: ["a fact"] }] }, A);
  p.type("do it"); p.submit();
  check("a send names its chat", p.last("chat-send"), { type: "chat-send", chat: A, text: "do it" });
  p.push({ kind: "history", busy: true, activity: [], messages: [] }, A);
  p.click(p.$("#cStop"));
  check("a stop names its chat", p.last("chat-stop").chat, A);
  p.click(p.$("#gBack"));
  p.click(p.row(B));
  p.push({ kind: "history", busy: false, activity: [], messages: [{ id: 5, from: "claude", text: "ok", t: 1, remember: ["a fact"] }] }, B);
  p.click(p.$('#cMsgs [data-rem="skip"]'));
  check("a remember names its chat", p.last("chat-remember"), { type: "chat-remember", chat: B, mid: 5, i: 0, how: "skip" });
  p.push({ kind: "busy", busy: true }, B);
  p.push({ kind: "busy", busy: false }, B);
  check("a turn ending in view is marked seen", p.last("chat-seen").chat, B);
  p.push({ kind: "busy", busy: false }, A);
  check("another chat's turn ending is not", p.of("chat-seen").filter((m) => m.chat === A).length, 1);
}

async function newChat() {
  let p = await open();
  p.click(p.$("#gNew"));
  check("the new button asks for a chat", p.of("chat-new").length, 1);
  p.push({ kind: "opened", chat: Z }, Z);
  check("opened opens that chat", [p.view(), p.last("chat-load").chat], ["thread", Z]);

  p = await open();
  p.type("make a banner"); p.submit();
  check("sending from the list asks for a new chat first", [p.of("chat-new").length, p.of("chat-send").length], [1, 0]);
  p.push({ kind: "opened", chat: Z }, Z);
  check("then opens it and sends the text to it", [p.view(), p.last("chat-send")], ["thread", { type: "chat-send", chat: Z, text: "make a banner" }]);
  check("the composer is empty", p.$("#cInput").value, "");

  p = await open();
  p.push({ kind: "opened", chat: Z }, Z);
  check("an opened nobody asked for still opens (the bridge answers only the asking tab)", p.view(), "thread");
}

const bare = (p) => p.of("chat-send").filter((m) => !m.chat);

// Anything that sends while no chat is open starts its own chat first, never a send with no chat.
async function sendsFromOutside() {
  const skills = { type: "project-user", context: "", skills: [{ name: "status-bar", layer: "project", description: "Fix status bars" }] };
  let p = await open();
  p.ws().onmessage({ data: JSON.stringify(skills) });
  await wait();
  p.click(p.$("#cWf")); await wait();
  p.click(p.$('#wfList [data-run="status-bar"]'));
  check("a workflow run from the list asks for a new chat, sends nothing yet", [p.of("chat-new").length, p.of("chat-send").length], [1, 0]);
  p.push({ kind: "opened", chat: Z }, Z);
  const sent = p.last("chat-send");
  check("then it runs in the opened thread", [p.view(), sent.chat, sent.text.startsWith("/status-bar")], ["thread", Z, true]);
  check("the workflows page is closed", p.w.document.documentElement.classList.contains("wf-open"), false);
  check("no send without a chat", bare(p), []);

  p = await open();
  p.pm({ type: "project", project: { context: "x", skills: {}, meta: {} } }); await wait();
  p.click(p.$("#setbtn")); p.click(p.$("#sProj")); await wait();
  p.click(p.$("#ceGen"));
  check("context generation from settings asks for a new chat", [p.of("chat-new").length, p.of("chat-send").length], [1, 0]);
  p.push({ kind: "opened", chat: Z }, Z);
  check("then it is sent to that chat, which shows", [p.view(), p.last("chat-send").chat, p.last("chat-send").text], ["thread", Z, p.tr("ctxGenPrompt")]);

  p = await open();
  p.ws().onmessage({ data: JSON.stringify(skills) }); await wait();
  p.click(p.$("#cWf")); await wait();
  check("save as skill is not offered without an open chat", p.$("#wfSave").hidden, true);
  p.click(p.$("#wfBack"));
  p.click(p.row(A)); p.click(p.$("#cWf")); await wait();
  check("with a chat open it is", p.$("#wfSave").hidden, false);
  p.click(p.$("#wfSave"));
  check("and goes to that chat", p.last("chat-send").chat, A);
}

// The first run: the welcome screen sends from the list.
async function firstRun() {
  const p = await open({ chats: [] });
  p.pm({ type: "welcome", show: true }); await wait();
  const field = p.$("#welcome textarea");
  field.value = "make a poster"; field.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  p.submit();
  check("welcome send asks for a chat, sends nothing yet", [p.of("chat-new").length, p.of("chat-send").length], [1, 0]);
  p.push({ kind: "opened", chat: Z }, Z);
  p.push({ kind: "history", busy: false, activity: [], messages: [] }, Z);
  check("then the text goes to the new chat", p.last("chat-send"), { type: "chat-send", chat: Z, text: "make a poster" });
  check("the thread shows, the welcome is gone", [p.view(), p.$("#welcome").hidden], ["thread", true]);
  p.push({ kind: "message", message: { id: 1, from: "me", text: "make a poster", t: 1 } }, Z);
  check("and the message lands in it", p.thread().includes("make a poster"), true);
  check("no script errors", p.errors, []);
}

async function doubleNew() {
  const p = await open();
  p.click(p.$("#gNew")); p.click(p.$("#gNew"));
  check("a double click makes one chat", p.of("chat-new").length, 1);
  p.push({ kind: "opened", chat: Z }, Z);
  p.click(p.$("#gBack"));
  p.click(p.$("#gNew"));
  check("after opened a new request goes out again", p.of("chat-new").length, 2);
  p.type("again"); p.submit();
  check("a send while a new chat is on its way does not ask for a second", p.of("chat-new").length, 2);
  p.push({ kind: "opened", chat: B }, B);
  check("and it is sent once the chat opened", p.last("chat-send").chat, B);
}

async function outside() {
  const p = await open({ mode: "bar" });
  p.push(p.say("while closed"), B);
  check("a message in any chat marks the bar unread", p.get("unread"), true);
  check("no script errors", p.errors, []);
}

(async () => {
  for (const [name, fn] of [["startup", startup], ["navigation", navigation], ["listEvents", listEvents], ["search", search],
                            ["explicitChat", explicitChat], ["newChat", newChat], ["sendsFromOutside", sendsFromOutside], ["firstRun", firstRun], ["doubleNew", doubleNew], ["outside", outside]]) {
    console.log("\n" + name);
    try { await fn(); } catch (e) { failed++; console.log(" FAIL " + name + " threw: " + (e && e.stack || e)); }
  }
  console.log(failed ? `\n${failed} failed` : "\nall passed");
  process.exit(failed ? 1 : 0);
})();
