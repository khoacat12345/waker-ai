# Prompt 08 — M3a-2: Queue daemon sequential loop + selection/deps/failure

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 3.3, 3.4, 6, 7.4, 7.5, 7.9, 7.10 (basic), 11  
**Depends:** Prompt 07 (repo lock)  
**Verify:** `pytest -q`

## Việc cần làm

Triển khai daemon chạy queue tuần tự cơ bản trong `queue.py`/CLI (chưa cần window/budget clamp/report đầy đủ — prompt 09 làm; nhưng kiến trúc phải nối tiếp được):

1. CLI `waker queue run [--repo] [--detach]` (foreground trước; `--detach` dùng cơ chế spawn detached tương tự Waker, ghi log `.waker/logs/queue-<queue_id>.log`, record/PID vào queue.lock/state; tránh console flash Windows):
   - acquire `queue.lock` (stale check); load state + manifest; **chỉ dùng manifest snapshot/state**, không reload `.waker/queue.yaml` khi đang chạy.
   - Chọn job: `armed`, `enabled != false`, theo `order`; tất cả `depends_on` phải `done`; dep fail/timeout/cancelled/interrupted/blocked → job `blocked`; `enabled:false` → `skipped`; không còn job chạy được → `completed` hoặc `completed_with_errors` (nếu có job fail do `continue_on_failure`).
   - Start job:
     - acquire repo-level lock (kind queue, queue_id, run_id, token; nếu conflict live → queue `paused`/dừng reason `external_run`, event/report; không start); build run args `--repo`, `--tasks <frozen>`, `--adapter`, `--model`, `--test`, `--profile`, `--max-kicks`, `--max-cost` (nếu job có >0; prompt 09 sẽ clamp remaining), `--run-id`; gọi `daemon.start_detached(repo, run_args, run_id)` với env token repo lock (không dùng shell); lưu state job `running` (run_id, run_dir, started_at, attempt), queue `running`, event `job.started`, heartbeat.
     - Hỗ trợ **injectable spawn/runner** (option/test hook hoặc module function) để tests dùng fake agent/runner không gọi OpenCode/mạng thật.
   - Monitor run:
     - poll `RunPaths.state` (`run.json`) mỗi `poll_interval_sec` (default 2; cho phép override);
     - terminal khi `ended_ts` + `diagnosis`; map đúng bảng plan mục 6.3: `DONE` → done; `TIMEOUT` → timeout; `status aborted`/exit 130 do queue stop → cancelled (stop ở prompt 09); `BREAKER`/`BLOCKED`/`SUSPECT_TEST`/`CONTRACT_TAMPER`/... → failed; Waker chết không terminal → `interrupted` (auto-resume để prompt 10);
     - đọc `cost_usd`, `kicks`, `diagnosis`, `status`, `phase_statuses`; tokens best-effort từ ledger/events nếu có (thiếu `null`); cập nhật state/event `job.finished|failed|timeout|interrupted` + heartbeat; release/adopt repo.lock đúng lifecycle (child release khi xong; nếu fallback cần dọn stale).
   - Failure policy: `stop_on_failure`/job `on_failure`/CLI `--continue-on-failure` precedence CLI > job > setting > default stop. `stop`: queue `failed`, job còn `armed` giữ nguyên, event `queue.failure_stop`, daemon exit; `continue`: đánh dấu job fail/timeout, block dependents, chạy job kế independent, cuối `completed_with_errors`.
   - `queue status [--json]` cơ bản: đọc state + lock/daemon alive + job summary + current run state từ `run.json` (không mutate).
   - Release queue.lock trong `finally`; ghi events.jsonl; state atomic sau transitions.
2. Tests mới `tests/test_queue_runner.py` (fake agent/runner):
   - happy path 2 job: chạy tuần tự, 2 run dirs, state/events đúng, không overlap, repo lock acquire/release;
   - job fail stop-on-failure: job 2 giữ armed, queue failed, không tạo run job 2;
   - continue-on-failure + dependency blocked + independent runs + completed_with_errors;
   - enabled:false skipped; dep cycle/missing đã chặn từ trước;
   - external repo.lock live → paused external_run, không start;
   - Waker process chết không terminal → interrupted + queue paused (chưa auto-resume).
3. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- Queue chạy tuần tự 2 job bằng fake runner trong tests; selection/deps/failure/state/events/status cơ bản hoạt động; toàn bộ `pytest -q` xanh; báo cáo file, test count, verify + hook/API cho prompt 09.
