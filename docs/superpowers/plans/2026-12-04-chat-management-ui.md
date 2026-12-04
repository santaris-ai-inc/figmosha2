# Quản lý chat — Kế hoạch 2: giao diện v4 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cửa sổ plugin thành giao diện v4 của spec:
- bảng agent của file (L1–L9);
- chat với dòng bước mono (T1–T12);
- thẻ, ghi chú, peek và băng (N1–N12);
- thanh nhỏ và `figma.notify`;
- chế độ tối.

**Architecture:**
- Phần thuần (nhóm chat, câu tóm tắt, mô hình dòng bước, thanh nhỏ, đồng hồ) nằm trong một script mới `<script id="chats-core">` của `plugin/ui.html`, tách như `chat-core` hiện có và test bằng Node.
- Phần DOM dựng lại `#chat` thành hai màn, `list` và `thread`, trong cùng `section#chat`, test bằng jsdom.
- Bridge thêm ba thứ:
  - bản ghi lượt (`from: "turn"`), để bước còn lại sau khi lượt xong;
  - `kind` cho tin lỗi;
  - route phục vụ font Geist.

**Tech Stack:** HTML/CSS/JS thuần trong `plugin/ui.html`, Figma plugin API (`plugin/code.js`), Python bridge (`chat.py`, `bridge.py`), Node + jsdom cho test.

**Spec:** `docs/superpowers/specs/2026-12-03-chat-management-design.md`. Kế hoạch này làm mục 4.4, 5, 6.1–6.3, 7.1, 7.2 và 8. Thiết kế Figma: <https://www.figma.com/design/ifzK9VG9TYXWM9jLLMyTKI?node-id=8-151>, mã màn trùng tên khung.

**Cần trước:** Kế hoạch 1 (`2026-12-04-chat-management-core.md`) đã xong trên nhánh `feat/chat-management`, gồm các sự kiện `chats`, `phase`, `pen` và các lệnh `chat-*`.

## Global Constraints

- Màu chỉ đi qua `var(--token)`. Token mới nằm trong `:root` và `:root.dark` của `plugin/ui.html`, đúng giá trị spec 5.1. `tests/colors_lint.test.js` phải qua.
- Chữ:
  - `--font-ui: "Geist", system-ui, -apple-system, sans-serif`;
  - `--font-mono: "Geist Mono", ui-monospace, "SF Mono", Menlo, monospace`;
  - cỡ chữ theo bảng spec 5.2.
- Kích thước theo spec 5.2: cửa sổ 380×560; thanh nhỏ 220×28; dòng agent cao 52; dòng bước cao 24; nút cao 30; nút gửi 32.
- Bo góc theo spec 5.2: 8, 10, 12, 14 và tròn.
- Chuyển động theo bảng spec 8. Với `prefers-reduced-motion: reduce`: không shimmer, ký hiệu ⠇ thành `·` tĩnh.
- Mọi chữ hiển thị nằm trong `I18N` (uk, en, vi).
  - Câu tiếng Việt lấy đúng từ spec và thiết kế.
  - Câu uk và en do người làm dịch, cùng nghĩa, cùng độ ngắn.
  - Test so chữ bằng `tr(...)`, không chép chuỗi.
- Không modal. Chờ, lỗi và hỏi đều nằm trong thread, trong băng, hoặc trong peek.
- Ký hiệu trạng thái: `◷` cần bạn/chờ, `✕` lỗi, `⠇` đang chạy, `✓` xong, `■` dừng, `·` rảnh, `❯` agent ngoài, `◆` suy nghĩ hoặc mốc.
- Sửa `plugin/code.js` hoặc `plugin/ui.html` thì bump `PLUGIN_VERSION`. Commit kiểu Conventional Commits, không trailer.

## Review Focus

1. **Sự kiện của chat khác lẫn vào thread đang xem.**
   - Lỗi xảy ra khi đang xem chat A và chat B đẩy `message`/`delta`.
   - Thread A không được đổi; B chỉ đổi dòng của nó trong danh sách và có thể bật peek.
   - Test ở Task 5.
2. **Mất kết nối rồi nối lại giữa lượt.**
   - Danh sách và thread phải lấy lại trạng thái từ `chat-list` và `chat-load`.
   - Không còn ⠇ kẹt, không còn băng đỏ sau khi đã nối lại.
   - Test ở Task 4.
3. **Tên chat hoặc câu hỏi rất dài, có emoji, hoặc chứa HTML.**
   - Cắt bằng `…` trên một dòng; không vỡ layout; không chèn HTML (escape).
   - Test ở Task 4.
4. **Chat bị xoá ở tab khác trong lúc đang mở.**
   - Màn thread quay về danh sách kèm toast. Không gửi tin vào một chat không còn.
   - Test ở Task 5.
5. **Phím số 1–4 khi đang gõ trong ô nhập.**
   - Phím số trả lời chỉ chạy khi focus không ở trong ô nhập hoặc textarea.
   - Gõ "1" vào ô nhập không được chọn phương án.
   - Test ở Task 6.

---

### Task 1: Bridge: bản ghi lượt, loại lỗi, phục vụ font

**Files:**
- Modify: `chat.py`
  - `Session._run` (dòng 1268–1300): ghi bản ghi lượt;
  - `_on_event` và `_on_system`: thu thập bước;
  - `error_text` (dòng 344–352) và các chỗ gọi `add("system", ..., error=True)`: thêm `kind`.
- Modify: `bridge.py`, trong `build_app`: route `GET /fonts/{name}`
- Create: `fonts/Geist-Variable.woff2`, `fonts/GeistMono-Variable.woff2`, `fonts/OFL.txt`
  - Lấy từ gói npm `geist`: chạy `npm pack geist`, mở gói, tìm file `*-Variable.woff2` của sans và mono.
  - Giấy phép OFL; chép kèm `OFL.txt`.
- Test: `tests/test_chat.py`, `tests/test_bridge.py`

**Interfaces:**
- Produces:
  - **Bản ghi lượt.** Cuối mỗi lượt có chạy agent, thêm một tin `{"from": "turn", "text": "", ...}`:
    - `steps: [{"k": "thought"|"done"|"pen"|"error"|"stopped", "text": str, "ms": int}]`, tối đa 40 bước;
    - `ms: int`: thời gian cả lượt;
    - `end: "done"|"stopped"|"error"`.
  - Quy tắc dựng bước:
    - Khoảng nghĩ trước tool đầu tiên dài ≥ 1 s → một bước `thought`, text rỗng.
    - Mỗi `activity` → `done`, `ms` = thời gian tới activity kế tiếp.
    - Chờ bút → `pen`, text là label người giữ trước, `ms` = thời gian chờ.
    - Lỗi → `error`, text là dòng đầu của lỗi.
    - Dừng → `stopped`, text rỗng.
  - **Tin lỗi** `system` có `"kind"`, một trong:
    - mã có sẵn trong `ERRORS`: `authentication_failed`, `rate_limit`, `overloaded`… (giữ nguyên tên);
    - `died`, `lost`, `no_claude`, `no_start`, `broken`, `no_provider`.
    - Lỗi `rate_limit` có thêm `"until": "HH:MM"` khi câu lỗi khớp `resets?\s+(?:at\s+)?(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)`; đổi sang giờ 24.
    - Tin "lost" (không lỗi) có `kind: "lost"`.
  - **Route** `GET /fonts/{name}`:
    - Chỉ cho tên trong `fonts/` khớp `^[A-Za-z-]+\.woff2$`.
    - Trả `font/woff2`, `Cache-Control: max-age=31536000`, `Access-Control-Allow-Origin: *`.
    - Không qua guard, vì đây là tài nguyên tĩnh, chỉ đọc.

- [ ] **Step 1: Viết test hỏng**

```python
# test_chat.py
def test_turn_record_lists_the_steps(chat_env):     # fake claude: 2 tool_use then text -> last message from "turn", steps k == ["done","done"], end == "done", ms >= 0
def test_turn_record_after_stop(chat_env):           # stop mid-turn -> turn record end == "stopped", last step k == "stopped"
def test_error_messages_carry_their_kind(chat_env):  # fake claude result is_error "Claude AI usage limit reached|resets 2pm" -> system msg kind == "rate_limit", until == "14:00"
def test_crash_message_kind_is_died(chat_env):       # fake claude exits 1 -> system msg kind == "died"
# test_bridge.py
def test_fonts_are_served_to_the_plugin():           # GET /fonts/Geist-Variable.woff2 -> 200, content-type font/woff2, body starts with b"wOF2"
def test_fonts_route_refuses_other_paths():          # /fonts/..%2Fbridge.py and /fonts/x.ttf -> 404
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_chat.py -k "turn_record or kind" tests/test_bridge.py -k fonts`
Expected: FAIL

- [ ] **Step 3: Viết bản ghi lượt, `kind` và route font**

- Bản ghi lượt dùng chung đồng hồ với sự kiện `phase` của kế hoạch 1, Task 6.
- `ChatCore.reduce` hiện bỏ qua tin `from` lạ. Kiểm tra lại: `rowHtml` không được vẽ tin `turn` như tin thường. Đến Task 5 mới vẽ nó.

- [ ] **Step 4: Chạy test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add chat.py bridge.py fonts/ tests/test_chat.py tests/test_bridge.py
git commit -m "feat(chat): keep each turn's steps, tag errors, serve the Geist fonts"
```

### Task 2: Token, chữ và `ChatsCore`

**Files:**
- Modify: `plugin/ui.html`
  - `:root` / `:root.dark` (dòng 67–95): token mới;
  - `@font-face` hai font từ `http://localhost:8787/fonts/…`;
  - script mới `<script id="chats-core">`, đặt ngay sau `chat-core`.
- Test: `tests/chat_ui.test.js`, thêm mục "3. ChatsCore"; `tests/colors_lint.test.js` phải qua.

**Interfaces:**
- Produces:
  - **Token**, đúng bảng spec 5.1 (Light / Dark):
    - `--g-surface`, `--g-line`, `--pill`, `--primary`, `--on-primary`;
    - `--diff-add`, `--diff-add-text`, `--diff-del`, `--diff-del-text`;
    - `--warn-soft`, `--warn-text`, `--err-soft`, `--err-text`, `--ok-text`, `--violet-soft`, `--violet-text`, nếu chưa có.
    - Thiếu giá trị nào thì lấy từ biến "Figmosha v2" trong file Figma.
  - **`window.ChatsCore`**, hàm thuần, không đụng DOM:
    - `GROUPS = ["needs_you", "error", "working", "queued_slot", "done", "earlier"]`. Trong đó `working` = `holding` + `running` + `queued_pen`; `done` = `done_unseen`; `earlier` = `stopped` + `idle`.
    - `group(chats) -> [{key, items}]`:
      - bỏ nhóm rỗng;
      - trong nhóm xếp theo ưu tiên spec 4.1, rồi theo `updated` giảm dần.
    - `glyph(state) -> {ch, tone}`: tone là `warn`, `err`, `text`, `ok`, `muted` hoặc `faint`.
    - `summary(chats, tr) -> string`, ví dụ "7 chat · 2 đang làm · 1 cần bạn". Bỏ phần bằng 0, trừ tổng.
    - `clock(ms) -> string`: `"[12s]"`, `"[1m05]"`.
    - `usual(turns) -> ms`: trung vị `ms` của tối đa 10 bản ghi lượt gần nhất kết thúc `done`; không có thì `120000`.
    - `isLong(sinceMs, nowMs, usualMs) -> bool`: `now - since > 2 * max(usual, 60000)`.
    - `stepLine(step) -> {lead, verb, object, right, tone}`:
      - `verb` = từ đầu của text, `object` = phần còn lại;
      - `lead` và `tone` theo `k`/`phase`;
      - `right` = `clock(ms)` hoặc `[xong]`.
    - `livePhase(phase, nowMs, usualMs) -> stepLine`: cho dòng đang chạy; `long` khi `isLong`.
    - `mini(chats, conn) -> {ch, tone, text}`:
      - thứ tự cần bạn > lỗi > đang làm > xong > còn lại;
      - `conn` là `"ok"|"connecting"|"outdated"|"offline"`, và `connecting`/`outdated`/`offline` thắng khi không có ai cần bạn.
    - `headStatus(chat, tr) -> {text, tone}`: chữ trạng thái mono ở header chat.

- [ ] **Step 1: Viết test hỏng trong `tests/chat_ui.test.js`** (mục 3, đọc `chats-core` như cách đọc `chat-core`)

```js
check("group order", ChatsCore.group(SAMPLE).map((g) => g.key), ["needs_you", "error", "working", "done", "earlier"]);
check("working keeps pen holder first", ChatsCore.group([run, hold, qpen])[0].items.map((c) => c.id), ["hold", "run", "qpen"]);
check("summary skips zeros", ChatsCore.summary([idle, idle], tr), tr("sum_chats", { n: 2 }));
check("clock under a minute", ChatsCore.clock(12000), "[12s]");
check("clock over a minute", ChatsCore.clock(65000), "[1m05]");
check("usual is the median of done turns", ChatsCore.usual([t(10e3), t(30e3), t(20e3), stopped(1e6)]), 20000);
check("long after twice the usual", ChatsCore.isLong(0, 130001, 20000), true);  // floor 60s -> 120s
check("step splits verb and object", ChatsCore.stepLine({ k: "done", text: "Read naming rules", ms: 0 }).verb, "Read");
check("mini: needs beats error", ChatsCore.mini([needs, err], "ok").ch, "◷");
check("mini: offline when nobody needs you", ChatsCore.mini([run], "offline").ch, "✕");
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `node tests/chat_ui.test.js`
Expected: FAIL (`ChatsCore` is not defined)

- [ ] **Step 3: Viết token, `@font-face` và `ChatsCore`**

Thêm các khoá `I18N` mới cho `summary` và `headStatus` (uk, en, vi).

- [ ] **Step 4: Chạy test, phải qua**

Run: `node tests/chat_ui.test.js && node tests/colors_lint.test.js`
Expected: không có dòng `FAIL`.

- [ ] **Step 5: Commit**

```bash
python3 tools/bump_plugin.py
git add plugin/ tests/chat_ui.test.js
git commit -m "feat(plugin): v4 tokens, Geist type and ChatsCore"
```

### Task 3: Khung hai màn và điều hướng

**Files:**
- Modify: `plugin/ui.html`, ở `section#chat` (dòng 477–499), `setMode` (dòng 1554) và `chatEvent` (dòng 1288)
- Create: `tests/chats_dom.test.js`. Đây là khu vực mới: bảng agent và các màn v4. Dùng lại harness `open()` của `chat_dom.test.js` bằng cách chép phần harness vào; không import chéo.
- Test: `tests/chats_dom.test.js`

**Interfaces:**
- Consumes: sự kiện `chats` và `history` có `chat`, các lệnh `chat-list`, `chat-load {chat}`, `chat-new` (kế hoạch 1, Task 5–6).
- Produces:
  - Trạng thái UI:
    - `view: "list"|"thread"`;
    - `openId: string|null`;
    - `chats: []`, lấy từ sự kiện `chats` gần nhất;
    - `pen`.
  - `showList()`: gửi `chat-list`.
  - `openChat(id)`: gửi `chat-load {chat: id}` và `chat-seen {chat: id}`; `view = "thread"`.
  - `newChat()`: gửi `chat-new`; khi sự kiện `opened` tới thì mở chat đó.
  - `chatEvent(ev, chatId)`:
    - sự kiện có `chat !== openId` chỉ cập nhật danh sách, không đụng `chat` (state của thread);
    - sự kiện `chats` cập nhật `chats` và `pen` rồi vẽ lại màn đang hiện.
  - Mở plugin: file chưa có chat nào thì vào `list` (L3). File có chat thì vào `list`, trừ khi plugin mở lại trong vòng 10 phút từ lần đóng ở `thread`; khi đó mở lại đúng chat đó. Lưu bằng `clientStorage` qua `code.js` như các setting khác.

- [ ] **Step 1: Viết test hỏng trong `tests/chats_dom.test.js`**

```js
check("opens on the list", view(w), "list");
check("asks the bridge for the list", sent.some((m) => m.type === "chat-list"), true);
click(row(w, "c1aaaaaaa")); check("row opens its chat", lastSent("chat-load").chat, "c1aaaaaaa");
check("opening marks it seen", lastSent("chat-seen").chat, "c1aaaaaaa");
click($(w, "#gBack")); check("back returns to the list", view(w), "list");
push({ kind: "message", message: msg("B says hi") }, "c2bbbbbbb");   // while c1 is open
check("other chat's message does not enter the open thread", threadText(w).includes("B says hi"), false);
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `node tests/chats_dom.test.js`
Expected: FAIL

- [ ] **Step 3: Dựng hai màn trong `section#chat`**

```
#gList    header (#gFile, #gSum, #gSearchBtn, #gNew), #gBand, #gSearch, #gGroups, composer (dispatch)
#gThread  header (#gBack, #gTitle, #gStatus, #gMeter, #gMore), #gBand, #cMsgs, #gPeek, composer
```

- Composer dùng chung một `form#cCompose`, di chuyển giữa hai màn như cách `dockCompose` hiện làm với welcome.
- Bỏ cách "một chat" cũ: `chatLoad()` không còn tự tải chat khi mở plugin.

- [ ] **Step 4: Chạy test, phải qua**

Run: `node tests/chats_dom.test.js && node tests/chat_dom.test.js`
Expected: không có `FAIL`. Test cũ trong `chat_dom.test.js` dựa trên "mở là thấy thread" phải đổi: harness `open()` gửi sẵn `chats` có một chat, rồi mở chat đó. Sửa harness, không sửa từng test.

- [ ] **Step 5: Commit**

```bash
python3 tools/bump_plugin.py
git add plugin/ tests/chats_dom.test.js tests/chat_dom.test.js
git commit -m "feat(plugin): list and thread views for many chats"
```

### Task 4: Màn danh sách (L1–L9)

**Files:**
- Modify: `plugin/ui.html`: CSS và JS cho `#gList`
- Test: `tests/chats_dom.test.js`

**Interfaces:**
- Consumes: `ChatsCore.group`, `glyph`, `summary` (Task 2); `chats`, `pen` (Task 3); kết nối (`state`, `outdated`) có sẵn trong `ui.html`.
- Produces:
  - `renderList()`;
  - menu ⋯ của dòng (`rename`, `delete`): gửi `chat-rename` / `chat-delete`.

Hiện cho từng trạng thái (mỗi mục một test):

- **L1 (bình thường):**
  - Nhóm có nhãn và số đếm mono.
  - Dòng agent: ký hiệu, tên một dòng (`text-overflow: ellipsis`), dòng phụ mono, giờ.
  - Dòng `needs_you` đầu tiên mở sẵn câu hỏi đầu, kèm 2 phương án đánh số. Bấm, hoặc phím 1/2 khi focus không ở ô nhập, thì gửi `chat-send {chat, text: <phương án>, answer: {msg, i: 0}}`. Field `answer.i` là chỉ số câu hỏi, giống `qsHtml` hiện có.
  - Giờ: `now` dưới 1 phút; `3m`, `2h` trong ngày; `HH:MM` cho hôm nay; `Hôm qua`; ngày tháng cho cũ hơn.
- **Dòng phụ:**
  - `holding`: thanh `▰▱` 10 ô theo tiến độ nếu có, kèm "giữ bút".
  - `queued_pen`: "chờ bút · thứ N", N lấy từ `pen.queue`.
  - Người giữ bút không phải chat của file (id không bắt đầu bằng `chat:`): một dòng `❯ <label> · terminal` đầu nhóm Đang làm (L7).
- **L2 (đang tải):** chưa có `chats` sau 200 ms thì hiện 6 dòng khung xương, độ mờ giảm dần.
- **L3 (trống):**
  - `chats` rỗng: câu "Làm gì với file này?" ở giữa, dòng phụ mono.
  - Composer ngay dưới; workflow của project (`project.skills`) thành chip. Bấm chip thì gửi `/<tên>` vào một chat mới.
- **L4 (tìm, chỉ khi có từ 6 chat):**
  - Ô tìm viên thuốc; `⌘K` mở; khớp tên, không phân biệt dấu hoa/thường.
  - Không khớp: câu mono, kèm nhóm Hành động: "Tìm trong nội dung chat" (khớp text tin nhắn của các chat đã tải) và "Giao việc mới: “…”" (`⌘↵`).
- **Băng (L5, L6, L9):** `#gBand`, một trong ba:
  - đỏ "mất kết nối bridge · tin bạn gõ vẫn giữ · Thử lại";
  - xám "3/3 chat đang chạy · chat mới sẽ chờ lượt", khi `running == 3`;
  - tím "có bản plugin mới · chạy lại plugin", khi `outdated`.

  Khi mất kết nối, mọi ⠇ thành ⠇ mờ, dòng phụ "mất kết nối".
- **L8:** nhóm `earlier` có hơn 5 dòng thì gập, kèm dòng "… N chat nữa · Xem tất cả".
- **Composer dispatch:** gửi tin ở màn danh sách thì `chat-new`, rồi gửi tin vào chat mới đó và mở nó.

- [ ] **Step 1: Viết test hỏng**

Viết một nhóm `check` cho mỗi mục: L1 trả lời bằng phím 2, L2 khung xương, L3 chip workflow, L4 hành động, băng L5/L6/L9, dòng agent ngoài L7, gập L8, giờ. Thêm hai test của Review Focus 2–3:

```js
// reconnect mid-turn: socket closes, reopens, bridge answers chat-list with no running chat -> no "⠇" glyph left, no red band
// a chat titled '<img src=x onerror=alert(1)>' + 200 chars -> rendered as text (no <img> in DOM), one line, ends with "…"
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `node tests/chats_dom.test.js`
Expected: FAIL

- [ ] **Step 3: Viết `renderList` và CSS của màn danh sách**

Phím số dùng chung một handler `keydown` với Task 6. Bỏ qua phím khi `e.target` là `input`, `textarea` hoặc `[contenteditable]`.

- [ ] **Step 4: Chạy test, phải qua**

Run: `node tests/chats_dom.test.js && node tests/colors_lint.test.js`
Expected: không có `FAIL`.

- [ ] **Step 5: Commit**

```bash
python3 tools/bump_plugin.py
git add plugin/ tests/chats_dom.test.js
git commit -m "feat(plugin): agent board of the file (list states L1–L9)"
```

### Task 5: Màn chat: header, thread, dòng bước, chân lượt (T1–T12)

**Files:**
- Modify: `plugin/ui.html`, ở `renderChat` (dòng 1511–1552), `rowHtml` (1476) và CSS của `.msg`, `.mrow`, `.typing`
- Test: `tests/chats_dom.test.js`; sửa các test bị ảnh hưởng trong `tests/chat_dom.test.js`

**Interfaces:**
- Consumes: `ChatsCore.stepLine`, `livePhase`, `clock`, `usual`, `headStatus` (Task 2); sự kiện `phase` (kế hoạch 1); tin `turn` (Task 1).
- Produces:
  - `stepHtml(line) -> string`;
  - `turnFooterHtml(turnMsg) -> string`;
  - header dùng `#gStatus`; dòng bước đang chạy thay cho `#cTyping`.

Thread:
- **Tin của bạn**: viên `--pill` bên phải, tối đa 250 px. **Claude**: chữ 14/21, không bong bóng.
- **Hai lượt** cách nhau bằng chân lượt `[lượt: 1m12]` (Geist Mono 11) và một đường `--g-line`. Đầu thread có lớp mờ 40 px khi đã cuộn.
- **Tin `turn`** vẽ thành nhóm dòng bước (giữa tin của bạn và câu trả lời) cộng chân lượt. Lượt có từ 4 bước trở lên gộp thành "✓ N bước" (bấm để mở), chỉ ở lượt cũ.
- **Dòng bước đang chạy**, theo pha:

  | Pha | Dòng bước |
  |---|---|
  | `starting` | xám, chưa shimmer, hiện sau 300 ms |
  | `thinking` | "Đang nghĩ" shimmer, đồng hồ |
  | `tool` | text của activity |
  | `writing` | ẩn dòng; chữ chảy vào thread, cuối có con trỏ `█` nháy 1 s |
  | `pen_wait` | ◷ cam "Chờ bút · <holder> đang sửa · thứ N · Xem"; Xem mở chat của holder nếu là chat |
  | `pen_held` | header "đang sửa · giữ bút" |
  | `stopping` | "Đang dừng…" xám |

  Quá `isLong` thì phần bên phải thành `[5m12 · lâu hơn thường lệ]` cam (T9).
- **Header**:
  - `#gBack` có chấm cam khi có chat khác `needs_you`;
  - `#gTitle` bấm để đổi tên tại chỗ: Enter lưu, Esc huỷ, gửi `chat-rename`;
  - `#gStatus` lấy từ `headStatus`;
  - `#gMeter` ẩn đến kế hoạch 3;
  - `#gMore` gồm: Đổi tên, Xoá chat.
- **Xong (T10):** chip trên composer "Làm tiếp" (gửi "Làm tiếp"), cộng ghi chú mono "⌘Z hoàn tác cả lượt này".
  - Kế hoạch 3 thêm "Xem thay đổi N".
  - Plugin API không có lệnh hoàn tác, nên không có nút Hoàn tác; spec 7.2 được sửa theo (Task 8).
- **T11:** `undo.after` của mục chat (kế hoạch 1) có giá trị thì hiện ghi chú cam "<tên> đã sửa sau lượt này · ⌘Z sẽ hoàn tác của chat đó trước".
- **T12 (đã dừng):** bước "■ Đã dừng" và chip "Làm tiếp".
- **Chat bị xoá ở tab khác** khi đang mở: quay về danh sách, toast `tr("chat_gone")`.

- [ ] **Step 1: Viết test hỏng**

```js
// one check group per row of the table above, driven by pushing phase events with chat == openId:
check("thinking shows the clock", liveStep(w).right, ChatsCore.clock(12000));
check("pen_wait names the holder and place", liveStep(w).text.includes("Audit autolayout") && liveStep(w).text.includes("1"), true);
check("long run turns the clock warn", liveStep(w).tone, "warn");
check("finished turn keeps its steps", stepsIn(lastTurn(w)).length, 2);
check("turn footer shows the time", footer(lastTurn(w)), "[" + tr("turn") + ": 1m12]");
check("T11 note names the later writer", noteText(w).includes("Audit autolayout"), true);
check("deleted elsewhere returns to the list", view(w), "list");  // after chats event without openId
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `node tests/chats_dom.test.js`
Expected: FAIL

- [ ] **Step 3: Viết header, thread, dòng bước và chân lượt**

- Đồng hồ dùng chung `setInterval` 1 s hiện có (dòng 1553); chỉ chạy khi view là `thread` và có pha đang chạy.
- Shimmer bằng `background-clip: text` với gradient từ token, chạy 1,6 s, tắt khi giảm chuyển động.
- Ký hiệu ⠇ đổi khung mỗi 80 ms bằng CSS `steps()` trên chuỗi `⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏`.

- [ ] **Step 4: Chạy toàn bộ test JS, phải qua**

Run: `./venv/bin/pytest -q tests/test_js_suites.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
python3 tools/bump_plugin.py
git add plugin/ tests/
git commit -m "feat(plugin): v4 chat view with live steps and turn records"
```

### Task 6: Composer, câu hỏi, xác nhận, peek

**Files:**
- Modify: `plugin/ui.html`
  - `form#cCompose` (dòng 481–496), `qsHtml` (1435), `remHtml` (1465), `pendHtml` (1852);
  - thêm peek `#gPeek`.
- Test: `tests/chats_dom.test.js`, `tests/chat_dom.test.js`

**Interfaces:**
- Consumes: `chats` (để biết chat nào khác `needs_you`), tin có `questions` / `remember`.
- Produces:
  - `peekFor(chats, openId) -> chat|null`: chat `needs_you` khác chat đang mở, ưu tiên cái mới nhất.
  - `answer(chatId, msgId, i, text)`: gửi `chat-send {chat, text, answer: {msg, i}}`.

**Composer (viên thuốc):**
- Nội dung: `+` · ô gõ · `#gMode` · gửi/dừng tròn 32.
  - `#gMode` hiện "Sửa", tắt; kế hoạch 3 bật nó.
  - Nút gửi `--primary`; khi đang chạy thành ■; khi `stopping` thành vòng quay.
- Chip "3 layer đã chọn" dùng `#cCtx` hiện có, đặt trên viên.
- Menu `+` gộp ba nút cũ (`#cClip`, `#cWf`, ảnh) thành một popover:
  - Layer đang chọn: bật/tắt `ctxOff`.
  - Ảnh: `#cFile`.
  - Workflow: mở `#wf`.
  - Project context: mở `#ctxed`.
  - Gõ `@` vẫn chưa làm (không có trong spec v4 bắt buộc).
- Dòng gợi ý phím mono, đổi theo pha:
  - rảnh: "Enter gửi · ⇧Tab đổi chế độ · @ layer". Kế hoạch 3 bật ⇧Tab; trước đó dòng này bỏ phần ⇧Tab.
  - đang chạy: "Enter xếp tin · Esc Esc dừng";
  - có câu hỏi: "1–4 chọn · Enter gửi · Esc bỏ qua".
- Placeholder theo spec 6.3.
- **Nhắn thêm khi chạy (T7):**
  - Enter gửi bình thường; bridge xếp hàng như hiện có.
  - UI hiện chip `↳ Đã xếp: “…”` trên viên đến khi tin đó được agent nhận. Lúc đó tin `me` mới nằm sau một tin `turn`.
  - ⌘Enter = `chat-stop`, rồi gửi ngay khi `busy` về false.
- **Esc Esc** (hai lần trong 600 ms) = dừng.

**Câu hỏi (N1, N2):**
- Thẻ viền `--warn`, dòng đầu "◷ Claude hỏi · i/n".
- Phương án đánh số; dòng phụ mono nếu phương án có dạng `chữ — lý do`. Cuối thẻ là "Trả lời khác…" (focus ô nhập).
- Phím: 1–4 chọn, Enter gửi, Esc gửi "Bạn tự chọn". Câu "Bạn tự chọn" là khoá `I18N` `pick_for_me`.
- Đã trả lời: thẻ viền thường, "✓ đã trả lời", phương án chọn đậm kèm ✓.
- Phương án lấy từ `questions` hiện có. Định dạng câu hỏi nhiều phương án là `Câu hỏi? | A | B | C`. Kiểm tra `parse_reply`; nếu chưa có thì thêm vào `chat.py` với test, và dạy agent qua `SYSTEM_PROMPT`.

**Xác nhận (N3, N4):** dựng lại thẻ Remember (`remHtml`) và Trust (`pendHtml`) theo `g / Confirm`, giữ nguyên hành vi:
- Nhớ = `proj` / Chỉ lần này = `skip`;
- Tin dùng / Xem trước.

**Peek (N5, N6):**
- `#gPeek` nằm trên composer khi `peekFor` có kết quả. Gồm: "◷ <tên> cần bạn", câu hỏi, 2 phương án đánh số, "Mở".
- Phím 1/2 trả lời tại chỗ.
- Trả lời xong thu thành một dòng "✓ <tên> · đã trả lời · chờ bút thứ N" trong 4 s rồi biến mất.

- [ ] **Step 1: Viết test hỏng**

```js
check("typing 1 in the box does not answer", (type(w, "1"), sent.filter((m) => m.answer).length), 0);
check("key 2 outside the box answers option 2", (press(w, "2"), lastSent("chat-send").text), OPTION_B);
check("Esc Esc stops", (press(w, "Escape"), press(w, "Escape"), lastSent("chat-stop") != null), true);
check("queued chip shows while busy", (send(w, "đổi luôn Profile"), $(w, "#gQueued").textContent.includes("Profile")), true);
check("peek shows another chat's question", $(w, "#gPeek").textContent.includes(OTHER_QUESTION), true);
check("peek answer goes to that chat", (press(w, "1"), lastSent("chat-send").chat), "c2bbbbbbb");
check("peek folds to one line, then hides", peekState(w), "answered");
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `node tests/chats_dom.test.js`
Expected: FAIL

- [ ] **Step 3: Viết composer, thẻ và peek**

- [ ] **Step 4: Chạy toàn bộ test JS, phải qua**

Run: `./venv/bin/pytest -q tests/test_js_suites.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
python3 tools/bump_plugin.py
git add plugin/ tests/ chat.py
git commit -m "feat(plugin): pill composer, numbered questions, confirms and peek"
```

### Task 7: Ghi chú lỗi, băng trong chat, thanh nhỏ, `figma.notify`

**Files:**
- Modify: `plugin/ui.html`
  - vẽ tin `system` theo `kind`;
  - `#bar` ở chế độ `bar` (dòng 467–476 và `render()` ở dòng 993).
- Modify: `plugin/code.js`: lệnh mới `notify` từ UI
- Test: `tests/chats_dom.test.js`, `tests/chat_ui.test.js` (phần code.js)

**Interfaces:**
- Consumes: `kind` / `until` của tin `system` (Task 1); `ChatsCore.mini` (Task 2).
- Produces:
  - UI → code.js: `{type: "notify", text, chat}`.
  - code.js gọi `figma.notify(text, {timeout: 4000, button: {text: tr("open"), action}})`. `action` gọi `setUiMode("chat")` rồi `postMessage({type: "open-chat", chat})`.

Vẽ tin `system` theo `kind`:

| kind | Hiện | Màn |
|---|---|---|
| `rate_limit` | băng đỏ "✕ hết hạn mức đến <until>" (bỏ "đến…" nếu không có `until`); bước ✕; ghi chú xám "N layer đã đổi vẫn giữ"; chip "Làm tiếp". Câu "chat chờ sẽ không chạy" trên băng danh sách | N8 |
| `died` | bước ✕ "Dừng · claude thoát với mã N"; ghi chú đỏ, dòng chi tiết gập lại "Xem log"; chip "Chạy lại lượt" (gửi lại tin `me` cuối) | N9 |
| `lost` | ghi chú xám, không phải lỗi | N11 |
| `authentication_failed` | bước ✕; ghi chú xám có khối mono `$ claude /login`; chip "Gửi lại" | N12 |
| khác | ghi chú đỏ, dòng đầu là câu lỗi | |

- Mất bridge giữa lượt (N10): băng đỏ trên màn chat; dòng bước đang chạy thành "✕ Mất kết nối · localhost:8787 [thử lại Ns]"; ghi chú xám "lượt vẫn chạy ở bridge · nối lại sẽ hiện các bước còn thiếu".
- Thanh nhỏ: `#bar` ở chế độ `bar` gồm "Figmosha" + `mini().ch` + `mini().text`, đúng 220×28. Bấm mở plugin: vào chat cần bạn; nhiều thì danh sách; không có thì chat mở gần nhất.
- `figma.notify`: chỉ khi `uiMode === "bar"`, mỗi lần một chat chuyển sang `done_unseen`, `needs_you` hoặc `error`. Mỗi `(chat, state, updated)` một lần.

- [ ] **Step 1: Viết test hỏng**

```js
// chats_dom: one check per kind row; reconnect: band shows then clears
// chats_dom: bar mode + chats event (needs_you) -> #bar text == ChatsCore.mini(...).text; posted {type:"notify"} once, not twice for the same event
// chat_ui (code.js): message {type:"notify", text:"x", chat:"c1"} -> figma.notify called with "x" and a button; its action sets ui mode chat and posts {type:"open-chat", chat:"c1"}
```

- [ ] **Step 2: Chạy test, phải hỏng**

Run: `./venv/bin/pytest -q tests/test_js_suites.py`
Expected: FAIL

- [ ] **Step 3: Viết phần vẽ lỗi, thanh nhỏ và `notify`**

- [ ] **Step 4: Chạy toàn bộ test, phải qua**

Run: `./venv/bin/pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
python3 tools/bump_plugin.py
git add plugin/ tests/
git commit -m "feat(plugin): error notes and bands, v4 mini bar and figma.notify"
```

### Task 8: Tối, tài liệu, kiểm tra thật, phát hành

**Files:**
- Modify:
  - `docs/CHAT.md`: viết lại "Plugin window", "Empty chat", "Error states" theo v4;
  - `CHANGELOG.md`;
  - spec: sửa mục 4.2 / 7.2, chip Hoàn tác thành ghi chú;
  - `bridge.py` (`VERSION`), khi phát hành.

- [ ] **Step 1: Kiểm tra chế độ tối và giảm chuyển động**

Thêm vào `tests/chats_dom.test.js`:
- `:root.dark` đổi `--primary` sang giá trị tối;
- với `matchMedia('(prefers-reduced-motion: reduce)')` = true thì không phần tử nào có class `shimmer` đang chạy animation, và ⠇ thành `·`.

Run: `node tests/chats_dom.test.js`
Expected: không có `FAIL`.

- [ ] **Step 2: Kiểm tra trên Figma thật** (cần người dùng chạy lại plugin)

- So từng màn với thiết kế, theo mã L, T, N và D. Thanh nhỏ ở góc canvas.
- Ghi các khác biệt còn lại vào PR. Đây là đối chiếu bằng mắt, có chủ đích; không dùng ảnh chụp để thay test.

- [ ] **Step 3: Ghi tài liệu**

- `docs/CHAT.md`: thay mô tả một chat bằng hai màn, các trạng thái L/T/N, peek, thanh nhỏ.
- CHANGELOG `Unreleased`, mục Added:
  - nhiều chat trên một file;
  - bảng agent;
  - dòng bước;
  - peek;
  - thanh nhỏ mới;
  - font Geist.

  Changed: giao diện chat v4.
- Spec:
  - 4.2 và 6.3: đổi "chip … Hoàn tác ⌘Z" thành ghi chú "⌘Z hoàn tác cả lượt này".
  - 6.4: đổi [Hoàn tác] của N7 thành hướng dẫn ⌘Z.
  - Lý do: plugin API không có lệnh hoàn tác.

- [ ] **Step 4: Phát hành**

Làm theo mục "Releasing" của AGENTS.md:
1. Bản minor: `VERSION` lên `x.Y+1.0`.
2. Đổi `## [Unreleased]` thành phiên bản đó.
3. Chạy `pytest -q`.
4. Commit `chore(release): x.y.z`, gắn tag, push.
5. Tạo trang release.

Merge `feat/chat-management` vào `master` qua PR trước khi gắn tag. Chỉ làm bước này khi người dùng bảo.

- [ ] **Step 5: Commit tài liệu**

```bash
git add docs/ CHANGELOG.md tests/chats_dom.test.js
git commit -m "docs(chat): v4 plugin window, many chats and the pen"
```
