# Prompt 05 — M2b: CLI `add / import / prepare / list / show`

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 3.2, 3.3, 5, 7.3, 7.12  
**Depends:** Prompt 03 (M1c), Prompt 04 (M2a)  
**Verify:** `pytest -q`

## Việc cần làm

1. Thêm subcommand `waker queue` vào `cli_parser.py`/`cli.py` (dùng store/rules từ prompt trước):
   - `waker queue add --prompt ...` hoặc `--tasks <file>`; flags: `--repo`, `--id`, `--title`, `--scope` (repeatable), `--verify`, `--via rules|opencode`, `--phases none|auto|manual`, `--profile`, `--adapter`, `--model`, `--test`, `--max-cost`, `--max-kicks`, `--depends-on` (repeatable), `--on-failure stop|continue`. Append job vào `.waker/queue.yaml` + khởi tạo state job `draft`; validate id trùng/cycle/path.
   - `waker queue import --file <yaml> [--repo] [--replace]`: đọc file night-plan dạng `version: 1 / settings: / jobs: [...]` (nguồn tracked gợi ý `docs/night-queue.yaml`), validate + merge vào runtime `.waker/queue.yaml`; `--replace` thay toàn bộ queue jobs; báo lỗi rõ nếu trùng/cycle/schema sai.
   - `waker queue prepare [--job <id> | --all] [--repo]`:
     - `tasks_file`: `planner.load_contract`, copy snapshot vào `.waker/queue/jobs/<id>/tasks.yaml`;
     - `prompt`: `via: rules` → `planner.parse_prompt` + metadata `scope`/`verify` từ job; `via: opencode` → `llm_plan.generate_contract(..., night_mode=True)`; planner lỗi/không có output → job `needs_input` lưu error, không crash;
     - lint: `planner.lint_contract` + `queue_rules.validate_night_contract` (rules từ `load_night_rules`);
     - pass → lưu `spec.json`, `lint.json`, `contract_hash = sha256(tasks.yaml)`, job `ready`;
     - fail → lưu `lint.json` errors/warnings, job `needs_input`; in rõ phase/task lỗi + gợi ý sửa; không tự sửa scope/verify.
   - `waker queue list [--repo] [--json]`: bảng job id/title/status/phases/tasks/lint/depends; hiển thị `skipped` cho job `enabled: false`.
   - `waker queue show <id> [--repo] [--json]`: spec, contract path, lint, status.
   - Exit code: 0 ok, 2 lỗi input/lint/precondition, 1 runtime; không mutate ngoài repo; không in secret.
2. Tests mới `tests/test_queue_cli.py`:
   - add prompt/tasks_file; add thiếu/sai flag; import nhiều job + `--replace`; id trùng/cycle; path traversal bị chối;
   - prepare tasks_file pass/fail; prepare prompt rules thiếu scope/verify → needs_input; prepare prompt via opencode dùng fake planner/runner (không gọi mạng); copy snapshot đúng nội dung + contract_hash; lint `max_tasks_per_phase`/budget fail → needs_input;
   - list/show md/json; enabled:false → skipped; CLI help/exit codes; corrupt state fail closed.
3. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- Có thể add/import/prepare/list/show queue hoàn toàn bằng CLI; tests pass; báo cáo file, API/CLI, test count, verify.
