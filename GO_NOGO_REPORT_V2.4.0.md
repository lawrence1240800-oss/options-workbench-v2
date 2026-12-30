# Options Workbench V2.4.0 — 最終 GO / NO-GO 上線評估報告

> **評估日期**：2026-12-27（Batch 5.1 歷史基線）｜**最終本機重測**：2026-12-29（Python 3.11.9 隔離環境）  
> **候選分支**：`feat/v2.4.0-cloud-sync-assisted-entry`（功能已凍結；`main` 仍維持 V2.3.4 `f424942`，未合併、未推送、未部署）  
> **最終判定**：**CONDITIONAL GO（條件式放行 — 歷史 Batch 5.1 `137 / 137` 與 2026-12-29 Python 3.11.9 最終本機重測 `149 / 149` 全數 PASS，實體 iPhone 真機、V2.3.4 備份、Supabase Oregon `LOGIN_ACTIVE`、Gmail `SMTP_OK` 及正式 8 位 OTP 收件均已確認；完成 Render Secret File／環境變數核對並獲明確授權即可發布）**

---

## 一、綜合驗收證據總表（全部已驗證項目 `100% PASS`）

| 類別 | 實測數量 / 結果 | 驗證摘要 |
| --- | --- | --- |
| **單元與安全回歸測試** | **`108 / 108 PASS`**（`1.73s`） | T01–T17、S01–S14、V2.1–V2.3.4 審計、R1–R7、V2.4.0 A–F、強化模組、ADR-008/009、OTP 429 限流、Render 反代 HTTPS 偵測與 `PgUnit` 無 DELETE 軟作廢 |
| **真本機 PostgreSQL 16 最小權限與升級審核** | **`10 / 10 PASS`** | 正式 `wb_app_user`（**0/24 `DELETE/TRUNCATE`**、`NOBYPASSRLS`）：全帳務端點（含 Roll/Settle/沖銷/CSV 撤銷重匯/對帳/報價/覆盤）、**16/16 Sequence**、**24/24 Forced RLS** 零洩漏、**V2.3.4→V2.4.0 升級分毫不差**（現金 `\$25,705.50`、已實現 `\$271.88`、費用 `\$12.50`、重複合併 `0`）、回滾零遺失唯讀復原匯出實測、Render 反代 HTTPS 與 OTP 設定核對 |
| **真本機 PostgreSQL 16 + 4 視窗 Chrome E2E** | **`18 / 18 PASS`**（192 次交易） | 100% 走泛化 `_begin_standard_rls_tx()`（**0 次** `begin_15e`）；24/24 強制 RLS + `NOBYPASSRLS` 角色；桌面開倉→手機即時同步、平倉同步、防重複 409、三工作階段 AI 代記零洩漏、跨帳戶 0 可見、AES-256-GCM + 純 JSON 備份還原演練、V1–V5 私隱遮罩／503／離線／輪詢降級、E2E-17 OTP 流程、登出撤銷清 DOM、0 瀏覽器錯誤 |
| **一鍵主程式真機啟動器自檢** | **`1 / 1 PASS`** | `IPHONE_V24_LOCAL_READY` + `IPHONE_V24_SELF_TEST_OK` |
| **實體 iPhone 真機測試（完整主程式）** | **PASS（Lawrence 實機確認）** | 已以包含 ADR-008 私隱遮罩、SSE→輪詢降級與 OTP 修復的完整主程式完成真機回報通過 |
| **現行正式站唯讀核實** | **`V2.3.4` 穩定運行** | `https://options-workbench-v2.onrender.com/`：`status=ok`、`live_broker_execution=false`、`render_ephemeral_filesystem=true`、`backup_restore_supported=true` |
| **14C 隔離 QA 雲端清理** | **`16C_CLEAN`** | 已由 Lawrence 於 14C QA 專案確認清理完畢 |

### 2026-12-29 本機最終發布準備重測紀錄（Python 3.11.9 隔離環境：`149 / 149 PASS`，保留上方歷史結果）

- **環境與正式依賴核對**：獨立 `/tmp/wb-py311-verify/env`（`CPython 3.11.9`，對應 `render.yaml` `PYTHON_VERSION`；`OpenSSL 3.0.14`）；依 `requirements.txt` 安裝 `fastapi==0.170.4`、`uvicorn==0.58.0`、`pydantic==2.14.4`、`requests==2.34.2`、`cryptography==51.0.1`、`psycopg==3.3.11`（`psycopg-binary==3.3.11` / `libpq 180007`）、`tzdata==2026.6`；`uv pip check` 驗證 `24 / 24` 套件完全相容。

| 類別（Python 3.11.9） | 實測數量 / 結果 | 驗證摘要 |
| --- | --- | --- |
| **單元與安全回歸測試** | **`110 / 110 PASS`**（`1.918s`） | 僅使用 `requirements.txt` 正式依賴執行；涵蓋新增 8 位正式 OTP / 6 位 `local_test` 矩陣、嚴格 ASCII `[0-9]+` 校驗、全形／阿拉伯印地數字拒收、前導 `0` / 全零、過期／重複／覆蓋舊碼、上限鎖定、不可變 `user_id` 不符與上下游 `429` 提示 `8 位驗證碼` |
| **真本機 PostgreSQL 16 最小權限與升級審核** | **`10 / 10 PASS`** | [run_final_pg_audit.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/run_final_pg_audit.py) `AUDIT-01`–`AUDIT-10`（含密文篡改防呆穩定化修正） |
| **正式 SQL + 真 `sslmode=verify-full` + SCRAM 演練** | **`8 / 8 PASS`** | [run_prod_sql_rehearsal.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/run_prod_sql_rehearsal.py) `REH-01`–`REH-08`（不可信 CA 拒連、不符／Ctrl+C 回滾、SCRAM-SHA-256 啟用 `LOGIN_ACTIVE 10/10`、全帳務 TLS `verify-full` 演練） |
| **真本機 PostgreSQL 16 + 4 視窗 Chrome E2E** | **`18 / 18 PASS`** | [run_batch3_pg_e2e.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/run_batch3_pg_e2e.py) `E2E-00`–`E2E-17`（`190` 次 `_begin_standard_rls_tx()`、`0` 次 `begin_15e`、`0` 瀏覽器錯誤） |
| **一鍵 iPhone 啟動器 `--self-test`** | **`1 / 1 PASS`** | [run_iphone_v24_acceptance.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/run_iphone_v24_acceptance.py) `--self-test`：`IPHONE_V24_LOCAL_READY` + `IPHONE_V24_SELF_TEST_OK`（未下載 `cloudflared`、未開啟公開通道） |
| **無頭 Chrome 8 位／6 位 OTP 介面驗證** | **`2 / 2 PASS`** | `UI-OTP-SUPABASE`（8 位，無 `6 位` 洩漏、拒收錯位數與全形數字、`"  00123456  "` 原樣送出）與 `UI-OTP-LOCAL_TEST`（6 位，無 `8 位` 洩漏、`"  004219  "` 原樣送出）；`#v24OtpCode` `maxlength="12"` 防貼上空白截斷 |
| **用戶額外確認項目** | **已完成（人工確認）** | V2.3.4 JSON 備份完成、實體 iPhone 實機驗收成功、Supabase Oregon `LOGIN_ACTIVE`、Gmail `SMTP_OK`、正式電郵成功收到 8 位 OTP |

---

## 二、安全與合規最終檢查（全部 PASS）

- **功能凍結**：V2.4.0 已停止新增功能，僅保留已驗證通過之程式碼與設定範本。
- **零密鑰入庫**：`git ls-files` 檢查 `.env` / `.key` / `.pem` / `.db` = **`0` 筆**；所有測試密鑰均於 `/tmp` 暫存並自動清理。
- **最小權限與強制隔離**：24 張資料表全部啟用 `ENABLE + FORCE ROW LEVEL SECURITY`；應用角色 `wb_app_user` 為 `NOSUPERUSER NOBYPASSRLS` 且僅具 `SELECT, INSERT, UPDATE`（無 `DELETE`/`TRUNCATE`）；邀請制白名單與 15 分鐘 5 次 OTP 頻率上限原封不動保留。
- **零券商落單**：`live_broker_execution = false`，絕不連接任何券商執行真實買賣。
- **正式環境防呆（Fail-Closed）**：`pg_adapter.check_config()` 強制要求 `WORKBENCH_STORAGE_BACKEND=postgres`、`WORKBENCH_PRIVATE_AUTH=true`、`WORKBENCH_AUTH_PROVIDER=supabase`、`WORKBENCH_SESSION_SECRET >= 32` 字元、`sslmode=verify-full`、且禁止出現 `WORKBENCH_TEST_OTP_SINK` / `WORKBENCH_FIXED_OTP`；未滿足即拒絕啟動或回傳 `503`，絕不退回 SQLite。

---

## 三、現行正式站儲存方式、雲端設定與實際成本核實

- **現行正式站（V2.3.4）**：Render Free（`srv-dcfnkrl6e07s73de75kg`）使用暫存磁碟 SQLite（`data/workspaces/<ws_id>.db`），休眠重啟會重置，需依賴 JSON 備份與瀏覽器快照。
- **V2.4.0 目標架構（Raspberry-free，零額外硬件）**：
  - **Render Free Web Service**（原網址不變，**\$0 / 月**）+ **Render Secret Files**（免費掛載 `/etc/secrets/prod-ca-2021.crt` 以滿足 `sslmode=verify-full`）
  - **Supabase Free**（全新獨立正式專案，500 MB PostgreSQL + 50k MAU，**\$0 / 月**；每週至少訪問一次即可防止 7 日無流量暫停）
  - **總估計月費**：**\$0 / 月**（不升級收費方案、不開通付費 API）。
- **正式電郵 OTP 限制核實**：Supabase Free 內置 SMTP 為 **每小時最多 2 封（全專案共用）且僅限專案團隊成員電郵**（另有 60 秒單用戶冷卻；已改接 Gmail 自訂 SMTP 則不受 2 封/小時限制）；應用層為 15 分鐘 5 次（`HTTP 429` + 保留既有 **8 位碼**直接輸入，本機 `local_test` 相容 6 位）、單碼 300 秒有效、Session 維持 14 日絕對 / 12 小時閒置。
- **零遺失回滾復原方案**：Render 程式回滾至 V2.3.4 **不會刪除 Supabase PostgreSQL 資料**；回滾前可直接於站內匯出 JSON／加密備份，即使已緊急回滾亦可執行 [export_pg_owner_backup.py](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/scripts/export_pg_owner_backup.py) 唯讀提取 V2.4.0 期間全部新增交易還原至 V2.3.4，絕不遺失任何一筆單（詳見 [LAUNCH_PLAN_V2.4.0.md](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/LAUNCH_PLAN_V2.4.0.md)）。
- **完整環境變數對照**：見 [.env.v2.4.example](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/.env.v2.4.example) 與 [LAUNCH_PLAN_V2.4.0.md](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/LAUNCH_PLAN_V2.4.0.md)。

---

## 四、如實標示的尚未測試項目（須於正式切換當刻覆核）

以下項目因嚴守「未授權不觸碰正式環境」而尚未實測，屬上線切換後 5 分鐘內的必檢煙霧測試（Smoke Test）：
1. **正式 Supabase 專案遠端 TLS 連線**（`sslmode=verify-full` 搭配 Render `/etc/secrets/prod-ca-2021.crt`）。
2. **正式 Supabase Auth 真實電郵 OTP 收發**（確認 Render → Supabase `/auth/v1/otp` 及 `/auth/v1/verify` 成功）。
3. **Render Free 實機冷啟動與 `V2.4.0` 上線後 `/api/health` 核對**。

---

## 五、放行條件（NO-GO → GO 的最後待辦）

在完成以下 Render 核對並回覆明確授權前，維持 **HOLD（不合併 `main`、不推送、不部署）**：

1. **~~備份現行 V2.3.4 資料~~（已完成，用戶確認）**：已匯出版本化 JSON 備份，請妥善保留原檔以備上線後非破壞合併。
2. **~~初始化正式 Supabase Oregon 專案與 SMTP~~（已完成，用戶確認）**：`LOGIN_ACTIVE`、`SMTP_OK` 及正式電郵成功收到 **8 位 OTP**。
3. **配置並核對 Render Free 環境變數與 Secret File**：於 Render Dashboard 上傳 `prod-ca-2021.crt` 至 Secret Files（`/etc/secrets/prod-ca-2021.crt`），並依 [.env.v2.4.example](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/.env.v2.4.example) 填入／核對所有正式環境變數（確認未設置 `WORKBENCH_TEST_OTP_SINK`、`WORKBENCH_FIXED_OTP`）。
4. **發出明確上線授權**：回覆「**批准合併 main 並部署 Options Workbench V2.4.0**」；屆時再合併、推送、部署，並於正式站執行 `/api/health`、8 位 OTP 登入、非破壞合併與首份 `.wbenc.json` 加密備份煙霧測試；如遇任何異常，30 秒內即可一鍵回滾至 V2.3.4（Deploy `dep-dckrnul9fdbs73av55rg` / Commit `f424942`）。
