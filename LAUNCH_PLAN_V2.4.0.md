# Options Workbench V2.4.0 — 正式上線準備手冊（LAUNCH_PLAN_V2.4.0.md）

> **編製日期**：2026-12-27（Batch 4）  
> **架構原則**：**Raspberry-free（100% 雲端託管，零額外硬件、毋須長開電腦或樹莓派）**、免費方案優先（\$0/月）、零券商自動落單、先備份再遷移、一鍵可回退。

---

## 1. 目前正式站實況核實（2026-12-27 唯讀實測）

| 檢查項目 | 實測結果（`https://options-workbench-v2.onrender.com/`） |
| --- | --- |
| 服務狀態 / 版本 | `status: "ok"` ｜ **`V2.3.4`**（`main` @ `f424942`，Deploy `dep-dckrnul9fdbs73av55rg`） |
| 隔離與安全 | `multi_user_isolated: true`、`demo_paper_live_separated: true`、`live_broker_execution: false`、`third_party_api_keys_exposed: false` |
| 儲存現況 | `render_ephemeral_filesystem: true`（Render 免費版重啟／休眠會清空暫存磁碟，故 V2.4.0 升級為持久 PostgreSQL + 24 表強制 RLS） |
| 備份能力 | `backup_restore_supported: true`（可於部署前直接匯出版本化 JSON 完整備份） |

---

## 2. Raspberry-free 雲端架構與成本評估（目標 \$0 / 月）

| 元件 | 方案 | 月費 | 免費額度與日常使用評估 | 避免意外收費守則 |
| --- | --- | --- | --- | --- |
| **前端 + FastAPI 後端** | **Render Free Web Service**（沿用現有 `srv-dcfnkrl6e07s73de75kg` 與原網址） | **\$0** | 750 小時/月、512 MB RAM；閒置約 15 分鐘自動休眠，首次喚醒需 ~30–50 秒 | 不升級 Instance Type、不加購 Persistent Disk（因帳本已存 Supabase PostgreSQL） |
| **私人認證 + 持久資料庫** | **Supabase Free**（全新獨立正式專案，與 14C QA 專案分開） | **\$0** | 500 MB PostgreSQL 儲存（期權個人帳本數萬筆仍不足 10 MB）、50,000 MAU；7 日完全零流量會暫停（每週打開一次即保活） | 不開通 Pro、不啟用付費 Add-ons；內置電郵驗證碼每小時限 2 封（日常單人登入極少觸及） |
| **本機／額外硬件** | **完全不需要**（Raspberry-free） | **\$0** | 電腦與 iPhone Safari/PWA 直接連 Render HTTPS，零內網穿透、零維護樹莓派 | 僅在自選真機預演時才暫開免費 Cloudflare Quick Tunnel（測完即關） |
| **總估計月費** | — | **\$0 / 月** | 足以滿足個人日常電腦 + iPhone 同步記帳與 AI 代記 | 絕不綁定或開通任何付費券商／行情 API |

---

## 3. Supabase + Render 正式設定清單

### A. Supabase Free 正式專案（一次性初始化）
1. 建立全新正式專案（不要與 14C QA 專案混用），記下 `Project URL`（`https://<ref>.supabase.co`）與 `Publishable key`（`sb_publishable_...`），**切勿使用 `service_role` / `secret` key**。
2. 於 **Authentication → Sign In / Providers**：啟用 Email，**關閉** Allow new users to sign up（公開註冊）與 Anonymous sign-ins；於 **Users** 預先建立並確認本人電郵（及受邀成員電郵）。
3. 於 **SQL Editor** 原封不動執行一次正式初始化檔 [01_PRODUCTION_INIT.sql](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/migrations/prod/01_PRODUCTION_INIT.sql)（**無須修改任何字元，不含任何明文密碼**；若資料庫已有 `wb` schema 或 `wb_app_user` 會自動安全中止不覆蓋），建立 `wb` schema、全部 24 張 `ENABLE + FORCE ROW LEVEL SECURITY` 資料表與初始 `NOLOGIN` 最小權限角色 `wb_app_user`（`NOSUPERUSER NOBYPASSRLS`，僅 `USAGE` + `SELECT, INSERT, UPDATE` + Sequence `USAGE, SELECT`，零 `DELETE`/`TRUNCATE`/`CREATE`，並撤銷 `PUBLIC`/`anon`/`authenticated` 所有權限）。
4. 於新分頁執行純唯讀驗證檔 [02_PRODUCTION_VERIFY.sql](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/migrations/prod/02_PRODUCTION_VERIFY.sql)，確認 10/10 檢查全數 `PASS` 及最後一列顯示 **`PROD_VERIFY_OK (INIT_NOLOGIN)`**。
5. 於 Mac 雙擊一鍵工具 [03_SET_PASSWORD_AND_VERIFY.command](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/migrations/prod/03_SET_PASSWORD_AND_VERIFY.command)（全程以 `psql \password wb_app_user` 隱藏輸入 + 客戶端 **SCRAM-SHA-256** 加密，並於單一交易內原子完成設密與 `ALTER ROLE wb_app_user LOGIN`，錯碼或取消即回滾；隨即以 `sslmode=verify-full` + `prod-ca-2021.crt` 實測 `wb_app_user` 登入與 24 表強制 RLS；零密碼寫入磁碟、SQL、命令列、日誌或剪貼板）。完成後可再跑一次 `02_PRODUCTION_VERIFY.sql` 確認變為 **`PROD_VERIFY_OK (LOGIN_ACTIVE)`**。
6. 從 Supabase Dashboard 下載資料庫公開 CA 憑證（`prod-ca-2021.crt`），上傳至 **Render Dashboard → Secret Files**（檔名 `prod-ca-2021.crt`，掛載路徑自動為 `/etc/secrets/prod-ca-2021.crt`，免費方案支援），再於 `DATABASE_URL`（Transaction Pooler 埠 `6543`）強制加上 `?sslmode=verify-full&sslrootcert=/etc/secrets/prod-ca-2021.crt`。

### B. Render Free 環境變數清單（Dashboard → Environment）
| 變數名稱 | 建議值 / 格式 | 說明 |
| --- | --- | --- |
| `WORKBENCH_ENV` | `production` | 啟用正式 Fail-Closed 檢查 |
| `WORKBENCH_STORAGE_BACKEND` | `postgres` | 強制走持久 PostgreSQL（絕不退回 SQLite） |
| `WORKBENCH_PRIVATE_AUTH` | `true` | 啟用私人登入隔離 |
| `WORKBENCH_AUTH_PROVIDER` | `supabase` | 使用 Supabase Auth 真實電郵 OTP |
| `WORKBENCH_AUTH_METHOD` | `otp` | 正式環境標準 **8 位**一次性電郵驗證碼（本機 `local_test` 相容 6 位） |
| `WORKBENCH_OWNER_EMAIL` | `<本人電郵>` | 帳本擁有者（不可變 role=`owner`） |
| `WORKBENCH_INVITED_EMAILS` | `<本人電郵[,其他受邀電郵]>` | 邀請制白名單 |
| `WORKBENCH_SESSION_SECRET` | `<至少 32 字元隨機高熵字串>` | Session 與簽章密鑰（勿與測試共用） |
| `WORKBENCH_ALLOWED_ORIGINS` | `https://options-workbench-v2.onrender.com` | 同源白名單（建議明確設定，與 `.env.v2.4.example` 一致） |
| `WORKBENCH_PG_SCHEMA` | `wb` | 指定受控 RLS schema |
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` | 正式專案網址 |
| `SUPABASE_ANON_KEY` | `<sb_publishable_...>` | 僅使用公開 Publishable Key |
| `DATABASE_URL` | `postgresql://wb_app_user.<ref>:<pw>@<pooler>:6543/postgres?sslmode=verify-full&sslrootcert=/etc/secrets/prod-ca-2021.crt` | 最小權限角色 + 強制驗證憑證 |
| *(禁止設定)* | `WORKBENCH_TEST_OTP_SINK`、`WORKBENCH_FIXED_OTP` | 正式環境若存在上述變數將強制拒絕啟動 |

### C. 正式電郵 OTP 配置與發送限制核實（Batch 5.1 審核）
| 項目 | 實核規格與限制 | 日常營運與應對建議 |
| --- | --- | --- |
| **驗證端點與邀請制** | `POST {SUPABASE_URL}/auth/v1/otp`（固定 `create_user: false`、`allow_redirects=False`）+ `/auth/v1/verify`（`type: email`），核實回傳不可變 `user.id` 與電郵一致 | 必須先於 Supabase Auth → Users 預建並驗證本人電郵，且與 `WORKBENCH_OWNER_EMAIL` / `WORKBENCH_INVITED_EMAILS` 一致；非受邀電郵直接回傳 `403`（不消耗額度） |
| **Supabase Free 內置發信上限** | **每小時最多 2 封（全專案共用）**，且內置 SMTP **僅限寄送至 Supabase 專案／組織成員電郵**；Supabase 端另有 **60 秒**單用戶重發冷卻（如已改接 Gmail 自訂 SMTP 則不受 2 封/小時限制） | 個人日常（Mac + iPhone）登入 Session 有效期為 **14 日絕對 / 12 小時閒置**，一般每週僅登入 1–2 次；**請避免短時間內連續點擊發碼**，若已收到有效 **8 位碼**請直接使用「已有驗證碼，直接輸入」 |
| **應用層防濫用與限流** | 15 分鐘內最多申請 **5 次**（超額回傳 `HTTP 429` + `Retry-After` + `can_enter_existing_otp: true`）；單碼有效期 **300 秒**、最多錯輸 **5 次**；前端內置 **60 秒**重發倒數與防重複點擊鎖 | 若日後需要邀請非 Supabase 團隊成員的朋友使用，或需要每小時 > 2 封發信量，可於 Supabase Auth → SMTP Settings 免費綁定自訂 SMTP（如 Resend 免費額度 3,000 封/月），維持 **\$0/月** |
| **Render TLS 反代相容** | `backend/main.py` 已改用 `_is_https_request()` 識別 `X-Forwarded-Proto: https` 並放行內部 `/api/health` 探針；`render.yaml` 已啟用 `--proxy-headers` | 即使 Render 尚未同步新 Start Command，實機 HTTPS 流量與健康檢查均正常通過，不會誤觸 `403` |

---

## 4. 一鍵 iPhone 真機驗收操作（免貼 SQL、免改正式站）

已準備使用**最新完整主程式（含 ADR-008 私隱遮罩 + SSE→輪詢自動降級）**的一鍵啟動器：
- [Start-Real-iPhone-V24.command](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/Start-Real-iPhone-V24.command)

**操作步驟（全程僅用模擬資料與本機臨時 PostgreSQL 16）**：
1. 在 Mac Terminal 執行：`/bin/zsh -f /Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/Start-Real-iPhone-V24.command`
2. 程式自動完成本機 PostgreSQL 16（24 表強制 RLS）與完整 V2.4.0 預檢，見到 `IPHONE_V24_LOCAL_READY` 後暫停。
3. 確認要開啟短期臨時公網給 iPhone 測試時，手動輸入 **`YES TUNNEL`** 按 Return（自動 SHA-256 雙重校驗官方 `cloudflared 2026.12.2`）。
4. Mac 會自動打開「真機驗收控制台」顯示臨時 HTTPS 網址與即時模擬 6 位 OTP（無須真電郵），iPhone 關 Wi-Fi 用流動數據開 Safari 依頁上 5 步清單完成驗收（含背景返回黑畫面恢復、離線飛航模式恢復、開平倉同步、登出清空）。
5. 驗收完於 Terminal 按 **`Control + C`**（或 20 分鐘自動關閉），自動中止通道並刪除臨時資料庫。

---

## 5. 資料遷移與一鍵回退方案

### 資料遷移（零遺失、零覆蓋）
1. **升級前備份**：登入現行 V2.3.4 正式站 → 「匯入／對帳／安全備份」→ 點擊 **「匯出版本化 JSON 備份」** 並保存一份本機複本。
2. **升級後核對合併**：V2.4.0 上線並以本人電郵登入 → 「匯入／對帳／安全備份」→ 貼上舊 JSON → 先點 **「1. 預覽非破壞合併」** 核對 `NEW / EXISTING / CONFLICT` → 確認 `CONFLICT = 0` 後點 **「2. 確認安全合併」**（後端 `merge_history.py` 於單一交易自動檢核餘量、現金流、平倉配對量與費用分攤，任一異常自動整批回滾）。
3. **建立首份加密備份**：合併完成後，隨即於 V2.4.0 下載一份 **AES-256-GCM 加密備份（`.wbenc.json`）** 離線保存。

### 版本回退與零遺失資料庫復原方案（Program Rollback Zero-Data-Loss SOP）
> **核心保證**：V2.3.4 與 V2.4.0 共用 **100% 相同的 15 張核心會計資料表結構**，且 Render 程式回退**絕不會刪除或清空 Supabase PostgreSQL `wb` schema**。無論在回退前或緊急回退後，V2.4.0 期間新增的所有交易都能 100% 保留並無損救回。

1. **情況 A — 有計劃回退（V2.4.0 仍可開啟時，推薦）**：
   - 於 Render 回退前，先登入 V2.4.0 →「匯入／對帳／安全備份」→ 下載一份 **版本化 JSON 備份** 與一份 **AES-256-GCM 加密備份（`.wbenc.json`）**。
   - 前往 Render Dashboard → `options-workbench-v2` → **Deploys** → 選取 V2.3.4 部署 `dep-dckrnul9fdbs73av55rg`（Commit `f424942`）→ 點擊 **Rollback to this deploy**（約 30 秒完成）。
   - 於 V2.3.4 頁面開啟「匯入／對帳／安全備份」→ 匯入剛才下載的 JSON 備份（即包含所有舊交易 + V2.4.0 期間新增交易），餘額與持倉零遺失。
2. **情況 B — 緊急回退（已直接將 Render 退回 V2.3.4，未及先匯出）**：
   - **資料絕對安全**：Supabase PostgreSQL `wb` schema 仍完整保留你在 V2.4.0 期間新增的每一筆交易、現金流與覆盤。
   - **即時救回至 V2.3.4**：於 Mac 執行唯讀災難復原腳本 [export_pg_owner_backup.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/export_pg_owner_backup.py)（使用最小權限 `wb_app_user` + `SET TRANSACTION READ ONLY` + Forced RLS，已於真 PostgreSQL 16 `AUDIT-09` 實測驗證 100% 吻合）：
     ```bash
     WORKBENCH_STORAGE_BACKEND=postgres \
     WORKBENCH_PRIVATE_AUTH=true \
     WORKBENCH_PG_SCHEMA=wb \
     WORKBENCH_AUTH_PROVIDER=supabase \
     SUPABASE_URL='https://<project-ref>.supabase.co' \
     SUPABASE_ANON_KEY='<sb_publishable_...>' \
     WORKBENCH_SESSION_SECRET='<至少 32 字元隨機字串>' \
     DATABASE_URL='postgresql://wb_app_user.<ref>:<pw>@<pooler>:6543/postgres?sslmode=verify-full&sslrootcert=./prod-ca-2021.crt' \
     WORKBENCH_OWNER_EMAIL='<本人電郵>' \
     python3 scripts/export_pg_owner_backup.py --out ./v24_recovery_backup.json --compat-v234
     ```
     > 註：執行環境須安裝 `psycopg[binary]>=3.2.0`（可於隔離虛擬環境安裝；預設 `.venv` 尚未安裝 `psycopg`）。
   - 將產生的 `v24_recovery_backup.json`（權限 `0600`）匯入已回退的 V2.3.4 網站，即完整恢復 V2.4.0 期間所有新增交易（現金、持倉、費用與盈虧分毫不差）。
3. **情況 C — 排查完成後重新升回 V2.4.0**：
   - 若回退期間有在 V2.3.4 記新單，先由 V2.3.4 匯出最新 JSON 備份。
   - 重新部署 V2.4.0 後，原有 Supabase PostgreSQL 帳本會立即回來；再將回退期間的 V2.3.4 JSON 經 **「1. 預覽非破壞合併 → 2. 確認安全合併（`/api/migration/merge`）」** 補回差額（原有重複交易自動跳過 `0` 重複，僅補入回退期間新增交易）。
4. **本機 Git 回退**：`git checkout main`（仍停留在已驗證的 V2.3.4 基線 `f424942`）。
