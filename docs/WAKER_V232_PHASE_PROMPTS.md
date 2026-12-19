# WAKER v2.3.2 — PHASE PROMPTS

Các prompt dưới đây được viết để copy trực tiếp vào coding agent.  
Thứ tự queue: **P0.1 → P0.2 → P0.3 → P0.4 → P0.5**.  
Không queue P1 cho đến khi v2.3.2 được duyệt release.

---

## Shared context cho mọi phase

- Repo: `C:\Users\tuank\waker-ai`
- Base: `main` tại tag `v2.3.1`
- Branch làm việc: `fix/v2.3.2-integrity`
- Plan chi tiết: `docs/WAKER_V232_INTEGRITY_PLAN.md`
- Không sửa file untracked của agent khác.
- Không merge/tag/push/publish.
- Không dùng baseline để che lỗi.
- Chỉ chạy targeted test của phase; full suite chỉ ở P0.5.
- Nếu bị block: dừng và báo test/file/error cụ thể, không đoán.

---

# P0.1 — Test config integrity

~~~text
Bạn là coding agent làm việc trong repo C:\Users\tuank\waker-ai.

Bối cảnh:
- Đọc trước: docs/WAKER_V232_INTEGRITY_PLAN.md, đặc biệt phần P0.1.
- Base: main tại tag v2.3.1.
- Làm trên branch fix/v2.3.2-integrity. Nếu branch chưa có, tạo từ main.
- Chỉ làm P0.1. Không làm P0.2, P0.3, P0.4.
- Không sửa file untracked của agent khác.

Mục tiêu:
Vá lỗ hổng test tamper: hiện test_globs chỉ hash test source, không hash test config, nên agent có thể sửa pyproject.toml/pytest.ini/conftest.py/sitecustomize.py để tạo false-green.

Thiết kế bắt buộc:
1. Tách:
   - test_globs: test source patterns.
   - test_config_globs: pytest/project/test-runtime config patterns.
2. Default test_config_globs:
   - pyproject.toml
   - pytest.ini
   - tox.ini
   - setup.cfg
   - **/conftest.py
   - **/sitecustomize.py
3. Thêm EngineConfig.test_config_globs.
4. Thêm RunState:
   - test_config_globs: list[str]
   - baseline_test_config_hash: str
   - Migration chốt: old run.json thiếu field -> test_config_globs=[] và baseline_test_config_hash=""; legacy run không bị false TAMPER.
   - Run mới luôn ghi cả hai field.
5. Engine.prepare():
   - hash test source -> baseline_test_hash
   - hash test config -> baseline_test_config_hash
   - lưu cả hai
6. EngineObserveMixin._observe():
   - test_tamper = hash_globs(test_globs) != baseline_test_hash
   - config_tamper = hash_globs(test_config_globs) != baseline_test_config_hash
   - tamper = test_tamper or config_tamper
7. Khi TAMPER:
   - restore test files từ baseline
   - restore test config files từ baseline
   - không dùng git reset --hard
8. CLI thêm:
   - --test-globs (repeatable)
   - --test-config-globs (repeatable)
9. Không thay đổi semantics của test_globs cũ nếu không cần.
10. ghi event tamper_revert có files từ cả hai nhóm.

Test bắt buộc:
- sửa tests/test_x.py -> TAMPER + restore
- thêm addopts = -k nothing vào pyproject.toml -> TAMPER
- thêm root conftest.py với collect_ignore -> TAMPER
- thêm sitecustomize.py -> TAMPER
- old run.json không có field mới vẫn load được
- CLI --test-globs/--test-config-globs parse và lưu đúng
- run sạch không false positive

Acceptance:
.venv\Scripts\python.exe -m pytest tests\test_engine.py tests\test_evidence.py tests\test_cli.py -q

Yêu cầu báo cáo:
- files changed
- test output
- hành vi trước/sau
- rủi ro còn lại
- commit message đề xuất: fix(test-integrity): protect test config files

Không merge, không tag, không push, không publish.
~~~

---

# P0.2 — Daemon auth & loopback safety

~~~text
Bạn là coding agent làm việc trong repo C:\Users\tuank\waker-ai.

Bối cảnh:
- Đọc trước: docs/WAKER_V232_INTEGRITY_PLAN.md, phần P0.2.
- Làm trên branch fix/v2.3.2-integrity, sau khi P0.1 đã được duyệt/merge.
- Chỉ làm P0.2. Không sửa logic engine/phase/contract.
- Không sửa file untracked của agent khác.

Mục tiêu:
Bảo vệ waker serve. Hiện /start và /stop không auth; /start có thể chạy agent command tùy ý. Bind ngoài loopback là RCE nếu lộ.

Thiết kế bắt buộc:
1. Default host vẫn 127.0.0.1.
2. Nếu host không phải loopback mà không có token -> fail startup, không chỉ warning.
3. Thêm:
   - CLI --token <token>
   - env WAKER_DAEMON_TOKEN
4. Header auth:
   - Authorization: Bearer <token>
   - so sánh bằng hmac.compare_digest
5. Khi server có token:
   - /start, /stop bắt buộc token
   - /status, /runs bắt buộc token
   - /health có thể public nếu loopback; nếu bind ngoài loopback phải token.
6. Khi loopback và không token: giữ hành vi cũ để không phá dev.
7. Không log token.
8. Cập nhật help text và error message rõ ràng.

Test bắt buộc:
- serve --host 0.0.0.0 không token -> fail cấu hình
- serve --host 0.0.0.0 --token -> start được
- POST /start không token -> 401/403
- POST /stop không token -> 401/403
- loopback không token vẫn hoạt động
- token không xuất hiện trong output/log

Acceptance:
.venv\Scripts\python.exe -m pytest tests\test_daemon.py -q

Yêu cầu báo cáo:
- files changed
- test output
- cách chạy local an toàn
- commit message đề xuất: fix(daemon): require auth for non-loopback control plane

Không merge, không tag, không push, không publish.
~~~

---

# P0.3 — Checkpoint safety

~~~text
Bạn là coding agent làm việc trong repo C:\Users\tuank\waker-ai.

Bối cảnh:
- Đọc trước: docs/WAKER_V232_INTEGRITY_PLAN.md, phần P0.3.
- Làm trên branch fix/v2.3.2-integrity, sau P0.1/P0.2.
- Chỉ làm P0.3.

Mục tiêu:
Checkpoint hiện tự git add -A + commit, check=False, có thể fail im lặng vì pre-commit hook hoặc lỗi git. Cần kiểm soát rõ và fail closed khi được yêu cầu.

Thiết kế bắt buộc:
1. Thêm CLI:
   --checkpoint auto|off|required
   Default: auto.
2. auto:
   - prepare nếu dirty -> baseline checkpoint
   - mỗi kick có thay đổi -> checkpoint
   - commit fail -> event checkpoint_error + warning rõ, nhưng không silent
3. off:
   - không tự commit
   - vẫn giữ TAMPER restore bằng baseline commit
4. required:
   - checkpoint fail -> dừng run, không tiếp tục với state không xác định
5. Thêm CheckpointResult:
   commit: str | None
   changed: bool
   error: str = ""
6. Giữ wrapper checkpoint() cũ trả commit để không phá caller; engine dùng checkpoint_result().
7. Ghi event:
   - checkpoint
   - checkpoint_error
   - checkpoint_skipped
8. Không thay đổi hành vi mặc định ngoài việc báo lỗi rõ hơn.

Test bắt buộc:
- checkpoint off không commit
- checkpoint required fail closed
- checkpoint error visible
- prepare dirty tree auto checkpoint
- TAMPER restore vẫn hoạt động khi checkpoint off

Acceptance:
.venv\Scripts\python.exe -m pytest tests\test_state.py tests\test_engine.py -q

Yêu cầu báo cáo:
- files changed
- test output
- giải thích mode auto/off/required
- commit message đề xuất: fix(engine): make checkpoints explicit and fail closed

Không merge, không tag, không push, không publish.
~~~

---

# P0.4 — Contract tamper diagnosis

~~~text
Bạn là coding agent làm việc trong repo C:\Users\tuank\waker-ai.

Bối cảnh:
- Đọc trước: docs/WAKER_V232_INTEGRITY_PLAN.md, phần P0.4.
- Làm trên branch fix/v2.3.2-integrity, sau P0.1–P0.3.
- Chỉ làm P0.4.

Mục tiêu:
Contract hash mismatch hiện chỉ làm integrity_ok=False; diagnosis có thể là PARTIAL/THRASH/TIMEOUT, không nói rõ contract bị sửa. Thêm diagnosis riêng.

Thiết kế bắt buộc:
1. Thêm Diagnosis.CONTRACT_TAMPER.
2. Terminal, exit code 8.
3. Observation thêm contract_tamper: bool.
4. EngineObserve:
   - chỉ kiểm tra khi cfg.contract_path tồn tại
   - file_sha256(contract_path) != state.contract_hash
   - integrity_ok = not contract_tamper
5. Detector ưu tiên:
   VAULT_TAMPER -> CONTRACT_TAMPER -> TAMPER -> ...
6. Finish/report/note:
   - thông báo contract hash changed
   - status/report hiển thị CONTRACT_TAMPER
7. Run --prompt không có contract file: contract_tamper=False, giữ hành vi cũ.

Test bắt buộc:
- sửa tasks.yaml -> CONTRACT_TAMPER
- exit code 8
- prompt-only run không báo contract tamper
- contract tamper không bị THRASH che
- status/report hiển thị đúng

Acceptance:
.venv\Scripts\python.exe -m pytest tests\test_engine.py tests\test_detector.py tests\test_ui.py -q

Yêu cầu báo cáo:
- files changed
- test output
- exit code mới
- commit message đề xuất: fix(engine): add contract tamper diagnosis

Không merge, không tag, không push, không publish.
~~~

---

# P0.5 — Release gate v2.3.2

~~~text
Bạn là release engineer cho repo C:\Users\tuank\waker-ai.

Bối cảnh:
- Chỉ bắt đầu sau khi P0.1–P0.4 đã được duyệt và merge vào branch fix/v2.3.2-integrity.
- Đọc trước: docs/WAKER_V232_INTEGRITY_PLAN.md.
- Không sửa code feature mới. Chỉ chuẩn bị release.

Việc làm:
1. Kiểm tra branch/status; không đụng untracked files của agent khác.
2. Bump version 2.3.2 trong pyproject.toml và src/waker/__init__.py.
3. Cập nhật CHANGELOG.md.
4. Cập nhật README nếu cần, nhưng không thổi phồng.
5. Chạy đúng MỘT lần full suite:
   .venv\Scripts\python.exe -m pytest tests\ -v --durations=10
6. Chạy audit:
   .venv\Scripts\python.exe -m waker audit --repo . --all --format json
   Yêu cầu: errors = 0.
7. Build:
   .venv\Scripts\python.exe -m build
8. Twine:
   .venv\Scripts\python.exe -m twine check dist\waker_ai-2.3.2*
9. Smoke test trong venv sạch:
   - waker --version
   - waker doctor
   - waker status --repo .
10. Lưu log vào C:\Users\tuank\AppData\Local\Temp.
11. Báo cáo đầy đủ; DỪNG trước merge/tag/push/PyPI.

Acceptance:
- full suite pass
- audit 0 errors
- build + twine pass
- smoke pass hoặc status exit 1 được giải thích rõ do chưa có run
- không có thay đổi ngoài scope

Không merge main, không tag, không push, không publish PyPI.
~~~

---

# P1 — Optional sau v2.3.2

Chỉ queue sau khi v2.3.2 đã release. Mỗi prompt dưới đây nên chạy trên branch riêng `feat/v2.4.0-*`.

## P1.1 — `depends_on`

~~~text
Trong repo C:\Users\tuank\waker-ai, hãy xử lý dứt điểm depends_on.

Đọc docs/WAKER_V232_INTEGRITY_PLAN.md phần P1.1.

Chọn một trong hai:
A. Implement dependency ordering đúng: task chỉ ready khi dependency done, prompt chỉ giao task ready.
B. Bỏ depends_on khỏi schema/lint và ghi rõ metadata không được hỗ trợ.

Không để trạng thái nửa vời. Nếu chọn implement, thêm test cho chuỗi T1 -> T2, dependency fail, cycle. Nếu chọn remove, thêm lint error rõ.

Target branch: feat/v2.4.0-dependencies.
Không merge/tag/push/publish.
~~~

## P1.2 — `test_writer`

~~~text
Trong repo C:\Users\tuank\waker-ai, xử lý test_writer.

Đọc plan P1.2.

Ưu tiên fail-closed: nếu test_writer chưa được hỗ trợ đầy đủ, lint phải báo error rõ thay vì cho người dùng tưởng dùng được. Nếu implement, phải có cơ chế red->green đúng và test chứng minh.

Target branch: feat/v2.4.0-test-writer.
Không merge/tag/push/publish.
~~~

## P1.3 — Verify cache dependency-aware

~~~text
Trong repo C:\Users\tuank\waker-ai, xử lý verify cache stale.

Đọc plan P1.3.

Thêm verify_inputs/dependency digest hoặc bắt buộc full suite cuối run. Phải có test: T1 verify phụ thuộc file ngoài scope; T2 sửa file đó; T1 không được dùng cache cũ.

Target branch: feat/v2.4.0-verify-cache.
Không merge/tag/push/publish.
~~~

## P1.4 — Anti-slop strict mode

~~~text
Trong repo C:\Users\tuank\waker-ai, thêm kiểm soát anti-slop fail-open.

Đọc plan P1.4.

Thêm:
- --slop-strict: scanner error => fail
- --no-slop: tắt rõ ràng
- event/status hiển thị slop_scan_error nổi bật

Không đổi default nếu không cần. Thêm test cho scanner crash.

Target branch: feat/v2.4.0-slop-strict.
Không merge/tag/push/publish.
~~~

## P1.5 — CI audit

~~~text
Trong repo C:\Users\tuank\waker-ai, thêm audit vào CI.

Đọc plan P1.5.

Thêm job chạy:
.venv\Scripts\python.exe -m waker audit --repo . --all --format json

Core audit phải blocking; all-gates có thể optional/non-blocking. Không làm CI quá chậm; cache pip.

Target branch: ci/v2.4.0-audit.
Không push nếu chưa duyệt.
~~~

## P1.6 — Docs cũ

~~~text
Trong repo C:\Users\tuank\waker-ai, sửa tài liệu release cũ.

Đọc plan P1.6.

docs/WAKER_V231_FINAL_REPORT_2026-11-27.md đang nói chưa publish, trong khi PyPI đã có 2.3.1. Cập nhật trạng thái historical hoặc ghi rõ release đã hoàn tất. Không sửa số liệu lịch sử sai; thêm ghi chú.

Target branch: docs/v2.4.0-release-notes.
Không push nếu chưa duyệt.
~~~
