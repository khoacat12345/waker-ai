# WAKER-AI — OVERVIEW VẬN HÀNH & KIẾN TRÚC

> **Phiên bản:** 2.3.1  
> **Tag phát hành:** `v2.3.1`  
> **Ngày tổng hợp:** 2026-12-03  
> **Nguồn đối chiếu:** toàn bộ module runtime chính trong `src/waker/`, CLI, engine, adapters, vault, gate, state, UI, tests và các spec trong `docs/`.  
> **Trạng thái release:** đã publish PyPI và có GitHub Release v2.3.1.

Tài liệu này là **bản đồ vận hành** của Waker: nó làm được gì, không làm gì, các thành phần phối hợp ra sao, một task đi qua hệ thống như thế nào, và những điểm cần biết về độ ổn định/hiệu quả.

---

## 0. Snapshot nhanh

| Hạng mục | Hiện trạng tại thời điểm viết |
|---|---|
| Package | `waker-ai` |
| Phiên bản | `2.3.1` |
| Môi trường chính | Windows, Python 3.11/3.12 |
| Test suite | **360 passed, 1 skipped** (361 collected) |
| Test skip | `tests/test_live_opencode.py` — opt-in `WAKER_LIVE_TEST=1` |
| Audit hiện tại của repo | **0 errors, 3 warnings, score 91, Grade A** |
| PyPI | https://pypi.org/project/waker-ai/2.3.1/ |
| GitHub Release | https://github.com/khoacat12345/waker-ai/releases/tag/v2.3.1 |
| Kiểu chạy | Foreground `run`, background `start`, resume, daemon HTTP, UI read-only |

---

## 1. Waker là gì?

**Waker là một supervisor độc lập cho AI coding agent.**

Nó không viết code thay agent. Nó không tin lời agent. Nó đứng ngoài phiên agent, đọc **trạng thái thật trên đĩa**, chạy các lệnh kiểm chứng, rồi quyết định:

1. Agent đã làm đúng chưa?
2. Còn task nào chưa xong?
3. Agent có đang bịa “done”, sửa test, đứng máy, lặp vô ích hoặc vượt budget không?
4. Có nên đánh thức agent bằng một prompt mới, hay dừng hẳn?

Câu cốt lõi:

```text
Agent khai báo — Waker kiểm chứng — Đĩa và exit code quyết định.
```

### Waker không phải là

- Không phải model code.
- Không phải orchestrator tự động chọn nhiều model.
- Không phải test framework.
- Không phải sandbox bảo mật tuyệt đối.
- Không phải công cụ đảm bảo agent “giỏi”; nó chỉ đảm bảo **không cho DONE khi evidence chưa đạt**.

---

## 2. Mô hình tư duy: 2 khối + 1 nguyên tắc

```text
┌─────────────────────────────────────────────────────────────┐
│  KHỐI 1 — CHATBOX / ARCHITECT                               │
│  User ↔ agent có skill `waker`                              │
│  - hỏi Grill-Me nếu task mơ hồ                              │
│  - tạo tasks.yaml / phases / budget                         │
│  - review contract                                          │
│  - viết hidden tests (vault)                                │
│  - đọc status/report để trả lời user                        │
└──────────────────────────────┬──────────────────────────────┘
                               │ prompt gốc + contract + test command
                               ▼
┌─────────────────────────────────────────────────────────────┐
│  KHỐI 2 — WAKER SUPERVISOR / DAEMON                         │
│  Process cha, không phụ thuộc chatbox                       │
│  spawn → observe → verify → diagnose → kick → verify ...    │
│  ghi .waker/runs/<run_id>/                                  │
└──────────────┬───────────────────────────────┬──────────────┘
               │ spawn/restart                 │ đọc file, chạy lệnh
               ▼                               ▼
┌──────────────────────────────┐   ┌───────────────────────────┐
│  WORKER AGENT                │   │  BẰNG CHỨNG THẬT          │
│  OpenCode / Claude / CLI     │   │  - git diff               │
│  generic / PTY               │   │  - file trong scope        │
│  chỉ thấy task được giao     │   │  - exit code verify/test  │
│  không thấy hidden tests     │   │  - hidden suite           │
└──────────────────────────────┘   │  - anti-slop findings     │
                                   └───────────────────────────┘
```

**Nguyên tắc bất biến:** không có nhánh nào trong engine kiểu:

```python
if agent_says_done:
    exit_success()
```

Lời agent chỉ là **tín hiệu để kiểm tra**, không phải kết luận.

---

## 3. Ranh giới tin cậy

| Thứ agent nói / làm | Waker kiểm tra bằng | Hệ quả |
|---|---|---|
| “Tôi đã làm xong T1” | `git diff` có file trong `T1.scope` không + `T1.verify` exit 0 không | Chưa đạt → kick |
| “All tasks completed” | Ledger + full test + constraint + hidden + anti-slop | `FALSE_DONE` nếu claim khi test đỏ |
| Sửa test để pass | Hash của `test_globs` so với baseline | `TAMPER` → restore + kick |
| Sửa contract giữa chừng | Hash file contract so với lúc freeze | `integrity_ok=False` → không DONE |
| Làm file ngoài scope | So `changed_files` với union scope | Cảnh báo out-of-scope; ledger ghi nhận |
| Im lặng, không làm gì | `fingerprint` của diff/test lặp lại + thời gian | `THRASH` / `STALL` / `FROZEN` |
| Chạy mãi không xong | `turn_timeout`, `max_wall_clock`, `max_kicks`, `max_cost` | `TIMEOUT` / `BREAKER` |
| Viết code bẩn dù test xanh | Anti-slop AST gate | `SLOP` → kick/revert/abort theo policy |
| Đoán hidden test | Không thấy source; chỉ nhận diagnostic sanitize | `HIDDEN_FAIL` / `SUSPECT_TEST` |

---

## 4. Các vai trò trong hệ thống

### 4.1 Vai trò bắt buộc

| Vai trò | Là ai | Làm gì | Không được làm |
|---|---|---|---|
| **Product Owner / Human** | Bạn | Chọn mục tiêu, cung cấp scope/verify/credential, duyệt contract, duyệt release | Không cần tự viết code; không nên tự sửa test giữa run |
| **Architect / Chatbox agent** | OpenCode/Claude/Gemini/Antigravity có skill `waker` | Grill-Me, lập contract, chọn phase/profile, viết hidden tests, đọc status/report | Không tự tuyên bố done; không tự sửa `tasks.yaml` sau freeze |
| **Worker / Coder agent** | Model được giao qua adapter | Đọc prompt, sửa code, chạy test, trả output | Không thấy hidden tests; không được sửa test; không được tự quyết định done |
| **Waker Supervisor / Daemon** | `waker run` / `waker start` | Spawn/resume agent, observe disk, verify, diagnose, kick, kill tree, ghi state, phase, budget, report | Không viết code; không đoán thay evidence |
| **Verifier / Evidence layer** | Waker + test command + git | Xác định task done bằng diff + exit code; giữ test hash và contract hash | Không dùng lời agent làm bằng chứng |
| **Hidden examiner** | Vault + hidden suites | Chấm bài bằng test ẩn, trả diagnostic sanitize | Không lộ source/path/locals cho worker |
| **Anti-slop Gate** | `waker.gate` | Soi AST, phát hiện code bẩn, test giả, dead code, security, dependency, kiến trúc | Không thay thế pytest/ruff/mypy; không dùng LLM để “cảm nhận” chất lượng |
| **CI / Release** | GitHub Actions | Chạy test matrix, build, twine, publish PyPI | Không bỏ qua test gate khi release |

### 4.2 Nếu dùng theo hệ multi-AI của bạn

Waker **không tự orchestrate nhiều model**. Nó chỉ supervise **một worker command/session** tại một thời điểm. Tuy nhiên có thể bọc nó trong quy trình multi-AI:

| Vai trò multi-AI | Có thể map với Waker như thế nào |
|---|---|
| **Antigravity — Lead Orchestrator** | Viết contract, review, giao task, đọc `waker status/report`, không tự nhận done |
| **DeepSeek — Code worker** | Chạy qua adapter OpenCode/generic; Waker verify diff + test |
| **GLM — Audit/Architecture** | Review ngoài Waker hoặc chạy anti-slop/security; không thay thế deterministic gate |
| **Nemotron — Syntax nhanh** | Có thể là bước phụ; kết quả vẫn phải qua test/verify của Waker |
| **Hidden test author** | Phải là vai trò tách biệt với worker; đưa test vào vault, không đưa path cho worker |

> Điểm quan trọng: nếu nhiều model cùng sửa code, **chỉ một Waker run** nên làm supervisor cho một working tree tại một thời điểm. Muốn chạy nhiều worker song song thì phải tách repo/worktree và tách run.

---

## 5. Waker làm được gì?

### 5.1 Lập contract từ prompt

```powershell
waker plan --prompt "Phase 1: auth, scope: src/auth/**, verify: pytest tests/auth -q"
```

- Parser rules: **0 token, deterministic**.
- Tách 4 nhóm:
  - **work**: việc phải làm
  - **constraint**: điều cấm/điều kiện phải giữ
  - **preference**: sở thích, không dùng để chấm máy
  - **question/unknown**: cần người trả lời
- Không tự bịa `scope` hoặc `verify`.
- Có thể dùng một turn LLM duy nhất:

```powershell
waker plan --via opencode --model <provider/model> --prompt "..."
```

- Output mặc định: `.waker/tasks.yaml`.
- Hỗ trợ `--phases none|manual|auto`, `--profile small|medium|large|overnight`, `--json`.

### 5.2 Kiểm tra contract trước khi chạy

```powershell
waker lint --tasks .waker/tasks.yaml --repo .
```

Lint fail-closed nếu:

- task thiếu `scope`
- task thiếu `verify`
- constraint thiếu `check`/`verify`
- id trùng
- scope chồng lấn
- verify quá yếu (`true`, `echo`, ...)
- phase thiếu id/name/budget, task thuộc phase không khai báo, phase rỗng, quá 6 phase, tổng budget vượt profile
- blind task thiếu `suite`/baseline/leak hoặc thiếu public smoke

Chỉ khi lint **0 errors** mới nên chạy.

### 5.3 Phát hiện test runner

```powershell
waker detect --repo .
```

Hỗ trợ nhận diện:

- pytest (`pyproject.toml`, `pytest.ini`, `tox.ini`, `setup.cfg`, `conftest.py`, thư mục `tests/`)
- npm (`package.json` scripts.test)
- cargo (`Cargo.toml`)
- go (`go.mod`)
- make (`Makefile` target `test`)

Trả về command + runner + source + confidence.

### 5.4 Chạy supervisor

```powershell
# Foreground
waker run --tasks .waker/tasks.yaml --adapter opencode --model <model> --test "pytest -q"

# Background
waker start --detach --tasks .waker/tasks.yaml --adapter opencode --model <model> --test "pytest -q"

# Resume sau crash/timeout
waker run --resume <run_id> --repo .
waker resume <run_id> --repo . --extend 30m
```

Waker sẽ:

- kiểm tra repo là git
- checkpoint working tree nếu đang dirty
- đóng băng contract + hash
- hash test files
- chạy baseline test (nếu có `--test`)
- tạo run state/ledger/events
- spawn agent
- verify sau mỗi turn
- kick nếu chưa xong
- dừng khi DONE/BLOCKED/TIMEOUT/BREAKER/SUSPECT_TEST/VAULT_TAMPER/SLOP-abort

### 5.5 Bằng chứng “done” thật sự

Với mỗi task work:

```text
done(T) =
    (git diff có file khớp T.scope)
    AND
    (T.verify exit code == 0)
```

Ngoài ra, để toàn run DONE còn cần:

- tất cả constraint blocking pass
- full test pass (nếu có `--test`)
- test files không bị sửa
- contract không bị sửa
- hidden tests pass 100% (nếu dùng vault)
- anti-slop không có blocking error

### 5.6 Phase + budget

- Contract có thể có nhiều phase, mỗi phase có `id`, `name`, `budget`.
- Mỗi phase chỉ cho worker thấy task của phase hiện tại.
- Prompt nhắc:
  - phase hiện tại
  - budget / thời gian còn lại
  - phase đã completed
  - task còn pending
  - barrier: không làm việc phase sau
- 80% budget → warning một lần.
- 100% budget → phase timeout tại **ranh giới turn**, không kill giữa verify.
- `resume --extend` mở rộng budget phase và wall clock, giữ nguyên evidence/contract hash.
- v2.3.1 lưu lịch sử toàn bộ phase:
  - `phase_statuses`
  - `phase_started_at`
  - `phase_completed_at`
  - event `phase_started`, `phase_completed`
  - status/report/Cyber-Deck hiển thị tất cả phase.

Profile mặc định:

| Profile | Turn | Run | Verify | Freeze | Kicks |
|---|---:|---:|---:|---:|---:|
| `small` | 5m | 20m | 2m | 3m | 3 |
| `medium` | 15m | 90m | 5m | 5m | 5 |
| `large` | 30m | 5h | 15m | 10m | 8 |
| `overnight` | 45m | 8h | 30m | 15m | 12 |

Explicit CLI flags thắng profile.

### 5.7 Blind evaluation / hidden tests

```powershell
waker vault init --repo .
waker vault add --vault <id> --suite auth --task T1 tests/test_auth_hidden.py
waker vault validate --vault <id> --repo .
waker run --tasks .waker/tasks.yaml --vault <id> --adapter opencode ...
```

- Vault nằm **ngoài repo**.
- Worker chỉ thấy `public_api` + public smoke; không thấy hidden source/path.
- Validate hidden suite trước khi chạy:
  - collect-only phải OK
  - baseline `red` phải fail; `green` phải pass
  - không skip/xfail
  - ít nhất 1 test
  - chạy 2 lần phải nhất quán, không flaky
- Khi chấm:
  - copy suite ra temp
  - chạy pytest
  - xoá temp
  - trả diagnostic đã sanitize
- `DONE` cần hidden pass 100%.
- Vault hash thay đổi → `VAULT_TAMPER`.
- Đây là **blind by construction**, không phải sandbox chống process độc hại; worker cùng user vẫn có quyền đọc máy.

### 5.8 Anti-slop / chất lượng code

```powershell
waker audit --all --format json
waker audit --all-gates
waker audit --all --format sarif > waker.sarif
waker audit --all --fix --dry-run
```

Các nhóm rule:

- `SLOP001-008`: duplicate symbol, silent exception, complexity, function/module length, copy-paste, file growth, nesting/parameters
- `TEST001-008`: test không assert, tautology, mock SUT, mock tautology, assertion bị nuốt, skip, mock ratio, raises quá rộng, test orphan
- `TYPE001-012`: Any/object, cast chain, widen-then-cast, isinstance/type switch, type ignore, dictionary value, string attribute
- `COMMENT001-004`, `SUPPRESS001-002`, `STUB001`
- `ARCH001-004`: layer, cycle, fan-out, dynamic import
- `DEAD001-004`: unused import, private/public dead symbol, module không được import
- `PKG001-004`: dependency allowlist, new dependency, pinning, import mapping
- `SEC001-007`: eval/exec, pickle, shell, YAML unsafe, TLS verify false, secret, SQL interpolation

Điểm:

```text
score = 100 - 10*errors - 3*warnings - 1*info
A >= 90, B >= 80, C >= 70, D >= 60, F < 60
```

Baseline:

```powershell
waker audit --all --write-baseline
# .waker/anti-slop-baseline.json
```

- Legacy debt được suppress; chỉ finding mới/đổi mới block.
- Engine default: errors block `DONE`; warnings advisory.
- Policy: `kick` (mặc định), `revert` (chỉ file vi phạm), `abort` (dừng).
- `--fix` chỉ sửa an toàn:
  - `TYPE007` thêm safety note
  - `DEAD002` xoá unused import đơn giản
- Không dùng LLM trong gate.

### 5.9 Quan sát run

```powershell
waker status --repo .
waker status --repo . --format json
waker report --repo .
waker watch --repo . --run <run_id>
waker watch --repo . --run <run_id> --window
waker watch --repo . --run <run_id> --mini
waker dashboard --repo . --open
```

Các surface:

- `status` markdown: bảng task, test, phase, quality
- `status --format json`: `phase`, `phases`, task ledger, timeouts, quality
- `report`: report.md + kick history
- Cyber-Deck: task panel, telemetry, event stream, phase line, `DONE: P1`
- Dashboard: static HTML hoặc live loopback
- `serve`: HTTP control plane `/health`, `/status`, `/runs`, `/start`, `/stop`
- `watch --window`: Windows terminal riêng
- `--mini`: fallback SSH/chatbox

Mọi UI đều **read-only**; UI không tự chạy agent, không tự sửa state.

### 5.10 Adapters

| Tier | Cơ chế | CLI | Trạng thái |
|---|---|---|---|
| T1 | native session resume | OpenCode `run --session --format json` | Live E2E đã verify |
| T1 | native session resume | Claude Code `-p --resume --output-format stream-json` | Beta, unit-tested, chưa live CI |
| T2 | process mới + prompt/context | CLI có non-interactive flag | Ổn định |
| T3 | PTY keystroke + screen parse | bất kỳ TUI text-mode | Windows only, cần `pywinpty` + `pyte` |

Cost:

- OpenCode: exact qua `opencode session export` trước/sau turn
- Claude: delta từ stream
- Generic/PTY: **0** (không đo được)
- `--max-cost` chỉ có ý nghĩa đầy đủ với OpenCode/Claude

### 5.11 An toàn process trên Windows

- Mỗi run có **Win32 Job Object** `KILL_ON_JOB_CLOSE`.
- Fallback `taskkill /T /F`.
- Freeze probe: không stdout + không file activity trong `freeze_after` → kill tree, `FROZEN`.
- Prompt OpenCode được truyền bằng **argv**, không qua shell.
- Verify/test command chạy qua shell — command này phải do contract tin cậy cung cấp.
- Run lock: một supervisor cho một run; stale PID được thay.
- Ghi file state bằng atomic replace.

---

## 6. Vòng đời một run — từng bước

### Bước 0 — Nhận task

Human giao mục tiêu. Ví dụ:

```text
Task 1: Làm module đăng nhập JWT.
Task 2: Làm trang thanh toán Stripe.
Constraint: Không dùng Tailwind.
Test: pytest tests/ -q
```

Nếu prompt đã đủ **goal + scope + verify + input** → không hỏi gì. Nếu thiếu → tối đa 3 câu blocking.

### Bước 1 — Chọn phase/profile

- Task nhỏ, rõ: `--phases none`
- Người dùng đã có phase: `--phases manual`
- Task lớn/nhiều module: `--phases auto --profile large` (hoặc `overnight`)

### Bước 2 — Tạo contract

```powershell
waker plan --prompt "<prompt nguyên văn>" --out .waker/tasks.yaml `
  --repo . --phases auto --profile large
```

Contract chứa:

- `tasks`: work item
- `constraints`: điều kiện âm
- `preferences`: sở thích
- `phases`: id/name/budget
- `profile`: profile timeout

### Bước 3 — Lint và review

```powershell
waker lint --tasks .waker/tasks.yaml --repo .
```

Nếu có error:

- không chạy
- hiển thị lỗi
- hoặc dùng `--via opencode` để model điền scope/verify
- hoặc người dùng sửa tay

Nếu clean:

- task nhỏ → có thể chạy ngay
- task lớn → hiển thị phase table, xin `ok` / `1` / `chạy`

### Bước 4 — Hidden tests (tuỳ chọn)

```powershell
waker vault init --repo .
waker vault add --vault <id> --suite auth --task T1 <hidden_test_file>
waker vault validate --vault <id> --repo .
```

Không đưa hidden test vào repo, không đưa path vào prompt worker.

### Bước 5 — Start

```powershell
waker start --detach --repo . --tasks .waker/tasks.yaml `
  --test "pytest tests/ -q" `
  --adapter opencode --model <provider/model> `
  --profile large --max-kicks 8 --max-cost 2.0 `
  [--vault <id>]
```

Waker trả `run_id` và log path. Có thể theo dõi bằng `waker watch ...`.

### Bước 6 — Prepare (một lần)

Waker làm:

1. Kiểm tra git repo.
2. `ensure_runtime_excluded`: thêm `.waker/` vào `.git/info/exclude` (không sửa `.gitignore` của bạn).
3. Nếu working tree dirty → `checkpoint("waker: baseline")`.
4. Lấy baseline commit + hash test files.
5. Freeze contract + tính contract hash.
6. Tạo `.waker/runs/<run_id>/`.
7. Acquire `run.lock`.
8. Tạo `run.json`, `ledger.json`, `events.jsonl`.
9. Chạy baseline test (nếu có).
10. Validate vault/hidden suites (nếu có).
11. Capture anti-slop baseline.
12. Tạo prompt khởi đầu, ghi `kick-0/prompt.txt`.

### Bước 7 — Turn loop

Mỗi vòng lặp:

```text
kick N
  → tạo prompt từ state + ledger + failures + phase
  → spawn/resume agent session
  → chờ agent kết thúc turn (có timeout/freeze probe)
  → observe:
        changed files
        scope hits
        verify từng task (cache theo digest)
        constraint checks
        full test (nếu cần)
        hidden suite
        test tamper / contract hash
        cost / fingerprint
        anti-slop scan
  → diagnose
  → ghi ledger, result, event
  → checkpoint
  → nếu terminal: finish
  → nếu chưa: kick prompt mới, lặp
```

Điểm quan trọng:

- Verify chạy **sau khi agent đã dừng turn**, không chạy giữa lúc agent ghi file.
- Task verify chỉ chạy lại khi file trong scope thay đổi hoặc chưa có cache.
- Full suite chỉ chạy khi:
  - mọi task là candidate DONE, hoặc
  - agent claim done (để bắt nói dối), hoặc
  - `--full-suite-every N`
- Kết quả cache key theo digest nội dung; sửa file → chạy lại.

### Bước 8 — Diagnosis

Thứ tự ưu tiên trong `detector.py`:

```text
VAULT_TAMPER
→ TAMPER
→ TIMEOUT
→ ALIVE
→ BLOCKED
→ FROZEN
→ DONE
→ BREAKER (cost)
→ SUSPECT_TEST (hidden)
→ HIDDEN_FAIL
→ SLOP
→ SUSPECT_TEST
→ FALSE_DONE
→ THRASH
→ STALL
→ BREAKER (kicks)
→ PARTIAL
```

Ý nghĩa thực tế:

| Diagnosis | Nghĩa | Hành động |
|---|---|---|
| `ALIVE` | agent còn chạy và còn activity | để yên |
| `PARTIAL` | chưa xong, chưa lỗi nặng | kick |
| `FALSE_DONE` | agent claim done nhưng test đỏ | kick |
| `TAMPER` | test bị sửa | restore test + kick |
| `VAULT_TAMPER` | hidden vault bị sửa | dừng |
| `FROZEN` | process im, không file activity | kill tree + kick |
| `THRASH` | diff/test fingerprint lặp | kick |
| `STALL` | không tiến bộ trong thời gian dài | kick |
| `HIDDEN_FAIL` | hidden test đỏ | kick |
| `SUSPECT_TEST` | test lỗi kiểu import/collect | dừng |
| `SLOP` | anti-slop có blocking error | kick/revert/abort |
| `TIMEOUT` | phase/wall-clock/turn hết | dừng, có thể `resume --extend` |
| `BLOCKED` | agent in `BLOCKED: ...` | dừng |
| `BREAKER` | hết kick/cost | dừng |
| `DONE` | mọi gate xanh | dừng thành công |

Exit code terminal:

| Diagnosis | Exit |
|---|---:|
| `DONE` | 0 |
| `BREAKER` | 2 |
| `BLOCKED` | 3 |
| `SUSPECT_TEST` | 4 |
| `VAULT_TAMPER` | 5 |
| `SLOP` (abort policy) | 6 |
| `TIMEOUT` | 7 |
| user abort | 130 |

### Bước 9 — Kick prompt

Prompt wake được tạo deterministic từ:

- diagnosis
- task đã done / còn pending
- failure thật từ output
- constraint reminder
- hidden summary/failure đã sanitize
- phase hiện tại, budget, remaining
- completed phases
- barrier phase tiếp theo
- anti-slop findings
- ghi chú hành vi (tamper, thrash, false done, cost...)

Agent resume **cùng session** nếu adapter hỗ trợ (OpenCode/Claude); generic thì process mới + context.

### Bước 10 — Finish

Waker:

- đóng adapter
- cập nhật phase cuối
- emit `phase_completed` nếu đủ điều kiện
- lưu `run.json`
- render `report.md`
- release run lock
- emit `terminal`
- trả `RunResult` + exit code

### Bước 11 — Human acceptance

Human đọc:

```powershell
waker status --repo . --run <run_id>
waker report --repo . --run <run_id>
```

Chỉ human/CI mới nên coi là “nghiệm thu”; Waker chỉ nói máy đã thấy evidence gì.

---

## 7. Ví dụ cụ thể: giao Task 1 → Task 2

### 7.1 Prompt giao việc

Với rules planner, mỗi dòng nên mang đủ metadata. Đây là một prompt nhiều dòng hợp lệ:

```text
Phase 1: Auth JWT, scope: src/auth/**, verify: pytest tests/auth -q
Phase 2: Stripe Payment, scope: src/payment/**, verify: pytest tests/payment -q
Phase 1: Do not use Tailwind, check: python -c "import pathlib,sys; print('tailwind' in ' '.join(p.read_text(errors='ignore') for p in pathlib.Path('.').rglob('*') if p.is_file()).lower()); sys.exit(1 if 'tailwind' in ' '.join(p.read_text(errors='ignore') for p in pathlib.Path('.').rglob('*') if p.is_file()).lower() else 0)"
```

Trong ví dụ này:

- `Phase 1` / `Phase 2` tạo phase id.
- `scope` + `verify` được tách thành metadata.
- Dòng có “Do not” được phân loại là constraint.
- `--phases auto` sẽ nhóm theo phase id và giữ budget theo profile.

Nếu prompt quá tự nhiên hoặc nhiều ý, dùng `--via opencode` để một turn LLM tạo YAML, rồi vẫn phải `waker lint`.

### 7.2 Contract có thể trông như sau

```yaml
profile: large
phases:
  - id: P1
    name: Auth & JWT
    budget: 45m
  - id: P2
    name: Stripe Payment
    budget: 2h

tasks:
  - id: T1
    desc: "Module đăng nhập JWT"
    scope: ["src/auth/**"]
    verify: "pytest tests/auth -q"
    phase: P1

  - id: T2
    desc: "Trang thanh toán Stripe"
    scope: ["src/payment/**"]
    verify: "pytest tests/payment -q"
    phase: P2

  - id: C1
    desc: "Không dùng Tailwind"
    kind: constraint
    check: "python -c \"...\""
    phase: P1
```

Lưu ý: test files không nên nằm trong scope của worker. Test nên được viết/commit trước, hoặc đưa vào vault làm hidden tests.

### 7.3 Chuỗi lệnh

```powershell
waker detect --repo .
waker plan --prompt "<prompt trên>" --phases auto --profile large `
  --out .waker/tasks.yaml --repo .
waker lint --tasks .waker/tasks.yaml --repo .
waker start --detach --repo . --tasks .waker/tasks.yaml `
  --test "pytest tests/ -q" --adapter opencode --model <model> `
  --profile large --max-kicks 8
```

`--phases auto` nhóm task theo scope để đề xuất P1/P2 và chia budget. Nếu muốn phase cố định, khai báo `Phase 1:` / `Phase 2:` ngay trong prompt hoặc dùng `--phases manual` rồi cung cấp contract đã có `phases`.

### 7.4 Chuyện gì xảy ra trong run?

1. **P1 active.**
   - Prompt worker chỉ chứa T1/C1, không chứa T2.
   - Barrier: “không làm T2 khi P1 chưa xong”.

2. Worker sửa `src/auth/...`.
   - Waker thấy file trong scope T1.
   - Chạy `pytest tests/auth -q`.
   - Nếu exit 0 + diff + C1 pass → T1 done.
   - Nếu test fail → chưa done, kick với failure thật.
   - Nếu worker sửa test → TAMPER, restore, kick.
   - Nếu worker claim done sớm → FALSE_DONE, kick.

3. P1 xong:
   - event `phase_completed(P1)`
   - event `phase_started(P2)`
   - prompt tiếp theo chuyển sang T2.
   - status hiển thị `P1=completed`, `P2=running`.

4. P2 xong:
   - T2 verify pass.
   - full suite pass.
   - hidden (nếu có) pass 100%.
   - anti-slop không có error.
   - Waker kết luận DONE và ghi report.

5. Nếu hết budget P2:
   - phase timeout, dừng với `TIMEOUT` (exit 7).
   - người dùng có thể:
     ```powershell
     waker resume <run_id> --repo . --extend 30m
     ```

---

## 8. Cấu trúc dữ liệu trên đĩa

```text
<repo>/
  .waker/
    runs/
      <run_id>/
        run.json                 # state chính, config, phase, timeout, cost
        ledger.json              # task status + evidence + quality + hidden
        events.jsonl             # append-only audit trail
        report.md                # report cuối
        verify_cache.json        # cache verify theo digest
        baseline_test.json       # baseline test (nếu có)
        run.lock                 # pid + timestamp + run_id
        kick-0/
          prompt.txt
          stdout.log
          result.json
        kick-1/...
    daemon/
      <run_id>.json              # pid/log/argv của background
    logs/
      <run_id>.log
    anti-slop-baseline.json      # nếu dùng baseline

%LOCALAPPDATA%\waker\vault\<vault_id>/   # Windows; ngoài repo
  manifest.json
  suites/<suite>/*.py
```

Các file quan trọng:

- `run.json`: trạng thái run, phase maps, timeout, cost, contract hash, baseline commit.
- `ledger.json`: trạng thái derive của từng task; agent không sở hữu.
- `events.jsonl`: bằng chứng thứ tự; ghi trước/sau hành động.
- `result.json`: kết quả từng kick (diff, test, hidden, slop, cost, fingerprint).
- `report.md`: đầu ra cho người đọc/chatbox.

---

## 9. Bản đồ code

| Module | Trách nhiệm |
|---|---|
| `cli.py`, `cli_parser.py` | Parse lệnh, map command → handler, output, exit code |
| `planner.py` | Parse prompt/contract, phases, profile, lint, YAML |
| `llm_plan.py` | Một turn OpenCode để sinh contract; output vẫn qua lint |
| `models.py` | Dataclass: Task, PhaseSpec, PlanBundle, Observation, Diagnosis, TurnResult |
| `state.py` | RunState, ledger, event log, lock, git checkpoint, atomic JSON |
| `engine.py` | Orchestration loop, prepare, from_run, turn, record |
| `engine_support.py` | EngineConfig, adapter factory, extend phase |
| `engine_phase.py` | Phase status, budget warning/timeout, transitions, phase events |
| `engine_observe.py` | Verify task/constraint, full test, hidden probe, observation |
| `engine_finish.py` | Finish, report, notes, budget guard |
| `detector.py` | Pure observation → diagnosis |
| `evidence.py` | Git diff, hashes, command result, failures, done checks, restore |
| `scheduler.py` | Verify cache, selective checks, full-suite policy |
| `injector.py` | Deterministic initial/wake prompt |
| `adapters/` | OpenCode, Claude, generic, PTY |
| `process.py`, `winjob.py`, `winproc.py` | Spawn, stream, timeout, freeze probe, kill tree |
| `vault.py`, `vault_runner.py`, `blind_runner.py`, `vault_validate.py` | Hidden tests, validation, blind grading |
| `gate/` | AST anti-slop scanner, rules, baseline, SARIF, autofix |
| `ui.py`, `ui_deck.py`, `tui.py`, `dashboard.py`, `daemon.py` | read-only views, Cyber-Deck, HTML, HTTP control plane |
| `doctor.py`, `detect.py`, `skill_install.py`, `update.py` | env check, test runner detect, skill install, update notice |
| `budget.py`, `globs.py` | Timeout profiles, glob semantics |
| `ci.yml`, `publish.yml` | Test matrix, build, PyPI publish |

---

## 10. Vì sao Waker ổn định?

### 10.1 Chân lý đến từ đĩa

- Không có LLM nào quyết định done trong loop.
- `git diff` + `exit code` + hash là nguồn sự thật.
- Agent output chỉ dùng để phát hiện claim, blocked, failure text.

### 10.2 Hợp đồng bị đóng băng

- Contract hash lưu lúc prepare.
- Test hash lưu lúc prepare.
- Task status là derived, không nằm trong contract.
- Agent sửa test → `TAMPER`.
- Agent sửa contract → integrity fail.

### 10.3 Ghi state an toàn

- `write_json_atomic` tránh file JSON nửa vời.
- `events.jsonl` append-only.
- `run.lock` ngăn 2 supervisor cùng run.
- `checkpoint` trước/sau kick để có mốc git.
- Resume giữ generation và elapsed offset.

### 10.4 Chống treo/lặp

- `turn_timeout`
- `max_wall_clock`
- `freeze_after` + file activity probe
- `max_kicks`
- `max_cost`
- `fingerprint` + `THRASH`/`STALL`
- Win32 Job Object + taskkill tree

### 10.5 Tiết kiệm

- Plan rules và lint: 0 token.
- Anti-slop: deterministic AST, không gọi model.
- Verify theo scope, cache theo digest.
- Full suite chỉ chạy khi cần.
- Chỉ scan file thay đổi (audit mặc định changed-only; engine scan changed files).
- Baseline suppress legacy debt.

### 10.6 Bằng chứng test hiện tại

- Full suite: **360 passed, 1 skipped**.
- Skip là live OpenCode E2E, phải bật `WAKER_LIVE_TEST=1`.
- Release v2.3.1 đã qua CI, build, twine và PyPI.
- Audit repo hiện tại: **0 errors, Grade A**.

---

## 11. Hạn chế và rủi ro cần biết

### 11.1 Waker cần git

`waker run` yêu cầu repo git vì evidence dựa trên diff/checkpoint. Không có git thì không chạy đúng mô hình.

### 11.2 Checkpoint có thể commit working tree

Khi prepare thấy working tree dirty, Waker tạo checkpoint commit. Điều này có thể gom cả thay đổi chưa muốn commit. Nên chạy trên branch/worktree sạch, không có secret chưa commit.

### 11.3 Không phải sandbox

Blind vault chỉ giấu test theo thiết kế, không cách ly process. Worker cùng user có thể đọc máy nếu cố tình. Muốn cách ly thật cần Docker/Windows Sandbox (roadmap).

### 11.4 Cost guard không chính xác cho mọi adapter

- OpenCode: exact.
- Claude: delta từ stream.
- Generic/PTY: 0 — `--max-cost` không đo được.

### 11.5 PTY chỉ Windows

T3 cần `pywinpty` + `pyte` (`pip install "waker-ai[pty]"`). POSIX PTY chưa hỗ trợ đầy đủ.

### 11.6 Anti-slop là heuristic

- Python AST, không phải type checker/compiler.
- Một số rule là warning có chủ ý.
- Không thay thế pytest/ruff/mypy/security review.
- Baseline phải được quản lý cẩn thận, không dùng để che code mới.

### 11.7 Một số metadata chưa được enforce runtime

Trong v2.3.1:

- `depends_on` được parse/serialize nhưng không phải gate thứ tự thực thi.
- `test_writer` được parse nhưng chưa có cơ chế red→green đầy đủ.
- `questions` chủ yếu là dữ liệu plan; Grill-Me là instruction trong skill, không phải code-enforced question engine.
- Phase được chọn theo task còn thiếu, không phải dependency graph tổng quát.

### 11.8 Chatbox không được tự nhận done

Skill `waker` chỉ dẫn agent đọc `status`/`report`. Nếu chatbox nói “xong” khi chưa có report, đó là lỗi của agent, không phải Waker.

### 11.9 Trạng thái không có run

`waker status` trên repo chưa có `.waker/runs` trả exit 1 và `no runs in .waker/runs`. Đây là hành vi dữ liệu, không phải crash.

---

## 12. CLI cheat sheet

```powershell
# Contract
waker detect --repo .
waker plan --prompt "..." --out .waker/tasks.yaml --phases auto --profile large
waker lint --tasks .waker/tasks.yaml --repo .

# Run
waker run --tasks .waker/tasks.yaml --adapter opencode --model <model> --test "pytest -q"
waker start --detach --tasks .waker/tasks.yaml --adapter opencode --model <model> --test "pytest -q"
waker stop --repo .
waker run --resume <run_id> --repo .
waker resume <run_id> --repo . --extend 30m

# Observe
waker status --repo . --format md
waker status --repo . --format json
waker report --repo .
waker watch --repo . --run <run_id>
waker watch --repo . --run <run_id> --window
waker watch --repo . --run <run_id> --mini
waker dashboard --repo . --open
waker serve --repo .

# Hidden tests
waker vault init --repo .
waker vault add --vault <id> --suite auth --task T1 <file>
waker vault list --vault <id>
waker vault validate --vault <id> --repo .
waker vault rm --vault <id> --suite auth --yes

# Quality
waker audit --all
waker audit --all-gates
waker audit --all --format json
waker audit --all --format sarif > waker.sarif
waker audit --all --write-baseline

# Environment / skill
waker doctor
waker setup
waker install-skill --for opencode --global
```

---

## 13. Checklist vận hành an toàn

Trước khi chạy:

- [ ] Repo sạch hoặc hiểu rõ checkpoint sẽ commit gì.
- [ ] `scope` và `verify` thật sự kiểm chứng được task.
- [ ] Test files đã có/đã commit; không đưa test vào scope worker.
- [ ] `waker lint` 0 errors.
- [ ] Phase budgets + reserve không vượt profile.
- [ ] Nếu dùng hidden vault: đã `validate` và không đưa path cho worker.
- [ ] Chọn adapter đúng; `doctor` thấy CLI.
- [ ] Có `--test` nếu muốn full suite gate.
- [ ] Có `--max-kicks`, `--max-cost`, timeout hợp lý.

Trong khi chạy:

- [ ] Xem `waker status`/`waker watch` thay vì đoán.
- [ ] Không sửa contract.
- [ ] Không sửa test.
- [ ] Không chạy thêm một Waker khác trên cùng working tree.
- [ ] Nếu timeout, dùng `resume --extend` sau khi hiểu lý do.

Sau khi chạy:

- [ ] Đọc `waker report`.
- [ ] Kiểm tra task done/pending thật.
- [ ] Kiểm tra hidden/quality.
- [ ] Human review các thay đổi rủi ro.
- [ ] Chỉ merge/publish sau khi con người nghiệm thu.

---

## 14. Kết luận ngắn

Waker là một **lớp kiểm chứng và cưỡng chế quy trình** đặt ngoài AI agent:

```text
Contract rõ
  + evidence trên đĩa
  + verify exit code
  + hidden tests
  + anti-slop
  + budget/kick/freeze control
  = không cho phép “done giả”
```

Nó không làm agent thông minh hơn. Nó làm **kết quả của agent đáng tin hơn**, và làm cho các run dài có thể chạy qua đêm mà vẫn có bằng chứng, audit trail và điểm dừng rõ ràng.
