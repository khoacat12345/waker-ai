# Waker Night Queue — Prompt Queue v2 (granular, 2026-12-18)

**Repo:** `C:\Users\tuank\waker-ai`  
**Source of truth:** `docs/WAKER_ALL_NIGHTER_PLAN.md` (DRAFT v2, 2026-12-18)  
**Queue order:** `01 → 02 → … → 11` (tuần tự trong cùng repo; không chạy song song).  
**Tổng prompt bên Waker:** **11** (tách nhỏ theo vertical slice, mỗi prompt verify độc lập).

| # | File | Milestone / Deliverable | Depends |
|---|---|---|---|
| 01 | `PROMPTS/01_m1a_queue_rules_schema.md` | M1a — `queue_rules.py`: rules schema/defaults/loader | — |
| 02 | `PROMPTS/02_m1b_validate_night_contract.md` | M1b — `validate_night_contract` + tests | 01 |
| 03 | `PROMPTS/03_m1c_planner_night_prompt.md` | M1c — planner night mode prompt + tests | 01 |
| 04 | `PROMPTS/04_m2a_queue_store_state_manifest.md` | M2a — queue store/state/manifest/spec_hash/path validation + tests | 01,02 |
| 05 | `PROMPTS/05_m2b_cli_add_import_prepare.md` | M2b — CLI add/import/prepare/list/show + tests | 03,04 |
| 06 | `PROMPTS/06_m2c_cli_arm_audit_retry.md` | M2c — CLI arm/unarm/remove/ready-only/audit/retry + tests | 05 |
| 07 | `PROMPTS/07_m3a_repo_lock.md` | M3a-1 — repo-level lock dùng chung manual + queue + tests | 06 |
| 08 | `PROMPTS/08_m3a_daemon_sequential.md` | M3a-2 — daemon sequential loop + selection/deps/failure + tests | 07 |
| 09 | `PROMPTS/09_m3a_budget_window_stop_report.md` | M3a-3 — budget clamp + manifest freeze guard + window + pause/stop + report/status + tests | 08 |
| 10 | `PROMPTS/10_m3b_reconcile_resilience.md` | M3b — reconcile/reattach + auto-resume detached + resume/pause/retry + stop fallback + race tests | 09 |
| 11 | `PROMPTS/11_m4_skill_chatbox.md` | M4 — skill templates `@waker queue setup` + Grill-Me + tests | 09,10 |

## Quy tắc chung khi chạy queue

- Đọc `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 trước khi code; đặc biệt các điểm đã chốt: auto-resume dùng detached `start_detached(repo, ["--repo", repo, "--resume", run_id], run_id)` / `waker start --resume <run_id> --detach` (không dùng `waker resume` foreground); remaining-budget clamp; manifest freeze + `spec_hash`; multi-night MVP = một đêm; repo-level advisory lock; tokens best-effort; arm audit; `--ready-only`.
- Prompt 01 tạo nhánh `feat/night-queue` từ trạng thái hiện tại nếu chưa có; các prompt sau tiếp tục trên nhánh đó. Không đụng `main`.
- Không xóa/sửa untracked docs hiện có ngoài phạm vi; không revert thay đổi của prompt trước.
- Mỗi prompt: code + tests + chạy `pytest -q` xanh + báo cáo ngắn (file, test count, verify). FAIL thì dừng và báo rõ, không sửa test cũ để pass.
- Không tự merge/deploy; không gọi OpenCode/mạng thật trong tests.
