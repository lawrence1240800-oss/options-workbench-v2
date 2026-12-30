# Options Workbench V2.4.0 — Pre-Release Checklist（正式上線前檢核表）

> **適用分支**：`feat/v2.4.0-cloud-sync-assisted-entry`  
> **現行正式站**：`https://options-workbench-v2.onrender.com/`（V2.3.4 凍結基線，未授權絕不更動）  
> **原則**：以下所有「上線前必核項目」均須通過並由 Lawrence 明確授權，方可合併 `main` 與部署 Render。

---

## 一、已完成並通過驗證項目（READY ✅）

- [x] **核心計算與期權規則無退化**：`108 / 108` 自動化單元／API 回歸測試通過（含 T01–T17、S01–S14、V2.1–V2.3.4 全部審計、R1–R7、V2.4.0 A–F、強化模組安全測試、`v24_cloud.js` 防護、Render 反代 HTTPS 偵測與 `PgUnit` 無 DELETE 軟作廢）。
- [x] **真本機 PostgreSQL 16 最小權限全帳務＋V2.3.4 升級一致＋回滾復原審核（`10 / 10 PASS`）**：以正式最小權限角色 `wb_app_user`（**0/24 `DELETE/TRUNCATE`**、`NOBYPASSRLS`）實測全部帳務端點、**16/16 Sequence**、**24/24 Forced RLS** 零洩漏、CSV 匯入無 DELETE 撤銷重匯、V2.3.4→V2.4.0 升級分毫不差對帳，以及 [export_pg_owner_backup.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/export_pg_owner_backup.py) 唯讀災難復原匯出實測。
- [x] **真本機 PostgreSQL 16 + 四視窗 Chrome E2E（`18 / 18 PASS`）**：192 次泛化 `_begin_standard_rls_tx()` 交易，**0 次**依賴 `begin_15e()` QA 特殊路徑。
- [x] **24 張資料表強制 RLS 隔離**：`migrations/001_v2_4_0_postgres_rls.sql` 全數 24 表啟用 `ENABLE + FORCE ROW LEVEL SECURITY`，已於真 PostgreSQL 驗證跨帳戶 `ACC_LIVE` 互相不可見（0 筆洩漏）。
- [x] **三工作階段 + 多裝置即時同步**：電腦（1440px）、模擬 iPhone（390px，無水平溢出）、未登入代記助手全流程實測通過（開倉 4 組 -> 部分平倉 1 組 -> 餘 3 組、AI 代記核對與最小回執、冪等重播與 409 重複攔截、裝置撤銷與登出清 DOM）。
- [x] **隱私遮罩與背景返回修復（`v24_cloud.js`）**：實測通過 V1（`pagehide` -> 僅 `focus` 正常恢復）、V2（`pageshow` 遇 HTTP 503 保持私人資料隱藏並顯示安全重試畫面，按重試恢復）、V3（二次 `pagehide` 後舊請求返回絕不錯誤解除隱藏）。
- [x] **AES-256-GCM 加密備份與原子非破壞遷移**：驗證 600k 次 PBKDF2 + Header AAD 篡改擋截（403）+ v1 舊備份唯讀相容 + 4 項會計不變量回滾保護 + 重複合併零重複。
- [x] **Git 密鑰與零券商紅線**：`0` 個 `.env`/金鑰/資料庫檔案入庫、`live_broker_execution = false`。
- [x] **14C 隔離 QA 雲端清理完成**：Lawrence 已確認 SQL Results = `16C_CLEAN`。
- [x] **2026-12-29 Python 3.11.9 隔離環境最終發布準備重測（`149 / 149 PASS`，保留上方 Batch 5.1 歷史紀錄）**：
  - 環境與正式依賴核對：獨立 `CPython 3.11.9`（對應 `render.yaml` `PYTHON_VERSION`）＋ `OpenSSL 3.0.14` ＋ `requirements.txt`（`fastapi 0.170.4`、`uvicorn 0.58.0`、`pydantic 2.14.4`、`requests 2.34.2`、`cryptography 51.0.1`、`psycopg 3.3.11` / `psycopg-binary 3.3.11` / `libpq 180007`、`tzdata 2026.6`）；`uv pip check` 確認 `24/24` 套件相容無衝突。
  - `110 / 110 PASS` 完整單元與安全回歸測試（`1.918s`，含新增 8 位正式 OTP / 6 位本機 OTP 矩陣、嚴格 ASCII `[0-9]+` 校驗、全形／阿拉伯數字拒收、前導 `0` 與全零、過期／重複／上限與上下游 `429` 提示驗證）。
  - `10 / 10 PASS` 真本機 PostgreSQL 16 最小權限與 V2.3.4 升級對帳稽核（[run_final_pg_audit.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/run_final_pg_audit.py) `AUDIT-01`–`AUDIT-10`）。
  - `8 / 8 PASS` 正式 SQL + 真 `sslmode=verify-full` TLS 1.3 + PTY SCRAM-SHA-256 演練（[run_prod_sql_rehearsal.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/run_prod_sql_rehearsal.py) `REH-01`–`REH-08`）。
  - `18 / 18 PASS` 真本機 PostgreSQL 16 + 4 視窗 Chrome E2E（[run_batch3_pg_e2e.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/run_batch3_pg_e2e.py) `E2E-00`–`E2E-17`，`190` 次 `_begin_standard_rls_tx()`、`0` 次 `begin_15e`、`0` 瀏覽器錯誤）。
  - `1 / 1 PASS` 一鍵 iPhone 啟動器 `--self-test`（[run_iphone_v24_acceptance.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/run_iphone_v24_acceptance.py)：`IPHONE_V24_LOCAL_READY` + `IPHONE_V24_SELF_TEST_OK`，未開啟公開通道）。
  - `2 / 2 PASS` 無頭 Chrome 驗證 [v24_cloud.js](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/frontend/js/v24_cloud.js) 8 位（Supabase 模擬）與 6 位（`local_test`）登入介面（零交叉文字洩漏、拒收錯位數與全形數字、貼上前後空白保留前導 `0`）。

---

## 二、上線前待本人操作與未測項目（PENDING / NOT TESTED）

- [x] **實體 iPhone 真機驗收（完整主程式）**：Lawrence 已實機測試通過（含 ADR-008 私隱遮罩、SSE→輪詢降級與 OTP 登入修復）；本機自動化亦達 **`125 / 125 PASS`**（106 單元 + 18 真 PG Chrome E2E + 1 一鍵啟動器自檢）。
- [x] **正式 Supabase 專案初始化（用戶已確認完成）**：
  - [x] 正式 Supabase Oregon 專案已完成初始化與 `02_PRODUCTION_VERIFY.sql`（用戶確認 `LOGIN_ACTIVE`）。
  - [x] Authentication 關閉公開註冊與匿名登入，僅保留本人（及指定邀請成員）已驗證電郵。
  - [x] Gmail 自訂 SMTP 已確認 `SMTP_OK`，正式電郵成功收到 **8 位 OTP**。
- [ ] **正式 Render 環境變數與 Secret File 設定（不升級付費方案）**：
  - `WORKBENCH_ENV=production`
  - `WORKBENCH_STORAGE_BACKEND=postgres`
  - `WORKBENCH_PRIVATE_AUTH=true`
  - `WORKBENCH_AUTH_PROVIDER=supabase`
  - `WORKBENCH_AUTH_METHOD=otp`
  - `WORKBENCH_OWNER_EMAIL=<本人電郵>`
  - `WORKBENCH_INVITED_EMAILS=<邀請電郵清單>`
  - `WORKBENCH_SESSION_SECRET=<至少 32 字元隨機高熵密鑰>`
  - `WORKBENCH_PG_SCHEMA=wb`
  - `WORKBENCH_ALLOWED_ORIGINS=https://options-workbench-v2.onrender.com`
  - `SUPABASE_URL=https://<project-ref>.supabase.co`
  - `SUPABASE_ANON_KEY=<sb_publishable_...>`
  - `DATABASE_URL=<限制角色 + ?sslmode=verify-full&sslrootcert=/etc/secrets/prod-ca-2021.crt>`（並於 Render Secret Files 上傳 `prod-ca-2021.crt`）
  - 確認**未設定** `WORKBENCH_TEST_OTP_SINK` 與 `WORKBENCH_FIXED_OTP`。
- [ ] **現有資料備份與非破壞遷移**：
  - [x] 部署前已由現行 V2.3.4 正式站下載版本化 JSON 備份（用戶確認完成，請妥善保留原檔）。
  - [ ] V2.4.0 上線登入後，使用「1. 預覽非破壞合併 → 2. 確認安全合併」匯入，核對筆數、剩餘組數與現金流零差錯，並下載首份 `.wbenc.json` 加密備份。
- [ ] **正式站發布授權與上線後覆核**：
  - 獲 Lawrence 明確書面授權後，將 `feat/v2.4.0-cloud-sync-assisted-entry` 合併至 `main` 並推送部署 Render。
  - 上線後於實機驗證登入、持倉同步、登出與 `/api/health`（`version=2.4.0`、`storage_backend=postgres`）。

---

## 三、一鍵回滾方案（Rollback）

1. **Render 正式站回滾至 V2.3.4**：於 Render Dashboard → `options-workbench-v2` → Deploys → 選取 V2.3.4 部署（`dep-dckrnul9fdbs73av55rg` / `f424942`）→ 點擊 **Rollback to this deploy**。
2. **本機 Git 回滾**：`git checkout main`（或 `git checkout f424942`），所有正式備份與 Supabase 資料不受影響。
