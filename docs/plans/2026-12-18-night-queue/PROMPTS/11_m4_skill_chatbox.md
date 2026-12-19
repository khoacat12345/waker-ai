# Prompt 11 — M4: Skill chatbox `@waker queue setup` + Grill-Me

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 8, 12 (M4), 13.1  
**Depends:** Prompt 09 (M3a-3), tốt nhất sau Prompt 10 (M3b)  
**Verify:** `pytest -q`

## Việc cần làm

Cập nhật skill templates trong `src/waker/skill_templates/` cho `opencode/SKILL.md`, `claude/SKILL.md`, `gemini/SKILL.md`, `generic/AGENTS.md` (giữ flow cũ `@waker <prompt>` việc lẻ; thêm section Night Queue đồng bộ giữa các template):

1. Trigger canonical: **`@waker queue setup <mục tiêu>`**; alias chấp nhận **`@waker-queue-setup <mục tiêu>`**; chỉ dùng một skill Waker, không tạo skill rời.
2. Flow `@waker queue setup`:
   - **Grill-Me ngân sách/thời gian** (tối đa 3 câu blocking, 1 lượt, chỉ hỏi khi thiếu):
     1. cost cap cả đêm (`max_total_cost_usd`) + per-job cap;
     2. window `HH:MM-HH:MM` + max phase 15–30m + profile `overnight`;
     3. failure policy (default stop-on-failure; có muốn continue không).
     - Nếu user không nêu/“tùy” → đề xuất default an toàn theo `.waker/night-rules.yaml` và hiển thị trong bảng duyệt; không hứa cost chính xác trước (provider không báo cost → unknown/0).
   - Architect mode: đọc repo/docs; chia job/sub-phase nhỏ; **bắt buộc phases tường minh (không auto-wrap)**; mỗi phase ≤ 3 task, budget 15–30m, mỗi task scope + verify thật, depends_on, max_cost_usd, profile overnight; không bịa scope/verify; việc mơ hồ để `needs_input`.
   - Ghi plan nguồn tracked (gợi ý `docs/night-queue.yaml`) → `waker queue import --file ... --repo .` / cập nhật queue runtime nếu phù hợp → `waker queue prepare --repo .`.
   - In bảng duyệt: job id/title, phases/tasks, budget thời gian, max cost/job, tổng cost cap, window, failure policy, lint status (`ready`/`needs_input`); **không tự arm/run** khi còn `needs_input` hoặc chưa duyệt.
   - Hỏi đúng 1 câu: `Chạy qua đêm? (ok / sửa)` — chỉ `ok`/`1`/`chạy` mới coi là duyệt.
   - Khi duyệt: `waker queue arm --all --repo .` (nếu user đồng ý bỏ qua needs_input thì dùng `--ready-only` + nêu rõ job bỏ qua) rồi `waker queue run --detach --repo . --window <...> --max-total-cost <...>`; trả `queue_id`/PID, lệnh `waker queue status --repo .`, `waker queue report --morning --repo .`.
   - Lệnh khác: `@waker queue status/report` chỉ đọc; `stop/pause/resume/retry <id>` gọi CLI đúng, báo trạng thái thật.
   - User sửa plan bằng lời: sửa queue source → `prepare` lại → in bảng mới → hỏi duyệt lại.
   - An toàn: không merge/deploy; không sửa test để pass; không dùng `waker resume` foreground cho auto-resume; không nhồi nhiều phase lớn vào 1 job; không tự arm khi chưa duyệt.
3. Tests skill (bổ sung `tests/test_skill_install.py` hoặc test mới):
   - tất cả template chứa `@waker queue setup` + alias `@waker-queue-setup`, phases tường minh/không auto-wrap, ≤3 task/phase, budget 15–30m, scope/verify, Grill-Me cost/window/failure, approval gate `ok`, `--ready-only`, `queue status/report`;
   - giữ test cũ (flow `@waker`, watch, stop, blind evaluation…) pass.
4. Cập nhật docs ngắn nếu cần (`README.md`/`OVERVIEW.md` section Night Queue CLI/skill; không sửa untracked docs ngoài phạm vi nếu không cần). Nhắc user chạy `waker setup` / `install-skill` để sync skill đã cài.
5. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- Skill templates đồng bộ, trigger + Grill-Me + approval gate + lệnh CLI khớp plan; tests pass; toàn bộ `pytest -q` xanh; báo cáo file, test count, verify.
