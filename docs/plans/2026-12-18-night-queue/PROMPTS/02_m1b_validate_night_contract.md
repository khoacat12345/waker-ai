# Prompt 02 — M1b: `validate_night_contract` + tests

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 5.1, 5.2, 5.3  
**Depends:** Prompt 01 (M1a)  
**Verify:** `pytest -q`

## Việc cần làm

1. Trong `src/waker/queue_rules.py`, thêm:
   - `validate_night_contract(bundle, rules, *, profile="overnight", has_vault=False) -> list[planner.LintIssue]` (hoặc object tương đương có `.level`, `.task_id`, `.message`; dùng `planner.LintIssue` nếu phù hợp) và helper `has_blocking_issues(issues)`.
   - Không thay thế `planner.lint_contract`; caller sẽ gọi cả hai. Kiểm tra:
     - **Bắt buộc phases tường minh** (`require_phases=True`): bundle.phases phải không rỗng; **không auto-wrap**. Mọi task + constraint phải có `phase` hợp lệ thuộc bundle.phases.
     - Mỗi phase: có budget > 0; budget giây ≤ `max_phase_minutes` (dùng `budget.parse_duration`); nếu `require_phase_budget` mà thiếu budget → lỗi.
     - Tổng budget các phase + reserve hợp lệ theo `budget.validate_phase_budget` với profile (nếu profile hợp lệ); profile lạ → lỗi.
     - Số task + constraint mỗi phase ≤ `max_tasks_per_phase`; tổng task/constraint ≤ `max_tasks_total` nếu set.
     - Task `blind` không có `vault_id`/`has_vault` và rule không cho phép → lỗi.
     - Nếu `require_scope`/`require_verify` bật, nhắc/kiểm tra lại scope/verify cơ bản (không thay thế lint hiện có; bỏ qua constraint dùng `check`).
     - Message lỗi phải nêu rõ phase/task id và hướng sửa (ví dụ `[P1] 7 tasks > max_tasks_per_phase=3 — split phase`).
2. Tests mới trong `tests/test_queue_rules.py` (bổ sung):
   - pass contract chuẩn: phases P1/P2, 1–3 task/phase, budget 15–20m, scope/verify đủ;
   - fail: thiếu phases; task thiếu phase; task phase không tồn tại; phase rỗng?; phase > 3 task (đếm cả constraint); phase thiếu budget; budget > 30m; tổng budget vượt profile/reserve; blind không vault; profile lạ; max_tasks_total vượt;
   - task constraint dùng `check` không bị báo thiếu verify oan.
3. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- `validate_night_contract` + tests pass; toàn bộ `pytest -q` xanh; báo cáo file, test count, verify.
