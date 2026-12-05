# Chat with an agent (Claude Code or Codex) inside the plugin

Status: built. Tests: `tests/test_chat.py`, `tests/test_providers.py`, `tests/chat_ui.test.js`,
`tests/chat_dom.test.js` (all run by `pytest -q`).

## Idea

One Figma file = one Claude Code session = one chat. The designer talks to
Claude in the plugin window. Claude can do everything it does in a terminal,
and its `figmosha.py` calls go to that same file.

The bridge runs Claude headless, one long-lived process per file:

    claude -p --input-format stream-json --output-format stream-json \
           --verbose --include-partial-messages --model opus --effort medium \
           --dangerously-skip-permissions [--resume <session_id>]

It uses the user's own Claude login (subscription). Permissions are always
bypassed. The first message starts a new session; after that the session id is
saved and every restart uses `--resume`.
`--model` and `--effort` come from the agent settings (default `opus` and `medium`).
A change of the model, the effort or the language restarts the process with `--resume`. A
language change after the agent has replied also adds a one-time note as the last text
block of the next message ("Reply in English from this message on"), because the resumed
talk pulls the agent back to its old language. The flag survives a bridge restart
(`lang_note` in the history file); slash commands do not use it up.
The same chat can also run on Codex, see Providers.

Environment for the process:

| var | value |
|---|---|
| `FIGMOSHA_TARGET` | the file's docSig, so `figmosha.py` needs no `-T` |
| `FIGMOSHA_AGENT` | `chat` (shown in the file's queue) |
| `FIGMOSHA_FILE` | the file's name |

cwd is `chat.WORKDIR` (default: the repo folder, so AGENTS.md is read).
The project and personal context come as `--append-system-prompt-file` and a skills
folder as `--add-dir`; see [PROJECT.md](PROJECT.md).

## Providers

The bridge looks for two agents on its own computer, once, at the first use. The result is
cached until `POST /chat/recheck` (the Check again button) or `chat.reset()`.

- Claude Code: `FIGMOSHA_CLAUDE` (a command line), else `claude` on PATH, else
  `~/.local/bin/claude(.exe)`, else the newest copy inside the Claude desktop app (Windows).
- Codex: `FIGMOSHA_CODEX`, else `codex` on PATH, else the npm install in `%APPDATA%\npm`
  (the native exe, then node with `codex.js`, then `cmd /c codex.cmd`). When PATH finds the npm
  shim (`codex.cmd` on Windows), the same lookup runs in the shim's folder: a batch file breaks
  the quoted arguments. Its models come from `codex debug models`
  (visibility `list`, by priority), else `~/.codex/models_cache.json`, else the `model`
  of `~/.codex/config.toml`.

One setting for all files, in `DATA_DIR/settings.json`: `{provider, model, effort}`.
The default is the first found provider, its default model (Claude: `opus`; Codex: the
config model if it is listed, else the first one) and `medium` (or the model's default effort).
A saved provider that is not found now is used for this run only (the file keeps it, so it
comes back after a recheck). A provider change takes that provider's default model. A bad value is a 400 and changes nothing.
The settings are read when a turn starts. When the provider or the model differs from the
file's last turn, the chat gets a system note: Тепер відповідає Codex. Модель GPT-5.5.

Each provider keeps its own session per file: `sessions.json` (Claude) and
`sessions-codex.json` (Codex thread ids). `/clear` drops the session of the current provider.

### Codex runner

One process per turn, cwd `WORKDIR`, the prompt on stdin:

    codex exec [resume] [-i <photo>]... --json --skip-git-repo-check \
          --dangerously-bypass-approvals-and-sandbox -m <model> \
          -c model_reasoning_effort=<effort> -c developer_instructions=<system prompt> [<thread_id>] -

`-i` goes right after `exec`, because it takes several values. The env is the bridge's env
without `CLAUDECODE`, `CODEX_THREAD_ID`, `CODEX_SESSION_ID`, `CODEX_CI`, plus the `FIGMOSHA_*` vars.
Events (JSON lines):

- `thread.started`: the thread id is saved.
- `item.started`: an activity line. A command shows the command without the shell wrapper,
  any other item its type.
- `item.completed` `agent_message`: a Claude style message (actions and questions blocks work).
- `turn.completed`: the turn ends. `turn.failed`: an error note with the API code and message.
- top level `error`: kept; shown only when the process ends with no turn end.
- no rollout found on resume: the thread is dropped, a system note says so, the turn runs again fresh.

Stop terminates the process tree; after `STOP_GRACE` the tree is killed. No line is added.
Codex starts in its own process group (POSIX) and Windows uses `taskkill /T`, because the npm
wrapper runs the native binary as a child that a kill of the wrapper alone leaves running.
Slash commands: only `/clear` (and its aliases). Any other one gets a note: Команда /x працює лише
з Claude Code. Photos go as `-i` files.

### No agent

With no provider found, a message is stored, then an error note says: Не знайшов Claude Code чи
Codex на комп'ютері з мостом. Встанови один із них і увійди в нього в терміналі. The chat is not busy.
The plugin shows the card `#cNoAgent` in place of the composer (in the chat, or in the welcome
screen): both names, one install command for each, and Check again (`chat-detect`).

## Module `chat.py`

Imported by `bridge.py`; `build_app()` adds its routes and runs
`chat.shutdown()` on cleanup.

Settings (tests override them):

- `DATA_DIR` — `sessions.json` ({"<doc>:<chat>": session_id}), `history/<doc>/index.json` and
  `history/<doc>/<chat>.json` (see `chats.py`), `uploads/`,
  `commands.json` (Claude's slash commands, one list for all files)
- `CLAUDE_CMD` — default `["claude"]` (`FIGMOSHA_CLAUDE`)
- `CODEX_CMD` — default `["codex"]` (`FIGMOSHA_CODEX`)
- `settings.json` and `sessions-codex.json` in `DATA_DIR`, see Providers
- `WORKDIR` — default the repo folder
- `STOP_GRACE` — seconds to wait after an interrupt before killing the process
- `HISTORY_LIMIT` — messages kept per file (memory and disk)
- `SESSIONS` — {(doc, chat): Session}; a Session has `.chat`, `.agent` (`chat:<id>`, the
  `FIGMOSHA_AGENT` of its process), `.proc` and `.busy`. One agent process per chat.
- `index(doc)` — the file's `chats.Index`, one live instance per file; `session(doc, cid=None)`;
  `label_of(doc, who)` — a chat's title for the pen, else the id

Functions:

- `reset()` — forget all in-memory state (does not touch DATA_DIR)
- `async shutdown()` — end every Claude process
- `parse_reply(text) -> (clean_text, actions, questions)` — takes out fenced
  ` ```actions ` and ` ```questions ` blocks, one item per line; at most 4 actions
  (a question line may be `Question? | A | B — reason | C`: two to four options, stored as
  `{q, opts: [{t, why}]}`; any other line stays a plain string)
- `activity_line(tool_use) -> str` — Bash: its description, else `Bash: <cmd>`;
  file tools: `<Tool> <basename>`; anything else: the tool name; at most 120 chars

## HTTP

All routes use the bridge guard: Origin `null` (the plugin) and no Origin
(local tools) pass, any web page gets 403. `doc` must match `[A-Za-z0-9_-]{1,64}`,
else 400.

| route | body / query | answer |
|---|---|---|
| `GET /chat?doc=&chat=` | | `{ok, doc, chat, messages, busy, activity, phase, session, commands, lang, providers, settings, models}` (`phase` is the current phase event, null when no turn runs) |
| `GET /chat/settings` | | `{ok, providers, settings, models}` |
| `POST /chat/settings` | `{provider?, model?, effort?}` | the same shape; 400 with `error` on a bad value. Every tab gets a `settings` event |
| `POST /chat/recheck` | | look for the agents again; the same shape; every tab gets a `settings` event |
| `GET /chat/list?doc=` | | `{ok, current, chats}`, `chats` being the rows of the `chats` event (`{id, title, updated, state, phase, undo, sub, ask, mode, level, plan, ctx, step, err?}`, see Live events; `err` only on a row in `error`), in the file's order |
| `POST /chat/new` | `{doc, title?}` | `{ok, chat, current, chats}`; the new chat becomes current |
| `POST /chat/rename` | `{doc, chat, title}` | `{ok, current, chats}` |
| `POST /chat/delete` | `{doc, chat}` | stops a busy chat first, removes its history and session; `{ok, current, chats}` |
| `POST /chat/seen` | `{doc, chat}` | sets `seen_at`; `{ok, current, chats}` |
| `POST /chat/mode` | `{doc, chat, mode?, level?}` | `{ok, current, chats}`; 400 on a bad `mode` (`edit`, `plan`, `ask`) or `level` (`null`, `fast`, `deep`). See Modes |
| `POST /chat/plan` | `{doc, chat, msg, action}` | `action` is `approve` or `redo`; `{ok, id, current, chats}`; 400 on a bad request, 409 `plan is not pending`. See Plans |
| `POST /chat/send` | `{doc, chat?, text, images?, quote?, answer?, lang?, context?}` | `{ok, id}`; 400 if no text and no image |
| `POST /chat/stop` | `{doc, chat?}` | `{ok}`; harmless when idle |
| `GET /chat/uploads/<file>` | | the saved image; no path escape |

`chat` is optional everywhere: **a missing `chat` means the file's current chat** (the first chat is
made when the file has none), so a plugin that predates chats keeps working. A `chat` that is not a
chat of this file is 400 `'chat' must be a chat id of this file`. The mutating routes push a
`chats` event (below) to the file's tabs.

`providers` is `[{id, name, path, model, models}]`, found ones only, Claude Code first. A model is
`{id, name, efforts, default_effort}`. `models` is the same lists by provider id. `session` and
`commands` are those of the current provider.

`/status` gets `chat: {busy}` on each file that has a session.

Message: `{id, from: me|claude|system, text, t, images?, quote?, answer?, actions?, questions?, error?}`.
Ids grow per file and keep growing after a restart.

- `images`: data URLs (png, jpeg, gif, webp). Saved to uploads, shown as
  `/chat/uploads/...`, sent to Claude as image blocks next to the text block.
  Anything else is dropped.
- `quote`: id of an earlier message. Stored as `{id, from, text}`; the quoted
  text goes to Claude too.
- `answer`: `{msg, i}` = answer to question i of message msg. Stored with the
  quote `Питання {i+1}. <question>`; Claude gets the question with the answer.
  Ignored if that question does not exist.

Busy rules: a message sent while busy waits and goes to the same process in
order. Stop sends an interrupt control request; if the turn does not end in
`STOP_GRACE` seconds the process is killed and the next message resumes the
session. Stop adds no line to the chat. A crash or a missing `claude` binary
adds a `system` message with `error: true` and the stderr text.

Slash commands. `commands` is `[{name, description, hint, aliases}]`. It comes
from Claude's `init` and `commands_changed` events and is cached in
`commands.json`. Names with spaces (MCP prompts) are dropped. Before Claude
ever ran, a built-in fallback list is used. A text that starts with `/name`
and has no images and no answer is a command:

- `/clear`, `/reset`, `/new`: handled by the bridge. It ends the process, drops
  the stored session id and adds a system note. The history stays. The next
  message starts a fresh session. Queued in order when busy.
- terminal-only (`/help`, `/exit`, `/resume`, `/login` and similar): not sent,
  a system note says so.
- unknown name (only once the real list is cached): not sent, a system note says so.
- `/model`, `/effort`, `/fast`: not sent, a note says to pick the model and the effort in the settings. Not in the list.
- anything else goes to Claude as typed, without the quote. `/compact` shows
  the activity line while Claude compacts and a system note on `compact_boundary`.

These notes have no `error` flag. The UI draws them neutral (`.msg.system.info`).
`/tmp/x` and `//x` are plain text.

Claude Code errors are shown in Ukrainian by `chat.error_text(kind, raw)`: one
clear line, then the original text as the detail line. The kind is the
assistant event `error` field (`authentication_failed`, `rate_limit`,
`billing_error`, `server_error`, `invalid_request`) or the result subtype
(`error_max_turns`); if there is none, the text is matched. The CLI's own
English error bubble (`is_api_error_message`) is not stored as a Claude message.

## Selection context

Like an IDE that tells the agent which file is open, the plugin tells it what the
designer is looking at. It is a pointer, not a limit: the system prompt says the
agent may still read and change anything else (variables, styles, components,
other pages).

- `code.js` posts `{type: "context", context}` to the UI on start, on `need-identity`,
  on `selectionchange` and on `currentpagechange`:
  `{page: {id, name}, sel: [{id, name, type}], more, in: [{id, name, type}]}`.
  `sel` holds the first 20 selected nodes, and `more` counts the rest. `in` holds, for
  each of those nodes, the nearest SECTION, or else the top-level frame, component or
  group. It is deduplicated, at most 5, and never the node itself. Names are cut to
  80 characters.
- The UI shows it as a chip above the composer: one node and where it is, "N selected",
  or the page when nothing is selected. Every `chat-send` carries it as `context`,
  except slash commands. ✕ turns it off until the next selection or page change. My
  messages keep a small line saying what they referred to.
- `chat.py` cleans it (`clean_context`: known fields only, the same caps, a broken one
  is dropped and the text still goes), stores it on the message, and puts one line
  before the text for the agent:
  `[Designer's view: page "Logbook" (1:1). Selected: "Header" FRAME 4:1, in "Home" SECTION 2:1]`.

## Error states

Every state has a test. The chat never stays busy, and every message to the
user is in the chat's language (`uk`, `en` or `vi`; the Ukrainian texts are quoted below).
Python tests are in `tests/test_chat_errors.py` unless a file
is named; UI tests are checks in `tests/chat_dom.test.js` (function
`errorStates` unless named), `tests/chats_dom.test.js` (the v4 screens) and `tests/chat_ui.test.js`.

In v4 an error message is drawn by its `kind` (set by the bridge, with `until` for a limit and the
exit code and log for a crash). A turn that ends in error also shows a step row `[error]`; the
chat row in the list is `error` and the `chats` row carries `err: {kind, until}`.

| Kind | In the thread | On the list and the mini bar |
|---|---|---|
| usage limit | red band with the reset time and a Continue chip | red band: chats waiting in the queue will not run |
| crash | note with the exit code, a folded log and Run again; what was already written stays | the chat is in the error group |
| not logged in | note with `$ claude /login` and Send again | the chat is in the error group |
| lost session | gray note, a new session was opened | nothing |
| bridge lost mid-turn | the live line becomes `connection lost · localhost:8787 [retry in 2s]` and a band; the turn goes on at the bridge and the missing steps come back on reconnect | red band, rows dimmed, mini bar `bridge disconnected` |

The rows below are the cases and their tests.

| State | What the user sees | Test |
|---|---|---|
| no `claude` and no `codex` | error note: Не знайшов Claude Code чи Codex ... Встанови один із них. Again on every try. The plugin shows the no agent card. | `test_missing_claude_binary_says_how_to_fix_it`, `test_chat.py::test_missing_claude_binary_is_a_clear_error` |
| `claude` cannot run (not executable) | error note: Не вдалося запустити Claude Code | `test_claude_that_cannot_run_is_a_clear_error` |
| Not logged in | one error note: Claude Code не увійшов в акаунт ... виконай /login. No English Claude bubble. | `test_not_logged_in_is_one_clear_line` |
| Subscription limit used up | error note: Ліміт підписки Claude вичерпано, with the reset time | `test_used_up_subscription_limit_is_explained` |
| Billing, overload, bad request, unknown API error | error note per kind (оплата, сервер, не прийняв запит, generic) | `test_api_errors_are_explained`, `test_error_text_is_clear_ukrainian` |
| Too many turns (`error_max_turns`) | error note: Claude зробив забагато кроків | `test_too_many_turns_result_is_explained` |
| `error_during_execution` with `errors` list | error note with those errors | `test_execution_error_shows_its_errors_list` |
| Broken output lines (not JSON, odd shapes, bad UTF-8) | nothing; they are skipped, the reply comes | `test_broken_output_lines_are_skipped` |
| Claude exits in the middle of a turn | error note with stderr; next message resumes | `test_exit_in_the_middle_of_a_turn_is_reported`, `test_chat.py::test_a_crash_is_reported_and_the_next_message_resumes` |
| Crash after part of the reply | the part already written stays, plus an error note | `test_crash_after_part_of_the_reply_keeps_that_part` |
| Claude dies while idle | nothing; the next message resumes the session | `test_process_dying_while_idle_is_silent_and_the_next_message_resumes` |
| Resume of a session that no longer exists | note: Стару розмову з Claude не знайдено. Почав нову. Then the reply. | `test_lost_session_starts_a_new_one_and_answers` |
| Hanging turn | typing line and seconds; Stop ends it (kill after `STOP_GRACE`) | `test_chat.py::test_stop_kills_a_session_that_ignores_the_interrupt` |
| Stop during a turn | the turn ends, no chat line | `test_chat.py::test_stop_interrupts_the_turn_without_a_chat_line` |
| Stop while Claude is still starting | the turn ends, chat idle | `test_stop_while_claude_is_still_starting` |
| Stop twice, then send again | idle, then a normal reply | `test_stop_twice_then_send_again` |
| Stop when idle | nothing | `test_chat.py::test_stop_when_idle_is_harmless` |
| Sending while busy | message waits, answers come in order | `test_chat.py::test_messages_sent_while_busy_are_answered_in_order` |
| Window reopened mid-turn | busy state, step and time come back; Stop works | `test_window_reopened_mid_turn_gets_busy_and_can_stop`, `busyStreamStop` (opened mid-task) |
| Reply lands while the window is closed | the reply is in history on open | `test_reply_that_lands_while_the_window_is_closed_is_in_history` |
| Bridge stops mid-turn | after restart: error note Міст зупинився, поки Claude працював. Not busy. | `test_bridge_restart_mid_turn_leaves_a_note` |
| Socket drops mid-turn, then reconnects | Stop gives toast Немає зв'язку з мостом; on return the chat reloads and busy follows history | `errorStates` |
| Stop pressed, socket dropped before it arrived | after reconnect Stop can be pressed again | `errorStates` |
| Stop cannot be sent | toast Не вийшло зупинити; Stop works again | `errorStates` |
| Bridge down at plugin start | Stop: toast Немає зв'язку з мостом. The composer's plain text is held by the plugin (toast `heldOffline`) and sent once the bridge is back and that chat is loaded; answers, buttons and photos keep their toast and stay on screen | `errorStates`, `sending` |
| Send throws on the socket | toast Не вийшло надіслати; text stays | `errorStates` |
| Send refused by the bridge | toast Не вийшло надіслати; text comes back | `sending` |
| Broken data on the socket | nothing; no script error | `errorStates` |
| Window has no file id yet | send is refused: toast Не вийшло надіслати | `test_window_without_a_file_id_is_refused_not_ignored` |
| Chat code fails on the bridge | send refused; the plugin socket stays up | `test_a_chat_failure_does_not_drop_the_plugin_socket` |
| Unknown or bad doc id over HTTP | empty idle chat / 400 | `test_chat.py::test_unknown_doc_has_empty_idle_chat`, `test_chat.py::test_bad_doc_is_rejected` |
| Photo too big or broken | error note: Фото не додано. The text is still sent. Photo only: refused. | `test_too_big_or_broken_photo_is_dropped_with_a_note`, `test_chat.py::test_bad_images_are_dropped` |
| Odd `images` field (not a list, nulls) | nothing breaks; text is sent | `test_odd_images_field_never_breaks_the_chat` |
| Photo cannot be saved (disk) | error note: Фото не додано | `test_photo_that_cannot_be_saved_is_dropped_with_a_note` |
| Photo cannot be opened in the UI | toast Не вийшло відкрити фото | `photos` |
| History file corrupt | a clean chat | `test_corrupt_history_file_starts_a_clean_chat` |
| History file with wrong shapes | good messages load, new ids stay unique | `test_history_file_with_wrong_shapes_still_loads` |
| sessions.json corrupt | a new session starts | `test_corrupt_sessions_file_starts_a_new_session` |
| History cannot be saved (disk) | one error note: Не можу зберегти історію чату на диск. The chat goes on. | `test_history_that_cannot_be_saved_does_not_block_the_chat` |
| Two plugin windows on one file | both see the same chat | `test_chat.py::test_same_file_in_two_tabs_both_see_the_chat` |
| Events of another file | ignored | `loadAndModes` |
| clientStorage off in Figma | the plugin opens as the bar; the chat icon still works | `chat_ui.test.js` modeTests (storage off) |
| Error note in the chat | system row drawn by its kind (see above), no quote button | `errorStates`, `errorNotes` (`chats_dom.test.js`) |

Not covered on purpose: a turn has no timeout (the user stops it); a refused
send puts the text back but not the photos; one stdout line over 64 MB is
skipped; a WS message over 16 MB closes the socket (photos are shrunk first).

## Live events

Pushed over the plugin WebSocket, only to tabs whose docSig is that file
(two tabs of one file both get them):

    {"type": "chat", "doc": "<docSig>", "chat": "<chat id>", "event": {...}}

Events of one chat (`message`, `busy`, `activity`, `delta`, `commands`, `history`, `phase`, `ctx`) carry its `chat`.
`chats` and `settings` are about the file, so they have no `chat`.

| kind | fields | when |
|---|---|---|
| `message` | `message` | a message is stored (mine, Claude's, system) |
| `busy` | `busy` | a turn starts / ends |
| `activity` | `text` | a tool call starts (stored entries also have `t`) |
| `delta` | `text` | streamed text of the current reply |
| `commands` | `commands` | Claude's command list changed |
| `chats` | `current, chats, pen, running` | the list changed (new, rename, delete, seen), a chat changed state or phase, the pen changed hands or line, or an answer to `chat-list`. State, phase and pen changes push only when the content differs from the last event; new, rename, delete, seen and the answer to `chat-list` always push. See below |
| `phase` | `phase, text, since, pen, step?` | what one chat's turn is doing, see below |
| `ctx` | `pct` | the chat's context use changed, see Context use |
| `settings` | `providers, settings, models, commands, error?` | the agent settings changed, a recheck, or an answer to `chat-settings`. Sent to every tab, each with its own doc |

A `chats` row's `sub` is a line of at most 60 characters for the list (while busy the tool's activity line, for `needs_you` the first open question or fact, for `error` the first line of the error, otherwise the first line of the last reply) or null. `ask` is null except for `needs_you` with a question: `{msg, i, q, opts}`, `msg` the message id and `i` the question's index, as `chat-send {answer: {msg, i}}` expects, `opts` up to two answers the question names itself (often none).

Socket messages from the plugin for the settings: `{type: "chat-settings"}` (get, answer to the
asker), `{type: "chat-settings", provider?, model?, effort?}` (set; on a bad value only the asker
gets the event with `error`), `{type: "chat-detect"}` or `{type: "chat-recheck"}` (look again).
The plugin also accepts the kind `providers` with the same fields.

Socket messages for chats, all with an optional `chat` (missing = the current chat):

| message | fields | answer |
|---|---|---|
| `chat-load` | `chat?, lang?` | a `history` event of that chat (with its current `phase`: the bridge pushes a phase only when it changes, so a window that opens mid-wait would not know the holder); it becomes the file's current chat |
| `chat-send` | `chat?, text, ...` | as `/chat/send`; an error is a `refused` event |
| `chat-stop` | `chat?` | stops that chat's turn |
| `chat-remember` | `chat?, mid, i, how` | marks a suggested fact |
| `chat-list` | | a `chats` event to the asker |
| `chat-new` | `title?` | `chats` event to every tab of the file; `current` is the new chat |
| `chat-rename` | `chat, title` | `chats` event |
| `chat-delete` | `chat` | `chats` event |
| `chat-seen` | `chat` | `chats` event |
| `chat-mode` | `chat, mode?, level?` | `chats` event; a bad value is a `refused` event |
| `chat-plan` | `chat, msg, action` | as `/chat/plan`; an error is a `refused` event |

A bad `chat` id is a `refused` event with the error above. A `refused` event carries `for`, the type of the
request it answers (`chat-send`, `chat-seen`...), and its envelope carries the `chat` when the request had one. The
window gives text back, and toasts, only for `chat-send` and `chat-new`; a refused `chat-seen` of a chat deleted a
moment ago changes nothing on screen.

### `chats`

`chats` is `[{id, title, updated, state, phase, undo, sub, ask, mode, level, plan, ctx, step, err?}]` in the file's order (`err` only on a row in `error`; the fields are described below and in Modes, plans, changes and context use). `current` is the
current chat id. `pen` is the file's pen without its write log: `{holder, queue}`, with
`holder` = `{id, label}` or null and `queue` = `[{id, label}]`. `running` is how many chats have
a turn on that is not waiting for a run slot. (`GET /chat/list` returns the same rows.)

`state` is one code per chat. A busy chat takes the first of: `holding` (it holds the pen),
`queued_pen` (it waits for the pen), `queued_slot` (it waits for a run slot; at most
`MAX_RUNNING` = 3 turns run at once in a file), `running`. An idle chat takes the first of:
`needs_you` (the last agent message has a question or an undecided fact to remember, or any agent
message since you wrote has a plan waiting for approval, and you have not written since), `error` (the last message is an error), `done_unseen` (a turn finished
after `seen_at`, not stopped, not failed), `stopped`, `idle`.

`undo` is `"mine"` when the chat's last turn wrote and nobody wrote after it, `{after: label}`
when someone did (`label` is the other chat's title, or `terminal`), and null when that turn did
not write.

### `phase`

`{phase, text, since, pen}` for one chat. `phase` is null when the turn ends, else one of
`stopping`, `pen_wait`, `pen_held`, `tool`, `writing`, `thinking`, `starting` (first match of
that order; the last four are the agent's own stage). `text` is the tool's activity line for
`tool` and `pen_held`, else empty. `since` is the epoch ms when the phase code began (it does
not move when only the text changes). `pen` is `{holder, position}` (the holder's label and the
1-based place in line) for `pen_wait`, else null. It is pushed only when the code, the text or
the pen line changed; the `history` event carries the current one for a busy chat.

### The pen

A file has one pen: one writer at a time, first come first served. A chat holds it from its
first exec without `--parallel` to the end of its turn; the codes above come from it. The contract for
agents (503 `pen busy`, 409 `pen: granted`, 409 turn is over, how long to wait) is in AGENTS.md, and the code is
`pen.py`; it is not repeated here.

### `commit-undo`

When a turn that held the pen ends (or the chat is closed while holding it), and when a terminal
exec that wrote gives the pen back, the bridge sends every tab of the file a plain socket
message `{"type": "commit-undo"}` (not a `chat` event). The plugin calls `figma.commitUndo()`,
so the turn's writes are one undo step and the next writer starts a new one.

Activity is kept only while busy (last 30) and cleared when the turn ends.

## Modes, plans, changes and context use

### Modes and levels

Each chat has a `mode` (`edit`, `plan` or `ask`) and a `level` (`null`, `fast` or `deep`), both kept in
its entry in `history/<doc>/index.json`. A new chat takes the mode of the last one used. Set them with
the `chat-mode` socket message or `POST /chat/mode`; a `chats` event follows. The turn's mode is fixed
when the turn starts, so a change during a turn applies to the next one.

- `plan` and `ask` add a read-only sentence to the system prompt (Claude restarts with `--resume`).
  The write block below is what enforces it, so both providers obey it.
- `fast` runs Sonnet at low effort and `deep` Opus at high effort (Codex: its default model at low or
  high effort). `null` keeps the general settings.

**Read-only rule.** An Ask chat, and a Plan chat before its plan is approved, may only read. A
non-`--parallel` exec from such a chat gets HTTP 403:

    {"ok": false, "read_only": "ask" | "plan",
     "error": "This chat is in Ask|Plan mode: it can only read. Use --parallel to read; ask the designer to switch to Edit to change the file."}

Nothing runs and the pen is not touched. The checks run in this order: the turn-over 409, then this
403, then the pen. The chat's own mode applies on any file it targets. Terminals and `--parallel` reads
are never limited.

### Plans

In Plan mode the agent ends its reply with a ` ```plan ` block: one step per line, at most 12 (numbers
and bullets are dropped). The message is stored with `plan: [str]` and `plan_state`:

- `pending`: the gate is open. The chat is `needs_you`, and its `chats` row has `plan: true`.
- `approved`: the designer approved it.
- `replaced`: a newer plan, feedback (a plain `chat-send`) or a redo took its place.

`chat-plan {chat, msg, action}` (or `POST /chat/plan`) with `action` `approve` or `redo` acts on the
chat's newest pending plan. A `msg` that is not that plan, or a busy chat, is a 409 `plan is not
pending`. An approval switches the chat to Edit mode (stored, as `POST /chat/mode` does, before the turn
starts, so approving also works from Ask), stores a `me` message with `plan_of` and starts the turn that
executes the plan; that turn's record gets a `plan` step. From then on the chat is a plain Edit chat:
later turns (an answer, "continue", a rerun, a queued message) may write. A plan block outside an unapproved Plan turn is hidden and makes no gate.

The agent is asked to write `▸ i/N` before each step of an approved plan. The line is removed from the
text, and the step shows as `step: [i, N]` in the `phase` event, in `history`'s phase and in the row's
`step` (`null` when idle or unknown).

### Changes

The plugin listens to `nodechange` on the open page only. Each change carries a kind (`create`,
`delete`, `rename`, `edit`), the node id and the old and new name; names come from a cache of up to
20 000 nodes (rebuilt when an exec carries `snap`, and cleared when the page changes, so a rename
there can arrive with `from: null`; the changes card shows it as the new name alone). The plugin sends the
bridge `{type: "changes", rids, items, n}`. `rids` are the execs running now or ended within 1 s, on
the sandbox clock, and `n` is the true count (`items` is cut down).

The bridge gives the changes to the newest write exec of a chat among those `rids`. A chat's turn
record then carries `changes: {n, items, page_only: true}` (at most 50 items; `page_only` says the
other pages are not watched) and an `edit` step. A chat's first write of each hold of the pen
asks for `snap`.

A change whose rids hold only reads of a chat that may not write is a violation, unless a write exec
(not `--parallel`) on the same file is running or ended within the last 5 seconds: then the change may
be its own and nobody is blamed (the designer's own edits inside that window are still misattributed).
A violation stops that turn like Esc, but the designer's queued messages stay and run next. The chat gets
a `read_only_wrote` system message, and the turn's record carries the same changes (`changes.n` is the
message's `n`, with an `edit` step), so they can be selected before ⌘Z. Other plugin and bridge messages:
`{type: "select", ids}` selects those nodes on the canvas (the plugin answers `{type: "selected", n}`).

### Context use

Each Claude chat has `ctx`, 0-100:

    round(100 * (input_tokens + cache_read_input_tokens + cache_creation_input_tokens) / contextWindow)

The tokens come from the `message.usage` of the last main-agent `assistant` event (a subagent's are
ignored). `contextWindow` is the largest one in the `result` event's `modelUsage`, 200 000 until a
result reports it. A `{kind: "ctx", pct}` event goes to the chat's tabs when the value changes;
`history` and each `chats` row carry `ctx`, and the chat's index entry keeps it at turn end (`null`
when unknown). Codex sends no usage, so it has no `ctx` and no meter.

## Plugin window

The chat window has two screens, the list and the thread, and a mini bar when the plugin is
collapsed. The design is v4 (spec: docs/superpowers/specs/2026-12-03-chat-management-design.md;
its screen codes L, T and N are used below).

**The list** (`#gList`) is the board of the file's chats. It opens first, and a plugin closed on
a thread reopens that thread when it was left less than 10 minutes ago. Chats are grouped by what
the designer must do: needs you, error, working, waiting for a slot, done, earlier. A row has a
state glyph, the title, a mono sub line and the time. The first chat that needs the designer
shows its question under the row with two numbered answers (click, or key 1/2). A pen holder
that is not a chat of the file (a terminal agent) is a `terminal` line at the top of Working.
The composer at the bottom starts a new chat with what is typed. The `⋯` menu of a row has
Rename (in place) and Delete.

The L states in plain words:

| Code | When | What shows |
|---|---|---|
| L1 | normal | the groups above |
| L2 | the list is loading (over 200 ms) | six skeleton rows; the composer works at once |
| L3 | the file has no chats | "What to do with this file?", one chip per project workflow |
| L4 | the search finds nothing | the none text and two actions: search inside the chats opened this session, new chat with the typed text |
| L5 | the bridge is lost | red band, running rows dimmed, the composer keeps the text and sends after reconnect |
| L6 | 3 chats already run | gray band; the next chat waits for a slot |
| L7 | a terminal holds the pen | the terminal line |
| L8 | 6 chats or more | search (`⌘K`), the error group above done, older chats folded into "... N more" |
| L9 | old plugin build | purple band, nothing blocked |

**The thread** shows one chat. The header has the back button (with a dot when another chat needs
the designer), the title (click to rename in place), a mono status line (`working · holds the
pen`, `waits for the pen`, `needs you`...) and a small menu (Rename, Delete chat). Each turn is a
group: the message of the designer, the step rows (a turn older than the newest folds into "N
steps" from 4 steps), the reply as plain text, and a footer with the turn's own time. The live
line under the thread follows the phase: starting, thinking (shimmer), tool (spinner and the
activity text), writing (the reply streams in with a cursor), waiting for the pen (with a See link
to the chat that holds it), stopping, and a warning once the phase is much longer than usual.

The T states follow `phase` and the end of the turn:

| Code | State | What shows |
|---|---|---|
| T1-T4 | starting, thinking, tool, writing | the live line |
| T5, T6 | waiting for the pen, holding it | the pen line, then step rows for the writes |
| T7 | a message sent while a turn runs | a queued chip above the composer until the agent takes it; `⌘Enter` stops and sends it |
| T8, T9 | stopping, a long run | a spinner until the process ends; an orange clock and a key hint |
| T10 | done | the step rows, the reply, the turn footer, Continue and the note `⌘Z undoes this whole turn` |
| T11 | done, another chat edited later | the note names that chat: `⌘Z` undoes its edits first |
| T12 | stopped | `Stopped after N steps` (N = the steps before it), Continue |

A turn record's steps are `{k, text, ms}`. `done` and `error` carry their own words in `text`. The others
carry none, so the plugin words them from its own table: `thought` (no text; `Thought [2s]`), `pen` (`text` is the
label of the chat or terminal that held the pen; `Got the pen after 14s · waited for Audit`) and `stopped` (no text;
`Stopped after N steps`).

There is no Undo button: the plugin API has no undo command, only `figma.commitUndo()`, which
closes one undo step. So the plugin says what `⌘Z` will undo, and the designer presses it in Figma.
After a turn that held the pen the bridge sends `commit-undo`, so one `⌘Z` takes back the whole turn.

**Questions (N1, N2).** The agent writes a question with its options in the `questions` block, one
line each: `Question? | A | B — reason | C` (two to four options, the recommended one first, an
optional reason after ` — `). `chat.py` stores a question as a plain string unless options were
given, then as `{q, opts: [{t, why}]}`. The card says who asks (`Claude asks · 1/3`), numbers the
options (keys 1-4; `Esc` lets Claude choose) and stays as a record once answered. Other cards:
remember this rule (N3) and trust the file's instructions (N4), each with two buttons.

**The peek (N5, N6).** While a thread is open, another chat that needs the designer floats above
the composer: its title, the question, the numbered options and Open. Keys 1 and 2 answer it
without leaving the thread; the answered peek folds into one line for four seconds.

**Delete needs two clicks.** Delete (in the row menu or the thread menu) turns into `Really
delete?` in place; a second click deletes, anything else puts it back. There is no modal. A chat
deleted in another window sends an open thread back to the list.

**The composer** is a pill: `+` (selection, photo, workflows, project context), the box, a mode
button (disabled for now) and a round send button that turns into Stop while the agent works. A
key hint line under it follows the phase: idle `Enter send`, busy `Enter queue · Esc Esc stop`,
asking `1-4 pick · Enter send · Esc skip`. `Esc Esc` stops a turn, `⌘Enter` stops and sends. The
idle hint has no `⇧Tab` and no `@ layer` yet, since neither exists.

**The mini bar** is the collapsed plugin, 220x28: `Figmosha`, one glyph and one line, by priority
(`ChatsCore.mini`): a chat needs you; connecting; old plugin build (`re-run plugin`); bridge lost
(`bridge disconnected`); an error; chats working; chats done; then `ready`. A click opens the chat
that needs the designer; the list when several do; otherwise the chat opened last.

**`figma.notify`.** When a chat becomes done, needs you or fails while the plugin is the mini
bar, the UI sends `{type: "notify", chat, text}` and code.js raises one `figma.notify` (4 s, an
Open button, text cut to 120 characters). Open switches to the chat window and sends the UI
`{type: "open-chat", chat}`. The UI decides when, once per state change of a chat; the first list after the plugin opens never notifies.

Fonts: Geist and Geist Mono are served by the bridge at `GET /fonts/{name}`.

Settings page layout: a plain list of rows on the page, no cards. Each row (`.srow`) has the
label (`h3`) on the left and a native `<select>` on the right (at most 60% of the row). Visible rows
are split by a 1px `--line` divider; a hidden row adds none. Every setting is a dropdown.

Settings page, agent part: three dropdowns after the language, Агент
(Claude Code, Codex), Модель and Зусилля. A provider that is not found is a disabled option. The
models and the efforts come only from the bridge. A change sends one `chat-settings` over the
socket (never a `settings` post to code.js); the selected option follows the bridge's `settings`
event, and a re-render sends nothing and keeps the focus.
With an older bridge (no `providers` in history) the chat works as before. With provider
Codex the slash popup shows only `/clear`.

Two states, switched by the chat icon:

- bar: 220x28, the mini bar described above; the state is also in the colored status icon `#icon` (class `st-ok|st-busy|st-err|st-update|st-conn`, title and aria-label in words); buttons on the right live in `#barActions`
- chat: 380x560 by default, resizable by its edges (see Window size); the list and the thread

`code.js` remembers the state in `figma.clientStorage` key `figmosha-ui-mode`
and restores it on start. The UI asks with `{type: "ui-mode", mode}`; code.js
resizes, stores, and answers `{type: "ui-mode", mode}`. Unknown modes are ignored.

The settings icon next to the chat icon (chat mode only) opens the settings
page: interface scale (90, 100, 110, 125 percent), theme (System, Light,
Dark) and language (Українська, English, Tiếng Việt), each a dropdown (`#sScale`, `#sTheme`, `#sLang`).
A change sends one message and keeps the focus on the dropdown. The UI sends `{type: "settings", scale, theme, lang}`; code.js stores it in
`figma.clientStorage` key `figmosha-settings` and resizes the window (bar and
chat) by the scale. On start code.js keeps the window hidden (`visible: false`),
reads both keys, sends `{type: "settings", ...}` (defaults 1, `system` and `uk` when
empty or invalid; settings stored before lang existed give `uk`), resizes, then shows the window. The UI zooms the page with
`--ui-scale` on `<html>`. System follows the `figma-dark` class Figma puts on
`<html>` (`themeColors: true`); the dark color set is `:root.dark`.
The dark set copies Figma UI3 dark: neutral greys (panel `#2c2c2c`, list
`#1e1e1e`, hover and own bubble `#383838`, borders `#444444`/`#545454`), white
text, muted `#b3b3b3`, Figma blue `#0d99ff` (filled buttons `#0a6dc2` for
white text contrast). Values are plain hex, not `--figma-color-*`, because Dark
can be picked while Figma is light. Rules outside the two token blocks hold no
color literals: shadows, the photo remove overlay and the glow go through
tokens (`--compose-shadow`, `--pop-shadow`, `--scrim`, `--on-scrim`,
`--glow-a`, `--glow-b`). Fills nested in a panel (code, pre, table head, chip
number, choice icon, header badge) use `--well`, Figma secondary `#383838`;
inside the own bubble it is `--well-me` `#444444`. In dark the toast is a
`#383838` pill with a ring (`--toast-*`). Light values are unchanged. `tests/colors_lint.test.js`
checks that no raw color is used outside the two token blocks.

Window size. In chat mode (the settings page too) the window is resized by
dragging any edge or corner. There are no grips or icons: eight empty
`.rz` zones (`data-edge` n s e w ne nw se sw, 6px edges, 4px on the right,
12px corners; the overlay scrollbar thumb sits just left of the right zone,
see Scrollbars) sit above everything with the resize
cursors. They are `display:none` in bar mode, and the bar is never resized.
The UI captures the pointer on the zone and sends `{type: "resize", w, h}`
at most once per animation frame, then `{type: "resize", w, h, done: true}`
once on pointerup. w and h are CSS px at scale 1: start size
(`innerWidth/innerHeight`) plus the `screenX/screenY` delta, divided by the scale.
code.js acts only in chat mode, ignores anything but two finite numbers, clamps
the base size to 320x400 .. 900x1400, calls `figma.ui.resize(w*scale, h*scale)`
and on done stores `{w, h}` in `figma.clientStorage` key `figmosha-chat-size`.
On start and on the chat icon chat mode uses that size (an invalid value gives
380x560). A scale change keeps the base size. Left and top edges: the message also
carries `edge`, and for w, nw, sw, n, ne code.js keeps the opposite side in
place. At the first step of a drag it reads `getPosition().canvasSpace` and the
window size, then after each resize calls `figma.ui.reposition` moved by the
size change / zoom. Done clears that anchor. Old Figma without getPosition or
reposition only resizes. A window resize also refits the composer height. A drag whose
pointerup is lost outside the iframe ends on the next move with no button held.

Window position. code.js keeps the chat position per user in
`figma.clientStorage` key `figmosha-chat-pos` as WINDOW space `{x, y}`
(`figma.ui.getPosition().windowSpace`, px from the Figma window corner), so it
is the same screen spot whatever the canvas zoom or scroll. Chat mode only: the
bar stays where Figma puts it and its position is never stored. There is no
window-moved event, so in chat mode code.js polls `getPosition` once a second
(one `setInterval`, stopped on the switch to bar and on `figma.on("close")`).
The spot read when chat mode starts (after the restore) is the baseline. A new
spot is stored once it held still for one tick, so a window that does not
move writes nothing. It is also stored at once on `{type: "resize", done}` and
right before the switch to bar (only when it differs from the stored one).
Restore: on start in chat mode (the welcome screen too) and on the bar to chat
switch, after the resize, a stored value with two finite numbers is clamped to
x in [0, max(0, bounds.width*zoom - 80)], y in [0, max(0, bounds.height*zoom - 40)]
of the current `figma.viewport`, converted to canvas space
(`bounds.x + x / zoom`, `bounds.y + y / zoom`) and passed to
`figma.ui.reposition`. Window space starts at the Figma window corner, but the
viewport starts below the toolbar and right of the left panel. So when
`getPosition` gives both `windowSpace` and `canvasSpace`, code.js measures that
offset (ox, oy) from the current spot first: the clamp becomes
[0, max(0, ox + bounds.width*zoom - 80)] (same for y), and the canvas point is
`bounds.x + (x - ox) / zoom`. Without it the offset is 0. Without this the
window would drift by the panel size on every run. A bad value is ignored. Older Figma without
`getPosition`, `reposition`, `viewport` or `figma.on`, a throwing
`getPosition` and storage errors are all ignored: nothing throws.

Language. All UI texts live in `I18N = {uk, en, vi}` in `ui.html` and go through
`t(key, vars)`. A switch re-renders at once, sets `<html lang>`, and sends
`{type: "chat-load", lang}` again. The bar status line (Connecting, New version)
stays English in both. code.js keeps lang too: the re-run hint follows it.
The bridge gets lang on `chat-load` and `chat-send` (socket) and `/chat/send`
(HTTP). A missing or bad lang keeps the doc's stored one (`uk` by default).
Each doc keeps lang in `history/<doc>.json`, and `history` events carry it.
lang sets the system prompt line (Reply in Ukrainian / Reply in English) and the
language of the bridge notes and errors. On a change the bridge closes Claude
gently at the next turn and starts it again with `--resume`: the session stays.
Uk texts are the same as before.


Scrollbars. The message list, the settings page and the welcome screen hide the
native scrollbar (`scrollbar-width:none`, `::-webkit-scrollbar` display none), so
the content uses the full width (the list has 12px padding on both sides). JS adds
an empty `aria-hidden` rail `.sbar[data-for=<area id>]` next to each area (not
inside it, so innerHTML renders keep it), absolute, `right:4px` (left of the e zone,
z-index below the `.rz` zones), `pointer-events:none`, no track. Its thumb
`.sbar-thumb` is 3px wide, 6px on hover or drag, a pill in a `--faint` mix.
Height is max(24, ch*ch/sh), place follows scrollTop; it updates on scroll,
ResizeObserver, window resize and a MutationObserver on the area (streaming too).
All of these only queue one update per animation frame, and unchanged values are not
written again, so a streaming reply does not force a reflow per chunk.
The rail is hidden without overflow, gets `on` on scroll or hover and fades out 1 s
after the last scroll (not during a drag; no transition with reduced motion).
Dragging the thumb (button 0, pointer capture, one pointerId) scrolls by
dy*(sh-ch)/(ch-thumb), with dy divided by the html zoom (UI scale) taken from
getBoundingClientRect/offsetHeight, so the thumb tracks the pointer at any scale; a
click does not jump. The `.cmds` popup keeps a thin native bar.

### Welcome screen

The first time a Figma file opens the plugin, the chat window shows a welcome
screen `#welcome` (role `dialog`): an inline SVG illustration (`svg.willo`,
colors only from the CSS tokens), a title, one intro line, five feature rows
`.wrow` with Solar icons, the chat composer at the bottom and a link to the
settings. The composer is the real `#cCompose` (field, paperclip, send): it
moves into `#welcome .wcomp` while the screen is open and back into `#chat`
when it closes, so the draft and the photos stay. The field has the focus. All its strings are in `WELCOME_TEXT = {uk, en, vi}` in `ui.html`. A language switch re-renders it.

- The flag is per file: `figma.root` pluginData key `figmosha-welcome`. Any
  non-empty value means seen. It is not in `clientStorage`, so another file
  that never saw the screen shows it again.
- On start code.js sends `{type: "welcome", show}` once, after `settings`
  (which keeps its shape `{type, scale, theme, lang}`). `show` is false when the flag
  is set or can not be read. When `show` is true, code.js resizes to the chat
  size (times the scale) and posts `{type: "ui-mode", mode: "chat"}` before it
  shows the window. This mode is not stored.
- A sent message (Enter or the send button, empty text does nothing), Esc,
  or the settings link close the screen. The message goes to the chat as usual. The UI posts
  `{type: "welcome-done"}` once and goes on to the normal chat (or to the
  settings). code.js writes `"1"` to the flag. Plugin data errors are caught.
- Tests: `tests/welcome_code.test.js` (code.js), `tests/welcome_dom.test.js` (UI), `tests/welcome_composer.test.js` (the composer).

### Empty chat

Two places can be empty. A file with no chats shows on the list "What to do with this file?"
(L3), the composer right under it and one chip per project workflow; a chip asks for a new chat
and sends its slash command to it when it opens. With chats there are no chips.

A thread with no messages and no stream shows the same card as the welcome
screen in `#cMsgs .hint.wempty`: the illustration, the title, the intro line
and the feature rows (`welcomeBody()` in `ui.html`). It has no composer and no
`welcomeH` id; the composer stays in its normal place. The art pattern id is
`wDotsE`, so it never doubles the id of the open welcome screen. The card shows
for a new chat after the welcome screen closes and for any chat whose history
is empty (a cleared chat too). The first message or stream replaces it.

### Onboarding

The very first run of a USER (any file) shows the onboarding `#onboard`
(role `dialog`) instead of the welcome screen. It has four steps `.ostep`:

1. What Figmosha with Claude does: an inline SVG illustration (chat panel and
   canvas, tokens only, its own pattern id `oDots`) and three rows with Solar icons.
2. Language: `[data-lang]` radios Українська / English / Tiếng Việt.
3. Theme: `[data-theme]` radios system / light / dark.
4. Scale: `[data-scale]` radios 90% / 100% / 110% / 125%.

Each choice applies at once through the normal `settings` message
`{type, scale, theme, lang}`, so the screen re-renders (language) or the window
resizes (scale) on the same step. Progress dots `.odot` mark the step
(`aria-current="step"`). Each radio group has one Tab stop, the checked card;
arrow keys move and pick. `#onBack` (hidden on step 1), `#onNext` (Далі, Почати on
step 4) and `#onSkip` (Пропустити) sit in sticky bars, so the screen fits
380x560 at scale 1 and 1.25. All strings are in `ONBOARD_TEXT = {uk, en, vi}`.

- The flag is per user: `figma.clientStorage` key `figmosha-onboarded`.
- On start code.js sends `{type: "onboarding", show}` once, after `settings` and
  before `welcome`. When `show` is true, code.js opens the chat size and sends
  `welcome` with `show: false`. The UI also ignores a `welcome` on that run.
- Почати on step 4, Enter on it, Пропустити, Esc or the settings button finish.
  The UI posts `{type: "onboarding-done"}` once (never `welcome-done`) and
  focuses the chat input. code.js stores the user flag and writes `"1"` to the
  file flag `figmosha-welcome`, so this file shows no welcome after it.
- Tests: `tests/onboard_code.test.js` (code.js), `tests/onboard_dom.test.js` (UI).
  The other harnesses seed `figmosha-onboarded: 1` in their fake
  `clientStorage`, as a user who already finished the onboarding.

`ui.html` keeps the pure chat logic in `<script id="chat-core">` as `ChatCore`:

- `renderText(s)` — escape HTML, then `**bold**`, `` `code` ``, fenced code as
  `<pre>`, newlines as `<br>`
- `actionLetter(i)` — A, B, C, D
- `initialState()` — `{messages: [], busy: false, activity: [], stream: "", commands: []}`
- `matchCommands(list, text)` — commands for the popup while the text is `/` and a
  name with no space: prefix matches first (aliases count), then substring
  matches; names starting with `_` hidden
- `commandHint(c)` — Ukrainian hint for known commands, else the first sentence
  of Claude's description
- `FALLBACK_COMMANDS` — used when the bridge sent no list
- `reduce(state, event)` — returns a new state for `history`, `message`
  (dedupe by id; Claude's message clears the stream), `busy` (clears activity
  and stream), `activity` (last 30), `delta` (appends to stream), `commands`
  (history keeps the old list when it has none)

Slash popup `#cCmds` above the compose box: arrows move, Enter or Tab or a click
picks (the input becomes `/name `), Esc closes it and keeps the text. Enter on a
fully typed name sends it.
