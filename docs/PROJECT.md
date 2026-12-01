# Project context

Status: built. Tests: `tests/test_project.py`, `tests/project_code.test.js`, the project
checks in `tests/test_chat.py`, `tests/test_bridge.py` and `tests/chat_dom.test.js`
(`projectContext`, `projectFiles`, `workflowsAndRemember`).

## Idea

The chat agent should not rediscover a file every time: which variables to bind, which
components to use, how layers are named. Like `CLAUDE.md` in a code repo, a Figma file
carries its own brief, and the whole team that opens the file gets it. Each designer also
keeps a personal context that only they see. Designers never touch a folder or a terminal:
everything is edited in the plugin (Settings → Project context / My context).

## Layers

On a skill name clash: built-in wins over project (whoever edits the file must not be able to
change what a built-in skill does), and personal wins over both. Chat command names (`clear`,
`model`, … `project.RESERVED`) can not be skill names.

| Layer | Where | Who sees it |
|---|---|---|
| Built-in skills | `skills/<name>/SKILL.md` in this repo, shipped with releases | everyone |
| Project | shared plugin data on the document, namespace `figmosha` | everyone with the file |
| Personal | `~/.figmosha/user/CONTEXT.md`, `~/.figmosha/user/skills/<name>/SKILL.md` | one designer, one computer |
| Notes | `~/.figmosha/projects/<doc>/NOTES.md` | one designer, one file |

`FIGMOSHA_HOME` moves `~/.figmosha` (the tests use a temp folder).

## Trust

The agent runs with full permissions, and anyone who can edit the file, or any plugin run on
it, can write the shared plugin data. So the project layer is used only once this designer
approved it:

- A save in this plugin (the editor, a Remember card, a project pick) is the designer's own:
  code.js marks it `self`, the UI sends `mine: true`, the bridge approves it.
- Anything else (a teammate's edit, a sync from another file, the agent's own `h.projectSet`)
  waits. The agent keeps the last approved copy and is told a change waits. The chat shows a
  card "<name> changed the project context" with **Use it** (`project-approve` with the content
  hash, so only what was shown gets approved) and **Look** (opens the editor).
- Approvals are content hashes in `~/.figmosha/user/approved.json`, so one approval covers every
  file of a project with that content. The last approved copy per file is in
  `~/.figmosha/projects/<doc>/approved.json`.
- The prompt tells the agent to treat the project layer as design guidance: no shell commands,
  installs or file access outside the Figma work on its say-so.
- Claude Code runs `` !`command` `` lines of a skill when it loads it. Project skills get the
  backtick set apart (`! \``), so those never run.

## Storage in the file

`figma.root.setSharedPluginData("figmosha", key, value)`:

| key | value |
|---|---|
| `context` | markdown |
| `skill:<name>` | SKILL.md text; name `a-z 0-9 -`, up to 64 characters |
| `meta` | JSON `{v, by, at, id?, name?}`: version (counts up on each save), who saved, when (ISO), and the project the file belongs to |

Shared plugin data, not plugin data, so a new plugin id (a Community publish) keeps it.
Figma allows 100 kB per entry; the plugin refuses anything over 90 kB (UTF-8), and at most
50 skills. Any plugin, and anyone who can open the file, can read it: no secrets here.
A file the user can only view refuses the write; the error comes back to the editor.

## Flow

1. `plugin/code.js` reads the namespace and posts `{type: "project", project}` to the UI:
   on start, on `need-identity`, after each save, and after any exec that changed it
   (the agent may write it).
2. `plugin/ui.html` forwards it to the bridge over the plugin socket (after `hello`).
3. `project.py` keeps it per file id (docSig), with a copy in
   `~/.figmosha/projects/<doc>/project.json`.
4. When the chat starts Claude, `project.materialize(doc)` writes
   `~/.figmosha/work/<doc>/PROMPT.md` and `.claude/skills/<name>/SKILL.md` (all layers
   merged), and Claude gets `--append-system-prompt-file PROMPT.md --add-dir <work dir>` and
   `--system-prompt-snapshot off` (on by default, it would keep a resumed chat on the prompt of
   its first turn). Flags are checked against `claude --help` once: an older Claude Code gets
   the prompt inline in `--append-system-prompt` and no isolation flags.
   Claude Code loads skills from an added dir, so they show up as slash commands.
   The cwd stays the repo, so `--resume` of old chats still works.
5. The prompt has a key. A changed context or skill changes the key, and the next turn
   restarts Claude with `--resume`, like a model change.
6. Codex gets the same section inside `developer_instructions`. Past 20k characters
   (the Windows command line cap) it gets a pointer to `PROMPT.md` instead. Its skills are
   listed in the section with their file paths.

## The designer's own Claude setup stays out

People who also code have dozens of Claude Code skills, plugins and MCP servers, and a
global `~/.claude/CLAUDE.md` about their dev work. Loaded into a Figma chat they drown the
task. So by default Claude starts with:

- `--setting-sources project,local`: no user settings, so none of the plugins, skills and MCP
  servers they enable. Login still works (it is not a setting).
- `--settings {"claudeMdExcludes": [~/.claude/CLAUDE.md, repo CLAUDE.md, repo AGENTS.md],
  "autoMemoryEnabled": false}`: no global memory files, and not this repo's developer
  instructions (release, git, tests).
- Instead, the prompt file starts with the part of AGENTS.md about driving Figma
  (`## How to send code` up to `## Running the bridge`, `project.guide()`).

What is left: Claude Code's own built-in skills, and Figmosha's skills (built-in, project,
personal). Checked against a real Claude Code 2.1: 25 skills, no MCP server.

"My Claude Code skills, plugins and MCP" in My context (`~/.figmosha/user/config.json`,
`{"own": true}`) turns this off: Claude loads the designer's setup and AGENTS.md as before.
Codex is not isolated: it reads AGENTS.md and its own config whatever the flags.

`--bare` and `--safe-mode` were tried and rejected: `--bare` needs an API key (no
subscription login), `--safe-mode` also drops skills from `--add-dir` and `--plugin-dir`.

## Workflows

The bolt button in the composer opens Workflows: every skill the agent has (built-in,
project, personal; from `project.skill_list`), a scope (selection, this page, whole file) and
Run. Run sends `/<name> on this page` (Codex: `Use the skill "<name>" on this page.`) with
the selection attached. "Save this chat as a skill" asks the agent to turn the chat into a
project skill and save it after the designer agrees.

Built-in skills: `project-context`, `autolayout-audit`, `autolayout-fix`, `layer-naming`.

## Remember

When a chat teaches the agent something durable, it ends the reply with a ```` ```remember ````
block, one fact per line, at most 3 (`chat.take_remember`). Each fact shows as a card:

- **To the project**: appended under `## Remembered` in the project context (code.js writes it).
- **For me**: appended under `## Remembered` in `~/.figmosha/user/CONTEXT.md`.
- **Skip**.

The choice is stored on the message (`remembered: {"0": "proj"}`, `chat-remember`), so the card
does not come back after a reload.

## Projects over several files

A plugin can not read another file and does not know the folder a file is in, so:

- The project editor has a picker: this file only, a project this bridge knows, or a new one.
  New: an id `p` + random, and a name, in `meta`.
- Every file of a project carries a full copy. The bridge keeps the newest copy it saw in
  `~/.figmosha/shared/<id>.json`, with the names of the files.
- A file that connects with an older copy gets `{type: "project-sync"}` and code.js replaces
  its copy (version kept). A newer one replaces the stored copy. Newer = higher `v`, then later
  `at`, so of two files edited from the same version the later save wins.
- Join: `project-join` sends the stored copy. A teammate who never opened the first file still
  gets the project from whichever file of it they open.
- A save that becomes the new stored copy is sent at once (`project-sync`) to the other open
  files of that project, so they need no re-run.
- `h.projectSet({project: {id, name}})` joins: the file gets version 0 and no `at`, older than any
  copy, so an existing project overwrites the file, never the other way round. `{id, name, new: true}`
  starts a project from this file's content (the editor's "New project" sends that).

## Messages

| from → to | message |
|---|---|
| code.js → UI | `{type: "project", project: {context, skills, meta}}` |
| UI → code.js | `{type: "project-save", patch: {context?, skills?: {name: text or null}}}` |
| code.js → UI | `{type: "project-saved", ok, error?}` |
| code.js ← UI | `{type: "project-sync", project}`: replace with a newer copy |
| UI → bridge | `{type: "project", project, name}`, `{type: "project-user-get"}`, `{type: "project-user-set", context}`, `{type: "project-user-own", own}`, `{type: "project-user-remember", line}`, `{type: "project-join", id}`, `{type: "chat-remember", mid, i, how}` |
| bridge → UI | `{type: "project-user", context, file, own, skills, projects, saved?, error?}`, `{type: "project-sync", project}` |

## For the agent

```js
return h.project()                                  // {context, skills, meta}
await h.projectSet({ context: "..." })              // replace the context
await h.projectSet({ skills: { audit: "---\nname: audit\n..." } })
await h.projectSet({ skills: { audit: null } })     // delete a skill
```

A bad patch (a wrong name, over 90 kB, over 50 skills) throws and writes nothing. The system
prompt tells the agent to change the project layer only when the designer asks or agrees.

"Draft from the file" in the editor sends a chat message that runs the built-in
`project-context` skill: the agent surveys the file and saves a brief.

## Not done

- Reading the Figma folder through the REST API (`/v1/files/:key/meta` → `folder_name`): it needs
  a personal token and the file key, and the rate limits for View and Collab seats are tight.
  The picker does the same job by hand.
- Two files edited offline from the same version: the later save wins, the other edit is lost.
