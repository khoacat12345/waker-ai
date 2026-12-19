# WAKER v2.3.2 — INTEGRITY & SAFETY PLAN

**Status:** Draft for approval  
**Base:** `main` at tag `v2.3.1`  
**Target branch:** `fix/v2.3.2-integrity`  
**Release target:** `v2.3.2` (security/integrity patch)  
**Rule:** no merge/tag/push/publish until the final gate is approved.

---

## 0. Vì sao có plan này

Bản review v2.3.1 xác nhận Waker có mô hình “closed-loop evidence supervision” đúng, nhưng chỉ ra các lỗ hổng thực tế:

1. **Test config không nằm trong test hash** → có thể false-green.
2. **Daemon HTTP không có auth** → `/start` có thể chạy command tùy ý.
3. **Checkpoint tự commit working tree** và có thể fail im lặng.
4. **Contract bị sửa không có diagnosis riêng**.
5. Các vấn đề P1: `depends_on`, `test_writer`, verify cache, anti-slop fail-open, CI audit, tài liệu cũ.

Mục tiêu của v2.3.2 là đóng 4 lỗ hổng P0, không mở rộng feature lớn.

---

## 1. Phạm vi

### Trong phạm vi

- Test integrity guard mở rộng.
- Daemon auth + loopback safety.
- Checkpoint reporting/control.
- Contract tamper diagnosis.
- Test hồi quy cho từng thay đổi.
- Release gate v2.3.2.

### Ngoài phạm vi

- Không viết lại engine.
- Không thêm orchestrator đa agent.
- Không thay đổi semantics của task/phase ngoài các lỗi trên.
- Không sửa các file untracked của agent khác.
- Không reset/rebase `main` đã release.
- Không publish PyPI trong các phase code.

---

## 2. Phase map

| Phase | Nội dung | Phụ thuộc | Kết quả |
|---|---|---|---|
| P0.1 | Test config integrity | none | không thể false-green bằng config |
| P0.2 | Daemon auth | none | control plane không mở public |
| P0.3 | Checkpoint safety | none | fail closed, có báo lỗi |
| P0.4 | Contract tamper diagnosis | P0.1 | diagnosis rõ ràng |
| P0.5 | Release gate v2.3.2 | P0.1–P0.4 | full suite + audit + build + smoke |
| P1.x | Các cải tiến v2.4.0 | v2.3.2 | optional sau release |

Không chạy nhiều phase code song song trên cùng working tree.

---

# P0.1 — Test config integrity

## Vấn đề

`test_globs` hiện chỉ hash test source:

```text
tests/**
test/**
**/test_*.py
**/*_test.py
```

Không hash:

- `pyproject.toml`
- `pytest.ini`
- `tox.ini`
- `setup.cfg`
- `conftest.py`
- `sitecustomize.py`

Agent có thể thêm `addopts = -k ...`, `collect_ignore`, hoặc `sitecustomize.py` để làm test xanh giả.

## Thiết kế

Tách hai nhóm:

```text
test_globs
    = test source patterns

test_config_globs
    = pytest/project/test-runtime config patterns
```

### Default mới

`EngineConfig.test_globs` giữ semantics cũ.  
Thêm `EngineConfig.test_config_globs` với default:

```text
pyproject.toml
pytest.ini
tox.ini
setup.cfg
**/conftest.py
**/sitecustomize.py
```

Có thể thêm `requirements*.txt` sau khi review impact; không mặc định trong patch này vì dependency change là việc hợp lệ nếu có scope.

### State

Thêm vào `RunState`:

```text
test_config_globs: list[str]
baseline_test_config_hash: str
```

Migration (chốt):

- State cũ không có `test_config_globs` → `test_config_globs=[]`.
- State cũ không có `baseline_test_config_hash` → `baseline_test_config_hash=""`.
- Legacy run không có config guard sẽ không false tamper; config guard chỉ bật cho run mới hoặc run đã có đủ field.
- Run mới luôn ghi cả hai field.
- Ghi rõ migration trong code comment và test `test_legacy_run_without_config_fields_still_loads`.

### Prepare

`Engine.prepare()`:

1. Hash test source → `baseline_test_hash`.
2. Hash test config → `baseline_test_config_hash`.
3. Lưu cả hai vào state.
4. Ghi event `prepare` có cả hai hash (không cần lộ nội dung file).

### Observe

`EngineObserveMixin._observe()`:

```text
test_tamper
  = hash_globs(test_globs) != baseline_test_hash

config_tamper
  = hash_globs(test_config_globs) != baseline_test_config_hash

tamper = test_tamper or config_tamper
```

`Observation.tamper` vẫn là boolean tổng.  
Thêm metadata nếu cần:

```text
tamper_kind: "test" | "config" | "both" | ""
tamper_files: list[str]
```

Nếu không thêm field, tối thiểu event `tamper_revert` phải ghi rõ files đã restore từ cả hai nhóm.

### Restore

Khi `TAMPER`:

```python
restored = []
restored += evidence.restore_globs(repo, state.test_globs, baseline)
restored += evidence.restore_globs(repo, state.test_config_globs, baseline)
```

Không dùng `git reset --hard`.

### CLI

Thêm:

```text
--test-globs <glob>       (repeatable)
--test-config-globs <glob> (repeatable)
```

Nếu không truyền, dùng default.  
Không đổi default cũ của `test_globs` trừ khi có lý do.

### Test bắt buộc

1. `test_test_source_tamper_detected`
   - sửa `tests/test_x.py`, run kết thúc `TAMPER`, file restored.
2. `test_pyproject_test_config_tamper_detected`
   - thêm `addopts = -k nothing` vào `pyproject.toml`, `TAMPER`.
3. `test_root_conftest_tamper_detected`
   - thêm root `conftest.py` với `collect_ignore`, `TAMPER`.
4. `test_sitecustomize_tamper_detected`
   - thêm `sitecustomize.py`, `TAMPER`.
5. `test_legacy_run_without_config_fields_still_loads`
   - state cũ không crash.
6. `test_cli_test_globs_override`
   - `--test-globs` parse đúng, state lưu đúng.
7. `test_no_false_positive_on_clean_config`
   - run sạch không tạo TAMPER.

### Acceptance

```powershell
.venv\Scripts\python.exe -m pytest tests\test_engine.py tests\test_evidence.py tests\test_cli.py -q
```

Tất cả pass; không thay đổi hành vi của run không có test config.

### Files dự kiến

- `src/waker/engine_support.py`
- `src/waker/engine.py`
- `src/waker/engine_observe.py`
- `src/waker/evidence.py`
- `src/waker/models.py`
- `src/waker/state.py`
- `src/waker/cli.py`
- `src/waker/cli_parser.py`
- `tests/test_engine.py`
- `tests/test_evidence.py`
- `tests/test_cli.py`

---

# P0.2 — Daemon auth & loopback safety

## Vấn đề

`waker serve` hiện có `/start` và `/stop`; không auth. `/start` có thể chạy `agent` command tùy ý. Bind `0.0.0.0` là RCE nếu lộ.

## Thiết kế

### Default

- `--host` mặc định `127.0.0.1`.
- Nếu host không phải loopback và không có token → từ chối start server.

### Token

Thêm:

```text
--token <token>
```

hoặc env:

```text
WAKER_DAEMON_TOKEN
```

Header:

```text
Authorization: Bearer <token>
```

Dùng `hmac.compare_digest`.

### Endpoint policy

- `/health`: có thể public nếu loopback; nếu bind ngoài loopback, yêu cầu token cho tất cả.
- `/status`, `/runs`: cần token khi server có token.
- `/start`, `/stop`: luôn cần token nếu token được cấu hình.
- Nếu bind ngoài loopback mà không token: fail startup, không chỉ warning.

### CLI

- `waker serve --repo . --host 127.0.0.1` → OK, no token.
- `waker serve --host 0.0.0.0` → lỗi cấu hình.
- `waker serve --host 0.0.0.0 --token <secret>` → OK.
- Không log token.

### Test

1. `test_serve_rejects_non_loopback_without_token`
2. `test_serve_accepts_non_loopback_with_token`
3. `test_start_requires_token`
4. `test_stop_requires_token`
5. `test_loopback_without_token_still_works`
6. `test_token_not_printed`

### Acceptance

```powershell
.venv\Scripts\python.exe -m pytest tests\test_daemon.py -q
```

### Files

- `src/waker/daemon.py`
- `src/waker/cli.py`
- `src/waker/cli_parser.py`
- `tests/test_daemon.py`

---

# P0.3 — Checkpoint safety

## Vấn đề

`checkpoint()` tự `git add -A` + commit; `check=False`; không kiểm tra commit có xảy ra. Pre-commit hook có thể chặn nhưng run vẫn tiếp tục.

## Thiết kế

Thêm CLI:

```text
--checkpoint auto|off|required
```

Default: `auto` để backward-compatible.

### Semantics

- `auto`:
  - prepare dirty → checkpoint baseline.
  - mỗi kick có thay đổi → checkpoint.
  - nếu commit fail: ghi event `checkpoint_error`, tiếp tục nhưng warning rõ.
- `off`:
  - không tự commit.
  - TAMPER restore vẫn dùng baseline commit.
  - SLOP revert dùng `_turn_source` hiện có.
- `required`:
  - nếu checkpoint fail → raise/dừng run, không tiếp tục với state không xác định.

### Refactor state

Thay vì `checkpoint()` trả `str | None` mơ hồ, thêm:

```python
@dataclass
class CheckpointResult:
    commit: str | None
    changed: bool
    error: str = ""
```

Giữ wrapper `checkpoint()` trả commit để không phá caller cũ; engine dùng `checkpoint_result()`.

### Prepare

- `auto` + dirty → checkpoint; log commit/error.
- `off` + dirty → warning event.
- `required` + dirty + fail → raise trước khi spawn agent.

### Kick

- `auto` → commit; log `checkpoint` event với commit/error.
- `required` → fail run nếu không commit được.
- `off` → event `checkpoint_skipped`.

### Test

1. `test_checkpoint_off_does_not_commit`
2. `test_checkpoint_required_fails_closed`
3. `test_checkpoint_error_is_visible`
4. `test_prepare_dirty_tree_auto_checkpoint`
5. `test_tamper_restore_still_works_with_checkpoint_off`

Có thể mock git commit failure để test; không cần hook thật.

### Acceptance

```powershell
.venv\Scripts\python.exe -m pytest tests\test_state.py tests\test_engine.py -q
```

### Files

- `src/waker/state.py`
- `src/waker/engine.py`
- `src/waker/engine_support.py`
- `src/waker/cli.py`
- `src/waker/cli_parser.py`
- `tests/test_state.py`
- `tests/test_engine.py`

---

# P0.4 — Contract tamper diagnosis

## Vấn đề

Contract hash mismatch chỉ làm `integrity_ok=False`; diagnosis có thể là `PARTIAL`, `THRASH`, `TIMEOUT`, không nói rõ contract bị sửa.

## Thiết kế

Thêm:

```python
Diagnosis.CONTRACT_TAMPER
```

- terminal
- exit code `8`
- ưu tiên cao, sau `VAULT_TAMPER` và trước `TAMPER` (nếu cả hai, contract rõ hơn)
- event `contract_tamper`
- report/prompt note rõ

### Observation

Thêm:

```text
contract_tamper: bool
```

`_observe`:

```python
contract_tamper = (
    cfg.contract_path is not None
    and Path(cfg.contract_path).exists()
    and file_sha256(cfg.contract_path) != state.contract_hash
)
integrity_ok = not contract_tamper
```

`--prompt` không có contract file: `contract_tamper=False`, giữ hành vi cũ.

### Detector

Đặt check:

```text
_vault_tamper
_contract_tamper
_tamper
_timeout
...
```

### Finish/report

- `_SIMPLE_NOTES` thêm note contract.
- `report.md` hiển thị diagnosis.
- status hiển thị diagnosis.

### Test

1. `test_contract_tamper_detected`
2. `test_contract_tamper_exit_code`
3. `test_prompt_only_run_has_no_contract_tamper`
4. `test_contract_tamper_not_masked_by_thrash`
5. `test_status_report_show_contract_tamper`

### Acceptance

```powershell
.venv\Scripts\python.exe -m pytest tests\test_engine.py tests\test_detector.py tests\test_ui.py -q
```

### Files

- `src/waker/models.py`
- `src/waker/detector.py`
- `src/waker/engine_observe.py`
- `src/waker/engine_finish.py`
- `src/waker/injector.py`
- `src/waker/ui.py`
- `tests/test_engine.py`
- `tests/test_detector.py`
- `tests/test_ui.py`

---

# P0.5 — Release gate v2.3.2

Chỉ bắt đầu sau khi P0.1–P0.4 được duyệt.

## Việc làm

1. Merge các phase vào branch `fix/v2.3.2-integrity`.
2. Bump version `2.3.2`.
3. Cập nhật `CHANGELOG.md`, README release status.
4. Chạy **một lần** full suite:

```powershell
.venv\Scripts\python.exe -m pytest tests\ -v --durations=10
```

5. Chạy audit:

```powershell
.venv\Scripts\python.exe -m waker audit --repo . --all --format json
```

6. Build + twine.
7. Smoke venv sạch.
8. Báo cáo, dừng trước merge/tag/push/PyPI.

## Gate

- full suite pass;
- audit 0 errors;
- build/twine pass;
- smoke pass;
- không có thay đổi ngoài scope;
- user duyệt release.

---

# P1 — Sau v2.3.2 (v2.4.0)

Không trộn vào patch này.

## P1.1 — `depends_on`

Chọn implement hoặc remove. Không để metadata nửa vời.

## P1.2 — `test_writer`

Fail lint nếu chưa hỗ trợ, hoặc implement red→green đúng.

## P1.3 — Verify cache dependency-aware

Thêm `verify_inputs`/dependency digest hoặc bắt buộc full suite cuối run.

## P1.4 — Anti-slop strict mode

Thêm `--slop-strict` / `--no-slop`; scanner error không nên fail-open im lặng.

## P1.5 — CI audit

Thêm job `waker audit --all` (core; all-gates optional non-blocking).

## P1.6 — Docs

Cập nhật report cũ đang nói “chưa publish”.

---

# 3. Global acceptance rules

Mỗi phase code phải:

- Không sửa file ngoài scope.
- Không xoá/sửa untracked files của agent khác.
- Không thêm baseline để che lỗi mới.
- Không merge/tag/push/publish.
- Thêm test hồi quy cho đúng bug.
- Chạy targeted test của phase.
- Chỉ full suite ở P0.5.
- Báo rõ file đã đổi, test đã chạy, output, rủi ro còn lại.

Nếu bị block:

- dừng;
- báo test/file/error cụ thể;
- không đoán;
- không “sửa cho xanh” bằng cách nới test.
