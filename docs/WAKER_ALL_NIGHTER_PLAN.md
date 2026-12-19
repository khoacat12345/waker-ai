# Waker All-Nighter — Night Queue Design & Backend Plan

**Status:** DRAFT v2 (2026-12-18) — đã hấp thụ review P0/P1, sẵn sàng bắt đầu M1  
**Date:** 2026-12-17 (revised 2026-12-18)  
**Target repo:** `C:\Users\tuank\waker-ai`  
**Scope:** Thiết kế chi tiết tính năng **Night Queue / All-Nighter** cho Waker: CLI, backend, state, hard-rules, skill chatbox, API dự phòng và kịch bản mô phỏng.  
**Không làm trong tài liệu này:** không sửa code, không đụng `main`, không đổi hành vi Waker Supervisor hiện tại.

---

## 0. Tóm tắt một câu

**Waker Supervisor hiện tại giám sát 1 contract trong 1 run. Night Queue là lớp automation mới nằm phía trên Supervisor: nhận nhiều job/sub-phase đã được plan + lint, rồi lần lượt giao từng job cho Waker Supervisor chạy qua đêm; job nào xong mới sang job kế, job lỗi thì dừng và có morning report.**

---

## 1. Hiện trạng & khoảng trống

### 1.1 Waker đang có gì

- Contract `.waker/tasks.yaml`: tasks, constraints, phases, scope, verify/check, budget phase.
- `waker plan` (rules 0 token hoặc `--via opencode`), `waker lint` (fail closed nếu thiếu scope/verify, verify rỗng/trivial, phase budget vượt profile...).
- Engine/Phase: tự chọn phase hiện tại, ẩn task phase sau khỏi prompt, chỉ gửi task phase hiện tại cho worker, barrier giữa các phase, phase budget, `PROFILE overnight` (turn 45m, run 8h, verify 30m, freeze 15m, kicks 12).
- Supervisor: kick/wake, verify disk + exit codes, chống sửa test, phát hiện kẹt/thrash/contract tamper, cost guard, timeout, report/evidence.
- Chạy nền: `waker start --detach`, `waker stop`, `waker watch/status/report`, `waker serve` HTTP nhỏ (`/health`, `/status`, `/runs`, `/start`, `/stop`).
- Skill chatbox: `~/.opencode/skills/waker/SKILL.md`, `~/.claude/skills/waker/SKILL.md`; `@waker` là convention để AI trong chatbox gọi CLI Waker.

### 1.2 Khoảng trống

1. **Không có queue nhiều job/contract.** Mỗi run = một contract; hết run không tự chuyển sang prompt/job tiếp theo.
2. **Không có vòng đời queue**: draft → plan/lint → duyệt → chạy → lỗi/tạm dừng → resume → morning report.
3. **Không có night window / budget tổng / stop-on-failure giữa các job.**
4. **Không có cơ chế chống chạy trùng**: `run.lock` hiện tại chỉ khóa theo `run_id`, không khóa toàn repo; hai run khác `run_id` có thể cùng sửa một working tree.
5. **Chưa có hard-rule tách sub-phase nhỏ**: planner hiện tại có thể sinh phase nhiều task; injector chỉ gửi cả phase hiện tại, không tự tách phase to thành nhiều lần gửi.
6. **Skill chatbox chưa có chế độ “prepare all-nighter”** (mới chủ yếu là `waker plan --prompt` → `start`).
7. **Waker chưa tự động resume/reattach khi queue daemon chết**, vì chưa có queue daemon.

---

## 2. Kiến trúc & phân vai

```text
┌─────────────────────────────────────────────────────────────┐
│  Bạn (Product Owner)                                        │
│  - nêu mục tiêu lớn, ngân sách, khung giờ                   │
│  - duyệt plan/queue MỘT LẦN (arm)                           │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│  Architect / Lead AI (chatbox Claude/OpenCode hoặc Cockpit)  │
│  - đọc repo, docs, audit findings                            │
│  - viết .waker/queue.yaml (jobs + prompt + scope/verify)     │
│  - gọi `waker queue prepare/import`, đọc lint, trình bảng    │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│  Night Queue (thành phần mới trong Waker core)              │
│  - lưu queue.yaml + state.json + jobs/<id>/tasks.yaml        │
│  - khóa repo, chọn job kế tiếp theo thứ tự/depends_on        │
│  - kiểm tra window, budget tổng, stop-on-failure             │
│  - gọi Waker Supervisor cho từng job, chờ terminal state     │
│  - viết events.jsonl + morning report                         │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│  Waker Supervisor (GIỮ NGUYÊN)                              │
│  - chạy 1 contract/1 run/1 worker session                   │
│  - wake prompt = task phase hiện tại + evidence còn thiếu   │
│  - verify disk/test, kick, budget/timeout, report            │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│  Worker: OpenCode CLI / adapter (1 session cho mỗi run)      │
└─────────────────────────────────────────────────────────────┘
```

### 2.1 Nguyên tắc thiết kế

1. **Không viết lại Waker Engine.** Queue là lớp điều phối; Supervisor vẫn làm đúng việc hiện tại.
2. **Một working tree/repo = tối đa 1 Waker run active tại một thời điểm.** Queue chạy tuần tự; song song là future, chỉ khi có worktree riêng.
3. **Job = 1 contract = 1 run.** Mỗi job có `tasks.yaml` riêng đã freeze; không dùng chung `.waker/tasks.yaml` của repo.
4. **Plan/lint trước khi ngủ.** `queue run` chỉ chạy job đã `ready` + `armed`; không tự plan/lint giữa đêm (tránh tốn token/lỗi bất ngờ khi không có người).
5. **Không tự đoán scope/verify.** Thiếu dữ kiện → `needs_input`, không arm được.
6. **Sub-phase nhỏ là hard-rule**, không chỉ là lời khuyên trong prompt.
7. **Disk là sự thật.** Trạng thái queue ghi atomic; restart đọc lại file; không tin trạng thái trong RAM.
8. **Không auto-merge/deploy.** Queue chỉ chạy và báo cáo; merge vẫn do người.

### 2.2 Sub-phase và “gửi từng phần”

- **Trong 1 contract**: chia phase nhỏ `P1.1`, `P1.2`, ... Mỗi lần Waker gửi prompt chỉ có task của phase hiện tại; phase sau bị ẩn (đã hoạt động sẵn).
- **Giữa các job**: mỗi job/sub-phase có contract + run + session + report riêng; queue gửi job sau khi job trước `DONE`.
- **Khuyến nghị**: 1 job = 1 sub-phase = 1–3 task = 15–30 phút; nếu một phase có nhiều task không thể tách, tách thành nhiều job hoặc nhiều phase nhỏ trước khi arm.

---

## 3. Luồng người dùng & CLI

### 3.1 Flow A — việc lẻ (giữ nguyên)

```text
Bạn: @waker <prompt rõ scope/verify>
  → AI chat gọi waker plan/lint/start --detach
  → Waker Supervisor chạy 1 contract
  → xong, báo trạng thái
```

### 3.2 Flow B — All-Nighter

```text
1. Bạn: "@waker queue setup: sửa audit F1..F4 theo docs/..."
2. Architect AI đọc repo/docs, viết .waker/queue.yaml (nhiều job nhỏ).
3. AI gọi: waker queue prepare --repo . --file .waker/queue.yaml
   → queue plan/lint từng job, in bảng:
     job id | title | tasks/phase | budget | verify | status
     p1-1   | Fix F1 | 1 task      | 20m    | pnpm test ... | ready
     p1-2   | Test F1| 1 task      | 15m    | pnpm test ... | ready
     p1-3   | UI fix | 2 tasks     | 20m    | pnpm build    | needs_input: missing verify
4. Bạn xem bảng, sửa/yêu cầu AI sửa đến khi mọi job ready.
5. AI gọi: waker queue arm --all --repo .
6. Bạn: "ok chạy đêm" (hoặc AI chỉ arm sau khi bạn xác nhận).
7. AI gọi: waker queue run --detach --repo . --window 23:00-07:00 --max-total-cost 5
8. Sáng: waker queue report --morning --repo .
```

### 3.3 Lệnh CLI mục tiêu

Tất cả lệnh nhận `--repo .` (mặc định `.` khi đứng trong repo). Output người dùng thân thiện; `--format json` cho máy/Cockpit.

| Lệnh | Mục đích | Trạng thái |
|---|---|---|
| `waker queue add --prompt ...` hoặc `--tasks <file>` | Thêm 1 job vào `.waker/queue.yaml` (chưa plan/lint) | MVP |
| `waker queue import --file <.yaml>` | Nhập nhiều job từ night-plan YAML (gộp vào queue.yaml) | MVP |
| `waker queue prepare [--job <id>]` | Plan + lint + freeze contract cho job `draft`/`needs_input` | MVP |
| `waker queue list [--json]` | Bảng job + status + lint/plan | MVP |
| `waker queue show <id> [--json]` | Chi tiết job: spec, contract, lint, run/report | MVP |
| `waker queue arm (--all [--ready-only] | <id>...)` | Duyệt job `ready` để chạy; kiểm tra lại lint + `contract_hash` + `spec_hash`. Mặc định `--all` từ chối nếu còn job chưa ready; `--ready-only` arm các job ready, bỏ qua `needs_input` | MVP |
| `waker queue run [--detach] [--window HH:MM-HH:MM] [--max-total-cost N] [--continue-on-failure]` | Chạy queue daemon (nền hoặc foreground) | MVP |
| `waker queue status [--json]` | Trạng thái queue + job hiện tại + heartbeat/lock | MVP |
| `waker queue stop [--now]` | Dừng ngay job đang chạy (`stop_run`, kill process tree) + queue `stopped` | MVP |
| `waker queue pause` | Không start job mới; để job đang chạy xong rồi queue `paused` (reason `manual`), giữ các job còn lại ở `armed` | MVP (đề xuất) |
| `waker queue resume` | Khôi phục queue đã paused/stopped hoặc reattach job còn sống | MVP |
| `waker queue retry <id>` | Chạy lại job `failed`/`timeout`/`interrupted` bằng attempt mới (run_id mới, `attempt += 1`); giữ contract nếu hash hợp lệ | MVP |
| `waker queue report [--morning] [--json]` | Đọc/ghi morning report | MVP |
| `waker queue remove <id>` | Xóa job `draft`/`needs_input`/`done`/`failed` khỏi queue | Nên có |
| `waker queue unarm <id>` | Bỏ arm job chưa chạy | Nên có |
| `waker queue edit` | Sửa spec trực tiếp qua CLI | Để sau (sửa YAML rồi `prepare` lại) |

**Quy ước exit code CLI** (thống nhất với Waker):
- `0`: thành công.
- `2`: lỗi input/contract/lint/precondition (queue đang chạy, job không ready, window invalid, dependency cycle...).
- `1`: lỗi runtime (không có run, daemon chết, report lỗi...).

### 3.5 Giải thích thuật ngữ (để tránh nhầm)

- **Auto-wrap**: job viết `prompt`/`tasks_file` nhưng không khai báo `phases`. **ĐÃ CHỐT: KHÔNG dùng auto-wrap.** Hard-rule `require_phases: true`: mọi job/contract phải khai báo `phases` tường minh (kể cả job 1 task vẫn phải có phase, ví dụ `P1` budget `15m`). Thiếu phases → `prepare` trả `needs_input`, không tự bọc phase.
- **`queue pause` vs `queue stop`**:
  - `pause` = **mềm**: không start job mới; job đang chạy được để chạy xong (hoặc đến giữa các job thì dừng ngay); queue chuyển `paused`; các job còn lại vẫn `armed` để resume sau. Dùng khi muốn “tạm dừng đêm nay, để job hiện tại xong”.
  - `stop` = **cứng**: dừng ngay job đang chạy (`stop_run`, kill process tree worker), job thành `cancelled`, queue `stopped`, không start job kế. Dùng khi cần dừng khẩn cấp.
- **`queue resume` vs `queue retry <id>`**:
  - `resume` = tiếp tục queue đang `paused`/`stopped` (hoặc reattach job `running` còn sống). Không tạo attempt mới cho job đã failed.
  - `retry` = đưa một job đã `failed`/`timeout`/`interrupted` quay lại `armed` (hoặc `ready` rồi arm) để chạy **attempt mới** với run id mới; dùng khi job lỗi do nguyên nhân đã biết và muốn chạy lại.
  - **Auto-resume** (đã chốt): riêng trường hợp `interrupted` (crash/reboot giữa chừng), queue tự động chạy tiếp run bằng **detached**: gọi `daemon.start_detached(repo, ["--repo", str(repo), "--resume", run_id], run_id)` (hoặc CLI `waker start --resume <run_id> --detach`) — **không** dùng `waker resume <run_id>` vì lệnh đó là foreground, không có `--detach` (xem mục 7.5/7.10).

### 3.6 Cờ quan trọng của `queue run`

- `--detach`: tách process queue worker, trả `queue_id`/PID/log path; không giữ terminal.
- `--window 23:00-07:00`: cửa sổ chạy (giờ local); hỗ trợ qua nửa đêm; nếu ngoài cửa sổ lúc start → `waiting_window`; đến hết cửa sổ không start job mới, để job đang chạy hoàn tất.
- `--now`: bỏ qua window (chạy ngay), vẫn tôn trọng budget/failure rules.
- `--max-total-cost N`: trần cost toàn queue (USD), ghi đè settings.
- `--max-jobs N`: giới hạn số job chạy trong đêm.
- `--continue-on-failure`: override `stop_on_failure=true` của queue/job (chỉ nên dùng khi biết rõ).
- `--poll-interval S`: mặc định 2s hoặc 5s; dùng cho test/daemon.
- `--profile <name>`: ghi đè profile mặc định cho các job không có profile riêng.
- `--adapter/--model/--test`: fallback mặc định nếu job không ghi; setting queue ưu tiên hơn? Thứ tự: CLI > job > queue settings > Waker default (ghi rõ trong code).

---

## 4. Dữ liệu & storage

### 4.1 Cây file

```text
<repo>/.waker/
  queue.yaml                       # runtime spec do CLI/import ghi (nguồn tracked gợi ý: docs/night-queue.yaml)
  night-rules.yaml                 # (optional) hard-rules override cho repo
  queue/
    state.json                     # runtime state (atomic, do queue daemon ghi)
    manifest.yaml                  # SNAPSHOT queue.yaml lúc arm/run (freeze; daemon không reload queue.yaml)
    events.jsonl                   # append-only audit events của queue
    queue.lock                     # pid queue daemon + queue_id + token
    stop.request                   # marker dừng khẩn cấp (optional)
    report.md                      # morning report (cập nhật sau mỗi job)
    jobs/<job-id>/
      spec.json                    # snapshot spec job lúc prepare
      tasks.yaml                   # contract đã freeze/copy (không sửa sau prepare)
      lint.json                    # kết quả lint lần prepare gần nhất
  repo.lock                        # repo-level advisory lock dùng chung queue + manual start/run
  runs/<run_id>/                   # output hiện có của Waker Supervisor
  daemon/<run_id>.json             # record detached run hiện có
```

- `.waker/` đã được Waker exclude khỏi git; queue dùng cùng cơ chế `ensure_runtime_excluded`.
- **Nguồn plan nên được review/commit**: khuyến nghị Architect ghi plan vào file tracked như `docs/night-queue.yaml`, review/commit bình thường, rồi `waker queue import --file docs/night-queue.yaml` để tạo runtime `.waker/queue.yaml`. `.waker/queue.yaml` chỉ là runtime/spec đã import, có thể regenerate; manifest snapshot nằm ở `.waker/queue/manifest.yaml`.
- **Manifest freeze**: `queue arm` / `queue run` snapshot `queue.yaml` → `.waker/queue/manifest.yaml`, tính `spec_hash` (sha256 của manifest + order) và lưu vào `state.json`. Daemon **không reload `queue.yaml`** khi đang chạy; nếu user/AI sửa `queue.yaml` giữa đêm, daemon bỏ qua, ghi event/cảnh báo (`queue.spec_changed`), report nêu rõ. Muốn đổi job/order/spec: `queue stop` → sửa → `queue prepare` → `queue arm` → `queue run`. `queue arm` kiểm tra cả `contract_hash` từng job và `spec_hash`.
- **Job id**: regex `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`; cấm `..`, `/`, `\`, khoảng trắng; unique trong queue. Không dùng job id làm path ngoài `jobs/`.
- Queue id: `q-<8 hex>` sinh một lần khi tạo queue state/hoặc lần import đầu.

### 4.2 `.waker/queue.yaml` (declarative spec)

Người/Architect AI viết file này; queue CLI cũng có thể append từ `queue add/import`.

```yaml
version: 1
settings:
  default_profile: overnight
  adapter: opencode
  model: opencode-go/deepseek-v4.1-flash
  test: "pnpm test"
  stop_on_failure: true
  max_total_cost_usd: 5.0
  window: "23:00-07:00"          # optional
  max_jobs_per_night: 20
  poll_interval_sec: 2
jobs:
  - id: p1-1-fix-audit-f1
    title: "Fix audit F1: worktree root validation"
    prompt: "Fix F1 theo docs/reports/TECH_AUDIT_2026-12-17.md..."  # hoặc tasks_file
    scope: ["server/**"]
    verify: "pnpm test server/worktree-manager.test.mjs"
    via: opencode                 # rules | opencode (dùng khi prepare prompt)
    phases: auto                  # none | auto | manual (chỉ dùng khi plan từ prompt)
    profile: overnight
    max_cost_usd: 1.0
    max_kicks: 8
    depends_on: []
    on_failure: stop              # stop | continue
    enabled: true
  - id: p1-2-tests-f1
    title: "Add regression test for F1"
    tasks_file: ".waker/planned/p1-2-tasks.yaml"  # contract nguồn do architect viết
    profile: overnight
    max_cost_usd: 0.5
    depends_on: [p1-1-fix-audit-f1]
    on_failure: stop
```

Quy tắc:
- Mỗi job phải có **một trong hai**: `prompt` hoặc `tasks_file` (không cả hai, không thiếu).
- `prompt` cần `scope` + `verify` (hoặc có thể để trống nếu `via: opencode` sẽ điền; nếu `via: rules` mà thiếu metadata thì prepare sẽ báo `needs_input`).
- `tasks_file` đường dẫn tương đối theo repo; validate không thoát khỏi repo.
- Các field runtime (`status`, `run_id`, `error`...) **không** nằm trong `queue.yaml`; chúng nằm ở `state.json`. Queue CLI chỉ đọc spec từ `queue.yaml`.

### 4.3 `.waker/queue/state.json` (runtime)

```json
{
  "version": 1,
  "queue_id": "q-3f9a1c2b",
  "repo": "C:\\Users\\tuank\\adaptive-swarm-cockpit",
  "status": "running",
  "pause_reason": null,
  "created_at": "2026-12-17T14:00:00+00:00",
  "updated_at": "2026-12-17T14:22:10+00:00",
  "pid": 12345,
  "current_job_id": "p1-1-fix-audit-f1",
  "current_run_id": "a1b2c3d4",
  "window": {"start": "23:00", "end": "07:00"},
  "total_cost_usd": 0.0412,
  "jobs": {
    "p1-1-fix-audit-f1": {
      "status": "running",
      "title": "Fix audit F1: worktree root validation",
      "order": 1,
      "attempt": 1,
      "contract_path": ".waker/queue/jobs/p1-1-fix-audit-f1/tasks.yaml",
      "contract_hash": "sha256:...",
      "phase_count": 2,
      "task_count": 3,
      "run_id": "a1b2c3d4",
      "run_dir": ".waker/runs/a1b2c3d4",
      "report_path": ".waker/runs/a1b2c3d4/report.md",
      "started_at": "2026-12-17T14:20:00+00:00",
      "ended_at": null,
      "diagnosis": null,
      "exit_code": null,
      "cost_usd": 0.0,
      "kicks": 0,
      "error": null,
      "lint_errors": []
    },
    "p1-2-tests-f1": {
      "status": "armed",
      "order": 2,
      "depends_on": ["p1-1-fix-audit-f1"]
    }
  }
}
```

- Ghi bằng `write_json_atomic` (temp + `os.replace`); cập nhật sau mỗi transition, sau mỗi lần poll phát hiện thay đổi, và định kỳ heartbeat (mỗi 10–30s).
- `state.json` luôn là nguồn sự thật vận hành; nếu thiếu/corrupt → queue báo lỗi, không tự đoán.
- `jobs.<id>.status` là nguồn cho `queue status`; spec/title/order gốc lấy từ manifest snapshot + state.
- State bổ sung các field audit/runtime: `manifest_path` (`.waker/queue/manifest.yaml`), `spec_hash` (sha256 manifest+order), `armed_by`, `approved_at`, `jobs.<id>.attempt`, `jobs.<id>.resume_count` (reset 0 khi retry), `jobs.<id>.tokens` (`number|null`), `jobs.<id>.armed_by`/`approved_at`, `current_job_attempt`.

### 4.4 Events log

`.waker/queue/events.jsonl` — mỗi dòng JSON:

```json
{"ts":"...","event":"job.started","queue_id":"q-3f9a1c2b","job_id":"p1-1-fix-audit-f1","run_id":"a1b2c3d4"}
{"ts":"...","event":"job.finished","job_id":"p1-1-fix-audit-f1","diagnosis":"DONE","exit_code":0,"cost_usd":0.0412}
```

Tên event đề xuất:
`queue.imported`, `job.prepared`, `job.lint_failed`, `job.needs_input`, `job.armed`, `job.unarmed`,
`queue.run_started`, `queue.lock_busy`, `queue.waiting_window`, `queue.window_ended`, `queue.budget_exhausted`,
`job.started`, `job.heartbeat`, `job.finished`, `job.failed`, `job.timeout`, `job.cancelled`, `job.interrupted`,
`queue.failure_stop`, `queue.stopped`, `queue.completed`, `queue.resumed`, `queue.reconciled`.

---

## 5. Hard-rules & lint

### 5.1 File `.waker/night-rules.yaml` (optional, defaults trong code)

```yaml
version: 1
rules:
  require_phases: true              # queue contract phải có phases rõ ràng
  max_tasks_per_phase: 3
  max_phase_minutes: 30
  min_phase_minutes: 0              # 0 = không giới hạn dưới
  require_scope: true
  require_verify: true
  require_phase_budget: true
  max_tasks_total: 12
  max_kicks_per_phase: 3            # ghi chú/kiểm tra khi prepare (nếu engine hỗ trợ)
  default_profile: overnight
  stop_on_failure: true
  no_auto_merge: true
  allow_blind_without_vault: false
```

Defaults trong `queue_rules.py` giống bên trên; repo có thể override bằng `.waker/night-rules.yaml` (validate nghiêm, lỗi rule → fail closed).

### 5.2 Các rule được enforce ở đâu

| Rule | Enforce | Hành vi |
|---|---|---|
| `require_scope`, `require_verify`, verify không trivial/rỗng, scope không trùng | `planner.lint_contract` (đã có) + `queue_rules` | job `needs_input`, không arm được |
| `require_phases` | `queue_rules` | contract không có `phases` → lỗi `needs_input` (không auto-wrap); mọi task phải có `phase` hợp lệ |
| `max_tasks_per_phase` | `queue_rules` | phase > 3 task → lỗi, in rõ phase nào/task nào cần tách |
| `require_phase_budget`, `max_phase_minutes`, tổng budget + reserve ≤ profile.max_wall_clock | `queue_rules` + `budget.validate_phase_budget` | lỗi nếu thiếu budget hoặc vượt trần |
| Task phải có `phase` hợp lệ | `queue_rules` | lỗi nếu task không thuộc phase nào |
| `max_tasks_total` | `queue_rules` | lỗi/cảnh báo theo config |
| `allow_blind_without_vault` | `queue_rules` | từ chối nếu có task blind mà job không có `vault_id` |
| Contract không đổi sau prepare | `queue arm` + `queue run` | so `contract_hash`; mismatch → `needs_input`, dừng job đó |
| Future-phase tasks không được gửi | `injector.py` (đã có) | giữ nguyên test hiện tại + thêm test với sub-phase `P1.1/P1.2` |
| Không tự merge/deploy | queue code | không có lệnh merge/deploy trong queue |
| 1 active run/repo | queue daemon + scan `.waker/runs/*/run.lock` | nếu có run khác đang sống → không start, queue paused/failed rõ lý do |

### 5.3 Planner prompt cho sub-phase

Cập nhật `src/waker/llm_plan.py` (`META_PROMPT`) khi ở chế độ queue/night:
- Bắt buộc xuất `phases` với `id`, `name`, `budget` (ví dụ `15m`, `20m`).
- Mỗi phase **tối đa 3 task**; mỗi task 1 verify command chứng minh được; scope không trùng.
- Không gộp nhiều việc lớn vào 1 task; nếu prompt lớn hơn 12 task → tách thành nhiều job trong `queue.yaml` thay vì nhồi 1 contract.
- Nếu thiếu thông tin để đặt scope/verify → không bịa; trả về `questions`/lỗi để queue đánh dấu `needs_input`.

### 5.4 Quy tắc viết job/sub-phase cho Architect AI (skill)

1. Mỗi job = 1 sub-phase = 1–3 task, budget 15–30 phút.
2. Không bao giờ đưa cả kế hoạch lớn vào 1 prompt/1 phase.
3. Mọi task có `scope` (glob) + `verify` (lệnh thật trong repo).
4. Task phụ thuộc nhau xếp theo phase order; dependency giữa job dùng `depends_on`.
5. Việc mơ hồ → ghi câu hỏi vào `needs_input`, không tự đoán.
6. Qua đêm phải có `profile: overnight`, `max_cost_usd`, `max_total_cost_usd`, dừng khi lỗi.
7. Không giao merge main/deploy/credentials cho queue.

---

## 6. State machine

### 6.1 Queue status

```text
idle ──arm──▶ armed ──run──▶ running ──done all──▶ completed
                              │  │
                              │  ├─ job fail + stop_on_failure ─▶ failed
                              │  ├─ user stop queue.stop ───────▶ stopped
                              │  ├─ window kết thúc/budget ─────▶ paused (pause_reason)
                              │  └─ ngoài window lúc start ──────▶ waiting_window
                              │                                      │
                              └──── queue.resume / run lại ◀────────┘
waiting_window ──đến giờ──▶ running
failed/paused/stopped ──resume (còn armed jobs)──▶ running
```

**Queue status enum:** `idle`, `armed`, `waiting_window`, `running`, `paused`, `completed`, `completed_with_errors`, `failed`, `stopped`.
- `paused` có `pause_reason`: `window_ended`, `budget_exhausted`, `external_run`, `interrupted`, `manual` (pause chủ động bởi người).
- `completed_with_errors`: dùng khi `continue_on_failure=true` và có job fail nhưng không còn job nào chạy được.

### 6.2 Job status

```text
draft ──prepare ok──▶ ready ──arm──▶ armed ──run──▶ running ──DONE──▶ done
  │                       │                           │
  └─prepare fail──▶ needs_input                       ├─TIMEOUT──▶ timeout
                                                   │   ├─BREAKER/BLOCKED/SUSPECT_TEST/...──▶ failed
                                                   │   ├─user stop──▶ cancelled
                                                   │   └─daemon/worker chết──▶ interrupted
armed ──dependency fail/cancel──▶ blocked
```

**Job status enum:** `draft`, `ready`, `needs_input`, `armed`, `running`, `done`, `failed`, `timeout`, `cancelled`, `interrupted`, `blocked`, `skipped`.
- `skipped` chỉ dùng cho job có `enabled: false` (bị loại khỏi lúc prepare/arm, không chạy, hiển thị trong report); job phụ thuộc job `skipped` bị `blocked`.
- `queue arm` mặc định `--all` từ chối toàn bộ nếu còn job `needs_input`/chưa ready; `--ready-only` chỉ arm các job `ready`, bỏ qua `needs_input` (ghi rõ trong output/report).
- Mỗi lần arm ghi audit vào state: `armed_by` (OS user hoặc env `WAKER_OPERATOR`), `approved_at` ISO timestamp, `spec_hash`, `contract_hash` từng job.

### 6.3 Map Waker terminal state → job status

Waker ghi `.waker/runs/<run_id>/run.json` với `status` (`running` / `DONE` / `TIMEOUT` / `BREAKER` / ... / `aborted`) và `diagnosis`, `ended_ts`, `cost_usd`, `kicks`, `phase_statuses`, `report` file.

| Waker kết quả | Job status | Queue mặc định (`stop_on_failure=true`) | Queue nếu `on_failure: continue` |
|---|---|---|---|
| `DONE` (exit 0) | `done` | chạy job kế tiếp | chạy job kế tiếp |
| `TIMEOUT` (exit 7) | `timeout` | dừng queue (`failed`/paused reason) | đánh dấu job timeout, xét job kế (nếu dep fail → blocked) |
| `BREAKER`, `BLOCKED`, `SUSPECT_TEST`, `CONTRACT_TAMPER`, `SLOP`... | `failed` | dừng queue | đánh dấu job failed, xét job kế |
| `aborted` (do queue stop) | `cancelled` | queue `stopped` | queue `stopped` (stop luôn dừng cả queue) |
| Waker chết giữa chừng / không có terminal state | `interrupted` | queue `paused` reason `interrupted` | queue `paused` (vẫn dừng để người xem) |
| Dependency của job không `done` | `blocked` | bỏ qua job đó, ghi report | bỏ qua job đó, ghi report |

- Queue đọc `run.json` (không tin PID đơn thuần): terminal khi `ended_ts != null` và `diagnosis != null` (hoặc lock chết + state terminal).
- Nếu Waker process đã chết nhưng `run.json` chưa terminal → `interrupted`; không tự coi là done.

### 6.4 Chọn job kế tiếp

- Duyệt job theo `order` tăng dần (thứ tự trong queue.yaml); bỏ qua job có `enabled: false`.
- Chỉ xét job `armed`; tất cả `depends_on` phải ở trạng thái `done`.
- Nếu một dependency là `failed`/`timeout`/`cancelled`/`interrupted`/`blocked` → job chuyển `blocked`, không chạy.
- Nếu không còn job `armed` nào chạy được:
  - có job `done` + không có failure → `completed`;
  - có failure + `continue_on_failure` → `completed_with_errors`;
  - còn job `blocked` do dependency fail → `completed_with_errors`/`failed` tùy policy, ghi rõ report.
- Cycle dependency bị phát hiện lúc `prepare`/`arm` (tham chiếu vòng, id không tồn tại).

---

## 7. Backend chi tiết

### 7.1 Module layout đề xuất

```text
src/waker/
  queue.py            # loader/saver, dataclasses, state machine, lock, daemon loop, selection,
                      # window/budget, run monitor, reconcile, report
  queue_rules.py      # hard-rule validation (night rules) gọi sau planner.lint_contract
  queue_report.py     # render morning report md/json (có thể để trong queue.py nếu gọn)
  cli.py              # thêm cmd_queue_* và dispatch
  cli_parser.py       # thêm subparser `queue` + các subcommand + `_worker` hidden
  daemon.py           # (Phase 3) HTTP endpoints queue; thêm spawn helper dùng chung
  llm_plan.py         # cập nhật META_PROMPT cho subphase/queue mode
  planner.py          # giữ lint hiện có; thêm optional queue rule hook
  skill_templates/    # cập nhật opencode/claude/gemini/generic SKILL/AGENTS
tests/
  test_queue_store.py         # atomic state, schema, ids, locks
  test_queue_rules.py         # night hard-rules + planner subphase
  test_queue_window.py        # window logic (qua đêm, biên giờ, --now)
  test_queue_runner.py        # fake agent happy/fail/timeout/continue/deps/stop
  test_queue_reconcile.py     # crash/restart/reattach/interrupted/stop
  test_queue_cli.py           # parser, commands, exit codes, json output
  test_queue_report.py        # morning report md/json
  test_skill_queue.py         # skill templates có hướng dẫn all-nighter (string checks)
```

### 7.2 Dataclasses / schema

```python
@dataclass
class QueueSettings:
    default_profile: str = "overnight"
    adapter: str = "opencode"
    model: str | None = None
    test: str | None = None
    stop_on_failure: bool = True
    max_total_cost_usd: float = 0.0       # 0 = không giới hạn
    window: str | None = None             # "HH:MM-HH:MM"
    max_jobs_per_night: int = 0           # 0 = không giới hạn
    poll_interval_sec: float = 2.0

@dataclass
class QueueJobSpec:
    id: str
    title: str = ""
    prompt: str | None = None
    tasks_file: str | None = None
    scope: list[str] = field(default_factory=list)
    verify: str | None = None
    via: str = "rules"                    # rules | opencode
    phases: str = "auto"                  # none | auto | manual (cho planning)
    profile: str | None = None
    adapter: str | None = None
    model: str | None = None
    test: str | None = None
    max_cost_usd: float = 0.0
    max_kicks: int | None = None
    depends_on: list[str] = field(default_factory=list)
    on_failure: str = "stop"              # stop | continue
    enabled: bool = True
```

`QueueState`/`QueueJobState` tương ứng `state.json`; load/save qua `write_json_atomic`; validate version/type khi đọc; nếu file hỏng trả lỗi rõ (không silent reset).

### 7.3 Prepare / freeze contract

1. Load `.waker/queue.yaml`. Nếu file chưa có → `draft`; `queue add/import` tạo/cập nhật.
2. Với từng job `draft`/`needs_input` (hoặc `--job`):
   - Nếu `tasks_file`: đọc file bằng `planner.load_contract(path)`; path phải nằm trong repo; copy nội dung chuẩn hóa (hoặc file gốc) vào `.waker/queue/jobs/<id>/tasks.yaml`.
   - Nếu `prompt`:
     - `via: rules` → `planner.parse_prompt(prompt)` rồi áp metadata `scope`/`verify` từ job nếu có.
     - `via: opencode` → `llm_plan.generate_contract(prompt, repo, model=...)` (một planning turn; cần model/binary; lỗi → `needs_input`, không crash queue).
     - Ghi YAML vào job dir.
   - Lint theo thứ tự:
     1. `planner.lint_contract(bundle, repo=repo)` (hiện có; fail closed).
     2. `queue_rules.validate_night_contract(bundle, rules, profile=job.profile or settings.default_profile)` (phases bắt buộc — không auto-wrap, budget, max tasks/phase, phase field, scope/verify, blind/vault...).
   - Nếu OK: `contract_hash = sha256(tasks.yaml)`, lưu `spec.json`, `lint.json`, job status `ready`.
   - Nếu lỗi: lưu `lint.json` (`errors`, `warnings`, `questions`); job status `needs_input`; in rõ cách sửa; **không arm được**.
3. Không tự sửa scope/verify của user; có thể in gợi ý dùng `via: opencode` hoặc sửa tay.

### 7.4 Queue lock & single-instance

- Lock file `.waker/queue/queue.lock`: PID, thời điểm, queue_id, token; tạo bằng `os.open(..., O_CREAT | O_EXCL)`.
- Nếu lock tồn tại: đọc PID; nếu `winproc.pid_alive(pid)` → từ chối `queue run`/`queue resume` (exit 2) hoặc báo queue đang chạy; nếu PID chết (stale) → ghi event `queue.lock_stale`, xóa rồi tiếp tục.
- Khi daemon dừng bình thường/exception → release lock trong `finally`.
- `queue stop` đọc lock PID để biết daemon sống; nếu daemon chết mà job vẫn `running` → gọi `stop_run` cho Waker run (nếu còn sống) rồi reconcile.

### 7.5 Quản lý Waker run con

- **Tạo run:** queue gọi trực tiếp `daemon.start_detached(repo, run_args, run_id=run_id)` (hoặc subprocess `python -m waker start --detach ... --run-id ...` nếu muốn tách tuyệt đối; ưu tiên `start_detached` để dùng chung logic Windows `DETACHED_PROCESS`/log record).
- `run_args` build từ job/settings:
  - `--repo <repo>`
  - `--tasks <queue jobs/.../tasks.yaml>` (contract đã freeze)
  - `--adapter <adapter> --model <model>`
  - `--test <test>` (nếu có)
  - `--profile <profile>` (mặc định `overnight`)
  - `--max-kicks <n>`, `--max-cost <budget>` với `budget = min(job.max_cost_usd nếu > 0, remaining_total nếu total cap > 0)`; nếu `remaining_total <= 0` → không start job, queue `paused` reason `budget_exhausted` (xem mục 7.8).
  - `--run-id <run_id>` (new_run_id hoặc `q...` an toàn; dùng `new_run_id()` lưu vào state)
  - Các flag override timeout nếu job khai báo tương lai.
- **Repo-level advisory lock:** trước khi spawn job, queue acquire `.waker/repo.lock` (owner `queue`, `queue_id`, `run_id`, token) và truyền token qua env nội bộ cho Waker child adopt; manual `waker start/run` dùng cùng lock và từ chối nếu lock còn sống (xem mục 7.6). Nếu spawn fail, queue release lock.
- **Không dùng shell** để tránh injection; mọi arg là list.
- **Monitor:**
  - Poll `RunPaths(repo, run_id).state` (`run.json`) mỗi `poll_interval_sec`.
  - Cập nhật heartbeat/state queue; nếu `state.ended_ts` và `state.diagnosis` → terminal.
  - Nếu `run.lock` không còn + Waker process PID (từ `.waker/daemon/<run_id>.json`, fallback `run_lock_pid(paths)`) chết + chưa terminal → chờ grace ngắn (vài giây) đọc lại; nếu vẫn không terminal → `interrupted`.
  - Đọc `cost_usd`, `kicks`, `diagnosis`, `status`, `phase_statuses` từ `run.json`; tokens **best-effort** cộng từ ledger/events nếu có, thiếu ghi `null/unknown` (run.json hiện không có field tokens). Report path `.waker/runs/<run_id>/report.md`.
- **Stop:**
  - `queue stop` hoặc marker `.waker/queue/stop.request`: daemon gọi `stop_run(repo, run_id)` (kill process tree như Waker hiện có), chờ terminal/grace, cập nhật job `cancelled`, queue `stopped`; ghi report.
  - Fallback khi `.waker/daemon/<run_id>.json` thiếu/hỏng nhưng `.waker/runs/<run_id>/run.lock` còn PID sống: đọc PID từ `run_lock_pid(paths)` và kill_tree(pid), mark state aborted/cancelled; ghi event `queue.stop_fallback_lock`.
  - `queue stop --now`: nếu daemon không phản hồi trong Ns, CLI tự gửi fallback stop_run/run.lock cho current_run_id rồi mark; kill queue daemon tree.
- **Auto-resume khi `interrupted` (đã chốt):**
  - Mặc định `auto_resume_interrupted: true`; `max_auto_resumes: 2` (cấu hình được trong queue settings/night-rules.yaml). Khi phát hiện job `interrupted` (Waker chết giữa chừng, `run.json` chưa terminal): queue gọi **detached** `daemon.start_detached(repo, ["--repo", str(repo), "--resume", run_id], run_id)` (tương đương `waker start --resume <run_id> --detach`; **không** dùng `waker resume <run_id>` vì đó là foreground, không có `--detach`), tăng `resume_count`, ghi event `job.auto_resumed`, rồi monitor tiếp như bình thường.
  - Trước khi resume: kiểm tra `run.lock` stale (PID chết) và dọn lock nếu cần; kiểm tra contract hash còn khớp; nếu state không còn resumable / vượt `max_auto_resumes` / resume thất bại / lại bị interrupted lần nữa → job `interrupted`, queue `paused` reason `interrupted`, báo report để người xử lý.
  - Terminal failure/timeout (`BREAKER`, `TIMEOUT`, `SUSPECT_TEST`...) **không** auto-resume; chỉ retry bằng lệnh rõ ràng `queue retry <id>`.
- **`queue retry <id>` (có trong MVP):** chuyển job `failed`/`timeout`/`interrupted` về `ready`/`armed` với `attempt += 1`, **reset `resume_count = 0`** cho attempt mới (giữ `max_auto_resumes` per attempt), giữ contract cũ nếu hash hợp lệ; nếu contract lỗi/đổi thì phải `prepare` lại.
- **`queue resume`:** dùng cho queue `paused`/`stopped` (do window/budget/stop) để tiếp tục các job còn `armed`; với job đang chạy còn sống thì reattach (mục 7.10). Không tự chạy lại terminal failure.

### 7.6 Repo-level advisory lock dùng chung queue + manual run (không còn TOCTOU best-effort)

Thiết kế chính thức trong MVP:
- Thêm helper `acquire_repo_lock(repo, {kind, owner_id, run_id, queue_id})` / `release_repo_lock` / `repo_lock_info` trong `state.py` cho file `.waker/repo.lock` (JSON: `pid`, `kind: "manual"|"queue"`, `owner_id`, `run_id`, `queue_id`, `token`, `created_at`). Tạo atomic `O_CREAT|O_EXCL`; nếu lock tồn tại và PID còn sống → từ chối với thông tin owner; nếu PID chết → stale, ghi event, thay thế.
- **Manual `waker start` / `waker run`** đều phải acquire repo lock:
  - Foreground `run`: process hiện tại giữ lock, release trong `finally`.
  - Detached `start`: parent acquire lock + token, spawn child với env `WAKER_REPO_LOCK_TOKEN`, cập nhật `pid` lock sang child pid ngay khi có `record.pid`; child adopt lock (verify token, rewrite pid) và release khi kết thúc. Nếu spawn fail → parent release.
- **Queue trước mỗi job:** acquire repo lock (`kind: "queue"`, `queue_id`, `run_id`, token) trước khi start child; nếu lock live thuộc manual run khác → **không start**, queue `paused` reason `external_run`, report/event. Spawn Waker child với env token để child adopt; child release khi terminal. Nếu spawn fail → queue release. Giữa các job lock được release; nếu user chạy tay giữa 2 job, queue job kế sẽ thấy lock live và pause `external_run` (an toàn, không giành working tree).
- **Reattach:** nếu queue daemon chết còn Waker child sống, lock thuộc child (pid sống); queue mới monitor không cần acquire lại; trước job kế mới acquire. Nếu lock stale → dọn.
- **Queue stop fallback:** `stop_run` ưu tiên `.waker/daemon/<run_id>.json`, fallback `run_lock_pid(paths)` (và repo.lock nếu cần) để kill đúng process tree.
- Vẫn giữ kiểm tra bổ sung: trước khi start job, nếu có `run.lock` PID sống của run khác trong `.waker/runs/*/` (trường hợp legacy/manual cũ chưa dùng repo lock) → pause `external_run`.
- Test bắt buộc: manual start vs queue start race; detached start adopt lock; stale lock; child exit release; queue stop fallback khi thiếu daemon record.

### 7.7 Window logic

Hàm thuần `window_state(now_local, start, end) -> ("inside", "outside") + next_start/next_end`:
- Parse `HH:MM`; validate; nếu `start < end`: cửa sổ trong ngày; nếu `start > end`: cửa sổ qua đêm (ví dụ 23:00–07:00); `start == end` báo lỗi.
- Tại `queue run`:
  - Không có window → chạy ngay.
  - Ngoài window → status `waiting_window`; log/event; sleep đến `next_start` (kiểm tra định kỳ để phản hồi stop request); nếu `--now` → bỏ qua window.
  - Trong window → chạy job.
- Trước khi start mỗi job mới: nếu đã ra ngoài window hoặc `now + min_job_estimate` vượt end? MVP đơn giản: nếu ngoài window → không start job mới; queue `paused` reason `window_ended`; job đang chạy vẫn để hoàn tất (không giết giữa turn).
  - Optional future: `--hard-window` dừng cả job đang chạy khi hết giờ; mặc định an toàn là để job hiện tại xong.
- Khi job đang chạy mà hết window: monitor tiếp tục đến terminal; sau đó không start job kế, ghi report, status `paused` (`window_ended`), **daemon exit** (MVP: một queue run = một đêm).
- Nếu tất cả job xong trước khi hết window → `completed`; daemon exit.
- **Multi-night semantics (đã chốt cho MVP):** hết window → queue `paused` reason `window_ended`, các job còn lại giữ `armed`, daemon exit; **không tự thức đêm sau**. Đêm sau user chạy `waker queue resume` / `waker queue run` (hoặc Windows Task Scheduler gọi lại). Tự động lập lịch nhiều đêm liên tiếp (`--auto-next-night`/Task Scheduler integration) để Phase 2; report ghi rõ “còn N job armed cho đêm sau”.

### 7.8 Budget & cost

- Per-job: `max_cost_usd` truyền vào Waker (`--max-cost`); Waker tự dừng job khi vượt (BREAKER) và ghi diagnosis.
- Queue-level: `max_total_cost_usd` + tổng `sum(job.cost_usd)` cộng dồn sau mỗi job. **Clamp ngân sách trước mỗi job:** `remaining = cap - total_cost`; nếu `remaining <= 0` → `paused` reason `budget_exhausted`, không start; nếu job có `max_cost_usd > 0` thì truyền `--max-cost min(job.max_cost_usd, remaining)`; nếu job không đặt cap (`0`/unlimited) thì truyền `--max-cost remaining` để total cap vẫn được enforce. Test bắt buộc: còn `$0.10`, job kế `max_cost_usd: 1.0` → passed CLI `--max-cost 0.10`, không vượt cap; job unlimited + total cap còn `$0.10` → `--max-cost 0.10`.
- **Cost & token tracking (đã chốt: có):**
  - `cost_usd`: đọc trực tiếp từ `run.json` (đã có field `cost_usd`), cộng dồn per job/total; nếu provider/adapter không báo cost (0/unknown) ghi rõ `unknown/0` trong report và dựa vào time/phase/kick budget; không tự bịa số tiền.
  - `tokens`: **best-effort**, cộng từ ledger/events nếu adapter có; `run.json` hiện **không có** field tokens nên thiếu thì ghi `null/unknown`, không hứa chính xác per job. Token limit để Phase 2.
- Không thể cắt giữa turn nếu adapter/Waker không cung cấp cost realtime; Waker hiện đọc cost sau turn; queue dựa vào Waker cost guard trong từng run.
- `max_jobs_per_night`: đếm số job đã start trong queue run hiện tại; đạt trần → `paused` reason `max_jobs_reached` (hoặc coi như `window_ended`).
- `--max-total-cost 0`/không set = không giới hạn (cảnh báo nếu qua đêm mà không đặt).

### 7.9 Failure policy

- Queue-level `stop_on_failure` default `true`; job-level `on_failure: stop|continue`.
- Thứ tự ưu tiên: CLI `--continue-on-failure` (biến thành false stop) > job `on_failure` > queue setting > default stop.
- Khi job fail/timeout:
  - `stop`: queue status `failed`, giữ các job `armed` còn lại (không đổi thành failed), ghi `failure_stop`, report; daemon exit code khác 0? CLI foreground trả 2/1; detached status qua `queue status`.
  - `continue`: job `failed`/`timeout`; các job phụ thuộc trực tiếp/gián tiếp chuyển `blocked`; chạy job kế không phụ thuộc; cuối cùng `completed_with_errors`.
- Không tự retry job fail/timeout trong MVP (terminal); retry là lệnh rõ ràng của người (`queue retry`/`prepare` lại). Riêng `interrupted` do crash được **auto-resume mặc định** theo mục 7.5.

### 7.10 Crash / restart / reconcile

Khi `queue run` hoặc `queue resume` khởi động:
1. Acquire queue lock (stale check).
2. Load `state.json`; nếu status `running`/`waiting_window`:
   - `current_job_id` có `current_run_id`:
     - Waker `run.json` terminal → cập nhật job done/failed/timeout, rồi tiếp tục queue loop bình thường.
     - Waker `run.lock` PID còn sống (process Waker còn chạy dù queue daemon chết) → **reattach**: ghi event `queue.reconciled_running`, tiếp tục monitor run đó; không start run mới.
     - Waker PID chết, `run.json` chưa terminal → job `interrupted`; **auto-resume mặc định BẬT** (xem mục 7.5): queue gọi detached `start_detached(repo, ["--repo", str(repo), "--resume", run_id], run_id)` (CLI tương đương `waker start --resume <run_id> --detach`; không dùng `waker resume` foreground), tăng `resume_count`, ghi event `job.auto_resumed`, rồi monitor tiếp; quá `max_auto_resumes` hoặc resume lỗi → queue `paused` reason `interrupted`, ghi report.
     - Không có `run.json`/run dir → job `interrupted`; thử auto-resume nếu có run state; nếu không → queue paused/interrupted.
   - Nếu status `waiting_window` cũ → tính lại window hiện tại.
2b. **Manifest check:** đọc `.waker/queue/manifest.yaml` + `spec_hash` lưu trong state; nếu thiếu/mismatch/không đọc được → không start job, queue `paused`/`needs_input` ghi rõ; **không reload `.waker/queue.yaml`** giữa run (nếu `queue.yaml` bị sửa, chỉ ghi event `queue.spec_changed`/report cảnh báo; muốn áp dụng phải stop → prepare → arm).
3. Reset `pid` queue; ghi event `queue.resumed` nếu trước đó paused/stopped.
4. Nếu state corrupt → báo lỗi, không tự xóa; user có thể `queue stop`/inspect.
5. Mỗi queue run = một đêm (MVP): hết window → queue `paused` (`window_ended`), daemon exit; không tự lập lịch đêm sau. User đêm sau chạy `queue resume`/`queue run` (hoặc Task Scheduler gọi), queue tiếp tục các job còn `armed`.

### 7.11 Report & status

- `.waker/queue/report.md` được tạo/cập nhật sau mỗi job và khi queue kết thúc; nội dung:
  - Queue ID, repo, trạng thái, start/end, window, tổng cost/kicks, số job done/failed/timeout/blocked.
  - Bảng job: order, id, title, status, diagnosis, exit, duration, kicks, cost, run_id, report path.
  - Blockers: lint errors, câu hỏi `needs_input`, dependency cycles, run ngoài đang active.
  - Next actions: mở report run lỗi, sửa job rồi `queue prepare/arm`, hoặc `queue resume`.
- `queue status --json` trả state + bảng job tóm tắt + lock/daemon alive + current job run state (gộp từ run.json nếu đang chạy).
- `queue report --morning --json` xuất cùng dữ liệu dạng JSON cho Cockpit/notify.
- Optional Phase 2: tích hợp `waker watch` / `dashboard.py` hiển thị queue board; notification dùng `notify.py` nếu đã cấu hình.

### 7.12 Log/redaction/security

- Queue log `.waker/logs/queue-<queue_id>.log` (detached) chỉ ghi metadata/trạng thái, không ghi secret/prompt nhạy cảm; prompt lưu trong `spec.json`/`tasks.yaml` như Waker hiện tại (cùng repo runtime `.waker/` đã exclude).
- Không truyền prompt qua shell; `subprocess` dùng list args; giữ nguyên cơ chế `run_live`/adapter của Waker.
- Validate mọi path (tasks_file, job id, report path) nằm trong repo; chống path traversal/symlink ra ngoài.
- Daemon HTTP (Phase 3) phải yêu cầu bearer token nếu bind ngoài loopback (đã có cơ chế `resolve_token`); route queue cũng phải qua auth; không mở endpoint chạy lệnh tùy ý ngoài queue đã validate.
- `queue arm` không tự chạy; tách biệt rõ `prepare` (AI được phép) / `arm` (người duyệt) / `run` (daemon).
- Không xóa lock/state của queue khác; không kill process ngoài Waker run hiện tại.

---

## 8. Tích hợp skill chatbox (Claude Code / OpenCode CLI / generic)

Cập nhật cả 3 template trong `src/waker/skill_templates/` (và sync/install lại bằng `waker setup` hoặc `install-skill`).

### 8.1 Hành vi mong muốn

- `@waker <prompt>` → giữ flow cũ: plan (`--phases none`/auto), lint, nếu task nhỏ rõ thì start; không thay đổi.
- **`@waker queue setup <mục tiêu>`** (alias tương đương: `@waker-queue-setup <mục tiêu>`): trigger chính thức cho Architect tạo night queue. Chỉ dùng một skill Waker duy nhất (không tạo skill rời); format YAML cố định do skill + hard-rules quyết định, Architect chỉ điền nội dung.
  1. **Grill-Me ngân sách/thời gian** (mục 8.3): nếu user chưa nêu, hỏi tối đa 3 câu blocking trong 1 lượt (cost cap, window/thời gian chạy, failure policy); không hỏi lặt vặt.
  2. Architect mode: đọc repo/docs liên quan, chia thành job/sub-phase nhỏ; **bắt buộc có phases tường minh** (không auto-wrap), mỗi phase ≤3 task, budget 15–30m, `scope` + `verify`, `depends_on`, `max_cost_usd`, `profile overnight`.
  3. Ghi/cập nhật `.waker/queue.yaml` (hoặc file plan tạm rồi `queue import`).
  4. Chạy `waker queue prepare --repo .` (nếu job dùng LLM planner: dùng `--via opencode` theo config).
  5. In bảng job + budget/cost/time dự kiến + lint errors + câu hỏi; **không tự arm/run** nếu còn `needs_input` hoặc khi user chưa duyệt.
  6. Hỏi đúng một câu: `Chạy qua đêm? (ok / sửa)` — chỉ `ok`/`1`/`chạy` mới coi là duyệt.
  7. Khi duyệt: `waker queue arm --all --repo .` rồi `waker queue run --detach --repo . --window <...> --max-total-cost <...>`; trả `queue_id`/PID, lệnh `waker queue status`, `waker queue report --morning`.
- `@waker queue status` / `@waker queue report`: chỉ đọc, không mutate.
- `@waker queue stop` / `@waker queue pause` / `@waker queue resume` / `@waker queue retry <id>`: gọi đúng lệnh CLI, báo trạng thái thật.
- Nếu user sửa plan bằng lời: sửa `queue.yaml`, gọi `queue prepare` lại, in bảng mới, hỏi duyệt lại.
- Không tự bịa `scope`/`verify`; không đưa toàn bộ phase lớn vào 1 job; không tự merge/deploy.
- Nếu skill chưa cài/không load: user vẫn có thể gõ trực tiếp `Dùng skill waker: ...` hoặc gọi CLI tay; tài liệu ghi rõ.

### 8.3 Grill-Me cho Night Queue (ngân sách & thời gian)

Mở rộng Grill-Me hiện có (chỉ hỏi khi thiếu thông tin blocking; tối đa 3 câu, 1 lượt, không hỏi preference):

1. **Ngân sách cost tối đa cho cả đêm** (USD): `max_total_cost_usd` + per-job cap mặc định (ví dụ `$1/job`, `$3/night`). Nếu user không nêu, đề xuất default an toàn theo `.waker/night-rules.yaml` và hỏi xác nhận; không hứa “cost dự kiến chính xác” vì Waker chỉ biết cost thực sau turn (provider không báo cost → ghi unknown/0, dựa vào time/kick budget).
2. **Thời gian chạy**: window `HH:MM-HH:MM` (ví dụ `23:00-07:00`) + giới hạn mỗi phase (15–30m) và profile (`overnight`). Hỏi nếu user chưa nói; nếu user nói “tùy” thì ghi preference và dùng default an toàn, hiển thị rõ trong bảng duyệt.
3. **Chính sách khi lỗi**: mặc định dừng cả queue khi một job fail/timeout (`stop_on_failure=true`); hỏi có muốn `continue_on_failure` không nếu có nhiều job độc lập.

Sau khi có câu trả lời, Architect in **bảng duyệt** gồm: job id/title, số phase/task, budget thời gian, max cost/job, tổng cost cap, window, failure policy, lint status; chỉ khi user trả lời `ok`/`1`/`chạy` mới `arm` + `run`. Nếu user từ chối/không trả lời, dừng ở `ready` (chưa arm).

### 8.2 Ví dụ hội thoại

```text
User: @waker queue setup: sửa F1, F2 trong audit Cockpit và thêm test

AI: Mình đề xuất 3 job (profile overnight, max total $3):
    J1 Fix F1  (P1.1, 1 task, 20m, verify pnpm test ...)  ready
    J2 Test F1 (P1.2, 1 task, 15m, verify pnpm test ...)  ready
    J3 Fix F2  (P1.3, 2 tasks, 25m, verify pnpm build)     needs_input: thiếu verify cho T2
    Chạy qua đêm? (ok / sửa)

User: sửa J3 thêm verify pnpm test server/worktree-manager.test.mjs
AI: [cập nhật queue.yaml, prepare lại] J3 ready. Chạy qua đêm? (ok / sửa)
User: ok
AI: [queue arm --all; queue run --detach --window 23:00-07:00 --max-total-cost 3]
    Queue q-xxxx đang chạy nền. Xem: waker queue status --repo .; sáng: waker queue report --morning
```

---

## 9. HTTP API dự phòng (Phase 3 — cho Cockpit/Adaptive Swarm)

MVP chỉ cần CLI; khi nối Cockpit, mở rộng `waker serve` (cùng auth bearer/loopback như hiện tại):

| Method | Route | Body/Query | Trả về |
|---|---|---|---|
| GET | `/queue/status` | `?repo=...` | JSON giống `queue status --json` |
| GET | `/queue/report` | `?repo=...&format=md|json` | report |
| POST | `/queue/import` | `{repo, file}` hoặc `{repo, yaml}` | summary prepare (không tự arm) |
| POST | `/queue/prepare` | `{repo, job?}` | danh sách kết quả lint/ready/needs_input |
| POST | `/queue/arm` | `{repo, jobs: ["all"]|[...]}` | trạng thái sau arm |
| POST | `/queue/run` | `{repo, detach, window?, max_total_cost?, continue_on_failure?}` | `queue_id`, daemon record hoặc chạy foreground? (HTTP chỉ detach) |
| POST | `/queue/stop` | `{repo, now?}` | `{stopped, queue_status}` |
| POST | `/queue/resume` | `{repo}` | trạng thái |

- Không có endpoint nào bypass `prepare`/`arm`/lint hard-rules.
- **Repo validation (bắt buộc):** mọi endpoint `/queue/*` chỉ chấp nhận `repo` nằm trong **allowed roots** cấu hình khi start `waker serve` (mặc định chỉ đúng repo được serve, ví dụ `--repo` hoặc `--allow-repo` repeatable); canonicalize path (`Path.resolve()` + kiểm tra symlink), từ chối path ngoài allowlist bằng 400/403. Không cho client chọn filesystem tùy ý chỉ bằng query `?repo=...`.
- Auth: dùng `resolve_token`/`is_loopback_host` hiện có; yêu cầu token nếu không loopback; log không ghi token. Auth + allowlist repo là hai lớp độc lập.

---

## 10. Kịch bản mô phỏng (worked examples)

### 10.1 Kịch bản 1 — Happy path 2 job qua đêm

**Input `.waker/queue.yaml`:**

```yaml
version: 1
settings:
  default_profile: overnight
  adapter: opencode
  model: opencode-go/deepseek-v4.1-flash
  test: "pnpm test"
  stop_on_failure: true
  max_total_cost_usd: 3.0
  window: "23:00-07:00"
jobs:
  - id: j1-fix
    title: Fix F1
    tasks_file: .waker/planned/j1.yaml
    max_cost_usd: 1.0
  - id: j2-test
    title: Add regression test
    tasks_file: .waker/planned/j2.yaml
    depends_on: [j1-fix]
    max_cost_usd: 0.5
```

`j1.yaml`: phase `P1.1` budget `20m`, task `T1` scope `server/**` verify `pnpm test server/worktree-manager.test.mjs`.  
`j2.yaml`: phase `P1.2` budget `15m`, task `T1` scope `server/**/*.test.mjs` verify `pnpm test server/worktree-manager.test.mjs`.

**Diễn biến:**

1. `waker queue prepare --repo .`: lint cả 2 pass; `state.json`:
   - `j1-fix: ready`, `j2-test: ready`; queue `idle`.
2. `waker queue arm --all`: `state`: queue `armed`, 2 job `armed`.
3. `23:00` `waker queue run --detach --repo .`:
   - acquire lock; `queue.run_started`; window inside.
   - chọn `j1-fix`; tạo run id `r1`; `start_detached` → `.waker/daemon/r1.json`; state job `running`, queue `running`.
4. `23:00–23:18`: Waker Supervisor chạy `r1`; mỗi 2s queue poll `run.json`, heartbeat; Waker có thể kick 2 lần, verify pass → diagnosis DONE, exit 0, cost `$0.12`.
5. Queue đọc terminal: `j1-fix: done`; tổng cost `0.12`; event `job.finished`; chọn `j2-test` (dep `j1-fix` done): start run `r2`; job `running`.
6. `23:19–23:32`: `j2-test` DONE cost `$0.05`.
7. Không còn job armed → queue `completed`; daemon release lock, exit 0; `report.md`:
   ```text
   Night Queue q-3f9a1c2b — completed
   Total: 2 done, 0 failed, 0 blocked; cost $0.17; duration 32m
   | # | Job | Status | Diagnosis | Run | Duration | Cost |
   | 1 | j1-fix | done | DONE | r1 | 18m | $0.12 |
   | 2 | j2-test | done | DONE | r2 | 13m | $0.05 |
   ```
8. Sáng: `waker queue report --morning` in bảng trên + link `.waker/runs/r1/report.md`, `.waker/runs/r2/report.md`.

### 10.2 Kịch bản 2 — Lint fail lúc prepare (chưa chạy gì)

Job `j3-fix-ui` có prompt mơ hồ `"fix UI error"` (rules planner không có scope/verify; contract thiếu phase budget).

- `queue prepare`: `planner.lint_contract` báo thiếu `scope`/`verify`; `queue_rules` báo thiếu phases/budget.
- `state`: `j3-fix-ui: needs_input`; `lint.json` lưu errors; queue `idle`.
- `queue arm --all`: từ chối (exit 2), báo `j3-fix-ui is needs_input: ...`; các job ready khác vẫn có thể arm riêng (`queue arm j1-fix j2-test`) hoặc sửa rồi prepare lại.
- Không có run nào được tạo, không tốn token worker.
- Sửa: thêm `verify`/`scope` hoặc đặt `via: opencode`, tạo `tasks.yaml` có `P1.3 budget 20m` ≤ 3 task; `queue prepare --job j3-fix-ui` → `ready`.

### 10.3 Kịch bản 3 — Job timeout giữa đêm, stop-on-failure=true

- `j1-fix` chạy, Waker hết `max_wall_clock`/phase budget → `state.status = "TIMEOUT"`, `diagnosis = "TIMEOUT"`, exit 7; `run.lock` released; report run ghi lý do.
- Queue poll thấy terminal TIMEOUT: `j1-fix: timeout`; `queue.failure_stop`; queue `failed`; `j2-test` vẫn `armed` (không bị đổi), nếu `j2-test` depends_on j1 → chuyển `blocked` khi reconcile/selection.
- Không start job mới; `report.md`: `j1-fix timeout (exit 7), j2-test armed/blocked`; next actions gợi ý mở `.waker/runs/r1/report.md`, sửa scope/budget hoặc `queue retry j1-fix`/`waker resume`.
- `queue status --json` trả status `failed`, `current_job_id: null`, lock đã release.

### 10.4 Kịch bản 4 — `continue_on_failure` + dependency

Queue `settings.stop_on_failure=false` (hoặc CLI `--continue-on-failure`), 3 job: A, B (depends A), C (independent).

- A fail `BREAKER` (hết cost/kicks): A `failed`; B `blocked` (dep fail); C vẫn chạy → C `done`; queue kết thúc `completed_with_errors`; report liệt kê A failed, B blocked, C done.
- Mặc định nếu không có flag: dừng ngay sau A; C giữ `armed`.

### 10.5 Kịch bản 5 — Crash / restart

**5a. Queue daemon chết, Waker run còn sống:**
- Queue state ghi `j1-fix: running`, `current_run_id: r1`, `pid: 9999`.
- Daemon chết (kill process queue); Waker `r1` vẫn chạy (detached, `run.lock` pid còn sống).
- Chạy lại `waker queue run --repo .` (hoặc `queue resume`):
  - lock stale (pid 9999 chết) → xóa lock, acquire lock mới.
  - thấy state `running`, `r1` state chưa terminal & `run.lock` pid còn sống → reattach, event `queue.reconciled_running`; không start `r1` lần 2.
  - `r1` DONE → `j1-fix done`; tiếp tục `j2-test`.

**5b. Cả queue lẫn Waker chết giữa chừng (auto-resume):**
- `run.json` vẫn `status: running`, không terminal; Waker PID chết.
- Queue restart → `j1-fix: interrupted`; vì `auto_resume_interrupted=true`, queue dọn stale run lock, gọi detached `start_detached(repo, ["--repo", repo, "--resume", "r1"], "r1")` (CLI tương đương `waker start --resume r1 --detach`; không dùng `waker resume` foreground), tăng `resume_count=1`, ghi event `job.auto_resumed`, rồi monitor tiếp.
- Nếu `r1` resume chạy tiếp và DONE → `j1-fix done`; queue chạy `j2-test`.
- Nếu resume lỗi / hết `max_auto_resumes` / lại bị interrupted lần nữa → `j1-fix: interrupted`; queue `paused` reason `interrupted`; report ghi run path/resume_count; người dùng xử lý rồi `queue retry j1-fix` hoặc sửa contract/prepare lại.

### 10.6 Kịch bản 6 — Người dùng stop giữa đêm

- `j1-fix` đang chạy; user `waker queue stop --repo .`.
- CLI ghi `stop.request` + tìm current_run_id `r1`; queue daemon (hoặc CLI fallback) gọi `stop_run(repo, r1)` → Waker kill process tree worker + mark `state.status="aborted"`, diagnosis `aborted`/`ABORTED`, exit 130.
- Queue: `j1-fix: cancelled`; queue `stopped`; không start `j2`; report ghi stopped time; lock released; không còn process worker sống.

### 10.7 Kịch bản 7 — Window & budget

- `queue run --window 23:00-07:00` bắt đầu lúc 22:40 → queue `waiting_window`, event `queue.waiting_window`, chờ đến 23:00 (vẫn phản hồi `queue stop`).
- Job cuối bắt đầu 06:45, chạy đến 07:08; 07:08 terminal DONE; còn `j3` armed. Queue thấy ngoài window → không start `j3`; status `paused` reason `window_ended`; report ghi `j3` còn armed cho đêm sau.
- `max_total_cost_usd = 1.0`; job 1 xong cost 0.9, job 2 xong cost 0.2 → total 1.1 ≥ cap → trước job 3 queue `paused` reason `budget_exhausted`; report ghi tổng cost; không start job 3.

### 10.8 Kịch bản 8 — Hard-rules chặn phase to

`tasks.yaml` có phase `P1` 7 task, budget 2h.

- `queue prepare`:
  - `[P1] 7 tasks > max_tasks_per_phase=3` (lỗi).
  - `[P1] budget 2h > max_phase_minutes=30m` (lỗi).
  - job `needs_input`; không arm được.
- Architect sửa thành `P1.1`, `P1.2`, `P1.3` mỗi phase 2–3 task, budget 15–20m → prepare pass → ready.
- Khi chạy, Waker injector gửi prompt P1.1 trước (chỉ task P1.1); P1.2/P1.3 bị ẩn cho đến khi phase trước verify xong. Nếu mỗi P1.x là job riêng trong queue, mỗi job có run/session/report riêng và chỉ start khi job trước DONE.

### 10.9 Kịch bản 9 — Có run tay khác đang chạy trong repo

- Trước khi chạy queue, user mở terminal khác chạy `waker run --tasks .waker/tasks.yaml` (run `rManual` đang giữ `.waker/runs/rManual/run.lock` pid sống).
- `waker queue run` kiểm tra active runs → thấy `rManual` sống → không start job queue; queue `paused` reason `external_run`; event/report nói rõ run id/pid đang chạy; exit 2/cảnh báo; không sửa file/lock của run tay.

---

## 11. Test plan

### 11.1 Unit tests

- `queue.yaml`/`state.json` parse/save/atomic; version/schema; invalid types; corrupt state fails closed.
- Job id validation/path traversal/symlink tasks_file ngoài repo.
- Dependency graph: topo order, cycle detection, missing dependency, blocked khi dep fail.
- Window parser: same-day, overnight, boundary at start/end, `--now`, waiting calculation (inject `now` function để test deterministic).
- Hard-rules: pass/fail cho `max_tasks_per_phase`, `max_phase_minutes`, thiếu phase/budget/scope/verify, blind/vault, budget tổng + reserve, verify trivial.
- Budget math: per-job cap, total cap, zero/unlimited, cost across jobs; **remaining-budget clamp** (`min(job cap, remaining)` và job unlimited nhận `--max-cost remaining`; remaining <= 0 không start).
- Failure policy precedence: CLI > job > setting > default.
- Manifest freeze: `queue arm`/`run` snapshot manifest + `spec_hash`; sửa `queue.yaml` giữa run không đổi job/order; mismatch phát hiện khi arm/run; `--ready-only` vs `--all` reject.
- Repo lock helper: acquire/release/stale/adopt token.
- `queue retry` reset `resume_count=0`; auto-resume dùng detached `start_detached(..., ["--repo", repo, "--resume", run_id])` (không gọi `waker resume` foreground).
- Report md/json deterministic snapshot.
- CLI parser: subcommands flags/help/exit codes.

### 11.2 Integration tests (fake agent, không gọi OpenCode thật)

Dùng `fake_agent`/fake runner hiện có hoặc fixture process giả lập:
1. Happy path 2 job: chạy lần lượt, tạo 2 run dirs, state/events/report đúng, không chạy đồng thời.
2. Job 1 fail stop-on-failure: job 2 giữ armed, queue failed, không tạo run job 2.
3. Job 1 fail + `--continue-on-failure`: job 2 independent runs; dependent bị blocked; queue completed_with_errors.
4. Stop giữa job: process tree bị kill (kiểm tra bằng PID file), job cancelled, queue stopped, lock release.
5. Daemon chết, Waker run còn sống: start queue worker rồi kill queue process; chạy lại → reattach, run hoàn tất, job done, job 2 chạy.
6. Cả hai chết: job interrupted → auto-resume dùng detached `start_detached(repo, ["--repo", repo, "--resume", run_id], run_id)` (`waker start --resume <run_id> --detach`) tối đa `max_auto_resumes` lần; resume thành công → job done/continue; resume lỗi/quá lượt → queue paused, report ghi `interrupted`; `queue retry` tạo attempt mới và reset `resume_count=0`.
7. Window: inject clock / `--window`; start ngoài window → waiting; window end giữa job → đợi job xong rồi pause; `--now` bỏ qua.
8. Budget tổng: job cost vượt cap sau job 1 → không start job 2; remaining clamp (`$0.10` remaining + job cap `$1.0` → `--max-cost 0.10`); job unlimited + total cap còn `$0.10` → clamp; remaining <= 0 → budget_exhausted.
9. External active run lock/repo.lock → queue paused external_run, không start; race manual `waker start` vs queue start chỉ một bên thắng lock.
10. `queue prepare` với prompt `via: opencode` dùng fake planner/runner; lint fail → needs_input, không crash.
11. Re-run prepare sau khi sửa `queue.yaml`: hash mới; job cũ không tự chạy nếu chưa prepare/arm lại; sửa `queue.yaml` giữa run → daemon dùng manifest cũ, ghi cảnh báo, không đổi job/order.
12. Contract bị sửa tay sau prepare: `queue run` phát hiện hash mismatch → job needs_input, queue paused/failed.
13. `queue stop` fallback khi thiếu `.waker/daemon/<run_id>.json` nhưng `run.lock` còn PID → kill đúng process tree; `queue retry` reset `resume_count=0`; auto-resume gọi detached start --resume.
14. Multi-night: hết window → paused window_ended + daemon exit, job còn armed; đêm sau `queue resume` tiếp tục. `queue arm --all --ready-only` bỏ qua needs_input; `queue arm --all` reject.
15. HTTP Phase 3 (khi làm): repo ngoài allowed roots bị từ chối dù có token/loopback.
16. Skill template tests: `@waker queue setup`, hard-rules, “không tự arm khi needs_input”, “không merge/deploy” xuất hiện đúng.

### 11.3 Manual/real smoke (sau khi fake tests xanh)

- Repo tạm + OpenCode thật: 2 job nhỏ (tạo file/README + verify) chạy `prepare → arm → run --detach --window ...`; kiểm tra report, 2 run dirs, không sửa main repo ngoài scope đã declare (hoặc branch riêng).
- Kiểm tra stop bằng process list (không còn opencode/node con).
- Kiểm tra `@waker queue setup` trong OpenCode CLI thực tế (nếu skill cập nhật xong).

---

## 12. Rollout / milestones

| Milestone | Nội dung | Deliverable / acceptance |
|---|---|---|
| **M0 — Plan duyệt** | Chốt tài liệu này, quyết định open questions | Bạn duyệt plan; chốt tên lệnh/field |
| **M1 — Contract + hard-rules** | `queue_rules.py`, `.waker/night-rules.yaml`, cập nhật planner prompt/planner tests, skill hướng dẫn sub-phase | `queue prepare` lint được contract; tests pass; chưa cần daemon |
| **M2 — Queue CLI + state** | `queue add/import/prepare/list/show/arm/remove`, storage/atomic state, lock | Có thể tạo/duyệt queue; chưa chạy nền |
| **M3a — Queue daemon cơ bản** | `queue run/status/stop/resume/report`, sequential supervisor, repo lock, manifest freeze + remaining budget clamp, window/multi-night pause, stop-on-failure, report | Fake integration tests pass; chạy thử 2 job nhỏ qua đêm thật sớm trước khi làm crash recovery |
| **M3b — Reconcile + resilience** | crash/restart/reattach, auto-resume detached `start --resume`, pause/resume, `retry` reset resume_count, stop fallback run.lock, external run race tests | Integration tests crash/restart/interrupted/retry/pause pass |
| **M4 — Skill chatbox** | Cập nhật `opencode/claude/gemini/generic` skill + `waker setup` sync | `@waker queue setup ...` hoạt động, hỏi duyệt, arm/run đúng |
| **M5 — Optional** | HTTP `/queue/*` + repo allowlist, watch/dashboard queue view, Cockpit UI, parallel worktrees, notifications, token limits, auto multi-night scheduling | Chỉ làm sau khi M1–M4 ổn định |

**Định nghĩa xong MVP:** M1 + M2 + M3a + M3b + M4; một người dùng có thể:
1. để Architect AI viết `.waker/queue.yaml` gồm các job nhỏ,
2. `prepare` sạch lint,
3. `arm` một lần,
4. `queue run --detach --window 23:00-07:00 --max-total-cost ...`,
5. sáng đọc `queue report --morning`, thấy rõ job nào done/failed/timeout/blocked, evidence path, cost.

---

## 13. Quyết định mặc định & câu hỏi mở cần chốt trước khi code

### 13.1 Quyết định đã chốt (2026-12-17)

- Feature/command: **Night Queue** với tên lệnh **`waker queue ...`**; không thêm alias `waker night` (vì queue dùng chung, không chỉ cho ban đêm).
- Queue storage: `.waker/queue.yaml` + `.waker/queue/` (per repo).
- 1 queue/repo, 1 Waker run active/working tree; sequential MVP; multi-repo song song để dành cho Cockpit/Adaptive Swarm integration sau.
- Queue daemon dùng `start_detached` + đọc `run.json`; Waker Supervisor không đổi engine.
- Hard-rules mặc định: `require_phases: true` **bắt buộc chia sub-phase tường minh, KHÔNG auto-wrap**; max 3 task/phase, max 30m/phase, bắt buộc scope/verify/budget; profile mặc định `overnight` cho queue job; stop-on-failure=true.
- **Auto-resume**: `interrupted` (crash/reboot) mặc định BẬT, dùng **detached** `start_detached(repo, ["--repo", repo, "--resume", run_id], run_id)` / CLI `waker start --resume <run_id> --detach` (không dùng `waker resume <run_id>` foreground), tối đa `max_auto_resumes: 2` (cấu hình qua night-rules.yaml); terminal fail/timeout không auto-resume.
- **Remaining budget clamp**: trước mỗi job, `remaining = max_total_cost_usd - total_cost`; `--max-cost` truyền `min(job.max_cost_usd nếu >0, remaining)`, job unlimited nhận `remaining`; remaining <= 0 → `paused` `budget_exhausted`. Test bắt buộc.
- **Manifest freeze**: `queue arm`/`run` snapshot `.waker/queue.yaml` → `.waker/queue/manifest.yaml` + `spec_hash`; daemon không reload `queue.yaml` giữa run; sửa giữa đêm chỉ ghi cảnh báo; muốn đổi phải stop → prepare → arm. `queue arm` check cả `spec_hash` + `contract_hash`.
- **Multi-night MVP**: một queue run = một đêm; hết window → `paused` (`window_ended`), daemon exit, job còn `armed`; đêm sau `queue resume`/`queue run` hoặc Task Scheduler gọi lại. Auto-schedule nhiều đêm → Phase 2.
- **Repo-level advisory lock**: `.waker/repo.lock` dùng chung cho manual `waker start/run` và queue (atomic acquire, stale PID cleanup, detached child adopt token, release khi xong); queue stop fallback đọc `run.lock` PID nếu thiếu daemon record. Không còn chỉ best-effort/TOCTOU.
- **Tokens**: best-effort cộng từ ledger/events; `run.json` không có tokens nên thiếu ghi `null/unknown`; cost lấy trực tiếp từ `run.json`. Token limit để Phase 2.
- **Arm behavior**: `queue arm --all` mặc định reject nếu còn job chưa ready; `queue arm --all --ready-only` arm các job ready, bỏ qua `needs_input`; ghi `armed_by`, `approved_at` vào state để audit.
- **Queue spec tracked**: khuyến nghị plan nguồn ở `docs/night-queue.yaml` (review/commit), import vào runtime `.waker/queue.yaml`; `.waker/queue.yaml` là runtime, manifest snapshot ở `.waker/queue/manifest.yaml`.
- **`skipped`**: chỉ dùng cho job `enabled: false` (không chạy; dependency của nó bị `blocked`).
- **`queue pause`**: có trong MVP (pause mềm: để job hiện tại xong, không start job mới); **`queue stop`**: dừng cứng ngay (kill process tree).
- **`queue retry <id>`**: có trong MVP (attempt mới cho job failed/timeout/interrupted).
- **Cost tracking**: có — lưu cost/token per job + tổng (nếu provider không báo cost thì ghi unknown/0, dựa vào time/kick budget).
- Plan/lint tại `prepare` (trước khi arm), `run` không tự plan/lint; job `via: opencode` có thể tốn token planning trước khi ngủ.
- Skill trigger: canonical **`@waker queue setup <mục tiêu>`**, alias **`@waker-queue-setup <mục tiêu>`**; dùng chung một skill Waker, kèm Grill-Me ngân sách/thời gian (mục 8.3).
- CLI là bề mặt chính; HTTP/Cockpit là Phase 3.

### 13.2 Câu hỏi mở — đã trả lời nhanh (chốt 2026-12-18)

1. **Cost/tokens:** best-effort — cost đọc trực tiếp từ `run.json`, tokens cộng từ ledger/events nếu có, thiếu ghi `unknown/null`. Không hứa token chính xác per job.
2. **`pause`:** chỉ pause mềm (để job hiện tại xong, không start job mới); muốn dừng ngay dùng `queue stop` / `queue stop --now`.
3. **`max_auto_resumes`:** cấu hình được qua `.waker/night-rules.yaml`, default `2`; CLI override là optional.
4. **Token limit:** để Phase 2; MVP dùng cost + time/phase/kick budget.
5. **HTTP Phase 3:** bắt buộc validate `repo` trong allowed roots cấu hình khi start `waker serve` (không nhận filesystem tùy ý qua query), ngoài auth token/loopback.

Không còn câu hỏi blocking trước M1; các điểm P0/P1 từ review 2026-12-18 đã được cập nhật vào mục 4.1, 4.3, 7.5–7.10, 9, 11, 12 và 13.1.

---

## 14. Việc cần làm ngay sau khi duyệt plan

1. Review 2026-12-18 đã xử lý xong các điểm P0/P1 (auto-resume command đúng `start --resume --detach`, remaining-budget clamp, manifest freeze + `spec_hash`, multi-night semantics, repo-level advisory lock, tokens best-effort, stop fallback, `arm --ready-only`, retry reset resume_count, HTTP repo allowlist, `skipped`, tracked `docs/night-queue.yaml`, arm audit) và tách M3a/M3b.
2. Tạo nhánh `feat/night-queue` trong `waker-ai` (không đụng `main`, không đụng các untracked docs hiện có).
3. Làm **M1** trước: `queue_rules.py` + tests hard-rules + cập nhật `llm_plan` prompt (sub-phase) + skill hướng dẫn.
4. Làm đúng thứ tự **M2 → M3a → M3b → M4**; chạy `pytest` toàn bộ Waker sau mỗi milestone; chạy thử 2 job nhỏ qua đêm sau M3a trước khi làm crash recovery.
5. Không gộp HTTP/Cockpit vào MVP (Phase 3/M5); chỉ bàn tới Cockpit UI / HTTP API + repo allowlist sau khi M1–M4 ổn định và đã dogfood queue.
