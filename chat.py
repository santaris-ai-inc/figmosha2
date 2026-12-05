"""Chat with an agent inside the Figma plugin: one session per file and provider.

The agent is Claude Code or Codex, picked on the plugin settings page with the
model and the effort (DATA_DIR/settings.json, one for the whole bridge).

Claude Code runs headless, one long-lived process per Figma file (keyed by the
plugin's docSig), and talks stream-json:

    claude -p --input-format stream-json --output-format stream-json \
           --verbose --include-partial-messages --model <model> --effort <effort> \
           --dangerously-skip-permissions [--resume <session_id>]

Codex runs one process per turn and prints JSON lines:

    codex exec [resume] [-i <photo>]... --json --skip-git-repo-check \
          --dangerously-bypass-approvals-and-sandbox -m <model> \
          -c model_reasoning_effort=<effort> -c developer_instructions=<str> [<thread_id>] -

The plugin window is only a view of that session. Messages, the session id and
pasted images live in DATA_DIR, so a bridge restart resumes the same session.
The contract (routes, events, message fields) is in docs/CHAT.md.
"""

import asyncio
import base64
import binascii
import json
import os
import sys
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from aiohttp import web

import pen
import project
import chats
from chats import DOC_RE, _read_json, _write_json

HERE = Path(__file__).resolve().parent

# Settings. Tests override these.
DATA_DIR = Path(os.environ.get("FIGMOSHA_CHAT_DIR") or (Path.home() / ".figmosha" / "chat"))
CLAUDE_CMD = (os.environ.get("FIGMOSHA_CLAUDE") or "claude").split()
CODEX_CMD = (os.environ.get("FIGMOSHA_CODEX") or "codex").split()
WORKDIR = HERE
STOP_GRACE = 5.0       # seconds an interrupted turn gets before the process is killed
HISTORY_LIMIT = 500    # messages kept per file
ACTIVITY_LIMIT = 30
CTX_WINDOW = 200_000        # the context window assumed until a result reports the real one
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 10 * 1024 * 1024

MAX_RUNNING = 3        # turns running at once in one file; the next ones wait for a slot
SESSIONS = {}          # (doc, chat) -> Session
SLOTS = {}             # doc -> asyncio.Semaphore(MAX_RUNNING)
_HISTORY = {}          # (doc, chat) -> (file stamp, messages): a chat with no session is read once
_SENT = {}             # doc -> the chats event its tabs were last sent
_TASKS = set()         # fire-and-forget pushes, kept so they are not collected half way
_INDEXES = {}          # doc -> chats.Index: exactly one live Index per file
_FOUND = None          # detect_providers() result, kept until a recheck or reset()
_MODELS = {}           # provider id -> [model item], read with _FOUND

# Hooks the bridge fills in (setup): who to push events to, and the guard.
_peers = lambda doc: []          # noqa: E731  doc -> [(ws, file name)]
_tabs = lambda: []               # noqa: E731  every plugin tab with a file id: [(ws, doc)]
_guard = None

UPLOAD_RE = re.compile(r"^[a-f0-9]{32}\.(png|jpg|gif|webp)$")
DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|jpg|gif|webp);base64,([A-Za-z0-9+/=\s]+)$")
BLOCK_RE = re.compile(r"```(actions|questions|plan)[ \t]*\r?\n(.*?)```[ \t]*", re.S)
SLASH_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9_:.-]*)(?=\s|$)")
PLAN_STEPS = 12          # steps a plan block keeps
PLAN_NUM_RE = re.compile(r"^(?:\d+[.)]|[-*+])\s+")
STEP_RE = re.compile(r"^▸ (\d+)/(\d+)$")     # the agent's "starting step i of N" line


def step_marker(line):
    """[i, N] when the line is exactly a step marker with 1 <= i <= N, else None."""
    m = STEP_RE.match(line.strip())
    if m and 1 <= int(m.group(1)) <= int(m.group(2)):
        return [int(m.group(1)), int(m.group(2))]
    return None
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_:.-]*$")

# Slash commands. Claude Code runs most of them in -p mode too; these are
# the exceptions. /clear is done by the bridge (a new session for the file),
# the terminal ones only print "isn't available in this environment".
CLEAR_COMMANDS = {"clear", "reset", "new"}
TERMINAL_COMMANDS = {
    "help", "exit", "quit", "resume", "continue", "login", "logout", "ide", "terminal-setup",
    "vim", "theme", "permissions", "allowed-tools", "statusline", "keybindings", "status",
    "memory", "add-dir", "hooks", "export", "plugin", "plugins", "bug", "feedback",
    "release-notes", "upgrade", "privacy-settings", "tasks", "copy", "rewind", "agents-ui",
}
# The model and the effort come from the plugin settings, so these are refused.
LOCKED_COMMANDS = {"model", "effort", "fast"}
# Codex in exec mode has no slash commands: the bridge does /clear, the rest is refused.
CODEX_COMMANDS = [{"name": "clear", "description": "", "hint": "", "aliases": ["reset", "new"]}]
# Shown before Claude has started once and told us its list (system/init).
FALLBACK_COMMANDS = [
    {"name": "clear", "aliases": ["reset", "new"]},
    {"name": "compact", "hint": "<optional custom summarization instructions>"},
    {"name": "context"}, {"name": "usage", "aliases": ["cost", "stats"]},
    {"name": "init"}, {"name": "rename", "hint": "[name]"},
    {"name": "recap"}, {"name": "code-review", "aliases": ["review"]}, {"name": "security-review"},
    {"name": "simplify"}, {"name": "mcp"}, {"name": "config", "hint": "key=value"},
]

SYSTEM_PROMPT = """\
You are talking to a designer through a chat panel inside Figma (the Figmosha plugin).
The Figma file of this chat is "{name}". figmosha.py already targets it
(FIGMOSHA_TARGET is set), so do not pass -T unless you mean another file.
Use figmosha.py to read and change the file. {reply}
Keep replies short and plain: the panel is narrow.
When it helps, end a reply with up to 4 next steps the designer can click,
first one recommended, as a fenced block:
```actions
First option
Second option
```
Open questions you need answered go in a ```questions block, one per line. When the answer is
a choice, put two to four options after the question, separated by " | ", the one you recommend
first, and a short reason after " — " if it helps, for example:
```questions
Which blue for the buttons? | Navy — used on 9 of 12 buttons | Sky | Keep both
```
In Plan mode only, a fenced block opened with ```plan holds your plan: one step per line,
at most 12 steps, for example:
```plan
Frame the three cards
Bind the fills to variables
```
A message may start with [Designer's view: ...]: the page and the selection when they
sent it. "This", "here" and "it" mean that selection. It is a pointer, not a limit:
read and change anything else in the file (variables, styles, components, other
pages) as the task needs.
Other chats may work on this file at the same time. Only one of you can change it at once
(the pen). If figmosha.py says "pen busy", nothing ran: run the same command again to keep
your place. If it says you now hold the pen, the file changed while you waited: re-read what
you need before you change it.
"""

MODE_PROMPT = {
    "edit": "",
    "plan": "Plan mode: read the file (figmosha.py with --parallel) but do not change it. "
            "End your reply with a numbered plan in a fenced plan block, one step per line. "
            "The designer approves it before you change anything.",
    "ask": "Ask mode: read only. Use figmosha.py with --parallel; never change the file. "
           "Answer the designer's question.",
}
LEVEL_CHOICE = {"claude": {"fast": ("sonnet", "low"), "deep": ("opus", "high")},
                "codex": {"fast": (None, "low"), "deep": (None, "high")}}      # None = the default model


def _system_prompt(doc_name, reply, mode):
    base = SYSTEM_PROMPT.format(name=doc_name, reply=reply)
    return base + ("\n\n" + MODE_PROMPT[mode] if MODE_PROMPT[mode] else "")


def _apply_level(cfg, level):
    """The settings with a chat's thinking level on top: fast/deep set the model and effort."""
    pick = LEVEL_CHOICE.get(cfg["provider"], {}).get(level)
    if not pick:
        return cfg
    model = pick[0] or _default_model(cfg["provider"])
    if not model or not _model(cfg["provider"], model):
        model = cfg["model"]
    return {**cfg, "model": model, "effort": _effort_for(cfg["provider"], model, pick[1])}


# The designer's page and selection, sent by the plugin with each message (docs/CHAT.md,
# Selection context). Whatever arrives is cut down to these caps; a broken one is dropped.
CTX_SEL, CTX_IN, CTX_NAME, CTX_ID = 20, 5, 80, 40


def _ctx_node(n, page=False):
    if not isinstance(n, dict) or not isinstance(n.get("id"), str) or not n["id"]:
        return None
    name = n.get("name") if isinstance(n.get("name"), str) else ""
    out = {"id": n["id"][:CTX_ID], "name": name[:CTX_NAME]}
    if not page:
        out["type"] = n["type"][:CTX_ID] if isinstance(n.get("type"), str) else ""
    return out


def clean_context(raw):
    """The plugin's context, kept to known fields and caps; None if it is not one."""
    if not isinstance(raw, dict) or not isinstance(raw.get("sel"), list):
        return None
    page = _ctx_node(raw.get("page"), page=True)
    if page is None:
        return None
    nodes = [n for n in (_ctx_node(x) for x in raw["sel"]) if n]
    more = raw.get("more") if isinstance(raw.get("more"), int) and not isinstance(raw.get("more"), bool) else 0
    ins = raw.get("in") if isinstance(raw.get("in"), list) else []
    return {"page": page, "sel": nodes[:CTX_SEL], "more": max(0, more) + max(0, len(nodes) - CTX_SEL),
            "in": [n for n in (_ctx_node(x) for x in ins) if n][:CTX_IN]}


def context_line(ctx):
    """One line for the agent: [Designer's view: page "P" (1:2). Selected: ...]."""
    page = ctx["page"]
    out = f'[Designer\'s view: page "{page["name"]}" ({page["id"]}). '
    if not ctx["sel"]:
        return out + "Nothing selected]"
    out += "Selected: " + "; ".join(f'"{n["name"]}" {n["type"]} {n["id"]}' for n in ctx["sel"])
    if ctx["more"]:
        out += f' +{ctx["more"]} more'
    if ctx["in"]:
        out += ", in " + "; ".join(f'"{n["name"]}" {n["type"]} {n["id"]}' for n in ctx["in"])
    return out + "]"

# The chat language, from the plugin settings: Claude's replies and the bridge's own notes.
# A message without lang keeps the file's last one (uk at first).
LANGS = ("uk", "en", "vi")
TEXTS = {
    "uk": {
        "reply": "Reply in Ukrainian.",
        "lang_switched": "(Мову чату змінено на українську. Reply in Ukrainian from this message on, "
                         "even if the talk so far was in another language. Відповідай українською.)",
        "disk": "Не можу зберегти історію чату на диск. Перевір місце на диску і права на папку.",
        "died": "Claude Code зупинився (код {code}). {tail}",
        "compacting": "Стискаю розмову",
        "compacted": "Розмову стиснуто. Далі Claude працює з її коротким підсумком.",
        "cleared": "Почав нову розмову. {agent} не бачить попередні повідомлення.",
        "no_claude": "Не знайшов Claude Code ({cmd}). Встанови claude і увійди в нього в терміналі.",
        "no_start": "Не вдалося запустити Claude Code: {e}",
        "broken": "Щось пішло не так у чаті. {e}",
        "lost": "Стару розмову не знайдено. Почав нову.",
        "bridge_down": "Міст зупинився, поки Claude працював. Відповідь перервано. "
                       "Надішли повідомлення ще раз.",
        "photo_dropped": "Фото не додано. Файл завеликий або пошкоджений.",
        "photos_dropped": "Фото не додано: {n}. Файли завеликі або пошкоджені.",
        "terminal": "Команда /{cmd} працює лише в терміналі. Тут її не запустити.",
        "locked": "Команда /{cmd} тут вимкнена. Модель і зусилля вибери в налаштуваннях.",
        "switched": "Тепер відповідає {provider}. Модель {model}.",
        "no_provider": "Не знайшов Claude Code чи Codex на комп'ютері з мостом. "
                       "Встанови один із них і увійди в нього в терміналі.",
        "codex_refused": "Команда /{cmd} працює лише з Claude Code. У Codex її немає.",
        "codex_died": "Codex зупинився (код {code}). {tail}",
        "codex_error": "Codex повернув помилку.",
        "codex_no_start": "Не вдалося запустити Codex: {e}",
        "unknown": "Команди /{cmd} немає. Набери / і вибери команду зі списку.",
        "question": "Питання {n}. {q}",
        "answer_to": "[Відповідь на твоє питання: {q}]\n",
        "quoted": "[Цитата з чату]\n{q}\n\n",
        "plan_go": "Затверджую план. Виконуй за планом.",
        "plan_redo": "Напиши інший план.",
        "layers_one": "{n} шар", "layers_few": "{n} шари", "layers_many": "{n} шарів",
        "mode_ask": "Питання", "mode_plan": "План",
        "read_only_wrote": "Цей чат у режимі «{mode}» і мав лише читати, але змінив шарів: {n}. Я його зупинив.",
    },
    "en": {
        "reply": "Reply in English.",
        "lang_switched": "(The chat language is now English. Reply in English from this message on, "
                         "even if the talk so far was in another language.)",
        "disk": "Cannot save the chat history to disk. Check the free space and the folder rights.",
        "died": "Claude Code stopped (code {code}). {tail}",
        "compacting": "Compacting the conversation",
        "compacted": "The conversation is compacted. Claude now works from its short summary.",
        "cleared": "Started a new conversation. {agent} does not see the earlier messages.",
        "no_claude": "Claude Code ({cmd}) is not found. Install claude and log in to it in a terminal.",
        "no_start": "Could not start Claude Code: {e}",
        "broken": "Something went wrong in the chat. {e}",
        "lost": "The old conversation is not found. Started a new one.",
        "bridge_down": "The bridge stopped while Claude was working. The reply is cut off. "
                       "Send the message again.",
        "photo_dropped": "The photo is not added. The file is too big or broken.",
        "photos_dropped": "Photos not added: {n}. The files are too big or broken.",
        "terminal": "The /{cmd} command only works in the terminal. You cannot run it here.",
        "locked": "The /{cmd} command is off here. Pick the model and the effort in the settings.",
        "switched": "Now {provider} answers. The model is {model}.",
        "no_provider": "Claude Code or Codex is not found on the bridge computer. "
                       "Install one of them and log in to it in a terminal.",
        "codex_refused": "The /{cmd} command only works with Claude Code. Codex does not have it.",
        "codex_died": "Codex stopped (code {code}). {tail}",
        "codex_error": "Codex returned an error.",
        "codex_no_start": "Could not start Codex: {e}",
        "unknown": "There is no /{cmd} command. Type / and pick a command from the list.",
        "question": "Question {n}. {q}",
        "answer_to": "[Answer to your question: {q}]\n",
        "quoted": "[Quote from the chat]\n{q}\n\n",
        "plan_go": "Plan approved. Follow the plan.",
        "plan_redo": "Write a different plan.",
        "layers_one": "{n} layer", "layers_few": "{n} layers", "layers_many": "{n} layers",
        "mode_ask": "Ask", "mode_plan": "Plan",
        "read_only_wrote": "This chat is in {mode} mode and may only read, but it changed {layers}. I stopped it.",
    },
    "vi": {
        "reply": "Reply in Vietnamese.",
        "lang_switched": "(Ngôn ngữ chat đã đổi sang tiếng Việt. Reply in Vietnamese from this message on, "
                         "even if the talk so far was in another language. Hãy trả lời bằng tiếng Việt.)",
        "disk": "Không lưu được lịch sử chat vào đĩa. Kiểm tra dung lượng trống và quyền của thư mục.",
        "died": "Claude Code đã dừng (mã {code}). {tail}",
        "compacting": "Đang nén cuộc trò chuyện",
        "compacted": "Đã nén cuộc trò chuyện. Claude giờ làm việc dựa trên bản tóm tắt ngắn của nó.",
        "cleared": "Đã bắt đầu cuộc trò chuyện mới. {agent} không thấy các tin nhắn trước đó.",
        "no_claude": "Không tìm thấy Claude Code ({cmd}). Hãy cài claude và đăng nhập trong terminal.",
        "no_start": "Không khởi động được Claude Code: {e}",
        "broken": "Chat đã gặp sự cố. {e}",
        "lost": "Không tìm thấy cuộc trò chuyện cũ. Đã bắt đầu cuộc mới.",
        "bridge_down": "Bridge đã dừng khi Claude đang làm việc. Câu trả lời bị ngắt. "
                       "Hãy gửi lại tin nhắn.",
        "photo_dropped": "Chưa thêm ảnh. Tệp quá lớn hoặc bị hỏng.",
        "photos_dropped": "Chưa thêm {n} ảnh. Các tệp quá lớn hoặc bị hỏng.",
        "terminal": "Lệnh /{cmd} chỉ chạy trong terminal. Ở đây không chạy được.",
        "locked": "Lệnh /{cmd} bị tắt ở đây. Hãy chọn mô hình và mức nỗ lực trong cài đặt.",
        "switched": "Giờ {provider} trả lời. Mô hình là {model}.",
        "no_provider": "Không tìm thấy Claude Code hay Codex trên máy chạy bridge. "
                       "Hãy cài một trong hai và đăng nhập trong terminal.",
        "codex_refused": "Lệnh /{cmd} chỉ hoạt động với Claude Code. Codex không có lệnh này.",
        "codex_died": "Codex đã dừng (mã {code}). {tail}",
        "codex_error": "Codex trả về lỗi.",
        "codex_no_start": "Không khởi động được Codex: {e}",
        "unknown": "Không có lệnh /{cmd}. Gõ / và chọn một lệnh trong danh sách.",
        "question": "Câu hỏi {n}. {q}",
        "answer_to": "[Trả lời câu hỏi của bạn: {q}]\n",
        "quoted": "[Trích từ chat]\n{q}\n\n",
        "plan_go": "Duyệt kế hoạch. Làm theo kế hoạch.",
        "plan_redo": "Viết lại kế hoạch khác.",
        "layers_one": "{n} layer", "layers_few": "{n} layer", "layers_many": "{n} layer",
        "mode_ask": "Hỏi", "mode_plan": "Kế hoạch",
        "read_only_wrote": "Cuộc trò chuyện này ở chế độ {mode} và chỉ được đọc, nhưng đã đổi {n} layer. Mình đã dừng nó.",
    },
}


PLAN_DONE = {"uk": ("{n} крок · затверджено", "{n} кроки · затверджено", "{n} кроків · затверджено"),
             "en": ("{n} step · approved", "{n} steps · approved", "{n} steps · approved"),
             "vi": ("{n} bước · đã duyệt",) * 3}


def plan_done(lang, n):
    """The turn record's plan step text, with the right plural form (one, few, many)."""
    forms = PLAN_DONE.get(lang) or PLAN_DONE["uk"]
    if lang == "uk":
        one = n % 10 == 1 and n % 100 != 11
        few = 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14
        return forms[0 if one else 1 if few else 2].format(n=n)
    return forms[0 if n == 1 else 2].format(n=n)


def tr(lang, key, **kw):
    """A bridge text in the chat language (uk when unknown)."""
    return TEXTS.get(lang, TEXTS["uk"])[key].format(**kw)


def _layers(lang, n):
    if lang in ("en", "vi"):       # en: one / other; vi has one form
        return tr(lang, "layers_one" if n == 1 else "layers_many", n=n)
    one = n % 10 == 1 and n % 100 != 11
    few = 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14
    return tr(lang, "layers_one" if one else "layers_few" if few else "layers_many", n=n)


def read_only_text(lang, n, mode_name):
    """The system note for a read-only chat that changed `n` layers."""
    return tr(lang, "read_only_wrote", n=n, mode=mode_name, layers=_layers(lang, n))


def edit_summary(lang, items, n):
    """The `edit` step's text: the name prefixes (the part before the last "/") the changes share, when
    they are at most two and every change has one, else "N layers". A capped list proves nothing: N layers."""
    prefixes = []
    for it in items:
        name = (it.get("from") if it.get("kind") == "delete" else it.get("to")) or ""
        if "/" not in name:
            return _layers(lang, n)
        pre = name.rsplit("/", 1)[0]
        if pre not in prefixes:
            prefixes.append(pre)
    if not items or len(items) < n or len(prefixes) > 2:
        return _layers(lang, n)
    return " · ".join(p + "/*" for p in prefixes)


def _clean_item(it):
    """One change from the plugin, as stored: known fields only, short strings."""
    if not isinstance(it, dict) or it.get("kind") not in CHANGE_KINDS or not isinstance(it.get("id"), str):
        return None
    out = {"id": it["id"][:40], "kind": it["kind"]}
    for k in ("from", "to"):
        v = it.get(k)
        out[k] = v[:120] if isinstance(v, str) else None
    if it["kind"] == "edit" and isinstance(it.get("props"), list):
        out["props"] = [str(x)[:40] for x in it["props"][:20]]
    return out


def reset():
    """Forget all in-memory state. DATA_DIR stays (a restart keeps the history)."""
    global _FOUND
    SESSIONS.clear()
    SLOTS.clear()
    _SENT.clear()
    for st in _NOTIFY.values():
        st["timer"].cancel()
    _NOTIFY.clear()
    _HISTORY.clear()
    _INDEXES.clear()
    _FOUND = None
    _MODELS.clear()
    project.reset()


def valid_doc(doc):
    return isinstance(doc, str) and bool(DOC_RE.match(doc))


# ─── pure helpers ─────────────────────────────────────────────────────────

REMEMBER_RE = re.compile(r"```remember[ \t]*\r?\n(.*?)```[ \t]*", re.S)
MAX_REMEMBER = 3


def take_remember(text):
    """Take ```remember blocks out of a reply: (text, [fact]). Facts the agent suggests keeping."""
    items = []

    def take(m):
        items.extend(" ".join(x.split()) for x in m.group(1).splitlines() if x.strip())
        return ""

    clean = REMEMBER_RE.sub(take, text or "")
    if not items:
        return text, []
    return clean.strip(), [x[:300] for x in items[:MAX_REMEMBER]]


MAX_OPTS, OPT_MAX = 4, 80
OPT_PIPE_RE = re.compile(r"\s*\|\s*")


def parse_question(line):
    """One line of a ```questions block. `Question? | A | B | C` (two to four options, each
    `text` or `text — reason`) becomes {"q", "opts": [{"t", "why"}]}; anything else stays the
    plain string it was, so old histories and plain questions are unchanged."""
    parts = [p.strip() for p in OPT_PIPE_RE.split(line.strip())]
    q, raw = parts[0], [p for p in parts[1:] if p]
    if not q or len(raw) < 2:
        return line.strip()
    opts = []
    for o in raw[:MAX_OPTS]:
        text, _, why = o.partition(" — ")
        text = text.strip()[:OPT_MAX]
        if text:
            opts.append({"t": text, "why": why.strip()[:OPT_MAX * 2]})
    return {"q": q, "opts": opts} if len(opts) >= 2 else line.strip()


def question_text(q):
    """The words of a stored question, whichever shape it has."""
    return q.get("q", "") if isinstance(q, dict) else q if isinstance(q, str) else ""


def question_opts(q):
    """The explicit options of a stored question: [{"t", "why"}], or [] for a plain one."""
    if not isinstance(q, dict) or not isinstance(q.get("opts"), list):
        return []
    return [o for o in q["opts"] if isinstance(o, dict) and isinstance(o.get("t"), str) and o["t"]]


def parse_reply(text):
    """Take ```actions / ```questions blocks out of a reply.

    Returns (clean_text, actions, questions, plan). One item per line, at most 4 actions and 12 plan
    steps (a step loses its number or bullet). A question line may name its options (parse_question).
    """
    actions, questions, plan = [], [], []

    def take(m):
        items = [x.strip() for x in m.group(2).splitlines() if x.strip()]
        if m.group(1) == "actions":
            actions.extend(items)
        elif m.group(1) == "plan":
            plan.extend(PLAN_NUM_RE.sub("", x) for x in items)
        else:
            questions.extend(parse_question(x) for x in items)
        return ""

    clean = BLOCK_RE.sub(take, text or "")
    if not actions and not questions and not plan:
        return text, [], [], []
    return clean.strip(), actions[:4], questions[:10], [x for x in plan if x][:PLAN_STEPS]


# What Claude Code reports, in words the designer understands (uk, en, vi). Matched first by the
# error kind (the assistant event's `error`, or the result subtype), then by the text.
ERRORS = [
    ("authentication_failed", r"log ?in|api key|oauth|authenticat",
     "Claude Code не увійшов в акаунт. Відкрий термінал на комп'ютері з мостом. "
     "Запусти claude і виконай /login.",
     "Claude Code is not logged in. Open a terminal on the bridge computer. "
     "Run claude and type /login.",
     "Claude Code chưa đăng nhập. Mở terminal trên máy chạy bridge. "
     "Chạy claude rồi gõ /login."),
    ("rate_limit", r"limit", "Ліміт підписки Claude вичерпано. Спробуй пізніше.",
     "The Claude subscription limit is used up. Try again later.",
     "Đã dùng hết giới hạn gói Claude. Hãy thử lại sau."),
    ("billing_error", r"credit|billing", "Проблема з оплатою Claude. Перевір підписку в акаунті.",
     "There is a Claude billing problem. Check the subscription in your account.",
     "Có vấn đề thanh toán với Claude. Kiểm tra gói đăng ký trong tài khoản."),
    ("server_error", r"overloaded|api error: 5\d\d",
     "Сервер Claude зараз не відповідає. Спробуй ще раз за хвилину.",
     "The Claude server does not answer now. Try again in a minute.",
     "Máy chủ Claude hiện không phản hồi. Hãy thử lại sau một phút."),
    ("invalid_request", r"prompt is too long", "Claude не прийняв запит.",
     "Claude did not accept the request.",
     "Claude không chấp nhận yêu cầu."),
    ("error_max_turns", None, "Claude зробив забагато кроків і зупинився. Напиши, щоб він продовжив.",
     "Claude took too many steps and stopped. Ask it to go on.",
     "Claude đã làm quá nhiều bước và dừng lại. Hãy bảo nó tiếp tục."),
]
GENERIC_ERROR = "Claude Code повернув помилку."
GENERIC_ERROR_EN = "Claude Code returned an error."
GENERIC_ERROR_VI = "Claude Code trả về lỗi."
LOST_SESSION = "No conversation found"
TURN_STEPS = 40         # steps a turn record keeps
CHANGE_ITEMS = 50       # changes a turn record lists; its count `n` goes on past this
CHANGE_KINDS = ("rename", "create", "delete", "edit")


def error_text(kind, raw, lang="uk"):
    """A line for a Claude Code error in the chat language, with the original text as the detail line."""
    raw = (raw or "").strip()
    i = {"en": 3, "vi": 4}.get(lang, 2)
    generic = {"en": GENERIC_ERROR_EN, "vi": GENERIC_ERROR_VI}.get(lang, GENERIC_ERROR)
    line = next((e[i] for e in ERRORS if kind and e[0] == kind), None)
    if line is None:
        line = next((e[i] for e in ERRORS if e[1] and raw and re.search(e[1], raw, re.I)), generic)
    return f"{line}\n{raw}" if raw else line


def error_kind(kind, raw):
    """The ERRORS code a Claude Code error matches (by kind, then by text); "broken" when none does."""
    raw = (raw or "").strip()
    if kind and any(e[0] == kind for e in ERRORS):
        return kind
    return next((e[0] for e in ERRORS if e[1] and raw and re.search(e[1], raw, re.I)), "broken")


RESETS = re.compile(r"resets?\s+(?:at\s+)?(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)", re.I)


def reset_until(raw):
    """"HH:MM" (24 h) of a limit error's "resets 2pm", None when the text has no such time."""
    m = RESETS.search(raw or "")
    if not m:
        return None
    t = m.group(1).lower().replace(" ", "")
    pm = t.endswith("pm")
    am = t.endswith("am")
    t = t[:-2] if pm or am else t
    h, _, mi = t.partition(":")
    h, mi = int(h), int(mi or 0)
    if (pm or am) and not 1 <= h <= 12 or h > 23 or mi > 59:
        return None
    if pm and h < 12:
        h += 12
    elif am and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}"


def _basename(p):
    return re.split(r"[\\/]", str(p).rstrip("\\/"))[-1] if p else ""


def activity_line(block):
    """One short line for a tool call, for the activity strip."""
    name = str(block.get("name") or "tool")
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    if name == "Bash":
        line = inp.get("description") or f"Bash: {inp.get('command', '')}"
    elif inp.get("file_path") or inp.get("notebook_path"):
        line = f"{name} {_basename(inp.get('file_path') or inp.get('notebook_path'))}"
    else:
        line = name
    line = " ".join(line.split())
    return line if len(line) <= 120 else line[:119] + "…"


# ─── storage ──────────────────────────────────────────────────────────────

def _sessions_file(provider="claude"):
    """claude keeps the old sessions.json; codex keeps its thread ids in sessions-codex.json."""
    return DATA_DIR / ("sessions.json" if provider == "claude" else f"sessions-{provider}.json")


def _sessions(provider="claude"):
    data = _read_json(_sessions_file(provider), {})
    return data if isinstance(data, dict) else {}


def _session_key(doc, chat=None):
    return f"{doc}:{chat}" if chat else doc


def _save_session_id(doc, sid, provider="claude", chat=None):
    data = _sessions(provider)
    key = _session_key(doc, chat)
    if data.get(key) != sid:
        if sid is None:
            data.pop(key, None)
        else:
            data[key] = sid
        try:
            _write_json(_sessions_file(provider), data)
        except OSError as e:     # the chat goes on; only a restart forgets the session
            print(f"[chat] cannot save {_sessions_file(provider).name}: {e!r}", file=sys.stderr, flush=True)


def _uploads():
    return DATA_DIR / "uploads"


def _commands_file():
    return DATA_DIR / "commands.json"


def _command(c):
    return {"name": c["name"], "description": str(c.get("description") or ""),
            "hint": str(c.get("hint") or c.get("argumentHint") or ""),
            "aliases": [a for a in (c.get("aliases") or []) if isinstance(a, str) and NAME_RE.match(a)]}


def known_commands():
    """Claude's own list from its last start, or None if it never ran here."""
    data = _read_json(_commands_file(), None)
    if not isinstance(data, dict) or not isinstance(data.get("commands"), list):
        return None
    return [c for c in data["commands"] if isinstance(c, dict) and isinstance(c.get("name"), str)]


def commands():
    """Slash commands for the popup: [{name, description, hint, aliases}]."""
    listed = known_commands() or [_command(c) for c in FALLBACK_COMMANDS]
    return [c for c in listed if c["name"] not in LOCKED_COMMANDS]


def _merge_commands(listed):
    """Store Claude's list. listed: names (init) or {name, description, ...} (commands_changed).

    Returns True when the stored list changed."""
    old = known_commands() or []
    by_name = {c["name"]: c for c in old}
    new = []
    for item in listed or []:
        c = item if isinstance(item, dict) else {"name": item}
        name = c.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            continue
        if isinstance(item, dict):
            new.append(_command(c))
        else:
            new.append(by_name.get(name) or _command(c))
    if not new or new == old:
        return False
    _write_json(_commands_file(), {"commands": new})
    return True


def slash_command(text):
    """'/name args' -> 'name' (lower case), anything else -> None."""
    m = SLASH_RE.match(text or "")
    return m.group(1).lower() if m else None


def _is_known(name, cmds):
    return any(name == c["name"].lower() or name in [a.lower() for a in c.get("aliases") or []]
               for c in cmds)


# ─── providers: Claude Code or Codex ──────────────────────────────────────

PROVIDER_NAMES = {"claude": "Claude Code", "codex": "Codex"}
PROVIDER_IDS = ("claude", "codex")
CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
CLAUDE_MODELS = [
    {"id": "opus", "name": "Opus", "efforts": CLAUDE_EFFORTS, "default_effort": "medium"},
    {"id": "sonnet", "name": "Sonnet", "efforts": CLAUDE_EFFORTS, "default_effort": "medium"},
    {"id": "haiku", "name": "Haiku", "efforts": ["low", "medium", "high"], "default_effort": "medium"},
]
DEFAULT_EFFORT = "medium"
LOST_THREAD = "no rollout found"     # codex exec resume with a thread it does not have


def _which(cmd, env):
    # env None: the bridge's own PATH (a one-argument call, which tests may stub).
    return shutil.which(cmd) if env is None else shutil.which(cmd, path=env.get("PATH") or "")


def _given(cmd, env):
    """A command set by FIGMOSHA_CLAUDE / FIGMOSHA_CODEX (or a test): used as is, or None."""
    if cmd and (_which(cmd[0], env) or Path(cmd[0]).is_file()):
        return list(cmd)
    return None


def _version_key(name):
    try:
        return tuple(int(x) for x in name.split("."))
    except ValueError:
        return None


# Homebrew on Apple Silicon and on Intel. A Mac bridge started from launchd or a Figma-launched
# shell has only /usr/bin:/bin:/usr/sbin:/sbin on PATH, so these are looked at by hand.
BREW_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")


def _file(p):
    return str(p) if p.is_file() else None


def _home_claude(cmd, home=None):
    """The native installer puts claude in ~/.local/bin, which a service's PATH may lack."""
    names = ("claude.exe", "claude") if cmd == "claude" else (cmd,)
    for name in names:
        found = _file((home or Path.home()) / ".local" / "bin" / name)
        if found:
            return found
    return None


def _newest(paths, version):
    """The newest of paths that are files, by the numeric version version(path) gives."""
    best = None
    for p in paths:
        key = _version_key(version(p))
        if key is not None and p.is_file() and (best is None or key > best[0]):
            best = (key, p)
    return str(best[1]) if best else None


def _extra_dirs(home=None):
    """Folders a minimal PATH misses: Homebrew, then the npm folders in the home."""
    home = home or Path.home()
    dirs = [Path(d) for d in BREW_DIRS] + [home / ".npm-global" / "bin", home / ".volta" / "bin"]
    return dirs, home / ".nvm" / "versions" / "node"


def _extra_agent(cmd, home=None):
    """cmd in Homebrew, ~/.npm-global/bin, ~/.volta/bin, then the newest nvm node, or None."""
    dirs, nvm = _extra_dirs(home)
    for d in dirs:
        found = _file(d / cmd)
        if found:
            return found
    return _newest(nvm.glob("v*/bin/" + cmd), lambda p: p.parent.parent.name[1:])


def _app_claude(env, home=None):
    """The copy of claude inside the Claude desktop app, newest version first.
    Windows: under LOCALAPPDATA. macOS: under ~/Library/Application Support/Claude."""
    local = env.get("LOCALAPPDATA")
    if local:
        found = _newest(Path(local).glob("Claude-Data/claude_*/claude-code/*/*/claude.exe"),
                        lambda p: p.parent.parent.name)
        if found:
            return found
    mac = (home or Path.home()) / "Library" / "Application Support" / "Claude" / "claude-code"
    copies = [(p, p.parents[3].name) for p in mac.glob("*/claude.app/Contents/MacOS/claude")]
    copies += [(p, p.parent.name) for p in mac.glob("*/claude")]
    ver = dict((str(p), v) for p, v in copies)
    return _newest([p for p, _ in copies], lambda p: ver[str(p)])


def _path_with(env, exe):
    """A copy of env with the agent's folder at the end of PATH, so a script it runs
    (an npm codex: #!/usr/bin/env node) finds what sits next to it. Windows: unchanged."""
    out = dict(env)
    if os.name == "nt":
        return out
    folder = str(Path(exe).parent)
    parts = [x for x in (out.get("PATH") or "").split(os.pathsep) if x]
    if folder not in parts:
        out["PATH"] = os.pathsep.join(parts + [folder])
    return out


def find_claude(env=None, home=None):
    """The argv that runs Claude Code here, or None when it is not found."""
    cmd = list(CLAUDE_CMD)
    if not cmd or cmd[0] != "claude":
        return _given(cmd, env)
    e = os.environ if env is None else env
    exe = (_which("claude", env) or _home_claude("claude", home) or _extra_agent("claude", home)
           or _app_claude(e, home))
    return [exe] + cmd[1:] if exe else None


def find_codex(env=None, home=None):
    """The argv that runs Codex here, or None. npm on Windows: the native exe, node, then the .cmd."""
    cmd = list(CODEX_CMD)
    if not cmd or cmd[0] != "codex":
        return _given(cmd, env)
    e = os.environ if env is None else env
    exe = _which("codex", env)
    if exe and Path(exe).suffix.lower() in (".cmd", ".bat", ".ps1"):
        # The npm shim on Windows PATH. A batch file gets its arguments through cmd.exe,
        # which breaks the quotes in developer_instructions, and a stop cannot reach the
        # native child. So run what the shim runs, from the npm folder it sits in.
        return _npm_codex(Path(exe).parent, e, env) or [exe] + cmd[1:]
    exe = exe or _home_claude("codex", home) or _extra_agent("codex", home)
    if exe:
        return [exe] + cmd[1:]
    if e.get("APPDATA"):
        return _npm_codex(Path(e["APPDATA"]) / "npm", e, env, shim=True)
    return None


def _npm_codex(npm, e, env, shim=False):
    """Codex in an npm global folder: the native exe, else node codex.js, else (shim) cmd /c codex.cmd."""
    extra = list(CODEX_CMD)[1:]
    pkg = npm / "node_modules" / "@openai" / "codex"
    native = sorted(p for p in pkg.glob("node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe")
                    if p.is_file())
    if native:
        return [str(native[0])] + extra
    js, node = pkg / "bin" / "codex.js", _which("node", env)
    if js.is_file() and node:
        return [node, str(js)] + extra
    if shim and (npm / "codex.cmd").is_file():
        return [e.get("COMSPEC") or "cmd.exe", "/c", str(npm / "codex.cmd")] + extra
    return None


def detect_providers(env=None, home=None):
    """The agents found on this computer: [{id, name, path}], Claude Code first."""
    out = []
    for pid, find in (("claude", find_claude), ("codex", find_codex)):
        argv = find(env=env, home=home)
        if argv:
            out.append({"id": pid, "name": PROVIDER_NAMES[pid], "path": argv[0]})
    return out


def _codex_home():
    return Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))


def _codex_config_model():
    """`model = "..."` at the top of the Codex config.toml, or None."""
    try:
        text = (_codex_home() / "config.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):        # a table: the top-level keys are over
            return None
        m = re.match(r"""^model\s*=\s*["']([^"']+)["']""", line)
        if m:
            return m.group(1)
    return None


def _codex_items(data):
    models = data.get("models") if isinstance(data, dict) else None
    out = []
    for m in models if isinstance(models, list) else []:
        if not isinstance(m, dict) or m.get("visibility") != "list" or not isinstance(m.get("slug"), str):
            continue
        levels = m.get("supported_reasoning_levels") or []
        efforts = [x.get("effort") for x in levels if isinstance(x, dict) and isinstance(x.get("effort"), str)]
        if not efforts:
            continue
        prio = m.get("priority") if isinstance(m.get("priority"), (int, float)) else 1e9
        default = m.get("default_reasoning_level")
        out.append((prio, {"id": m["slug"], "name": str(m.get("display_name") or m["slug"]),
                           "efforts": efforts,
                           "default_effort": default if default in efforts else efforts[0]}))
    out.sort(key=lambda x: x[0])
    return [m for _, m in out]


def _codex_models(argv):
    """`codex debug models`, else ~/.codex/models_cache.json, else the config model alone."""
    import subprocess
    items = []
    try:
        r = subprocess.run(argv + ["debug", "models"], capture_output=True, timeout=20,
                           cwd=str(WORKDIR), env=_agent_env())
        items = _codex_items(json.loads(r.stdout.decode("utf-8", "replace")))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if not items:
        items = _codex_items(_read_json(_codex_home() / "models_cache.json", None))
    if not items:
        model = _codex_config_model()
        if model:
            items = [{"id": model, "name": model, "efforts": ["low", "medium", "high"],
                      "default_effort": DEFAULT_EFFORT}]
    return items


def providers():
    """The bridge's copy of detect_providers(): found at first use, again on recheck()."""
    global _FOUND
    if _FOUND is None:
        found = detect_providers()
        models = {}
        for p in found:
            models[p["id"]] = ([dict(m) for m in CLAUDE_MODELS] if p["id"] == "claude"
                               else _codex_models(find_codex() or list(CODEX_CMD)))
        _FOUND = found
        _MODELS.clear()
        _MODELS.update(models)
    return _FOUND


def recheck():
    """Look for the agents again (the plugin's Check again button)."""
    global _FOUND, CLAUDE_HELP
    _FOUND = None
    CLAUDE_HELP = None          # a new Claude Code may have other flags
    providers()
    return settings_state()


def models_of(provider):
    providers()
    return _MODELS.get(provider) or []


def _model(provider, model):
    return next((m for m in models_of(provider) if m["id"] == model), None)


def model_name(provider, model):
    m = _model(provider, model)
    return m["name"] if m else str(model)


def _default_model(provider):
    if provider == "claude":
        return "opus"
    listed = [m["id"] for m in models_of(provider)]
    want = _codex_config_model()
    return want if want in listed else (listed[0] if listed else None)


def _effort_for(provider, model, want=DEFAULT_EFFORT):
    m = _model(provider, model)
    efforts = m["efforts"] if m else []
    if want in efforts:
        return want
    if DEFAULT_EFFORT in efforts:
        return DEFAULT_EFFORT
    return (m or {}).get("default_effort") or (efforts[0] if efforts else DEFAULT_EFFORT)


def _settings_file():
    return DATA_DIR / "settings.json"


def _first_pick(ids):
    """No settings yet: the agent that installed Figmosha, when both are found."""
    if len(ids) == 1:
        return ids[0]
    if os.environ.get("CODEX_THREAD_ID") and "codex" in ids:
        return "codex"
    return "claude" if "claude" in ids else ids[0]


def _save_settings(cfg, raw):
    data = dict(raw) if isinstance(raw, dict) else {}
    data.update(cfg)
    if data == raw:
        return
    try:
        _write_json(_settings_file(), data)
    except OSError as e:
        print(f"[chat] cannot save settings.json: {e!r}", file=sys.stderr, flush=True)


def settings():
    """{provider, model, effort} for the next turn of every file.

    A missing file gets the default (and is written once an agent is found). A saved
    provider that is gone falls back to the first found one, with its default model."""
    ids = [p["id"] for p in providers()]
    raw = _read_json(_settings_file(), None)
    raw = raw if isinstance(raw, dict) else None
    if not ids:
        return {"provider": "claude", "model": "opus", "effort": DEFAULT_EFFORT}
    if raw is not None and raw.get("provider") in ids:
        prov = raw["provider"]
        model = raw.get("model") if _model(prov, raw.get("model")) else _default_model(prov)
        effort = _effort_for(prov, model, raw.get("effort"))
    else:
        prov = _first_pick(ids) if raw is None or "provider" not in raw else ids[0]
        model = _default_model(prov)
        effort = _effort_for(prov, model)
    cfg = {"provider": prov, "model": model, "effort": effort}
    if raw is None or raw.get("provider") in ids or "provider" not in raw:
        _save_settings(cfg, raw)      # a saved agent that is gone for now keeps its file entry
    return cfg


def settings_state():
    """What the settings page needs: {ok, providers, settings, models} (found providers only)."""
    found = providers()
    cfg = settings()
    return {"ok": True, "settings": cfg,
            "providers": [dict(p, model=_default_model(p["id"]), models=models_of(p["id"])) for p in found],
            "models": {p["id"]: models_of(p["id"]) for p in found}}


def set_settings(body):
    """Change the provider, model or effort. Returns (status, json); nothing changes on 400."""
    if not isinstance(body, dict):
        body = {}
    for k in ("provider", "model", "effort"):
        if body.get(k) is not None and not isinstance(body[k], str):
            return 400, {"ok": False, "error": f"'{k}' must be a string"}
    ids = [p["id"] for p in providers()]
    cur = settings()
    prov = body.get("provider") or cur["provider"]
    if prov not in ids:
        return 400, {"ok": False, "error": f"provider {prov!r} is not found on this computer"}
    changed = prov != cur["provider"]
    if body.get("model") is not None:
        if not _model(prov, body["model"]):
            return 400, {"ok": False, "error": f"{PROVIDER_NAMES[prov]} has no model {body['model']!r}"}
        model = body["model"]
    else:
        model = _default_model(prov) if changed else cur["model"]
    if body.get("effort") is not None:
        if body["effort"] not in _model(prov, model)["efforts"]:
            return 400, {"ok": False, "error": f"model {model!r} has no effort {body['effort']!r}"}
        effort = body["effort"]
    else:
        effort = _effort_for(prov, model, DEFAULT_EFFORT if changed else cur["effort"])
    raw = _read_json(_settings_file(), None)
    _save_settings({"provider": prov, "model": model, "effort": effort},
                   raw if isinstance(raw, dict) else None)
    return 200, settings_state()


def commands_for(provider):
    return [dict(c) for c in CODEX_COMMANDS] if provider == "codex" else commands()


# `claude --help`, read once per found Claude: the flags it has. An older Claude Code lacks some
# (--append-system-prompt-file, --system-prompt-snapshot), and an unknown flag stops it.
CLAUDE_HELP = None


def claude_supports(flag):
    global CLAUDE_HELP
    if CLAUDE_HELP is None:
        argv = find_claude() or list(CLAUDE_CMD)
        try:
            r = subprocess.run(argv + ["--help"], capture_output=True, text=True, timeout=15,
                               encoding="utf-8", errors="replace", env=_agent_env(), stdin=subprocess.DEVNULL)
            CLAUDE_HELP = r.stdout + r.stderr
        except (OSError, subprocess.SubprocessError):
            CLAUDE_HELP = ""
    return flag in CLAUDE_HELP


def _agent_env(name="", doc=None, chat=None):
    """The bridge env for an agent: no markers of an agent the bridge itself runs in."""
    env = dict(os.environ)
    for k in ("CLAUDECODE", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_CI"):
        env.pop(k, None)
    if doc is not None:
        env.update({"FIGMOSHA_TARGET": doc, "FIGMOSHA_AGENT": f"chat:{chat}" if chat else "chat",
                    "FIGMOSHA_FILE": name, "PYTHONIOENCODING": "utf-8"})
    return env


# ─── session ──────────────────────────────────────────────────────────────

class Session:
    def __init__(self, doc, chat):
        self.doc = doc
        self.chat = chat
        self.agent = f"chat:{chat}"
        self.proc = None
        self.busy = False
        self.stopping = False
        self.keep_queue = False     # the stop in progress leaves the queued messages to run next
        self.activity = []
        self.inbox = asyncio.Queue()
        self.worker = None
        self.reader = None
        self.turn = None            # future: the running turn has ended
        self.sent = False           # the turn's message reached Claude
        self.stderr = []
        self.api_error = None       # kind of the API error Claude Code reported in this turn
        self.lost = False           # --resume found no such session
        self.err_kind = None        # the kind of the error text the turn ended with
        self.err_until = None       # "HH:MM" a rate limit resets at
        self.err_code = self.err_log = None   # a crash: the exit code and the stderr tail
        self.rec = None             # the running turn's record: steps so far (see _rec_start)
        self.disk_warned = False
        self.session_id = _sessions().get(_session_key(doc, chat))            # Claude Code's session
        self.thread_id = _sessions("codex").get(_session_key(doc, chat))      # Codex's thread
        self.cproc = None           # the running codex process (one per turn)
        self.running = None         # the provider of the running turn
        self.want = None            # (model, effort) for Claude, from the settings and the chat's level
        self.turn_mode = "edit"     # the chat's mode, fixed when the turn starts (a change waits for the next turn)
        self.proc_key = None        # (lang, model, effort) the claude process was started with
        self.codex_error = None     # the last error event codex printed in this turn
        self.picked = False         # the worker took a message and has not finished it
        self.slot_wait = False      # the turn waits for a run slot (MAX_RUNNING turns run at once)
        self.slot_fut = None        # that wait, so Stop can end it
        self.slot_stopped = False   # Stop ended that wait (a cancel of the worker itself is not that)
        self.stage = "starting"     # starting | thinking | tool | writing: what the agent is doing
        self.stage_text = ""        # the tool's activity line
        self.phase_at = 0           # epoch ms the current phase code began
        self.phase_sent = None      # (phase, text, pen) the tabs were last told
        self.plan_ok = False        # True only in the turn an approval started: it may write in plan mode
        self.step = None            # [i, N]: the approved plan's step the agent last said it started
        self.step_tail = ""         # a held back partial streamed line that may be a step marker
        self.turn_t0 = 0.0          # epoch s the last turn began: pen writes since then are its own
        self.changes = None         # the running turn's changes {n, items}; None between turns
        self.violated = False       # a read-only chat that wrote was already reported in this turn
        self.ctx = chats.ctx_of(index(doc).get(chat) or {})     # context use 0-100; None = unknown (always for Codex)
        self.ctx_window = CTX_WINDOW    # the model's context window, from the last result
        self.ctx_tokens = None          # the last assistant message's prompt tokens
        h = _read_json(self._history_file(), {})
        h = h if isinstance(h, dict) else {}
        msgs = h.get("messages") if isinstance(h.get("messages"), list) else []
        self.messages = [m for m in msgs if isinstance(m, dict) and type(m.get("id")) is int]
        top = max((m["id"] for m in self.messages), default=0) + 1
        nid = h.get("next_id")
        self.next_id = max(nid, top) if type(nid) is int else top
        self.lang = h.get("lang") if h.get("lang") in LANGS else "uk"
        # The language changed after the agent spoke: the next message tells it once (see send).
        self.lang_note = h.get("lang_note") is True
        # (provider, model) of the file's last turn, for the switch note. Older files: Claude on Opus.
        agent = h.get("agent")
        if isinstance(agent, list) and len(agent) == 2 and all(isinstance(x, str) for x in agent):
            self.last_agent = tuple(agent)
        elif any(m.get("from") == "claude" for m in self.messages):
            self.last_agent = ("claude", "opus")
        else:
            self.last_agent = None

    def _history_file(self):
        return index(self.doc).history_file(self.chat)

    def save(self):
        if not index(self.doc).get(self.chat):    # a deleted chat: its file must not come back
            return True
        try:
            data = {"next_id": self.next_id, "messages": self.messages, "lang": self.lang}
            if self.lang_note:
                data["lang_note"] = True
            if self.last_agent:
                data["agent"] = list(self.last_agent)
            _write_json(self._history_file(), data)
            return True
        except OSError as e:
            print(f"[chat] cannot save history of {self.doc}: {e!r}", file=sys.stderr, flush=True)
            return False

    async def _set_ctx(self, tokens=None, window=None):
        """Recompute the context use from the last prompt tokens and the window; tell the tabs
        (and the chats list) only when the percent changed."""
        if tokens is not None:
            self.ctx_tokens = tokens
        if window:
            self.ctx_window = window
        if self.ctx_tokens is None:
            return
        pct = max(0, min(100, round(100 * self.ctx_tokens / self.ctx_window)))
        if pct != self.ctx:
            self.ctx = pct
            await self.push({"kind": "ctx", "pct": pct})
            await notify(self.doc)

    def state(self):
        st = settings_state()
        prov = st["settings"]["provider"]
        return {"ok": True, "doc": self.doc, "chat": self.chat, "messages": self.messages, "busy": self.busy,
                "activity": self.activity, "phase": self.phase_now(), "ctx": self.ctx,
                "session": self.thread_id if prov == "codex" else self.session_id,
                "commands": commands_for(prov), "lang": self.lang,
                "providers": st["providers"], "settings": st["settings"], "models": st["models"]}

    def set_lang(self, lang):
        """The plugin's language setting. Anything but uk or en is ignored."""
        if lang in LANGS and lang != self.lang:
            self.lang = lang
            # --resume keeps the old talk, and the agent follows its language more than
            # the system prompt. A chat with no agent reply yet needs no note.
            self.lang_note = any(m.get("from") not in ("me", "system", "turn") for m in self.messages)
            self.save()

    def t(self, key, **kw):
        return tr(self.lang, key, **kw)

    def find(self, mid):
        return next((m for m in self.messages if m["id"] == mid), None)

    async def push(self, event):
        msg = json.dumps({"type": "chat", "doc": self.doc, "chat": self.chat, "event": event}, ensure_ascii=False)
        for ws, _ in _peers(self.doc):
            try:
                await ws.send_str(msg)
            except Exception:
                pass

    async def add(self, frm, text, **extra):
        m = {"id": self.next_id, "from": frm, "text": text, "t": int(time.time())}
        m.update({k: v for k, v in extra.items() if v not in (None, [], "")})
        if m.get("plan"):
            m["plan_state"] = "pending"
            await self.replace_pending()
        if frm == "turn":
            m["steps"] = extra.get("steps") or []     # a turn with no steps still has the list
        self.next_id += 1
        self.messages.append(m)
        if len(self.messages) > HISTORY_LIMIT:
            del self.messages[:-HISTORY_LIMIT]
        saved = self.save()
        if frm == "me":
            ix = index(self.doc)
            e = ix.get(self.chat)
            ix.touch(self.chat, **({"title": chats.title_from(text)} if e and not e["title"] and text else {}))
        await self.push({"kind": "message", "message": m})
        await notify(self.doc)           # updated, a first-message title, a question waiting
        if not saved and not self.disk_warned:    # once: the chat still works, from memory
            self.disk_warned = True
            await self.add("system", self.t("disk"), error=True)
        return m

    def pending_plan(self):
        """The newest message with a plan still waiting for the designer, or None."""
        return next((m for m in reversed(self.messages) if m.get("plan_state") == "pending"), None)

    async def set_plan_state(self, m, state):
        """A message changes in place: save it and tell the tabs (they replace it by id)."""
        m["plan_state"] = state
        self.save()
        await self.push({"kind": "message", "message": m})

    async def replace_pending(self):
        """Feedback, a redo or a newer plan: the plans still waiting are no longer the one to approve."""
        for m in [m for m in self.messages if m.get("plan_state") == "pending"]:
            await self.set_plan_state(m, "replaced")

    async def set_busy(self, busy):
        if self.busy == busy:
            return
        self.busy = busy
        if busy:
            self.stage, self.stage_text = "starting", ""
        else:
            self.activity = []
        await self.push({"kind": "busy", "busy": busy})
        await self.push_phase()
        await notify(self.doc)

    # ── state and phase ──

    @property
    def holding(self):
        h = pen.get(pen.doc_key(self.doc)).holder
        return bool(h and h["id"] == self.agent)

    @property
    def pen_wait(self):
        return any(e["id"] == self.agent for e in pen.get(pen.doc_key(self.doc)).queue)

    def live(self):
        return {"busy": self.busy, "holding": self.holding, "pen_wait": self.pen_wait,
                "slot_wait": self.slot_wait}

    def phase(self):
        """The turn's phase code, None when no turn is on."""
        return phase_of(self)

    def pen_info(self):
        """Who the chat waits behind and its place in the line, None when it does not wait."""
        st = pen.get(pen.doc_key(self.doc)).state()
        for i, e in enumerate(st["queue"]):
            if e["id"] == self.agent:
                return {"holder": (st["holder"] or {}).get("label"), "position": i + 1}
        return None

    def phase_now(self):
        """The current phase event, as the tabs get it (None when no turn runs). A window that opens
        the chat, or reconnects, reads it from the history: the bridge sends a phase only when it changes."""
        code = phase_of(self)
        if code is None:
            return None
        at = self.phase_at if self.phase_sent is not None and self.phase_sent[0] == code else int(time.time() * 1000)
        ev = {"phase": code, "text": self.stage_text if code in ("tool", "pen_held") else "", "since": at,
              "pen": self.pen_info() if code == "pen_wait" else None}
        if self.step:
            ev["step"] = list(self.step)
        return ev

    async def push_phase(self):
        """Tell the tabs when the phase, its text or the pen line changed. `since` moves with the code."""
        code = phase_of(self)
        self._rec_pen(code)
        if code is None:
            if self.phase_sent is not None:      # the turn is over: no phase
                self.phase_sent = None
                await self.push({"kind": "phase", "phase": None, "text": "", "since": int(time.time() * 1000),
                                 "pen": None})
            return
        text = self.stage_text if code in ("tool", "pen_held") else ""
        info = self.pen_info() if code == "pen_wait" else None
        sent = (code, text, json.dumps(info), json.dumps(self.step))
        if sent == self.phase_sent:
            return
        if self.phase_sent is None or self.phase_sent[0] != code:
            self.phase_at = int(time.time() * 1000)
        self.phase_sent = sent
        ev = {"kind": "phase", "phase": code, "text": text, "since": self.phase_at, "pen": info}
        if self.step:
            ev["step"] = list(self.step)
        await self.push(ev)

    # ── the turn's record: what it did, step by step (a `turn` message at the end) ──

    def _rec_start(self):
        self.rec = {"t0": int(time.time() * 1000), "steps": [], "open": None, "tools": False,
                    "pen_at": None, "pen_who": None}
        self.changes, self.violated = {"n": 0, "items": []}, False

    def add_changes(self, items, n):
        """Changes the bridge credited to this turn's exec. `n` is the true count, the list is capped."""
        c = self.changes
        if self.rec is None or c is None:
            return
        c["n"] += n
        for it in items:
            if len(c["items"]) >= CHANGE_ITEMS:
                break
            c["items"].append(it)

    def _rec_add(self, step):
        r = self.rec
        if len(r["steps"]) < TURN_STEPS:
            r["steps"].append(step)
            return step
        return None

    def _rec_close(self, now):
        r = self.rec
        if r["open"] is not None:
            r["open"][0]["ms"] = max(0, now - r["open"][1])
            r["open"] = None

    def _rec_activity(self, text):
        """An activity line: a `done` step that lasts until the next one. The first one is
        preceded by a `thought` step when the agent thought for a second or more."""
        r = self.rec
        if r is None:
            return
        now = int(time.time() * 1000)
        self._rec_close(now)
        if not r["tools"]:
            r["tools"] = True
            if now - r["t0"] >= 1000:
                self._rec_add({"k": "thought", "text": "", "ms": now - r["t0"]})
        step = self._rec_add({"k": "done", "text": text, "ms": 0})
        if step is not None:
            r["open"] = (step, now)

    def _rec_pen(self, code):
        """The wait for the pen becomes a `pen` step (text: who held it) when the wait ends."""
        r = self.rec
        if r is None:
            return
        if code == "pen_wait":
            if r["pen_at"] is None:
                info = self.pen_info()
                r["pen_at"] = int(time.time() * 1000)
                r["pen_who"] = (info or {}).get("holder") or ""
        elif r["pen_at"] is not None:
            now = int(time.time() * 1000)
            self._rec_add({"k": "pen", "text": r["pen_who"], "ms": now - r["pen_at"]})
            r["pen_at"] = None

    def _rec_finish(self, error):
        """The record message's fields; the turn is over."""
        r = self.rec
        now = int(time.time() * 1000)
        self._rec_pen(None)
        self._rec_close(now)
        self.rec = None
        end = "stopped" if self.stopping else "error" if error else "done"
        last = ({"k": "stopped", "text": "", "ms": 0} if end == "stopped"
                else {"k": "error", "text": error.splitlines()[0], "ms": 0} if end == "error" else None)
        ch, self.changes = self.changes or {"n": 0, "items": []}, None
        tail = []
        if ch["n"]:
            tail.append({"k": "edit", "text": edit_summary(self.lang, ch["items"], ch["n"]), "n": ch["n"]})
        if last is not None:
            tail.append(last)
        if tail:     # the edit step and the terminal step always fit: earlier steps make room
            del r["steps"][TURN_STEPS - len(tail):]
            r["steps"].extend(tail)
        return {"steps": r["steps"], "ms": max(0, now - r["t0"]), "end": end,
                "changes": {"n": ch["n"], "items": ch["items"], "page_only": True}}

    async def set_stage(self, stage, text=""):
        """The agent's own events: first sign of life, a tool call, writing the reply."""
        if (stage == "thinking" and self.stage != "starting") or (stage, text) == (self.stage, self.stage_text):
            return
        self.stage, self.stage_text = stage, text
        await self.push_phase()
        await notify(self.doc)

    # ── process ──

    def _argv(self):
        name = next((n for _, n in _peers(self.doc) if n), "") or ""
        argv = list(CLAUDE_CMD) + [
            "-p", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages", "--dangerously-skip-permissions",
            "--model", self._claude_want()[0], "--effort", self._claude_want()[1],
            "--append-system-prompt", _system_prompt(name or self.doc, self.t("reply"), self.turn_mode),
        ]
        # Project and personal context (project.py): a prompt file, and the skills folder.
        # --add-dir takes several values, so a flag must follow it.
        built = project.materialize(self.doc)
        if claude_supports("--setting-sources") and claude_supports("--settings"):
            argv += project.claude_args()  # the designer's own skills, plugins and MCP stay out
        if claude_supports("--system-prompt-snapshot"):
            # On by default: a resumed chat would keep the system prompt of its first turn, so a
            # changed project context would never reach it.
            argv += ["--system-prompt-snapshot", "off"]
        if built:
            if claude_supports("--append-system-prompt-file"):
                argv += ["--append-system-prompt-file", str(built["prompt_file"])]
            else:                          # an older Claude Code: one prompt on the command line
                i = argv.index("--append-system-prompt") + 1
                argv[i] = argv[i] + "\n\n" + built["prompt"]
            argv += ["--add-dir", str(built["dir"])]
        if self.session_id:
            argv += ["--resume", self.session_id]
        found = find_claude()
        if found:       # the found exe with the given extra args; else the bare name (FileNotFoundError)
            argv = found + argv[len(CLAUDE_CMD):]
        exe = argv[0]
        env = dict(os.environ)
        env.pop("CLAUDECODE", None)      # the bridge may itself run inside Claude Code
        env.update({"FIGMOSHA_TARGET": self.doc, "FIGMOSHA_AGENT": self.agent,
                    "FIGMOSHA_FILE": name, "PYTHONIOENCODING": "utf-8"})
        return [exe] + argv[1:], _path_with(env, exe)

    def _claude_want(self):
        return self.want or ("opus", DEFAULT_EFFORT)

    def _claude_key(self):
        # The project key: a changed context or skill restarts Claude with --resume, like a model change.
        return (self.lang, self.turn_mode) + tuple(self._claude_want()) + (project.build(self.doc)["key"],)

    async def _start(self):
        argv, env = self._argv()
        self.stderr = []
        self.proc_key = self._claude_key()
        self.proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(WORKDIR), env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=64 * 1024 * 1024, **_GROUP)
        self.reader = asyncio.create_task(self._read(self.proc))

    async def _write(self, obj):
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

    def _err(self, kind, text, raw=None, code=None, log=None):
        """An error line for the turn's end, remembering its kind (a limit's reset time, a crash's exit code and log)."""
        self.err_kind = kind
        self.err_code, self.err_log = code, log
        self.err_until = reset_until(raw) if kind == "rate_limit" else None
        return text

    def _end_turn(self, error=None):
        if self.turn is not None and not self.turn.done():
            self.turn.set_result(error)

    async def _read_stderr(self, proc):
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            self.stderr.append(line.decode("utf-8", "replace").rstrip())
            del self.stderr[:-20]

    async def _read(self, proc):
        err_task = asyncio.create_task(self._read_stderr(proc))
        try:
            while True:
                try:
                    line = await proc.stdout.readline()
                except ValueError:       # a line over the limit: skip it
                    continue
                if not line:
                    break
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                try:
                    await self._on_event(ev)
                except Exception as e:   # an odd event must not stop the reader
                    print(f"[chat] skipped event: {e!r}", file=sys.stderr, flush=True)
        except (asyncio.CancelledError, ConnectionError):
            pass
        finally:
            code = await proc.wait()
            try:
                await asyncio.wait_for(err_task, 2)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            if self.proc is proc:
                self.proc = None
            if self.turn is not None and not self.turn.done():
                tail = "\n".join(self.stderr[-5:])
                if LOST_SESSION in tail:
                    self.lost = True
                self._end_turn(None if self.stopping
                               else self._err("died", self.t("died", code=code, tail=tail).strip(), code=code, log=tail))

    def _hide_steps(self, text):
        """The step markers ("▸ i/N" alone on a line) of an approved plan's turn, taken out of text.
        Returns (text, last marker [i, N] or None). Anywhere else the line is just text."""
        if not self.plan_ok:
            return text, None
        last, keep = None, []
        for line in text.split("\n"):
            m = step_marker(line)
            if m:
                last = m
            else:
                keep.append(line)
        return ("\n".join(keep) if last else text), last

    def _stream_text(self, delta):
        """A streamed piece of text without step marker lines. A partial line that starts like a
        marker is held until its line ends (the final message carries the whole text anyway)."""
        if not self.plan_ok:
            return delta
        buf = self.step_tail + delta
        head, nl, tail = buf.rpartition("\n")
        out = ""
        if nl:
            for line in head.split("\n"):
                if not step_marker(line):
                    out += line + "\n"
        if tail.lstrip().startswith("▸"):
            self.step_tail = tail
        else:
            self.step_tail = ""
            out += tail
        return out

    async def _reply(self, text, **extra):
        """One text of the agent: ```blocks and /remember facts out, then stored as a message.
        A ```plan block counts only in an unapproved Plan turn; a step marker only in an approved one."""
        skip_empty = extra.pop("skip_empty", False)      # codex: an empty text is no message
        rest, remember = take_remember(text)
        rest, marked = self._hide_steps(rest)
        clean, actions, questions, plan = parse_reply(rest)
        parsed_plan = plan
        if self.turn_mode != "plan" or self.plan_ok:
            plan = []                   # the block is out of the text, but it is no plan here
        if marked:
            self.step = marked
            await self.push_phase()
        stray = bool(parsed_plan) and not plan
        if (marked or skip_empty or stray) and not (clean.strip() or actions or questions or plan or remember):
            return False
        await self.set_stage("writing")
        await self.add("claude", clean, actions=actions, questions=questions, remember=remember, plan=plan, **extra)
        return True

    async def _on_event(self, ev):
        await self.set_stage("thinking")
        sid = ev.get("session_id")
        if sid and sid != self.session_id:
            self.session_id = sid
            _save_session_id(self.doc, sid, chat=self.chat)
        t = ev.get("type")
        if t == "system":
            await self._on_system(ev)
        elif t == "stream_event":
            e = ev.get("event") or {}
            d = e.get("delta") or {}
            if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                await self.set_stage("writing")
                shown = self._stream_text(d.get("text", ""))
                if shown:
                    await self.push({"kind": "delta", "text": shown})
        elif t == "assistant":
            if ev.get("is_api_error_message") or ev.get("error"):
                # Not logged in, limits, overload: the CLI's own English line. The
                # result that follows carries it; the designer gets it in Ukrainian.
                self.api_error = str(ev.get("error") or "") or None
                return
            self.step_tail = ""         # a partial line held from the stream is not the next message's
            u = ev.get("message", {}).get("usage") if isinstance(ev.get("message"), dict) else None
            if isinstance(u, dict) and not ev.get("parent_tool_use_id"):    # a subagent has its own context
                n = sum(u.get(k) if type(u.get(k)) is int else 0 for k in
                        ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                await self._set_ctx(tokens=n)
            for b in (ev.get("message") or {}).get("content") or []:
                if b.get("type") == "text" and b.get("text", "").strip():
                    await self._reply(b["text"])
                elif b.get("type") == "tool_use":
                    line = activity_line(b)
                    self.activity.append({"text": line, "t": int(time.time())})
                    del self.activity[:-ACTIVITY_LIMIT]
                    self._rec_activity(line)
                    await self.push({"kind": "activity", "text": line})
                    await self.set_stage("tool", line)
        elif t == "result":
            mu = ev.get("modelUsage")
            wins = [m.get("contextWindow") for m in mu.values() if isinstance(m, dict)] if isinstance(mu, dict) else []
            wins = [w for w in wins if type(w) in (int, float) and w > 0]
            if wins:
                await self._set_ctx(window=int(max(wins)))
            err = None
            if ev.get("is_error") and not self.stopping:
                errs = ev.get("errors") if isinstance(ev.get("errors"), list) else []
                raw = ev.get("result") if isinstance(ev.get("result"), str) else ""
                raw = raw or "\n".join(str(x) for x in errs if x)
                if LOST_SESSION in raw:
                    self.lost = True
                sub = ev.get("subtype")
                kind = self.api_error or (sub if sub not in ("success", "error_during_execution") else None)
                err = self._err(error_kind(kind, raw), error_text(kind, raw, self.lang), raw)
            self.api_error = None
            self._end_turn(err)

    async def _on_system(self, ev):
        sub = ev.get("subtype")
        listed = (ev.get("slash_commands") if sub == "init"
                  else ev.get("commands") if sub == "commands_changed" else None)
        if isinstance(listed, list) and _merge_commands(listed):
            await self.push({"kind": "commands", "commands": commands()})
        elif sub == "status" and ev.get("status") == "compacting":
            line = self.t("compacting")
            self.activity.append({"text": line, "t": int(time.time())})
            self._rec_activity(line)
            await self.push({"kind": "activity", "text": line})
        elif sub == "compact_boundary":
            await self.add("system", self.t("compacted"))

    async def _new_session(self, provider="claude"):
        """/clear: forget that provider's session (and end Claude). The chat history stays."""
        if provider == "codex":
            self.thread_id = None
            _save_session_id(self.doc, None, "codex", self.chat)
        else:
            await self._close_proc()
            self.session_id = None
            _save_session_id(self.doc, None, chat=self.chat)
        await self.add("system", self.t("cleared", agent="Codex" if provider == "codex" else "Claude"))

    async def _close_proc(self):
        """End the process gently and wait for its reader. The session id stays."""
        proc = self.proc
        if proc is not None and proc.returncode is None:
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        if self.reader is not None:     # its last events must not bring the old id back
            try:
                await asyncio.wait_for(asyncio.shield(self.reader), 3)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        self.proc = None

    async def _turn(self, content):
        """One turn: start Claude if needed, send, wait for the end. Returns the error or None."""
        if self.proc is not None and self.proc.returncode is None and self.proc_key != self._claude_key():
            # The language (system prompt), model, effort and project context are fixed at start:
            # restart, --resume keeps the talk.
            await self._close_proc()
        self.turn = asyncio.get_running_loop().create_future()
        self.sent = False
        self.lost = False
        self.api_error = None
        started = False
        try:
            if self.proc is None or self.proc.returncode is not None:
                await self._start()
            started = True
            if self.stopping:         # Stop can land while Claude is starting
                return None
            await self._write({"type": "user", "session_id": self.session_id or "",
                               "message": {"role": "user", "content": content},
                               "parent_tool_use_id": None})
            self.sent = True
            return await self.turn
        except FileNotFoundError as e:
            print(f"[chat] claude not found: {e!r} argv0={self._argv()[0][0]!r} cwd={WORKDIR}", file=sys.stderr, flush=True)
            return self._err("no_claude", self.t("no_claude", cmd=CLAUDE_CMD[0]))
        except (OSError, ConnectionError) as e:
            if started:   # it died under the write: its own result or stderr says more
                try:
                    return await asyncio.wait_for(asyncio.shield(self.turn), 5)
                except asyncio.TimeoutError:
                    pass
            return self._err("no_start", self.t("no_start", e=e))
        except Exception as e:        # never leave the chat busy
            print(f"[chat] turn failed: {e!r}", file=sys.stderr, flush=True)
            return self._err("broken", self.t("broken", e=e))
        finally:
            self.turn = None

    async def _forget_session(self):
        """--resume found nothing: end that process and start the next one fresh."""
        if self.running == "codex":
            self.thread_id = None
            _save_session_id(self.doc, None, "codex", self.chat)
            return
        proc = self.proc
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        if self.reader:
            try:
                await asyncio.wait_for(asyncio.shield(self.reader), 5)
            except asyncio.TimeoutError:
                pass
        self.proc = None
        self.session_id = None
        _save_session_id(self.doc, None, chat=self.chat)

    async def _agent_turn(self, job, cfg):
        """One turn on the provider of the settings at the time the turn starts."""
        prov, model = cfg["provider"], cfg["model"]
        self.running = prov
        if prov == "codex":
            if self.proc is not None:      # Claude waits idle; --resume brings it back later
                await self._close_proc()
            return await self._codex_turn(job, model, cfg["effort"])
        self.want = (model, cfg["effort"])
        return await self._turn(job.content)

    async def _note_switch(self, cfg):
        now = (cfg["provider"], cfg["model"])
        if self.last_agent == now:
            return
        was, self.last_agent = self.last_agent, now
        if was is None:               # a file's first turn: nothing to compare with
            self.save()
            return
        await self.add("system", self.t("switched", provider=PROVIDER_NAMES[now[0]],
                                         model=model_name(*now)))

    async def _take_slot(self):
        """Wait for one of the file's MAX_RUNNING run slots. False when Stop ended the wait."""
        sem = _slots(self.doc)
        if not sem.locked():
            await sem.acquire()
            return True
        self.slot_wait = True
        self.slot_fut = fut = asyncio.ensure_future(sem.acquire())
        await self.push_phase()
        await notify(self.doc)
        try:
            await fut
            return True
        except asyncio.CancelledError:
            if not self.slot_stopped:       # the worker itself is being closed
                if fut.done() and not fut.cancelled():
                    sem.release()
                raise
            return False
        finally:
            self.slot_wait, self.slot_fut, self.slot_stopped = False, None, False

    def _hand_back_pen(self):
        """The turn is over: give the pen back and leave its line. True when the chat held it."""
        mine = pen.get(pen.doc_key(self.doc))
        held = mine.release(self.agent)
        mine.leave(self.agent)
        for p in list(pen.PENS.values()):     # never a line or a hold on any other file either
            p.release(self.agent)
            p.leave(self.agent)
        return held

    def turn_on(self):
        """A turn is running and may exec: picked up, not stopping."""
        return self.busy and self.picked and not self.stopping

    async def _commit_undo(self):
        """The pen changes hands: every tab closes the undo step the finished turn wrote."""
        await commit_undo(self.doc)

    async def _do_turn(self, job):
        """The agent's turn for one message. Returns the error or None."""
        if not providers():
            return self._err("no_provider", self.t("no_provider"))
        e = index(self.doc).get(self.chat) or {}
        self.turn_mode = chats.mode_of(e)
        cfg = _apply_level(settings(), chats.level_of(e))
        if not self.stopping:
            await self._note_switch(cfg)
        error = None if self.stopping else await self._agent_turn(job, cfg)
        if self.lost and not self.stopping:
            await self._forget_session()
            await self.add("system", self.t("lost"), kind="lost")
            error = await self._agent_turn(job, cfg)
        return error

    async def _run(self):
        while True:
            job = await self.inbox.get()
            self.picked = True
            if isinstance(job, _Clear):
                if not self.stopping:
                    await self._new_session(job.provider)
                self.picked = False
                if self.inbox.empty():
                    self.stopping = False
                    await self.set_busy(False)
                continue
            self.stage, self.stage_text = "starting", ""
            await self.push_phase()
            got = await self._take_slot()
            error = None
            self.err_kind = self.err_until = self.err_code = self.err_log = None
            try:
                if got:
                    self.turn_t0 = time.time()
                    self.step, self.step_tail = None, ""
                    self.plan_ok = job.plan_n > 0
                    self._rec_start()
                    if self.plan_ok:
                        self._rec_add({"k": "plan", "text": plan_done(self.lang, job.plan_n), "ms": 0})
                    await notify(self.doc)
                    error = await self._do_turn(job)
            finally:
                self.plan_ok, self.step, self.step_tail = False, None, ""
                if got:
                    _slots(self.doc).release()
                held = self._hand_back_pen()
            self.running = None
            self.picked = False
            if held:
                await self._commit_undo()
            index(self.doc).touch(self.chat, done_at=int(time.time()), stopped=self.stopping,
                                  ok=error is None)
            index(self.doc).set_ctx(self.chat, self.ctx)
            record = self._rec_finish(error) if got and self.rec is not None else None
            if error:
                await self.add("system", error, error=True, kind=self.err_kind or "broken",
                               until=self.err_until, code=self.err_code, log=self.err_log)
            if record:
                await self.add("turn", "", **record)
            if self.keep_queue:       # a stop that kept the queue ends with this turn: the next one runs
                self.keep_queue = self.stopping = False
            if self.inbox.empty():
                self.stopping = False
                await self.set_busy(False)
            else:
                self.activity = []
                await notify(self.doc)

    def ensure_worker(self):
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._run())

    async def stop(self, keep_queue=False):
        if not self.busy:
            return
        self.stopping = True
        self.keep_queue = keep_queue
        while not keep_queue and not self.inbox.empty():   # Esc: queued messages are not sent either
            self.inbox.get_nowait()
        turn = self.turn
        if turn is None and not self.picked:   # nothing picked up yet: just go idle
            self.stopping = False
            await self.set_busy(False)
            return
        if self.slot_fut is not None:       # waiting for a run slot: that wait ends at once
            self.slot_stopped = self.slot_fut.cancel()
            await self.push_phase()
            return
        if turn is None:              # picked up, not started: the worker skips it
            return
        if turn.done() or not self.sent:   # not sent yet: the worker skips it
            return
        if self.running == "codex":        # one process per turn: end it
            await self._stop_codex(turn)
            return
        try:
            await self._write({"type": "control_request", "request_id": uuid.uuid4().hex,
                               "request": {"subtype": "interrupt"}})
        except Exception:
            pass
        try:
            await asyncio.wait_for(asyncio.shield(turn), STOP_GRACE)
        except asyncio.TimeoutError:
            proc = self.proc
            if proc is not None and proc.returncode is None:
                _signal_tree(proc, kill=True)     # its Bash children too
            try:
                await asyncio.wait_for(asyncio.shield(turn), 5)
            except asyncio.TimeoutError:
                self._end_turn(None)

    # ── codex: one process per turn ──

    def _codex_argv(self, job, model, effort):
        name = next((n for _, n in _peers(self.doc) if n), "") or ""
        prompt = _system_prompt(name or self.doc, self.t("reply"), self.turn_mode)
        built = project.materialize(self.doc)
        if built:
            prompt += "\n" + project.codex_text(built)
        base = find_codex() or list(CODEX_CMD)
        argv = base + ["exec"] + (["resume"] if self.thread_id else [])
        for path in job.files:        # first: -i takes several values, so it must not touch the thread id
            argv += ["-i", path]
        argv += ["--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
                 "-m", model, "-c", f"model_reasoning_effort={effort}",
                 "-c", "developer_instructions=" + json.dumps(prompt, ensure_ascii=False)]
        if self.thread_id:
            argv.append(self.thread_id)
        argv.append("-")
        return argv, _path_with(_agent_env(name, self.doc, self.chat), argv[0])

    async def _codex_turn(self, job, model, effort):
        """Start codex exec for one message, wait for the end. Returns the error or None."""
        self.turn = asyncio.get_running_loop().create_future()
        self.sent = False
        self.lost = False
        self.codex_error = None
        self.stderr = []
        try:
            argv, env = self._codex_argv(job, model, effort)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv, cwd=str(WORKDIR), env=env,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, limit=64 * 1024 * 1024,
                    **_GROUP)
            except OSError as e:
                print(f"[chat] codex did not start: {e!r} argv0={argv[0]!r}", file=sys.stderr, flush=True)
                return self._err("no_start", self.t("codex_no_start", e=e))
            self.cproc = proc
            self.reader = asyncio.create_task(self._read_codex(proc))
            if self.stopping:         # Stop landed while codex was starting
                await self._stop_codex(self.turn)
                return None
            self.sent = True          # from here a Stop ends the process (no gap during drain)
            try:
                proc.stdin.write(job.prompt.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()
            except (OSError, ConnectionError):
                pass                  # it died at once: the reader reports the stderr
            return await self.turn
        except Exception as e:        # never leave the chat busy
            print(f"[chat] codex turn failed: {e!r}", file=sys.stderr, flush=True)
            return self._err("broken", self.t("broken", e=e))
        finally:
            if self.reader is not None and self.cproc is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(self.reader), 5)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    pass
            self.cproc = None
            self.turn = None

    async def _stop_codex(self, turn):
        """Terminate the turn's process; kill it after STOP_GRACE. The turn ends with no line."""
        proc = self.cproc
        if proc is not None and proc.returncode is None:
            _signal_tree(proc, kill=False)
        try:
            await asyncio.wait_for(asyncio.shield(turn), STOP_GRACE)
            return
        except asyncio.TimeoutError:
            pass
        if proc is not None:          # the wrapper may be gone while its child still runs
            _signal_tree(proc, kill=True)
        try:
            await asyncio.wait_for(asyncio.shield(turn), 5)
        except asyncio.TimeoutError:
            self._end_turn(None)

    async def _read_codex(self, proc):
        err_task = asyncio.create_task(self._read_stderr(proc))
        shown = set()
        try:
            while True:
                try:
                    line = await proc.stdout.readline()
                except ValueError:
                    continue
                if not line:
                    break
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                try:
                    await self._on_codex_event(ev, shown)
                except Exception as e:
                    print(f"[chat] skipped codex event: {e!r}", file=sys.stderr, flush=True)
        except (asyncio.CancelledError, ConnectionError):
            pass
        finally:
            code = await proc.wait()
            try:
                await asyncio.wait_for(err_task, 2)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            if self.turn is not None and not self.turn.done():
                tail = "\n".join(self.stderr[-5:])
                if LOST_THREAD in tail.lower() and self.thread_id:
                    self.lost = True
                if self.stopping or self.lost:
                    self._end_turn(None)
                elif self.codex_error:
                    self._end_turn(self._err("broken", self.codex_error))
                else:
                    self._end_turn(self._err("died", self.t("codex_died", code=code, tail=tail).strip(),
                                             code=code, log=tail))

    def _codex_error_text(self, raw):
        """The error line, with the API error code and message from codex's JSON when it has one."""
        raw = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        detail = raw.strip()
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            e = data.get("error") if isinstance(data.get("error"), dict) else data
            parts = [str(e.get(k)) for k in ("code", "message") if e.get(k)]
            if parts:
                detail = ": ".join(parts)
        return f"{self.t('codex_error')}\n{detail}" if detail else self.t("codex_error")

    async def _codex_activity(self, line):
        line = " ".join(str(line).split())
        line = line if len(line) <= 120 else line[:119] + "…"
        self.activity.append({"text": line, "t": int(time.time())})
        del self.activity[:-ACTIVITY_LIMIT]
        self._rec_activity(line)
        await self.push({"kind": "activity", "text": line})
        await self.set_stage("tool", line)

    async def _on_codex_event(self, ev, shown):
        await self.set_stage("thinking")
        t = ev.get("type")
        if t == "thread.started":
            tid = ev.get("thread_id")
            if isinstance(tid, str) and tid and tid != self.thread_id:
                self.thread_id = tid
                _save_session_id(self.doc, tid, "codex", self.chat)
        elif t in ("item.started", "item.completed", "item.updated"):
            item = ev.get("item")
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                return
            kind, iid = item["type"], item.get("id")
            if t == "item.completed" and kind == "agent_message":
                await self._reply(str(item.get("text") or ""), agent="codex", skip_empty=True)
            elif kind in ("agent_message", "error") or t == "item.updated":
                return                # a warning, or a part of a message: nothing to show
            elif iid is None or iid not in shown:
                if iid is not None:
                    shown.add(iid)
                await self._codex_activity(codex_command(item.get("command"))
                                           if kind == "command_execution" else kind)
        elif t == "error":
            self.codex_error = self._codex_error_text(ev.get("message") or "")
        elif t == "turn.failed":
            err = ev.get("error") if isinstance(ev.get("error"), dict) else {}
            msg = err.get("message") or self.codex_error or ""
            self._end_turn(None if self.stopping else self._err(
                "broken", self._codex_error_text(msg) if msg else self.t("codex_error")))
        elif t == "turn.completed":
            self._end_turn(None)

    async def close(self, deleting=False):
        was_busy = self.busy
        for task in (self.worker,):
            if task:
                task.cancel()
        cproc = self.cproc
        if cproc is not None:
            if cproc.returncode is None:
                _signal_tree(cproc, kill=False)
                try:
                    await asyncio.wait_for(cproc.wait(), 2)
                except asyncio.TimeoutError:
                    pass
            _signal_tree(cproc, kill=True)
            await cproc.wait()
        proc = self.proc
        if proc is not None and proc.returncode is None:
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except asyncio.TimeoutError:
                _signal_tree(proc, kill=True)
                await proc.wait()
            else:
                if os.name != "nt":
                    _signal_tree(proc, kill=True)     # a Bash child may outlive the agent
        if self.reader:
            try:
                await asyncio.wait_for(self.reader, 2)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
        if self._hand_back_pen():   # nobody is left to write: the step it wrote closes
            await self._commit_undo()
        if was_busy:          # the next bridge starts idle: say why the answer is missing
            self.busy = False
            if not deleting:
                await self.add("system", self.t("bridge_down"), error=True)


# Codex from npm is a wrapper (node codex.js, or codex.cmd) that runs the native binary as a
# child. A kill of the wrapper alone leaves that child running, with the stdout pipe open.
# So codex starts in its own process group (POSIX) and a stop signals the whole tree.
_GROUP = {"start_new_session": True} if os.name != "nt" else {}


def _signal_tree(proc, kill):
    """SIGTERM (or SIGKILL) to the process and its children. Windows: taskkill /T."""
    if os.name == "nt":
        if proc.returncode is not None and not kill:
            return
        import subprocess
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T"] + (["/F"] if kill else []),
                           capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        if kill and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        return
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL if kill else signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        if proc.returncode is None:
            try:
                proc.kill() if kill else proc.terminate()
            except ProcessLookupError:
                pass


class _Clear:
    """Inbox marker: start a new session of that provider (/clear)."""

    def __init__(self, provider):
        self.provider = provider


class _Job:
    """One message: Claude's content blocks, and the prompt and photo files for Codex."""

    def __init__(self, content, prompt, files, plan_n=0):
        self.content, self.prompt, self.files = content, prompt, files
        self.plan_n = plan_n        # an approval: the plan's step count (the turn may write); 0 otherwise


def codex_command(cmd):
    """A codex shell command for the activity strip, without the shell wrapper."""
    if isinstance(cmd, list):
        cmd = " ".join(str(x) for x in cmd)
    cmd = str(cmd or "command")
    m = re.match(r"""^\S*?(?:bash|zsh|sh|pwsh|powershell)(?:\.exe)?\s+(?:-\w+\s+)*?-\w*c\w*\s+(['"]?)(.*)\1$""",
                 cmd.strip(), re.S | re.I)
    return m.group(2) if m and m.group(2).strip() else cmd


def index(doc):
    ix = _INDEXES.get(doc)
    if ix is None:
        ix = _INDEXES[doc] = chats.Index(DATA_DIR, doc)
    return ix


class BadChat(ValueError):
    """The chat id is not a chat of this file."""


BAD_CHAT = "'chat' must be a chat id of this file"


def current_id(doc):
    """The file's current chat; the first chat is made when there is none."""
    ix = index(doc)
    if ix.current is None:
        if ix.chats:
            ix.set_current(ix.chats[0]["id"])
        else:
            ix.create()
    return ix.current


def session(doc, cid=None):
    """The session of one chat; cid=None is the file's current chat. BadChat for a chat not in the file."""
    if cid is None:
        cid = current_id(doc)
    elif not index(doc).get(cid):
        raise BadChat(BAD_CHAT)
    s = SESSIONS.get((doc, cid))
    if s is None:
        s = SESSIONS[(doc, cid)] = Session(doc, cid)
    return s


def label_of(doc, who):
    """The pen label of an agent: its chat's title, else the id (who = "chat:<id>")."""
    cid = who.split(":", 1)[1] if isinstance(who, str) and who.startswith("chat:") else who
    try:
        e = index(doc).get(cid)
    except ValueError:
        e = None
    return (e or {}).get("title") or who


def _slots(doc):
    sem = SLOTS.get(doc)
    if sem is None:
        sem = SLOTS[doc] = asyncio.Semaphore(MAX_RUNNING)
    return sem


PHASES = ("starting", "thinking", "tool", "writing", "pen_wait", "pen_held", "stopping")


def phase_of(s):
    """What a chat's turn is doing now, None when no turn is on. Priority: stopping, pen_wait,
    pen_held, then the agent's own stage (writing, tool, thinking, starting)."""
    if not s.busy:
        return None
    if s.stopping:
        return "stopping"
    if s.pen_wait:
        return "pen_wait"
    if s.holding:
        return "pen_held"
    return s.stage


def _messages_of(doc, cid):
    s = SESSIONS.get((doc, cid))
    if s is not None:
        return s.messages
    f = index(doc).history_file(cid)
    try:
        st = f.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return []
    hit = _HISTORY.get((doc, cid))
    if hit and hit[0] == stamp:
        return hit[1]
    h = _read_json(f, {})
    msgs = h.get("messages") if isinstance(h, dict) else None
    msgs = [m for m in msgs if isinstance(m, dict)] if isinstance(msgs, list) else []
    _HISTORY[(doc, cid)] = (stamp, msgs)
    return msgs


def _undo_of(doc, s, writes):
    """"mine" when the chat's last turn wrote and nobody wrote after it; {"after": label} when
    someone did; None when that turn did not write."""
    if s is None:
        return None
    mine = [i for i, w in enumerate(writes) if w["id"] == s.agent and w["t"] >= s.turn_t0]
    if not mine:
        return None
    later = next((w for w in writes[mine[-1] + 1:] if w["id"] != s.agent), None)
    return {"after": label_of(doc, later["id"]) if later["id"].startswith("chat:") else "terminal"} \
        if later else "mine"


async def shutdown(app=None):
    for s in list(SESSIONS.values()):
        await s.close()


# ─── sending ──────────────────────────────────────────────────────────────

def _save_images(images):
    """Valid image data URLs -> [(url, media_type, base64)]. Anything else is dropped."""
    out = []
    if not isinstance(images, list):
        return out
    for img in images[:MAX_IMAGES]:
        if not isinstance(img, str):
            continue
        m = DATA_URL_RE.match(img)
        if not m:
            continue
        kind, b64 = m.group(1), re.sub(r"\s", "", m.group(2))
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            continue
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            continue
        ext = "jpg" if kind in ("jpeg", "jpg") else kind
        media = "image/jpeg" if ext == "jpg" else f"image/{kind}"
        name = f"{uuid.uuid4().hex}.{ext}"
        try:
            _uploads().mkdir(parents=True, exist_ok=True)
            (_uploads() / name).write_bytes(raw)
        except OSError as e:
            print(f"[chat] cannot save a photo: {e!r}", file=sys.stderr, flush=True)
            continue
        out.append((f"/chat/uploads/{name}", media, b64))
    return out


SENDING = 0     # chat.send calls in flight: the bridge does not restart under them


async def send(doc, body):
    """Store the designer's message and queue it for Claude. Returns (status, json)."""
    global SENDING
    SENDING += 1
    try:
        return await _send(doc, body)
    finally:
        SENDING -= 1


async def _send(doc, body):
    if not valid_doc(doc):
        return 400, {"ok": False, "error": "'doc' must be the file's doc id"}
    text = body.get("text") if isinstance(body.get("text"), str) else ""
    text = text.strip()
    images = _save_images(body.get("images"))
    ctx = clean_context(body.get("context"))
    if not text and not images:
        return 400, {"ok": False, "error": "empty message"}

    try:
        s = session(doc, body.get("chat"))
    except BadChat:
        return 400, {"ok": False, "error": BAD_CHAT}
    s.set_lang(body.get("lang"))
    quote = answer = None
    q_id, ans = body.get("quote"), body.get("answer")
    if isinstance(ans, dict) and isinstance(ans.get("msg"), int) and isinstance(ans.get("i"), int) \
            and not isinstance(ans.get("msg"), bool) and not isinstance(ans.get("i"), bool):
        target = s.find(ans["msg"])
        qs = (target or {}).get("questions") or []
        if 0 <= ans["i"] < len(qs):
            answer = {"msg": ans["msg"], "i": ans["i"]}
            quote = {"id": target["id"], "from": target["from"], **({"agent": target["agent"]} if target.get("agent") else {}),
                     "text": s.t("question", n=ans["i"] + 1, q=question_text(qs[ans["i"]]))}
    if quote is None and isinstance(q_id, int) and not isinstance(q_id, bool):
        target = s.find(q_id)
        if target:
            quote = {"id": target["id"], "from": target["from"], **({"agent": target["agent"]} if target.get("agent") else {}), "text": target["text"]}

    cmd = slash_command(text) if not images and not answer else None
    # A Figmosha skill (Workflows, or typed): Claude loads it from the project folder, which the
    # global command list may not know yet, and it needs the selection, after the command.
    skill = cmd if cmd and cmd in project.skills(doc) else None
    if cmd and not skill:
        ctx = None              # a command goes to the agent as typed
    if not answer:              # feedback on a plan that waits for approval: that plan is out
        await s.replace_pending()
    m = await s.add("me", text, images=[u for u, _, _ in images], quote=quote, answer=answer, context=ctx)
    dropped = len(body["images"]) - len(images) if isinstance(body.get("images"), list) else 0
    if dropped > 0:
        await s.add("system", s.t("photo_dropped") if dropped == 1
                    else s.t("photos_dropped", n=dropped), error=True)

    if not providers():                 # no agent on this computer: say how to get one
        await s.add("system", s.t("no_provider"), error=True, kind="no_provider")
        return 200, {"ok": True, "id": m["id"]}
    provider = settings()["provider"]
    if cmd in CLEAR_COMMANDS:
        await s.set_busy(True)
        s.inbox.put_nowait(_Clear(provider))   # in order: after the turns queued before it
        s.ensure_worker()
        return 200, {"ok": True, "id": m["id"]}
    if cmd in TERMINAL_COMMANDS:
        await s.add("system", s.t("terminal", cmd=cmd))
        return 200, {"ok": True, "id": m["id"]}
    if cmd in LOCKED_COMMANDS:
        await s.add("system", s.t("locked", cmd=cmd))
        return 200, {"ok": True, "id": m["id"]}
    if cmd and provider == "codex":     # codex exec has no slash commands
        await s.add("system", s.t("codex_refused", cmd=cmd))
        return 200, {"ok": True, "id": m["id"]}
    known = known_commands()
    if cmd and not skill and known is not None and not _is_known(cmd, known):
        await s.add("system", s.t("unknown", cmd=cmd))
        return 200, {"ok": True, "id": m["id"]}
    if cmd:
        quote = None            # Claude must see the command first, as typed

    prefix = context_line(ctx) + "\n\n" if ctx and not skill else ""
    if skill and ctx:           # the command first, the selection as part of its arguments
        text = text + "\n\n" + context_line(ctx)
    if answer:
        prefix += s.t("answer_to", q=quote["text"])
    elif quote:
        prefix += s.t("quoted", q="\n".join("> " + x for x in quote["text"].splitlines()))
    if images:
        content = [{"type": "image", "source": {"type": "base64", "media_type": media, "data": b64}}
                   for _, media, b64 in images]
        if prefix:
            content.append({"type": "text", "text": prefix.rstrip()})
        if text:
            content.append({"type": "text", "text": text})
    else:
        content = prefix + text
    prompt = prefix + text
    if s.lang_note:     # a separate last block: the message itself still comes first
        note = s.t("lang_switched")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        content.append({"type": "text", "text": note})
        prompt += "\n\n" + note
        s.lang_note = False
        s.save()
    files = [str(_uploads() / u.rsplit("/", 1)[-1]) for u, _, _ in images]

    await s.set_busy(True)
    s.inbox.put_nowait(_Job(content, prompt, files))
    s.ensure_worker()
    return 200, {"ok": True, "id": m["id"]}


REMEMBER_HOW = ("proj", "mine", "skip")


async def remembered(doc, body):
    """The designer chose what to do with a suggested fact: mark it on the message for everyone.

    The saving itself is done by the plugin (project) or project.py (mine)."""
    mid, i, how = body.get("mid"), body.get("i"), body.get("how")
    if type(mid) is not int or type(i) is not int or how not in REMEMBER_HOW or not valid_doc(doc):
        return False
    try:
        s = session(doc, body.get("chat"))
    except BadChat:
        return False
    m = s.find(mid)
    if not m or not (0 <= i < len(m.get("remember") or [])):
        return False
    m.setdefault("remembered", {})[str(i)] = how
    s.save()
    await s.push({"kind": "message", "message": m})
    return True


async def stop(doc, cid=None):
    """Stop a chat's turn (cid=None: the current chat). Nothing running, or no such chat: nothing."""
    ix = index(doc)
    s = SESSIONS.get((doc, cid if cid is not None else ix.current))
    if s is not None:
        await s.stop()


def state(doc, lang=None, cid=None):
    """One chat's state, which is the current chat when cid is None. BadChat for a foreign id."""
    s = session(doc, cid)
    s.set_lang(lang)
    return s.state()


def load(doc, lang=None, cid=None):
    """state(), and that chat becomes the file's current one."""
    st = state(doc, lang, cid)
    index(doc).set_current(st["chat"])
    return st


def status_of(doc):
    mine = [s for (d, _), s in SESSIONS.items() if d == doc]
    return {"busy": any(s.busy for s in mine)} if mine else None


# ─── managing the chats of a file ─────────────────────────────────────────

TITLE_LIMIT = 80


def chat_state(doc, cid, msgs=None):
    """One chat's state code (chats.state_of) from its entry, history and live session."""
    s = SESSIONS.get((doc, cid))
    live = s.live() if s else {"busy": False, "holding": False, "pen_wait": False, "slot_wait": False}
    return chats.state_of(index(doc).get(cid), _messages_of(doc, cid) if msgs is None else msgs, live)


SUB_MAX = 60
OPT_SPLIT_RE = re.compile(r"\s*/\s*|\s+(?:or|hoặc|або|чи)\s+", re.I)


MD_MARK_RE = re.compile(r"^(?:#{1,6}|>|[-*+])\s+")


def _line(text, limit=SUB_MAX):
    """The first non-empty line of a text, a markdown mark (`# `, `> `, `- `) off the front, cut to
    `limit` with …; None if empty. Only the head of the text is looked at."""
    for ln in str(text or "")[:400].splitlines():
        ln = MD_MARK_RE.sub("", ln.strip(), count=1).strip()
        if ln:
            return ln if len(ln) <= limit else ln[:limit - 1].rstrip() + "…"
    return None


def _opts_of(q):
    """The two answers a question names itself, else []. Only a clause after ":" or a closing "(a / b)",
    or a question of at most 3 words ("A or B?"), is read; a sentence is never cut into pieces, and a
    list of more than two is not offered. Questions are plain strings: no buttons beats a wrong answer."""
    q = str(q).strip().rstrip("?？ ").strip()
    inner = re.search(r"\(([^()]*)\)$", q)
    if inner:
        tail = inner.group(1)
    elif ":" in q:
        tail = q.rsplit(":", 1)[1]
    elif len(q.split()) <= 3:
        tail = q
    else:
        return []
    parts = [p.strip() for p in OPT_SPLIT_RE.split(tail)]
    if len(parts) != 2 or any(not p or len(p) > 24 or len(p.split()) > 3 for p in parts):
        return []
    return parts


def _last_claude(messages):
    return next((m for m in reversed(messages) if m.get("from") == "claude"), None)


def _row_text(state, code, s, messages):
    """(sub, ask) of a row. Both come from the messages the chat already holds (live or cached)."""
    if state == "needs_you":
        m = _last_claude(messages)
        qs = [q for q in (m.get("questions") or []) if question_text(q).strip()] if m else []
        if qs:
            i = next(i for i, q in enumerate(m["questions"]) if question_text(q).strip())
            raw = m["questions"][i]
            q = question_text(raw)
            # The agent's own options first (2 shown); only an old plain question is guessed at.
            opts = [o["t"] for o in question_opts(raw)[:2]] or _opts_of(q)
            return _line(q), {"msg": m["id"], "i": i, "q": q, "opts": opts}
        done = m.get("remembered") if m and isinstance(m.get("remembered"), dict) else {}
        fresh = [f for i, f in enumerate(m.get("remember") or []) if str(i) not in done] if m else []
        return _line(fresh[0] if fresh and isinstance(fresh[0], str) else (m or {}).get("text")), None
    if state in ("holding", "running", "queued_pen", "queued_slot"):
        return (_line(s.stage_text) if s and code in ("tool", "pen_held") else None), None
    last = next((m for m in reversed(messages) if m.get("from") != "turn"), None)
    if state == "error":
        return _line((last or {}).get("text")), None
    m = _last_claude(messages)
    return (_line(m.get("text")) if m else None), None


def _row_err(state, messages):
    """{kind, until} of the error that ended an error row (its last message), so the list can say why."""
    last = next((m for m in reversed(messages) if m.get("from") != "turn"), None)
    if state != "error" or not last or last.get("from") != "system" or not last.get("kind"):
        return None
    return {"kind": last["kind"], "until": last.get("until")}


def chats_event(doc):
    ix = index(doc)
    st = pen.get(pen.doc_key(doc)).state()
    writes = st.pop("writes")
    rows = []
    for e in ix.chats:
        s = SESSIONS.get((doc, e["id"]))
        msgs = _messages_of(doc, e["id"])
        state = chat_state(doc, e["id"], msgs)
        code = phase_of(s) if s else None
        sub, ask = _row_text(state, code, s, msgs)
        row = {"id": e["id"], "title": e["title"], "updated": e["updated"],
               "state": state, "phase": code,
               "undo": _undo_of(doc, s, writes), "sub": sub, "ask": ask,
               "mode": chats.mode_of(e), "level": chats.level_of(e),
               "plan": any(m.get("plan_state") == "pending" for m in msgs),
               "ctx": s.ctx if s else chats.ctx_of(e),
               "step": list(s.step) if s and s.step and code else None}
        err = _row_err(state, msgs)
        if err:
            row["err"] = err
        rows.append(row)
    running = sum(1 for (d, _), s in SESSIONS.items() if d == doc and s.busy and not s.slot_wait)
    return {"kind": "chats", "current": ix.current, "chats": rows, "pen": st, "running": running}


NOTIFY_GAP = 0.25       # s: the list goes to the tabs at most this often when it changes in a burst
_NOTIFY = {}            # doc -> {"loop", "timer", "dirty"} while the gap after a send runs


async def _send_chats(doc):
    ev = chats_event(doc)
    if _SENT.get(doc) != ev:
        _SENT[doc] = ev
        await _push_doc(doc, ev)


def _notify_tail(doc, st):
    """The gap is over: one more send when something changed during it."""
    if _NOTIFY.get(doc) is st:
        del _NOTIFY[doc]
    if st["dirty"]:
        task = st["loop"].create_task(_send_chats(doc))
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)


async def notify(doc):
    """Tell every tab of the file the chats list, when something in it changed. The first change goes
    out at once; the rest of a burst (a tool call every few ms) comes as one event after the gap.
    The manage ops (new, rename, delete, seen) push by themselves, at once."""
    loop = asyncio.get_running_loop()
    st = _NOTIFY.get(doc)
    if st is not None and st["loop"] is loop:
        st["dirty"] = True
        return
    st = {"loop": loop, "dirty": False}
    st["timer"] = loop.call_later(NOTIFY_GAP, _notify_tail, doc, st)
    _NOTIFY[doc] = st
    await _send_chats(doc)


def doc_of_agent(agent):
    """The document a chat agent ("chat:<id>") belongs to, None when it has no session."""
    return next((s.doc for s in SESSIONS.values() if s.agent == agent), None)


def can_write(agent):
    """(True, None) when this agent may change a file, else (False, "ask" | "plan").
    A chat is judged by its OWN session's mode as the running turn started it, wherever it execs.
    Terminals, named agents and a chat with no session are not limited here."""
    own = doc_of_agent(agent) if agent else None
    s = SESSIONS.get((own, agent.split(":", 1)[1])) if own else None
    if s is None:
        return True, None
    mode = s.turn_mode
    if mode == "ask" or (mode == "plan" and not s.plan_ok):
        return False, mode
    return True, None


def _session_of(agent):
    own = doc_of_agent(agent) if agent else None
    return SESSIONS.get((own, agent.split(":", 1)[1])) if own else None


def on_changes(doc, agent, items, n=None):
    """Changes the plugin saw that this chat's exec made: counted in its running turn (none running: dropped).
    `doc` is the chat's own file. `n` is the true count when `items` was capped by the plugin."""
    s = SESSIONS.get((doc, agent.split(":", 1)[1])) if agent and ":" in agent else None
    if s is None:
        return
    clean = [c for c in map(_clean_item, items) if c]
    s.add_changes(clean, max(n or 0, len(clean)))


async def violation(doc, cid, n, items=()):
    """A chat that may only read (Ask, or Plan before approval) wrote anyway: tell the designer at once
    and stop the turn the way Stop does, so the pen goes back. Once per turn; not when no turn runs."""
    s = SESSIONS.get((doc, cid))
    if s is None or s.rec is None or s.violated or s.stopping:
        return
    mode = s.turn_mode
    if not (mode == "ask" or (mode == "plan" and not s.plan_ok)):
        return
    s.violated = True
    on_changes(doc, "chat:" + cid, list(items), n)    # the turn record counts them too: n matches the message
    await s.add("system", read_only_text(s.lang, n, s.t("mode_" + mode)),
                kind="read_only_wrote", n=n, mode=mode)
    await _send_chats(doc)         # at once, not with the next coalesced list
    await s.stop(keep_queue=True)      # the designer's queued messages are not part of the violation


def turn_on(doc, cid):
    """True while that chat runs a turn that may exec (not stopping, not deleted)."""
    s = SESSIONS.get((doc, cid))
    return bool(s and s.turn_on())


async def commit_undo(doc):
    """The pen changes hands: every tab of the file closes the undo step the last writer made."""
    msg = json.dumps({"type": "commit-undo"})
    for ws, _ in _peers(doc):
        try:
            await ws.send_str(msg)
        except Exception:
            pass


def on_pen(key, state):
    """pen.on_change: the pen of some document changed hands or line. Chats waiting for it, or
    holding it, change phase; the list changes state (also for a terminal holder, with no chat open)."""
    doc = pen.doc_of(key)
    if doc is None or not (any(d == doc for d, _ in SESSIONS) or _peers(doc)):
        return

    async def push():
        for (d, _), s in list(SESSIONS.items()):
            if d == doc:
                await s.push_phase()
        await notify(doc)
    task = asyncio.get_running_loop().create_task(push())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _push_doc(doc, event):
    msg = json.dumps({"type": "chat", "doc": doc, "event": event}, ensure_ascii=False)
    for ws, _ in _peers(doc):
        try:
            await ws.send_str(msg)
        except Exception:
            pass


async def manage(doc, op, body):
    """list / new / rename / delete / seen on a file's chats. Returns (status, json);
    every success also pushes the new list to the file's open tabs."""
    if not valid_doc(doc):
        return 400, {"ok": False, "error": "'doc' must be the file's doc id"}
    ix = index(doc)
    out = {}
    if op in ("rename", "delete", "seen"):
        cid = body.get("chat")
        if not ix.get(cid):
            return 400, {"ok": False, "error": BAD_CHAT}
    if op == "new":
        title = body.get("title")
        title = title.strip()[:TITLE_LIMIT] if isinstance(title, str) else ""
        out["chat"] = ix.create(title)["id"]
    elif op == "rename":
        title = body.get("title")
        if not isinstance(title, str):
            return 400, {"ok": False, "error": "'title' must be text"}
        ix.rename(cid, title.strip()[:TITLE_LIMIT])
    elif op == "delete":
        # Out of the index first: session() refuses the chat from here on, so nothing can start
        # a new session while the old one is being stopped.
        s = SESSIONS.pop((doc, cid), None)
        ix.delete(cid)
        if s is not None:
            await s.stop()
            await s.close(deleting=True)
    elif op == "seen":
        ix.mark_seen(cid)
    ev = chats_event(doc)
    if op != "list":
        _SENT[doc] = ev
        await _push_doc(doc, ev)
    return 200, {"ok": True, **out, "current": ev["current"], "chats": ev["chats"]}


async def set_mode(doc, cid, mode=None, level=...):
    """Change a chat's mode and/or thinking level. Returns (status, json). A running turn keeps the
    mode it started with (Session.turn_mode); the next turn uses the new one. Pushes the list at once."""
    if not valid_doc(doc):
        return 400, {"ok": False, "error": "'doc' must be the file's doc id"}
    ix = index(doc)
    if not ix.get(cid):
        return 400, {"ok": False, "error": BAD_CHAT}
    if mode is not None and mode not in chats.MODES:
        return 400, {"ok": False, "error": "'mode' must be edit, plan or ask"}
    if level is not ... and level not in chats.LEVELS:
        return 400, {"ok": False, "error": "'level' must be fast, deep or null"}
    ix.set_mode(cid, mode, level)
    ev = chats_event(doc)
    _SENT[doc] = ev
    await _push_doc(doc, ev)
    return 200, {"ok": True, "current": ev["current"], "chats": ev["chats"]}


PLAN_ACTIONS = ("approve", "redo")
APPROVED = "The designer approved the plan: you may now change the file."
STEP_ASK = 'Before you start step i, write a line "▸ i/N" on its own.'


async def plan(doc, body):
    """Approve or redo the chat's newest pending plan. Returns (status, json). An approval switches the chat
    to Edit mode and starts a turn that may write (Session.plan_ok too) and asks the agent to mark each
    step; a redo asks for another plan.
    Both push the chats list at once. Any other plan, or a busy chat, is a 409."""
    if not valid_doc(doc):
        return 400, {"ok": False, "error": "'doc' must be the file's doc id"}
    msg, action = body.get("msg"), body.get("action")
    if action not in PLAN_ACTIONS:
        return 400, {"ok": False, "error": "'action' must be approve or redo"}
    if type(msg) is not int:
        return 400, {"ok": False, "error": "'msg' must be a message id"}
    try:
        s = session(doc, body.get("chat"))
    except BadChat:
        return 400, {"ok": False, "error": BAD_CHAT}
    m = s.find(msg)
    if s.busy or m is None or m is not s.pending_plan():
        return 409, {"ok": False, "error": "plan is not pending"}
    s.set_lang(body.get("lang"))
    steps = len(m.get("plan") or [])
    if action == "approve":
        text = s.t("plan_go")
        index(doc).set_mode(s.chat, "edit")      # from here on the chat runs as Edit: later turns may write too
        await s.set_plan_state(m, "approved")
        reply = await s.add("me", text, plan_of=msg)
        content = f"{text}\n\n{APPROVED} The plan has {steps} steps. {STEP_ASK}"
        job = _Job(content, content, [], plan_n=steps)
    else:
        text = s.t("plan_redo")
        await s.set_plan_state(m, "replaced")
        reply = await s.add("me", text)
        job = _Job(text, text, [])
    if not providers():
        await s.add("system", s.t("no_provider"), error=True, kind="no_provider")
    else:
        await s.set_busy(True)
        s.inbox.put_nowait(job)
        s.ensure_worker()
    ev = chats_event(doc)
    _SENT[doc] = ev
    await _push_doc(doc, ev)
    return 200, {"ok": True, "id": reply["id"], "current": ev["current"], "chats": ev["chats"]}


async def plan_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    body = await _body(request)
    status, out = await plan(body.get("doc"), body)
    return web.json_response(out, status=status)


async def mode_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    body = await _body(request)
    status, out = await set_mode(body.get("doc"), body.get("chat"), body.get("mode"),
                                 body["level"] if "level" in body else ...)
    return web.json_response(out, status=status)


# ─── HTTP ─────────────────────────────────────────────────────────────────

def _blocked(request):
    return _guard(request, allow_null_origin=True) if _guard else None


async def _body(request):
    try:
        b = await request.json()
    except (ValueError, UnicodeDecodeError):
        b = None
    return b if isinstance(b, dict) else {}


async def history_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    doc = request.query.get("doc")
    if not valid_doc(doc):
        return web.json_response({"ok": False, "error": "'doc' must be the file's doc id"},
                                 status=400)
    try:
        return web.json_response(state(doc, None, request.query.get("chat")))
    except BadChat:
        return web.json_response({"ok": False, "error": BAD_CHAT}, status=400)


async def list_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    doc = request.query.get("doc")
    status, out = await manage(doc, "list", {})
    return web.json_response(out, status=status)


def _manage_handler(op):
    async def handler(request):
        blocked = _blocked(request)
        if blocked is not None:
            return blocked
        body = await _body(request)
        status, out = await manage(body.get("doc"), op, body)
        return web.json_response(out, status=status)
    return handler


async def send_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    body = await _body(request)
    status, out = await send(body.get("doc"), body)
    return web.json_response(out, status=status)


async def stop_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    body = await _body(request)
    doc = body.get("doc")
    if not valid_doc(doc):
        return web.json_response({"ok": False, "error": "'doc' must be the file's doc id"},
                                 status=400)
    cid = body.get("chat")
    if cid is not None and not index(doc).get(cid):
        return web.json_response({"ok": False, "error": BAD_CHAT}, status=400)
    await stop(doc, cid)
    return web.json_response({"ok": True})


async def upload_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    name = request.match_info.get("name", "")
    if not UPLOAD_RE.match(name):
        return web.json_response({"ok": False, "error": "bad file name"}, status=404)
    path = _uploads() / name
    if not path.is_file():
        return web.json_response({"ok": False, "error": "not found"}, status=404)
    return web.FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


async def settings_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    if request.method == "GET":
        return web.json_response(settings_state())
    status, out = set_settings(await _body(request))
    if status == 200:
        await broadcast_settings()
    return web.json_response(out, status=status)


async def recheck_handler(request):
    blocked = _blocked(request)
    if blocked is not None:
        return blocked
    out = recheck()
    await broadcast_settings()
    return web.json_response(out)


def settings_event(st=None, error=None):
    st = st or settings_state()
    ev = {"kind": "settings", "providers": st["providers"], "settings": st["settings"],
          "models": st["models"], "commands": commands_for(st["settings"]["provider"])}
    if error:
        ev["error"] = error
    return ev


async def _send_event(ws, doc, event):
    try:
        await ws.send_str(json.dumps({"type": "chat", "doc": doc, "event": event}, ensure_ascii=False))
    except Exception:
        pass


async def broadcast_settings():
    """A settings change or a recheck: every open plugin tab gets the new settings event."""
    ev = settings_event()
    for ws, doc in _tabs():
        await _send_event(ws, doc, ev)


SETTINGS_TYPES = ("chat-settings", "chat-settings-set", "chat-recheck", "chat-detect")


async def from_plugin(ws, doc, m):
    """The settings over the plugin socket. chat-settings with a field is a set, like chat-settings-set."""
    t = m.get("type")
    if t in ("chat-recheck", "chat-detect"):
        recheck()
        await broadcast_settings()
    elif t == "chat-settings-set" or any(k in m for k in ("provider", "model", "effort")):
        status, out = set_settings({k: m[k] for k in ("provider", "model", "effort") if k in m})
        if status == 200:
            await broadcast_settings()
        elif valid_doc(doc):
            await _send_event(ws, doc, settings_event(error=out.get("error")))
    elif valid_doc(doc):
        await _send_event(ws, doc, settings_event())


def setup(app, *, guard, peers, tabs=None):
    """Add the chat routes to the bridge app. guard/peers/tabs come from bridge.py."""
    global _guard, _peers, _tabs
    _guard, _peers = guard, peers
    if tabs is not None:
        _tabs = tabs
    app.router.add_get("/chat", history_handler)
    app.router.add_get("/chat/list", list_handler)
    for op in ("new", "rename", "delete", "seen"):
        app.router.add_post(f"/chat/{op}", _manage_handler(op))
    app.router.add_post("/chat/mode", mode_handler)
    app.router.add_post("/chat/plan", plan_handler)
    app.router.add_get("/chat/settings", settings_handler)
    app.router.add_post("/chat/settings", settings_handler)
    app.router.add_post("/chat/recheck", recheck_handler)
    app.router.add_post("/chat/send", send_handler)
    app.router.add_post("/chat/stop", stop_handler)
    app.router.add_get("/chat/uploads/{name}", upload_handler)
    app.on_cleanup.append(shutdown)
