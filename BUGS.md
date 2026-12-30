# Options Workbench V2.4.0 — BUGS.md

> 集中追蹤所有已發現問題、風險、根因分析、修復驗證與回歸保護狀態。

---

## 進行中 / 待驗收問題（Open / Pending）

### [BUG-16C-01] iPhone Safari 背景返回後黑畫面並卡在 `WAIT_PHONE_11`
- **嚴重度**：P1（影響 iPhone 跨網絡實機驗收與日常 PWA/Safari 返回體驗）
- **來源**：Step 16C2 實機測試
- **現象**：16C2 完成前景 10/10 同步並建立 `WAKE` 後，用戶返回 Safari 見到全黑畫面，未送出第 11 版畫面回執，最終手動中斷（`16C_STOP_PHONE_Exception`）。
- **已確認的程式碼根因（部分）**：舊版 `panel.js` 在 `pagehide` 後若瀏覽器只觸發 `focus`（未觸發 `pageshow`）會停在 `WAIT_PHONE_11`；另外若舊請求懸置、DOM 捲動位置導致 `#recent` 不可見，亦會阻斷回執送出。iOS Safari 層級黑畫面本身仍須實機確認。
- **16C3 修復內容**：
  1. `qa/panel.js` 補齊 `focus` / `resume` / `pageshow` / `visibilitychange` / `online` 多重恢復監聽，並引入 `epoch` + `AbortController` 清除過期請求。
  2. 新增手動「恢復同步」按鈕（`#recover` / `#retry`）與 `scrollIntoView` 自動捲正交易列。
  3. 超過 8 秒無回執時，Mac 端顯示純根網域重開 QR（無邀請碼/Token），讓已配對 Safari 設定檔於新分頁續接同一 `HttpOnly` Cookie。
- **目前狀態**：**CLOSED / VERIFIED (2026-12-27)** — Mac 本機雙瀏覽器回歸（`16C_LOCAL_OK`）+ 完整主程式 ADR-008 私隱遮罩真 PG Chrome（`V1–V5` PASS）+ Lawrence 實體 iPhone 真機測試均已確認通過。

---

### [BUG-16C-02] 上輪 16C2 雲端 QA 測試區清理狀態待核實（已關閉 ✅）
- **嚴重度**：P0（雲端測試前置門檻）
- **現象**：16C2 中斷後曾出現 `16C_READY` 及後續建立查詢報錯 `P0001 / 16C_STOP_TIME_OR_FORMAT`；首次唯讀查詢回傳 `16C_CHECK_REMAINS` 確認仍有殘留。
- **目前狀態**：**CLOSED / VERIFIED (`16C_CLEAN`, 2026-12-27)** — Lawrence 已於同一個 14C QA 專案新空白查詢執行上輪專屬清理 SQL 並確認 SQL Results 回傳 **`16C_CLEAN`**，雲端測試前置門檻已正式解除。

---

### [BUG-V24-01] 主專案工作樹 (`b24cc52`) 與 Step 16C3 強化模組存在版本分叉（已關閉 ✅）
- **嚴重度**：P1（統一單一真相來源）
- **修復結果（Batch 2, 2026-12-27）**：已完成全部 16 個強化模組與 24 表強制 RLS 遷移檔整合；泛化 `backend/pg_adapter.py`（新增 `_begin_standard_rls_tx()` 並保留 `begin_15e()` 相容）；新增 `tests/test_v2_4_0_hardened_modules.py`，全套 **104 / 104 測試 PASS**。
- **目前狀態**：**CLOSED / VERIFIED**。

---

### [BUG-V24-02] `v24_cloud.js` 背景隱藏後 focus 無法恢復、503 永久空白與舊請求錯誤解鎖（已關閉 ✅）
- **嚴重度**：P1（影響 iOS Safari 日常返回體驗與私人資料防洩漏）
- **現象**：
  1. `pagehide` 後若只收到 `focus`（無 `pageshow`/`visibilitychange`），畫面維持隱藏。
  2. `pageshow` 時 `/api/auth/status` 回傳 `503`（或離線），因整個 `document.body` 被隱藏而陷入永久空白，無法重試。
  3. 舊同步／驗證請求在二次 `pagehide` 後返回，仍可能將畫面解除隱藏。
- **修復結果（Batch 3, 2026-12-27）**：改用 `body.wb-privacy-concealed` 隔離私人 DOM 並掛載非敏感 `#v24PrivacyShield` 安全重試層；補齊 `focus` / `resume` 恢復；以單調 `visibilityEpoch` + `isPageReallyHidden()` 攔截所有過期回應。
- **驗證方式**：真本機 PostgreSQL 16 + 真無頭 Chrome E2E `E2E-09 (V1)`、`E2E-10 (V2)`、`E2E-11 (V3)` 與 `test_v24_cloud_privacy_shield_and_recovery_guards` 全數 **PASS**。
- **目前狀態**：**CLOSED / VERIFIED**。

---

### [BUG-V24-03] 行動網絡／Quick Tunnel 丟棄 SSE 導致主程式反覆閃爍 OFFLINE 並停用寫入按鈕（已關閉 ✅）
- **嚴重度**：P1（影響實機 iPhone 透過 Cloudflare Quick Tunnel 或電訊商代理的日常操作與驗收）
- **根因**：`startSyncStream()` 原本在每次 `EventSource.onerror` 都會把狀態改為 `OFFLINE`（連帶停用 `[data-write-action="true"]`）並在 2.4 秒後重新開 SSE，遇到不支援長開 SSE 的代理會無限循環閃爍。
- **修復結果（Batch 4, 2026-12-27）**：加入 `sseConsecutiveFailures` 門檻（達 2 次即自動切換為穩定 2.2 秒 HTTP 輪詢降級模式 `·輪詢`，保持綠燈與按鈕可用，且斷線恢復後自動同步）。
- **驗證方式**：真 PG Chrome E2E `E2E-15 (V5)`（刻意阻斷 `/api/sync/stream*` 並驗證桌面新增 `NVDA` 經輪詢自動同步至模擬 iPhone）**PASS**。
- **目前狀態**：**CLOSED / VERIFIED**。

---

### [BUG-V24-04] iPhone 觸發 OTP 頻率限制或重開視窗時無法輸入已有驗證碼（已關閉 ✅）
- **嚴重度**：P1（實機 iPhone 驗收重現：Mac 控制台已有 6 位碼，但 iPhone 顯示頻率限制且無輸入框）
- **根因**：`#v24OtpStep2` 預設隱藏且僅於 `request-otp` 回傳 `200` 才顯示；發送按鈕於 OTP 模式未防連點且無冷卻倒數。
- **修復結果（2026-12-27）**：保留全部原有安全上限（15 分鐘 5 次申請、5 次驗證上限、邀請制 403）；後端對限流改回標準 `HTTP 429` + `Retry-After` + `can_enter_existing_otp: true`；前端加入「已有驗證碼，直接輸入」按鈕、`429` 自動展開輸入框、驗證碼 5 分鐘有效期與重新申請倒數、及發送／驗證防連點鎖掣。
- **驗證方式**：單元測試 `test_otp_rate_limit_429_still_allows_valid_existing_otp_and_preserves_security_limits` + 真 PG Chrome `E2E-17 (OTP-UX)` 全數 **PASS**。
- **目前狀態**：**CLOSED / VERIFIED**。

---

### [BUG-OPS-01] `/private/tmp` 遺留 11 個舊輪 QA 暫存目錄（約 3.15 GB）
- **嚴重度**：P3（僅佔磁碟空間，不影響埠號或資料安全）
- **現象**：過去手動於 Terminal 執行的 Step 13 / 14D / 16B / 16C 測試留下 11 個 `/private/tmp/wb-step*` 目錄（合共 `3,147.0 MB`），其內層 `tmp/` 資料庫皆已為空（0 個檔案）。本次 16C3 正常退出時已自動刪除 `wb-step16c.ztailzQ9`。
- **處置建議**：保留唯讀稽核狀態；經確認不需要保留舊輪除錯快取後，可在下輪一併清理釋放約 3.15 GB 空間。

---

## 已關閉 / 已驗證修復歷史（Closed）

| 編號 | 問題摘要 | 修復版本 / Commit | 驗證方式 |
| --- | --- | --- | --- |
| **BUG-01 / BUG-02** | 期權垂直價差方向與 Credit/Debit 矛盾、策略識別與止賺計算精度 | V2.1 ~ V2.3.4 (`f424942`) | 91 項單元與 E2E 測試 + 正式站實測 |
| **R1–R5** | OCR 預覽待決／駁回期間殘留舊模擬結果與順序匯入污染 | V2.3.4 (`f424942`) | `test_v2_3_3_acceptance_fixtures.py` |
| **R6** | OCR 暫停期間修改欄位導致取消後無法無損還原舊草稿 | V2.3.5-rc (`7c9a809`) | `test_r6_ocr_suspended_draft_lock.py` |
| **R7** | 瀏覽器 pageshow/autofill 半還原導致標的（NVDA）與預設腿（XSP）混合 | V2.3.5-rc (`1017e00`) | `test_r7_draft_restore_integrity.py` |
| **V24-UI-01** | `openCloseModal` 引用未定義變數 `trade`（應為 `tr.remaining_sets`） | V2.4.0 (`b24cc52`) | 雙瀏覽器本機實測平倉 1 組成功 |
| **STEP12-ENV** | Mac 無系統 Python 3.12 且 8765 忙碌導致 Step 12 啟動失敗 | Step 12B / 13 / 16C3 | `uv 0.13.15` + 隔離 `CPython 3.12.16` 驗證通過 |
| **BUG-16C-02** | 上輪 16C2 雲端 QA 測試區殘留（`16C_CHECK_REMAINS`） | 2026-12-27 | Lawrence 執行上輪專屬清理 SQL 實測回傳 `16C_CLEAN` |
| **BUG-V24-01** | 主專案與 16C3 強化模組分叉及 `pg_adapter.py` QA 鉤子 `begin_15e()` | V2.4.0 Batch 2 (`bfec9b4`) | 整合 16 檔 + 24 表 RLS 遷移 + 泛化 `_begin_standard_rls_tx()`（104/104 PASS） |
| **BUG-V24-02** | `v24_cloud.js` focus 唔恢復、503 永久隱藏、二次 `pagehide` 舊請求誤解鎖 | V2.4.0 Batch 3 (`e3d06d5`) | 獨立非敏感 `#v24PrivacyShield` + `visibilityEpoch`（真 PG Chrome V1/V2/V3 PASS + 105/105 PASS） |
| **BUG-V24-03** | 手機流動網絡／Quick Tunnel 斷開 SSE 導致主程式反覆 OFFLINE 閃爍 | V2.4.0 Batch 4 (`5717deb`) | 自動降級穩定 HTTP 輪詢（`·輪詢`），真 PG Chrome `E2E-15 (V5)` PASS |
| **BUG-V24-04** | iPhone OTP 限流或重開視窗無輸入框、未防重複發送及缺倒數 | V2.4.0 Batch 4.1 (`a58e3eb`) | `HTTP 429` +「已有驗證碼」入口 + 有效期/重發倒數 + 防連點（106 單元 + 18 真 PG E2E PASS） |
| **BUG-16C-01** | iPhone Safari 背景返回黑畫面 / 恢復停滯 | V2.4.0 Batch 3–5 | 完整主程式 ADR-008 私隱遮罩 + 輪詢降級 + Lawrence 實體 iPhone 實測通過 |
| **BUG-V24-05** | `postgres_request_unit` 硬查 `request.url.scheme != 'https'`，於 Render TLS 邊緣反代與內部 `/api/health` 會回傳 `403` | V2.4.0 Batch 5.1 | 改用 `_is_https_request()`（支援 `X-Forwarded-Proto: https`）並放行 `/api/health`、`render.yaml` 加 `--proxy-headers`（真 PG `AUDIT-10` + 單元測試 PASS） |
| **BUG-V24-06** | `rollback_import_batch` 在最小權限 `wb_app_user`（無 `DELETE`）執行 `DELETE FROM` 5 張表會報權限錯誤；重匯 OPEN-only CSV 時軟作廢交易未翻回 `OPEN` | V2.4.0 Batch 5.1 | `PgUnit` 改走純 `UPDATE` 軟作廢、`open_trade` 自動翻回 `VOID -> OPEN`（真 PG `AUDIT-06` + 單元測試 PASS） |
| **BUG-V24-07** | `reverse_execution` 沖銷 `CLOSE` 時執行 `DELETE FROM lot_matches`，最小權限 `wb_app_user` 會報權限錯誤 | V2.4.0 Batch 5.1 | `PgUnit` 改採 `UPDATE` 歸零軟作廢並寫入審計標記（真 PG `AUDIT-03` + 單元測試 PASS） |
| **BUG-V24-08** | `roll` / `settle` / `reverse` / `import/batches/{id}/rollback` 缺 `_require_account_access` 與即時 `bump_ledger_version` | V2.4.0 Batch 5.1 | 補齊權限核對與 `bump_ledger_version`（真 PG `AUDIT-03/04/06` PASS） |
| **BUG-V24-09** | `POST /api/backup` 與破壞性 `POST /api/restore/json/commit` 於 PostgreSQL 模式會誤觸 `PRAGMA` / `DELETE` | V2.4.0 Batch 5.1 | 於 PostgreSQL 模式明確回傳 `HTTP 409` 導向加密備份與非破壞合併（真 PG `AUDIT-07` PASS） |
