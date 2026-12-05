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
const BADCHAT = "no such chat";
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
// fake: timers of 150 ms or more are held (p.fire(ms) runs them) and Date.now is a clock the test moves (p.advance).
const NOW = new Date(2026, 11, 5, 12, 0, 0).getTime();
async function open({ chats = [row(A), row(B)], last, mode = "chat", lastFirst = false, fake = false, reduce = false, skipLast = false } = {}) {
  const sent = [], posted = [], sockets = [], errors = [], held = [], clock = { t: NOW };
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
      w.matchMedia = (q) => ({ matches: /reduce/.test(q) && reduce, media: q, addEventListener() {}, removeEventListener() {} });
      w.Element.prototype.scrollIntoView = function () {};
      if (fake) {
        const real = w.setTimeout.bind(w), realClear = w.clearTimeout.bind(w);
        w.setTimeout = (fn, ms, ...a) => { if (ms >= 150) { held.push({ fn, ms, a }); return -held.length; } return real(fn, ms, ...a); };
        w.clearTimeout = (id) => { if (id < 0) held[-id - 1] = null; else realClear(id); };
        const realIv = w.setInterval.bind(w), realClearIv = w.clearInterval.bind(w);
        w.setInterval = (fn, ms, ...a) => { if (ms >= 150) { held.push({ fn, ms, a, every: true }); return -held.length; } return realIv(fn, ms, ...a); };
        w.clearInterval = (id) => { if (id < 0) held[-id - 1] = null; else realClearIv(id); };
        w.Date.now = () => clock.t;
      }
    },
  });
  const w = dom.window, d = w.document;
  w.addEventListener("error", (e) => errors.push(e.message));
  const pm = (m) => w.dispatchEvent(new w.MessageEvent("message", { data: { pluginMessage: m } }));
  const ws = () => sockets[sockets.length - 1];
  const push = (event, chat) => ws().onmessage({ data: JSON.stringify({ type: "chat", doc: DOC, chat, event }) });
  const p = {
    w, d, sent, posted, errors, push, pm, ws, sockets,
    now: () => clock.t, advance: (ms) => { clock.t += ms; },
    fire(ms) { held.filter((h) => h && h.ms === ms).forEach((h) => { if (!h.every) held[held.indexOf(h)] = null; h.fn(...h.a); }); },
    key(k, o = {}, target = d.body) { target.dispatchEvent(new w.KeyboardEvent("keydown", Object.assign({ key: k, bubbles: true, cancelable: true }, o))); },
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
  const sendLast = () => skipLast || pm({ type: "chat-last", chat: last === undefined ? null : last });
  if (lastFirst) { sendLast(); await wait(); }
  if (chats) { p.list(chats); await wait(); }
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
  const p = await open({ chats: [row(A, { title: "Banner colors" }), row(B, { title: "Icons" }), ...["c4dddddd", "c5eeeeee", "c6ffffff", "c7gggggg"].map((id) => row(id, { title: "Other " + id }))] });
  check("search starts closed", p.$("#gSearch").hidden, true);
  p.click(p.$("#gSearchBtn"));
  check("the button opens it", p.$("#gSearch").hidden, false);
  const s = p.$("#gSearch"); s.value = "ICON"; s.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  check("typing narrows the list, any case", p.$$(".grow").map((r) => r.dataset.id), [B]);
  s.value = "nothing"; s.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  check("no match says so", p.$$(".grow").length === 0 && p.$("#gGroups").textContent.includes(p.tr("listNone")), true);
  p.click(p.$("#gSearchBtn"));
  check("closing it shows the whole list again (the earlier group folds at 5)", [p.$$(".grow").length, p.$$(".gmore").length], [5, 1]);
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

// ── the list screen, state by state (L1-L9) ──
const ago = (p, sec) => Math.floor(p.now() / 1000) - sec;
const ask = (msg = 4, i = 0) => ({ msg, i, q: "Which blue?", opts: ["navy", "sky"] });
const txt = (el) => (el ? el.textContent : "");

async function listNormal() {
  const p = await open({ fake: true, chats: [] });
  const cs = [row(A, { title: "Needs one", state: "needs_you", sub: "Which blue?", ask: ask(), updated: ago(p, 180) }),
              row(B, { title: "Second ask", state: "needs_you", sub: "Which blue?", ask: ask(9), updated: ago(p, 7200) }),
              row(Z, { title: "Working", state: "running", sub: "Moving frames", updated: ago(p, 20) }),
              row("c4dddddd", { title: "Old", state: "idle", sub: "All set", updated: ago(p, 40 * 3600) })];
  p.list(cs);
  const groups = p.$$(".ggroup");
  check("a group has its label and a count", [txt(groups[0]).includes(p.tr("grp_needs_you")), txt(groups[0].querySelector(".gn"))], [true, "2"]);
  const r = p.row(A);
  check("a row has glyph, one-line title, sub line and time", [!!r.querySelector(".gl"), txt(r.querySelector(".gt")), txt(r.querySelector(".gs")), txt(r.querySelector(".gw"))],
        [true, "Needs one", "Which blue?", "3m"]);
  check("the time column follows the clock", [txt(p.row(B).querySelector(".gw")), txt(p.row(Z).querySelector(".gw"))], ["2h", p.tr("t_now")]);
  check("only the first needs_you row shows its question and 2 numbered options", [p.$$(".gask").length, p.$$(".gopt").length, p.row(A).parentElement.querySelector(".gask") !== null], [1, 2, true]);
  check("the question is in the open row", txt(p.$(".gask")).includes("Which blue?"), true);

  p.click(p.$$(".gopt")[1]);
  check("an option answers that chat's question", p.last("chat-send"), { type: "chat-send", chat: A, text: "sky", answer: { msg: 4, i: 0 } });
  check("the answer goes once", (p.click(p.$$(".gopt")[1]), p.of("chat-send").length), 1);

  p.list(cs.map((c) => (c.id === A ? Object.assign({}, c, { ask: ask(5, 1) }) : c)));
  p.key("1");
  check("key 1 takes the first option, with the question index of the row", p.last("chat-send"), { type: "chat-send", chat: A, text: "navy", answer: { msg: 5, i: 1 } });
  const n = p.of("chat-send").length;
  p.list(cs.map((c) => (c.id === A ? Object.assign({}, c, { ask: ask(6, 0) }) : c)));
  p.key("2", {}, p.$("#cInput")); p.key("2", { metaKey: true }); p.key("3");
  const ce = p.d.createElement("div"); ce.setAttribute("contenteditable", "true"); p.d.body.appendChild(ce);
  p.key("2", {}, ce);
  check("keys typed in a field, with a modifier, or not an option do nothing", p.of("chat-send").length, n);
}

async function holdingAndQueue() {
  const p = await open({ fake: true, chats: [] });
  p.push({ kind: "chats", current: A, pen: { holder: { id: "chat:" + A, label: "A" }, queue: [{ id: "chat:" + Z, label: "Z" }, { id: "chat:" + B, label: "B" }] }, running: 2,
           chats: [row(A, { state: "holding", step: [3, 10] }), row(B, { state: "queued_pen" }), row(Z, { state: "queued_pen" })] });
  const sub = (id) => txt(p.row(id).querySelector(".gs"));
  check("holding with a step: 10 cells and the pen word", sub(A), "▰▰▰▱▱▱▱▱▱▱ " + p.tr("sub_holding"));
  check("queued for the pen: the place in the line", [sub(Z), sub(B)], [p.tr("sub_queue", { n: 1 }), p.tr("sub_queue", { n: 2 })]);
  p.push({ kind: "chats", current: A, pen: { holder: { id: "chat:" + A }, queue: [] }, running: 1, chats: [row(A, { state: "holding" })] });
  check("holding with no step shows only the word", sub(A), p.tr("sub_holding"));
  p.push({ kind: "chats", current: A, pen: { holder: { id: "chat:" + A }, queue: [] }, running: 1, chats: [row(A, { state: "running", phase: "tool", sub: null })] });
  check("busy with no text says the phase", sub(A), p.tr("ph_tool"));
}

async function terminalHolder() {
  const p = await open({ fake: true, chats: [] });
  p.push({ kind: "chats", current: A, pen: { holder: { id: "agent:designer", label: "designer" }, queue: [] }, running: 1, chats: [row(A, { state: "running", sub: "x" })] });
  const g = p.$$(".ggroup"), first = p.$(".gterm");
  check("another holder is a terminal line at the head of Working", [txt(first), first.previousElementSibling === g[0], txt(g[0]).includes(p.tr("grp_working"))],
        ["❯ designer · " + p.tr("sub_terminal"), true, true]);
  check("it is not an openable row", p.$$(".grow").length, 1);
  p.push({ kind: "chats", current: A, pen: { holder: { id: "chat:" + A, label: "A" }, queue: [] }, running: 1, chats: [row(A, { state: "running" })] });
  check("a chat of the file holding the pen is no terminal line", p.$$(".gterm").length, 0);
}

async function skeleton() {
  const p = await open({ fake: true, chats: null });
  check("no skeleton at first", p.$$(".gskel").length, 0);
  p.fire(200);
  const ops = p.$$(".gskel").map((e) => parseFloat(e.style.opacity));
  check("after 200 ms without chats: six rows, fading", [ops.length, ops.every((v, i) => i === 0 || v < ops[i - 1])], [6, true]);
  p.list([row(A)]);
  check("the list replaces it", [p.$$(".gskel").length, p.$$(".grow").length], [0, 1]);
  const q = await open({ fake: true });
  q.fire(200);
  check("chats came first: the timer shows nothing", q.$$(".gskel").length, 0);
}

async function emptyAndChips() {
  const p = await open({ fake: true, chats: [] });
  check("empty: the question and a mono line", [txt(p.$("#gGroups")).includes(p.tr("listEmptyH")), !!p.$("#gGroups .gmono")], [true, true]);
  check("no chips without workflows", p.$$(".gchip").length, 0);
  p.pm({ type: "project", project: { context: "x", skills: { "status-bar": "…", "icons": "…" }, meta: {} } });
  check("each project workflow is a chip", p.$$(".gchip").map((c) => c.textContent), ["/status-bar", "/icons"]);
  p.click(p.$$(".gchip")[0]);
  check("a chip asks for a new chat, sends nothing yet", [p.of("chat-new").length, p.of("chat-send").length], [1, 0]);
  p.push({ kind: "opened", chat: Z }, Z);
  check("then the slash command goes to that chat", [p.view(), p.last("chat-send")], ["thread", { type: "chat-send", chat: Z, text: "/status-bar" }]);
  p.click(p.$("#gBack"));
  p.list([row(A)]);
  check("with chats there are no chips", p.$$(".gchip").length, 0);
}

async function findIt() {
  const many = ["a", "b", "c", "d", "e", "f"].map((c, i) => row("c" + i + "aaaaaaa", { title: "Chat " + c.toUpperCase() + (i === 5 ? " banner" : "") }));
  let p = await open({ chats: many.slice(0, 5) });
  check("under 6 chats there is no search", p.$("#gSearchBtn").hidden, true);
  p.key("k", { metaKey: true });
  check("and the shortcut does nothing", p.$("#gSearch").hidden, true);
  p = await open({ chats: many });
  check("from 6 chats there is", p.$("#gSearchBtn").hidden, false);
  p.key("k", { metaKey: true });
  check("Cmd+K opens it", p.$("#gSearch").hidden, false);
  const s = p.$("#gSearch");
  s.value = "BANNER"; s.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  check("match by title, any case", p.$$(".grow").length, 1);
  s.value = "zzz"; s.dispatchEvent(new p.w.Event("input", { bubbles: true }));
  check("no match: a mono sentence and the Actions group", [p.$$(".grow").length, !!p.$(".gmono"), txt(p.$$(".ggroup").pop()).includes(p.tr("gl_actions")), p.$$(".gact").length], [0, true, true, 2]);
  check("the assign action quotes the text", txt(p.$('.gact[data-act="assign"]')).includes(p.tr("gl_assign", { q: "zzz" })), true);
  p.click(p.$('.gact[data-act="assign"]'));
  p.push({ kind: "opened", chat: Z }, Z);
  check("it starts a new chat with that text", p.last("chat-send"), { type: "chat-send", chat: Z, text: "zzz" });

  p = await open({ chats: many });
  p.click(p.$("#gSearchBtn"));
  p.$("#gSearch").value = "zzz"; p.$("#gSearch").dispatchEvent(new p.w.Event("input", { bubbles: true }));
  p.key("Enter", { metaKey: true }, p.$("#gSearch"));
  check("Cmd+Enter in the box does the same", [p.of("chat-new").length, p.view()], [1, "list"]);

  p = await open({ chats: many });
  p.click(p.row(many[2].id));
  p.push({ kind: "history", busy: false, activity: [], messages: [{ id: 1, from: "me", text: "make the hero purple", t: 1 }] }, many[2].id);
  p.click(p.$("#gBack"));
  p.click(p.$("#gSearchBtn"));
  p.$("#gSearch").value = "purple"; p.$("#gSearch").dispatchEvent(new p.w.Event("input", { bubbles: true }));
  check("a text only in a message finds nothing by title", p.$$(".grow").length, 0);
  p.click(p.$('.gact[data-act="content"]'));
  check("searching the loaded chats finds that chat", p.$$(".grow").map((r) => r.dataset.id), [many[2].id]);
}

async function bands() {
  let p = await open({ chats: [row(A, { state: "running", sub: "x" })] });
  check("normal: no band", p.$("#gBand").hidden, true);
  p.ws().close();
  check("lost bridge: the red band with Retry", [p.$("#gBand").hidden, txt(p.$("#gBand")).includes(p.tr("band_off")), !!p.$("#gBand [data-act=retry]")], [false, true, true]);
  check("its glyphs dim and the sub line says so", [p.$(".gl").className.includes("tone-faint"), txt(p.$(".gs"))], [true, p.tr("sub_offline")]);
  const n = p.sockets.length;
  p.click(p.$("#gBand [data-act=retry]"));
  check("Retry connects again", p.sockets.length, n + 1);

  p = await open({ fake: true, chats: [row(A, { state: "running" })] });
  p.ws().close();
  p.fire(2000); await wait();
  p.list([row(A, { state: "idle" })]);
  check("reconnected and nothing runs: no spinner glyph, no band", [p.$$(".gl").filter((g) => txt(g) === "⠇").length, p.$("#gBand").hidden], [0, true]);

  p = await open({ chats: [row(A, { state: "running" })] });
  p.push({ kind: "chats", current: A, chats: [row(A), row(B, { state: "running" }), row(Z, { state: "running" })], pen: null, running: 3 });
  check("three running: the gray band", [p.$("#gBand").hidden, txt(p.$("#gBand")).includes(p.tr("band_full", { n: 3 }))], [false, true]);
  p.push({ kind: "chats", current: A, chats: [row(A)], pen: null, running: 2 });
  check("two running: none", p.$("#gBand").hidden, true);
  p.ws().onmessage({ data: JSON.stringify({ type: "outdated", running: "a", expected: "b" }) });
  check("an old plugin build: the violet band", [p.$("#gBand").hidden, txt(p.$("#gBand")).includes(p.tr("band_outdated")), p.$("#gBand").className.includes("violet")], [false, true, true]);
}

async function foldEarlier() {
  const cs = Array.from({ length: 8 }, (_, i) => row("c" + i + "eeeeeee", { title: "Old " + i, updated: 1700000000 - i }));
  const p = await open({ chats: cs });
  check("more than 5 earlier: 5 rows and the more line", [p.$$(".grow").length, txt(p.$(".gmore")).includes(p.tr("gl_more", { n: 3 }))], [5, true]);
  p.click(p.$(".gmore"));
  check("the line shows them all", [p.$$(".grow").length, p.$$(".gmore").length], [8, 0]);
  const q = await open({ chats: cs.slice(0, 5) });
  check("5 or fewer are not folded", [q.$$(".grow").length, q.$$(".gmore").length], [5, 0]);
}

async function hostileTitle() {
  const evil = '<img src=x onerror=alert(1)>' + "x".repeat(200);
  const p = await open({ chats: [row(A, { title: evil, sub: "<b>sub</b>" })] });
  const t = p.row(A).querySelector(".gt");
  check("a hostile title is text, one line, cut with an ellipsis", [p.$$("#gGroups img").length, p.$$("#gGroups b").length, t.textContent.startsWith("<img"), t.textContent.endsWith("…"), t.textContent.length < 100], [0, 0, true, true, true]);
  check("no script errors", p.errors, []);
}

// D: the list composer
async function composerDispatch() {
  let p = await open({ fake: true });
  p.type("first"); p.submit();
  p.type("second"); p.submit();
  check("two sends while the chat is on its way ask for one chat", p.of("chat-new").length, 1);
  p.push({ kind: "opened", chat: Z }, Z);
  check("both go to it, in order", p.of("chat-send").map((m) => [m.chat, m.text]), [[Z, "first"], [Z, "second"]]);

  p = await open({ fake: true });
  p.type("lost words"); p.submit();
  check("sent, held", [p.of("chat-new").length, p.$("#cInput").value], [1, ""]);
  p.fire(5000);
  check("no opened in 5 s: the text is back in the composer and nothing was sent", [p.$("#cInput").value, p.of("chat-send").length], ["lost words", 0]);
  p.click(p.$("#gNew"));
  p.push({ kind: "opened", chat: Z }, Z);
  check("a later plain new chat does not send the old text", [p.view(), p.of("chat-send").length], ["thread", 0]);
  check("the composer still has it", p.$("#cInput").value, "lost words");
}

async function restoreOnlyOnTheList() {
  const p = await open({ fake: true });
  p.type("held words"); p.submit();
  p.click(p.row(A));
  p.fire(5000);
  check("opened another chat meanwhile: the held text is not put in its composer", [p.view(), p.$("#cInput").value, p.of("chat-send").length], ["thread", "", 0]);
  p.click(p.$("#gBack"));
  check("it is back when the list shows again", p.$("#cInput").value, "held words");
}

// The answer keys have one handler, shared with the thread (Task 6).
async function answerKeyHandler() {
  const p = await open({ chats: [row(A, { state: "needs_you", ask: ask() })] });
  check("the handler is one named function", p.get("typeof onAnswerKey"), "function");
}

// ── the thread screen: header, steps, live line, turn footer (T1-T12) ──
const BTITLE = "Audit autolayout";
const tone = (el) => (/tone-(\w+)/.exec(el.className) || [])[1];
async function thread(o = {}) {
  const p = await open(Object.assign({ fake: true, chats: [row(A, { title: "Mine" }), row(B, { title: BTITLE })] }, o.open));
  p.click(p.row(A));
  p.push({ kind: "history", busy: !!o.busy, activity: o.activity || [], messages: o.messages || [] }, A);
  p.lastRow = (extra) => p.list([row(A, Object.assign({ title: "Mine" }, extra)), row(B, { title: BTITLE })]);
  return p;
}
const phase = (p, ph, text = "", ago = 0, pen = null) => p.push({ kind: "phase", phase: ph, text, since: p.now() - ago, pen }, A);
const live = (p) => ({ shown: !p.$("#cTyping").hidden, quiet: p.$("#cTyping").classList.contains("quiet"), text: txt(p.$("#cStep")), right: txt(p.$("#cTime")), tone: tone(p.$("#cTime")) });
const turnRec = (id, steps, ms, end = "done") => ({ id, from: "turn", text: "", t: 1700000000, steps, ms, end });
const me = (id, text) => ({ id, from: "me", text, t: 1700000000 });
const cl = (id, text) => ({ id, from: "claude", text, t: 1700000000 });

async function liveLine() {
  let p = await thread({ busy: true });
  phase(p, "thinking", "", 12000);
  check("thinking: the line shows, the clock runs from since", [live(p).shown, live(p).right], [true, p.get("ChatsCore.clock(12000)")]);
  check("thinking: the word, shimmering", [live(p).text, p.$("#cStep").classList.contains("shimmer")], [p.tr("thinking"), true]);
  p.advance(5000); p.get("renderLive()");
  check("the clock follows time", live(p).right, p.get("ChatsCore.clock(17000)"));
  phase(p, "tool", "Moving frames", 3000);
  check("tool: the activity text", [live(p).text, p.$("#cStep").classList.contains("shimmer")], ["Moving frames", false]);
  phase(p, "starting", "", 100);
  check("starting: quiet before 300 ms", live(p).quiet, true);
  p.advance(400); p.get("renderLive()");
  check("starting: gray text after 300 ms", [live(p).quiet, live(p).text], [false, p.tr("ph_starting")]);
  p.push({ kind: "delta", text: "Hello " }, A);
  phase(p, "writing", "", 500);
  check("writing: the line is quiet, the text flows with a cursor in the thread", [live(p).quiet, !!p.$("#cMsgs .msg.stream"), live(p).text], [true, true, ""]);
  check("writing: Stop is still there", [!!p.$("#cStop"), p.$("#cStop").disabled], [true, false]);
  phase(p, "stopping", "", 500);
  check("stopping: the word with an ellipsis", live(p).text, p.tr("stopping") + "…");
  p = await thread({ busy: true });
  phase(p, "thinking", "", 11 * 60000);
  check("a long run: the clock is warn and says so", [live(p).tone, live(p).right.includes(p.tr("long_suffix")), live(p).right.startsWith("[11m00")], ["warn", true, true]);
  phase(p, "thinking", "", 60000);
  check("a normal run is not warn", [live(p).tone, live(p).right.includes(p.tr("long_suffix"))], ["faint", false]);
  p.push({ kind: "busy", busy: false }, A);
  check("done: the line is gone", live(p).shown, false);
  check("no script errors", p.errors, []);

  p = await thread({ busy: true });
  p.push({ kind: "chats", current: A, chats: [row(A, { state: "queued_pen" }), row(B, { title: BTITLE, state: "holding" })], pen: { holder: { id: "chat:" + B, label: BTITLE }, queue: [{ id: "chat:" + A, label: "Mine" }] }, running: 2 });
  phase(p, "pen_wait", "", 4000, { holder: BTITLE, position: 1 });
  const l = live(p);
  check("pen_wait: orange, names the holder and the place", [l.text.includes(BTITLE), l.text.includes("1"), p.$("#cLead").textContent, tone(p.$("#cLead"))], [true, true, "◷", "warn"]);
  p.click(p.$("#cTyping .gsee"));
  check("See opens the holder's chat", [p.view(), p.last("chat-load").chat], ["thread", B]);

  p = await thread({ busy: true });
  p.push({ kind: "chats", current: A, chats: [row(A, { state: "queued_pen" })], pen: { holder: { id: "agent:designer", label: "designer" }, queue: [{ id: "chat:" + A }] }, running: 1 });
  phase(p, "pen_wait", "", 1000, { holder: "designer", position: 1 });
  check("a terminal holder has no See", p.$$("#cTyping .gsee").length, 0);
  p.lastRow({ state: "holding" });
  check("pen_held: the header says working, holds the pen", p.$("#gStatus").textContent, p.tr("hs_holding"));
}

async function reducedMotion() {
  let p = await thread({ busy: true });
  phase(p, "tool", "Working", 1000);
  check("tool: the lead is the braille spinner, animated by CSS", [!!p.$("#cLead .braille"), p.$("#cLead").textContent.includes("⠇")], [true, true]);
  p = await thread({ busy: true, open: { reduce: true } });
  phase(p, "thinking", "", 1000);
  check("reduced motion: no shimmer", p.$("#cStep").classList.contains("shimmer"), false);
  p = await thread({ busy: true });
  phase(p, "thinking", "", 1000);
  check("not reduced: thinking shimmers", p.$("#cStep").classList.contains("shimmer"), true);
  p = await thread({ busy: true, open: { reduce: true } });
  phase(p, "tool", "Working", 1000);
  check("reduced motion: the spinner is a static dot too", [txt(p.$("#cLead")), p.$$("#cLead .braille").length], ["·", 0]);
}

async function darkMode() {
  const p = await open();
  const css = p.$$("style").map((e) => e.textContent).join("\n");
  const block = (sel) => { const at = css.indexOf(sel + " {"); return at < 0 ? "" : css.slice(at, css.indexOf("}", at)); };
  const primary = (b) => (b.match(/--primary:\s*([^;\s]+)/) || [])[1];
  const light = primary(block(":root")), dark = primary(block(":root.dark"));
  truthy("both themes define --primary", light && dark);
  truthy("the dark theme gives --primary another value", light !== dark);
  p.pm({ type: "settings", scale: 1, theme: "dark", lang: "en" });
  await wait();
  check("theme dark sets the dark class on the page", p.d.documentElement.classList.contains("dark"), true);
  p.pm({ type: "settings", scale: 1, theme: "light", lang: "en" });
  await wait();
  check("theme light takes it off", p.d.documentElement.classList.contains("dark"), false);
}

async function turnRecords() {
  const steps = [{ k: "thought", text: "", ms: 2000 }, { k: "done", text: "Moved 3 frames", ms: 5000 }];
  let p = await thread({ messages: [me(1, "go"), cl(2, "All moved"), turnRec(3, steps, 72000)] });
  check("a turn record draws its steps", p.$$("#cMsgs .gstep").length, 2);
  check("steps are between the message and the answer", [!!(p.$("#cMsgs .mrow.me").compareDocumentPosition(p.$("#cMsgs .gstep")) & 4), !!(p.$("#cMsgs .gstep").compareDocumentPosition(p.$("#cMsgs .mrow.claude")) & 4)], [true, true]);
  check("each step has its right side from ChatsCore", [txt(p.$$("#cMsgs .gstep .gw")[0]), txt(p.$$("#cMsgs .gstep .gw")[1])], ["[2s]", "[5s]"]);
  check("the footer shows the turn's own time", txt(p.$("#cMsgs .gfoot")), "[" + p.tr("turn") + ": 1m12]");
  check("the record is not a message", p.$$("#cMsgs .mrow[data-mid]").length, 2);

  const four = ["a", "b", "c", "d"].map((x) => ({ k: "done", text: "Step " + x, ms: 1000 }));
  const odd = [{ k: "error", text: "Failed", ms: 0 }, { k: "stopped", text: "", ms: 0 }];
  p = await thread({ messages: [me(1, "one"), cl(2, "r1"), turnRec(3, four, 4000), me(4, "two"), cl(5, "r2"), turnRec(6, four, 4000, "stopped")] });
  check("an older turn with 4 steps folds into a count", [p.$$("#cMsgs .gfold").length, txt(p.$(".gfold")).includes(p.tr("steps_n", { n: 4 }))], [1, true]);
  check("the latest turn stays open", p.$$("#cMsgs .gstep").length, 4);
  p.click(p.$(".gfold"));
  check("a click opens the folded steps", p.$$("#cMsgs .gstep").length, 8);
  p.click(p.$(".gfold"));
  check("and a second click folds them again", p.$$("#cMsgs .gstep").length, 4);

  p = await thread({ messages: [me(1, "go"), turnRec(2, odd, 3000, "error")] });
  check("error and stopped steps show their glyph and word", [p.$$("#cMsgs .gstep .gl").map(txt), p.$$("#cMsgs .gstep .gw").map(txt)], [["✕", "■"], [p.tr("step_error"), p.tr("step_stopped")]]);
  check("the stopped step says after how many steps", txt(p.$$("#cMsgs .gstep .gst")[1]), p.tr("step_stopped_n", { n: 1 }));

  p = await thread({ messages: [me(1, "go"), turnRec(2, [{ k: "thought", text: "", ms: 2000 }, { k: "pen", text: "Audit autolayout", ms: 14000 }], 20000)] });
  check("thought and pen steps from the bridge are worded", p.$$("#cMsgs .gstep .gst").map(txt), [p.tr("step_thought"), p.tr("step_pen") + " 14s · " + p.tr("step_pen_who", { who: "Audit autolayout" })]);

  // A queued message is stored at once: me A, me B, reply A, turn 1, reply B, turn 2.
  const one = [{ k: "done", text: "Did A", ms: 1000 }], two = [{ k: "done", text: "Did B", ms: 1000 }];
  p = await thread({ messages: [me(1, "A"), me(2, "B"), cl(3, "reply A"), turnRec(4, one, 1000), cl(5, "reply B"), turnRec(6, two, 1000)] });
  const order = [...p.$$("#cMsgs .mrow, #cMsgs .gfoot")].map((e) => e.classList.contains("steps") ? "steps:" + txt(e.querySelector(".gst")) : e.classList.contains("gfoot") ? "foot" : e.classList.contains("me") ? "me" : txt(e).includes("reply A") ? "replyA" : "replyB");
  check("queued messages keep each turn's steps above its own reply", order.join(","), "me,me,steps:Did A,replyA,foot,steps:Did B,replyB,foot");

  p = await thread({ messages: [me(1, "go"), cl(2, "a"), turnRec(3, [], 1000), me(4, "again"), cl(5, "b"), turnRec(6, [], 3000)] });
  check("two turns are separated by footers", p.$$("#cMsgs .gfoot").length, 2);
  check("no script errors", p.errors, []);
}

async function doneFooter() {
  const steps = [{ k: "done", text: "Moved 3 frames", ms: 5000 }];
  const msgs = [me(1, "go"), cl(2, "ok"), turnRec(3, steps, 5000)];
  let p = await thread({ messages: msgs });
  p.lastRow({ state: "idle", undo: null });
  check("done: a Continue chip above the composer", txt(p.$("#cChip")), p.tr("resume"));
  check("an unknown undo shows no note", p.$("#cNote").hidden, true);
  p.click(p.$("#cChip"));
  check("the chip sends its text to this chat", p.last("chat-send"), { type: "chat-send", chat: A, text: p.tr("resume") });
  p.lastRow({ undo: "mine" });
  check("T10: this chat's own write: the undo note", [p.$("#cNote").hidden, txt(p.$("#cNote"))], [false, p.tr("undo_mine")]);
  p.lastRow({ undo: { after: BTITLE } });
  check("T11: a later writer is named, in orange", [txt(p.$("#cNote")), p.$("#cNote").classList.contains("warn")], [p.tr("undo_after", { who: BTITLE }), true]);
  p.lastRow({ undo: { after: "terminal" } });
  check("T11: a terminal is named by its word", txt(p.$("#cNote")).includes(p.tr("sub_terminal")), true);
  p.push({ kind: "busy", busy: true }, A);
  check("while it works there is no chip and no note", [p.$("#cChip").hidden, p.$("#cNote").hidden], [true, true]);
  p.push({ kind: "busy", busy: false }, A);

  p = await thread({ messages: [me(1, "go"), turnRec(2, [{ k: "stopped", text: "", ms: 0 }], 2000, "stopped")] });
  check("T12: stopped keeps the chip", [p.$("#cChip").hidden, txt(p.$("#cChip"))], [false, p.tr("resume")]);
  p = await thread({ messages: [me(1, "hello")] });
  check("a chat with no turn has no chip", p.$("#cChip").hidden, true);
  p.click(p.$("#gBack"));
  check("the list has no chip or note", [p.$("#cChip").hidden, p.$("#cNote").hidden], [true, true]);
}

async function headerAndMenu() {
  let p = await thread({});
  check("no other chat needs the designer: no dot", p.$("#gBack").classList.contains("dot"), false);
  p.list([row(A, { title: "Mine" }), row(B, { title: BTITLE, state: "needs_you" })]);
  check("another chat needs you: the back button has a dot", p.$("#gBack").classList.contains("dot"), true);
  p.list([row(A, { title: "Mine", state: "needs_you" }), row(B)]);
  check("this chat needing you is not another chat", p.$("#gBack").classList.contains("dot"), false);

  p.click(p.$("#gTitle"));
  const inp = p.$("#gThread input.gtitle");
  check("a click on the title edits it in place", [!!inp, inp && inp.value], [true, "Mine"]);
  inp.value = "New name"; p.key("Escape", {}, inp);
  check("Esc cancels, nothing is sent", [p.$$("#gThread input.gtitle").length, p.of("chat-rename").length, txt(p.$("#gTitle"))], [0, 0, "Mine"]);
  p.click(p.$("#gTitle"));
  const i2 = p.$("#gThread input.gtitle"); i2.value = "  New name "; p.key("Enter", {}, i2);
  check("Enter saves the trimmed name", [p.last("chat-rename"), p.$$("#gThread input.gtitle").length], [{ type: "chat-rename", chat: A, title: "New name" }, 0]);
  p.click(p.$("#gTitle"));
  const i3 = p.$("#gThread input.gtitle"); i3.value = "   "; p.key("Enter", {}, i3);
  check("an empty name is not sent", p.of("chat-rename").length, 1);

  check("the meter stays hidden without a ctx", p.$("#gMeter").hidden, true);
  check("the menu is hidden at first", p.$("#gMore").hidden === false && p.$("#gMenu").hidden, true);
  p.click(p.$("#gMore"));
  check("More opens a small menu with Rename and Delete, no modal", [p.$("#gMenu").hidden, p.$$("#gMenu button").map(txt), p.$$("[role=dialog]:not([hidden])").length], [false, [p.tr("menu_rename"), p.tr("menu_delete")], 0]);
  p.click(p.$('#gMenu [data-m="rename"]'));
  check("Rename uses the title edit and closes the menu", [!!p.$("#gThread input.gtitle"), p.$("#gMenu").hidden], [true, true]);
  p.key("Escape", {}, p.$("#gThread input.gtitle"));
  p.click(p.$("#gMore")); p.click(p.$("#gMore"));
  check("More again closes the menu", p.$("#gMenu").hidden, true);
  p.click(p.$("#gMore"));
  p.click(p.$('#gMenu [data-m="delete"]')); p.click(p.$('#gMenu [data-m="delete"]'));
  check("Delete (confirmed) sends chat-delete and returns to the list", [p.last("chat-delete"), p.view()], [{ type: "chat-delete", chat: A }, "list"]);
  check("no script errors", p.errors, []);
}

async function deletedElsewhere() {
  let p = await thread({});
  p.push({ kind: "chats", current: B, chats: [row(B)], pen: null, running: 0 });
  check("an open chat that vanished from the list: back, with the toast", [p.view(), txt(p.$("#cToast")), p.$("#cToast").classList.contains("on")], ["list", p.tr("chat_gone"), true]);

  p = await open({ chats: [row(B)] });
  p.click(p.$("#gNew"));
  p.push({ kind: "opened", chat: Z }, Z);
  p.push({ kind: "chats", current: B, chats: [row(B)], pen: null, running: 0 });
  check("a stale list right after opened does not bounce the new chat", p.view(), "thread");
  p.push({ kind: "chats", current: Z, chats: [row(B), row(Z)], pen: null, running: 0 });
  p.push({ kind: "chats", current: B, chats: [row(B)], pen: null, running: 0 });
  check("once it appeared, its disappearance does", p.view(), "list");
}

async function confirmDelete() {
  let p = await thread({});
  p.click(p.$("#gMore"));
  const del = () => p.$('#gMenu [data-m="delete"]');
  p.click(del());
  check("the first click sends nothing and asks again", [p.of("chat-delete").length, txt(del()), p.view()], [0, p.tr("menu_delete_sure"), "thread"]);
  p.click(del());
  check("a second click within 3 s deletes and returns to the list", [p.last("chat-delete"), p.view()], [{ type: "chat-delete", chat: A }, "list"]);
  check("the deleted chat is gone from the list at once", [p.row(A), p.get("chats.some((c) => c.id === '" + A + "')")], [null, false]);

  p = await thread({});
  p.click(p.$("#gMore")); p.click(del());
  p.advance(3000); p.fire(3000);
  check("after 3 s the item reverts", txt(del()), p.tr("menu_delete"));
  p.click(del());
  check("and the next click does not send", [p.of("chat-delete").length, txt(del())], [0, p.tr("menu_delete_sure")]);
  p.click(p.$("#gMore"));
  p.click(p.$("#gMore"));
  check("closing the menu reverts it", txt(del()), p.tr("menu_delete"));
}

async function hostileThread() {
  const evil = "<img src=x onerror=alert(1)>";
  let p = await thread({ messages: [me(1, "go"), cl(2, "ok"), turnRec(3, [{ k: "done", text: evil + " frames", ms: 1000 }], 2000)] });
  check("a step text is literal", [p.$$("#cMsgs img").length, p.thread().includes(evil)], [0, true]);
  p = await thread({ busy: true });
  phase(p, "tool", evil, 1000);
  check("a phase text is literal", [p.$$("#gThread img").length, txt(p.$("#cStep")).includes(evil)], [0, true]);
  p.push({ kind: "chats", current: A, chats: [row(A, { state: "queued_pen" })], pen: { holder: { id: "chat:" + B, label: evil }, queue: [] }, running: 1 });
  phase(p, "pen_wait", "", 1000, { holder: evil, position: 1 });
  check("a pen holder label is literal", [p.$$("#gThread img").length, txt(p.$("#cStep")).includes(evil)], [0, true]);
  check("no script errors", p.errors, []);
}

async function sharedTick() {
  let p = await thread({ busy: true });
  phase(p, "thinking", "", 12000);
  check("before the tick", live(p).right, p.get("ChatsCore.clock(12000)"));
  p.advance(5000); p.fire(1000);
  check("the shared 1 s interval moves the clock", live(p).right, p.get("ChatsCore.clock(17000)"));
  p.click(p.$("#gBack"));
  p.$("#cTime").textContent = "sentinel"; p.$("#cMsgs").innerHTML = "<i>s</i>";
  p.advance(5000); p.fire(1000);
  check("on the list the tick leaves the thread alone", [txt(p.$("#cTime")), p.$("#cMsgs").innerHTML], ["sentinel", "<i>s</i>"]);
  p = await thread({});
  p.$("#cTime").textContent = "sentinel";
  p.fire(1000);
  check("with no phase the tick leaves it alone", txt(p.$("#cTime")), "sentinel");
}

async function foldedMinors() {
  let p = await thread({ busy: true });
  phase(p, "starting", "", 100);
  check("starting is quiet at first", live(p).quiet, true);
  p.advance(250); p.fire(200);
  check("one re-render at 300 ms, not at the next tick", live(p).quiet, false);

  p = await thread({ messages: [me(1, "go"), turnRec(2, [{ k: "error", text: "Failed", ms: 0 }], 3000, "error")] });
  p.lastRow({ undo: { after: BTITLE } });
  check("an error turn may have written: T11 shows", [p.$("#cNote").hidden, txt(p.$("#cNote"))], [false, p.tr("undo_after", { who: BTITLE })]);
  p.lastRow({ undo: "mine" });
  check("and T10", txt(p.$("#cNote")), p.tr("undo_mine"));
  check("an error turn offers no Continue chip", p.$("#cChip").hidden, true);

  p = await thread({ messages: [me(1, "go"), turnRec(2, [], 1000)] });
  p.ws().close();
  p.click(p.$("#cChip"));
  check("Continue with no bridge says so", [p.$("#cToast").classList.contains("on"), txt(p.$("#cToast"))], [true, p.tr("noBridge")]);
  check("the stop button's label comes from I18N", p.$("#cStop").title, p.tr("stop"));
}

// ── Task 6: pill composer, numbered questions, confirms, peek, the row ⋯ menu ──
const OPTQ = { q: "Which blue for the buttons?", opts: [{ t: "Navy", why: "used on 9 of 12 buttons" }, { t: "Sky", why: "" }, { t: "Both", why: "" }] };
const asking = (p, extra = {}) => thread({ messages: [me(1, "go"), { id: 5, from: "claude", text: "Two things", t: 1700000000, questions: [OPTQ, "How wide?"] }], ...extra });
const typeIn = (p, el, text) => { el.value = text; el.dispatchEvent(new p.w.Event("input", { bubbles: true })); };

async function pillComposer() {
  let p = await thread({ messages: [me(1, "go")] });
  check("the + opens one menu with the four things the old buttons did", [p.$("#cPlusMenu").hidden, p.$$("#cPlusMenu button").length], [true, 4]);
  p.click(p.$("#cPlus"));
  check("a click on + shows it", [p.$("#cPlusMenu").hidden, p.$("#cPlus").getAttribute("aria-expanded")], [false, "true"]);
  p.click(p.$("#cPlus"));
  check("and a second click hides it", p.$("#cPlusMenu").hidden, true);
  p.click(p.$("#cPlus")); p.click(p.$("#gGroups"));
  check("a click elsewhere hides it", p.$("#cPlusMenu").hidden, true);
  p.click(p.$("#cPlus")); p.key("Escape");
  check("Esc hides it and does not stop or answer anything", [p.$("#cPlusMenu").hidden, p.of("chat-stop").length, p.of("chat-send").length], [true, 0, 0]);
  check("the mode button says the mode and is on in a thread", [txt(p.$("#gMode")).includes(p.tr("mode_edit")), p.$("#gMode").disabled], [true, false]);
  check("the idle hint names the mode key, not @ (not built)", [txt(p.$("#cHint")), /@/.test(txt(p.$("#cHint")))], [p.tr("hint_idle") + " · " + p.tr("hint_mode"), false]);
  for (const l of ["uk", "en", "vi"]) check("no @ or ⇧ in the idle hint text itself, " + l, /⇧|@/.test(p.get(`I18N.${l}.hint_idle`)), false);
  check("the idle placeholder", p.$("#cInput").placeholder, p.tr("placeholder"));
  check("the send button is 'send', not stop", [p.$("#cSend").className, p.$("#cSend").getAttribute("aria-label")], ["send", p.tr("send")]);

  p.pm({ type: "context", context: { page: { id: "1:1", name: "Home" }, sel: [{ id: "2:2", name: "Hero" }] } }); await wait();
  p.click(p.$("#cPlus"));
  check("the selection item is on while a selection is sent", [p.$("#cPlusCtx").classList.contains("on"), p.$("#cCtx").hidden], [true, false]);
  p.click(p.$("#cPlusCtx"));
  check("it turns the selection off and closes the menu", [p.$("#cCtx").hidden, p.$("#cPlusMenu").hidden], [true, true]);
  p.click(p.$("#cPlus"));
  check("and shows it off", p.$("#cPlusCtx").classList.contains("on"), false);
  p.click(p.$("#cProj"));
  check("Project context opens the editor", [p.d.documentElement.classList.contains("ctxed-open"), p.$("#cPlusMenu").hidden], [true, true]);

  p = await thread({ messages: [me(1, "go")], busy: true });
  phase(p, "thinking", "", 1000);
  check("running: the hint, the placeholder and the round button follow", [txt(p.$("#cHint")), p.$("#cInput").placeholder, p.$("#cSend").className], [p.tr("hint_busy"), p.tr("ph_more"), "send stop"]);
  p.click(p.$("#cSend"));
  check("the round button stops, naming its chat", [p.last("chat-stop").chat, p.of("chat-send").length], [A, 0]);
  check("stopping: it turns into the spinner", [p.$("#cSend").className, p.$("#cSend").disabled], ["send spin", true]);
  p.type("queue me"); p.submit();
  check("Enter still sends while it runs (the bridge queues)", p.last("chat-send").text, "queue me");

  p = await asking();
  check("a question: the hint and the placeholder", [txt(p.$("#cHint")), p.$("#cInput").placeholder], [p.tr("hint_ask"), p.tr("ph_answer")]);
  p.ws().close(); await wait();
  check("no bridge: type now, it sends later", p.$("#cInput").placeholder, p.tr("ph_offline"));
  check("the send button is 32 and primary-styled by class, not by color", [p.$("#cSend").classList.contains("send"), p.$$("#cCompose .send").length], [true, 1]);
}

async function questionCards() {
  let p = await asking();
  const cards = () => p.$$("#cMsgs .qa");
  check("one card per question, the open ones say who asks and which", [cards().length, txt(cards()[0].querySelector(".qh")), txt(cards()[1].querySelector(".qh"))],
        [2, p.tr("ask_head", { i: 1, n: 2 }), p.tr("ask_head", { i: 2, n: 2 })]);
  const opts = [...cards()[0].querySelectorAll(".qopt")];
  check("options are numbered and the reason is its own line", [opts.map((o) => txt(o.querySelector("kbd"))), txt(opts[0].querySelector(".qwhy")), opts[1].querySelector(".qwhy")], [["1", "2", "3"], "used on 9 of 12 buttons", null]);
  check("the last row of the card is the other-answer field", [cards()[0].querySelector(".qf textarea").placeholder, cards()[1].querySelector(".qf textarea").placeholder], [p.tr("ask_other"), p.tr("yourAnswer")]);
  check("a plain question has no options", cards()[1].querySelectorAll(".qopt").length, 0);
  check("the open card is the warn one", cards()[0].classList.contains("done"), false);

  typeIn(p, p.$("#cInput"), "1"); p.key("1", {}, p.$("#cInput"));
  check("typing 1 in the box does not answer", p.of("chat-send").length, 0);
  p.$("#cInput").value = ""; p.$("#cInput").dispatchEvent(new p.w.Event("input", { bubbles: true }));
  p.key("2");
  check("key 2 outside the box answers option 2 with its question", p.last("chat-send"), { type: "chat-send", chat: A, text: "Sky", answer: { msg: 5, i: 0 } });
  p.key("2");
  check("the same question is not answered twice", p.of("chat-send").length, 1);
  check("the options lock at once", [...p.$$("#cMsgs .qa")[0].querySelectorAll(".qopt")].every((o) => o.disabled), true);
  p.push({ kind: "message", message: { id: 6, from: "me", text: "Sky", t: 1700000000, answer: { msg: 5, i: 0 } } }, A);
  const done = p.$$("#cMsgs .qa")[0];
  check("answered: the plain card, '✓ answered', the chosen option bold with ✓", [done.classList.contains("done"), txt(done.querySelector(".qh")), txt(done.querySelector(".qopt.chosen .qot")), !!done.querySelector(".qopt.chosen svg"), done.querySelectorAll(".qopt.chosen").length], [true, p.tr("ask_done"), "Sky", true, 1]);
  p.key("1");
  check("keys now go to the second question, which has no options: nothing", p.of("chat-send").length, 1);

  p = await asking();
  p.key("3");
  check("up to four options: key 3", p.last("chat-send").text, "Both");
  p = await asking();
  p.key("Escape");
  check("Esc lets Claude choose, with the question's index", p.last("chat-send"), { type: "chat-send", chat: A, text: p.tr("pick_for_me"), answer: { msg: 5, i: 0 } });
  p = await asking();
  p.click(p.$$("#cMsgs .qopt")[0]);
  check("a click on an option answers it", p.last("chat-send"), { type: "chat-send", chat: A, text: "Navy", answer: { msg: 5, i: 0 } });
  p = await asking();
  const f = p.$("#cMsgs .qf textarea"); typeIn(p, f, "Teal"); p.key("Escape", {}, f);
  check("Esc inside a field with words does not throw them away", p.of("chat-send").length, 0);

  p = await thread({ messages: [me(1, "go"), { id: 5, from: "claude", text: "?", t: 1, questions: [OPTQ] }, me(6, "something else")] });
  p.key("1"); p.key("Escape");
  check("the designer wrote something else: the keys leave the stale question alone", p.of("chat-send").length, 0);
  p = await thread({ messages: [me(1, "go"), { id: 5, from: "claude", text: "?", t: 1, questions: [{ q: "<img src=x onerror=alert(1)>?", opts: [{ t: "<b>x</b>", why: "<i>y</i>" }, { t: "z", why: "" }] }] }] });
  check("question, option and reason are text, never markup", [p.$$("#cMsgs .qopt b, #cMsgs .qopt i, #cMsgs .qq img").length, txt(p.$("#cMsgs .qopt .qot"))], [0, "<b>x</b>"]);
  p = await thread({ messages: [me(1, "go"), { id: 5, from: "claude", text: "?", t: 1, questions: [{ q: "A?", opts: "bad" }, { q: 7, opts: [null, { t: 3 }] }, null] }] });
  check("a broken stored question does not break the thread", p.errors, []);
}

async function confirmCards() {
  let p = await thread({ messages: [{ id: 5, from: "claude", text: "ok", t: 1, remember: ["Use 8px grid"] }] });
  const rem = p.$("#cMsgs .rem");
  check("remember: a head, the rule and the buttons Remember then Just this time", [txt(rem.querySelector(".gch")).includes(p.tr("remTitle")), txt(rem.querySelector("p")), [...rem.querySelectorAll("[data-rem]")].map((b) => b.dataset.rem)], [true, "Use 8px grid", ["proj", "skip", "mine"]]);
  check("the two named buttons carry their texts", [txt(rem.querySelector('[data-rem="proj"]')), txt(rem.querySelector('[data-rem="skip"]'))], [p.tr("remProj"), p.tr("remSkip")]);
  p.click(rem.querySelector('[data-rem="skip"]'));
  check("Just this time is a skip, as before", p.last("chat-remember"), { type: "chat-remember", chat: A, mid: 5, i: 0, how: "skip" });
  p = await thread({});
  p.ws().onmessage({ data: JSON.stringify({ type: "project-user", context: "", pending: { by: "Mai", at: "2026-12-01", hash: "h1" } }) }); await wait();
  const card = p.$('#cMsgs [data-kind="pending"]');
  if (!card) { check("the trust card shows", false, true); return; }
  check("trust: the question as a head, who changed it in the sub line, Trust and Preview", [txt(card).includes(p.tr("pendTitle")), txt(card).includes("Mai"), txt(card.querySelector('[data-pend="use"]')), txt(card.querySelector('[data-pend="look"]'))],
        [true, true, p.tr("pendUse"), p.tr("pendLook")]);
  p.click(card.querySelector('[data-pend="use"]'));
  check("Trust approves that version", p.last("project-approve"), { type: "project-approve", hash: "h1" });
}

const PEEKROW = (id, extra = {}) => row(id, Object.assign({ title: "Check tokens", state: "needs_you", sub: "Pick one", ask: { msg: 9, i: 0, q: "Which token set?", opts: ["Core", "Brand"] } }, extra));
async function peekOfAnotherChat() {
  const A_ = row(A, { title: "Mine" });
  let p = await open({ fake: true, chats: [A_, PEEKROW(B)] });
  p.click(p.row(A));
  p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "hi")] }, A);
  check("peekFor: another chat that needs you", p.get(`peekFor(chats, "${A}")`).id, B);
  check("not the open chat itself", p.get(`peekFor(chats, "${B}")`), null);
  check("the newest of several", p.get(`peekFor([{id:"x",state:"needs_you",updated:1},{id:"y",state:"needs_you",updated:5},{id:"z",state:"running",updated:9}], "q")`).id, "y");
  check("the peek shows its name, question and numbered options", [p.$("#gPeek").hidden, txt(p.$("#gPeek")).includes(p.tr("peek_head", { name: "Check tokens" })), txt(p.$("#gPeek")).includes("Which token set?"), p.$$("#gPeek .popt").length, txt(p.$("#gPeek .gopen"))], [false, true, true, 2, p.tr("peek_open")]);
  p.key("1");
  check("key 1 answers that chat, not the open one", p.last("chat-send"), { type: "chat-send", chat: B, text: "Core", answer: { msg: 9, i: 0 } });
  check("the peek folds into one line", [p.$("#gPeek").dataset.state, txt(p.$("#gPeek")).includes(p.tr("peek_done", { name: "Check tokens" })), p.$$("#gPeek .popt").length], ["answered", true, 0]);
  p.push({ kind: "chats", current: A, chats: [A_, PEEKROW(B, { state: "queued_pen", ask: null })], pen: { holder: { id: "chat:" + Z, label: "Other" }, queue: [{ id: "chat:" + B }] }, running: 1 });
  check("it tells the place in the pen's line", txt(p.$("#gPeek")).includes(p.tr("peek_done_pen", { n: 1 })), true);
  p.advance(4000); p.fire(4000);
  check("4 s later it goes away", [p.$("#gPeek").hidden, p.$("#gPeek").dataset.state], [true, ""]);
  check("the open chat was not touched", p.of("chat-send").length, 1);

  p = await open({ fake: true, chats: [A_, PEEKROW(B)] });
  p.click(p.row(A)); p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "hi")] }, A);
  p.click(p.$$("#gPeek .popt")[1]);
  check("a click on option 2 answers it", p.last("chat-send").text, "Brand");
  p = await open({ fake: true, chats: [A_, PEEKROW(B)] });
  p.click(p.row(A)); p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "hi")] }, A);
  p.click(p.$("#gPeek .gopen"));
  check("Open goes to that chat", [p.view(), p.last("chat-load").chat], ["thread", B]);
  check("the peek does not show on the list", (p.click(p.$("#gBack")), p.$("#gPeek").hidden), true);

  p = await open({ fake: true, chats: [A_, PEEKROW(B, { title: "<img src=x onerror=1>", ask: { msg: 9, i: 0, q: "<b>q</b>", opts: ["<i>o</i>", "p"] } })] });
  p.click(p.row(A)); p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "hi")] }, A);
  check("peek texts are escaped", [p.$$("#gPeek img, #gPeek b, #gPeek i").length, txt(p.$("#gPeek .gq"))], [0, "<b>q</b>"]);

  p = await asking({ open: { fake: true, chats: [row(A, { title: "Mine" }), PEEKROW(B)] } });
  p.key("1");
  check("with an open question of its own, the keys answer that one, not the peek", [p.last("chat-send").chat, p.last("chat-send").text], [A, "Navy"]);
  check("no script errors", p.errors, []);
}

async function escEscAndQueued() {
  let p = await thread({ busy: true, messages: [me(1, "go")] });
  phase(p, "thinking", "", 1000);
  p.key("Escape");
  check("one Esc stops nothing", p.of("chat-stop").length, 0);
  p.advance(700); p.key("Escape");
  check("a second one after 600 ms is a new first", p.of("chat-stop").length, 0);
  p.advance(300); p.key("Escape");
  check("Esc Esc within 600 ms stops this chat", [p.of("chat-stop").length, p.last("chat-stop").chat], [1, A]);

  p = await thread({ messages: [me(1, "go"), turnRec(2, [], 1000)] });
  p.key("Escape"); p.key("Escape");
  check("Esc Esc on an idle chat does nothing", p.of("chat-stop").length, 0);

  p = await thread({ busy: true, messages: [me(1, "go")] });
  phase(p, "thinking", "", 1000);
  p.type("do it now");
  p.key("Enter", { metaKey: true }, p.$("#cInput"));
  check("⌘Enter stops the turn first, sends nothing yet", [p.of("chat-stop").length, p.of("chat-send").length, p.$("#cInput").value], [1, 0, ""]);
  p.push({ kind: "busy", busy: false }, A);
  check("and sends once the chat is idle", p.last("chat-send"), { type: "chat-send", chat: A, text: "do it now" });
  p.push({ kind: "busy", busy: true }, A); p.push({ kind: "busy", busy: false }, A);
  check("only once", p.of("chat-send").length, 1);

  p = await thread({ busy: true, messages: [me(1, "go")] });
  phase(p, "thinking", "", 1000);
  check("nothing queued: no chip", p.$("#gQueued").hidden, true);
  p.type("change Profile too"); p.submit();
  p.push({ kind: "message", message: me(2, "change Profile too") }, A);
  check("a message sent while it runs shows as queued", [p.$("#gQueued").hidden, txt(p.$("#gQueued")).includes("change Profile too"), txt(p.$("#gQueued")).startsWith("↳")], [false, true, true]);
  p.push({ kind: "message", message: turnRec(3, [], 1000) }, A);
  check("the turn ends: the agent takes it, the chip clears", p.$("#gQueued").hidden, true);

  p = await thread({ busy: true, messages: [me(1, "go")] });
  p.push({ kind: "message", message: me(2, "one") }, A); p.push({ kind: "message", message: me(3, "two") }, A);
  p.push({ kind: "message", message: turnRec(4, [], 1000) }, A);
  check("two waiting: one turn takes one, the other still shows", [p.$("#gQueued").hidden, txt(p.$("#gQueued")).includes("two")], [false, true]);
  p.push({ kind: "busy", busy: false }, A);
  check("a stop drops what waited", p.$("#gQueued").hidden, true);

  p = await thread({ busy: true, messages: [me(1, "go"), me(2, "later one")] });
  check("a reload while busy shows the waiting one, not the running one", [p.$("#gQueued").hidden, txt(p.$("#gQueued")).includes("later one")], [false, true]);
  p = await thread({ busy: true, messages: [me(1, "go"), me(2, "<img src=x onerror=1>")] });
  check("queued text is text", p.$$("#gQueued img").length, 0);
  check("no script errors", p.errors, []);
}

async function rowMenu() {
  let p = await open({ chats: [row(A, { title: "Alpha" }), row(B, { title: "Beta" })] });
  check("every row has a ⋯ button, a real button so the keyboard reaches it", [p.$$(".grmore").length, p.$(".grmore").tagName, p.$(".grmore").tabIndex], [2, "BUTTON", 0]);
  const more = (id) => p.$(`.grmore[data-more="${id}"]`);
  p.click(more(A));
  check("⋯ opens a small menu in the row, and does not open the chat", [p.view(), p.$$(".grmenu").length, p.of("chat-load").length], ["list", 1, 0]);
  check("the menu has Rename, Change mode and Delete", [...p.$$(".grmenu button")].map((b) => b.dataset.rm), ["rename", "mode", "delete"]);
  p.click(more(A));
  check("⋯ again closes it", p.$$(".grmenu").length, 0);
  p.click(more(A)); p.key("Escape");
  check("Esc closes it", p.$$(".grmenu").length, 0);
  p.click(more(A)); p.click(p.d.body);
  check("a click elsewhere closes it", p.$$(".grmenu").length, 0);
  p.click(more(A)); p.click(p.row(B));
  check("a click on a row still opens that chat, and closes the menu", [p.view(), p.last("chat-load").chat, p.$$(".grmenu").length], ["thread", B, 0]);
  p.click(p.$("#gBack"));

  p.click(more(A)); p.click(p.$('.grmenu [data-rm="rename"]'));
  const inp = () => p.$(".grin");
  check("Rename edits the title in place", [!!inp(), inp().value, p.view(), p.d.activeElement === inp()], [true, "Alpha", "list", true]);
  typeIn(p, inp(), "  Gamma  ");
  p.key("Enter", {}, inp());
  check("Enter saves and sends chat-rename", [p.last("chat-rename"), !!inp()], [{ type: "chat-rename", chat: A, title: "Gamma" }, false]);
  check("the row shows the new title", txt(p.row(A).querySelector(".gt")), "Gamma");
  p.click(more(A)); p.click(p.$('.grmenu [data-rm="rename"]'));
  typeIn(p, inp(), "Nope"); p.key("Escape", {}, inp());
  check("Esc cancels: nothing sent, the title stays", [p.of("chat-rename").length, !!inp(), txt(p.row(A).querySelector(".gt"))], [1, false, "Gamma"]);
  p.click(more(A)); p.click(p.$('.grmenu [data-rm="rename"]'));
  typeIn(p, inp(), "   "); p.key("Enter", {}, inp());
  check("a blank title is not sent", p.of("chat-rename").length, 1);
  p.click(more(A)); p.click(p.$('.grmenu [data-rm="rename"]'));
  typeIn(p, inp(), "Draft");
  p.list([row(A, { title: "Gamma", updated: 1700000100 }), row(B, { title: "Beta" })]);
  check("a new list does not lose the title being edited", [!!inp(), inp() && inp().value], [true, "Draft"]);
  p.key("Escape", {}, inp());

  p.click(more(B));
  const del = () => p.$('.grmenu [data-rm="delete"]');
  p.click(del());
  check("Delete needs a second click: nothing sent, the item asks", [p.of("chat-delete").length, txt(del()), p.row(B) !== null], [0, p.tr("menu_delete_sure"), true]);
  p.list([row(A, { title: "Gamma" }), row(B, { title: "Beta", updated: 1700000200 })]);
  check("a new list keeps the item armed", txt(del()), p.tr("menu_delete_sure"));
  p.click(del());
  check("the second click deletes that chat and drops the row", [p.last("chat-delete"), p.row(B), p.view()], [{ type: "chat-delete", chat: B }, null, "list"]);

  p = await open({ fake: true, chats: [row(A, { title: "Alpha" })] });
  p.click(p.$(".grmore")); p.click(p.$('.grmenu [data-rm="delete"]'));
  p.advance(3000); p.fire(3000);
  check("after 3 s it reverts", txt(p.$('.grmenu [data-rm="delete"]')), p.tr("menu_delete"));
  p = await open({ chats: [row(A, { title: "<img src=x onerror=1>" })] });
  p.click(p.$(".grmore")); p.click(p.$('.grmenu [data-rm="rename"]'));
  check("a hostile title is a value, not markup", [p.$$(".grin").length, p.$$("#gGroups img").length, p.$(".grin").value], [1, 0, "<img src=x onerror=1>"]);
  check("no script errors", p.errors, []);
}

async function startingTimerNeedsASince() {
  const p = await thread({ busy: true });
  let n = 0;
  p.w.eval("var __r = renderLive; renderLive = function () { window.__n = (window.__n || 0) + 1; return __r.apply(this, arguments); }");
  p.push({ kind: "phase", phase: "starting", text: "" }, A);   // a phase event with no `since`
  await wait(60);
  n = p.w.__n || 0;
  check("a missing since falls back to the busy clock: one timer, not a loop", n <= 3, true);
  check("and the line still waits for its 300 ms", p.$("#cTyping").classList.contains("quiet"), true);
}


async function fixRound1() {
  const busyChat = async () => { const p = await thread({ busy: true, messages: [me(1, "go")] }); phase(p, "thinking", "", 1000); return p; };
  const cmdEnter = (p, text) => { p.type(text); p.key("Enter", { metaKey: true }, p.$("#cInput")); };
  let p = await busyChat();
  cmdEnter(p, "do it now");
  p.ws().readyState = 3;
  p.push({ kind: "busy", busy: false }, A);
  check("(a) the bridge is down when the chat goes idle: the text is back, with a toast", [p.$("#cInput").value, p.$("#cToast").classList.contains("on"), p.of("chat-send").length], ["do it now", true, 0]);

  p = await busyChat();
  cmdEnter(p, "waits long");
  p.advance(5000); p.fire(5000);
  check("(b) busy:false never comes and it is still busy: the text is back after the wait", [p.$("#cInput").value, p.of("chat-send").length], ["waits long", 0]);
  p.push({ kind: "busy", busy: false }, A);
  check("and nothing is sent later", p.of("chat-send").length, 0);

  p = await busyChat();
  cmdEnter(p, "idle meanwhile");
  p.push({ kind: "phase", phase: null }, A); p.get("chat.busy = false; phaseEv = null");
  p.advance(5000); p.fire(5000);
  check("(b) idle by the time the wait ends: it is sent", [p.last("chat-send").text, p.$("#cInput").value], ["idle meanwhile", ""]);

  p = await busyChat();
  cmdEnter(p, "leaving");
  p.click(p.$("#gBack"));
  check("(c) going to the list brings the text back, never drops it", [p.$("#cInput").value, p.of("chat-send").length], ["leaving", 0]);
  p.push({ kind: "busy", busy: false }, A);
  check("and the old chat's idle does not send it", p.of("chat-send").length, 0);

  p = await busyChat();
  cmdEnter(p, "old words");
  p.type("new words");
  p.click(p.$("#gBack"));
  check("(c) text typed meanwhile wins, the held one is not lost silently (toast)", [p.$("#cInput").value, p.$("#cToast").classList.contains("on")], ["new words", true]);

  p = await busyChat();
  p.key("Escape"); p.key("Escape", { repeat: true }); p.key("Escape", { repeat: true });
  check("holding Esc does not stop", p.of("chat-stop").length, 0);
  p.key("Escape");
  check("Esc Esc stops once", p.of("chat-stop").length, 1);
  p.key("Escape"); p.key("Escape");
  check("and not again while it is stopping", p.of("chat-stop").length, 1);

  p = await busyChat();
  p.push({ kind: "message", message: me(2, "first") }, A); p.push({ kind: "message", message: me(3, "second") }, A);
  check("the chip shows the one that runs next, with how many more", [txt(p.$("#gQueued")).includes("first"), txt(p.$("#gQueued")).includes("second"), txt(p.$("#gQueued")).endsWith(p.tr("queued_more", { n: 1 }))], [true, false, true]);

  p = await asking();
  p.key("1");
  check("an option answer is locked while sent", [...p.$$("#cMsgs .qopt")].every((o) => o.disabled || o.classList.contains("chosen")), true);
  p.push({ kind: "refused" }, A);
  check("refused: the options can be used again", [...p.$$("#cMsgs .qa")[0].querySelectorAll(".qopt")].every((o) => !o.disabled), true);
  p.key("2");
  check("and a key answers again", p.of("chat-send").length, 2);

  p = await thread({ messages: [me(1, "go"), { id: 5, from: "claude", text: "?", t: 1, questions: ["Plain one?"] }] });
  check("a question with no options does not promise 1-4 keys", txt(p.$("#cHint")), p.tr("hint_idle") + " · " + p.tr("hint_mode"));
  p = await asking();
  check("with options it does", txt(p.$("#cHint")), p.tr("hint_ask"));
  check("the unused CSS is gone", p.get("document.documentElement.outerHTML").includes(".clip:hover"), false);
}

// ── Task 7: notes by error kind, the lost-bridge line, the mini bar, notify, two Task 6 minors ──
const sysMsg = (id, kind, text, extra = {}) => Object.assign({ id, from: "system", text, t: 1700000000, error: kind !== "lost", kind }, extra);
const errTurn = (id) => turnRec(id, [{ k: "error", text: "Failed", ms: 0 }], 1000, "error");

async function errorNotes() {
  let p = await thread({ messages: [me(1, "go"), sysMsg(2, "rate_limit", "Limit used\nresets 5pm", { until: "17:00" }), errTurn(3)] });
  p.lastRow({ state: "error", err: { kind: "rate_limit", until: "17:00" } });
  const tb = p.$("#gBandT");
  check("rate limit: the red band names the time", [tb.hidden, tb.className.includes("off"), txt(tb).includes(p.tr("band_limit_until", { until: "17:00" }))], [false, true, true]);
  check("the gray note says what is kept", [p.thread().includes(p.tr("note_kept")), !!p.$("#cMsgs .gnote:not(.err)"), p.$$("#cMsgs .msg.system").length], [true, true, 0]);
  check("and the chip continues", [p.$("#cChip").hidden, txt(p.$("#cChip"))], [false, p.tr("resume")]);
  p.click(p.$("#cChip"));
  check("the chip sends the continue text to this chat", p.last("chat-send"), { type: "chat-send", chat: A, text: p.tr("resume") });
  p.lastRow({ state: "error", err: { kind: "rate_limit" } });
  check("no time: the band drops the 'until'", [txt(p.$("#gBandT")).includes(p.tr("band_limit")), txt(p.$("#gBandT")).includes("17:00")], [true, false]);
  p.lastRow({ state: "error", err: { kind: "rate_limit", until: "<img src=x onerror=1>" } });
  check("a hostile time is text", p.$$("#gBandT img").length, 0);
  p.lastRow({ state: "error", err: { kind: "rate_limit", until: "17:00" } });
  p.click(p.$("#gBack"));
  p.list([row(A, { state: "error", err: { kind: "rate_limit", until: "17:00" } }), row(B)]);
  check("the list band adds that waiting chats will not run", [p.$("#gBand").hidden, txt(p.$("#gBand")).includes(p.tr("band_limit_wait")), txt(p.$("#gBand")).includes(p.tr("band_limit_until", { until: "17:00" }))], [false, true, true]);
  p.list([row(A, { state: "idle" }), row(B)]);
  check("a chat that is not in error leaves no limit band", p.$("#gBand").hidden, true);

  p = await thread({ messages: [me(1, "make it blue"), sysMsg(2, "died", "Claude Code stopped (code 137). boom\nline two", { code: 137, log: "boom\nline two" }), errTurn(3)] });
  check("died: the red note has the exit code", [p.thread().includes(p.tr("note_died", { n: 137 })), !!p.$("#cMsgs .gnote.err")], [true, true]);
  check("the log is folded, with a visible mark", [p.thread().includes("boom"), txt(p.$(".glogbtn")).includes(p.tr("note_log")), p.$(".glogbtn").getAttribute("aria-expanded")], [false, true, "false"]);
  p.click(p.$(".glogbtn"));
  check("a click opens the log", [p.thread().includes("boom"), p.thread().includes("line two"), p.$(".glogbtn").getAttribute("aria-expanded")], [true, true, "true"]);
  check("the chip re-runs the turn", txt(p.$("#cChip")), p.tr("chip_rerun"));
  p.click(p.$("#cChip"));
  check("it sends the last message of mine, with the chat id", p.last("chat-send"), { type: "chat-send", chat: A, text: "make it blue" });
  p = await thread({ messages: [me(1, "go"), sysMsg(2, "died", "Агент зупинився.", { code: 9, log: "stderr line" }), errTurn(3)] });
  check("died: the code and the log come from their fields, not from the text", [p.thread().includes(p.tr("note_died", { n: 9 })), p.thread().includes("stderr line")], [true, false]);
  p.click(p.$(".glogbtn"));
  check("and the log opens", p.thread().includes("stderr line"), true);
  p = await thread({ messages: [me(1, "go"), sysMsg(2, "died", "Old text (code 5).\nold tail"), errTurn(3)] });
  check("old history with no code field: the note still draws, without a code, the log foldable", [p.thread().includes(p.tr("note_died_nocode")), p.thread().includes("old tail"), !!p.$(".glogbtn")], [true, false, true]);
  check("the died note does not name a provider", [p.tr("note_died", { n: 1 }).toLowerCase().includes("claude"), p.tr("note_died_nocode").toLowerCase().includes("claude")], [false, false]);
  p = await thread({ messages: [me(1, "first"), cl(2, "ok"), me(3, "second"), sysMsg(4, "died", "Claude Code stopped.", { code: 1 }), errTurn(5)] });
  p.click(p.$("#cChip"));
  check("the LAST message of mine", p.last("chat-send").text, "second");
  check("no tail: no fold button", p.$$(".glogbtn").length, 0);
  p = await thread({ messages: [sysMsg(2, "died", "Claude Code stopped. x", { code: 1 }), errTurn(3)] });
  check("no message of mine: the chip is hidden", p.$("#cChip").hidden, true);
  p = await thread({ messages: [me(1, "go"), sysMsg(2, "died", "stopped", { code: 1, log: "<img src=x onerror=1>" }), errTurn(3)] });
  p.click(p.$(".glogbtn"));
  check("a hostile log is text", p.$$("#cMsgs img").length, 0);
  p = await thread({ messages: [me(1, "go"), sysMsg(2, "died", "stopped", { code: 1 }), errTurn(3), me(4, "again")] });
  check("a new message of mine takes the chip away", p.$("#cChip").hidden, true);

  p = await thread({ messages: [me(1, "go"), sysMsg(2, "authentication_failed", "Claude Code is not logged in."), errTurn(3)] });
  check("not logged in: a mono command block", txt(p.$("#cMsgs .gcmd")), "$ claude /login");
  check("gray note, and the chip is Send again", [!!p.$("#cMsgs .gnote:not(.err)"), txt(p.$("#cChip"))], [true, p.tr("chip_resend")]);
  p.click(p.$("#cChip"));
  check("it resends my last message", p.last("chat-send"), { type: "chat-send", chat: A, text: "go" });

  p = await thread({ messages: [me(1, "go"), sysMsg(2, "lost", "Old conversation not found"), cl(3, "Hi")] });
  check("lost: a gray note, not an error", [p.thread().includes(p.tr("note_lost")), !!p.$("#cMsgs .gnote:not(.err)"), p.$$("#cMsgs .msg.system").length, p.$("#cChip").hidden], [true, true, 0, true]);

  p = await thread({ messages: [me(1, "go"), sysMsg(2, "server_error", "The Claude server does not answer now.\nAPI Error: 529"), errTurn(3)] });
  check("any other kind: the red note, the error sentence first", [p.$$("#cMsgs .msg.system").length, p.$("#cMsgs .msg.system").textContent.startsWith("The Claude server")], [1, true]);
  check("no script errors", p.errors, []);
}

async function lostBridgeMidTurn() {
  const p = await thread({ busy: true, messages: [me(1, "go")] });
  phase(p, "tool", "Edit header", 1000);
  p.ws().close();
  const tb = p.$("#gBandT");
  check("N10: a red band on the chat screen, with Retry", [tb.hidden, tb.className.includes("off"), txt(tb).includes(p.tr("band_off")), !!p.$("#gBandT [data-act=retry]")], [false, true, true, true]);
  check("the running line becomes the lost line with a countdown", [txt(p.$("#cLead")), txt(p.$("#cStep")).includes(p.tr("lost_line", { host: "localhost:8787" })), txt(p.$("#cTime"))], ["✕", true, p.tr("lost_retry", { n: 2 })]);
  check("a gray note: the turn still runs at the bridge", txt(p.$("#cNote")), p.tr("lost_note"));
  p.advance(1000); p.fire(1000);
  check("the countdown follows the reconnect timer", txt(p.$("#cTime")), p.tr("lost_retry", { n: 1 }));
  const n = p.sockets.length;
  p.click(p.$("#gBandT [data-act=retry]"));
  check("Retry connects again", p.sockets.length, n + 1);
  check("while connecting there is no timer: no countdown part", txt(p.$("#cTime")), "");
  await wait(20);
  check("reconnected: the band and the ✕ step are gone", [p.$("#gBandT").className.includes("off"), txt(p.$("#cLead")) === "✕", txt(p.$("#cStep")).includes(p.tr("lost_line", { host: "localhost:8787" })), txt(p.$("#cNote"))], [false, false, false, ""]);

  const q = await thread({ busy: true, messages: [me(1, "go")] });
  phase(q, "tool", "Edit", 1000);
  q.ws().close();
  q.fire(2000);
  check("the timer fired: no countdown until the next close", txt(q.$("#cTime")), "");
  await wait(20);
  check("it connected by itself and cleared the line", [txt(q.$("#cStep")).includes(q.tr("lost_line", { host: "localhost:8787" })), q.$("#gBandT").className.includes("off")], [false, false]);
}

async function miniBar() {
  let p = await open({ mode: "bar", fake: true, chats: [row(A, { state: "needs_you", title: "Audit" }), row(B)] });
  const mini = () => p.get("ChatsCore.mini(chats, connState(), t)");
  const m = mini();
  check("the bar shows Figmosha, the mini glyph and the mini text", [txt(p.$("#bar #mini b")), txt(p.$("#bar #mini .mch")), txt(p.$("#bar #mini .mtx"))], ["Figmosha", m.ch, m.text]);
  check("it is a button the keyboard reaches", [p.$("#mini").tagName, p.$("#mini").tabIndex, !!p.$("#mini").getAttribute("aria-label")], ["BUTTON", 0, true]);
  p.list([row(A, { state: "error", title: "Export SVG" }), row(B)]);
  check("an error shows ✕ and the title", [txt(p.$("#mini .mch")), txt(p.$("#mini .mtx"))], ["✕", p.tr("mini_err", { title: "Export SVG" })]);
  p.list([row(A, { state: "needs_you", title: "<img src=x onerror=1>" }), row(B)]);
  check("a hostile title is text", p.$$("#bar img").length, 0);

  const go = (id) => { p.pm({ type: "ui-mode", mode: "chat" }); };
  p = await open({ mode: "bar", fake: true, chats: [row(A, { state: "needs_you" }), row(B)] });
  p.click(p.$("#mini"));
  check("a click asks code.js for the chat window", p.code("ui-mode").pop(), { type: "ui-mode", mode: "chat" });
  go();
  check("one chat needs me: its thread opens", [p.view(), p.last("chat-load").chat], ["thread", A]);

  p = await open({ mode: "bar", fake: true, chats: [row(A, { state: "needs_you" }), row(B, { state: "needs_you" })] });
  p.click(p.$("#mini")); go();
  check("more than one: the list", [p.view(), p.of("chat-load").length], ["list", 0]);

  p = await open({ mode: "bar", fake: true, chats: [row(A), row(B)] });
  p.click(p.$("#mini")); go();
  check("none and no chat opened before: the list", p.view(), "list");
  p.click(p.row(B));
  p.pm({ type: "ui-mode", mode: "bar" });
  p.click(p.$("#mini")); go();
  check("none: the chat opened last", [p.view(), p.last("chat-load").chat], ["thread", B]);
  p.click(p.$("#gBack"));
  p.pm({ type: "ui-mode", mode: "bar" });
  p.click(p.$("#mini")); go();
  check("none, and the thread was closed: the list", p.view(), "list");

  p = await open({ mode: "bar", fake: true, chats: [row(A, { state: "needs_you" }), row(B)] });
  p.click(p.$("#mini"));
  p.list([row(B)]);
  go();
  check("the chat was deleted meanwhile: the list", p.view(), "list");
  p.pm({ type: "ui-mode", mode: "bar" }); p.pm({ type: "ui-mode", mode: "chat" });
  check("later switches do not repeat the old click", p.view(), "list");

  p = await open({ mode: "bar", fake: true, chats: [row(A), row(B)] });
  p.pm({ type: "ui-mode", mode: "chat" });
  p.pm({ type: "open-chat", chat: B });
  check("open-chat opens that chat", [p.view(), p.last("chat-load").chat], ["thread", B]);
  p.pm({ type: "open-chat", chat: Z });
  check("a chat that is gone: the list", p.view(), "list");
  p.pm({ type: "open-chat", chat: { bad: 1 } });
  check("garbage is ignored", [p.view(), p.errors], ["list", []]);
}

async function navBeforeBoot() {
  // The plugin opens on the thread it closed on (lastChat); a notify button or a mini bar click that came first wins.
  let p = await open({ fake: true, chats: null, skipLast: true });
  p.pm({ type: "open-chat", chat: B });
  p.list([row(A), row(B)]);
  p.pm({ type: "chat-last", chat: A });
  await wait();
  check("open-chat before boot is honoured over the remembered chat", [p.view(), p.last("chat-load").chat], ["thread", B]);
  p = await open({ fake: true, mode: "bar", chats: null, skipLast: true });
  p.click(p.$("#mini"));
  p.pm({ type: "ui-mode", mode: "chat" });
  p.list([row(A, { state: "needs_you" }), row(B)]);
  p.pm({ type: "chat-last", chat: B });
  await wait();
  check("a mini bar click before boot is honoured too (the list: nothing needed me then)", [p.view(), p.of("chat-load").length], ["list", 0]);
  p = await open({ fake: true, mode: "bar", chats: [row(A, { state: "needs_you" }), row(B)], skipLast: true });
  p.click(p.$("#mini"));
  p.pm({ type: "ui-mode", mode: "chat" });
  p.pm({ type: "chat-last", chat: B });
  await wait();
  check("a click on a chat that needs me, before code.js answers: that chat, not the remembered one", [p.view(), p.last("chat-load").chat], ["thread", A]);
}

async function notifyEvents() {
  let p = await open({ mode: "bar", fake: true, chats: [row(A, { state: "needs_you" }), row(B, { state: "running" })] });
  check("the first chats event after open never notifies", p.code("notify").length, 0);
  p.list([row(A, { state: "needs_you" }), row(B, { state: "done_unseen", updated: 1700000100, title: "Rename <layers>" })]);
  check("a chat that turns done_unseen: one notify, plain text with its title",
        p.code("notify"), [{ type: "notify", text: p.tr("ntf_done", { title: "Rename <layers>" }), chat: B }]);
  p.list([row(A, { state: "needs_you" }), row(B, { state: "done_unseen", updated: 1700000100, title: "Rename <layers>" })]);
  check("the same event again: no second one", p.code("notify").length, 1);
  p.list([row(A, { state: "idle" }), row(B, { state: "running", updated: 1700000200 })]);
  p.list([row(A, { state: "needs_you", updated: 1700000300, title: "Audit" }), row(B, { state: "error", updated: 1700000300, title: "Export" })]);
  check("needs_you and error each notify", p.code("notify").slice(1).map((m) => [m.text, m.chat]), [[p.tr("ntf_needs", { title: "Audit" }), A], [p.tr("ntf_error", { title: "Export" }), B]]);
  p.list([row(A, { state: "idle" }), row(B, { state: "idle" })]);
  p.list([row(A, { state: "needs_you", updated: 1700000300, title: "Audit" }), row(B)]);
  check("the same (chat, state, updated) is told once", p.code("notify").length, 3);
  p.list([row(A, { state: "idle" }), row(B)]);
  p.list([row(A, { state: "needs_you", updated: 1700000400, title: "Audit" }), row(B)]);
  check("a new update of it is told again", p.code("notify").length, 4);
  p.list([row(A, { state: "running" }), row(B)]);
  p.list([row(A, { state: "stopped", updated: 1700000500 }), row(B)]);
  check("other states never notify", p.code("notify").length, 4);

  p.pm({ type: "ui-mode", mode: "chat" });
  p.list([row(A, { state: "running" }), row(B)]);
  p.list([row(A, { state: "done_unseen", updated: 1700000600 }), row(B)]);
  check("open as chat: no notify", p.code("notify").length, 4);
  check("no script errors", p.errors, []);
}

async function taskSixMinors() {
  let p = await asking();
  p.key("1");
  p.get("answerOpen({ msg: 5, i: 1 }, 'wide')");
  check("two answers sent", p.get("[...qSent].sort().join()"), "5-0,5-1");
  p.push({ kind: "refused" }, B);
  check("a refusal of another chat touches nothing", p.get("[...qSent].sort().join()"), "5-0,5-1");
  p.push({ kind: "refused" }, A);
  check("a refusal clears only the answer that was refused", p.get("[...qSent].sort().join()"), "5-0");
  p.push({ kind: "refused" }, A);
  check("a second refusal has nothing more to clear", p.get("[...qSent].sort().join()"), "5-0");

  const run = async () => { const q = await thread({ messages: [me(1, "go")] }); phase(q, "thinking", "", 1000); return q; };
  p = await run();
  check("running from the phase only", p.get("[chat.busy, running_()]"), [false, true]);
  p.key("Escape"); p.key("Escape");
  check("Esc Esc stops once", p.of("chat-stop").length, 1);
  p.key("Escape"); p.key("Escape");
  check("it is stopping: no second stop", p.of("chat-stop").length, 1);
  p.advance(5000); p.fire(5000);
  check("the stop was lost: after 5 s stopping lets go", [p.get("stopping"), p.$("#cStop").disabled], [false, false]);
  p.key("Escape"); p.key("Escape");
  check("so Esc Esc can try again", p.of("chat-stop").length, 2);
  p.advance(2000); p.fire(5000);
  check("the old timer does not cut a fresh stop short", p.get("stopping"), true);

  p = await run();
  p.click(p.$("#cStop"));
  p.push({ kind: "phase", phase: null }, A);
  check("a phase event that says idle ends stopping", [p.get("stopping"), p.of("chat-stop").length], [false, 1]);
}

// The final review of plan 2: what the bridge's real data and a lost connection showed.
async function finalFixes() {
  // One @keyframes per name: a second `spin` made the bar's busy icon slide instead of turn.
  let p = await open();
  const css = p.$$("style").map((e) => e.textContent).join("\n");
  const names = [...css.matchAll(/@keyframes\s+([\w-]+)/g)].map((m) => m[1]);
  check("no keyframes name is defined twice", names.filter((n, i) => names.indexOf(n) !== i), []);
  const used = [...css.matchAll(/animation:\s*([\w-]+)/g)].map((m) => m[1]).filter((n) => !/^(none|inherit|initial)$/.test(n));
  check("every animation names a defined keyframes", used.filter((n) => !names.includes(n)), []);

  // Offline: the composer's text is held and sent once, to its own chat, when the bridge is back and the chat loaded.
  const hist = () => ({ kind: "history", busy: false, activity: [], messages: [me(1, "go")] });
  p = await thread({ messages: [me(1, "go")] });
  p.ws().close();
  p.type("later"); p.submit();
  check("offline: nothing is sent, the field is empty, the toast says it is held", [p.of("chat-send").length, p.$("#cInput").value, txt(p.$("#cToast"))], [0, "", p.tr("heldOffline")]);
  p.fire(2000); await wait(20);
  check("reconnected: the chat reloads, and the text waits for it", [p.last("chat-load").chat, p.of("chat-send").length], [A, 0]);
  p.push(hist(), A);
  check("loaded: the text goes to the chat it was typed for, once", p.of("chat-send").map((m) => [m.chat, m.text]), [[A, "later"]]);
  p.push(hist(), A);
  check("a second history does not send it again", p.of("chat-send").length, 1);

  p = await thread({ messages: [me(1, "go")] });
  p.ws().close();
  p.type("for A"); p.submit();
  p.click(p.$("#gBack")); p.click(p.row(B));
  p.fire(2000); await wait(20);
  p.push(hist(), B);
  check("offline then another chat: the text is kept, not sent there", p.of("chat-send").length, 0);
  p.click(p.$("#gBack")); p.click(p.row(A));
  p.push(hist(), A);
  check("opening its own chat sends it there", p.of("chat-send").map((m) => [m.chat, m.text]), [[A, "for A"]]);

  p = await open({ fake: true });
  p.ws().close();
  check("the list composer shows the offline placeholder too", p.$("#cInput").placeholder, p.tr("ph_offline"));
  p.type("new work"); p.submit();
  p.fire(2000); await wait(20);
  check("from the list: a new chat is asked for after the reconnect, once", p.of("chat-new").length, 1);
  p.push({ kind: "opened", chat: Z }, Z);
  check("and the text goes to that chat", p.of("chat-send").map((m) => [m.chat, m.text]), [[Z, "new work"]]);

  // Keys act on the chat only when it is in front: settings, the workflow screen and the context editor cover it.
  for (const cover of ["settings-open", "wf-open", "ctxed-open"]) {
    p = await asking();
    p.d.documentElement.classList.add(cover);
    p.key("1"); p.key("Escape");
    check(cover + ": a number key and Esc send nothing", p.of("chat-send").length, 0);
    p.d.documentElement.classList.remove(cover);
    p.key("1");
    check(cover + " closed: the number key answers again", p.of("chat-send").length, 1);
  }
  p = await thread({ busy: true, messages: [me(1, "go")] });
  phase(p, "thinking", "", 1000);
  p.d.documentElement.classList.add("settings-open");
  p.key("Escape"); p.key("Escape");
  check("Esc Esc behind settings stops nothing", p.of("chat-stop").length, 0);

  // A chat that waits for the pen, opened (or reloaded) after the phase event: the bridge's history carries it.
  const waiting = { phase: "pen_wait", text: "", since: NOW - 5000, pen: { holder: "Audit", position: 2 } };
  const penEv = (queue) => ({ kind: "chats", current: A, chats: [row(A, { title: "Mine", state: "queued_pen", phase: "pen_wait" }), row(B, { title: "Audit", state: "holding" })], pen: { holder: { id: "chat:" + B, label: "Audit" }, queue }, running: 2 });
  p = await thread({ busy: true, messages: [me(1, "go")] });
  p.push(Object.assign({ kind: "history", busy: true, activity: [], messages: [me(1, "go")] }, { phase: waiting }), A);
  check("history with a phase: the wait names the holder and the place", live(p).text, p.tr("pen_wait_line", { who: "Audit", n: 2 }));
  p.push(penEv([{ id: "chat:" + A, label: "Mine" }]), undefined);
  check("and the See link opens the holder", [p.$$("#cStep .gsee").length, p.$("#cStep .gsee").dataset.chat], [1, B]);

  p = await thread({ busy: true, messages: [me(1, "go")] });
  p.push(penEv([{ id: "chat:" + B, label: "Audit" }, { id: "chat:" + A, label: "Mine" }]), undefined);
  p.push({ kind: "history", busy: true, activity: [], messages: [me(1, "go")] }, A);
  check("history without a phase: the holder and place come from the file's pen", [live(p).text.startsWith(p.tr("pen_wait_line", { who: "Audit", n: 2 })), p.$$("#cStep .gsee").length], [true, 1]);

  // A refusal names its request: only a send, or a new chat, gives text back.
  p = await thread({ messages: [me(1, "go")] });
  p.type("hello"); p.submit();
  check("sent: the composer is empty", p.$("#cInput").value, "");
  p.push({ kind: "refused", error: BADCHAT, for: "chat-seen" }, A);
  p.push({ kind: "refused", error: BADCHAT, for: "chat-stop" }, B);
  check("a refused seen or stop: no toast, the composer stays empty", [p.$("#cToast").classList.contains("on"), p.$("#cInput").value], [false, ""]);
  p = await asking();
  p.key("1");
  p.push({ kind: "refused", error: BADCHAT, for: "chat-seen" }, A);
  check("a refused seen does not unlock the answer", p.get("[...qSent].join()"), "5-0");
  p.push({ kind: "refused", error: "x", for: "chat-send" }, B);
  check("a refused send of another chat touches nothing here", [p.get("[...qSent].join()"), p.$("#cInput").value], ["5-0", ""]);
  p.push({ kind: "refused", error: "x", for: "chat-send" }, A);
  check("a refused send of this chat gives the answer back", p.get("[...qSent].join()"), "");
  p = await open({ fake: true });
  p.type("fresh"); p.submit();
  p.push({ kind: "refused", error: "x", for: "chat-new" });
  check("a refused chat-new gives the text back", [p.$("#cInput").value, txt(p.$("#cToast"))], ["fresh", p.tr("notSent")]);

  // A save that finishes in another chat still names the chat that asked.
  p = await thread({ messages: [{ id: 5, from: "claude", text: "ok", t: 1, remember: ["a fact"] }] });
  p.click(p.$('#cMsgs [data-rem="mine"]'));
  p.click(p.$("#gBack")); p.click(p.row(B));
  p.ws().onmessage({ data: JSON.stringify({ type: "project-user", context: "", saved: true }) });
  check("the remember answer goes to the chat that asked", p.last("chat-remember"), { type: "chat-remember", chat: A, mid: 5, i: 0, how: "mine" });

  // The bar is not looking: a finished chat stays unseen until the window opens.
  p = await open({ mode: "bar", last: A });
  check("the bar opens its last chat without marking it seen", [p.last("chat-load").chat, p.of("chat-seen").length], [A, 0]);
  p.pm({ type: "ui-mode", mode: "chat" }); await wait();
  check("opening the window as a chat marks the open chat seen", p.of("chat-seen").map((m) => m.chat), [A]);

  // A title edited in place survives the pushes of the bridge.
  p = await open({ fake: true });
  p.get(`startRowEdit("${A}")`);
  const input = p.$(".grin");
  typeIn(p, input, "My new name");
  p.list([row(A, { sub: "reading", updated: 1700000100 }), row(B)]);
  check("a list push keeps the field, its value and the focus", [p.$(".grin") === input, input.value, p.d.activeElement === input], [true, "My new name", true]);
  p.key("Enter", {}, input);
  check("Enter saves it", p.last("chat-rename"), { type: "chat-rename", chat: A, title: "My new name" });

  // Search finds a chat opened from a thread, with no list in between.
  p = await open({ fake: true });
  p.click(p.row(A));
  p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "a needle here")] }, A);
  check("the opened chat is searchable at once", p.get(`hasText("${A}", "needle")`), true);
  check("no script errors", p.errors, []);
}

// ── plan 3, task 6: mode menu, plan gate, changes card, context meter ──
const plan3 = (id, state, steps = ["Rename frames", "Fix padding", "Bind colors"]) => ({ id, from: "claude", text: "Here is the plan", t: 1700000000, plan: steps, plan_state: state });
const menuItems = (p) => p.$$("#gModeMenu [role=menuitemradio]");
const shiftTab = (p) => p.key("Tab", { shiftKey: true }, p.$("#cInput"));
const providersEv = (p, settings) => p.push({ kind: "providers", providers: [
  { id: "claude", name: "Claude Code", models: [{ id: "sonnet", name: "Sonnet", efforts: ["low", "high"] }] },
  { id: "codex", name: "Codex", models: [{ id: "gpt-9", name: "GPT Nine", efforts: ["low", "medium", "high"] }] }], settings }, A);
const ren = (i) => ({ id: "9:" + i, kind: "rename", from: "Old/" + i, to: "New/" + i });

async function modeMenu() {
  let p = await thread({ messages: [me(1, "go")] });
  p.lastRow({ mode: "edit", level: null, state: "idle" });
  check("the mode button names the row's mode, and is on", [txt(p.$("#gMode")).includes(p.tr("mode_edit")), p.$("#gMode").disabled], [true, false]);
  p.lastRow({ mode: "plan" });
  check("it follows the row's mode", txt(p.$("#gMode")).includes(p.tr("mode_plan")), true);
  p.lastRow({ mode: "edit" });
  check("the menu is closed at first", p.$("#gModeMenu").hidden, true);
  p.click(p.$("#gMode"));
  check("a click opens it with three modes and two levels", [p.$("#gModeMenu").hidden, menuItems(p).length], [false, 5]);
  check("the current mode is checked, no level is", menuItems(p).map((el) => el.getAttribute("aria-checked")), ["true", "false", "false", "false", "false"]);
  check("it shows the mode key hint and the section titles", [txt(p.$("#gModeMenu")).includes(p.tr("hint_mode")), txt(p.$("#gModeMenu")).includes(p.tr("mode_label")), txt(p.$("#gModeMenu")).includes(p.tr("level_label"))], [true, true, true]);
  check("each mode has a subline", menuItems(p).slice(0, 3).map((el) => txt(el).includes(p.tr("md_" + el.dataset.md + "_sub"))), [true, true, true]);
  check("Claude levels name Sonnet and Opus", [txt(menuItems(p)[3]).includes("Sonnet"), txt(menuItems(p)[4]).includes("Opus")], [true, true]);
  p.click(menuItems(p)[1]);
  check("picking a mode sends chat-mode for this chat only", [p.last("chat-mode"), p.$("#gModeMenu").hidden], [{ type: "chat-mode", chat: A, mode: "plan" }, true]);
  check("the button follows at once", txt(p.$("#gMode")).includes(p.tr("mode_plan")), true);
  p.click(p.$("#gMode")); p.click(menuItems(p)[3]);
  check("picking a level sends the level only", p.last("chat-mode"), { type: "chat-mode", chat: A, level: "fast" });
  p.lastRow({ mode: "plan", level: "fast" });
  p.click(p.$("#gMode"));
  check("the chosen level is checked", menuItems(p).map((el) => el.getAttribute("aria-checked")), ["false", "true", "false", "true", "false"]);
  p.click(menuItems(p)[3]);
  check("picking the checked level goes back to the general settings (null)", p.last("chat-mode"), { type: "chat-mode", chat: A, level: null });
  p.click(p.$("#gMode")); p.key("Escape");
  check("Esc closes the menu and stops nothing", [p.$("#gModeMenu").hidden, p.of("chat-stop").length], [true, 0]);
  p.click(p.$("#gMode")); p.click(p.$("#gGroups"));
  check("a click elsewhere closes it", p.$("#gModeMenu").hidden, true);

  // Shift+Tab cycles edit -> plan -> ask -> edit
  p = await thread({ messages: [me(1, "go")] });
  p.lastRow({ mode: "edit" });
  shiftTab(p);
  check("shift+tab cycles the mode", p.last("chat-mode").mode, "plan");
  shiftTab(p); check("then ask", p.last("chat-mode").mode, "ask");
  shiftTab(p); check("then edit again", p.last("chat-mode").mode, "edit");
  check("the key hint names it", txt(p.$("#cHint")).includes(p.tr("hint_mode")), true);
  p.key("Tab", {}, p.$("#cInput"));
  check("plain Tab changes nothing", p.of("chat-mode").length, 3);

  // a change while busy says it applies from the next turn, until the turn ends
  p = await thread({ messages: [me(1, "go")], busy: true });
  p.lastRow({ mode: "edit", state: "running" });
  check("no note before a change", p.$("#cModeNote").hidden, true);
  p.click(p.$("#gMode")); p.click(menuItems(p)[2]);
  check("a mode changed mid-turn shows the next-turn note", [p.$("#cModeNote").hidden, txt(p.$("#cModeNote"))], [false, p.tr("mode_next")]);
  p.lastRow({ mode: "ask", state: "running" });
  check("the note stays while the turn runs", p.$("#cModeNote").hidden, false);
  p.push({ kind: "busy", busy: false }, A);
  p.lastRow({ mode: "ask", state: "idle" });
  check("it goes when the turn ends", p.$("#cModeNote").hidden, true);

  // Codex: the sublines name the default model and the effort, or a generic line
  p = await thread({ messages: [me(1, "go")] });
  p.lastRow({ mode: "edit" });
  providersEv(p, { provider: "codex", model: "gpt-9", effort: "medium" });
  p.click(p.$("#gMode"));
  check("Codex levels name the model and the effort from the providers list", [txt(menuItems(p)[3]).includes("GPT Nine"), txt(menuItems(p)[3]).includes(p.tr("eff_low")), txt(menuItems(p)[4]).includes(p.tr("eff_high")), /Sonnet|Opus/.test(txt(p.$("#gModeMenu")))], [true, true, true, false]);
  p.key("Escape");
  providersEv(p, { provider: "codex", model: "gone", effort: "medium" });
  p.click(p.$("#gMode"));
  check("with no model data it is a generic line, no model names", [txt(menuItems(p)[3]).includes(p.tr("lv_codex_sub", { effort: p.tr("eff_low") })), /GPT|Sonnet|Opus/.test(txt(p.$("#gModeMenu")))], [true, false]);

  // the list row's menu
  p = await open({ chats: [row(A, { mode: "plan" }), row(B, { mode: "edit" })] });
  p.click(p.$(`.grmore[data-more="${B}"]`));
  check("the row menu has Change mode", p.$$(".grmenu [data-rm]").map((b) => b.dataset.rm), ["rename", "mode", "delete"]);
  p.click(p.$('.grmenu [data-rm="mode"]'));
  check("it opens the same choices for that row", [p.$$(".grmenu [role=menuitemradio]").length, p.$$(".grmenu [role=menuitemradio]").map((el) => el.getAttribute("aria-checked")).slice(0, 3)], [5, ["true", "false", "false"]]);
  p.click(p.$$(".grmenu [role=menuitemradio]")[2]);
  check("a pick sends chat-mode for that row, and closes the menu", [p.last("chat-mode"), p.$$(".grmenu").length], [{ type: "chat-mode", chat: B, mode: "ask" }, 0]);
  check("no script errors", p.errors, []);
}

async function planGate() {
  let p = await thread({ messages: [me(1, "plan it"), plan3(2, "pending")] });
  p.lastRow({ mode: "plan", state: "needs_you", ask: null, plan: true });
  check("pending plan shows the gate with its numbered steps", [p.$(".plan-gate") != null, p.$$(".plan-gate li").map(txt)], [true, ["Rename frames", "Fix padding", "Bind colors"]]);
  check("the gate head says it waits for the designer", txt(p.$(".plan-gate")).includes(p.tr("plan_head")), true);
  check("three buttons, approve is primary", [p.$$(".plan-gate button").length, p.$(".plan-gate [data-act=approve]").classList.contains("primary")], [3, true]);
  check("the header says the plan waits", txt(p.$("#gStatus")), p.tr("hs_plan"));
  check("the composer asks for feedback on the plan", p.$("#cInput").placeholder, p.tr("ph_plan"));
  p.click(p.$(".plan-gate [data-act=feedback]"));
  check("feedback only focuses the composer", [p.d.activeElement === p.$("#cInput"), p.of("chat-plan").length, p.of("chat-send").length], [true, 0, 0]);
  p.type("Skip the padding"); p.submit();
  check("the text goes as a normal chat message", [p.last("chat-send").text, p.of("chat-plan").length], ["Skip the padding", 0]);
  p.click(p.$(".plan-gate [data-act=approve]"));
  const sent = p.last("chat-plan");
  check("approve sends chat-plan with the plan message id", [sent.chat, sent.msg, sent.action], [A, 2, "approve"]);
  p.click(p.$(".plan-gate [data-act=approve]")); p.click(p.$(".plan-gate [data-act=redo]"));
  check("a second click is not sent while the first waits", p.of("chat-plan").length, 1);
  p.push({ kind: "refused", error: "plan is not pending", for: "chat-plan" }, A);
  p.click(p.$(".plan-gate [data-act=redo]"));
  check("a refused plan action unlocks the gate", [p.of("chat-plan").length, p.last("chat-plan").action], [2, "redo"]);

  p = await thread({ messages: [me(1, "plan it"), plan3(2, "pending")], busy: true });
  check("approve and redo are off while the turn runs", [...p.$$(".plan-gate [data-act=approve], .plan-gate [data-act=redo]")].map((b) => b.disabled), [true, true]);
  check("feedback stays on", p.$(".plan-gate [data-act=feedback]").disabled, false);

  p = await thread({ messages: [me(1, "plan it"), plan3(2, "replaced"), plan3(4, "pending", ["One", "Two"])] });
  check("a replaced plan folds to one line and only the new one has the gate", [p.$$(".plan-gate").length, p.$$("#cMsgs .gstep").map(txt).some((s) => s.includes(p.tr("plan_tag_replaced")) && s.includes(p.tr("plan_folded", { v: 1, n: 3 })))], [1, true]);
  p = await thread({ messages: [me(1, "plan it"), plan3(2, "replaced")] });
  check("no gate when nothing is pending", p.$(".plan-gate"), null);

  p = await thread({ messages: [me(1, "plan it"), plan3(2, "approved"), me(3, "ok")] });
  check("approved folds to a line with its step count", [p.$(".plan-gate"), txt(p.$(".plan-done")).includes(p.tr("plan_approved", { n: 3 })), p.$$(".plan-steps").length], [null, true, 0]);
  p.click(p.$(".plan-done"));
  check("a click opens the list again, a second folds it", [p.$$(".plan-steps li").length, (p.click(p.$(".plan-done")), p.$$(".plan-steps").length)], [3, 0]);

  // the live line and the header name the step
  p = await thread({ messages: [me(1, "go"), plan3(2, "approved"), me(3, "ok")], busy: true });
  p.lastRow({ mode: "plan", state: "running", step: [2, 3] });
  p.push({ kind: "phase", phase: "tool", text: "Moving frames", since: p.now() - 3000, pen: null, step: [2, 3] }, A);
  check("the live line says the step and the verb", txt(p.$("#cStep")), p.tr("hs_step", { i: 2, n: 3, verb: "Moving" }));
  check("so does the header", txt(p.$("#gStatus")), p.tr("hs_step", { i: 2, n: 3, verb: "Moving" }));
  check("the live line says the steps for thinking too", (p.push({ kind: "phase", phase: "thinking", text: "", since: p.now(), step: [3, 3] }, A), txt(p.$("#cStep")).includes(p.tr("hs_step", { i: 3, n: 3, verb: p.tr("thinking") }))), true);

  // the list and the peek
  p = await open({ chats: [row(A, { title: "Plan one", state: "needs_you", ask: null, plan: true, mode: "plan" }), row(B)] });
  check("a needs_you row with no ask is a pending plan: its words, an Open action, no numbers", [txt(p.$(".gask")).includes(p.tr("sub_plan")), p.$$(".gask .gopt").length, p.$$(".gask .gopen").length], [true, 0, 1]);
  p.click(p.$(".gask .gopen"));
  check("Open opens that chat", p.last("chat-load").chat, A);
  p = await thread({ open: { chats: [row(A, { title: "Mine" }), row(B, { title: "Other plan", state: "needs_you", ask: null, plan: true })] } });
  check("the peek of a plan row says so, with Open and no numbers", [txt(p.$("#gPeek")).includes(p.tr("sub_plan")), p.$$("#gPeek .popt").length, p.$$("#gPeek .gopen").length], [true, 0, 1]);
  // a needs_you row with no question and no plan (an undecided fact) keeps its old look
  p = await open({ chats: [row(A, { title: "Fact one", state: "needs_you", ask: null, plan: false, sub: "Brand blue is #123" }), row(B)] });
  check("a fact row has no plan label and no Open card, its sub stays", [p.$(".gask"), txt(p.row(A)).includes(p.tr("sub_plan")), txt(p.row(A)).includes("Brand blue is #123")], [null, false, true]);
  p = await thread({ open: { chats: [row(A, { title: "Mine" }), row(B, { title: "Fact", state: "needs_you", ask: null, plan: false, sub: "A fact" })] } });
  check("and no plan in the peek", txt(p.$("#gPeek")).includes(p.tr("sub_plan")), false);
  check("no script errors", p.errors, []);
}

async function askModeAndRoWrote() {
  let p = await thread({ messages: [me(1, "what is this")], busy: true });
  p.lastRow({ mode: "ask", state: "running" });
  p.push({ kind: "phase", phase: "tool", text: "Reading", since: p.now() - 1000 }, A);
  check("the header says the Ask mode needs no pen", txt(p.$("#gStatus")), p.tr("hs_ask"));
  check("no note while nobody holds the pen", p.$$("#cMsgs .gnote").length, 0);
  p.push({ kind: "chats", current: A, chats: [row(A, { title: "Mine", mode: "ask", state: "running" }), row(B, { title: BTITLE, state: "holding" })], pen: { holder: { id: "chat:" + B, label: BTITLE }, queue: [] }, running: 2 });
  check("with another chat holding the pen, a gray note names the holder", [p.$$("#cMsgs .gnote").map(txt).includes(p.tr("ask_parallel", { who: BTITLE }))], [true]);

  p = await thread({ messages: [me(1, "look"), { id: 2, from: "system", text: "raw bridge text", t: 1, kind: "read_only_wrote", n: 4, mode: "ask" }] });
  p.lastRow({ mode: "ask", state: "error" });
  check("read_only_wrote draws the stop step and a red note, not the raw text", [p.thread().includes("raw bridge text"), txt(p.$("#cMsgs .gstep .gst")).includes(p.tr("ro_step", { mode: p.tr("mode_ask") })), p.$$("#cMsgs .gnote.err").map(txt)], [false, true, [p.tr("ro_note", { mode: p.tr("mode_ask"), n: 4 })]]);
  check("the stop step ends with the error word", txt(p.$("#cMsgs .gstep .gw")), p.tr("step_error"));
  check("read_only_wrote shows Allow editing", p.$("[data-act=allow-edit]") != null, true);
  p.click(p.$("[data-act=allow-edit]"));
  check("it asks for the edit mode", p.last("chat-mode"), { type: "chat-mode", chat: A, mode: "edit" });
  p.lastRow({ mode: "edit", state: "idle" });
  check("once the chat is back in edit mode the button is gone", p.$("[data-act=allow-edit]"), null);
  const ro = (id, n) => ({ id, from: "system", text: "raw", t: 1, kind: "read_only_wrote", n, mode: "ask" });
  p = await thread({ messages: [me(1, "look"), ro(2, 4), me(3, "again"), ro(4, 2)] });
  p.lastRow({ mode: "ask", state: "error" });
  check("Allow editing shows only on the newest read_only_wrote note", [p.$$("[data-act=allow-edit]").length, p.$$("#cMsgs .gnote.err").length, !!p.$$(".mrow[data-mid='4'] [data-act=allow-edit]").length], [1, 2, true]);
  check("no script errors", p.errors, []);
}

async function changesCard() {
  const items = [...[1, 2, 3, 4, 5, 6, 7].map(ren), { id: "9:c", kind: "create", from: null, to: "Card/new" }, { id: "9:d", kind: "delete", from: "Card/old", to: null }];
  const steps = [{ k: "done", text: "Renamed", ms: 1000 }, { k: "edit", text: "Header/*", n: 9 }];
  const turn = (extra) => turnRec(3, steps, 5000), withCh = (ch) => Object.assign(turn(), { changes: ch });
  let p = await thread({ messages: [me(1, "go"), cl(2, "done"), withCh({ n: 9, items, page_only: true })] });
  p.lastRow({ mode: "edit", state: "idle" });
  check("six pairs, the rest are counted", [p.$$(".chg-pair").length, p.$$(".chg-pair, .chg-line").length], [6, 6]);
  check("a rename pair shows the old line then the new one", [txt(p.$(".chg-pair .chg-old")), txt(p.$(".chg-pair .chg-new"))], ["Old/1", "New/1"]);
  p = await thread({ messages: [me(1, "go"), cl(2, "done"), withCh({ n: 2, items: [{ id: "9:1", kind: "rename", from: null, to: "Fresh/Name" }, { id: "9:2", kind: "rename", from: "A/old", to: "A/new" }], page_only: true })] });
  p.lastRow({ mode: "edit", state: "idle" });
  check("a rename whose old name is unknown draws the new name alone, no empty old line", [p.$$(".chg-pair").length, p.$$(".chg-old").map(txt), p.$$(".chg-new").map(txt), p.$$(".chg-line").map(txt).some((x) => x.includes("Fresh/Name"))], [1, ["A/old"], ["A/new"], true]);
  p = await thread({ messages: [me(1, "go"), cl(2, "done"), withCh({ n: 9, items, page_only: true })] });
  p.lastRow({ mode: "edit", state: "idle" });
  check("… M more is n minus what is shown", txt(p.$(".chg-more")).includes(p.tr("chg_more", { n: 3 })), true);
  check("the title has the true count and +a -b over the stored items", txt(p.$(".chg-head")).includes(p.tr("chg_layers", { n: 9 })) && txt(p.$(".chg-head")).includes("+1") && txt(p.$(".chg-head")).includes("−1"), true);
  check("the edit step says Edit, its summary and +N", [txt(p.$$("#cMsgs .gstep .gst")[1]), txt(p.$$("#cMsgs .gstep .gw")[1])], [p.tr("step_edit") + " Header/*", "+9"]);
  check("it says only the open page counts", txt(p.$(".chg-card")).includes(p.tr("chg_page_only")), true);
  p.pm({ type: "context", context: { page: { id: "1:1", name: "Home" }, sel: [] } }); await wait();
  check("the open page's name leads the title", txt(p.$(".chg-head")).startsWith("Home"), true);
  p.pm({ type: "context", context: null }); await wait();
  check("unknown page: the title simply has no page part", txt(p.$(".chg-head")).startsWith(p.tr("chg_layers", { n: 9 })), true);
  p.click(p.$("[data-act=select]"));
  check("select on canvas posts the ids", [p.code("select").length, p.code("select")[0].ids.length], [1, 9]);
  p.pm({ type: "selected", n: 5 });
  check("fewer found: the toast says N/M", txt(p.$("#cToast")), p.tr("chg_left", { n: 5, m: 9 }));
  p.$("#cToast").textContent = "";
  p.click(p.$("[data-act=select]")); p.pm({ type: "selected", n: 9 });
  check("all found: no toast", txt(p.$("#cToast")), "");
  p.pm({ type: "selected", n: 1 });
  check("a selected that nobody asked for is no toast", txt(p.$("#cToast")), "");

  check("the chip counts the newest turn with changes", [p.$("#cChg").hidden, txt(p.$("#cChg"))], [false, p.tr("chg_chip", { n: 9 })]);
  let hit = null; p.w.Element.prototype.scrollIntoView = function () { hit = this; };
  p.click(p.$("#cChg"));
  check("a click scrolls to that card", hit && hit.classList.contains("chg-card"), true);
  p.lastRow({ mode: "edit", state: "running" }); p.push({ kind: "busy", busy: true }, A);
  check("no chip while the turn runs", p.$("#cChg").hidden, true);

  p = await thread({ messages: [me(1, "go"), cl(2, "done"), withCh({ n: 0, items: [], page_only: true })] });
  check("no changes: no card, no chip", [p.$(".chg-card"), p.$("#cChg").hidden], [null, true]);
  p = await thread({ messages: [me(1, "go"), cl(2, "a"), withCh({ n: 2, items: [ren(1), ren(2)], page_only: true }), me(4, "again"), cl(5, "b"), turnRec(6, [], 1000)] });
  check("the chip belongs to the newest turn that changed something", [p.$$(".chg-card").length, txt(p.$("#cChg"))], [1, p.tr("chg_chip", { n: 2 })]);
  p = await thread({ messages: [me(1, "go"), cl(2, "done"), withCh({ n: 1, items: [{ id: "9:1", kind: "rename", from: "<img src=x onerror=1>", to: "<b>x</b>" }], page_only: true })] });
  check("names from the file are escaped", [p.$$("#cMsgs img").length, p.$$("#cMsgs .chg-card b").length], [0, 0]);
  check("no script errors", p.errors, []);
}

async function contextMeter() {
  let p = await thread({ messages: [me(1, "go")] });
  p.lastRow({ mode: "edit" });
  check("meter hidden without ctx", p.$("#gMeter").hidden, true);
  p.lastRow({ mode: "edit", ctx: 12 });
  check("a ctx shows the meter: ten cells and the number", [p.$("#gMeter").hidden, p.$$("#gMeter .mcell").length, txt(p.$("#gMeter .mpct"))], [false, 10, "12%"]);
  check("no warning under 80", p.$$("#gMeter .mcell.warn").length, 0);
  p.lastRow({ mode: "edit", ctx: 79 }); check("79 is not a warning", p.$$("#gMeter .mcell.warn").length, 0);
  p.lastRow({ mode: "edit", ctx: 80 }); check("80 tones cells 9 and 10", p.$$("#gMeter .mcell").map((c, i) => c.classList.contains("warn") ? i + 1 : 0).filter(Boolean), [9, 10]);
  p.lastRow({ mode: "edit", ctx: 85 }); check("meter warns at 85%", p.$("#gMeter").dataset.tone, "warn");
  p.push({ kind: "ctx", pct: 30 }, A);
  check("a ctx event moves the open chat's meter", [txt(p.$("#gMeter .mpct")), p.$("#gMeter").dataset.tone], ["30%", "ok"]);
  p.push({ kind: "ctx", pct: 30 }, B);
  check("another chat's event does not", txt(p.$("#gMeter .mpct")), "30%");
  p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "go")], ctx: 55 }, A);
  check("history carries it too", txt(p.$("#gMeter .mpct")), "55%");
  providersEv(p, { provider: "codex", model: "gpt-9", effort: "low" });
  check("a Codex provider hides it, the stored ctx stays", [p.$("#gMeter").hidden, p.$$("#gMeter .mcell").length], [true, 10]);
  providersEv(p, { provider: "claude", model: "sonnet", effort: "low" });
  check("and Claude brings it back", p.$("#gMeter").hidden, false);
  p.lastRow({ mode: "edit", ctx: null }); p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "go")], ctx: null }, A);
  check("ctx null hides it", p.$("#gMeter").hidden, true);
  check("no script errors", p.errors, []);
}

async function heldOffline() {
  // (a) leaving a chat with a held text, opening it again offline: the text is back in the composer
  let p = await thread({ messages: [me(1, "go")] });
  p.ws().readyState = 3;
  p.type("held words"); p.submit();
  check("typed offline: held, the composer is cleared", [p.get("offlineQ.length"), p.$("#cInput").value], [1, ""]);
  p.click(p.$("#gBack"));
  p.click(p.row(A));
  check("opened again while still offline: the held text is back in the composer", [p.$("#cInput").value, p.get("offlineQ.length")], ["held words", 0]);

  // (c) an entry goes only after the send worked
  p = await thread({ messages: [me(1, "go")] });
  p.ws().readyState = 3;
  p.type("keep me"); p.submit();
  p.ws().readyState = 1;
  const real = p.ws().send;
  p.ws().send = () => { throw new Error("socket broke"); };
  p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "go")] }, A);
  check("a failed send keeps the held entry", [p.get("offlineQ.length"), p.of("chat-send").length], [1, 0]);
  p.ws().send = real;
  p.push({ kind: "history", busy: false, activity: [], messages: [me(1, "go")] }, A);
  check("the next flush sends it and then drops it", [p.get("offlineQ.length"), p.of("chat-send").map((m) => m.text)], [0, ["keep me"]]);

  // (b) a chat deleted while its text was held
  p = await thread({ messages: [me(1, "go")] });
  p.ws().readyState = 3;
  p.type("for a ghost"); p.submit();
  p.ws().readyState = 1;
  p.list([row(B)]);
  check("held text of a deleted chat is dropped", p.get("offlineQ.length"), 0);
  check("no script errors", p.errors, []);
}

async function outside() {
  const p = await open({ mode: "bar" });
  p.push(p.say("while closed"), B);
  check("a message in any chat marks the bar unread", p.get("unread"), true);
  check("no script errors", p.errors, []);
}

(async () => {
  for (const [name, fn] of [["startup", startup], ["navigation", navigation], ["listEvents", listEvents], ["search", search],
                            ["explicitChat", explicitChat], ["newChat", newChat], ["sendsFromOutside", sendsFromOutside], ["firstRun", firstRun], ["doubleNew", doubleNew], ["listNormal", listNormal], ["holdingAndQueue", holdingAndQueue], ["terminalHolder", terminalHolder], ["skeleton", skeleton], ["emptyAndChips", emptyAndChips], ["findIt", findIt], ["bands", bands], ["foldEarlier", foldEarlier], ["hostileTitle", hostileTitle], ["composerDispatch", composerDispatch], ["restoreOnlyOnTheList", restoreOnlyOnTheList], ["answerKeyHandler", answerKeyHandler], ["liveLine", liveLine], ["reducedMotion", reducedMotion], ["darkMode", darkMode], ["turnRecords", turnRecords], ["doneFooter", doneFooter], ["headerAndMenu", headerAndMenu], ["deletedElsewhere", deletedElsewhere], ["confirmDelete", confirmDelete], ["hostileThread", hostileThread], ["sharedTick", sharedTick], ["foldedMinors", foldedMinors], ["pillComposer", pillComposer], ["questionCards", questionCards], ["confirmCards", confirmCards], ["peekOfAnotherChat", peekOfAnotherChat], ["escEscAndQueued", escEscAndQueued], ["rowMenu", rowMenu], ["startingTimerNeedsASince", startingTimerNeedsASince], ["fixRound1", fixRound1], ["errorNotes", errorNotes], ["lostBridgeMidTurn", lostBridgeMidTurn], ["miniBar", miniBar], ["navBeforeBoot", navBeforeBoot], ["notifyEvents", notifyEvents], ["taskSixMinors", taskSixMinors], ["finalFixes", finalFixes], ["modeMenu", modeMenu], ["planGate", planGate], ["askModeAndRoWrote", askModeAndRoWrote], ["changesCard", changesCard], ["contextMeter", contextMeter], ["heldOffline", heldOffline], ["outside", outside]]) {
    console.log("\n" + name);
    try { await fn(); } catch (e) { failed++; console.log(" FAIL " + name + " threw: " + (e && e.stack || e)); }
  }
  console.log(failed ? `\n${failed} failed` : "\nall passed");
  process.exit(failed ? 1 : 0);
})();
