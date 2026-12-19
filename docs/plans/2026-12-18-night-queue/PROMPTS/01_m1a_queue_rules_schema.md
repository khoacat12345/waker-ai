# Prompt 01 — M1a: `queue_rules.py` schema / defaults / loader

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 5.1, 5.2, 7.1  
**Depends:** none (tạo nhánh `feat/night-queue` nếu chưa có)  
**Verify:** `pytest -q`

## Việc cần làm

1. Tạo nhánh `feat/night-queue` từ trạng thái hiện tại nếu chưa ở nhánh này; không đụng `main`, không xóa/sửa untracked docs hiện có.
2. Tạo `src/waker/queue_rules.py`:
   - `NightRules` dataclass + `DEFAULT_NIGHT_RULES` đúng defaults trong plan:
     `require_phases=True`, `max_tasks_per_phase=3`, `max_phase_minutes=30`, `min_phase_minutes=0`, `require_scope=True`, `require_verify=True`, `require_phase_budget=True`, `max_tasks_total=12`, `allow_blind_without_vault=False`, `default_profile="overnight"`, `stop_on_failure=True`, `no_auto_merge=True`.
   - `load_night_rules(repo) -> NightRules`: đọc `.waker/night-rules.yaml` (optional) theo schema `version: 1 / rules: {...}`; validate kiểu + giá trị (bool/int/duration/string); rule lạ/sai kiểu/giá trị âm/ > max hợp lệ → raise lỗi rõ ràng (fail closed). Không có file → trả defaults.
   - `NightRules` có helper `to_dict()`/`from_dict()` nếu cần cho state/report sau này.
3. Tests mới `tests/test_queue_rules.py`:
   - defaults đúng; load file rỗng/không có file; override hợp lệ (bool/int/minute); override sai kiểu, sai field, version lạ, giá trị âm, max_tasks_per_phase < 1, max_phase_minutes <= 0 → lỗi.
4. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- `queue_rules.py` + tests pass; toàn bộ `pytest -q` xanh; báo cáo file, test count, verify.
