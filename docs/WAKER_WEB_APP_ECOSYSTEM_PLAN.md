# 🚀 KẾ HOẠCH KIẾN TRÚC HỆ SINH THÁI WAKER (WEB + DESKTOP COCKPIT + SOVEREIGN ENGINE)

> **Tài liệu chiến lược sản phẩm dành cho:** Tuấn Khoa (Founder & Chief Systems Architect)  
> **Dự án:** Waker-AI & Adaptive Swarm Ecosystem  
> **Mục tiêu:** Xây dựng nền tảng điều phối đa Agent tự chủ hoàn chỉnh, sở hữu mô hình kinh doanh BYOK (Bring Your Own Keys), vận hành ngoại tuyến với bộ não Sovereign Local Model `kv-core-4b`, đóng gói thành Desktop Cockpit trực quan và Web Portal giới thiệu/phân phối plugin.

---

```mermaid
flowchart TD
    subgraph Tier1 ["🌐 TẦNG 1: CLOUD WEB PORTAL (Bộ mặt & Cửa hàng)"]
        Landing["Landing Page giới thiệu sản phẩm & Benchmark"]
        Marketplace["Plugin & Agent Marketplace<br>(Kho vai mẫu: Coder, Architect, QA)"]
        UserHub["Cổng tài khoản & Tải Desktop App"]
    end

    subgraph Tier2 ["💻 TẦNG 2: DESKTOP COCKPIT APP (Trạm Chỉ Huy Trực Quan)"]
        Shell["Khung Desktop App (PyWebView cho MVP, Tauri cho v3.2)"]
        DualCanvas["Dual-Layer Canvas (Cảm hứng Antigravity)"]
        MainChat["Layer 1: Hội Thoại Chính với Lead AI (Lên Plan)"]
        Subtabs["Layer 2: Expandable Subtabs (▾ Mũi tên xổ xuống khi Chạy)"]
        Sub1["• Đồ thị Đa Agent Động (Flowchart nhấp nháy)"]
        Sub2["• Kênh Chat Nội Bộ Sub-Agents (War Room Slack)"]
        Sub3["• Radar Gác Cổng & Audit (Card viền Đỏ/Xanh)"]
        Sub4["• Xem Diff Code & Nút Merge/Rollback"]
    end

    subgraph Tier3 ["⚙️ TẦNG 3: WAKER SOVEREIGN ENGINE (Động Cơ Gầm Xe)"]
        Daemon["Waker OS Daemon & Watchdog<br>(Giám sát PID, bắt Timeout 60s, giải phóng Stale Lock)"]
        LocalBrain["Bộ não Ngoại tuyến: kv-core-4b-lora (localhost:8080)<br>(Zeus Planner 83% • Aeneas Gatekeeper 100%)"]
        Gateway["Universal Model Gateway (Native Python Router)<br>(Thoát ly OpenCode, gọi trực tiếp DeepSeek, Claude, Groq)"]
        Worktree["Git Worktrees song song (.agents/draft/coder-1..3)"]
    end

    Tier1 <..->|Tải App & Tải Plugin| Tier2
    Tier2 <-->|Local WebSocket / IPC / REST API| Tier3
    Tier3 <-->|Kích hoạt xung điện nơ-ron| LocalBrain
    MainChat --> Subtabs
    Subtabs --> Sub1 & Sub2 & Sub3 & Sub4
```

---

## PHẦN I: PHÂN TẦNG KIẾN TRÚC CHI TIẾT (3 MẢNH GHÉP)

### 1. Tầng 1: Cloud Web Portal (Website Trung Tâm)
* **Bản chất:** Nền tảng web công cộng chạy trên cloud (tên miền riêng của Khoa).
* **Tính năng cốt lõi:**
  1. **Showcase & Portfolio:** Giới thiệu triết lý *Neuro-Symbolic Sovereign AI*, các chỉ số benchmark (Gate 100%, 75% local acceptance), video demo 60s chạy offline.
  2. **Plugin & Agent Marketplace:** 
     - Nơi người dùng duyệt các vai mẫu: *Senior Python Coder*, *Security Auditor*, *Database Architect*, *UI/UX Designer*.
     - Người dùng bấm "Cài đặt" $\rightarrow$ Web tải file cấu hình YAML hoặc prompt template về Desktop App của họ.
  3. **Tải Ứng Dụng (App Download Hub):** Bấm 1 nút tải bản cài đặt Desktop `.exe` về máy tính.

---

### 2. Tầng 2: Desktop Cockpit App — Thiết Kế "Dual-Layer Canvas" (Cảm Hứng Antigravity)
* **Bản chất:** Ứng dụng Desktop độc lập (sử dụng **PyWebView** cho MVP để đóng gói nhanh ~30–60 MB, không phụ thuộc trình duyệt web bên ngoài).
* **Kiến trúc Trải Nghiệm Người Dùng (UX/UI):** Tách biệt làm 2 tầng rõ rệt:

```
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ [Logo Waker] Workspace   View   Settings   [Usage: $0.00 | Local 4B: READY] ┃
┣━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┫
┃ 📁 PROJECTS  ┃  💬 CUỘC TRÒ CHUYỆN CHÍNH (Hội thoại 1-1 với Lead Model)      ┃
┃              ┃                                                              ┃
┃ ▾ Waker-AI   ┃  👤 [Khoa]: "Sprint này tao muốn thêm tính năng Đăng nhập."   ┃
┃   • Sprint 1 ┃  🤖 [Lead AI]: "Đã phân rã kế hoạch gồm 3 subtask an toàn..."┃
┃   • Sprint 2 ┃                                                              ┃
┃              ┃  [ NÚT DUYỆT: APPROVE & RUN SPRINT ▶ ]                       ┃
┃ ▾ Project B  ┃  ──────────────────────────────────────────────────────────  ┃
┃   • Task A   ┃  ▼ [ THỰC THI CHI TIẾT (Bấm mũi tên để mở Subtabs) ]         ┃
┃              ┃  ┌──────────────┬──────────────┬──────────────┬────────────┐ ┃
┃ ⚙️ Cài đặt   ┃  │ 📊 Sơ Đồ Bot │ 👥 Chat Bots │ 🛡️ Gác Cổng  │ 📝 Diff    │ ┃
┃ 📦 Plugins   ┃  └──────────────┴──────────────┴──────────────┴────────────┘ ┃
┃              ┃  (Khu vực hiển thị nhấp nháy động các bot đang code & audit) ┃
┃              ┣━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┫
┃              ┃ [ 🎯 Hey Tuan, What should your AI Swarm build today?       ]┃
┃              ┃ [ Nhập mục tiêu...                 ] [ Chọn Model ] [ GỬI ]  ┃
┗━━━━━━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
```

#### 🔹 Thành phần 1: Thanh Sidebar bên trái (Project Explorer)
- Quản lý danh sách các Dự án (Projects).
- Mỗi dự án chứa danh sách các lần chạy gần đây (**Recent Sprints / Runs**). Bấm vào Sprint nào thì toàn bộ ngữ cảnh, chat, kế hoạch và diff của Sprint đó lập tức hiện ra.
- Menu truy cập nhanh: **Cài đặt API Keys (Settings)** và **Kho Plugin (Marketplace)**.

#### 🔹 Thành phần 2: Tầng Hội Thoại Chính (Layer 1 - Lead Conversation Canvas)
- Nơi người dùng nói chuyện tự nhiên 1-1 với **Lead Model** (do người dùng tùy chọn: Claude 3.5 Sonnet, DeepSeek-V3, hoặc con 4B Local).
- Dùng để: Đặt đề bài, làm rõ yêu cầu, xem bản thảo kế hoạch DAG được đề xuất.
- Giữ cho màn hình luôn sạch sẽ, không bị trôi text hay rác giao diện.

#### 🔹 Thành phần 3: Mũi Tên Mở Rộng (Layer 2 - Expandable Visual Subtabs)
Khi người dùng bấm **"Duyệt Kế Hoạch" (Approve)**, một thanh điều khiển có **dấu mũi tên `▾`** sẽ xuất hiện, cho phép mở bung ra 4 Subtab trực quan (tái sử dụng từ `dashboard_ui.html`):
1. **Subtab 📊 Sơ Đồ Đa Bot (Interactive Flowchart):** 
   - Hoạt ảnh dòng điện chạy mượt mà: Node `Architect` $\rightarrow$ phân nhánh sang `Coder 1`, `Coder 2`, `Coder 3`. 
   - Đèn đổi màu: Vàng (đang chạy), Xanh (hoàn thành), Đỏ (gặp lỗi).
2. **Subtab 👥 Phòng Họp Đa Bot (War Room Live Chat):**
   - Xem trực tiếp các con bot **bàn bạc, tranh luận và phản biện nhau** (như một nhóm chat Slack/Discord thu nhỏ).
3. **Subtab 🛡️ Radar Gác Cổng (Security & Verify Audit):**
   - Chiếc Card viền **ĐỎ/XANH** vừa kiểm thử 5/5 đêm qua: Bắt quả tang bot gian lận lệnh test rởm (`true`/`echo`) và cảnh báo vi phạm Hiến pháp R1–R8.
4. **Subtab 📝 Soi Diff & Duyệt Hợp Nhất (Handoff Diff & Merge):**
   - So sánh code cũ và mới theo chuẩn màu xanh/đỏ trước khi bấm nút **Merge (Hợp nhất)** vào nhánh chính.

---

### 3. Tầng 3: Waker Sovereign Engine (Lõi Thực Thi & Gác Cổng)
* **Bản chất:** Dịch vụ nền (Daemon) chạy ngầm dưới máy tính người dùng.
* **Các trụ cột sức mạnh:**
  1. **Bộ não Cục bộ Tối cao (`kv-core-4b-lora`):** Nằm tại cổng `http://localhost:8080`, đảm nhận vai trò Trưởng nhóm (lập kế hoạch) và Giám thị (gác cổng bảo mật 100%). Chạy 0 đồng, 0 cần mạng.
  2. **Cổng Kết Nối Đa Nhà Cung Cấp (Native Universal Gateway):**
     - Thoát ly hoàn toàn khỏi OpenCode CLI.
     - Tự động gọi trực tiếp qua chuẩn OpenAI API (`requests` / `httpx` hoặc `litellm`) sang Groq, DeepSeek, Claude, Google Gemini dựa trên key của khách.
  3. **Waker Watchdog:** Canh chừng tiến trình, bắt timeout 60s, tự động thu hồi tài nguyên và giải phóng stale lock.
  4. **Git Worktree Isolation:** Tự động tạo các không gian làm việc cô lập (`.agents/draft/coder-N`) để nhiều bot cùng gõ code một lúc mà không bao giờ bị xung đột (merge conflict).

---

## PHẦN II: CƠ CHẾ GIAO TIẾP & BỘ PHÂN VAI (ROUTING MATRIX)

```
                              [ NGƯỜI DÙNG ]
                                    │
                                    ▼ (Nhập Goal)
                    [ BỘ NÃO CHỈ HUY: kv-core-4b ]
                                    │
               ┌────────────────────┴────────────────────┐
               ▼                                         ▼
      [ PHÂN RÃ KẾ HOẠCH DAG ]                  [ SOAT LUẬT R1-R8 ]
               │                                         │
               ▼                                         ▼
     [ NATIVE ROUTER (BYOK) ]                   [ WAKER VALIDATOR ]
      │         │         │                              │
      ▼         ▼         ▼                              ▼
   Claude    DeepSeek    Groq                       HỘP ĐEN LEDGER
 (Architect) (Coders)  (Reviewer)                 (Ghi nhận audit)
```

### Bảng Ma Trận Phân Vai Thông Minh (Role-to-Provider Mapping):

| Vai trò trong Swarm | Nhiệm vụ chính | Tiêu chí chọn Model | Đề xuất tối ưu (BYOK) |
| :--- | :--- | :--- | :--- |
| 👑 **Orchestrator & Gatekeeper** | Lập kế hoạch DAG, gác cổng Hiến pháp R1–R8, nghiệm thu | **Bất biến, chạy offline, kỷ luật 100%** | **`kv-core-4b-lora` (Local)** |
| 🏛️ **System Architect** | Thiết kế schema database, phân rã API, phản biện kế hoạch | Suy luận logic phức tạp, bám sát ngữ cảnh lớn | Claude 3.5 Sonnet / Gemini Pro / GPT-4o |
| 💻 **Worker Coders (1, 2, 3)** | Lập trình song song từng module trên từng Git Worktree riêng | Thuật toán chuẩn, sinh code nhanh, chi phí rẻ | DeepSeek-V3 / DeepSeek-Coder |
| ⚡ **Fast Syntax Reviewer** | Soát lỗi chính tả, linting, kiểm tra định dạng JSON | Tốc độ phản hồi cực đại, độ trễ thấp | Groq (Llama-3.3-70B: 500 tok/s) / Gemini Flash |

---

## PHẦN III: LỘ TRÌNH THỰC THI CHUẨN XÁC (ROADMAP)

### 🔹 GIAI ĐOẠN 1: Native Gateway + Mock HTTP Tests (Thoát ly OpenCode)
* **Nhiệm vụ:**
  1. Tạo `waker/adapters/native_gateway.py` hỗ trợ gọi trực tiếp OpenAI-compatible endpoint (Groq, DeepSeek, Google, Local 4B).
  2. Viết bộ kiểm thử Mock HTTP (200, 401, 429, 500, streaming) để kiểm chứng độc lập không cần key thật.
  3. Cập nhật `llm_plan.py` và `war_room.py` để dùng Gateway mới.
  4. Tạo file cấu hình `waker_keys.yaml` cho người dùng.
  5. *Nguyên tắc an toàn:* Giữ OpenCode làm phương án dự phòng (fallback), chưa đổi default vội.
* **Thời gian dự kiến:** 3 – 5 ngày.

### 🔹 GIAI ĐOẠN 2: PyWebView Spike & Đóng Gói Cockpit MVP
* **Nhiệm vụ:**
  1. Thử nghiệm PyWebView bọc lấy `dashboard_ui.html` thành cửa sổ Desktop App độc lập.
  2. Triển khai bố cục **Dual-Layer Canvas**: Khung chat chính ở trên, thanh xổ xuống `▾` chứa 4 Subtabs ở dưới.
  3. Tích hợp bảng Settings dán API Key trực tiếp trên App.
  4. Nối nút bấm Start / Stop / Kick từ Desktop App xuống Waker Daemon.
* **Thời gian dự kiến:** 5 – 7 ngày.

### 🔹 GIAI ĐOẠN 3: Cloud Web Portal & Landing Page
* **Nhiệm vụ:**
  1. Đăng ký tên miền thương hiệu riêng (`waker-swarm.dev` hoặc tương đương).
  2. Xây dựng Landing Page giới thiệu kiến trúc Neuro-Symbolic và bảng điểm benchmark 12/20, Gate 100%.
  3. Cung cấp nút tải trực tiếp file cài đặt Desktop `.exe`.
* **Thời gian dự kiến:** 1 tuần.

### 🔹 GIAI ĐOẠN 4: Thương Mại Hóa & Mở Rộng Cộng Đồng
* **Nhiệm vụ:**
  1. Ra mắt trên Reddit (`r/LocalLLaMA`, `r/programming`), Product Hunt, Hacker News.
  2. Thu hút 1.000 người dùng đầu tiên qua câu chuyện Founder học sinh 16 tuổi tự xây dựng Sovereign AI OS.
  3. Nâng cấp bộ đề benchmark từ 20 lên 100 đề.
  4. Mở kênh kết nối nhà đầu tư và học bổng công nghệ quốc tế (Waterloo, Toronto, Thiel Fellowship).

---

## PHẦN IV: ĐIỀU KIỆN SỐNG CÒN & BẢO TOÀN HIẾN PHÁP

> [!IMPORTANT]
> **3 NGUYÊN TẮC BẤT DI BẤT DỊCH TRONG TOÀN BỘ QUÁ TRÌNH PHÁT TRIỂN:**
> 1. **Model Đề Xuất — Code Quyết Định (Neuro-Symbolic Sovereign):**
>    Dù người dùng có dùng siêu AI mạnh đến đâu (GPT-5 hay Claude tương lai), quyền sinh sát và duyệt hợp nhất code vẫn tuyệt đối thuộc về `plan_validator.py` và exit code `0` của bộ test suite.
> 2. **Chế Độ Ngoại Tuyến (Offline First):**
>    Toàn bộ hệ thống máy tính của người dùng phải vận hành được bình thường khi ngắt internet (nhờ con 4B local). Internet chỉ là tùy chọn mở rộng khi người dùng muốn thuê thêm thợ ngoài mây.
> 3. **Tách Biệt Tuyệt Đối giữa Giao Diện & Động Cơ (Decoupled Engine):**
>    Giao diện Cockpit hay Website chỉ là lớp hiển thị. Nếu giao diện bị lỗi hoặc tắt đi, lõi Waker CLI bên dưới vẫn phải tự động hoàn thành sprint một cách an toàn mà không bị crash.
