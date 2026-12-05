# Quản lý chat — Kế hoạch 3: chế độ, kế hoạch, thay đổi, ngữ cảnh Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- Mỗi chat có chế độ Sửa / Kế hoạch / Hỏi và mức suy nghĩ Nhanh / Kỹ.
- Bridge chặn ghi khi chế độ không cho ghi.
- Kế hoạch có cổng duyệt.
- Mỗi lượt biết mình đã đổi gì (thẻ thay đổi, chọn trên canvas).
- Header có thước % ngữ cảnh.

**Architecture:**
- Chế độ và mức suy nghĩ lưu trong mục chat của `index.json` (kế hoạch 1, `chats.py`).
- `bridge.exec_handler` hỏi `chat.can_write(doc, agent)` trước khi cho lấy bút.
- Kế hoạch dùng prompt cộng chặn ghi, không dùng `--permission-mode plan` của Claude Code. Cách này chạy được cả với Codex, test được bằng fake claude, và không vướng `--dangerously-skip-permissions`.
- Thay đổi được `plugin/code.js` theo dõi bằng `figma.currentPage.on("nodechange")`. Bridge gán thay đổi cho chat đang chạy exec, rồi gộp vào bản ghi lượt (kế hoạch 2, Task 1).

**Tech Stack:** Python bridge (`chat.py`, `chats.py`, `bridge.py`), Figma plugin API (`plugin/code.js`), `plugin/ui.html`, pytest, Node + jsdom.

**Spec:** `docs/superpowers/specs/2026-12-03-chat-management-design.md`, mục 3 (Chế độ, Mức suy nghĩ), 6.4, 7.3, và 9 phần "Mới cho v4". Thiết kế: M1–M6, N7, T10, G "Changes".

**Cần trước:** kế hoạch 1 và kế hoạch 2 đã xong trên nhánh `feat/chat-management`.

## Global Constraints

- Chế độ: `mode ∈ {"edit", "plan", "ask"}`, mặc định `"edit"`. Chat mới lấy chế độ của chat vừa dùng gần nhất trong file.
- Mức suy nghĩ: `level ∈ {null, "fast", "deep"}`. `null` nghĩa là dùng cài đặt chung hiện có (provider, model, effort).
  - Claude: `fast` = (`sonnet`, `low`), `deep` = (`opus`, `high`).
  - Codex: `fast` = (model mặc định, `low`), `deep` = (model mặc định, `high`). Nếu model không có effort đó thì dùng `_effort_for`.
- `ask`, và `plan` khi chưa được duyệt: exec không `parallel` của chat bị từ chối bằng HTTP 403. Body: `{"ok": false, "read_only": "<mode>", "error": <câu dưới>}`. Không chạy gì, không đụng bút. Câu lỗi, đúng chữ:
  `This chat is in <Ask|Plan> mode: it can only read. Use --parallel to read; ask the designer to switch to Edit to change the file.`
- Khối kế hoạch: ` ```plan `, mỗi dòng một bước, tối đa 12 bước. Agent chỉ được dùng khối này khi ở chế độ Kế hoạch.
- Thẻ thay đổi lưu tối đa 50 mục cho mỗi lượt, UI hiện 6. Bộ đệm tên trong `code.js` tối đa 20 000 node của trang đang mở.
- Gán thay đổi cho exec: các exec đang chạy, hoặc vừa xong trong 1 000 ms (đồng hồ sandbox), tại lúc nhận `nodechange`.
- % ngữ cảnh = `round(100 * (input_tokens + cache_read_input_tokens + cache_creation_input_tokens) / contextWindow)`.
  - Số token lấy từ `message.usage` của sự kiện `assistant` cuối.
  - `contextWindow` lấy từ `modelUsage[*].contextWindow` của sự kiện `result`; mặc định 200 000.
  - Codex: không có `contextWindow` thì không gửi `ctx`, và UI ẩn thước.
- Theo AGENTS.md: bump `PLUGIN_VERSION`; commit kiểu Conventional Commits; CHANGELOG `Unreleased`; test hành vi.

## Review Focus

1. **Đổi chế độ giữa lượt.**
   - Hỏi → Sửa khi đang chạy: lượt hiện tại vẫn chỉ đọc; chế độ mới có hiệu lực từ lượt sau.
   - Sửa → Hỏi khi chat đang giữ bút: bút được giữ đến hết lượt.
   - Test ở Task 1.
2. **Designer tự sửa file trong lúc agent đang chạy exec.**
   - `nodechange` của designer có thể rơi vào cửa sổ 1 s và bị gán cho agent.
   - Chấp nhận sai số này, nhưng không báo chat Hỏi vi phạm nếu không có exec nào của chat Hỏi đang chạy.
   - Test ở Task 4.
3. **Trang khác.** Thay đổi trên trang khác trang đang mở không được theo dõi.
   - Thẻ thay đổi ghi "chỉ tính trang đang mở"; số đếm không sai lệch âm thầm.
   - Test ở Task 4.
4. **Duyệt một kế hoạch cũ** sau khi đã có kế hoạch mới.
   - Chỉ kế hoạch `pending` mới nhất duyệt được. Duyệt cái cũ thì 409, UI làm mờ nó.
   - Test ở Task 3.
5. **Model không phải Claude.**
   - Codex không có usage → không có thước.
   - Codex không có `sonnet` → `fast` dùng model mặc định với effort `low`.
   - Test ở Task 1 và Task 5.

---

### Task 1: Chế độ và mức suy nghĩ theo chat

**Files:**
- Modify: `chats.py`: thêm `mode`, `level` vào mục chat
- Modify: `chat.py`
  - `Session._claude_want` / `_claude_key` (dòng 1027–1033): dùng `level`, và thêm `mode` vào khoá tiến trình;
  - `_argv` (dòng 991): thêm prompt theo chế độ;
  - `_codex_argv` (dòng 1344);
  - xử lý lệnh `chat-mode`.
- Modify: `bridge.py`, ở `_chat_from_plugin`: chuyển `chat-mode`
- Test: `tests/test_chat.py`, `tests/test_providers.py`

**Interfaces:**
- Produces:
  - `chat.set_mode(doc, cid, mode=None, level=...) -> (status, json)`.
  - WS `chat-mode {chat, mode?, level?}`; HTTP `POST /chat/mode {doc, chat, mode?, level?}`.
  - Mỗi mục trong sự kiện `chats` có thêm `mode` và `level`.
  - `Session.turn_mode`: chế độ chốt lúc lượt bắt đầu.
  - `MODE_PROMPT = {"edit": "", "plan": <A>, "ask": <B>}`, nối vào cuối `SYSTEM_PROMPT`. Hai câu, đúng chữ:
    - A: `Plan mode: read the file (figmosha.py with --parallel) but do not change it. End your reply with a numbered plan in a fenced plan block, one step per line. The designer approves it before you change anything.`
    - B: `Ask mode: read only. Use figmosha.py with --parallel; never change the file. Answer the designer's question.`

- [ ] **Step 1: Viết test hỏng**

```python
def test_new_chat_is_edit_and_follows_the_last_mode(chat_env):   # first chat mode == "edit"; set c1 to "ask"; chat-new -> mode == "ask"
def test_level_picks_model_and_effort(chat_env):                 # level "fast" -> fake claude argv has --model sonnet --effort low; "deep" -> opus/high; None -> settings()
def test_mode_change_restarts_claude_with_the_mode_prompt(chat_env):  # set "ask" -> next turn starts a new process whose --append-system-prompt contains "Ask mode"
def test_mode_change_mid_turn_waits_for_the_next_turn(chat_env): # busy turn started in "ask"; set "edit" -> Session.turn_mode stays "ask" until the turn ends
def test_bad_mode_is_refused(chat_env):                          # chat-mode {"mode": "yolo"} -> 400
# test_providers.py
def test_codex_fast_uses_the_default_model_low(chat_env): ...
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_chat.py -k "mode or level" tests/test_providers.py -k fast`
Expected: FAIL

- [ ] **Step 3: Lưu và dùng `mode`, `level`**

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add chats.py chat.py bridge.py tests/
git commit -m "feat(chat): per-chat mode and thinking level"
```

### Task 2: Bridge chặn ghi theo chế độ

**Files:**
- Modify: `bridge.py`, trong `exec_handler`, trước bước lấy bút (kế hoạch 1, Task 2)
- Modify: `chat.py`, thêm `can_write`
- Test: `tests/test_queue.py`

**Interfaces:**
- Consumes: `Session.turn_mode`, `plan_ok` (Task 3; trước Task 3 coi như `False`).
- Produces: `chat.can_write(doc: str, agent: str | None) -> tuple[bool, str | None]`.
  - Trả `(True, None)` khi agent không phải `chat:<id>` của file này, hoặc khi chế độ cho ghi.
  - Trả `(False, "ask" | "plan")` khi không cho ghi.

- [ ] **Step 1: Viết test hỏng**

```python
def test_ask_chat_cannot_write():          # chat in ask mode posts a non-parallel exec -> 403, body["read_only"] == "ask", plugin got nothing, pen untouched
def test_ask_chat_can_read_in_parallel():  # same chat, parallel=True -> 200
def test_plan_chat_cannot_write_before_approval():  # mode plan, not approved -> 403 read_only == "plan"
def test_terminal_is_not_affected_by_chat_modes():   # agent "designer" -> 200
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_queue.py -k "ask or plan or modes"`
Expected: FAIL

- [ ] **Step 3: Viết `can_write` và chặn trong `exec_handler`**

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add bridge.py chat.py tests/test_queue.py
git commit -m "feat(bridge): Ask and unapproved Plan chats can only read"
```

### Task 3: Khối kế hoạch và cổng duyệt

**Files:**
- Modify: `chat.py`
  - `BLOCK_RE` và `parse_reply` (dòng 293–308): nhận khối `plan`;
  - `_on_event`: lưu `plan`;
  - lệnh `chat-plan`.
- Modify: `bridge.py`, ở `_chat_from_plugin`
- Test: `tests/test_chat.py`

**Interfaces:**
- Produces:
  - `parse_reply(text) -> (clean, actions, questions, plan)`. Thêm phần tử thứ tư; sửa mọi chỗ gọi.
  - Tin `claude` có kế hoạch được lưu với `plan: [str]` và `plan_state: "pending"`.
  - Một kế hoạch `pending` mới làm mọi kế hoạch `pending` cũ của chat thành `"replaced"`.
  - WS `chat-plan {chat, msg, action: "approve" | "redo"}`, và `POST /chat/plan`:
    - `approve`:
      - đặt `plan_state = "approved"`;
      - gửi tin `me` có text `tr("plan_go")` ("Duyệt kế hoạch. Làm theo kế hoạch."), kèm `plan_of: msg`;
      - lượt đó có `Session.plan_ok = True` cho đến khi lượt kết thúc.
    - `redo`: gửi tin `me` có text `tr("plan_redo")` ("Viết lại kế hoạch khác.").
    - Góp ý là gửi tin thường khi đang có kế hoạch `pending`. Kế hoạch đó thành `"replaced"`.
  - Duyệt một kế hoạch không phải `pending` mới nhất: 409 `{"ok": false, "error": "plan is not pending"}`.
  - Bản ghi lượt (kế hoạch 2, Task 1) có thêm bước `{"k": "plan", "text": "<N> bước · đã duyệt"}` ở lượt đã duyệt.
  - **Tiến độ theo bước (M4).**
    - Tin `plan_go` gửi cho agent kèm câu: `Before you start step i, write a line "▸ i/N" on its own.`
    - `_on_event` bắt dòng `^▸ (\d+)/(\d+)$` trong text của `assistant`, bỏ dòng đó khỏi text hiển thị, rồi gửi sự kiện `phase` (kế hoạch 1) có thêm `step: [i, N]`.
    - Agent không ghi dòng này thì không có `step`. UI vẫn chạy bình thường, chỉ thiếu "Bước i/N".

- [ ] **Step 1: Viết test hỏng**

```python
def test_plan_block_is_taken_out_of_the_reply():   # parse_reply("Ok\n```plan\nA\nB\n```") -> clean "Ok", plan ["A","B"]
def test_plan_is_capped_at_12_steps(): ...
def test_approve_lets_that_turn_write(chat_env):   # plan chat, fake claude replies with a plan; chat-plan approve -> new "me" message plan_of; during that turn can_write is True; after it, False again
def test_feedback_replaces_the_pending_plan(chat_env):  # send text while pending -> old plan_state "replaced"
def test_old_plan_cannot_be_approved(chat_env):    # two plans; approve the first -> 409
def test_step_marker_becomes_phase_step(chat_env): # approved turn, fake claude writes "▸ 2/3" -> phase event step == [2, 3]; the line is not in the saved reply
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_chat.py -k plan`
Expected: FAIL

- [ ] **Step 3: Viết khối kế hoạch và cổng duyệt**

Thêm `plan_go` và `plan_redo` vào `TEXTS` (uk, en, vi).

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add chat.py bridge.py tests/test_chat.py
git commit -m "feat(chat): plan blocks and the approve / redo gate"
```

### Task 4: Theo dõi thay đổi, gán cho chat, phát hiện chat Hỏi ghi file

**Files:**
- Modify: `plugin/code.js`
  - đường chạy exec (từ dòng 897): giữ tập `RUNNING` và danh sách `ENDED` (id, thời điểm xong);
  - `figma.currentPage.on("nodechange")` và `figma.on("currentpagechange")` để gắn lại listener;
  - lệnh `snap`, `select`.
- Modify: `plugin/ui.html`: chuyển tiếp `changes` lên bridge; chuyển `snap` / `select` xuống code.js, như `abort`
- Modify: `bridge.py`
  - `PENDING[rid]` lưu thêm `agent` và `parallel`;
  - nhận tin `changes` từ plugin;
  - exec của chat lần đầu sau khi lấy bút thì gửi thêm `snap: true`.
- Modify: `chat.py`
  - `Session.changes` cho lượt đang chạy;
  - bản ghi lượt thêm `changes` và bước `edit`;
  - xử lý vi phạm chế độ Hỏi.
- Test: `tests/chat_ui.test.js` (code.js), `tests/test_chat.py`, `tests/test_queue.py`

**Interfaces:**
- **code.js → UI → bridge:** `{type: "changes", rids: [rid], items: [{id, kind, from, to, props}]}`.
  - `kind` là `rename`, `create`, `delete` hoặc `edit`.
  - `rids`: các exec đang chạy hoặc vừa xong trong 1 000 ms.
  - `from` là tên cũ, lấy từ bộ đệm tên.
  - `props` chỉ có với `edit`: danh sách thuộc tính đổi, ví dụ `["fills"]`.
- **Bridge → code.js:**
  - Field `snap: true` trong tin `exec`: dựng lại bộ đệm `{id: name}` của trang đang mở, tối đa 20 000 node, trước khi chạy code.
  - `{type: "select", ids}`: chọn các node còn tồn tại trên canvas và `scrollAndZoomIntoView`; trả `{type: "selected", n}`.
- **Gán thay đổi** (`bridge` → `chat.on_changes(doc, agent, items)`):
  - trong `rids`, chọn exec không `parallel` của một agent `chat:<id>`, và cộng `items` vào lượt đang chạy của chat đó;
  - không có exec như vậy thì bỏ qua.
- **Vi phạm:** trong `rids` không có exec ghi, nhưng có exec `parallel` của một chat đang ở `ask`, hoặc ở `plan` chưa duyệt.
  - `chat.violation(doc, cid, n)` dừng lượt đó.
  - Thêm tin `system` với `kind: "read_only_wrote"`, `n`, và `mode`.
- **Bản ghi lượt:**
  - `changes: {"n": int, "items": [≤ 50], "page_only": true}`;
  - bước `{"k": "edit", "text": "<tóm tắt>", "n": int}`.
  - Tóm tắt: tối đa 2 tiền tố tên chung, ví dụ `Settings/Row/* · Section/*`. Không tìm được tiền tố thì dùng "N layer".

- [ ] **Step 1: Viết test hỏng**

```js
// chat_ui.test.js (code.js with the fake figma; extend it with currentPage.on("nodechange") and a node store)
check("snap caches names", (await exec({ snap: true, code: "return 1" }), cacheSize()), 3);
check("rename reports old and new name", lastPosted("changes").items[0], { id: "1:2", kind: "rename", from: "Frame 12", to: "Settings/Row/Toggle" });
check("change during an exec carries its id", lastPosted("changes").rids, ["r1"]);
check("change 2s after the exec has no rid", (fireAfter(2000), lastPosted("changes").rids), []);
check("select picks the live nodes", (await msg({ type: "select", ids: ["1:2", "9:9"] }), figma.currentPage.selection.length), 1);
```

```python
# test_chat.py
def test_turn_record_counts_the_changes(chat_env):       # plugin sends changes for the chat's exec rid -> turn record changes.n == 3, step "edit" n == 3
def test_changes_from_the_designer_are_ignored(chat_env):  # changes with rids [] -> no change counted
def test_ask_chat_that_writes_is_stopped(chat_env):      # ask chat runs a parallel exec; changes arrive with its rid -> turn stopped, system kind "read_only_wrote"
def test_no_violation_without_an_ask_exec(chat_env):     # same changes, no ask exec running -> nothing
# test_queue.py
def test_first_write_after_the_pen_sends_snap():         # first non-parallel exec of a chat after acquire has "snap": true, the next has not
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q -k "changes or snap or violation or ask_chat" && node tests/chat_ui.test.js`
Expected: FAIL

- [ ] **Step 3: Viết phần theo dõi, chuyển tiếp, gán thay đổi và phát hiện vi phạm**

- `nodechange` không cần `loadAllPagesAsync`, nên hợp với chế độ `dynamic-page`.
- Khi đổi trang, gắn lại listener và xoá bộ đệm tên. Mục không có tên cũ thì `from = null`.
- Chạy `python3 tools/bump_plugin.py`.

- [ ] **Step 4: Chạy toàn bộ test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add plugin/ bridge.py chat.py tests/
git commit -m "feat(chat): track each turn's changes and catch read-only chats that write"
```

### Task 5: % ngữ cảnh

**Files:**
- Modify: `chat.py`, ở `_on_event`: `assistant` usage, `result` modelUsage; và `_on_codex_event`
- Modify: `chats.py`: mục chat có `ctx`
- Modify: `tests/fake_claude.py`: gửi `usage` và `modelUsage`
- Test: `tests/test_chat.py`, `tests/test_providers.py`

**Interfaces:**
- Produces:
  - mục chat trong `chats`: `ctx: int | null` (0–100);
  - `history` của chat: `ctx`;
  - sự kiện `{"kind": "ctx", "pct": int}` theo chat, mỗi khi giá trị đổi.

- [ ] **Step 1: Viết test hỏng**

```python
def test_context_percent_from_usage(chat_env):   # usage input 20000 + cache_read 4000 + cache_creation 0, contextWindow 200000 -> ctx == 12
def test_context_window_defaults_to_200k(chat_env): ...
def test_codex_has_no_context_meter(chat_env): ...   # in test_providers.py: ctx stays None
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q -k context`
Expected: FAIL

- [ ] **Step 3: Tính và gửi `ctx`**

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add chat.py chats.py tests/
git commit -m "feat(chat): context use per chat"
```

### Task 6: Giao diện chế độ, kế hoạch, thay đổi, thước

**Files:**
- Modify: `plugin/ui.html`: `#gMode` (kế hoạch 2, Task 6), `#gMeter` (kế hoạch 2, Task 5), CSS và JS mới
- Test: `tests/chats_dom.test.js`

**Interfaces:**
- Consumes: `mode`, `level`, `ctx` của mục chat; tin có `plan` / `plan_state`; tin `system` kind `read_only_wrote`; bản ghi lượt có `changes`; `{type: "selected", n}`.
- Produces: gửi `chat-mode`, `chat-plan`; gửi `{type: "select", ids}` xuống code.js qua `parent.postMessage`.

**Menu chế độ (M1):**
- Bấm `#gMode` ("Sửa ⌄", "Kế hoạch ⌄" hoặc "Hỏi ⌄") mở popover, gồm:
  - mục "Chế độ" với ba mục, mỗi mục có dòng phụ đúng như thiết kế;
  - đường kẻ;
  - mục "Mức suy nghĩ" với Nhanh (dòng phụ "Sonnet · effort thấp") và Kỹ (dòng phụ "Opus · nghĩ lâu hơn"). Dòng phụ đổi theo provider: với Codex, ghi tên model mặc định cộng effort;
  - dòng mono "⇧Tab đổi chế độ".
- ⇧Tab trong ô nhập đổi vòng Sửa → Kế hoạch → Hỏi.
- Chế độ đang chạy khác chế độ vừa chọn thì hiện ghi chú xám "chế độ mới áp dụng từ lượt sau".

**Kế hoạch:**
- **M2:** tin `plan_state = "pending"` vẽ `g / Plan gate`:
  - dòng đầu "◆ Kế hoạch · chờ bạn duyệt";
  - danh sách đánh số;
  - các nút Duyệt (`--primary`), Góp ý (focus ô nhập, placeholder "Góp ý cho kế hoạch…"), Viết lại.
- **M3:** `replaced` thu thành một dòng bước "Kế hoạch vN · M bước `[thay]`".
- **M4:** `approved` thu thành dòng ◆ "Kế hoạch N bước · bạn đã duyệt". Bấm thì mở lại danh sách.
  - Khi `phase` có `step`, dòng shimmer và trạng thái header ghi "Bước i/N · <động từ>". `ChatsCore.livePhase` nhận thêm `step`.
- Header khi kế hoạch chờ: `needs` "kế hoạch · chờ bạn duyệt".
- `ChatsCore.headStatus` thêm trường hợp này. Trạng thái chat có kế hoạch `pending` là `needs_you`: sửa `chats.state_of` trong `chats.py`, thêm test.

**M5 (Hỏi chạy song song):**
- Chat ở chế độ `ask`, đang chạy, trong khi bút ở chat khác: hiện ghi chú xám "<holder> đang giữ bút · chat này chỉ đọc nên chạy luôn" ở đầu lượt.
- Header: "chế độ Hỏi · không cần bút".

**N7 (chat Hỏi lỡ ghi):**
- `read_only_wrote` vẽ bước ✕ "Dừng · chế độ Hỏi không được sửa file `[lỗi]`".
- Ghi chú đỏ "chat chế độ Hỏi vừa sửa file (N thay đổi) · đã dừng lượt · ⌘Z để hoàn tác".
- Nút "Cho phép sửa" gửi `chat-mode {mode: "edit"}`.

**Thẻ thay đổi (T10):**
- Lượt có `changes.n > 0` vẽ:
  - bước `edit`: "✓ Sửa <tóm tắt> +N";
  - `g / Changes`: tiêu đề "<trang> · N layer +a −b"; tối đa 6 cặp `rename` (dòng cũ `--diff-del`, dòng mới `--diff-add`, Geist Mono 12); mục `create` / `delete` / `edit` một dòng; "… M nữa"; dòng mono "chỉ tính trang đang mở"; nút "Chọn trên canvas".
- Chip "Xem thay đổi N" trên composer cuộn tới thẻ.
- "Chọn trên canvas" gửi `select` với id của các mục. Khi nhận `selected n < tổng` thì toast "N/M layer còn trên trang".

**Thước:** `#gMeter` hiện khi `ctx != null`. Gồm thanh 10 px chia 10 ô cộng "12%" Geist Mono 11. Ô thứ 9–10 tô `--warn` khi `ctx ≥ 80`.

- [ ] **Step 1: Viết test hỏng**

```js
check("shift+tab cycles the mode", (press(w, "Tab", { shiftKey: true }), lastSent("chat-mode").mode), "plan");
check("mode menu lists three modes and two levels", menuItems(w).length, 5);
check("pending plan shows the gate", $(w, ".plan-gate") != null, true);
check("approve sends chat-plan", (click($(w, ".plan-gate [data-act=approve]")), lastSent("chat-plan").action), "approve");
check("replaced plan folds to one line", $(w, ".plan-gate") == null && stepTexts(w).some((s) => s.includes("[thay]")), true);
check("read_only_wrote shows Allow editing", $(w, "[data-act=allow-edit]") != null, true);
check("changes card shows six pairs", $$(w, ".chg-pair").length, 6);
check("select on canvas posts the ids", (click($(w, "[data-act=select]")), lastPosted("select").ids.length), 9);
check("meter hidden without ctx", $(w, "#gMeter").hidden, true);
check("meter warns at 80%", meterTone(w, 85), "warn");
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `node tests/chats_dom.test.js`
Expected: FAIL

- [ ] **Step 3: Viết giao diện chế độ, kế hoạch, thay đổi và thước**

Chạy `python3 tools/bump_plugin.py`.

- [ ] **Step 4: Chạy toàn bộ test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add plugin/ chats.py tests/
git commit -m "feat(plugin): mode menu, plan gate, changes card and context meter"
```

### Task 7: Tài liệu, kiểm tra thật, phát hành

**Files:**
- Modify:
  - `docs/CHAT.md`: chế độ, kế hoạch, thay đổi, `ctx`;
  - `AGENTS.md`: 403 `read_only`;
  - `CHANGELOG.md`;
  - spec:
    - mục 9: thay "`plan` chạy với permission mode plan của Claude Code" bằng "Kế hoạch dùng prompt cộng chặn ghi ở bridge (chạy cả với Codex)";
    - mục 6.4 (N7): nút [Hoàn tác] thành ghi chú "⌘Z để hoàn tác" (plugin API không có undo, như kế hoạch 2);
    - mục 6.4 và 9: `documentchange` thành `nodechange` của trang đang mở (không cần `loadAllPagesAsync`);
    - mục 11: đóng hai câu hỏi mở. Codex không có thước. Thay đổi gắn với exec qua `rids` trong cửa sổ 1 s;
  - `bridge.py` (`VERSION`).

- [ ] **Step 1: Kiểm tra trên Figma thật** (cần người dùng chạy lại plugin)

1. Chat Kế hoạch: đưa kế hoạch → Duyệt → đổi tên 48 layer → thẻ thay đổi đúng tên cũ/mới → "Chọn trên canvas" chọn đúng.
2. Chat Hỏi chạy trong khi chat khác giữ bút.
3. Thước % có số.
4. Ghi kết quả vào PR.

- [ ] **Step 2: Ghi tài liệu**

- [ ] **Step 3: Chạy toàn bộ test**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 4: Phát hành** (chỉ khi người dùng bảo)

- Bản minor, theo "Releasing" của AGENTS.md.
- Nếu kế hoạch 2 và kế hoạch 3 vào `master` cùng một PR thì gộp làm một bản phát hành.

- [ ] **Step 5: Commit tài liệu**

```bash
git add docs/ AGENTS.md CHANGELOG.md
git commit -m "docs(chat): modes, plans, changes and context use"
```
