# Prompt 07 — M3a-1: Repo-level advisory lock dùng chung manual + queue

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 7.6, 7.5, 11  
**Depends:** Prompt 06 (M2c)  
**Verify:** `pytest -q`

## Việc cần làm

1. Thêm helper repo-level advisory lock trong `src/waker/state.py` cho `.waker/repo.lock`:
   - JSON `{pid, kind: "manual"|"queue", owner_id, run_id, queue_id, token, created_at}`.
   - `acquire_repo_lock(repo, {kind, owner_id, run_id=None, queue_id=None, token=None})`: atomic `os.open(O_CREAT|O_EXCL)`; nếu tồn tại + PID sống (`winproc.pid_alive`) → raise lỗi rõ kèm owner/kind/pid; nếu PID chết → stale, xóa/thay thế; trả token + record.
   - `adopt_repo_lock(repo, token, pid=None)` (verify token, update pid sang process hiện tại/pid truyền vào), `release_repo_lock(repo, token)`, `repo_lock_info(repo)`; stale check bằng PID.
2. Tích hợp **manual**:
   - `waker run` foreground (trong engine/cmd_run): acquire repo lock khi bắt đầu (kind `manual`, owner_id = run_id hoặc process owner), adopt nếu env `WAKER_REPO_LOCK_TOKEN` có sẵn (queue child), release trong `finally`; nếu lock live khác → lỗi rõ (exit 2) trước khi sửa/chạy repo.
   - `waker start` detached: parent acquire lock + token trước khi spawn child; truyền env `WAKER_REPO_LOCK_TOKEN` cho child qua `_child_env`/helper; sau khi có `record.pid` cập nhật lock pid sang child pid; child (cmd_run) adopt token (verify token + rewrite pid) và release khi kết thúc; spawn fail → parent release.
   - Tránh deadlock với chính child (child không acquire lần 2 khi đã có token hợp lệ); giữ tương thích tests hiện có (cập nhật test cũ nếu cần nhưng không che lỗi).
3. Hỗ trợ queue helper (chưa cần daemon loop): cho phép queue code acquire lock với kind `queue`, queue_id, run_id, token; truyền token qua env cho Waker child tương tự `start`; `stop_run` fallback đọc `run.lock` pid nếu thiếu daemon record (có thể để prompt 09/10 dùng).
4. Tests mới `tests/test_repo_lock.py` (+ cập nhật tests `start/run` nếu cần):
   - acquire/release/adopt/stale; hai lock sống conflict; stale PID được thay; release sai token không xóa;
   - manual run acquire; manual start detached truyền token/adopt pid (dùng fake child hoặc test helper); spawn fail release;
   - queue kind conflict manual; manual blocked khi queue lock live; lock file JSON đúng schema, path `.waker/repo.lock`;
   - không phá test `waker start/run/resume` hiện có; fake agent tests vẫn chạy.
5. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- Repo lock dùng chung hoạt động cho manual start/run + queue; stale/adopt/conflict tests pass; toàn bộ `pytest -q` xanh; báo cáo file, API public cho prompt sau, test count, verify.
