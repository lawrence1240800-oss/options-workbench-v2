# Options Workbench V2.4.0 — PROGRESS.md

> 記錄每個開發／QA 批次的實測狀態、客觀數據與待辦項目。所有標記 `PASS` 的項目均具備實際執行記錄；未執行項目一律標記 `NOT TESTED` 或 `PENDING`。

---

## 里程碑總覽

| 階段 | 日期 | 狀態 | 摘要與證據 |
| --- | --- | --- | --- |
| **V2.3.4 正式版上線** | 2026-12-21 | **DONE** | Render 免費版穩定運行，91 項回歸測試通過，凍結功能作為安全基線 |
| **V2.3.5-rc (R6 + R7)** | 2026-12-21 | **DONE** | 分支 `feat/v2.3.5-r6-r7` (`1017e00`)，修正 OCR 暫停草稿鎖定與瀏覽器半還原（93 tests） |
| **V2.4.0 基礎開發** | 2026-12-21 | **DONE** | 分支 `feat/v2.4.0-cloud-sync-assisted-entry` (`b24cc52`)，97/97 測試通過，打包 `WB-b24cc52.zip` |
| **Step 12B 本機接收模擬** | 2026-12-23 | **PASS** | `STEP12B_READY`，瀏覽器視覺核實「本機接收測試通過」、PostgreSQL 已連接、`/auth/callback` HTTP 200、真實電郵 0 封 |
| **Step 13A 離線預檢** | 2026-12-23 | **PASS** | `STEP13_PREFLIGHT_PASS • real emails 0`（24 RLS tables、單次申請、跨瀏覽器與重播拒絕全通過） |
| **Step 14C–16B3（用戶端 QA 演練）** | 2026-12-24 ~ 26 | **DONE** | 14C 隔離 QA 專案建立完成；16B3 已實機通過並清理 |
| **Step 16C2（跨網絡中斷）** | 2026-12-26 | **INCOMPLETE** | 前景 10/10 通過，建立 WAKE 後停在 `WAIT_PHONE_11`（iPhone Safari 黑畫面）；後續建立 SQL 出現 `16C_STOP_TIME_OR_FORMAT` |
| **Batch 1：接手 16C3 + 批次自主化** | 2026-12-27 | **PASS (本機 + 雲端清理)** | `16C_LOCAL_OK` + Lawrence 實測 14C 雲端 `16C_CLEAN`（解除雲端阻塞） |
| **Batch 2：強化模組整合 + 104 項測試** | 2026-12-27 | **PASS** | 合併 16 個 16C3 強化模組與 24 表 RLS 遷移、泛化 `pg_adapter.py`、全套 **104 / 104 PASS** (`bfec9b4`) |
| **Batch 3：`v24_cloud` 修復 + 真 PG 3 工作階段 E2E** | 2026-12-27 | **PASS** | 修復 3 項畫面隱藏/恢復漏洞；真 PG 16 + 4 Chrome E2E **14 / 14 PASS** + 單元 **105 / 105 PASS** (`e3d06d5`) |
| **Batch 4：一鍵真機包 + SSE 輪詢降級 + 上線準備** | 2026-12-27 | **PASS** | 實測正式站 V2.3.4 完好；真 PG E2E **17 / 17** + 單元 **105 / 105** + 一鍵真機啟動器自檢 PASS；完成 `LAUNCH_PLAN_V2.4.0.md` (`5717deb`) |
| **Batch 4.1：修復 iPhone OTP 登入與限流輸入流** | 2026-12-27 | **PASS** | 加入「已有驗證碼」入口、`429` 自動展開輸入框、有效期/重發倒數與防連點；單元 **106 / 106** + 真 PG E2E **18 / 18** + 一鍵真機自檢 PASS (`a58e3eb`) |
| **Batch 5：最終回歸、功能凍結與 GO / NO-GO** | 2026-12-27 | **CONDITIONAL GO** | 實體 iPhone 真機通過；最終回歸 **125 / 125 PASS**；核實正式站 V2.3.4 完好；校正 `.env.v2.4.example` CA 路徑；凍結功能並提交 `GO_NOGO_REPORT_V2.4.0.md` (`c426636`) |
| **Batch 5.1：最終上線前最小權限與升級審核** | 2026-12-27 | **PASS (CONDITIONAL GO)** | 真 PG 16 最小權限 `wb_app_user` 全帳務／16 Sequence／24 Forced RLS／匯入撤銷／V2.3.4→V2.4.0 升級分毫不差／回滾零遺失復原 **`10 / 10 PASS`**；修復 Render 反代 `403` 與 NO-DELETE 軟作廢等 5 項隱患；全套 **`137 / 137 PASS`** (`70a526c`) |
| **Batch 5.2：正式 Production SQL 初始化包與本機演練** | 2026-12-27 | **PASS** | 產出獨立正式檔 `migrations/prod/01_PRODUCTION_INIT.sql` 與純唯讀 `02_PRODUCTION_VERIFY.sql` (`879a350`) |
| **Batch 4.1：零明文密碼 `NOLOGIN` + Mac `psql \password` SCRAM-SHA-256 一鍵啟用工具** | 2026-12-27 | **PASS (READY FOR PROD)** | 移除 `v_app_pw` 及一切明文密碼；初始化建 `wb_app_user NOLOGIN`；新增 `03_SET_PASSWORD_AND_VERIFY.command`（單一交易 `psql \password` + SCRAM-SHA-256 + `LOGIN` + `sslmode=verify-full` 核實）；全新本機 TLS PostgreSQL 16 + 真 PTY 演練 **`8 / 8 PASS`**（含錯碼回滾、Ctrl+C 回滾與實連 `verify-full`）+ 單元 **`109 / 109 PASS`** |

---

## Batch 1 詳細紀錄（2026-12-27）

### 已完成
1. **上輪 QA 清理狀態核對**：
   - **Mac 本機埠**：`3000`、`8000`、`8080`、`8765`、`18765`、`5432` 全部確認 `FREE`（無殘留監聽）。
   - **Mac `/private/tmp` 殘留稽核**：檢出 11 個舊輪暫存目錄（6 個 `wb-step13.*`、3 個 `wb-step14d.*`、1 個 `wb-step16b.*`、1 個 `wb-step16c.LyIoQyOe`），合共約 `3,147.0 MB`（3.15 GB）；其內部 `tmp/` 測試資料庫均已清空（0 項），僅剩快取工具鏈。本次新建之 `wb-step16c.ztailzQ9` 已於自檢結束時自動刪除。
   - **Supabase 14C QA 雲端清理狀態**：Lawrence 先以唯讀 `Check-16C-Status.sql.txt` 測得 `16C_CHECK_REMAINS`，隨即於同一 14C QA 專案新空白查詢執行上輪專屬清理 SQL，實測確認回傳 **`16C_CLEAN`**（2026-12-27 關閉 `BUG-16C-02`）。
2. **Step 16C3 完整性與靜態安全審核**：
   - 全部 52 個檔案與 `CHECKS.txt` SHA-256 100% 吻合，無多餘檔案。
   - 審核 `qa/check16c.py`、`qa/bridge.py`、`qa/panel.js`、`qa/panel.html`、`qa/panel.css`、`qa/qr.js`：確認 6 項安全規則（重開 QR 僅含根網域無 Token、`qr.js` 拒絕 hash/非 HTTPS、CSP 標頭、未配對 401、24 表強制 RLS、`Cleanup.sql` 禁用 `CASCADE`）全部通過。
3. **Step 16C3 Mac 本機自檢（`/bin/zsh -f ./Start-16C3.command </dev/null`）**：
   - **最終代號**：**`16C_LOCAL_OK`**（exit code `0`，未連 Supabase、未開通道、未改剪貼板）。
   - **實測數據**：
     - `PASS • uv 0.13.15 (arm64) SHA-256`、`CPython 3.12.16` + 33 鎖版套件全數相容
     - `PASS • PostgreSQL 160002 · 14C · 24/24 RLS · wb_app_user NOLOGIN`
     - `16C_LOOPBACK_OK wake=hide mode=simulation mac_sse=5/5 phone_long_poll=5/5 within=10/10 layout=14/14 resume=2/2 max_ms=228.9 interrupted=0 sse_get=0 poll=0`
     - `SIM_LEDGER_OK • 7 筆 · 餘 7 組 · 淨現金流 885.78 · 已實現 192.78 · 費用 24.22 · 重送零重複`
     - `SIM_LOGOUT_OK • 兩個後端舊登入均回傳 401`
     - `PASS • 本機已清除臨時角色同測試庫，14C 原表核對通過`
4. **主專案回歸測試與差異盤點**：
   - 執行 `options-workbench-v2` 現有全部測試：**`97 / 97 PASS`**（`1.495s`）。
   - 盤點主專案 (`b24cc52`) 與 16C3 差異：3 個新增後端模組（`magic_link.py`、`merge_history.py`、`trade_io.py`）、9 個修改後端模組、4 個修改前端模組，並定位到 `pg_adapter.py` 中需移除／通用化的 QA 專用鉤子 `raw.begin_15e()`。
5. **自動化與文件基礎建設**：
   - 建立 `PROJECT.md`、`PROGRESS.md`、`BUGS.md`、`DECISIONS.md`。
   - 建立可重複使用的本地自動化腳本 `scripts/run_qa_batch.py`（已實測 `--all`、`--audit-16c3`、`--diff-16c3` 全數通過）。

### 未通過 / 待確認 / 未測項目（Batch 1 結案時）
- **14C QA 專案雲端清理狀態**：已於同日由 Lawrence 清理並核實 **`16C_CLEAN`**（已解決 ✅）。
- **16C3 iPhone 流動數據實機驗收**：`NOT TESTED`（雲端前置門檻已解除，待 Lawrence 決定是否及何時進行實機測試）。

---

## Batch 2 詳細紀錄（2026-12-27）

### 已完成
1. **雲端清理結案**：記錄 Lawrence 實測 **`16C_CLEAN`**，正式關閉 `BUG-16C-02`。
2. **安全整合全部 16 個強化模組 + 24 表強制 RLS 遷移檔**（純本機 `feat/v2.4.0-cloud-sync-assisted-entry`）：
   - **後端新增（3）**：`backend/magic_link.py`（Fernet 懶載入）、`backend/merge_history.py`（原子歷史合併與帳務不變量檢查）、`backend/trade_io.py`（psycopg3 Pipeline 鎖內批次讀寫）。
   - **後端強化（9）**：`assisted.py`、`auth_cloud.py`、`capital.py`、`ledger.py`、`main.py`、`pg_adapter.py`、`review.py`、`seed.py`、`sync_dedup.py`（AES-256-GCM 600k iterations + v1 唯讀相容）。
   - **前端強化（4）**：`frontend/js/api.js`（`sessionGeneration` 防競態 + 離線寫入擋截）、`app.js`（`clearScope()` 切換徹底清 DOM）、`order_check.js`、`v24_cloud.js`（移除全域 `window.__wbLastDecryptedMig`、`pagehide` 隱藏敏感內容）。
   - **遷移檔（1）**：`migrations/001_v2_4_0_postgres_rls.sql` 升級為 24 表完整 `wb` schema + `ENABLE & FORCE ROW LEVEL SECURITY`。
3. **泛化 `backend/pg_adapter.py` 移除 QA 單一依賴（關閉 `BUG-V24-01`）**：
   - 新增 `_begin_standard_rls_tx(raw)`：於標準 PostgreSQL / Supabase 連線自動執行 `SET LOCAL search_path = pg_catalog, <schema>, pg_temp;`、`SET LOCAL row_security = on;`、`lock_timeout='15s'`、`statement_timeout='20s'`、清空 5 個 `app.*` GUC 並檢查 `NOT (rolsuper OR rolbypassrls)`。
   - 保留 `if hasattr(raw, 'begin_15e'): raw.begin_15e()` 向下相容 15E/16C 測試殼。
4. **依賴與全套 104 項自動化測試**：
   - 依 `.venv` 規則安裝 `cryptography-51.0.1` 並更新 `requirements.txt`（加入 `requests`、`cryptography`、`psycopg[binary]`）。
   - 新增 `tests/test_v2_4_0_hardened_modules.py`（7 項專責測試），全套 **`104 / 104 PASS`**（`1.583s`）。

### 未測 / 待辦項目（Batch 2 結案時）
- **主專案合併後全套真 PG + 多瀏覽器 E2E**：已於 Batch 3 完成並全數通過（見下方 Batch 3）。

---

## Batch 3 詳細紀錄（2026-12-27）

### 已完成
1. **修復 `frontend/js/v24_cloud.js` 三項隱私遮罩與恢復漏洞（關閉 `BUG-V24-02`）**：
   - 於 `frontend/index.html`、`frontend/styles.css`、`frontend/js/v24_cloud.js`、`frontend/js/app.js` 實作獨立非敏感隱私遮罩層（`#v24PrivacyShield`）與 `body.wb-privacy-concealed`（隱藏 `.app-shell`、`.mobile-bottom-nav`、`#modalBackdrop`、`#toast`，絕不鎖死整個 `document.body`）。
   - 補齊 `focus`、`resume`、`pageshow`、`visibilitychange`、`online` 恢復事件，解決 `pagehide` 後僅收 `focus` 持續隱藏問題。
   - `/api/auth/status` 回傳 `503` 或離線時，保持私人帳本隱藏並顯示非敏感「重試恢復畫面 / 清除並切回訪客示範」操作介面。
   - 引入單調遞增 `visibilityEpoch` 與 `isPageReallyHidden()` 雙重檢查，徹底阻斷二次 `pagehide` 後舊同步請求錯誤解除隱藏。
2. **真本機 PostgreSQL 16 + 三工作階段（共 4 瀏覽器 Context）E2E 全數通過（`14 / 14 PASS`）**：
   - 新增可重複使用腳本 `scripts/run_batch3_pg_e2e.sh` 與 `scripts/run_batch3_pg_e2e.py`。
   - 真實啟動本機 PostgreSQL 16（`migrations/001_v2_4_0_postgres_rls.sql`，24/24 強制 RLS 表 + 最小權限 `NOBYPASSRLS` 角色 `wb_app_user`），執行真實 `backend.main:app`，驗證泛化 `pg_adapter._begin_standard_rls_tx()` 共呼叫 **130 次**（**0 次 `begin_15e`**）。
   - 實測通過 `E2E-00` 至 `E2E-13`：開倉 XSP 4 組即時 SSE 同步至模擬 iPhone（390px 無溢出）、冪等重播與 409 防重複、iPhone UI 部分平倉 1 組即時同步至桌面餘 3 組、未登入代記助手三工作階段配對批准與最小回執、真 PG 強制 RLS 跨帳戶 0 洩漏、AES-256-GCM 篡改 403 與非破壞合併、`v24_cloud.js` V1/V2/V3 三項實機 Chrome 回歸、裝置撤銷與登出 401 清 DOM、0 個未捕獲瀏覽器錯誤。
3. **單元與安全回歸測試全數通過（`105 / 105 PASS`）**：
   - 於 `tests/test_v2_4_0_hardened_modules.py` 新增 `test_v24_cloud_privacy_shield_and_recovery_guards`。
4. **交付上線前檢核表**：建立 `PRE_RELEASE_CHECKLIST.md` 並更新四份專案追蹤文件。

### 未測項目（如實標示）
- **正式 Supabase 專案實連（`sslmode=verify-full` + Render Secret Files `prod-ca-2021.crt` + 真實電郵 OTP）與 Render Free 正式切換**：`NOT TESTED`（嚴守未授權不觸碰正式環境原則，列為切換後 5 分鐘內必做煙霧測試）。

---

## Batch 5.1 詳細紀錄（2026-12-27 — 最終上線前最小權限、升級對帳與復原審核）

1. **揭露並修復 5 項正式環境關鍵隱患（`BUG-V24-05`–`BUG-V24-09`）**：
   - **`BUG-V24-05`（極重要）**：`backend/main.py` 的 `postgres_request_unit` 原本直接檢查 `request.url.scheme != 'https'`，於 Render TLS 邊緣反代與內部 `/api/health` 探針下會回傳 `403`；已改用 `_is_https_request()`（解析 `X-Forwarded-Proto: https`）並放行 `/api/health`，同步於 `render.yaml` 加入 `--proxy-headers --forwarded-allow-ips='*'`。
   - **`BUG-V24-06` / `BUG-V24-07`**：在正式無 `DELETE` 權限的 `wb_app_user` 下，原 `rollback_import_batch()` 與 `reverse_execution()` 仍含 SQLite `DELETE FROM`；已改為純 `UPDATE` 軟作廢（`lot_matches` 歸零＋審計標記、`is_void=1`、`status='VOID'`），並修復重匯 OPEN-only CSV 時由 `open_trade` 自動將軟作廢交易翻回 `OPEN`。
   - **`BUG-V24-08` / `BUG-V24-09`**：補齊 `roll` / `settle` / `reverse` / `import/batches/{id}/rollback` 的 `_require_account_access` 與 `bump_ledger_version`；對 PostgreSQL 模式呼叫 SQLite `/api/backup` 或破壞性 `/api/restore/json/commit` 強制回傳 `HTTP 409`。
2. **真本機 PostgreSQL 16 最小權限最終審核（`scripts/run_final_pg_audit.sh`，`10 / 10 PASS`）**：
   - 嚴格驗證 `wb_app_user` 對 24 張表 **0/24 `DELETE`/`TRUNCATE`**、**24/24 Forced RLS**、**16/16 Sequence 全數行使（`last_value >= 1`）**，跨用戶 API 及直接 SQL 查詢均 `0` 洩漏。
   - 實測通過全部帳務操作（開戶、券商指標、存取款、資金池、開倉、部分平倉、沖銷 CLOSE/OPEN、Roll、Settle、報價衝突更新、規則卡、覆盤、對帳、CSV 匯入→無 DELETE 撤銷→重匯、AI 代記、加密備份篡改驗證）。
   - **V2.3.4 模擬 JSON → V2.4.0 PostgreSQL 升級 100% 精確對帳**：2 筆交易（XSP IC 4→3 組、SPY BP 2→0 組）、帳面現金 `\$25,705.50`、交易淨現金流 `\$705.50`、已實現淨盈虧 `\$271.88`、總費用 `\$12.50`、持倉預留 `\$1,500.00`、覆盤與資金池分毫不差，重複合併新增 `0` 筆。
   - **回滾零遺失資料庫復原實測**：新增 `scripts/export_pg_owner_backup.py`（`SET TRANSACTION READ ONLY` + Forced RLS），實測於升級後新增 1 筆 QQQ 交易（現金升至 `\$25,814.20`），直接由 PostgreSQL 唯讀匯出並成功還原至 V2.3.4 SQLite，3 筆交易與餘額分毫不差。
3. **全套回歸再次驗證（`137 / 137 PASS`）**：`108 / 108` 單元測試（`1.73s`）+ `18 / 18` 真 PG Chrome E2E + `10 / 10` 真 PG 最小權限與升級審核 + `1 / 1` 一鍵真機啟動器自檢。

---

## Batch 5 詳細紀錄（2026-12-27 — 功能凍結）

1. **實體 iPhone 真機驗收結案**：Lawrence 回報以完整 V2.4.0 主程式進行的 iPhone 測試成功（關閉 `BUG-16C-01`）。
2. **最終完整回歸測試全數通過（`125 / 125 PASS`）**：
   - `scripts/run_qa_batch.py --all`：**`106 / 106 PASS`**（`1.68s`），`0` 密鑰入庫，本機埠全部空閒。
   - `scripts/run_batch3_pg_e2e.sh`：**`18 / 18 PASS`**（真 PostgreSQL 16 + 192 次泛化 `_begin_standard_rls_tx`、0 次 `begin_15e`）。
   - `scripts/Start-Real-iPhone-V24.command --self-test`：**`1 / 1 PASS`**。
3. **現行正式站與部署設定核實**：
   - 再次唯讀核實 `https://options-workbench-v2.onrender.com/` 穩定運行 **`V2.3.4`**（暫存 SQLite、`live_broker_execution=false`）。
   - 校正 `.env.v2.4.example` 與 `LAUNCH_PLAN_V2.4.0.md`：將 `DATABASE_URL` 更新為 `sslmode=verify-full&sslrootcert=/etc/secrets/prod-ca-2021.crt`（對應 `pg_adapter.check_config()` 嚴格校驗與 Render Free Secret Files）。
4. **正式凍結功能並交付最終報告**：撰寫 `GO_NOGO_REPORT_V2.4.0.md`（判定 **CONDITIONAL GO**），維持不合併 `main`、不推送、不部署、零費用。

---

## Batch 4 詳細紀錄（2026-12-27）

### 已完成
1. **唯讀核實正式站現況**：實測 `https://options-workbench-v2.onrender.com/api/health` 與 `/api/security/status`，確認線上穩定運行 **`V2.3.4`**（`status=ok`、`live_broker_execution=false`、`render_ephemeral_filesystem=true`、`backup_restore_supported=true`）。
2. **強化完整主程式真機網絡韌性（`frontend/js/v24_cloud.js`）**：
   - 新增 SSE 連續斷流偵測（`sseConsecutiveFailures >= 2`）→ 自動平滑切換至穩定 HTTP 輪詢降級模式（`·輪詢`，每 2.2 秒追補），解決實機在流動網絡或 Cloudflare Quick Tunnel 下 SSE 反覆斷開導致「未同步」閃爍與寫入按鈕遭停用的問題。
3. **建立完整主程式一鍵 iPhone 真機驗收包（免貼 SQL、預設不開外部通道）**：
   - 新增 `scripts/Start-Real-iPhone-V24.command` 與 `scripts/run_iphone_v24_acceptance.py`：直接啟動完整 `backend.main:app` + `frontend/`（含 ADR-008 `#v24PrivacyShield`），自動建立本機臨時 PostgreSQL 16（24 表強制 RLS + `wb_app_user`），僅於本人手打 `YES TUNNEL` 後才下載 SHA-256 校驗的 `cloudflared 2026.12.2` 開啟短期通道並於 Mac 顯示即時模擬 OTP。
   - 本機 `--self-test` 預檢通過（未開外部通道、自動清理臨時庫）。
4. **擴充全套本機回歸測試（全數通過）**：
   - 單元與安全回歸：**`105 / 105 PASS`**（`1.60s`）。
   - 真本機 PostgreSQL 16 + 4 Chrome Context E2E：**`17 / 17 PASS`**（168 次泛化 `_begin_standard_rls_tx`、0 次 `begin_15e`），新增通過：
     - `E2E-14 (V4)`：離線 → `pagehide` → `focus` 保持私隱遮罩並顯示離線重試 → `online` 自動恢復；
     - `E2E-15 (V5)`：SSE 遭中斷自動降級為 `·輪詢` 並於 5 秒內同步新開倉 `NVDA`（寫入按鈕保持可用）；
     - `E2E-16`：純版本化 JSON 備份匯出 + 增量非破壞合併還原演練（新增 1 筆、略過 2 筆既有紀錄）。
5. **完成完整上線準備手冊**：新增 `LAUNCH_PLAN_V2.4.0.md`（涵蓋正式站現況、Raspberry-free \$0/月成本評估、Supabase/Render 設定清單、一鍵真機操作、資料遷移與 30 秒回退方案）。
