# Prompt 06 — M2c: CLI `arm / unarm / remove` + audit + `retry` state

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 3.3, 4.3, 6.2, 6.4, 7.5 (retry), 13.1  
**Depends:** Prompt 05 (M2b)  
**Verify:** `pytest -q`

## Việc cần làm

1. Thêm CLI `waker queue arm|unarm|remove|retry`:
   - `arm (--all [--ready-only] | <id>...)`:
     - mặc định `--all` từ chối toàn bộ (exit 2) nếu còn job chưa `ready` (gồm `needs_input`/`draft`), liệt kê job chặn;
     - `--ready-only` chỉ arm các job `ready`, bỏ qua `needs_input`/`draft` (nêu rõ job bị bỏ qua); job `enabled:false` → `skipped` không arm;
     - với từng job được arm: re-lint/verify `contract_hash` khớp snapshot, `tasks.yaml` tồn tại; snapshot `.waker/queue/manifest.yaml` + tính `spec_hash`; nếu manifest/hash lỗi → fail closed;
     - ghi audit vào state job/queue: `armed_by` (OS user hoặc env `WAKER_OPERATOR`), `approved_at` ISO, `spec_hash`, `contract_hash`; queue status `armed`;
     - id không tồn tại/trạng thái không hợp lệ → lỗi rõ exit 2.
   - `unarm <id>`: chỉ job `armed` → về `ready`, xóa audit arm? (giữ event/lưu `unarmed_at` nếu muốn); không cho unarm job running.
   - `remove <id>`: chỉ cho phép trạng thái an toàn (`draft`, `needs_input`, `ready`, `done`, `failed`, `timeout`, `cancelled`, `blocked`, `skipped` — không running/interrupted); xóa spec khỏi queue.yaml + state job + job dir an toàn trong `.waker/queue/jobs/`; nếu job khác depends_on job bị xóa → từ chối hoặc báo lỗi rõ (chọn policy an toàn: từ chối nếu còn dependent).
   - `retry <id>`: chỉ job `failed`/`timeout`/`interrupted`; chuyển `ready` hoặc `armed` (chọn một hành vi rõ ràng, ghi vào help/test; đề xuất → `armed` nếu queue đã arm? hoặc `ready` để user arm lại; hãy chọn `ready` + in hướng dẫn `arm` để an toàn, trừ khi có `--arm`), `attempt += 1`, **reset `resume_count = 0`**, kiểm tra contract_hash còn khớp snapshot (nếu không → yêu cầu `prepare` lại, job `needs_input`), ghi event `job.retried`; không reset total cost queue.
2. Cập nhật state/event/report fields liên quan nếu còn thiếu; cập nhật `list`/`show` hiển thị `attempt`/`resume_count`/armed_by/approved_at.
3. Tests mới trong `tests/test_queue_cli.py` hoặc `test_queue_arm.py`:
   - arm --all reject khi có needs_input; arm --ready-only bỏ qua đúng; arm id lẻ; enabled:false → skipped;
   - spec_hash/manifest tạo đúng + thay đổi queue.yaml làm spec_hash đổi; contract tamper sau prepare → arm fail;
   - audit `armed_by`/`approved_at`; `WAKER_OPERATOR` override;
   - unarm/remove constraints (không xóa job running; chặn remove khi có dependent); job dir removed an toàn;
   - retry reset resume_count, attempt tăng, contract hash mismatch bị chặn; exit codes.
4. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- arm/ready-only/unarm/remove/retry hoạt động đúng + audit; tests pass; báo cáo file, test count, verify + hành vi retry đã chọn.
