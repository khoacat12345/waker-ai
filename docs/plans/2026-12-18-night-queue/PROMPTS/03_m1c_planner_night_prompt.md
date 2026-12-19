# Prompt 03 — M1c: Planner prompt cho sub-phase/night mode

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 5.3, 7.3  
**Depends:** Prompt 01 (M1a)  
**Verify:** `pytest -q`

## Việc cần làm

1. Cập nhật `src/waker/llm_plan.py` để hỗ trợ night/queue planning mà **không phá hành vi mặc định** hiện tại:
   - Thêm `night_mode: bool = False` (hoặc hàm `build_night_meta_prompt`) cho `build_meta_prompt`/`generate_contract`; mặc định `False` giữ nguyên prompt cũ từng ký tự logic/tests cũ.
   - Night meta prompt yêu cầu model output YAML contract gồm:
     - `phases:` với `id`, `name`, `budget` (ví dụ `15m`/`20m`/`30m`); tổng budget + reserve vừa profile overnight;
     - mỗi phase ≤ 3 task; không gộp việc lớn; mỗi task có `scope` (glob thật) + `verify` (lệnh thật, không trivial) + `phase`; constraint có `check`; `depends_on` nếu cần;
     - nếu thiếu thông tin để đặt scope/verify → không bịa; ghi rõ trong questions hoặc trả về lỗi để caller đánh dấu `needs_input`;
     - tối đa 12 task, không trùng id/scope.
   - Đảm bảo `extract_yaml`/`parse_contract_text` đọc được `phases` (kiểm tra/ bổ sung nếu cần; phases phải được `PlanBundle` giữ lại).
   - Không tự gọi mạng/OpenCode trong tests (dùng `runner` stub như hiện có).
2. Tests (`tests/test_llm_plan.py` bổ sung):
   - default `build_meta_prompt`/`generate_contract` giữ hành vi cũ (tests cũ pass);
   - night mode prompt chứa yêu cầu phases/budget/max 3 task/scope/verify/không bịa;
   - runner stub trả YAML có phases → bundle có phases + tasks đầy đủ; YAML thiếu phases vẫn parse được để `queue_rules` báo lỗi (không crash);
   - YAML hỏng/không có tasks → lỗi rõ như cũ.
3. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- Có night mode planner + tests; default behavior không đổi; toàn bộ `pytest -q` xanh; báo cáo file, test count, verify.
