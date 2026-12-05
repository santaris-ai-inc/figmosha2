# Quản lý chat: nhiều chat trên một file, một cây bút

Ngày: 2026-12-03, cập nhật theo thiết kế v4 ngày 2026-12-04. Trạng thái: bản nháp spec, chờ duyệt.

Thiết kế: file Figma `ifzK9VG9TYXWM9jLLMyTKI`, trang "Chat v2 — Design chi tiết"
(<https://www.figma.com/design/ifzK9VG9TYXWM9jLLMyTKI?node-id=8-151>).

- Cột x = 2200: các section v4. Mã màn trong spec này (L1, T5, N7, M2, P3, D1…) là tên khung trong Figma.
- Section "v4 — Components (Grok)": component `g / …`, màu lấy từ biến "Figmosha v2" (Light / Dark).
- Section "Spec — Ghi chú": bản tóm tắt của spec này, đặt ngay cạnh các màn.
- Bản v2 cũ nằm ở x = 9000 để đối chiếu.

## 1. Vì sao

Hôm nay mỗi file Figma chỉ có một chat. Muốn bắt đầu việc mới phải gõ `/clear`. Tin cũ vẫn nằm chung
một khung cuộn, nên không quay lại được cuộc trước. Designer hay làm nhiều việc song song trên một file
(audit, đổi tên, kiểm tra token), nên cần:

- nhiều chat trên một file, mở lại được chat cũ;
- vài chat chạy cùng lúc, biết chat nào đang làm gì, chat nào cần mình;
- không để hai chat sửa đè lên nhau trong cùng file.

Hướng đã chọn: **B có ràng buộc, "một cây bút"**. Mỗi file chỉ một chat được sửa tại một thời điểm, và
chat đó giữ bút cả lượt. ⌘Z dùng chung cho cả file, chấp nhận.

Giao diện theo **hướng v4: Grok / Grok Build** (mục 5). Hướng này mượn cách tương tác và nhịp thị giác
của grok.com và Grok Build (agent dạng terminal), không mượn logo, tên hay màu nhận diện.

## 2. Mục tiêu, không làm, phản mục tiêu

Mục tiêu

- Bảng agent của file: chat cần bạn luôn ở đầu, trả lời được ngay trong danh sách.
- Tối đa 3 chat chạy cùng lúc trên một file. Chat chế độ Hỏi (chỉ đọc) chạy song song thật.
- Bút: một chat sửa, những chat khác xếp hàng khi đến lệnh ghi đầu tiên.
- Mọi pha của một lượt đều nhìn thấy được: trong chat, ngoài danh sách và ở thanh nhỏ.
- Trả lời câu hỏi của chat khác mà không phải rời chat đang xem.
- Chế độ Kế hoạch: xem và duyệt kế hoạch trước khi Claude sửa file.
- Thấy được lượt vừa đổi những gì (thẻ thay đổi), và ⌘Z sẽ làm gì.

Không làm (đợt này)

- ⌘Z riêng từng chat, lưu và khôi phục theo chat.
- Màn tổng quan chat của nhiều file (để sau, dựa trên `~/.figmosha/shared`).
- Thông báo hệ điều hành. Chỉ dùng thông báo trong plugin và `figma.notify`.
- Chia sẻ chat giữa nhiều người.

Phản mục tiêu (làm ra mà dính một trong các điều này là hỏng)

- Hai chat sửa file xen kẽ nhau trong một lượt.
- Một chat cần bạn mà bạn không biết, vì nó nằm ở chat khác.
- Trạng thái "đang chạy" kẹt mãi sau khi lượt đã xong, hoặc chấm báo cũ không tắt.
- Lượt đang chờ bút trông giống như bị treo.
- Hộp thoại modal chặn cả cửa sổ. Mọi chờ, lỗi và câu hỏi đều nằm trong thread hoặc một băng.

## 3. Khái niệm

- **Chat**: một cuộc trò chuyện với một session Claude Code (hoặc Codex) riêng, thuộc về một file (docSig).
  - Thuộc tính: `id`, `title`, `mode`, `effort`, lịch sử, và session id riêng để `--resume`.
  - `title` tự đặt từ tin đầu, sửa được.
- **Lượt (turn)**: từ khi gửi một tin đến khi agent trả lời xong, bị dừng hoặc lỗi.
  - Mỗi lượt có thời gian chạy và số thay đổi đã ghi.
- **Bút (pen)**: quyền ghi vào file. Mỗi file có đúng một bút.
  - Chat lấy bút ở lệnh `exec` ghi đầu tiên của lượt và giữ đến hết lượt.
  - Exec `--parallel` (đọc) không cần bút.
- **Hàng chờ bút**: các chat đã tới lệnh ghi nhưng bút đang ở chỗ khác. Đến trước, ra trước.
  - Agent ngoài plugin (Claude Code ở terminal, tên lấy từ `FIGMOSHA_AGENT`) cũng xếp vào hàng này.
- **Ô chạy (slot)**: tối đa 3 lượt chạy cùng lúc trên một file. Lượt thứ 4 chờ lượt.
- **Chế độ** (`mode`), nhớ theo chat:
  - `edit` (Sửa): đọc và ghi, cần bút khi ghi.
  - `plan` (Kế hoạch): đọc, đưa kế hoạch; chỉ lấy bút sau khi bạn duyệt.
  - `ask` (Hỏi): chỉ đọc, không bao giờ cần bút.
- **Mức suy nghĩ** (`effort`), chọn model và effort cho chat theo cài đặt provider hiện có (docs/CHAT.md):
  - Nhanh = Sonnet, effort thấp.
  - Kỹ = Opus, nghĩ lâu hơn.

## 4. Mô hình trạng thái

### 4.1 Trạng thái một chat

Một chat ở đúng một trạng thái. Bảng xếp theo độ ưu tiên hiển thị, cao nhất trên cùng. Nhóm trong danh
sách, chấm báo ở nút ‹ và thanh nhỏ đều dùng thứ tự này. Mỗi trạng thái có một ký hiệu mono ở đầu dòng
và một dòng phụ mono.

| Mã | Nhóm | Ký hiệu, màu | Dòng phụ (ví dụ) | Màn |
|---|---|---|---|---|
| `needs_you` | Cần bạn | ◷ cam | hỏi: gắn biến màu cho 12 layer? | L1, N1 |
| `error` | Lỗi | ✕ đỏ | hết hạn mức đến 14:00 | L8, N8 |
| `holding` | Đang làm | ⠇ quay | ▰▰▰▱ 32/48 · giữ bút · 2 agent con | L1 |
| `running` | Đang làm | ⠇ quay | đọc 12 style màu · chế độ Hỏi ghi rõ | L6 |
| `queued_pen` | Đang làm | ◷ cam | chờ bút · thứ 1 (hoặc "sau designer") | L1, L7 |
| `queued_slot` | Chờ lượt | ◷ xám | chờ lượt · 3/3 chat đang chạy | L6 |
| `done_unseen` | Xong | ✓ xanh lá | gộp 9 style · 9 thay đổi | L1 |
| `stopped` | Trước đó / Hôm nay | ■ xám | đã dừng sau 3 bước | L8 |
| `idle` | Trước đó / Hôm nay | · mờ | câu cuối của lượt cuối | L1 |

Ngoài ra danh sách còn có hai loại dòng không phải trạng thái chat:

- **Agent ngoài**: `❯ designer · terminal`, dòng phụ "giữ bút · exec từ terminal". Đứng đầu nhóm Đang làm (L7).
- **Mất kết nối**: dòng đang chạy chuyển ⠇ mờ, dòng phụ "mất kết nối · dừng ở 31/48" (L5).

Chế độ Hỏi không phải trạng thái. Nó hiện trong dòng phụ, ở header chat và ở nút chế độ của ô nhập.

### 4.2 Pha của một lượt đang chạy

Mỗi pha là một **dòng bước** mono trong thread (`g / Step`). Dòng gồm:

- ký hiệu đầu dòng;
- động từ (Geist Medium, có shimmer khi đang chạy);
- đối tượng (Geist Mono);
- bên phải là `[thời gian]`, `[xong]` hoặc số thay đổi.

Bước xong giữ lại trong thread, không xoá khi lượt kết thúc.

| Pha | Dòng bước | Từ dữ liệu bridge | Màn |
|---|---|---|---|
| `starting` | ⠇ Đang mở phiên… (xám, chưa shimmer) | `busy`, chưa activity hay delta | T1 |
| `thinking` | ⠇ Đang nghĩ `[12s]`; xong thành ◆ "Đã nghĩ 2,3 giây", bấm để mở | `busy`, không tool, chưa delta | T2 |
| `tool` | ⠇ Đang đọc · trang Settings · 31/48 `[4s]`; xong thành ✓ … `[xong]` | sự kiện `activity` | T3 |
| `writing` | chữ chảy vào thread với con trỏ █; các bước trước gộp "✓ 3 bước" | có `delta` | T4 |
| `pen_wait` | ◷ Chờ bút · Audit autolayout đang sửa · thứ 1 · Xem (cam) | lệnh ghi đang chờ bút | T5 |
| `pen_held` | ◆ Nhận bút sau 14s → ✓ Sửa … +31 → ⠇ Đang đổi tên … | đã có bút | T6 |
| `stopping` | ⠇ Đang dừng… chờ tiến trình thoát | bấm Dừng, chờ tiến trình | T8 |

Đồng hồ bên phải: `[12s]`, qua 60 giây thành `[1m05]`. Quá 2 lần thời gian thường lệ ở cùng một pha:

- đồng hồ đổi màu cam, thành `[5m12 · lâu hơn thường lệ]`;
- dòng gợi ý phím dưới ô nhập nhắc cách dừng (T9);
- không tự huỷ.

Bước của agent con hiện thành dòng `đọc · Kiểm tra trang Profile song song`, có nhãn nhỏ "đọc".

Kết thúc lượt:

| Kết thúc | Hiện | Màn |
|---|---|---|
| Xong | Dòng ✓ Sửa … +48, một câu kết, danh sách đánh số, thẻ thay đổi (6.4). Chân lượt `[lượt: 1m12 · 48 thay đổi]`. Chip "Xem thay đổi 48" và ghi chú "⌘Z hoàn tác cả lượt này" (không có nút Hoàn tác, xem ghi chú dưới bảng) | T10 |
| Xong, chat khác sửa sau | Thêm ghi chú cam: "Audit autolayout đã sửa sau lượt này · ⌘Z sẽ hoàn tác của chat đó trước" | T11 |
| Đã dừng | ■ Đã dừng sau 3 bước · 12 layer đã đổi `[dừng]`. Chip "Làm tiếp" và ghi chú "⌘Z hoàn tác cả lượt này" | T12 |
| Lỗi | ✕ Dừng … `[lỗi]` và một ghi chú (6.3) | N8–N12 |

### 4.3 Cây bút (theo file)

v4 không có thanh bút riêng. Người giữ bút đọc được ở ba chỗ:

- dòng agent trong danh sách ("giữ bút" / "chờ bút · thứ N");
- header của chat;
- dòng bước ◷ trong chat đang chờ.

| Mã | Hiện | Ghi chú |
|---|---|---|
| `free` | Không có gì | |
| `held` | Dòng agent "giữ bút"; chat khác cần ghi hiện ◷ Chờ bút · thứ N · Xem | Xem mở chat đang giữ bút |
| `held_by_me` | Header "đang sửa · giữ bút" | |
| `held_external` | Dòng ❯ "designer · terminal" đứng đầu Đang làm; chat chờ ghi "chờ bút · sau designer" | L7 |
| `handover` | Tự động khi lượt giữ bút kết thúc. Chat nhận có dòng ◆ "Nhận bút sau 14s chờ …" | P1–P4 |
| `stale` | Bút trả vì chat giữ bút dừng hoặc lỗi; chat kế tiếp nhận ngay, không báo thêm | |

Khi nhận bút, agent được báo "file vừa bị <tên> sửa, đọc lại trước khi ghi".

### 4.4 Kết nối và tài khoản (toàn plugin)

Lấy từ hiện có (docs/CHAT.md, Error states), chỉ đổi chỗ và cách hiển thị. Trạng thái toàn cửa sổ là một
**băng mono** dưới header (`g / Band`); trạng thái của một lượt là dòng ✕ cộng một ghi chú.

| Mã | Ở đâu | Chữ | Màn |
|---|---|---|---|
| `connecting` | thanh nhỏ, tóm tắt ở header | đang kết nối… | |
| `bridge_down` | băng đỏ, mọi màn | ✕ mất kết nối bridge · tin bạn gõ vẫn giữ · Thử lại | L5, N10 |
| `outdated` | băng tím | ↻ có bản plugin mới · chạy lại plugin | L9 |
| `slots_full` | băng xám ở danh sách | 3/3 chat đang chạy · chat mới sẽ chờ lượt | L6 |
| `update` | thẻ cuối danh sách (như hiện có) | Có Figmosha X.Y.Z [Cập nhật] [Bỏ qua] | |
| `no_agent` | thay danh sách (như hiện có) | Chưa có Claude Code hay Codex. Cách cài | |
| `not_logged_in` | dòng ✕ + ghi chú có lệnh mono `$ claude /login`, chip Gửi lại | | N12 |
| `limit` | băng đỏ có giờ mở lại + dòng ✕ trong chat bị dừng | ✕ hết hạn mức đến 14:00 · chat chờ sẽ không chạy | N8 |

Khi `bridge_down` giữa lượt, lượt vẫn chạy ở bridge. Lúc nối lại, thread đồng bộ các bước còn thiếu (N10).
Tin gõ trong lúc mất kết nối được giữ và gửi khi nối lại.

## 5. Ngôn ngữ thị giác (v4)

| Từ Grok / Grok Build | Thành gì ở Figmosha |
|---|---|
| Ô nhập viên thuốc: + · ô gõ · "Fast ⌄" · nút tròn đen | `g / Composer`: + · ô gõ · "Sửa ⌄" · nút gửi/dừng tròn (đen ở Light, trắng ở Dark) |
| Menu chế độ có dòng phụ và ✓ | `g / Mode menu`: Sửa / Kế hoạch / Hỏi + Nhanh / Kỹ (M1) |
| Shift+Tab đổi Agent · Plan · Ask | ⇧Tab đổi chế độ, ghi trong dòng gợi ý phím dưới ô nhập |
| Plan Mode: duyệt / góp ý / viết lại | `g / Plan gate` (M2–M4) |
| ◆ Thought for 2.3s · `[done]` · `[12s]` | `g / Step` (4.2) |
| Edit + diff đỏ/xanh | `g / Changes` (6.4) |
| `[turn: 21s, ↕16.8k]` · thước 3.91% | `g / Turn footer` "[lượt: 1m12 · 48 thay đổi]" · thước % ngữ cảnh ở header chat |
| Agent Dashboard: Needs input / Working / Completed / Failed, peek, phím số | `g / Agent row` theo nhóm (4.1), trả lời bằng phím 1/2 trong danh sách hoặc peek |
| Bảng lệnh "Search or type an action" | `g / Search` (⌘K), có "Giao việc mới: …" khi không khớp (L4) |
| Subagents gộp dưới agent cha | "2 agent con" trong dòng agent; bước "đọc · … song song" |

- **Chữ**: Geist cho giao diện, Geist Mono cho bước, trạng thái, số liệu, gợi ý phím.
- **Màu**: đơn sắc. Nút chính là `primary`. Màu chỉ để nói trạng thái:
  - cam = cần bạn / chờ;
  - xanh lá = xong / diff thêm;
  - đỏ = lỗi / diff bỏ;
  - tím = bản cũ.
- **Không có thẻ chặn**: chờ bút là một dòng bước. Lỗi là một dòng ✕ cộng ghi chú. Mất kết nối là một băng.

### 5.1 Token (biến "Figmosha v2", thêm cho v4)

| Token | Light | Dark | Dùng cho |
|---|---|---|---|
| `g-surface` | #ffffff | #171717 | nền cửa sổ |
| `g-line` | #ececec | #2c2c2c | viền, chia dòng |
| `pill` | #f2f2f3 | #262626 | tin của bạn, ô nhập, chip, dòng đang chọn |
| `primary` / `on-primary` | #111111 / #ffffff | #f2f2f2 / #111111 | nút chính, nút gửi |
| `diff-add` / `diff-add-text` | #e6f4ea / #1e6b3a | #14301f / #86d9a0 | dòng tên mới |
| `diff-del` / `diff-del-text` | #fbeaea / #a33a3a | #3a1c1c / #f2a0a0 | dòng tên cũ |
| `warn-soft`, `warn-text`, `err-soft`, `err-text`, `ok-text`, `violet-soft`, `violet-text` | | | trạng thái (đã có từ v2) |

`text`, `muted`, `faint`, `warn`, `err`, `ok` giữ như token hiện có trong `plugin/ui.html`.

### 5.2 Chữ và kích thước

| Chữ | Dùng cho |
|---|---|
| Geist SemiBold 14 | tên chat ở header, tên file |
| Geist Regular 14 / 21 | trả lời của Claude, tin của bạn |
| Geist Medium 13 | tên chat trong danh sách, động từ của bước, nút |
| Geist Mono 12 | đối tượng của bước, diff, ghi chú |
| Geist Mono 11 | trạng thái, `[thời gian]`, gợi ý phím, chân lượt, thanh nhỏ |
| Geist SemiBold 22 | câu hỏi giữa màn trống (L3) |

| Kích thước | Giá trị |
|---|---|
| Cửa sổ | 380×560; thanh nhỏ 220×28 |
| Dòng agent | cao 52, ký hiệu 16, lề 10 |
| Dòng bước | cao 24, ký hiệu 14 |
| Nút | cao 30, viên thuốc |
| Ô nhập | viên thuốc, nút gửi tròn 32 |
| Bo góc | 8 phím số · 10 ghi chú · 12 dòng agent / cửa sổ · 14 thẻ · tròn cho viên thuốc |

Plugin dùng Geist nếu có thể nhúng; nếu không, dùng `system-ui` và `ui-monospace` với cùng cỡ chữ.

## 6. Màn và vùng

### 6.1 Thanh nhỏ (220×28)

Viên thuốc gồm "Figmosha", một ký hiệu mono và một câu. Thứ tự ưu tiên:

1. cần bạn: ◷ "2 chat cần bạn";
2. lỗi: ✕ "Xuất icon SVG lỗi";
3. đang làm: ⠇ "Audit · 2 đang làm";
4. xong: ✓ "3 chat xong";
5. còn lại: "sẵn sàng", "đang kết nối…", ↻ "chạy lại plugin", ✕ "mất kết nối bridge".

Bấm thanh nhỏ mở chat cần bạn; có nhiều chat cần bạn thì mở danh sách; không có thì mở chat gần nhất.

Khi plugin đang thu gọn mà một chat xong, cần bạn hoặc lỗi, gọi `figma.notify` một lần, 4 giây, có nút "Mở"
để vào đúng chat đó. Ví dụ: "✓ Đổi tên layer Settings xong · 48 thay đổi".

### 6.2 Danh sách: bảng agent của file (L1–L9)

Từ trên xuống:

- **Header**: tên file ⌄, tìm, chat mới. Dưới tên file là tóm tắt mono, ví dụ "7 chat · 2 đang làm · 1 cần bạn".
- **Băng** (4.4), nếu có.
- **Ô tìm**, khi có từ 6 chat trở lên (L8).
- **Các nhóm**, theo thứ tự: Cần bạn → Lỗi → Đang làm → Chờ lượt → Xong → Trước đó (hoặc Hôm nay, Hôm qua…).
  - Nhãn nhóm có số đếm mono.
  - Nhóm cũ gập lại, cuối danh sách có "… 12 chat nữa · Xem tất cả".
- **Ô giao việc** ở đáy, luôn có: "Giao việc mới trên file này…", kèm nút chế độ.

Một dòng agent gồm ký hiệu mono, tên (một dòng, cắt …), dòng phụ mono và thời gian bên phải
(`now`, `3m`, `10:24`, `Hôm qua`). Di chuột hiện ⋯: Đổi tên, Đổi chế độ, Xoá.
Quyết định khi làm: Xoá phải bấm hai lần (nút đổi thành "Xoá thật?" ngay tại chỗ, không có hộp thoại); Đổi chế độ đã có: menu ⋯ chọn Sửa, Kế hoạch hoặc Hỏi.

Chat cần bạn đứng đầu tiên và mở sẵn câu hỏi, kèm hai phương án đánh số. Bấm 1/2 để trả lời ngay,
Enter để mở chat.

| Trạng thái | Hiện | Màn |
|---|---|---|
| bình thường | các nhóm như trên | L1 |
| đang tải (> 200 ms) | 6 dòng khung xương (`g / Skeleton row`) đúng hình dòng thật; ô giao việc dùng được ngay | L2 |
| trống | câu "Làm gì với file này?" giữa màn, ô giao việc ngay dưới, workflow của project thành chip | L3 |
| tìm không ra | "không có chat nào tên khớp “màu xanh”" + nhóm Hành động: tìm trong nội dung chat (↵), giao việc mới với chữ vừa gõ (⌘↵) | L4 |
| mất kết nối | băng đỏ; dòng đang chạy thành ⠇ mờ; ô giao việc "Gõ trước, gửi khi nối lại…" | L5 |
| 3 ô đầy | băng xám; chat thứ 4 vào nhóm Chờ lượt | L6 |
| bút ở agent ngoài | dòng ❯ đứng đầu Đang làm | L7 |
| nhiều chat | ô tìm, nhóm Lỗi trên Xong, gập "… N chat nữa" | L8 |
| bản cũ | băng tím, không chặn | L9 |

### 6.3 Trong một chat

- **Header**:
  - nút ‹, có chấm cam khi chat khác cần bạn;
  - tên chat (bấm để đổi tên);
  - dòng trạng thái mono có chấm màu, ví dụ "đang sửa · giữ bút", "chờ bút · thứ 1", "cần bạn trả lời",
    "xong · 48 thay đổi", "chế độ Hỏi · không cần bút";
  - thước % ngữ cảnh và ⋯ ở bên phải.
- **Thread**:
  - Tin của bạn là viên xám bên phải. Câu trả lời của Claude là chữ thường 14/21, không bong bóng.
  - Hai lượt cách nhau bằng chân lượt và một đường kẻ. Phần trên của thread mờ dần khi cuộn.
  - Các bước (4.2) nằm giữa tin của bạn và câu trả lời.
- **Peek**: khi chat khác cần bạn, `g / Peek` nổi ngay trên ô nhập (N5).
  - Gồm tên chat, câu hỏi, phương án đánh số và nút "Mở".
  - Trả lời bằng 1/2 tại chỗ, chat đang xem không bị ngắt.
  - Trả lời xong thu thành một dòng "✓ Kiểm tra màu token · đã trả lời · chờ bút thứ 1" trong 4 giây rồi tắt (N6).
- **Chip trên ô nhập**: hành động nhanh sau lượt (Xem thay đổi, Làm tiếp, Chạy lại lượt, Gửi lại)
  và chip vùng chọn "3 layer đã chọn".
  Không có chip Hoàn tác: sau lượt có ghi chú "⌘Z hoàn tác cả lượt này" (4.2). Lý do: plugin API không có lệnh
  hoàn tác, chỉ có `figma.commitUndo()` để chốt một bước undo, nên plugin chỉ nói ⌘Z sẽ làm gì, người dùng tự bấm trong Figma.
- **Ô nhập**:
  - Placeholder theo pha: "Giao việc cho Claude…", "Nhắn thêm…", "Hoặc gõ câu trả lời…",
    "Góp ý cho kế hoạch…", "Gõ trước, gửi khi nối lại…", "Hạn mức mở lại lúc 14:00…".
  - Nút gửi thành ■ Dừng khi đang chạy, thành vòng quay khi đang dừng.
- **Dòng gợi ý phím** (mono) dưới ô nhập, đổi theo pha:
  - rảnh: "Enter gửi" (khi rảnh trong một chat, dòng thêm "⇧Tab đổi chế độ" vì ⇧Tab đã có; @ layer thì hiện chưa có nên chưa thêm);
  - đang chạy: "Enter xếp tin · Esc Esc dừng";
  - đang hỏi: "1–4 chọn · Enter gửi · Esc bỏ qua".
- **Nhắn thêm khi đang chạy**: Enter xếp tin, không ngắt lượt. Tin xếp hiện trên ô nhập với ↳ (bấm để
  sửa hoặc xoá) và gửi khi lượt xong. ⌘Enter gửi chen ngay (T7).
- **Dừng**: Esc hai lần hoặc nút ■. Lệnh đang chạy trong Figma được chạy hết rồi mới dừng, nên không có
  nửa layer (T8).

### 6.4 Chế độ và kế hoạch (M1–M6)

- **Nút chế độ** "Sửa ⌄" trong ô nhập mở `g / Mode menu` (M1). Menu gồm:
  - ba chế độ, mỗi chế độ có dòng phụ;
  - mức suy nghĩ Nhanh / Kỹ, kèm dòng phụ model và effort.

  ⇧Tab đổi vòng Sửa → Kế hoạch → Hỏi.
- **Kế hoạch**: Claude đọc, chưa lấy bút, rồi đưa `g / Plan gate`: kế hoạch đánh số và ba nút Duyệt /
  Góp ý / Viết lại (M2).
  - Gõ vào ô nhập lúc này là góp ý. Kế hoạch cũ thu thành một dòng "Kế hoạch v1 … `[thay]`" và Claude
    viết lại (M3).
  - Duyệt xong, kế hoạch thu thành dòng ◆ "Kế hoạch 3 bước · bạn đã duyệt" (mở lại được). Từ đó chạy
    như chế độ Sửa và tiến độ ghi theo bước, ví dụ "Bước 2/3" (M4).
- **Hỏi**: chỉ dùng exec `--parallel`, nên chạy được cả khi chat khác giữ bút. Khi đó có ghi chú xám
  "Audit autolayout đang giữ bút · chat này chỉ đọc nên chạy luôn" (M5). Chế độ Hỏi không có thẻ
  thay đổi và không có ⌘Z.
- **Chat Hỏi lỡ sửa file**:
  - Nhận biết: plugin bắt `nodechange` của trang đang mở (không cần `loadAllPagesAsync`), gắn với exec của chat đó qua `rids` trong cửa sổ 1 s.
  - Xử lý: dừng lượt và hiện dòng ✕ "chế độ Hỏi không được sửa file".
  - Ghi chú đỏ nói đúng thay đổi đó, kèm nút [Cho phép sửa] (đổi sang Sửa, xin bút) và một dòng hướng dẫn ⌘Z (N7): "⌘Z hoàn tác thay đổi đó". Không có nút [Hoàn tác] vì plugin API không có lệnh hoàn tác.
- **Nút "+"** (M6) mở menu đính kèm: layer đang chọn (có số đếm), ảnh vùng chọn, workflow (`/`), project
  context (số quy tắc). Gõ `@` để chọn layer theo tên.

## 7. Thẻ và dòng trong thread

### 7.1 Cần bạn

Viền cam khi chưa trả lời. Trả lời xong giữ lại làm bản ghi với dòng đầu "✓ …".

- **Câu hỏi** (`g / Question`, từ `qs` hiện có) (N1, N2):
  - Dòng đầu "◷ Claude hỏi · 1/3".
  - Phương án đánh số; phương án đầu có lý do, ví dụ "đang dùng ở 9/12 nút". Phương án cuối là "Trả lời khác…".
  Quyết định khi làm: agent đặt tên phương án ngay trong khối `questions`, mỗi dòng `Câu hỏi? | A | B — lý do | C`
  (2 đến 4 phương án, phương án nên chọn đứng đầu, lý do sau " — " là tuỳ chọn). Câu hỏi không có phương án vẫn là chuỗi thường.
  - Phím: 1–4 chọn, Enter gửi, Esc để Claude tự chọn.
- **Nhớ cho project?** (`g / Confirm remember`, từ Remember hiện có): hiện câu quy tắc sẽ lưu vào project
  context (docs/PROJECT.md). Hai nút: [Nhớ] [Chỉ lần này] (N3).
- **Tin hướng dẫn riêng của file?** (`g / Confirm trust`, từ Trust hiện có):
  - Hiện số dòng và số workflow, kèm hai nút [Tin dùng] [Xem trước].
  - Hỏi một lần trước lượt đầu tiên. Chưa tin thì chat chạy không có phần hướng dẫn đó (N4).

### 7.2 Ghi chú (`g / Note`)

Một dòng mono nói chuyện gì xảy ra, cái gì vẫn giữ, và việc làm tiếp. Có thể kèm nút. Màu theo loại:

- **xám**: không phải lỗi. Ví dụ "phiên cũ không tìm thấy · đã mở phiên mới, gửi kèm tóm tắt 2 lượt trước" (N11).
- **cam**: lưu ý. Ví dụ: chat khác đã sửa sau lượt này, nên ⌘Z sẽ hoàn tác của chat đó trước (T11).
- **đỏ**: lỗi.
  - Claude thoát giữa lượt (mã thoát, đường dẫn log, "12 layer đã ghi vẫn giữ"), chip Chạy lại lượt / Xem log (N9).
  - Chat Hỏi lỡ sửa file (N7).

### 7.3 Thẻ thay đổi (`g / Changes`)

Thẻ diff của lượt có sửa file:

- tiêu đề mono "Settings · 48 layer +48 −48" và nút "Chọn trên canvas" (chọn các node đã đổi);
- tối đa 6 cặp: dòng cũ đỏ (−), dòng mới xanh (+), kèm số thứ tự;
- cuối thẻ ghi "… 45 cặp nữa".

## 8. Chuyển động và thời gian

| Gì | Thời gian | Cách |
|---|---|---|
| Ký hiệu ⠇ | 80 ms một khung | ký tự braille xoay vòng ⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏ |
| Shimmer chữ đang chạy | 1,6 s lặp | dải sáng chạy ngang động từ của bước hiện tại |
| Đổi chữ trạng thái, đổi pha | 200 ms | mờ dần tại chỗ, không nhảy layout |
| Dòng bước mới, thẻ, peek | 250 ms | mở bằng chiều cao, đẩy nội dung bên dưới theo |
| `starting` / `thinking` | trễ 300 ms | lượt nhanh không nháy |
| Khung xương danh sách | trễ 200 ms | tải nhanh thì không hiện |
| Peek đã trả lời | 4 s | rồi thu lại |
| Con trỏ khi viết | nháy 1 s | |
| `figma.notify` | 4 s | |
| Giảm chuyển động | 0 | không shimmer; ⠇ thành · tĩnh |

## 9. Phía bridge (ghi chú cho người làm)

- **Lịch sử**:
  - `history/<doc>.json` thành `history/<doc>/<chat>.json`, cộng `history/<doc>/index.json`
    (danh sách chat, tên, chế độ, effort, cập nhật lúc).
  - Chuyển đổi một lần: chat cũ thành chat đầu tiên.
- **Session**: `sessions.json` theo khoá `doc:chat`. Mỗi tiến trình agent chạy với `FIGMOSHA_AGENT=chat:<id>`.
- **Bút**: khoá theo file hiện có (theo exec) thêm bút.
  - Exec không `parallel` từ một chat lấy bút nếu bút rảnh, chờ nếu không.
  - Bút trả khi lượt của chat đó kết thúc (`busy` false), khi dừng, hoặc khi tiến trình chết.
  - Exec ngoài chat (terminal) cũng phải lấy bút.
- **Sự kiện mới**: `chats` (danh sách và trạng thái), `pen` (`{holder, queue}`), `phase` theo chat.
  `phase` kèm động từ, đối tượng và thời điểm bắt đầu của bước, để vẽ dòng bước và đồng hồ.
- **Mới cho v4**:
  - Danh sách thay đổi của lượt (node id, tên hay giá trị cũ và mới, số lượng), cho thẻ thay đổi và
    "Chọn trên canvas".
  - % ngữ cảnh lấy từ usage của session. Nếu provider không trả usage thì ẩn thước.
  - Chế độ theo chat:
    - `ask` chỉ cho exec `--parallel`; exec ghi bị từ chối và báo về chat.
    - `plan`: kế hoạch dùng prompt cộng chặn ghi ở bridge (chạy cả với Codex), và chỉ lấy bút sau khi bạn duyệt.
  - Model và effort theo chat.
  - Thời gian lượt và số thay đổi, cho chân lượt.
- **Gộp undo theo lượt**: plugin gọi `figma.commitUndo()` khi trao bút, để một ⌘Z lùi đúng một lượt.
  Plugin biết chat nào ghi sau, để chọn câu ghi chú của T11.

## 10. Cách đã cân nhắc

Cách chạy nhiều chat:

| Cách | Được | Mất | Chọn? |
|---|---|---|---|
| A: một chat chạy, có danh sách | Đơn giản, hết `/clear` | Không song song | Không, nhưng B làm trên nền A |
| B tự do: nhiều chat cùng sửa | Song song tối đa | Sửa xen kẽ, ⌘Z rối | Không |
| **B một cây bút** | Đọc và nghĩ song song; sửa an toàn | Chat sửa phải chờ nhau | **Có** |
| B chờ từ đầu lượt | Không đọc dữ liệu cũ | Gần như hết song song | Không |
| Mỗi file một chat chạy | Không cần bút | Không giúp khi làm trong một file | Không |

Hướng giao diện:

| Hướng | Ghi chú | Chọn? |
|---|---|---|
| v2: theo UI plugin hiện có | Ô glyph màu, thanh bút, thẻ chờ bút chặn trong thread. Đủ trạng thái nhưng chưa ra chất agent | Không, giữ ở x = 9000 để đối chiếu |
| v3: agent hiện đại chung chung | Thử nghiệm, đã bỏ | Không |
| **v4: Grok / Grok Build** | Đơn sắc, bước mono, bảng agent nhóm theo trạng thái, chế độ trong ô nhập, không modal | **Có** |

## 11. Còn để ngỏ

Đã đóng:

- Codex không có thước % ngữ cảnh: không có `ctx`, plugin ẩn thước.
- Thay đổi gắn với exec qua `rids` trong cửa sổ 1 s, trên đồng hồ của sandbox plugin.

Còn mở:

- Tên chat tự đặt: lấy 5–6 chữ đầu của tin đầu, hay để agent đặt.
- Có giữ lệnh `/clear` (làm thành "chat mới") hay bỏ.
- Số ô chạy (3) có cho chỉnh trong cài đặt không.
- Phím số 1–4 khi plugin có focus có đụng phím tắt của Figma không. Cần thử trên Figma Desktop.
- Giờ trong danh sách: đề xuất dùng giờ tương đối (`now`, `3m`) cho các nhóm đang làm, giờ tuyệt đối cho
  nhóm cũ. Cần duyệt.
