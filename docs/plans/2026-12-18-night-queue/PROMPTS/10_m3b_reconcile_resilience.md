# Prompt 10 — M3b: Reconcile/reattach + auto-resume detached + resilience

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 6.3, 7.5, 7.6, 7.10, 10.5, 11, 12 (M3b), 13.1  
**Depends:** Prompt 09 (M3a-3)  
**Verify:** `pytest -q`

## Việc cần làm

1. **Reconcile/reattach khi `queue run`/`queue resume` khởi động** (mục 7.10):
   - acquire queue.lock (stale check); load state; nếu state `running`/`waiting_window`:
     - `current_job_id` có `current_run_id`:
       - `run.json` terminal → cập nhật job done/failed/timeout rồi tiếp tục loop;
       - `run.lock` PID còn sống (Waker child sống dù queue daemon chết) → **reattach**: event `queue.reconciled_running`, monitor tiếp run đó, không start run mới; không acquire trùng repo.lock cản child;
       - Waker PID chết, `run.json` chưa terminal → job `interrupted`; **auto-resume mặc định BẬT** (`auto_resume_interrupted: true`, `max_auto_resumes` từ settings/night-rules.yaml default 2):
         - dọn stale run lock; verify contract_hash còn khớp snapshot (mismatch → không resume, paused/needs_input);
         - gọi **detached** `daemon.start_detached(repo, ["--repo", str(repo), "--resume", run_id], run_id)` (tương đương CLI `waker start --resume <run_id> --detach`; **KHÔNG** dùng `waker resume <run_id>` foreground); cần truyền env repo lock token nếu cơ chế lock yêu cầu (child adopt/refresh);
         - tăng `resume_count`, event `job.auto_resumed`, monitor tiếp; nếu vượt `max_auto_resumes` / resume start lỗi / lại interrupted → job `interrupted`, queue `paused` reason `interrupted`, report rõ, không vòng lặp vô hạn;
       - không có `run.json`/run dir → job `interrupted`, thử auto-resume nếu có run state; nếu không → paused/interrupted.
     - manifest check `.waker/queue/manifest.yaml` + `spec_hash`; mismatch/thiếu → paused/needs_input.
   - Nếu state corrupt → lỗi rõ, không tự xóa/ghi đè state.
   - Reset `pid` queue; event `queue.resumed` nếu trước đó paused/stopped.
2. **`queue resume` / pause / retry integration**:
   - `queue resume` từ paused/stopped do window/budget/manual/interrupted: tiếp tục đúng state; nếu current job interrupted + auto_resume off/hết lượt → giữ paused/needs người, không tự chạy lại terminal failure.
   - `queue retry <id>` (đã có từ M2c) verify lại contract hash trước khi cho retry; reset `resume_count=0` theo attempt (test end-to-end với auto-resume); không reset total cost.
   - `pause` giữa các job và trong khi job đang chạy: job hiện tại chạy xong → queue `paused` reason `manual`, daemon exit; resume chạy job kế đúng thứ tự.
3. **Robustness tests mới** (`tests/test_queue_reconcile.py` hoặc bổ sung):
   - queue daemon chết, Waker run còn sống → reattach, run xong, job done, job 2 chạy; không start trùng run;
   - cả hai chết (`run.json` running non-terminal) → auto-resume assert đúng args detached `start_detached(..., ["--repo", repo, "--resume", run_id], run_id)` và KHÔNG gọi foreground `waker resume`; `resume_count` tăng; resume thành công → done/next;
   - auto-resume thất bại/quá `max_auto_resumes` → paused `interrupted` + report; `max_auto_resumes` override từ night-rules.yaml;
   - contract tamper trước resume → không resume;
   - retry reset resume_count=0, attempt mới auto-resume lại đủ lượt;
   - state corrupt fail closed; manifest mismatch;
   - stop fallback (đã có ở prompt 09) vẫn pass; external repo.lock manual vs queue race; queue stop --now fallback khi daemon chết.
4. Chạy `pytest -q` toàn bộ; sửa đến khi xanh; không sửa test cũ để pass.

## Acceptance / báo cáo

- Reconcile/reattach, auto-resume detached đúng lệnh, retry/resume/pause, stop fallback và race tests pass; toàn bộ `pytest -q` xanh; báo cáo file, test count, verify.
