// Hidden until the stored mode and settings (scale, theme) are read, so the
// window does not flash at the wrong size or in the wrong theme.
// themeColors: Figma puts figma-light / figma-dark on <html> for the System theme.
figma.showUI(__html__, { width: 220, height: 28, title: "Figmosha", themeColors: true, visible: false });

// Build id of this plugin code. The bridge compares it with plugin/code.js on
// disk and asks for a re-Run when they differ, because a running plugin keeps
// the code it started with. Bump it on every change to plugin/ —
// python3 tools/bump_plugin.py does it (or the tools/pre-commit hook).
const PLUGIN_VERSION = "2026-12-05.15";

// Tell the UI which file we're in, so it can register this connection with the
// bridge by name (figma.root.name). The bridge routes --target by that name.
function postIdentity() {
  let fileKey = null;
  try { fileKey = figma.fileKey || null; } catch (e) { /* not always available */ }
  figma.ui.postMessage({
    type: "identity",
    fileKey: fileKey,
    name: figma.root.name,
    docSig: docSignature(),
    pluginVersion: PLUGIN_VERSION,
  });
}

// `figma.fileKey` is null for a local dev plugin and `figma.root.id` is "0:0" in
// every file, so neither identifies the document. The bridge needs an id that is
// the same for one file open in two windows and different for two files that
// share a name, to route a target safely.
//
// Page ids are not enough: every new file starts with a single page "0:1", so two
// fresh "Untitled" files looked like one document and both got the writes meant
// for one of them. So the plugin stores a random id in the document itself, once,
// and reads it back on every run. A duplicated file copies it: when both are open the
// bridge tells the copy (another name, same id) to take a new one (new-doc-id).
function docSignature(fresh) {
  try {
    let id = fresh ? "" : figma.root.getPluginData("figmosha-doc");
    if (!id) {
      // Random part first, so a short prefix (-T dk2m9q) is already unique.
      id = "d" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
      figma.root.setPluginData("figmosha-doc", id);
    }
    return id;
  } catch (e) {
    return pageSignature();
  }
}

// Fallback when plugin data can't be read or written: hash of the page ids.
function pageSignature() {
  try {
    const ids = figma.root.children.map((p) => p.id).join(",");
    let hash = 5381;
    for (let i = 0; i < ids.length; i++) {
      hash = ((hash * 33) ^ ids.charCodeAt(i)) >>> 0;
    }
    return hash.toString(16);
  } catch (e) {
    return null;
  }
}
postIdentity();

// What the designer is looking at, for the chat: the page, the selection and the
// section or top-level frame holding it. The chat sends it with each message as a
// pointer ("this" = the selection), never as a limit (docs/CHAT.md, Selection context).
const CTX_SEL = 20, CTX_IN = 5, CTX_NAME = 80;
const TOP_KINDS = new Set(["FRAME", "COMPONENT", "COMPONENT_SET", "GROUP"]);
const ctxNode = (n) => ({ id: String(n.id), name: String(n.name || "").slice(0, CTX_NAME), type: String(n.type || "") });
function containerOf(n) {
  let found = null;
  for (let p = n.parent; p && p.type !== "PAGE" && p.type !== "DOCUMENT"; p = p.parent) {
    if (p.type === "SECTION") return p;                       // the nearest section wins
    if (p.parent && p.parent.type === "PAGE" && TOP_KINDS.has(p.type)) found = p;  // else the top frame
  }
  return found;
}
function selectionContext() {
  const page = figma.currentPage;
  let sel = [];
  try { sel = page.selection || []; } catch (e) { sel = []; }
  const shown = sel.slice(0, CTX_SEL);
  const ins = [], seen = new Set();
  for (const n of shown) {
    const c = containerOf(n);
    if (c && !seen.has(c.id) && ins.length < CTX_IN) { seen.add(c.id); ins.push(ctxNode(c)); }
  }
  return { page: { id: String(page.id), name: String(page.name || "").slice(0, CTX_NAME) },
           sel: shown.map(ctxNode), more: Math.max(0, sel.length - CTX_SEL), in: ins };
}
function postContext() {
  try { figma.ui.postMessage({ type: "context", context: selectionContext() }); } catch (e) { /* no page yet */ }
}
postContext();
try {
  if (typeof figma.on === "function") {
    figma.on("selectionchange", postContext);
    figma.on("currentpagechange", postContext);
    figma.on("currentpagechange", rebindChanges);
  }
} catch (e) { /* old Figma */ }

// Window mode: the thin bar or the chat, switched by the chat icon in the UI.
// The choice is kept per user in clientStorage and restored on the next run.
const UI_MODES = { bar: [220, 28], chat: [380, 560] };
const UI_MODE_KEY = "figmosha-ui-mode";
// Settings page: interface scale and theme. The window size follows the scale,
// because the UI is zoomed as a whole and would be clipped otherwise.
const SETTINGS_KEY = "figmosha-settings";
const UI_SCALES = [0.9, 1, 1.1, 1.25];
const UI_THEMES = ["system", "light", "dark"];
// Interface and chat language. Settings stored before it existed have no lang: uk.
const UI_LANGS = ["uk", "en", "vi"];
const RERUN_HINT = {
  uk: "Запусти Figmosha знову. Він візьме нову версію.",
  en: "Run Figmosha again. It will load the new version.",
  vi: "Hãy chạy lại Figmosha. Nó sẽ tải phiên bản mới.",
};
// Chat window size set by dragging its edges (base px at scale 1), kept per user.
const CHAT_SIZE_KEY = "figmosha-chat-size";
const CHAT_MIN = [320, 400], CHAT_MAX = [900, 1400];
let chatSize = UI_MODES.chat.slice();
let uiMode = "bar";
let uiScale = 1;
let uiLang = "uk";
function cleanSettings(s) {
  s = s && typeof s === "object" ? s : {};
  return {
    scale: UI_SCALES.indexOf(s.scale) >= 0 ? s.scale : 1,
    theme: UI_THEMES.indexOf(s.theme) >= 0 ? s.theme : "system",
    lang: UI_LANGS.indexOf(s.lang) >= 0 ? s.lang : "uk",
  };
}
function cleanChatSize(v) {
  if (!v || typeof v !== "object" || Array.isArray(v)) return null;
  if (typeof v.w !== "number" || typeof v.h !== "number" || !isFinite(v.w) || !isFinite(v.h)) return null;
  return [Math.min(CHAT_MAX[0], Math.max(CHAT_MIN[0], v.w)), Math.min(CHAT_MAX[1], Math.max(CHAT_MIN[1], v.h))];
}
// {type: "resize", w, h, edge[, done]} from the UI edge zones. Chat mode only.
// A left or top edge (w, nw, sw, n, ne) keeps the opposite side in place: the
// window moves by the size change since the drag start, see docs/CHAT.md (Window size).
let rzAnchor = null;  // {x, y, w, h}: canvas spot and window px size at the drag start
function canvasPos() {
  try {
    if (typeof figma.ui.getPosition !== "function") return null;
    const p = figma.ui.getPosition();
    return cleanChatPos(p && p.canvasSpace);
  } catch (e) { return null; }
}
// Move the window so the side opposite the dragged edge stays where it was at
// the drag start. reposition takes canvas units: window px / zoom.
function keepOppositeSide(edge, size) {
  try {
    const vp = figma.viewport, z = vp && vp.zoom, a = rzAnchor;
    if (!a || !(z > 0) || typeof figma.ui.reposition !== "function") return;
    const w = Math.round(size[0] * uiScale), h = Math.round(size[1] * uiScale);
    figma.ui.reposition(/w$/.test(edge) ? a.x + (a.w - w) / z : a.x,
                        /^n/.test(edge) ? a.y + (a.h - h) / z : a.y);
  } catch (e) { /* old Figma */ }
}
async function setChatSize(msg) {
  if (uiMode !== "chat") return;
  const size = cleanChatSize(msg);
  if (!size) return;
  const edge = typeof msg.edge === "string" ? msg.edge : "";
  const moves = /w$|^n/.test(edge);
  if (!moves) rzAnchor = null;
  else if (!rzAnchor) {
    const c = canvasPos();  // before the resize: the spot at the drag start
    if (c) rzAnchor = { x: c.x, y: c.y, w: Math.round(chatSize[0] * uiScale), h: Math.round(chatSize[1] * uiScale) };
  }
  chatSize = size;
  resizeUi();
  if (moves) keepOppositeSide(edge, size);
  if (msg.done) {
    rzAnchor = null;
    try { await figma.clientStorage.setAsync(CHAT_SIZE_KEY, { w: size[0], h: size[1] }); } catch (e) { /* storage off */ }
    await saveChatPos(readPos());
  }
}
// Chat window position, kept per user in WINDOW space {x, y} (px from the
// Figma window corner, so the same screen spot at any canvas zoom or scroll).
// There is no window-moved event: chat mode polls getPosition once a second
// and stores a new spot once it held still for one tick. Older Figma may lack
// getPosition, reposition or viewport: then nothing happens. See docs/CHAT.md.
const CHAT_POS_KEY = "figmosha-chat-pos";
const POS_POLL_MS = 1000;
let chatPos = null;   // last stored (or restored) chat spot
let posSeen = null;   // last spot the poll saw
let posMoved = false; // it moved since the baseline and is not stored yet
let posTimer = null;
function cleanChatPos(v) {
  if (!v || typeof v !== "object" || Array.isArray(v)) return null;
  if (typeof v.x !== "number" || typeof v.y !== "number" || !isFinite(v.x) || !isFinite(v.y)) return null;
  return { x: v.x, y: v.y };
}
function readPos() {
  try {
    if (typeof figma.ui.getPosition !== "function") return null;
    const p = figma.ui.getPosition();
    return cleanChatPos(p && p.windowSpace);
  } catch (e) { return null; }
}
const samePos = (a, b) => !!a && !!b && a.x === b.x && a.y === b.y;
async function saveChatPos(pos) {
  if (!pos || samePos(pos, chatPos)) return;
  chatPos = pos;
  try { await figma.clientStorage.setAsync(CHAT_POS_KEY, { x: pos.x, y: pos.y }); } catch (e) { /* storage off */ }
}
function restoreChatPos() {
  try {
    const vp = figma.viewport;
    if (!chatPos || !vp || !vp.bounds || typeof figma.ui.reposition !== "function") return;
    const b = vp.bounds, z = vp.zoom;
    if (!(z > 0) || !isFinite(b.x) || !isFinite(b.y)) return;
    // Window space starts at the Figma window corner, the canvas viewport
    // starts lower and to the right (toolbar, left panel). When getPosition
    // gives both spaces, measure that offset from the current spot, so the
    // restored spot does not drift by the panel size on every run.
    let ox = 0, oy = 0;
    try {
      const cur = typeof figma.ui.getPosition === "function" ? figma.ui.getPosition() : null;
      const w = cleanChatPos(cur && cur.windowSpace), c = cleanChatPos(cur && cur.canvasSpace);
      if (w && c) { ox = w.x - (c.x - b.x) * z; oy = w.y - (c.y - b.y) * z; }
    } catch (e) { /* old Figma: viewport starts at the window corner */ }
    const x = Math.min(Math.max(0, ox + b.width * z - 80), Math.max(0, chatPos.x));
    const y = Math.min(Math.max(0, oy + b.height * z - 40), Math.max(0, chatPos.y));
    figma.ui.reposition(b.x + (x - ox) / z, b.y + (y - oy) / z);
  } catch (e) { /* old Figma */ }
}
function pollPos() {
  try {
    const pos = readPos();
    if (!pos) return;
    if (!samePos(pos, posSeen)) { posSeen = pos; posMoved = true; return; }
    if (!posMoved) return;
    posMoved = false;
    return saveChatPos(pos);
  } catch (e) { /* never break the plugin */ }
}
function stopPosPoll() {
  if (posTimer !== null) { clearInterval(posTimer); posTimer = null; }
}
function startPosPoll() {
  stopPosPoll();
  posSeen = readPos();
  posMoved = false;
  posTimer = setInterval(pollPos, POS_POLL_MS);
}
try {
  if (typeof figma.on === "function") figma.on("close", stopPosPoll);
} catch (e) { /* old Figma */ }
function resizeUi() {
  const [w, hgt] = uiMode === "chat" ? chatSize : UI_MODES[uiMode];
  figma.ui.resize(Math.round(w * uiScale), Math.round(hgt * uiScale));
}
async function setSettings(msg) {
  const s = cleanSettings(msg);
  uiScale = s.scale;
  uiLang = s.lang;
  resizeUi();
  try { await figma.clientStorage.setAsync(SETTINGS_KEY, s); } catch (e) { /* storage off */ }
}
async function setUiMode(mode, store) {
  if (!Object.prototype.hasOwnProperty.call(UI_MODES, mode)) return;
  const wasChat = uiMode === "chat";
  if (wasChat && mode !== "chat") { stopPosPoll(); await saveChatPos(readPos()); }
  uiMode = mode;
  resizeUi();
  if (mode === "chat" && !wasChat) { restoreChatPos(); startPosPoll(); }
  if (store) {
    try { await figma.clientStorage.setAsync(UI_MODE_KEY, mode); } catch (e) { /* storage off */ }
  }
  figma.ui.postMessage({ type: "ui-mode", mode });
}
// A chat that finishes while the plugin is the thin bar: one toast, 4 s, with a button that opens
// the chat window and tells the UI which chat. The UI decides when (once per chat state change).
const OPEN_LABEL = { uk: "Відкрити", en: "Open", vi: "Mở" };
const NOTIFY_MAX = 120;
function notifyChat(msg) {
  if (uiMode !== "bar" || typeof figma.notify !== "function") return;
  const chat = typeof msg.chat === "string" && CHAT_ID.test(msg.chat) ? msg.chat : null;
  const text = typeof msg.text === "string" ? msg.text.replace(/\s+/g, " ").trim().slice(0, NOTIFY_MAX) : "";
  if (!chat || !text) return;
  try {
    figma.notify(text, {
      timeout: 4000,
      button: {
        text: OPEN_LABEL[uiLang] || OPEN_LABEL.uk,
        // A plain function: a returned Promise would make Figma think the toast should stay open.
        action: () => {
          setUiMode("chat").then(() => figma.ui.postMessage({ type: "open-chat", chat })).catch(() => {});
        },
      },
    });
  } catch (e) { /* notify off: the bar still shows it */ }
}
// Welcome screen: shown once per Figma FILE, so the flag lives in the file
// (figma.root pluginData, like figmosha-doc), not in clientStorage. Any
// non-empty value means seen. If the flag can not be read, it is not shown.
const WELCOME_KEY = "figmosha-welcome";
function welcomeSeen() {
  try { return !!figma.root.getPluginData(WELCOME_KEY); } catch (e) { return true; }
}
function welcomeDone() {
  try { figma.root.setPluginData(WELCOME_KEY, "1"); } catch (e) { /* plugin data off */ }
}
// Onboarding: shown once per USER on the very first run at all, so the flag
// lives in clientStorage (shared by all files). Any truthy value means done.
// If the flag can not be read, it is not shown (like the welcome).
const ONBOARD_KEY = "figmosha-onboarded";
async function onboardingDone() {
  try { await figma.clientStorage.setAsync(ONBOARD_KEY, 1); } catch (e) { /* storage off */ }
  // No second intro in a row: this file counts as welcomed too.
  welcomeDone();
}
(async () => {
  try {
    let mode = null, stored = null, onboarded = true;
    try { onboarded = !!(await figma.clientStorage.getAsync(ONBOARD_KEY)); } catch (e) { /* storage off */ }
    try { mode = await figma.clientStorage.getAsync(UI_MODE_KEY); } catch (e) { /* storage off */ }
    try { stored = await figma.clientStorage.getAsync(SETTINGS_KEY); } catch (e) { /* storage off */ }
    let size = null;
    try { size = cleanChatSize(await figma.clientStorage.getAsync(CHAT_SIZE_KEY)); } catch (e) { /* storage off */ }
    if (size) chatSize = size;
    try { chatPos = cleanChatPos(await figma.clientStorage.getAsync(CHAT_POS_KEY)); } catch (e) { /* storage off */ }
    const s = cleanSettings(stored);
    uiScale = s.scale;
    uiLang = s.lang;
    figma.ui.postMessage({ type: "settings", scale: s.scale, theme: s.theme, lang: s.lang });
    // Separate messages, so "settings" keeps its old shape for older UIs.
    // The onboarding comes first and replaces the welcome on its run.
    const onboarding = !onboarded;
    figma.ui.postMessage({ type: "onboarding", show: onboarding });
    const welcome = !onboarding && !welcomeSeen();
    figma.ui.postMessage({ type: "welcome", show: welcome });
    // Both screens need the chat size. It is not stored as the user's mode.
    if (mode === "chat" || welcome || onboarding) await setUiMode("chat", false);
    else if (uiScale !== 1) resizeUi();
  } finally {
    if (typeof figma.ui.show === "function") figma.ui.show();
  }
})();

// The update card in the chat: Пропустити hides it for one version only.
// Kept per user in clientStorage: { update: "2.4.0", rerun: "<plugin build>" }.
const SKIP_KEY = "figmosha-notice-skip";
async function readSkips() {
  let s = null;
  try { s = await figma.clientStorage.getAsync(SKIP_KEY); } catch (e) { /* storage off */ }
  return s && typeof s === "object" ? s : {};
}
async function postSkips() {
  const s = await readSkips();
  figma.ui.postMessage({
    type: "notice-skips",
    update: typeof s.update === "string" ? s.update : null,
    rerun: typeof s.rerun === "string" ? s.rerun : null,
  });
}
async function skipNotice(kind, version) {
  if ((kind !== "update" && kind !== "rerun") || typeof version !== "string") return;
  const s = await readSkips();
  s[kind] = version;
  try { await figma.clientStorage.setAsync(SKIP_KEY, s); } catch (e) { /* storage off */ }
}
postSkips();

// The chat that was open in each file, and when it was last seen open. The UI tells every change
// (a thread opens, the list shows) and repeats it once a minute while a thread is open, so `at` is
// about when the plugin closed. A run within REOPEN_MS of it opens that chat again; later, the list.
const LAST_CHAT_KEY = "figmosha-last-chat";
const REOPEN_MS = 10 * 60 * 1000;
const CHAT_ID = /^c[0-9a-f]{8}$/;
async function readLastChats() {
  let all = null;
  try { all = await figma.clientStorage.getAsync(LAST_CHAT_KEY); } catch (e) { /* storage off */ }
  return all && typeof all === "object" ? all : {};
}
async function setLastChat(chat) {
  const doc = docSignature();
  if (!doc) return;
  const all = await readLastChats(), now = Date.now();
  if (typeof chat === "string" && CHAT_ID.test(chat)) all[doc] = { chat, at: now }; else delete all[doc];
  for (const k of Object.keys(all)) if (!all[k] || !(now - all[k].at < 24 * 3600 * 1000)) delete all[k];
  try { await figma.clientStorage.setAsync(LAST_CHAT_KEY, all); } catch (e) { /* storage off */ }
}
async function postLastChat() {
  const e = (await readLastChats())[docSignature()];
  const fresh = e && CHAT_ID.test(e.chat) && Date.now() - e.at < REOPEN_MS;
  figma.ui.postMessage({ type: "chat-last", chat: fresh ? e.chat : null });
}

// ─── project context (docs/PROJECT.md) ───────────────────────────────────
// Shared with everyone who opens the file: shared plugin data on the document,
// namespace "figmosha" (not pluginData, so a new plugin id keeps it). Keys:
// "context" (markdown), "skill:<name>" (SKILL.md text), "meta" ({v, by, at, id?, name?}).
// id/name: the project this file belongs to; files of one project sync through the bridge.
// The UI forwards it to the bridge, which hands it to the chat agent (project.py).
const PROJECT_NS = "figmosha";
const PROJECT_MAX = 90000;      // bytes of UTF-8; Figma allows 100 kB per entry
const PROJECT_SKILLS = 50;
const SKILL_NAME = /^[a-z0-9][a-z0-9-]{0,63}$/;
const PROJECT_ID = /^p[a-z0-9]{6,24}$/;
// Skill names a project can not take: the chat's own commands (project.py RESERVED).
const RESERVED_SKILLS = new Set(["clear", "reset", "new", "model", "effort", "fast", "help", "exit", "quit",
  "resume", "continue", "login", "logout", "ide", "terminal-setup", "vim", "theme", "permissions", "allowed-tools",
  "statusline", "keybindings", "status", "memory", "add-dir", "hooks", "export", "plugin", "plugins", "bug",
  "feedback", "release-notes", "upgrade", "privacy-settings", "tasks", "copy", "rewind", "agents-ui"]);
function cleanMeta(m) {
  const out = {};
  if (!m || typeof m !== "object") return out;
  if (typeof m.v === "number" && isFinite(m.v)) out.v = m.v;
  if (typeof m.by === "string" || m.by === null) out.by = m.by;
  if (typeof m.at === "string") out.at = m.at;
  if (typeof m.id === "string" && PROJECT_ID.test(m.id)) out.id = m.id;
  if (typeof m.name === "string" && m.name.trim()) out.name = m.name.trim().slice(0, 80);
  return out;
}
function checkSkills(skills, label) {
  for (const name of Object.keys(skills)) {
    const body = skills[name];
    if (!SKILL_NAME.test(name)) throw new Error(label + ": bad skill name " + JSON.stringify(name) + " (a-z, 0-9, -)");
    if (body !== null && body !== "" && typeof body !== "string") throw new Error(label + ": skill " + name + " must be text");
    if (typeof body === "string" && utf8Len(body) > PROJECT_MAX) throw new Error(label + ": skill " + name + " is over 90 kB");
  }
}
function utf8Len(s) {
  let n = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c < 0x80) n += 1;
    else if (c < 0x800) n += 2;
    else if (c >= 0xd800 && c <= 0xdbff) { n += 4; i++; }
    else n += 3;
  }
  return n;
}
function readProject() {
  const out = { context: "", skills: {}, meta: {} };
  try {
    const r = figma.root;
    out.context = r.getSharedPluginData(PROJECT_NS, "context") || "";
    try {
      const meta = JSON.parse(r.getSharedPluginData(PROJECT_NS, "meta") || "{}");
      if (meta && typeof meta === "object" && !Array.isArray(meta)) out.meta = cleanMeta(meta);
    } catch (e) { /* a broken meta is no meta */ }
    for (const k of r.getSharedPluginDataKeys(PROJECT_NS)) {
      if (k.indexOf("skill:") !== 0 || !SKILL_NAME.test(k.slice(6))) continue;   // written by hand: skip odd names
      const v = r.getSharedPluginData(PROJECT_NS, k);
      if (v) out.skills[k.slice(6)] = v;
    }
  } catch (e) { /* plugin data off */ }
  return out;
}
// Posted on start, on need-identity, after a save, and after every exec when it
// changed (the agent may edit it with h.projectSet).
// self: this designer saved it in the plugin (the editor, a Remember card), so the bridge
// may use it at once. Anything else (a teammate, the agent, a sync) waits for approval.
let projectSent = null;
function postProject(force, self) {
  const p = readProject();
  const json = JSON.stringify(p);
  if (force || json !== projectSent) {
    projectSent = json;
    figma.ui.postMessage({ type: "project", project: p, self: self === true });
  }
  return p;
}
// patch: {context?: string, skills?: {name: string | null}, project?: {id, name, new?} | null}.
// project joins a project (null leaves it); with new: true it starts one from this file. Checked in full
// before anything is written, so a bad patch changes nothing.
function saveProject(patch, self) {
  if (!patch || typeof patch !== "object") throw new Error("project: expected {context, skills}");
  const writes = [];
  if (patch.context !== undefined) {
    if (typeof patch.context !== "string") throw new Error("project: context must be text");
    if (utf8Len(patch.context) > PROJECT_MAX) throw new Error("project: context is over 90 kB");
    writes.push(["context", patch.context]);
  }
  const cur = readProject();
  if (patch.skills !== undefined) {
    if (!patch.skills || typeof patch.skills !== "object" || Array.isArray(patch.skills)) {
      throw new Error("project: skills must be {name: text or null}");
    }
    const names = new Set(Object.keys(cur.skills));
    for (const name of Object.keys(patch.skills)) {
      const body = patch.skills[name];
      if (!SKILL_NAME.test(name)) throw new Error("project: bad skill name " + JSON.stringify(name) + " (a-z, 0-9, -)");
      if (RESERVED_SKILLS.has(name)) throw new Error("project: " + name + " is a chat command, pick another skill name");
      if (body === null || body === "") { names.delete(name); writes.push(["skill:" + name, ""]); continue; }
      if (typeof body !== "string") throw new Error("project: skill " + name + " must be text");
      if (utf8Len(body) > PROJECT_MAX) throw new Error("project: skill " + name + " is over 90 kB");
      names.add(name);
      writes.push(["skill:" + name, body]);
    }
    if (names.size > PROJECT_SKILLS) throw new Error("project: at most " + PROJECT_SKILLS + " skills");
  }
  const meta = Object.assign({}, cur.meta);
  let metaChanged = false, joined = false;
  if (patch.project !== undefined) {
    if (patch.project === null) { delete meta.id; delete meta.name; }
    else {
      const pm = cleanMeta(patch.project);
      if (!pm.id || !pm.name) throw new Error("project: a project needs an id (p + 6-24 of a-z 0-9) and a name");
      joined = pm.id !== cur.meta.id && patch.project.new !== true;   // new: a project made here
      meta.id = pm.id; meta.name = pm.name;
    }
    metaChanged = true;
  }
  if (!writes.length && !metaChanged) return cur;
  let by = null;
  try { by = figma.currentUser && figma.currentUser.name ? figma.currentUser.name : null; } catch (e) { /* no permission */ }
  const r = figma.root;
  for (const [k, v] of writes) r.setSharedPluginData(PROJECT_NS, k, v);
  // Into another project: version 0, older than any copy of it, so a project that has
  // files already sends its copy back (project-sync) instead of taking this file's.
  meta.v = joined ? 0 : (typeof cur.meta.v === "number" ? cur.meta.v : 0) + 1;
  meta.by = by;
  meta.at = joined ? "" : new Date().toISOString();
  r.setSharedPluginData(PROJECT_NS, "meta", JSON.stringify(meta));
  return postProject(true, self);
}
// A newer copy of this file's project from another file (via the bridge): replace it
// as is, keeping its version, so the files of one project agree.
function syncProject(p) {
  if (!p || typeof p !== "object") throw new Error("project sync: nothing to write");
  const ctx = typeof p.context === "string" ? p.context : "";
  if (utf8Len(ctx) > PROJECT_MAX) throw new Error("project sync: context is over 90 kB");
  const skills = p.skills && typeof p.skills === "object" && !Array.isArray(p.skills) ? p.skills : {};
  checkSkills(skills, "project sync");
  if (Object.keys(skills).length > PROJECT_SKILLS) throw new Error("project sync: too many skills");
  const meta = cleanMeta(p.meta);
  if (!meta.id) throw new Error("project sync: no project id");
  const r = figma.root;
  for (const k of r.getSharedPluginDataKeys(PROJECT_NS)) {
    if (k.indexOf("skill:") === 0 && !Object.prototype.hasOwnProperty.call(skills, k.slice(6))) r.setSharedPluginData(PROJECT_NS, k, "");
  }
  r.setSharedPluginData(PROJECT_NS, "context", ctx);
  for (const name of Object.keys(skills)) r.setSharedPluginData(PROJECT_NS, "skill:" + name, skills[name] || "");
  r.setSharedPluginData(PROJECT_NS, "meta", JSON.stringify(meta));
  return postProject(true);
}
postProject(true);

function safeStringify(value) {
  if (value === undefined) return null;
  try { return JSON.parse(JSON.stringify(value)); } catch (e) {
    try { return String(value); } catch (e2) { return null; }
  }
}

// The `result` message for a finished exec. It carries the value once: the
// bridge derives the human-readable `result` text from it. Sending both, as
// before, doubled every payload and pretty-printed objects a third time — a
// 50k-item array took ~0.6 s to come back. `text` is only sent when the value
// can't express it: no return value (logs or "Done"), or NaN / BigInt / etc.
function resultMessage(id, result, logs) {
  const t = typeof result;
  if (result === undefined) {
    return { type: "result", id, value: null, text: asText(result, logs) };
  }
  if (t === "string" || t === "boolean" || (t === "number" && isFinite(result))) {
    return { type: "result", id, value: result };
  }
  if (t === "object") {  // objects, arrays, null
    // Serialized exactly once, here. The UI splices this string into the
    // WebSocket frame as is, so the object is never cloned across postMessage
    // or stringified again (that was 3 passes over a big result).
    try {
      const json = JSON.stringify(result);
      if (json !== undefined) return { type: "result", id, valueJson: json };
    } catch (e) { /* cyclic, BigInt inside… — fall through */ }
    return { type: "result", id, value: safeStringify(result) };
  }
  return { type: "result", id, value: safeStringify(result), text: String(result) };
}

function asText(value, logs) {
  try {
    if (value !== undefined) {
      return typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
    }
  } catch (e) { /* unserializable — fall back to logs */ }
  return logs.length > 0 ? logs.join("\n") : "Done";
}

// ─── helpers exposed as `h.*` to every exec ──────────────────────────────

// Set for the duration of one exec so helpers can surface warnings through the
// same `print()` the user's code gets. No-op outside an exec.
let CURRENT_PRINT = () => {};

async function resolveVar(varOrId) {
  if (varOrId == null) return null;
  if (typeof varOrId !== "string") return varOrId;

  // Local variables are addressed as "VariableID:1:23"; anything else is a
  // library key, which has to be imported rather than looked up.
  if (varOrId.indexOf("VariableID:") === 0) {
    return await figma.variables.getVariableByIdAsync(varOrId);
  }
  // A library key is not a well-formed id, and getVariableByIdAsync rejects
  // those by throwing rather than returning null — so this has to be guarded,
  // otherwise the import below is unreachable for the very case it exists for.
  let local = null;
  try {
    local = await figma.variables.getVariableByIdAsync(varOrId);
  } catch (e) {
    local = null;
  }
  if (local) return local;

  try {
    return await figma.variables.importVariableByKeyAsync(varOrId);
  } catch (e) {
    return null;
  }
}

// "#1a2b3c" / "1a2b3c" / "#f00" -> {r,g,b} in Figma's 0..1 range.
function hexToRgb(value) {
  let s = String(value).trim().replace(/^#/, "");
  if (s.length === 3) s = s[0] + s[0] + s[1] + s[1] + s[2] + s[2];
  if (!/^[0-9a-fA-F]{6}$/.test(s)) {
    throw new Error("h.hex: expected #RGB or #RRGGBB, got " + JSON.stringify(value));
  }
  const n = parseInt(s, 16);
  return {
    r: ((n >> 16) & 255) / 255,
    g: ((n >> 8) & 255) / 255,
    b: (n & 255) / 255,
  };
}

// Normalise padding given as a number, [v, h], or {top,right,bottom,left}.
function paddingOf(p) {
  if (p == null) return null;
  if (typeof p === "number") return { top: p, right: p, bottom: p, left: p };
  if (Array.isArray(p)) {
    const v = p[0], hz = p.length > 1 ? p[1] : p[0];
    return { top: v, right: hz, bottom: v, left: hz };
  }
  return {
    top: p.top || 0, right: p.right || 0,
    bottom: p.bottom || 0, left: p.left || 0,
  };
}

// Copy a paint array before mutating it — node.fills/strokes are frozen.
function copyPaints(node, prop, who) {
  const paints = node[prop];
  if (typeof paints === "symbol") {
    throw new Error(
      who + ": '" + node.name + "' has mixed " + prop +
      "; set the paint per-range, or unify " + prop + " on the node first"
    );
  }
  if (!Array.isArray(paints)) {
    throw new Error(who + ": '" + node.name + "' has no " + prop);
  }
  return JSON.parse(JSON.stringify(paints));
}

const HELPERS = {
  // Bind fill paint at index to a variable (id or instance)
  async bF(node, idx, varOrId) {
    const v = await resolveVar(varOrId);
    if (!v) throw new Error("h.bF: variable not found: " + varOrId);
    const f = copyPaints(node, "fills", "h.bF");
    if (!f[idx]) throw new Error("h.bF: '" + node.name + "' has no fill at index " + idx);
    f[idx] = figma.variables.setBoundVariableForPaint(f[idx], "color", v);
    node.fills = f;
    return v;
  },

  // Bind stroke paint at index
  async bS(node, idx, varOrId) {
    const v = await resolveVar(varOrId);
    if (!v) throw new Error("h.bS: variable not found: " + varOrId);
    const s = copyPaints(node, "strokes", "h.bS");
    if (!s[idx]) throw new Error("h.bS: '" + node.name + "' has no stroke at index " + idx);
    s[idx] = figma.variables.setBoundVariableForPaint(s[idx], "color", v);
    node.strokes = s;
    return v;
  },

  // Bind numeric property (radii, padding, sizes, itemSpacing, etc.)
  async bN(node, prop, varOrId) {
    const v = await resolveVar(varOrId);
    if (!v) throw new Error("h.bN: variable not found: " + varOrId);
    node.setBoundVariable(prop, v);
    return v;
  },

  // First descendant by exact name
  findByName(root, name) {
    return root.findOne((n) => n.name === name);
  },

  // All descendants by exact name
  findAllByName(root, name) {
    return root.findAll((n) => n.name === name);
  },

  // Dump subtree as indented text
  dumpTree(node, opts) {
    opts = opts || {};
    const maxDepth = opts.maxDepth == null ? 99 : opts.maxDepth;
    const showSize = opts.showSize !== false;
    const showText = opts.showText !== false;
    const showLayout = opts.showLayout === true;
    const lines = [];
    const walk = (n, d) => {
      if (d > maxDepth) return;
      const pad = "  ".repeat(d);
      let line = pad + n.name + " [" + n.type + "] " + n.id;
      if (showSize && n.width !== undefined) {
        line += " " + Math.round(n.width) + "×" + Math.round(n.height);
      }
      if (showLayout && n.layoutMode && n.layoutMode !== "NONE") {
        line += " {" + n.layoutMode[0] +
          " gap:" + n.itemSpacing +
          " pad:" + n.paddingTop + "," + n.paddingRight + "," + n.paddingBottom + "," + n.paddingLeft +
          " " + n.primaryAxisSizingMode + "/" + n.counterAxisSizingMode + "}";
      }
      if (showText && n.type === "TEXT") line += ' "' + n.characters + '"';
      lines.push(line);
      if (n.children) for (const c of n.children) walk(c, d + 1);
    };
    walk(node, 0);
    return lines.join("\n");
  },

  // Load every unique font in subtree, then run async fn
  async withFonts(rootNode, asyncFn) {
    const texts = rootNode.findAll
      ? rootNode.findAll((n) => n.type === "TEXT")
      : (rootNode.type === "TEXT" ? [rootNode] : []);
    const seen = new Set();
    const fonts = [];
    const skipped = [];
    for (const t of texts) {
      // Mixed-font nodes can't be loaded wholesale; editing one later throws a
      // confusing "font not loaded" far from here, so say it out loud now.
      if (typeof t.fontName === "symbol") { skipped.push(t.name); continue; }
      const fn = t.fontName;
      const key = fn.family + "|" + fn.style;
      if (!seen.has(key)) { seen.add(key); fonts.push(fn); }
    }
    if (skipped.length) {
      CURRENT_PRINT(
        "h.withFonts: skipped " + skipped.length + " mixed-font text node(s): " +
        skipped.slice(0, 5).join(", ") + (skipped.length > 5 ? ", …" : "") +
        " — editing them will fail unless you load each range manually"
      );
    }
    await Promise.all(fonts.map((f) => figma.loadFontAsync(f)));
    return await asyncFn();
  },

  // Set a text node's characters with auto font load (single-font texts only)
  async setText(node, text) {
    if (typeof node.fontName === "symbol") {
      throw new Error("h.setText: text '" + node.name + "' has mixed fonts; load each range manually");
    }
    await figma.loadFontAsync(node.fontName);
    node.characters = text;
  },

  // Clone node and place it next to the original
  cloneNext(node, opts) {
    opts = opts || {};
    const direction = opts.direction || "right";
    const gap = opts.gap == null ? 100 : opts.gap;
    const c = node.clone();
    node.parent.appendChild(c);
    if (direction === "right") { c.x = node.x + node.width + gap; c.y = node.y; }
    else if (direction === "left")  { c.x = node.x - node.width - gap; c.y = node.y; }
    else if (direction === "down")  { c.x = node.x; c.y = node.y + node.height + gap; }
    else if (direction === "up")    { c.x = node.x; c.y = node.y - node.height - gap; }
    if (opts.name) c.name = opts.name;
    return c;
  },

  // Set instance variant properties
  async variant(instance, props) {
    await instance.setProperties(props);
    return instance;
  },

  // Available variants for an instance's component
  async variantsOf(instance) {
    const main = await instance.getMainComponentAsync();
    if (!main) return null;
    const set = main.parent && main.parent.type === "COMPONENT_SET" ? main.parent : null;
    return set
      ? { current: main.name, groups: set.variantGroupProperties, all: set.children.map(c => c.name) }
      : { current: main.name, groups: null, all: null };
  },

  // What the user has selected right now — the bridge between "this one here"
  // and a node id you can act on.
  sel() {
    return figma.currentPage.selection.map((n) => ({
      id: n.id, name: n.name, type: n.type,
      w: n.width, h: n.height,
      chars: n.type === "TEXT" ? n.characters : undefined,
    }));
  },

  // Hex string -> {r,g,b}. Hand-rolling this is where the missing /255 lives.
  hex(value) { return hexToRgb(value); },

  // Ready-to-assign paint array: node.fills = h.solid("#1a2b3c")
  solid(value, opacity) {
    const paint = { type: "SOLID", color: hexToRgb(value) };
    if (opacity != null) paint.opacity = opacity;
    return [paint];
  },

  // Create a frame with auto-layout applied in the order Figma demands:
  // into the tree -> layoutMode -> size -> sizing mode -> spacing/padding.
  // Getting that order wrong silently drops the settings.
  frame(parent, opts) {
    opts = opts || {};
    const f = figma.createFrame();
    if (parent) parent.appendChild(f);

    if (opts.name) f.name = opts.name;

    if (opts.layout) {
      const l = String(opts.layout).toUpperCase();
      f.layoutMode = l === "V" ? "VERTICAL" : l === "H" ? "HORIZONTAL" : l;
    }

    if (opts.w != null || opts.h != null) {
      f.resize(opts.w == null ? f.width : opts.w, opts.h == null ? f.height : opts.h);
    }

    if (f.layoutMode && f.layoutMode !== "NONE") {
      // Hug by default on axes the caller didn't pin to a number.
      if (opts.hug !== false) {
        const horizontalIsPrimary = f.layoutMode === "HORIZONTAL";
        const primaryFixed = horizontalIsPrimary ? opts.w != null : opts.h != null;
        const counterFixed = horizontalIsPrimary ? opts.h != null : opts.w != null;
        if (!primaryFixed) f.primaryAxisSizingMode = "AUTO";
        if (!counterFixed) f.counterAxisSizingMode = "AUTO";
      }
      if (opts.spacing != null) f.itemSpacing = opts.spacing;
      if (opts.align) {
        if (opts.align.primary) f.primaryAxisAlignItems = opts.align.primary;
        if (opts.align.counter) f.counterAxisAlignItems = opts.align.counter;
      }
      const pad = paddingOf(opts.padding);
      if (pad) {
        f.paddingTop = pad.top; f.paddingRight = pad.right;
        f.paddingBottom = pad.bottom; f.paddingLeft = pad.left;
      }
    }

    if (opts.fill != null) f.fills = opts.fill === false ? [] : HELPERS.solid(opts.fill);
    if (opts.radius != null) f.cornerRadius = opts.radius;
    return f;
  },

  // Accept "page" / "sel" alongside a real node id, so callers can say
  // "the thing I'm looking at" without first hunting for its id.
  async resolve(idOrAlias) {
    if (idOrAlias === "page") return figma.currentPage;
    if (idOrAlias === "sel") {
      const s = figma.currentPage.selection;
      if (!s.length) throw new Error("nothing selected in Figma");
      return s[0];
    }
    return await figma.getNodeByIdAsync(idOrAlias);
  },

  // Quick async accessors
  async node(id)      { return await figma.getNodeByIdAsync(id); },
  async var_(idOrKey) { return await resolveVar(idOrKey); },
  async importComp(key) { return await figma.importComponentByKeyAsync(key); },
  async importVar(key)  { return await figma.variables.importVariableByKeyAsync(key); },

  // Project context of this file (docs/PROJECT.md): {context, skills, meta}.
  project() { return readProject(); },
  // Change it: {context: "..."}, {skills: {name: "SKILL.md text" | null}}. Returns the new one.
  async projectSet(patch) { return saveProject(patch); },
};

// ──────────────────────────────────────────────────────────────────────────

// ── Change tracking: what each exec changed on the open page ──
// A `nodechange` event reaches the sandbox after the script that caused it has ended, so an
// item is credited to the execs running now or ended within CHANGE_WINDOW_MS (sandbox clock).
// The bridge decides which of those rids owns it (docs/CHAT.md). Only the open page is watched.
const NAME_CAP = 20000;          // nodes of the open page whose names are cached
const CHANGE_WINDOW_MS = 1000;
const CHANGE_ITEMS_MAX = 200;    // items per message; `n` always carries the true count
const NAMES = new Map();         // node id -> name, for the old name of a rename or a delete
const RUNNING = new Set();       // rids of the execs now running
const ENDED = [];                // {rid, at} of the execs that ended within the window
let watchedPage = null;

function snapNames() {
  NAMES.clear();
  const stack = [figma.currentPage];
  while (stack.length && NAMES.size < NAME_CAP) {
    const node = stack.pop();
    const kids = node && node.children;
    if (!kids) continue;
    for (let i = 0; i < kids.length && NAMES.size < NAME_CAP; i++) {
      NAMES.set(kids[i].id, kids[i].name);
      stack.push(kids[i]);
    }
  }
}

// A new id is refused at the cap; one already cached still follows its renames.
function cacheName(id, name) {
  if (NAMES.has(id) || NAMES.size < NAME_CAP) NAMES.set(id, name);
}

function changeRids() {
  const now = Date.now();
  while (ENDED.length && now - ENDED[0].at > CHANGE_WINDOW_MS) ENDED.shift();
  return [...ENDED.map((e) => e.rid), ...RUNNING].filter((r, i, a) => a.indexOf(r) === i);
}

function onNodeChange(ev) {
  const changes = (ev && ev.nodeChanges) || [];
  const items = [];
  const edits = new Map();       // node id -> its edit item (one per node per event)
  let n = 0;
  for (const c of changes) {
    if (!c || c.origin === "REMOTE") continue;
    const id = String(c.id);
    const node = c.node;
    if (c.type === "CREATE") {
      cacheName(id, node && node.name);
      n++; items.length < CHANGE_ITEMS_MAX && items.push({ id, kind: "create", from: null, to: node ? node.name : null });
    } else if (c.type === "DELETE") {
      const from = NAMES.has(id) ? NAMES.get(id) : null;
      NAMES.delete(id);
      n++; items.length < CHANGE_ITEMS_MAX && items.push({ id, kind: "delete", from, to: null });
    } else if (c.type === "PROPERTY_CHANGE") {
      const props = (c.properties || []).map(String);
      if (props.includes("name")) {
        const from = NAMES.has(id) ? NAMES.get(id) : null;
        const to = node ? node.name : null;
        cacheName(id, to);
        n++; items.length < CHANGE_ITEMS_MAX && items.push({ id, kind: "rename", from, to });
      }
      const rest = props.filter((p) => p !== "name");
      if (rest.length) {
        let e = edits.get(id);
        if (!e) {
          e = { id, kind: "edit", from: NAMES.has(id) ? NAMES.get(id) : null, to: node ? node.name : null, props: [] };
          edits.set(id, e);
          n++; items.length < CHANGE_ITEMS_MAX && items.push(e);
        }
        for (const p of rest) if (!e.props.includes(p)) e.props.push(p);
      }
    }
  }
  if (!n) return;
  figma.ui.postMessage({ type: "changes", rids: changeRids(), items, n });
}

function bindChanges() {
  try {
    const page = figma.currentPage;
    if (page === watchedPage || !page || typeof page.on !== "function") return;
    if (watchedPage && typeof watchedPage.off === "function") watchedPage.off("nodechange", onNodeChange);
    watchedPage = page;
    page.on("nodechange", onNodeChange);
  } catch (e) { /* a page that cannot be watched: no changes, never a failed plugin */ }
}

// The open page changed: its names are another set, and the listener moves with it.
function rebindChanges() {
  NAMES.clear();
  bindChanges();
}

bindChanges();

// The bridge asks to select what an agent changed: the nodes still on the canvas, brought into view.
async function selectNodes(ids) {
  const found = [];
  for (const id of (Array.isArray(ids) ? ids : []).slice(0, 100)) {
    try {
      const node = typeof id === "string" ? await figma.getNodeByIdAsync(id) : null;
      if (node && !node.removed) found.push(node);
    } catch (e) { /* gone */ }
  }
  let n = 0;
  try {
    figma.currentPage.selection = found;
    n = figma.currentPage.selection.length;
    if (n && figma.viewport) figma.viewport.scrollAndZoomIntoView(figma.currentPage.selection);
  } catch (e) { /* a node on another page cannot be selected here */ }
  figma.ui.postMessage({ type: "selected", n });
}

// Ids the bridge gave up waiting for. A running script cannot be killed, so
// cancellation is cooperative: long loops call h.ck() and bail out.
const ABORTED = new Set();

figma.ui.onmessage = async (msg) => {
  if (msg.type === "new-doc-id") {
    // The bridge saw this file's id on another open file with another name: this one is a
    // duplicate. Take a new id, so the two keep their own chat and project.
    docSignature(true);
    postIdentity(); postProject(true);
    return;
  }
  if (msg.type === "need-identity") { postIdentity(); postContext(); postProject(true); await postSkips(); return; }
  if (msg.type === "project-sync") {
    try { syncProject(msg.project); } catch (e) {
      figma.ui.postMessage({ type: "project-saved", ok: false, error: (e && e.message) || String(e) });
    }
    return;
  }
  if (msg.type === "project-save") {
    try {
      saveProject(msg.patch, true);     // from the plugin UI: this designer's own save
      figma.ui.postMessage({ type: "project-saved", ok: true });
    } catch (e) {
      figma.ui.postMessage({ type: "project-saved", ok: false, error: (e && e.message) || String(e) });
    }
    return;
  }
  if (msg.type === "notice-skip") { await skipNotice(msg.kind, msg.version); return; }
  if (msg.type === "rerun") {
    // A plugin cannot restart itself. Close it and say how to run it again.
    figma.closePlugin(RERUN_HINT[uiLang]);
    return;
  }
  if (msg.type === "ui-mode") { await setUiMode(msg.mode, true); return; }
  if (msg.type === "settings") { await setSettings(msg); return; }
  if (msg.type === "notify") { notifyChat(msg); return; }
  if (msg.type === "chat-view") { await setLastChat(msg.chat); return; }
  if (msg.type === "chat-last-get") { await postLastChat(); return; }
  if (msg.type === "welcome-done") { welcomeDone(); return; }
  if (msg.type === "onboarding-done") { await onboardingDone(); return; }
  if (msg.type === "resize") { await setChatSize(msg); return; }
  if (msg.type === "open-url") {
    // The Update button. Only ever the project's GitHub pages: the slash keeps out
    // look-alike repos such as figmosha2evil.
    if (typeof msg.url === "string" && msg.url.startsWith("https://github.com/santaris-ai-inc/figmosha2/")) {
      figma.openExternal(msg.url);
    }
    return;
  }
  if (msg.type === "abort") {
    if (msg.id) ABORTED.add(msg.id);
    return;
  }
  if (msg.type === "select") { await selectNodes(msg.ids); return; }
  if (msg.type === "commit-undo") {
    // The pen changed hands: what the finished turn wrote becomes one undo step.
    try { figma.commitUndo(); } catch (e) {}
    return;
  }
  if (msg.type !== "exec") return;
  const { id, code } = msg;
  if (msg.snap === true) { try { snapNames(); } catch (e) { NAMES.clear(); } }
  RUNNING.add(id);
  // When the bridge gives up on this run. Checked by h.ck() against the
  // sandbox's own clock, because the bridge's `abort` message can't get in
  // while a loop only awaits Figma APIs: those promises settle as microtasks,
  // so the plugin never returns to its message queue until the loop ends.
  const deadline = typeof msg.timeout === "number" ? Date.now() + msg.timeout * 1000 : Infinity;

  const logs = [];
  // print() lines go to the bridge in batches, not one message per line: each
  // message crosses two hops (sandbox -> UI -> WebSocket), and 20k separate
  // lines took ~0.5 s. They are still streamed (flushed every 200 lines or
  // 100 ms), so a script that times out still returns the logs it got to.
  let unsent = [];
  let flushTimer = null;
  const flushLogs = () => {
    if (flushTimer !== null) { clearTimeout(flushTimer); flushTimer = null; }
    if (unsent.length) {
      figma.ui.postMessage({ type: "log", id, lines: unsent });
      unsent = [];
    }
  };
  const print = (...args) => {
    const text = args.map((a) =>
      typeof a === "object" ? JSON.stringify(a, null, 2) : String(a)
    ).join(" ");
    logs.push(text);
    unsent.push(text);
    if (unsent.length >= 200) flushLogs();
    else if (flushTimer === null) flushTimer = setTimeout(flushLogs, 100);
  };

  // Per-exec helper view: h.ck() throws once the bridge has given up on this
  // run (its timeout passed, or it sent `abort`), so chunked sweeps stop
  // instead of mutating under the next caller.
  const h = Object.create(HELPERS);
  h.aborted = () => ABORTED.has(id) || Date.now() > deadline;
  h.ck = () => {
    if (h.aborted()) throw new Error("aborted: past this exec's timeout — the bridge stopped waiting");
    return true;
  };

  CURRENT_PRINT = print;
  try {
    const fn = new Function(
      "figma", "print", "h",
      `return (async () => { ${code} })();`
    );
    const result = await fn(figma, print, h);

    ABORTED.delete(id);
    flushLogs();
    figma.ui.postMessage(resultMessage(id, result, logs));
  } catch (e) {
    ABORTED.delete(id);
    flushLogs();
    figma.ui.postMessage({
      type: "error",
      id,
      text: (e && e.message) || String(e),
      stack: (e && e.stack) || null,
    });
  } finally {
    RUNNING.delete(id);
    ENDED.push({ rid: id, at: Date.now() });
    CURRENT_PRINT = () => {};
    try { postProject(false); } catch (e) { /* never fail an exec over this */ }
  }
};
