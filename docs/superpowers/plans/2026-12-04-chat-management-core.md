# Quản lý chat — Kế hoạch 1: lõi ở bridge (nhiều chat, cây bút) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bridge giữ nhiều chat cho mỗi file, mỗi chat một session agent riêng, tối đa 3 chat chạy cùng lúc. Một cây bút cho mỗi file quyết định ai được ghi. Plugin nhận đủ sự kiện (`chats`, `pen`, `phase`) để kế hoạch 2 vẽ giao diện v4.

**Architecture:**
- `pen.py` (mới) giữ một cây bút cho mỗi document. `bridge.py` bắt mọi exec ghi đi qua bút trước khi lấy khoá file hiện có.
- `chats.py` (mới) lo lưu trữ nhiều chat của một file: thư mục lịch sử, `index.json`, chuyển đổi từ file cũ, và suy ra trạng thái của từng chat.
- `chat.py` vẫn chạy agent, nhưng `Session` giờ gắn với `(doc, chat)`. Agent chạy với `FIGMOSHA_AGENT=chat:<id>`, nhờ vậy bridge biết exec nào thuộc chat nào.
- Giao diện plugin hiện tại vẫn chạy trên "chat hiện tại" của file. Giao diện v4 là kế hoạch 2.

**Tech Stack:** Python 3 + aiohttp (bridge), asyncio, pytest; JS sandbox của plugin (`plugin/code.js`), chỉ thêm một lệnh.

**Spec:** `docs/superpowers/specs/2026-12-03-chat-management-design.md`. Kế hoạch này làm các mục 3, 4.1–4.4 và 9. Mục 5–8 (giao diện) là kế hoạch 2. Chế độ Kế hoạch/Hỏi, effort theo chat, thẻ thay đổi và % ngữ cảnh là kế hoạch 3.

## Global Constraints

- Mỗi file đúng một bút. Chat lấy bút ở exec ghi đầu tiên của lượt, giữ đến hết lượt. Exec `parallel: true` không bao giờ cần bút.
- Tối đa **3** lượt chạy cùng lúc trên một file (`MAX_RUNNING = 3`). Lượt thứ 4 ở trạng thái `queued_slot`.
- Mã trạng thái chat, đúng thứ tự ưu tiên của spec 4.1: `needs_you`, `error`, `holding`, `running`, `queued_pen`, `queued_slot`, `done_unseen`, `stopped`, `idle`.
- Mã pha, đúng spec 4.2: `starting`, `thinking`, `tool`, `writing`, `pen_wait`, `pen_held`, `stopping`.
- Id chat: `c` + 8 ký tự hex thường (`^c[0-9a-f]{8}$`), tạo bằng `secrets.token_hex(4)`.
- Lịch sử: `DATA_DIR/history/<doc>/<chat>.json`, chung định dạng với file cũ. Danh mục: `DATA_DIR/history/<doc>/index.json`.
- Session: `sessions.json` và `sessions-codex.json`, khoá đổi từ `<doc>` thành `<doc>:<chat>`.
- Agent của chat chạy với `FIGMOSHA_AGENT=chat:<chat>`.
- Tên chat tự đặt: 6 từ đầu của tin đầu tiên, cắt còn tối đa 40 ký tự (thêm `…` nếu cắt). Đây là lựa chọn của kế hoạch cho câu hỏi để ngỏ của spec.
- Các hằng số của bút, sửa được trong test:
  - `PEN_TRY = 75`: số giây tối đa một exec của chat chờ bút trong một lần gọi. Nhỏ hơn timeout mặc định 120 s của Bash trong Claude Code.
  - `PEN_KEEP = 30`: số giây giữ chỗ trong hàng sau khi một lần chờ hết giờ.
- Theo AGENTS.md:
  - Commit kiểu Conventional Commits, không trailer attribution.
  - Làm trên nhánh `feat/chat-management` tách từ `master`.
  - Sửa `plugin/code.js` thì bump `PLUGIN_VERSION` (`python3 tools/bump_plugin.py`).
  - Ghi thay đổi vào `## [Unreleased]` của CHANGELOG.
  - Test hành vi, không thêm sleep thật quá 100 ms.

## Review Focus

1. **Xoá hoặc dừng một chat đang giữ hay đang chờ bút.** Bút phải được trả, chỗ trong hàng phải bỏ, chat kế tiếp phải nhận bút. Test ở Task 2 và Task 6.
2. **Exec của terminal bỏ đi giữa lúc chờ bút.** Người gọi ngắt kết nối thì bút không được cấp cho một người đã đi, và file không bị khoá mãi. Test ở Task 3.
3. **Chuyển đổi lịch sử cũ bị ngắt giữa chừng.** Bridge chết khi vừa tạo thư mục mà chưa chuyển file, rồi chạy lại. Chuyển đổi phải chạy lại được an toàn: không mất tin, không tạo hai chat. Test ở Task 4.
4. **Cùng một file mở ở hai tab.** Cả hai tab nhận `chats`, `pen` và `phase`. Khi trao bút, `commit-undo` tới mọi tab của document đó. Test ở Task 6.
5. **Plugin cũ không gửi id chat.** `chat-load`, `chat-send` và `chat-stop` không có `chat` vẫn chạy trên chat hiện tại của file. Không tạo chat mới cho mỗi tin. Test ở Task 5.

---

### Task 1: `pen.py`: một cây bút cho mỗi document

**Files:**
- Create: `pen.py`
- Test: `tests/test_pen.py` (khu vực mới: cây bút)

**Interfaces:**
- Produces:
  - `PENS: dict[str, Pen]`
  - `get(key: str) -> Pen`
  - `reset() -> None`: xoá `PENS` và listener; conftest gọi nó.
  - `on_change(fn: Callable[[str, dict], None]) -> None`: đăng ký listener, `fn(key, state)` được gọi sau mỗi lần đổi chủ hay đổi hàng.
  - `PEN_TRY = 75`, `PEN_KEEP = 30`.
  - `class Pen`:
    - `key: str`
    - `async acquire(who: str, label: str, wait: float) -> bool`
    - `release(who: str) -> bool`
    - `leave(who: str) -> None`
    - `wrote(who: str) -> None`
    - `state() -> dict`, dạng `{"holder": {"id", "label", "since"} | None, "queue": [{"id", "label"}], "writes": [{"id", "t"}]}`

- [ ] **Step 1: Viết test hỏng trong `tests/test_pen.py`**

```python
def test_free_pen_is_granted_at_once():          # acquire("chat:c1","A",1) is True; state()["holder"]["id"] == "chat:c1"
def test_holder_can_acquire_again():             # reentrant: second acquire by the same id is True at once, queue empty
def test_second_writer_waits_then_gets_it():     # B waits; A.release -> B's acquire returns True; holder is B
def test_queue_is_first_come_first_served():     # B then C wait; release -> B; release -> C
def test_wait_times_out_and_keeps_the_place():   # PEN_KEEP=0.05; B.acquire(wait=0.01) is False; queue still lists B
def test_kept_place_is_lost_after_keep():        # B times out, C waits; after PEN_KEEP, A.release -> C gets it
def test_released_to_absent_head_is_reserved():  # B timed out (absent), A releases -> holder None but B comes back within KEEP -> True at once, before C
def test_leave_drops_the_place():                # B waits, B.leave -> B's acquire returns False, queue empty
def test_release_by_non_holder_is_ignored():     # release("x") returns False, holder unchanged
def test_listener_sees_every_change():           # on_change records (key, state) on grant, queue join, release
def test_writes_are_logged_in_order():           # wrote(A) then wrote(B) -> writes ids == [A, B], each with t
```

Thời gian trong test: đặt `pen.PEN_KEEP = 0.05` và gọi `wait` 0.01–0.05, không có sleep nào quá 100 ms.

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_pen.py`
Expected: FAIL với lỗi `ModuleNotFoundError: No module named 'pen'`

- [ ] **Step 3: Viết `pen.py`**

Hàng chờ:
- Hàng chờ là danh sách các mục `{id, label, waiter: Future | None, absent_until: float | None}`.
- Khi trả bút:
  - Xoá mọi mục vắng đã quá hạn `absent_until`.
  - Nếu mục đầu hàng còn đang chờ: resolve future của nó và cho nó làm chủ.
  - Nếu mục đầu hàng vắng nhưng còn hạn: giữ bút trống, đặt `reserved = id` và `call_later(PEN_KEEP)` để chuyển tiếp nếu nó không quay lại.
- Khi `acquire` hết giờ: đặt `absent_until = now + PEN_KEEP` và trả về `False`.
- Khi `acquire` bị cancel (người gọi bỏ đi): gỡ hẳn mục đó, coi như `leave`.
- `writes` giữ 50 mục cuối.

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q tests/test_pen.py`
Expected: PASS

- [ ] **Step 5: Cho conftest dọn `pen` giữa các test**

Thêm `import pen` và gọi `pen.reset()` trong `reset()` của `tests/conftest.py`.

Run: `./venv/bin/pytest -q`
Expected: PASS toàn bộ.

- [ ] **Step 6: Commit**

```bash
git checkout -b feat/chat-management
git add pen.py tests/test_pen.py tests/conftest.py
git commit -m "feat(bridge): add a per-document pen for writers"
```

### Task 2: Exec ghi phải lấy bút

**Files:**
- Modify: `bridge.py`, trong `exec_handler` (khoảng dòng 771–862), ngay trước bước lấy khoá file
- Test: `tests/test_queue.py`

**Interfaces:**
- Consumes: `pen.get`, `Pen.acquire`, `Pen.release`, `Pen.leave`, `Pen.wrote`, `pen.PEN_TRY` (Task 1).
- Produces:
  - `pen_key(conn_id) -> str`: docSig của kết nối, hoặc conn id khi plugin không gửi docSig. Cùng khoá với `chat.py`, vì `doc` của chat chính là docSig.
  - Hợp đồng HTTP mới của `/exec`, mô tả ở Step 3.

- [ ] **Step 1: Viết test hỏng trong `tests/test_queue.py`** (dùng lại `GatedPlugin`, `hello`, `until`)

```python
def test_chat_keeps_the_pen_between_its_execs():
    # agent "chat:c1aaaaaaa" runs one exec; then agent "terminal-x" (no chat) posts with queue_timeout=0.2
    # -> 503, body["pen"]["holder"]["id"] == "chat:c1aaaaaaa", the plugin never received the terminal's code
def test_terminal_exec_takes_and_returns_the_pen():
    # two terminal execs one after another both succeed; pen.get(key).state()["holder"] is None after each
def test_parallel_reads_never_wait_for_the_pen():
    # chat holds the pen; a parallel exec from another agent returns 200 at once
def test_chat_that_waited_is_told_to_reread_first():
    # chat:c1 holds; chat:c2 posts code "W"; pen.get(key).release("chat:c1aaaaaaa")
    # -> c2 gets 409, body["pen"] == "granted", "re-read" in body["error"], "W" was never sent to the plugin;
    #    c2 now holds the pen and its next post runs (200)
def test_chat_pen_wait_is_capped_per_try():
    # bridge.pen.PEN_TRY = 0.05; c2 posts with queue_timeout=5 -> 503 within ~0.05s, body["pen"]["queue"] lists c2
def test_terminal_that_hangs_up_while_waiting_leaves_the_queue():
    # chat holds; terminal request cancelled client-side; until(queue has no exec:* entry); pen still held by chat
def test_write_is_logged_on_the_pen():
    # after a chat exec runs, state()["writes"][-1]["id"] == "chat:c1aaaaaaa"; a parallel exec logs nothing
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_queue.py -k pen`
Expected: FAIL (terminal chạy được trong lúc chat đang giữ bút).

- [ ] **Step 3: Gắn bút vào `exec_handler`**

Thứ tự cho exec không `parallel`:

1. Xác định người giữ:
   - Nếu `agent` khớp `^chat:c[0-9a-f]{8}$` thì `who = agent`.
   - Nếu không, `who = "exec:" + uuid4().hex`, label là `agent or "terminal"`.
2. Thời gian chờ:
   - Chat: `wait = min(queue_timeout, pen.PEN_TRY)`.
   - Còn lại: `wait = queue_timeout`.
3. `waited = holder hiện tại không phải who và bút không trống`, xét **trước** khi gọi acquire.
4. `ok = await pen.get(key).acquire(who, label, wait)`.
   - Nếu `ok` là False: trả 503. Body: `{"ok": false, "error": "pen busy: <label của holder> is editing this file. Nothing was run; send the same command again to keep your place in line.", "pen": state}`.
5. Chat mà `waited`: trả 409, **không chạy code**. Body: `{"ok": false, "pen": "granted", "error": "You now hold the pen. <label của holder trước> changed the file while you waited: re-read the nodes you need, then send your change again."}`.
6. Lấy khoá file như cũ. Sau khi `_dispatch` gửi được thì gọi `pen.wrote(who)`.
7. Trong `finally`:
   - Exec không phải chat: gọi `release(who)`, hoặc `leave(who)` nếu chưa từng được cấp.
   - Chat giữ bút đến khi lượt kết thúc (Task 6).

Label của bút chat lúc này là chính id. Task 5 đổi nó thành tên chat.

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q tests/test_queue.py tests/test_bridge.py`
Expected: PASS. Các test cũ của hàng đợi vẫn qua vì exec từ terminal lấy và trả bút ngay trong một lần gọi.

- [ ] **Step 5: Commit**

```bash
git add bridge.py tests/test_queue.py
git commit -m "feat(bridge): writes go through the file's pen"
```

### Task 3: Hiện bút ở `/status` và `targets`, và thêm hướng dẫn cho agent

**Files:**
- Modify: `bridge.py` (`_files_payload`), `figmosha.py` (bảng `targets`), `chat.py` (`SYSTEM_PROMPT`, dòng 94–111)
- Modify: `AGENTS.md`, mục "Concurrency: the per-file queue"
- Test: `tests/test_queue.py`, `tests/test_chat.py`

**Interfaces:**
- Produces: mỗi file trong `/status` có thêm `"pen": pen.get(key).state()`, bỏ phần `writes`.

- [ ] **Step 1: Viết test hỏng**

```python
# test_queue.py
def test_status_shows_the_pen_holder_and_queue():  # files[0]["pen"]["holder"]["label"] == "chat:c1aaaaaaa"; queue labels listed
# test_chat.py
def test_system_prompt_explains_the_pen():         # "pen busy" in chat.SYSTEM_PROMPT and "re-read" in chat.SYSTEM_PROMPT
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_queue.py::test_status_shows_the_pen_holder_and_queue tests/test_chat.py::test_system_prompt_explains_the_pen`
Expected: FAIL

- [ ] **Step 3: Viết phần còn thiếu**

- `_files_payload` thêm `pen`.
- `figmosha.py targets` thêm cột `pen`: label của người giữ, hoặc `-`, kèm `+N` nếu có người chờ.
- Thêm đúng đoạn sau vào cuối `SYSTEM_PROMPT`:

```
Other chats may work on this file at the same time. Only one of you can change it at once
(the pen). If figmosha.py says "pen busy", nothing ran: run the same command again to keep
your place. If it says you now hold the pen, the file changed while you waited: re-read what
you need before you change it.
```

- AGENTS.md: thêm 4 dòng mô tả bút, cạnh mô tả khoá file:
  - exec ghi cần bút;
  - agent `chat:<id>` giữ bút cả lượt;
  - ý nghĩa của 503 "pen busy" và 409 `pen: granted`;
  - `--parallel` không cần bút.

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add bridge.py figmosha.py chat.py AGENTS.md tests/test_queue.py tests/test_chat.py
git commit -m "feat(bridge): show the pen in status and tell agents how it works"
```

### Task 4: `chats.py`: lưu nhiều chat của một file và chuyển đổi lịch sử cũ

**Files:**
- Create: `chats.py`
- Modify: `chat.py`, ở `_sessions_file`, `_sessions`, `_save_session_id` (dòng 389–410): thêm tham số `chat`
- Test: `tests/test_chat.py`

**Interfaces:**
- Produces, trong `chats.py`:
  - `CHAT_RE = re.compile(r"^c[0-9a-f]{8}$")`, `valid_chat(cid) -> bool`.
  - `new_id() -> str`.
  - `title_from(text: str) -> str`: 6 từ đầu, tối đa 40 ký tự, thêm `…` nếu cắt.
  - `class Index`:
    - `Index(data_dir: Path, doc: str)`
    - thuộc tính `chats: list[dict]`, mỗi mục gồm `id`, `title`, `created`, `updated`, `done_at`, `seen_at`, `stopped`, `ok`
    - thuộc tính `current: str | None`
    - `ensure() -> None`: chuyển đổi file cũ nếu cần.
    - `create(title: str = "") -> dict`
    - `get(cid) -> dict | None`
    - `rename(cid, title) -> bool`
    - `delete(cid) -> bool`: xoá file lịch sử của chat đó.
    - `touch(cid, **fields) -> None`: ghi ngay.
    - `set_current(cid) -> None`
    - `history_file(cid) -> Path`
    - `save() -> bool`
- Produces, trong `chat.py`: `_sessions(provider, ...)` đọc theo khoá `f"{doc}:{chat}"`, và `_save_session_id(doc, sid, provider="claude", chat=None)`.

- [ ] **Step 1: Viết test hỏng trong `tests/test_chat.py`**

```python
def test_new_file_gets_no_chat_until_one_is_made(chat_env):  # Index(...).ensure(); chats == [] and current is None
def test_create_names_and_lists_chats(chat_env):            # create("") then create("") -> 2 ids matching CHAT_RE, newest first, current = last created
def test_title_from_first_words():                          # title_from("Đổi tên layer trong Settings theo quy ước") == "Đổi tên layer trong Settings theo"; 40-char cap ends with "…"
def test_legacy_history_becomes_the_first_chat(chat_env):   # write history/<doc>.json with 2 messages + sessions.json {doc: "S"}
    # ensure() -> one chat; its history file has the 2 messages; history/<doc>.json is gone;
    # sessions.json has f"{doc}:{cid}" == "S" and no bare doc key; title from the first "me" message
def test_interrupted_migration_is_finished_not_repeated(chat_env):
    # dir history/<doc>/ exists without index.json AND history/<doc>.json still there -> ensure() makes exactly one chat with the messages
def test_delete_removes_the_chat_and_its_history(chat_env): # delete(cid) True; file gone; current moves to the next newest or None
def test_index_survives_a_reload(chat_env):                 # new Index(...) reads the same chats, titles, current
def test_bad_chat_ids_are_refused():                        # valid_chat("../x"), valid_chat("C12345678"), valid_chat(None) are False
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_chat.py -k "chat or legacy or title or index"`
Expected: FAIL với lỗi `No module named 'chats'`

- [ ] **Step 3: Viết `chats.py` và đổi khoá session trong `chat.py`**

- Ghi file dùng `_write_json` nguyên tử như hiện có: chuyển hàm đó sang `chats.py`, rồi `chat.py` import lại từ đó.
- Chuyển đổi chạy theo thứ tự sau. Lần chạy lại nào cũng đi lại đúng đường này, nên dừng ở bước nào cũng chạy tiếp được:
  1. Tạo id.
  2. Copy file cũ sang `<chat>.json`.
  3. Ghi `index.json`.
  4. Đổi khoá trong cả hai file sessions.
  5. Xoá file cũ.

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q tests/test_chat.py`
Expected: PASS. Các test cũ tạm thời có thể hỏng ở `_history_file`; Task 5 sửa chỗ đó. Ghi lại danh sách test hỏng vào mô tả commit.

- [ ] **Step 5: Commit**

```bash
git add chats.py chat.py tests/test_chat.py
git commit -m "feat(chat): store many chats per file, migrate the old history"
```

### Task 5: Session theo chat, API theo chat, tương thích với plugin cũ

**Files:**
- Modify: `chat.py`
  - `Session.__init__` / `_history_file` (dòng 876–933);
  - `_agent_env` và các chỗ đặt `FIGMOSHA_AGENT` (dòng 869, 1023);
  - `session()`, `send`, `_send`, `remembered`, `stop`, `state`;
  - các HTTP handler và `setup` (dòng 1616–1944).
- Modify: `bridge.py`, ở `_chat_from_plugin` (dòng 1214–1255)
- Modify: `docs/CHAT.md`, mục "HTTP" và "Live events"
- Test: `tests/test_chat.py`

**Interfaces:**
- Consumes: `chats.Index` (Task 4).
- Produces, trong `chat.py`:
  - `SESSIONS: dict[tuple[str, str], Session]`
  - `session(doc, cid=None) -> Session`: `cid=None` nghĩa là chat hiện tại; tạo chat nếu file chưa có chat nào.
  - `Session.chat: str`
  - `Session.agent = f"chat:{chat}"`
  - `index(doc) -> chats.Index`, có cache theo doc
- Mọi sự kiện đẩy từ `Session.push` có thêm `"chat": <id>` ở lớp bọc: `{"type":"chat","doc","chat","event"}`.
- Tin nhắn từ plugin, field `chat` không bắt buộc. Thiếu `chat` nghĩa là chat hiện tại:
  - `chat-load {chat?}`: gửi `history` và đặt chat đó làm hiện tại.
  - `chat-send {chat?, ...}`, `chat-stop {chat?}`, `chat-remember {chat?, ...}`.
  - Mới: `chat-list`, `chat-new {title?}`, `chat-rename {chat, title}`, `chat-delete {chat}`, `chat-seen {chat}`.
- HTTP:
  - `GET /chat?doc&chat?`, `GET /chat/list?doc`
  - `POST /chat/new {doc, title?}`, `POST /chat/rename {doc, chat, title}`, `POST /chat/delete {doc, chat}`, `POST /chat/seen {doc, chat}`
  - `/chat/send` và `/chat/stop` nhận thêm `chat`.
  - Id chat sai: 400 `"'chat' must be a chat id of this file"`.

- [ ] **Step 1: Viết test hỏng trong `tests/test_chat.py`**

```python
def test_two_chats_on_one_file_have_two_sessions(chat_env):
    # POST /chat/new twice; send to each -> two claude starts, each env FIGMOSHA_AGENT == "chat:<id>" (fake_claude logs env),
    # each history holds only its own messages
def test_send_without_chat_goes_to_the_current_chat(chat_env):
    # old plugin: three sends with no "chat" -> one chat in /chat/list, 3 "me" messages in it
def test_events_carry_their_chat_id(chat_env):
    # every {"type":"chat"} frame received over the plugin socket after a send has "chat" == that chat id
def test_rename_and_delete_over_http(chat_env):
    # rename -> list shows the new title; delete -> gone from list, GET /chat?chat=<id> is 400
def test_delete_of_a_busy_chat_stops_it_first(chat_env):
    # fake claude holds the turn (release file); delete -> session closed, process gone, list without it
def test_unknown_chat_id_is_refused(chat_env):
    # /chat/send {"chat": "c00000000"} on a file that has no such chat -> 400
def test_resume_uses_that_chats_session(chat_env):
    # restart (chat.reset()); send to chat B -> fake claude started with --resume <B's session>, not A's
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_chat.py`
Expected: FAIL ở các test mới. Các test hỏng từ Task 4 vẫn còn hỏng.

- [ ] **Step 3: Làm Session theo `(doc, chat)`**

- `_history_file` trả về `index(doc).history_file(chat)`.
- Session id đọc và ghi qua `_sessions(..., chat=...)`.
- Sau mỗi `add("me", …)`: `index.touch(chat, updated=now)`. Nếu chat chưa có tên thì đặt tên bằng `title_from(text)`.
- `chat.reset()` xoá cả cache index.
- `bridge._chat_from_plugin` chuyển `m.get("chat")` xuống các hàm của `chat`.
- Bút: `pen.get(doc).acquire` nhận label là tên chat. `bridge` hỏi `chat.label_of(doc, agent)` và dùng id nếu không tìm thấy tên. Thêm hàm `label_of(doc: str, who: str) -> str` vào `chat.py`.
- `docs/CHAT.md`: thêm bảng tin nhắn và route mới, kèm câu "thiếu `chat` = chat hiện tại".

- [ ] **Step 4: Chạy toàn bộ test chat, phải qua**

Run: `./venv/bin/pytest -q tests/test_chat.py tests/test_chat_errors.py tests/test_providers.py`
Expected: PASS, kể cả các test cũ, vì chúng không gửi `chat` nên chạy trên chat hiện tại.

- [ ] **Step 5: Commit**

```bash
git add chat.py bridge.py docs/CHAT.md tests/test_chat.py
git commit -m "feat(chat): one agent session per chat, chat-aware plugin and HTTP API"
```

### Task 6: Trạng thái, pha, ô chạy, trả bút cuối lượt

**Files:**
- Modify: `chat.py`
  - `Session._run` (dòng 1268–1300), `stop` (1305–1342), `_on_event` (1097–1138), `set_busy` (981–988);
  - hàm mới `chat_state`, `chats_event`, `phase_of`.
- Modify: `chats.py`, thêm hàm thuần `state_of`
- Modify: `bridge.py`, đăng ký `pen.on_change` trong `build_app`, phát sự kiện `pen` và `commit-undo`
- Modify: `plugin/ui.html` (chỗ chuyển `abort`, dòng 1102) và `plugin/code.js` (dòng 893): thêm lệnh `commit-undo`
- Test: `tests/test_chat.py`; `tests/test_pen.py` nếu cần cho `state_of`

**Interfaces:**
- Consumes: `pen` (Task 1), `chats.Index` (Task 4), `session(doc, cid)` (Task 5).
- Produces:
  - `chats.state_of(entry: dict, messages: list[dict], live: dict) -> str`
    - `live` gồm `{"busy": bool, "holding": bool, "pen_wait": bool, "slot_wait": bool}`.
    - Trả về một mã của spec 4.1, theo đúng thứ tự ưu tiên.
  - Quy tắc của `state_of`:
    - `needs_you`: không busy, tin `claude` cuối có `questions` (hoặc có `remember` chưa nằm trong `remembered`), và không có tin `me` nào sau nó.
    - `error`: không busy, và tin cuối là `system` có `error: true`.
    - `holding`, `queued_pen`, `queued_slot`, `running`: lấy từ `live`, khi busy.
    - `done_unseen`: không busy, `entry["done_at"] > entry["seen_at"]` và lượt kết thúc bình thường.
    - `stopped`: `entry["stopped"]`.
    - Còn lại: `idle`.
  - Sự kiện:
    - `{"kind": "chats", "chats": [{id, title, updated, state, phase, undo}], "pen": state_không_có_writes, "running": n}`: gửi tới mọi tab của doc mỗi khi một trạng thái đổi.
    - `{"kind": "phase", "phase": <mã 4.2>, "text": str, "since": epoch_ms, "pen": {"holder": label, "position": int} | null}`: gửi theo chat.
  - `undo` trong mỗi mục: `"mine"` nếu lượt cuối của chat có ghi và không ai ghi sau; `{"after": <label>}` nếu người khác ghi sau; `null` nếu không ghi.
  - `chat.on_pen(key: str, state: dict) -> None`: `bridge.build_app` đăng ký hàm này bằng `pen.on_change`.
  - Bridge → plugin: `{"type": "commit-undo"}`.
  - `code.js` gọi `figma.commitUndo()`; `ui.html` chuyển tiếp như `abort`.

- [ ] **Step 1: Viết test hỏng**

```python
@pytest.mark.parametrize("msgs,live,entry,want", [...])   # one row per state of spec 4.1, plus priority clashes:
def test_state_of(msgs, live, entry, want): ...           # needs_you beats done_unseen; error beats stopped; holding beats running
def test_fourth_running_chat_waits_for_a_slot(chat_env):  # 4 chats send while fake claude holds turns -> chats event: 3 running/holding, 1 queued_slot; release one -> the 4th runs
def test_pen_is_released_when_the_turn_ends(chat_env):    # chat's agent execs via bridge (fake claude runs figmosha.py exec) -> holder chat:<id>; turn ends -> holder None
def test_handover_sends_commit_undo_to_every_tab(chat_env):  # two tabs on the doc; turn that held the pen ends -> both sockets get {"type":"commit-undo"}
def test_stop_while_waiting_for_the_pen_leaves_the_queue(chat_env):  # chat B queued on pen; stop B -> pen queue empty; state "stopped"
def test_phase_events_follow_the_turn(chat_env):          # starting -> thinking -> tool (text = activity line) -> writing; pen_wait carries holder + position
def test_seen_clears_done(chat_env):                      # finished turn -> done_unseen; chat-seen -> idle
def test_undo_note_names_the_later_writer(chat_env):      # A writes, ends; B writes, ends -> A's entry undo == {"after": B's title}, B's == "mine"
```

Fake claude cần chạy được một exec qua bridge. Thêm vào `tests/fake_claude.py` một kịch bản: tin bắt đầu bằng `EXEC:` thì nó POST `/exec` với `agent = $FIGMOSHA_AGENT` và in kết quả thành `tool_use` hoặc `text`.

Commit-undo: thêm vào `tests/chat_dom.test.js` một test cho thấy `ui.html` chuyển tiếp `commit-undo` lên `parent` như `abort`.

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_chat.py -k "state_of or slot or pen or phase or seen or undo" && ./venv/bin/pytest -q tests/test_js_suites.py`
Expected: FAIL

- [ ] **Step 3: Viết phần còn thiếu**

Ô chạy:
- `SLOTS: dict[str, asyncio.Semaphore]`, mỗi doc một `Semaphore(MAX_RUNNING)`.
- `_run` lấy một ô cho mỗi lượt. Trong lúc chờ ô thì `slot_wait = True`.
- `chat.reset()` xoá cả `SLOTS`.

Cuối mỗi lượt, trong `_run`:
- `held = pen.get(doc).release(self.agent)`;
- `pen.get(doc).leave(self.agent)`;
- nếu `held` thì gửi `commit-undo` tới `_peers(doc)`;
- cập nhật `index.touch(done_at=now, stopped=self.stopping_flag, ok=error is None)`.

Pha: `phase_of(session) -> str`, ưu tiên `stopping` > `pen_wait` > `pen_held` > `writing` > `tool` > `thinking` > `starting`.
- `starting`: từ lúc nhận job đến khi agent gửi sự kiện đầu tiên.
- Gửi `phase` mỗi khi giá trị đổi. `since` chỉ đổi khi mã pha đổi.

Listener của bút: `chat.on_pen(key, state)` cập nhật `pen_wait` của session có id nằm trong hàng, rồi gửi `chats` và `phase`.

Sau khi sửa `code.js`, chạy `python3 tools/bump_plugin.py`.

- [ ] **Step 4: Chạy toàn bộ test**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add chat.py chats.py bridge.py plugin/code.js plugin/ui.html tests/
git commit -m "feat(chat): chat states, turn phases, run slots and pen handover"
```

### Task 7: Ghi lại và kiểm tra trên Figma thật

**Files:**
- Modify: `CHANGELOG.md` (`## [Unreleased]`), `docs/CHAT.md` (mục "Live events": `chats`, `phase`, `pen`, `commit-undo`)

- [ ] **Step 1: Ghi CHANGELOG**

Trong `## [Unreleased]`, mục Added:
- Nhiều chat trên một file, mỗi chat một session.
- Cây bút: mỗi file một người ghi. Exec ghi của chat giữ bút cả lượt; 503 "pen busy", 409 `pen: granted`.
- Tối đa 3 chat chạy cùng lúc.
- Sự kiện `chats`, `phase`, `pen`; lệnh `commit-undo`.
- `/status` có `pen`.

Mục Changed: lịch sử chuyển sang `history/<doc>/`, một lần.

- [ ] **Step 2: Kiểm tra trên Figma thật** (cần người dùng Run plugin)

1. Chạy lại bridge: `bash start-bridge.sh`.
2. Nhờ người dùng chạy lại plugin.
3. Trên một file thử:
   - `curl -X POST /chat/new` hai lần;
   - gửi cho hai chat hai việc cùng ghi file;
   - xem `figmosha targets`: cột pen đổi chủ, chat sau nhận 409 `pen: granted` rồi chạy tiếp;
   - trong Figma, một lần ⌘Z lùi đúng một lượt.
4. Ghi kết quả vào mô tả PR.

- [ ] **Step 3: Chạy toàn bộ test**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 4: Commit**

```bash
git add CHANGELOG.md docs/CHAT.md
git commit -m "docs(chat): document chats, pen and phase events"
```

Không phát hành riêng kế hoạch này. Nhánh `feat/chat-management` chỉ vào `master` cùng với kế hoạch 2 (giao diện v4), vì trước đó người dùng chưa thấy gì. Khi vào `master` thì phát hành theo mục "Releasing" của AGENTS.md, bản `x.Y+1.0`.

---

## Sau kế hoạch này

- **Kế hoạch 2: giao diện v4** (spec mục 5–8)
  - Token và chữ Geist.
  - Bảng agent L1–L9, chat T/N, dòng bước, peek, băng, thanh nhỏ, `figma.notify`.
  - Viết sau khi Task 6 xong, vì nó dựa trên sự kiện `chats` và `phase` ở trên.
- **Kế hoạch 3: chế độ và thay đổi** (spec 6.4, 7.3, 9 "Mới cho v4")
  - Chế độ Sửa / Kế hoạch / Hỏi theo chat, effort theo chat.
  - Bắt chat Hỏi lỡ ghi, danh sách thay đổi của lượt, % ngữ cảnh.
