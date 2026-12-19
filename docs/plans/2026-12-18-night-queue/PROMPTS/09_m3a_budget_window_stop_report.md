# Prompt 09 — M3a-3: Budget clamp + manifest freeze guard + window + stop/pause + report

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 3.4, 7.5, 7.7–7.9, 7.11, 11, 13.1  
**Depends:** Prompt 08 (M3a-2)  
**Verify:** `pytest -q`

## Việc cần làm

Hoàn thiện các guard/vận hành của queue daemon M3a; giữ toàn bộ behavior prompt 08.

1. **Remaining budget clamp** (mục 7.8):
   - Trước mỗi job: `remaining = max_total_cost_usd - total_cost` (nếu cap > 0); `remaining <= 0` → queue `paused` reason `budget_exhausted`, không start job, event/report.
   - `--max-cost` truyền cho Waker: nếu job `max_cost_usd > 0` → `min(job.max_cost_usd, remaining)`; nếu job unlimited/0 và cap > 0 → `remaining`; nếu không có total cap → job cap như cũ; ghi `effective_max_cost` vào state/report.
   - Cộng `total_cost_usd` từ `run.json.cost_usd` sau mỗi job; `max_jobs_per_night` → `paused` reason `max_jobs_reached` (hoặc window_ended tùy chọn, ghi rõ).
   - Tests bắt buộc: remaining `$0.10` + job cap `$1.0` → `--max-cost 0.10`; job unlimited + cap còn `$0.10` → `--max-cost 0.10`; remaining <= 0 → budget_exhausted; total cost cộng dồn đúng.
2. **Manifest freeze guard** (mục 4.1/7.10):
   - Trước start job: verify `.waker/queue/manifest.yaml` + `spec_hash` state; thiếu/mismatch → queue `paused`/`needs_input`, không chạy.
   - Trong lúc chạy: **không reload `.waker/queue.yaml`**; nếu file bị sửa so với manifest → ghi event `queue.spec_changed` + cảnh báo report, vẫn dùng manifest snapshot; muốn áp dụng phải stop → prepare → arm.
   - Tests: sửa queue.yaml giữa run không đổi job/order; mismatch spec_hash bị chặn; manifest missing.
3. **Window / multi-night** (mục 7.7):
   - `--window HH:MM-HH:MM` (hỗ trợ qua nửa đêm; `--now` bỏ qua window), parse/validate lỗi rõ; `--profile` override default nếu cần.
   - Ngoài window khi start → queue `waiting_window`, sleep/poll đến next start (phản hồi stop request); trong window chạy job.
   - Hết window sau job/không start job mới → queue `paused` reason `window_ended`, daemon exit (MVP 1 queue run = 1 đêm); job còn lại giữ `armed`; report ghi “còn N job armed cho đêm sau”.
   - `queue resume` cơ bản: từ paused/stopped (window/budget/manual) tiếp tục các job `armed`.
   - Tests với clock injectable: waiting, window end giữa/sau job, `--now`, resume.
4. **Pause / stop** (mục 3.5/7.5):
   - `queue pause`: không start job mới; job hiện tại chạy xong rồi queue `paused` reason `manual`, giữ job còn `armed`, daemon exit; nếu không có job chạy → pause ngay.
   - `queue stop [--now]`: dừng ngay job hiện tại: gọi `stop_run(repo, run_id)`; **fallback** nếu thiếu `.waker/daemon/<run_id>.json` nhưng `.waker/runs/<run_id>/run.lock` còn PID sống → đọc `run_lock_pid(paths)` và kill_tree(pid), mark state aborted/cancelled, event `queue.stop_fallback_lock`; job `cancelled`, queue `stopped`, release locks, report. `--now`: nếu daemon không phản hồi trong timeout → CLI fallback stop_run/run.lock + kill daemon tree.
   - Test foreground + detached stop/pause; process tree kill bằng fake long-running process/pid file; fallback lock.
5. **Report / status** (mục 7.11):
   - `.waker/queue/report.md` cập nhật sau mỗi job + cuối queue: queue_id, repo, status/reason, start/end, window, totals (done/failed/timeout/blocked/skipped, cost, tokens best-effort), bảng job (order/id/title/status/diagnosis/run_id/duration/kicks/cost/tokens/effective_max_cost/contract/report path), blockers/lint/needs_input/spec_changed, next actions.
   - CLI `waker queue report [--morning] [--json] [--repo]`; `queue status [--json]` đầy đủ hơn (daemon alive, queue_id, pause reason, current job, lock).
   - Events bổ sung: `queue.waiting_window`, `queue.window_ended`, `queue.budget_exhausted`, `queue.spec_changed`, `queue.paused`, `queue.stopped`, `queue.completed`, `queue.resume...`.
6. Tests mới/bổ sung; giữ tests prompt 08 pass. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- Budget clamp, manifest guard, window/multi-night, pause/stop/fallback, report/status/resume cơ bản có tests pass; toàn bộ `pytest -q` xanh; báo cáo file, test count, verify.
