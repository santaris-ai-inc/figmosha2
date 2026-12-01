// Project context, the code.js side (docs/PROJECT.md).
//
//     node tests/project_code.test.js
//
// Store: shared plugin data on figma.root, namespace "figmosha":
//   "context" markdown, "skill:<name>" SKILL.md text, "meta" JSON {v, by, at}.
// code.js -> UI: { type: "project", project: {context, skills, meta} } on start,
//   on need-identity, after a save, and after an exec that changed it.
// UI -> code.js: { type: "project-save", patch: {context?, skills?: {name: text|null}} }
//   answered by { type: "project-saved", ok, error? }. A bad patch writes nothing.
// h.project() reads it, h.projectSet(patch) writes it like project-save.
const fs = require("fs");
const path = require("path");
const ROOT = path.join(__dirname, "..");

let failed = 0;
function check(label, actual, expected) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected);
  const ok = a === e;
  if (!ok) failed++;
  console.log(`${ok ? "  ok  " : " FAIL "} ${label}${ok ? "" : `\n         got ${a}\n         want ${e}`}`);
}
const tick = () => new Promise((r) => setTimeout(r, 20));

function loadPlugin(shared = {}, opts = {}) {
  const posted = [];
  const figma = {
    showUI() {},
    ui: { onmessage: null, postMessage(m) { posted.push(m); }, resize() {}, show() {} },
    clientStorage: { async getAsync() { return undefined; }, async setAsync() {} },
    currentPage: { selection: [] },
    currentUser: { name: "Tri" },
    openExternal() {}, closePlugin() {},
    root: {
      name: "CarVibe", children: [{ id: "0:1" }],
      getPluginData() { return "dX"; }, setPluginData() {},
      getSharedPluginData(ns, k) { return ns === "figmosha" && shared[k] ? shared[k] : ""; },
      setSharedPluginData(ns, k, v) {
        if (opts.readOnly) throw new Error("Cannot write to a file you can only view");
        if (ns !== "figmosha") throw new Error("wrong namespace");
        if (v === "") delete shared[k]; else shared[k] = String(v);
      },
      getSharedPluginDataKeys(ns) { return ns === "figmosha" ? Object.keys(shared) : []; },
    },
    variables: {},
  };
  const src = fs.readFileSync(path.join(ROOT, "plugin", "code.js"), "utf8");
  const helpers = new Function("figma", "__html__", src + "\nreturn HELPERS;")(figma, "");
  return { figma, posted, shared, helpers };
}
const projects = (p) => p.posted.filter((m) => m.type === "project").map((m) => m.project);
const saved = (p) => p.posted.filter((m) => m.type === "project-saved");
const send = (p, msg) => p.figma.ui.onmessage(msg);

(async () => {
  // Start: the stored project goes to the UI.
  let p = loadPlugin({ context: "Use CV/Tokens.", "skill:status-bar": "# Fix", meta: '{"v":2,"by":"An"}' });
  await tick();
  check("start: the project is posted", projects(p)[0],
        { context: "Use CV/Tokens.", skills: { "status-bar": "# Fix" }, meta: { v: 2, by: "An" } });

  // A save from the editor: written, version up, author set, posted again.
  await send(p, { type: "project-save", patch: { context: "New rules", skills: { "status-bar": null, audit: "# Audit" } } });
  check("save: answered ok", saved(p).pop(), { type: "project-saved", ok: true });
  const after = projects(p).pop();
  check("save: context and skills changed", [after.context, after.skills], ["New rules", { audit: "# Audit" }]);
  check("save: meta version and author", [after.meta.v, after.meta.by, typeof after.meta.at], [3, "Tri", "string"]);

  // A bad patch writes nothing.
  const before = JSON.stringify(p.shared);
  await send(p, { type: "project-save", patch: { context: "ok", skills: { "Bad Name": "x" } } });
  check("bad skill name: refused", saved(p).pop().ok, false);
  check("bad skill name: nothing written", JSON.stringify(p.shared), before);
  await send(p, { type: "project-save", patch: { context: "é".repeat(46000) } });   // 92 kB in UTF-8
  check("over 90 kB: refused", saved(p).pop().ok, false);

  // A view-only file: the error comes back, the plugin keeps running.
  const ro = loadPlugin({}, { readOnly: true });
  await send(ro, { type: "project-save", patch: { context: "x" } });
  const r = saved(ro).pop();
  check("read-only file: refused with the reason", [r.ok, /view/.test(r.error)], [false, true]);

  // The agent's helpers.
  check("h.project reads it", p.helpers.project().context, "New rules");
  const n = projects(p).length;
  await p.helpers.projectSet({ skills: { audit: "# Audit v2" } });
  check("h.projectSet posts the new project", projects(p).length, n + 1);
  check("h.projectSet wrote the skill", p.shared["skill:audit"], "# Audit v2");

  // After an exec that changed it (the agent used plain figma API), it is posted; else not.
  const m = projects(p).length;
  await send(p, { type: "exec", id: "e1", code: "return 1" });
  check("exec without a change: nothing posted", projects(p).length, m);
  await send(p, { type: "exec", id: "e2", code: "figma.root.setSharedPluginData('figmosha','context','By exec'); return 1" });
  check("exec with a change: posted", projects(p).pop().context, "By exec");

  // Projects over several files: join, sync from a newer copy, leave.
  const q = loadPlugin({ context: "mine", "skill:old": "# Old", meta: '{"v":1}' });
  await send(q, { type: "project-save", patch: { project: { id: "pcarvibe01", name: "CarVibe" } } });
  check("join: the project id and name are kept in meta", [projects(q).pop().meta.id, projects(q).pop().meta.name], ["pcarvibe01", "CarVibe"]);
  check("join: version 0 and no time, older than any copy of the project", [projects(q).pop().meta.v, projects(q).pop().meta.at], [0, ""]);
  const nw = loadPlugin({ context: "start", meta: '{"v":4}' });
  await send(nw, { type: "project-save", patch: { project: { id: "pnewone01", name: "New", new: true } } });
  check("a new project from this file keeps counting", projects(nw).pop().meta.v, 5);
  await send(q, { type: "project-save", patch: { project: { id: "../x", name: "Bad" } } });
  check("a bad project id is refused", saved(q).pop().ok, false);
  await send(q, { type: "project-sync", project: { context: "theirs", skills: { audit: "# A" }, meta: { v: 7, by: "An", at: "2026-12-01T10:00:00Z", id: "pcarvibe01", name: "CarVibe" } } });
  const synced = projects(q).pop();
  check("sync: replaced as is, version kept, old skills gone", [synced.context, synced.skills, synced.meta.v, synced.meta.by], ["theirs", { audit: "# A" }, 7, "An"]);
  await send(q, { type: "project-sync", project: { context: "x", meta: { v: 9 } } });
  check("sync without a project id is refused", saved(q).pop().ok, false);
  await send(q, { type: "project-save", patch: { project: null } });
  check("leave: no project id", projects(q).pop().meta.id, undefined);

  // Who saved: the plugin UI (self) or anything else.
  const z = loadPlugin({});
  await send(z, { type: "project-save", patch: { context: "by me" } });
  check("a save from the UI is marked self", z.posted.filter((m) => m.type === "project").pop().self, true);
  await z.helpers.projectSet({ context: "by the agent" });
  check("the agent's save is not", z.posted.filter((m) => m.type === "project").pop().self, false);
  await send(z, { type: "project-save", patch: { skills: { clear: "# no" } } });
  check("a chat command name is refused as a skill name", saved(z).pop().ok, false);

  if (failed) { console.log(`\n${failed} failed`); process.exit(1); }
  console.log("\nall passed");
  process.exit(0);
})();
