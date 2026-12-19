# Prompt 04 — M2a: Queue store / state / manifest / spec_hash / path validation

**Repo:** `C:\Users\tuank\waker-ai`  
**Source:** `docs/WAKER_ALL_NIGHTER_PLAN.md` v2 — mục 4, 5, 7.1–7.4, 7.10 (state)  
**Depends:** Prompt 01 (M1a), Prompt 02 (M1b)  
**Verify:** `pytest -q`

## Việc cần làm

Tạo nền storage/state cho queue trong `src/waker/queue.py` (chưa cần CLI/daemon chạy job):

1. Dataclass/schema & validation:
   - `QueueSettings`, `QueueJobSpec`, `QueueState`, `QueueJobState` (các field theo plan mục 4.2/4.3/7.2; thêm `manifest_path`, `spec_hash`, `armed_by`, `approved_at`, job `attempt`, `resume_count`, `tokens`).
   - Parse/validate `.waker/queue.yaml` version 1:
     - settings: default_profile, adapter, model, test, stop_on_failure, max_total_cost_usd, window, max_jobs_per_night, poll_interval_sec, auto_resume_interrupted, max_auto_resumes;
     - job: id regex `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`; bắt buộc đúng một trong `prompt` hoặc `tasks_file`; path `tasks_file` tương đối, resolve + kiểm tra không thoát khỏi repo (kể cả symlink); validate `depends_on` tồn tại + không cycle; `on_failure` stop|continue; `enabled` default true; `profile`, `adapter`, `model`, `test`, `max_cost_usd`, `max_kicks` optional hợp lệ.
   - Không lưu field runtime trong `queue.yaml`; state.json chứa runtime.
2. Storage helpers:
   - paths theo cây plan mục 4.1: `.waker/queue.yaml`, `.waker/queue/state.json`, `manifest.yaml`, `events.jsonl`, `report.md`, `jobs/<id>/{spec.json,tasks.yaml,lint.json}`, `queue.lock`.
   - `write_json_atomic` cho state; append JSONL events (`append_event`); load state validate version/type, corrupt → raise lỗi rõ (không silent reset).
   - `snapshot_manifest(repo)` copy normalized `queue.yaml` → `.waker/queue/manifest.yaml`, trả `spec_hash = sha256(manifest bytes + order)` (order ổn định theo danh sách jobs); helper `verify_spec_hash(manifest, state)`; `contract_hash` helper sha256 file.
   - `queue.lock` helpers (pid/queue_id/token/started_at, atomic O_CREAT|O_EXCL, stale check bằng `winproc.pid_alive`, release kiểm token) — dù daemon dùng ở prompt sau.
   - Kiểm tra job id/path an toàn; không ghi file ngoài `.waker/queue/`.
3. Tests mới `tests/test_queue_store.py` (hoặc tương tự):
   - parse/save roundtrip queue.yaml settings/jobs; invalid schema/version/type; prompt+tasks_file cùng lúc/thiếu; job id sai; tasks_file absolute/../symlink ra ngoài bị từ chối; depends_on thiếu/cycle; enabled mặc định true; on_failure validate.
   - atomic state write/read; corrupt state fail closed; events append; snapshot manifest + spec_hash đổi khi sửa queue.yaml; contract_hash; queue lock acquire/busy/stale/release.
   - Không cần CLI/daemon trong prompt này.
4. Chạy `pytest -q` toàn bộ; sửa đến khi xanh.

## Acceptance / báo cáo

- Store/state/manifest/hash/validation + tests pass; toàn bộ `pytest -q` xanh; báo cáo API public chính cho các prompt sau (tên hàm/class), test count, verify.
