# WAKER COCKPIT — UI REFORM & DESKTOP APP EXECUTION PLAN

> **Status:** DRAFT — chờ duyệt  
> **Date:** 2026-11-26  
> **Target repo:** `C:\Users\tuank\waker-ai`  
> **Reference:** `docs/WAKER_WEB_APP_ECOSYSTEM_PLAN.md`  
> **Goal:** Tách rõ **2 sản phẩm**:  
> 1. **Web Portal** — trang giới thiệu/tải app, không chứa engine;  
> 2. **Desktop Cockpit** — app cài trên máy, nơi gắn API key/plugin, điều khiển Waker Engine.  
> MVP ưu tiên Desktop Cockpit, nhưng Web Portal có track riêng và có thể làm song song.

---

## 0. Quyết định kiến trúc

### 0.1. Desktop shell

**Chọn PyWebView cho MVP.**

| Phương án | Kết luận |
|---|---|
| PyWebView + PyInstaller | ✅ MVP: Python-native, tái dùng HTML, không cần Rust/Node |
| Tauri + WebView2 | ⏳ v3.2: nhẹ hơn (~10–20 MB), cần Rust + CI riêng |
| Electron | ❌ Không dùng: 100–150 MB, RAM cao, không cần Node ecosystem |

Lưu ý: PyWebView + PyInstaller thực tế thường **30–60 MB**, không phải 15–20 MB. Muốn 15–20 MB phải dùng Tauri/Nuitka ở giai đoạn sau.

### 0.2. Thứ tự

```text
Gateway/API contract trước
→ UI shell
→ Graph/Audit/Settings
→ PyWebView wrapper
→ Installer/CI
→ Tauri/local model/marketplace sau
```

Không đóng gói `.exe` hoàn chỉnh trước khi API contract ổn định, vì UI sẽ phải làm lại integration.

### 0.3. Nguyên tắc

- Không sửa `adaptive-swarm-pipeline` đang dirty.
- Không đưa marketplace/cloud/local 4B vào MVP.
- OpenCode vẫn là fallback cho đến khi native gateway pass parity.
- Key người dùng không bao giờ ghi vào log, ledger, HTML hoặc git.
- UI là lớp hiển thị; engine CLI vẫn phải chạy độc lập nếu UI tắt.

### 0.4. Hai sản phẩm, không trộn lẫn

| | **Web Portal** | **Desktop Cockpit** |
|---|---|---|
| Bản chất | Website tĩnh/landing page | App cài trên máy (PyWebView) |
| Mục đích | Giới thiệu, tải app, docs, roadmap | Điều khiển engine, cấu hình API key, plugin |
| Chứa engine? | ❌ Không | ✅ Có (local) |
| Chứa API key? | ❌ Không | ✅ Có (env/keyring, redacted) |
| Chạy offline? | Không cần | ✅ Có |
| Deploy | Cloud/static host | Windows `.exe` (MVP), macOS/Linux sau |
| Người dùng | Khách, người tải app | Người đã cài app |

**Cockpit không phải web app cloud.** Nó là desktop app dùng webview để render HTML local.  
**Web Portal không phải Cockpit.** Nó chỉ là mặt tiền + nút Download + docs.

---

## 1. Repo/asset audit

### 1.1. Repo đã tải

| Path | Có | Git | Branch | Trạng thái | Dùng cho |
|---|---|---|---|---|---|
| `C:\Users\tuank` | ✅ | ✅ | `refactor/as004-cleanup` | ⚠️ 41 file dirty (agent khác) | Không đụng |
| `C:\Users\tuank\waker-ai` | ✅ | ✅ | `main` | 3 untracked | Repo chính |
| `C:\Users\tuank\swarm-phase1` | ✅ | ✅ | `phase1` | clean | Reference UI cũ |
| `C:\Users\tuank\waker-smoke` | ✅ | ✅ | `main` | clean | Demo/test, không dùng |
| `C:\Users\tuank\Roo-Code` | ✅ | ✅ | `main` | clean | Reference webview UI |
| `C:\Users\tuank\OpenHands` | ✅ | ✅ | `main` | clean | Reference agent UI |
| `C:\Users\tuank\research\repos\aider` | ✅ | ✅ | `main` | clean | Reference CLI, không UI |
| `C:\Users\tuank\research\repos\mem0` | ✅ | ✅ | `main` | clean | Reference memory, không UI |
| `C:\Users\tuank\research\repos\SWE-agent` | ✅ | ✅ | `main` | clean | Reference agent, không UI |
| `C:\Users\tuank\test-n8n` | ✅ | ❌ | — | — | Không liên quan |
| `C:\Users\tuank\cyber-verses-2026` | ✅ | ❌ | — | — | Không liên quan |

### 1.2. WebUI assets

| Asset | Kích thước | Đánh giá |
|---|---:|---|
| `.agents/dashboard_ui.html` (adaptive-swarm) | ~217 KB | ✅ Nền chính: settings, SSE, controls, audit, graph, run detail |
| `swarm-phase1/.agents/dashboard_ui.html` | ~191 KB | ⏳ Bản cũ; chỉ reference/archive |
| `waker-ai/src/waker/dashboard.py` | ~9 KB | ✅ Nguồn state/API; UI quá đơn giản |
| `waker-ai/docs/WAKER_WEB_APP_ECOSYSTEM_PLAN.md` | ~11 KB | ✅ Tài liệu chiến lược; đang untracked |

**Kết luận:** dùng `adaptive-swarm/.agents/dashboard_ui.html` làm nền Cockpit, nhưng phải viết **API adapter** vì nó gọi `/api/unified/...` của adaptive-swarm. Không copy nguyên xi rồi trông chờ nó chạy với Waker.

---

## 2. Kiến trúc đích

```text
PyWebView / Browser
        │ HTTP + SSE (loopback)
        ▼
Waker Cockpit API (Python, stdlib)
        │
        ├── Waker Engine / RunState / Ledger
        ├── Native Gateway (provider HTTP)
        └── Settings + provider health
```

### 2.1. API contract tối thiểu

| Method | Route | Mục đích |
|---|---|---|
| GET | `/api/health` | app/engine/gateway health |
| GET | `/api/runs` | recent runs |
| GET | `/api/runs/<id>` | run detail |
| GET | `/api/runs/<id>/events` | SSE stream |
| POST | `/api/runs/start` | start sprint |
| POST | `/api/runs/<id>/control` | pause/resume/stop/kick |
| GET | `/api/settings` | redacted settings/providers |
| PUT | `/api/settings` | save keys/provider config |
| GET | `/api/providers/health` | key/model health |
| GET | `/api/audit` | gate findings/ledger summary |
| GET | `/api/report/<id>` | markdown/json report |

### 2.2. File layout đề xuất

```text
waker-ai/
  src/waker/
    gateway.py                 # native provider client
    cockpit/
      __init__.py
      server.py                # loopback HTTP + SSE
      api.py                   # route handlers
      desktop.py               # PyWebView lifecycle
      settings.py              # key/config store
    web/
      index.html
      app.js
      styles.css
      assets/
  packaging/
    pyinstaller/
      waker-cockpit.spec
    icons/
  tests/
    test_cockpit_api.py
    test_cockpit_ui.py
```

---

## 3. Roadmap theo phase

### Phase 0 — Baseline & contract (0.5–1 ngày)

**Mục tiêu:** chốt repo, asset, API contract; không code UI.

- Tạo branch `feat/cockpit-mvp` trong `waker-ai`.
- Commit `docs/WAKER_WEB_APP_ECOSYSTEM_PLAN.md` + plan này.
- Chốt API contract ở mục 2.1.
- Chốt PyWebView MVP.
- Inventory UI adaptive-swarm; đánh dấu component tái dùng.
- Baseline tests `pytest` waker-ai.

**Acceptance:**
- Branch sạch; plan/contract được duyệt.
- Không đụng root repo đang dirty.

---

### Phase 1 — Native Gateway + Cockpit API (3–5 ngày)

**Mục tiêu:** Waker chạy được không cần OpenCode; UI có API ổn định.

- `gateway.py`:
  - OpenAI-compatible HTTP client (stdlib `urllib` hoặc `httpx`).
  - providers: DeepSeek, Groq, Claude, Gemini, local OpenAI-compatible.
  - streaming, timeout, retry, rate-limit, fallback.
  - token/cost mapping.
- `waker_keys.yaml`/env; key redaction; no keys in logs.
- `adapters/native_gateway.py` implementing `Adapter.run_turn`.
- Planner dùng gateway (opt-in), OpenCode fallback.
- Cockpit API skeleton: `/api/health`, `/api/runs`, `/api/runs/<id>`, SSE.
- Tests with fake HTTP server: 200/401/429/500, streaming, timeout.

**Acceptance:**
- `waker run --adapter native` với mock gateway pass.
- Không cần `opencode.exe` cho planner/execution native path.
- OpenCode vẫn là fallback.
- API tests pass; key không lộ.

---

### Phase 2 — UI shell P0 (3–5 ngày)

**Mục tiêu:** Cockpit mở được, hiển thị run thật, điều khiển được.

- Vendor UI adaptive-swarm vào `src/waker/web/` (fork, không sửa repo gốc).
- Tách `index.html` / `app.js` / `styles.css` (không cần Node build).
- Màn hình P0:
  - active run header: status, kicks, cost, test gate;
  - task list + evidence;
  - live event/terminal stream qua SSE;
  - Start / Pause / Resume / Stop / Force Kick;
  - connection/error states.
- API adapter map `/api/unified/...` → `/api/...` của Waker.
- Responsive desktop 1280×800; dark theme giữ nguyên.
- UI smoke tests bằng Playwright Python (dev-only).

**Acceptance:**
- `waker cockpit --browser` mở UI.
- Start/stop một fake run hoạt động.
- SSE cập nhật không reload.
- Không có console error.

---

### Phase 3 — Graph, Audit, Settings (3–4 ngày)

**Mục tiêu:** các panel “Cockpit” thực sự.

- DAG/task graph từ TaskGraph của Waker/engine; node states live.
- Audit/security radar từ ledger/gate findings.
- Settings modal:
  - provider + API key + model mapping;
  - test connection;
  - provider health;
  - redacted display.
- Plugin/Skill Manager (local only, không marketplace):
  - list `skill_templates/` và YAML plugin hiện có;
  - enable/disable;
  - import file YAML;
  - hiển thị quyền/scope của plugin trước khi bật.
- Report/diff viewer (nếu backend có).
- Run history (recent, không cần multi-run phức tạp).

**Acceptance:**
- Graph cập nhật theo SSE.
- Audit panel đọc đúng findings.
- Lưu key an toàn; reload vẫn hoạt động; không lộ key.
- UI tests + screenshot smoke.

---

### Phase 4 — Desktop wrapper (3–5 ngày)

**Mục tiêu:** `.exe` chạy 1-click.

- `cockpit/desktop.py`:
  - start loopback server random port;
  - PyWebView window;
  - single-instance lock;
  - graceful shutdown;
  - `--headless` browser mode.
- `waker cockpit` CLI command.
- PyInstaller spec:
  - Windows first;
  - icon/version metadata;
  - WebView2 check/fallback message.
- Manual smoke:
  - launch → start run → stop → close;
  - no orphan server/process.

**Acceptance:**
- Double-click app mở Cockpit.
- Start/stop run hoạt động.
- Close app dọn server/process.
- Không cần OpenCode CLI.
- Build reproducible trên Windows.

---

### Phase 5 — Packaging, CI, docs (2–3 ngày)

**Mục tiêu:** bản phát hành MVP.

- Installer (Inno Setup/NSIS) hoặc portable zip.
- CI build Windows; artifact upload.
- Code signing (nếu có cert) — optional.
- README/Quickstart; troubleshooting WebView2.
- Release notes + demo GIF.
- Anti-slop/quality gate cho code mới.

**Acceptance:**
- Cài trên máy sạch, mở app, chạy fake/real run.
- Uninstall sạch.
- CI artifact tải được.

---

### Phase 6 — Hardening & v3.2 backlog (2 ngày)

- Cross-platform macOS/Linux (PyWebView quirks).
- Auto-update.
- Tauri migration evaluation.
- Local `kv-core-4b` provider.
- Marketplace/cloud portal — **không làm trong MVP**.

---

---

## 3B. Track Web Portal (song song, không chặn Cockpit)

> Web Portal chỉ là mặt tiền: giới thiệu + download + docs.  
> Không đặt engine, API key, plugin runtime hay license server ở đây trong MVP.

### Phase W1 — Landing page (1–2 ngày)

- Static site (Astro/Next.js hoặc HTML thuần).
- Hero: Waker là gì, ảnh/GIF demo, 3 điểm mạnh:
  - local-first;
  - multi-agent watchdog;
  - anti-slop gate.
- Sections: Features, How it works, Roadmap, FAQ.
- Nút **Download for Windows** (trỏ tới GitHub Release).
- Không cần backend.

**Acceptance:**
- Mở được trên mobile/desktop.
- Nút download trỏ đúng release.
- Không có key/engine.

### Phase W2 — Download & docs (1 ngày)

- Trang `/download`: Windows installer, SHA256, requirements (WebView2).
- Trang `/docs`: quickstart, cài đặt, cấu hình API key trong Cockpit.
- Link GitHub, changelog, roadmap.
- Có thể dùng GitHub Releases làm nơi chứa file.

**Acceptance:**
- Người mới tải và cài được.
- Docs chỉ dẫn mở Cockpit + nhập key.
- Không hướng dẫn cài OpenCode như bắt buộc.

### Phase W3 — Account/license (sau MVP)

- Chỉ làm khi có nhu cầu thương mại: license key, tải plugin, cập nhật.
- Không đưa vào MVP.

---

## 4. Ưu tiên cắt MVP

Nếu cần demo sớm 7–10 ngày:

```text
Must: Phase 0 + Phase 1 + Phase 2 + Phase 4 (P0 UI, PyWebView)
Should: Phase W1 landing + Phase 3 Settings + Audit
Later: Graph, history, installer đẹp, Tauri, local 4B
```

Web Portal W1 có thể làm song song ngay từ Phase 0 vì chỉ cần nội dung và link download; không chờ engine xong.

---

## 5. Test & quality gates

- `pytest` backend/API; fake HTTP gateway.
- Playwright smoke: launch, SSE, start/stop, settings.
- Packaging smoke: launch/close, no orphan.
- Key security test: no key in logs/HTML/ledger.
- Anti-slop gate cho Python mới.
- Full Waker test suite không regression.

---

## 6. Rủi ro chính

| Rủi ro | Giảm thiểu |
|---|---|
| UI adaptive-swarm gắn API cũ | Viết adapter `/api/...` trước khi port UI |
| 217 KB HTML monolith | Tách CSS/JS; giữ single-file build nếu cần |
| PyWebView size/WebView2 | Kiểm tra runtime; document; Tauri sau |
| OpenCode planner coupling | Native gateway phase 1; OpenCode fallback |
| Key lộ | env/keyring; redaction; test |
| Root repo dirty | Chỉ làm trong waker-ai |
| Scope creep marketplace/cloud | Không làm trong MVP |

---

## 7. Done definition cho MVP

```text
[ ] waker cockpit mở app desktop
[ ] Hiển thị run/task/SSE/cost/verify
[ ] Start/Pause/Resume/Stop/Kick
[ ] Settings provider + key (redacted)
[ ] Audit panel
[ ] Chạy native gateway không cần OpenCode
[ ] Test backend + UI + packaging pass
[ ] Build Windows artifact
[ ] Docs + release note
```
