# Night Queue Runbook

Tài liệu vận hành **Night Queue** của Waker: lập kế hoạch từ chat hoặc CLI, xin
duyệt trước khi chạy, chạy nền qua đêm và đọc báo cáo buổi sáng.

## 1. Trigger từ chat: `@waker queue setup`

Câu lệnh chuẩn:

```text
@waker queue setup <mục tiêu>
```

Alias được chấp nhận: `@waker-queue-setup <mục tiêu>`. Dùng chung một skill
`waker` cho cả chế độ đơn lẻ và Night Queue; không tạo skill riêng.

Các dạng đầu vào:

- `@waker queue setup <goal>` — tạo plan mới từ mục tiêu bằng ngôn ngữ tự nhiên.
- `@waker queue setup <plan-file>` — đọc file plan đã có (plan văn xuôi sẽ được
  Architect chuyển thành `docs/night-queue.yaml`; YAML queue có sẵn thì
  import/prepare trực tiếp).
- `@waker queue setup` **zero-arg, không có prompt/goal/plan** — **ALWAYS ASK BACK**: luôn hỏi lại trước, tuyệt đối không tự chọn, tự chuyển đổi, tự
  prepare hay tự chạy plan nào từ chatbox hoặc ổ đĩa.
  - Nếu chatbox có plan/handoff hoặc file ứng viên, trích dẫn đường dẫn/tiêu
    đề/tóm tắt và hỏi một câu xác nhận (ví dụ
    `Dùng plan này? (ok / file khác / mô tả mục tiêu mới)`), rồi chờ trả lời.
  - Nếu chưa có plan nào, chạy Grill-Me dẫn dắt để hỏi mục tiêu và thông tin
    còn thiếu (tối đa 3 câu hỏi trong một vòng).
  - Zero-arg không bao giờ được hưởng skip 0 câu hỏi, kể cả khi plan trông có
    vẻ đầy đủ.

### Khi nào được hỏi 0 câu hỏi?

Chỉ khi **cả hai** điều kiện đúng:

1. Người dùng cung cấp prompt/goal/plan rõ ràng (không bao giờ là zero-arg) và
   plan được chọn không mơ hồ.
2. Agent review plan không còn khúc mắc: goal/scope/verify cụ thể, cost cap
   (`max_total_cost_usd`, `max_cost_usd`), window + phase budget, failure
   policy đều rõ hoặc người dùng đã giao mặc định an toàn, không có mâu thuẫn.

Nếu thiếu hoặc chưa rõ bất cứ mục nào, phải hỏi lại trước khi prepare; không
tự đoán từ lịch sử chat cũ. Không bao giờ tự bịa `scope` hoặc `verify`.

### Handoff từ agent lập kế hoạch

Agent lập kế hoạch lưu plan vào file tracked và phát khối handoff để người
dùng copy không cần viết prompt:

```markdown
<!-- waker:handoff -->
Plan: docs/night-plan.md
Next: @waker queue setup docs/night-plan.md
<!-- /waker:handoff -->
```

Nếu plan đã là Waker queue YAML, dùng `Plan: docs/night-queue.yaml` và
`Next: @waker queue setup docs/night-queue.yaml`. Người dùng có thể copy dòng
`Next` (kèm file plan rõ ràng) để bỏ qua câu hỏi chọn plan, hoặc gõ zero-arg
và xác nhận plan trước.

### Architect mode và Grill-Me

- Phases là bắt buộc và tường minh: **không auto-wrap**; mỗi phase tối đa 3
  task, budget phase 15–30 phút, mỗi task có `scope` + `verify` thật, kèm
  `depends_on`, `max_cost_usd`, profile `overnight`.
- Hỏi bổ sung (một vòng, tối đa 3 câu) nếu thiếu: cost cap cả đêm + theo job;
  run window `HH:MM-HH:MM` (hỗ trợ qua nửa đêm) + max phase minutes + profile;
  failure policy.
- Không hứa cost chính xác trước khi chạy: provider không báo cost thì ghi
  `unknown/0`.

## 2. Approval gate

Trước khi arm, in bảng duyệt: job id/title, phases/tasks, time budget,
max cost/job, tổng cost cap, window, failure policy và lint status
(`ready` / `needs_input`).

Hỏi đúng một câu:

```text
Chạy qua đêm? (ok / sửa)
```

Chỉ `ok`, `1` hoặc `chạy` mới tính là duyệt; mọi câu trả lời khác là phản hồi
để sửa. Không arm và không chạy khi còn job `needs_input` hoặc chưa có duyệt
tường minh. Nếu người dùng sửa plan: sửa queue source → `waker queue prepare`
→ in lại bảng duyệt → hỏi lại `Chạy qua đêm? (ok / sửa)`.

## 3. CLI vận hành

### Import → prepare → arm → run

```bash
waker queue import --file docs/night-queue.yaml --repo .
waker queue prepare --repo .
waker queue list --repo .
waker queue arm --all --repo .
# hoặc, chỉ khi người dùng đồng ý bỏ qua job needs_input:
waker queue arm --ready-only --repo .
waker queue run --detach --repo . --window 23:00-07:00 --max-total-cost 3.0 --watch-window
waker queue status --repo .
waker queue watch --repo .
waker queue report --morning --repo .
```

- `queue arm --all`: arm toàn bộ job hợp lệ; nếu còn `needs_input` thì không
  được coi là sẵn sàng chạy.
- `queue arm --ready-only`: chỉ arm các job `ready`, bỏ qua `needs_input`/draft
  và phải liệt kê rõ các job bị bỏ qua.
- `queue run --detach`: chạy queue daemon ở nền; `--window` giới hạn khung giờ
  chạy, `--max-total-cost` đặt trần cost cả queue.

### Một cửa sổ All-Nighter duy nhất

`--watch-window` mở **đúng một cửa sổ All-Nighter cho toàn bộ queue/đêm**
(`Waker All-Nighter`, dùng `waker queue watch`) và giữ cửa sổ đó cập nhật xuyên
suốt mọi job và mọi phase. Không mở thêm cửa sổ theo từng job/phase; nếu đã có
cửa sổ đang mở cho repo này thì tái sử dụng (marker dedupe
`.waker/queue/watch.window`). Trên môi trường headless/không phải Windows, bỏ
qua cửa sổ và in lệnh `waker queue watch` / `--mini` thay thế.

Có thể mở cửa sổ thủ công bằng:

```bash
waker queue watch --repo . --window
```

### `@waker queue go`

`@waker queue go` chỉ khởi động **queue đã được prepare + arm sẵn**; không lập
kế hoạch lại, không hỏi duyệt lại (duyệt đã diễn ra ở setup/arm):

- Queue đang `running`: báo đang chạy, không khởi động daemon thứ hai, không mở
  thêm cửa sổ.
- Queue `paused`/`stopped`/`failed` nhưng còn job armed: chạy
  `waker queue resume --detach --repo . --watch-window`.
- Đã prepare + arm và chưa chạy: chạy
  `waker queue run --detach --repo . --watch-window`.
- Không có job armed hoặc còn `needs_input`: báo trạng thái và dừng; **không
  tự arm, không bỏ qua approval gate**.

### Pause / stop / resume / retry

```bash
waker queue pause --repo .       # kết thúc job hiện tại rồi tạm dừng queue
waker queue stop --repo .        # dừng job hiện tại và queue daemon
waker queue resume --detach --repo . --watch-window
waker queue retry <id> --repo .  # chạy lại job failed/timeout/interrupted
```

- `pause`: chờ job hiện tại xong rồi dừng nhận job mới.
- `stop`: dừng khẩn cấp, kill process tree của worker.
- `resume`: tiếp tục queue đang paused/stopped (hoặc reattach job còn sống),
  không tạo attempt mới cho job đã fail.
- `retry <id>`: tạo attempt mới (run id mới, `attempt += 1`, reset
  `resume_count = 0`) cho job `failed`/`timeout`/`interrupted`.

## 4. Luật thực thi ban đêm

- **Tuần tự 1 job tại một thời điểm** theo thứ tự queue, không chạy song song.
- **Repo lock**: mỗi repo chỉ có một queue daemon giữ lock; stale lock được
  kiểm tra khi khởi động lại.
- **`depends_on`**: job chỉ được chạy khi mọi job phụ thuộc đã hoàn tất thành
  công.
- **Failure policy mặc định `stop_on_failure: true`**: job fail/timeout dừng
  queue (không tự retry job terminal). Có thể đặt `on_failure: continue` cho
  từng job (hoặc `--continue-on-failure`) để tiếp tục các job độc lập còn lại.
- **Interrupted auto-resume**: nếu job bị gián đoạn do crash/reboot (Waker PID
  chết khi run chưa terminal), queue tự động resume bằng detached
  `waker start --resume <run_id> --detach`, tối đa **2 lần** (`max_auto_resumes:
  2`); quá giới hạn hoặc resume lỗi thì queue `paused` với lý do `interrupted`.
  Không dùng `waker resume` foreground cho auto-resume. Lỗi terminal
  (`BREAKER`, `TIMEOUT`, `SUSPECT_TEST`, ...) không auto-resume; chỉ retry bằng
  `queue retry <id>`.
- Manifest đã arm được freeze (`.waker/queue/manifest.yaml` + `spec_hash`);
  sửa `queue.yaml` giữa đêm không được daemon nạp lại. Muốn đổi plan: `stop` →
  sửa → `prepare` → duyệt lại → `arm`.

## 5. Log, state và báo cáo

- `.waker/queue/state.json` — nguồn sự thật runtime của queue (atomic write):
  status, queue_id, current job/attempt, trạng thái từng job, cost, resume_count.
- `.waker/queue/events.jsonl` — audit events append-only (mỗi dòng một JSON:
  `job.started`, `job.finished`, `job.auto_resumed`, ...).
- `.waker/queue/report.md` — morning report của queue, sinh bởi
  `waker queue report --morning`.
- `.waker/runs/<run_id>/run.json` — state của từng Waker run thuộc job.
- `.waker/runs/<run_id>/report.md` — báo cáo acceptance của từng run.
- `.waker/runs/<run_id>/kick-*/prompt.txt` — prompt đã gửi cho agent ở từng
  kick (dùng để điều tra vì sao agent làm sai hoặc bị wake lại).

Đọc trạng thái thật từ `waker queue status --repo .` và
`waker queue report --morning --repo .`; không đoán trạng thái từ trí nhớ chat.

## 6. An toàn

- Không bao giờ arm hoặc chạy trước khi có duyệt; không merge/deploy; không
  sửa test để pass; không bịa `scope`/`verify`.
- Sau khi cập nhật skill/CLI, nhắc người dùng đồng bộ skill đã cài bằng
  `waker setup` hoặc `waker install-skill --for opencode|claude|gemini|generic`
  rồi khởi động lại chat CLI.
