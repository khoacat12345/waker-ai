# Night Plan — Dogfood Waker Night Queue (2 jobs)

## Mục tiêu
Dogfood Night Queue trên chính repo `waker-ai`: viết runbook vận hành
All-Nighter và gắn link runbook vào README qua **2 job tuần tự** (job 2 phụ
thuộc job 1) để kiểm tra luồng queue → Waker Supervisor → verify → DONE → job kế.

## Cài đặt chung (explicit)
- Repo: `C:\Users\tuank\waker-ai`
- Profile: `overnight`
- Adapter: `opencode`
- Model: `opencode-go/deepseek-v4.1-flash`
- Window: `00:00-23:59` (chạy ngay hôm nay; đây là dogfood, không phải lịch đêm thật)
- `max_total_cost_usd`: `0.50`
- `stop_on_failure`: `true`
- `max_kicks`: `2` cho từng job
- `max_cost_usd`: `0.25` cho từng job
- Mỗi job chỉ 1 phase, 1 task; phase budget `15m`.
- Không sửa file test, không sửa source code trong đợt dogfood này.

## Job 1 — `j1-dogfood-runbook`
- Title: `Write Night Queue operator runbook`
- `depends_on`: không có
- Phase `P1` — `Runbook` (budget `15m`)
  - Task `T1`: Tạo file `docs/NIGHT_QUEUE_RUNBOOK.md` bằng tiếng Việt, mô tả
    vận hành Night Queue từ đầu đến cuối. Nội dung bắt buộc có các mục:
    1. Trigger chat: `@waker queue setup`; zero-arg không có prompt **ALWAYS ASK BACK**
       trước khi làm gì; plan rõ ràng + agent review không khúc mắc mới được 0 câu hỏi;
       handoff `<!-- waker:handoff -->`; approval gate `Chạy qua đêm? (ok / sửa)`.
    2. Quy trình CLI: `waker queue import`, `prepare`, `list`, `arm` (`--all` /
       `--ready-only`), `run --detach`, `status`, `watch`, `report --morning`.
    3. UI: một cửa sổ All-Nighter duy nhất cho cả queue/night (`queue watch` /
       `--watch-window`), không mở theo từng job/phase; dùng `--mini`/`--no-fx`
       khi headless/SSH.
    4. Chạy tiếp: `@waker queue go` chỉ dùng cho queue đã prepare+armed; không
       tự arm, không bỏ approval gate; lệnh pause/stop/resume/retry.
    5. Tuần tự & an toàn: 1 job/lúc, repo lock, `depends_on`, mặc định
       `stop_on_failure`, `on_failure: continue`; `interrupted` auto-resume tối
       đa 2 lần; job failed/timeout không tự retry (dùng `queue retry <id>`).
    6. Log/state: `.waker/queue/state.json`, `events.jsonl`, `report.md`,
       `.waker/runs/<run_id>/run.json`, `report.md`, `kick-*/prompt.txt`.
    - `scope`: `docs/NIGHT_QUEUE_RUNBOOK.md`
    - `verify`:
      ```powershell
      python -c "from pathlib import Path; t=Path('docs/NIGHT_QUEUE_RUNBOOK.md').read_text(encoding='utf-8'); required=['@waker queue setup','ALWAYS ASK BACK','Chạy qua đêm','queue arm','queue watch','--watch-window','queue go','auto-resume','stop_on_failure','events.jsonl','report.md']; missing=[x for x in required if x not in t]; print('missing:', missing); raise SystemExit(1 if missing else 0)"
      ```

## Job 2 — `j2-dogfood-readme-link`
- Title: `Link runbook in README Night Queue`
- `depends_on`: `[j1-dogfood-runbook]`
- Phase `P1` — `README link` (budget `15m`)
  - Task `T1`: Cập nhật `README.md` phần Night Queue để thêm một dòng/link rõ
    ràng trỏ tới `docs/NIGHT_QUEUE_RUNBOOK.md` (không sửa nội dung khác ngoài
    phần liên quan Night Queue). Giữ nguyên các mục hiện có.
    - `scope`: `README.md`
    - `verify`:
      ```powershell
      python -c "from pathlib import Path; t=Path('README.md').read_text(encoding='utf-8'); assert 'docs/NIGHT_QUEUE_RUNBOOK.md' in t; print('readme runbook link ok')"
      ```

## Kỳ vọng sau dogfood
- Job 1 chạy trước, được Waker verify `DONE`.
- Chỉ sau khi job 1 `done`, queue mới chạy job 2 (run/session mới), verify
  README link, `DONE`.
- Report cuối: `.waker/queue/report.md`; `git diff` cho đúng 2 file
  (`docs/NIGHT_QUEUE_RUNBOOK.md`, `README.md`) cộng queue artifacts trong `.waker/`.
