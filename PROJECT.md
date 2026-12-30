# Options Workbench V2.4.0 — PROJECT.md

> **開發模式**：批次自主開發模式（Batch Autonomous Development）  
> **最後更新**：2026-12-27  
> **最終目標**：交付可供日常穩定使用（Mac + iPhone Safari/PWA、私人登入、雲端同步、AI 授權代記帳、嚴格防重複與帳目零差錯）的 **Options Workbench V2.4.0** 正式版。

---

## 1. 目前版本與環境總覽

| 環境 / 分支 | 版本 | 狀態 | 位置 / 參考 |
| --- | --- | --- | --- |
| **Render 正式站（Free）** | `V2.3.4` | **凍結運行中（未經授權不得改動）** | `https://options-workbench-v2.onrender.com/`（`main` @ `f424942` / Deploy `dep-dckrnul9fdbs73av55rg`） |
| **本機 Git 主工作樹** | `V2.4.0-rc (READY)` | **Batch 4.1 零明文密碼正式 SQL 初始化包 + Mac `psql \password` SCRAM-SHA-256 工具完成；待正式 Supabase 執行與上線授權** | `feat/v2.4.0-cloud-sync-assisted-entry`（純本機，未推送） |
| **R6/R7 修正分支** | `V2.3.5-rc` | 已納入 V2.4.0 基底 | `feat/v2.3.5-r6-r7` @ `1017e00` |
| **獨立 QA 驗收包（16C3）** | `V2.4.0 (16C3)` | **Mac 本機 `16C_LOCAL_OK` + 14C 雲端 `16C_CLEAN` 已確認**；待自選 iPhone 實機驗收 | `~/Desktop/WB-Step16C3`（52 檔 SHA-256 驗證通過） |

---

## 2. 核心系統架構（V2.4.0 目標態）

1. **單一金融精度計算核心（Decimal）**
   - `backend/payoff.py`、`backend/strategies.py`、`backend/money.py`、`backend/ledger.py`、`backend/capital.py`
   - 所有頁面（開倉核對、持倉管理、止賺平倉、覆盤）共用同一引擎，全面使用 `Decimal` 避免浮點取整誤差。
2. **私人認證與會話保護**
   - 邀請制電郵驗證（Supabase Auth OTP / PKCE Magic Link）、HttpOnly Session Cookie、CSRF Token、多裝置管理與強制撤銷。
   - 嚴格隔離 `DEMO`、`PAPER`、`LIVE` 帳本與不同用戶空間。
3. **雲端持久儲存與強制行級隔離（PostgreSQL + Forced RLS）**
   - 24 張核心資料表全部啟用 `ENABLE ROW LEVEL SECURITY` 與 `FORCE ROW LEVEL SECURITY`。
   - 透過單次請求交易邊界（`PgUnit`）、諮詢鎖（`pg_advisory_xact_lock`）與 psycopg3 Pipeline 批次讀寫（`backend/trade_io.py`）確保跨裝置零覆蓋與低延遲。
4. **跨裝置即時同步**
   - 桌面端使用 SSE（`/api/sync/stream`），行動端／受限通道支援安全長輪詢與焦點恢復追補（focus / pageshow / visibilitychange / 手動恢復）。
   - 目標前景同步 < 3 秒，並內建斷線／背景追補與冪等鍵防重複入帳（`X-Idempotency-Key` + 成交指紋）。
5. **AI 授權代記帳 & 加密備份遷移**
   - 短效一次性配對、單筆待確認草稿、機主在已登入裝置核對確認入帳；助手僅見回執、不可讀取歷史持倉。
   - 版本化原子歷史遷移（`backend/merge_history.py`）於寫入前核對 lot 餘量、現金流、費用分攤與 Roll 鏈完整性。

---

## 3. 絕對安全紅線（不可違反）

- **禁止未經授權部署正式站**（Render / GitHub `main` / DNS）。
- **禁止連接券商或執行真實買賣**（`live_broker_execution` 永遠為 `false`）。
- **禁止操作真倉、刪除正式資料、讀取 `.env` 或私人備份金鑰**。
- **禁止開通任何收費服務或產生額外雲端費用**。
- **禁止將模擬結果冒充實機結果**；所有未測項目須明確標示 `NOT TESTED`。

---

## 4. 可重複使用自動化工具（節省 AI Token）

本機標準稽核與回歸測試統一透過普通 Python 腳本執行，無需消耗 AI Token 重覆跑檢查：

```bash
# 1. 本機環境稽核（埠號、/tmp 殘留、Git 密鑰防護）+ 97 項回歸測試
cd /Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2
.venv/bin/python scripts/run_qa_batch.py --all

# 2. 核對 Step 16C3 完整性（52 檔 SHA-256 + 6 項安全規則）與主專案差異
.venv/bin/python scripts/run_qa_batch.py \
  --audit-16c3 /Users/lawrencechung/Desktop/WB-Step16C3 \
  --diff-16c3 /Users/lawrencechung/Desktop/WB-Step16C3

# 3. 執行真本機 PostgreSQL 16 + 四視窗 Chrome E2E（17 項：泛化 pg_adapter + V1–V5 + JSON 備份演練）
/bin/zsh -f scripts/run_batch3_pg_e2e.sh

# 4. 啟動完整 V2.4.0 主程式一鍵 iPhone 真機驗收（預檢免 SQL；需手打 YES TUNNEL 才開短期通道）
/bin/zsh -f scripts/Start-Real-iPhone-V24.command

# 5. 執行正式最小權限 PostgreSQL 16 全帳務 + 24 表 RLS + 16 Sequence + V2.3.4 升級一致審核（10 項）
/bin/zsh -f scripts/run_final_pg_audit.sh
```

---

## 5. V2.4.0 日常使用交付路線圖

- **批次 1（已完成）**：建立四份追蹤文件、建置 `scripts/run_qa_batch.py`、核對上輪 QA 清理狀態、通過 16C3 Mac 本機自檢（`16C_LOCAL_OK`）與主專案 97 項回歸測試；Lawrence 確認 14C 雲端清理完成（`16C_CLEAN`）。
- **批次 2（已完成）**：將 16C3 驗證過的 16 個核心後端／前端強化模組與 24 表強制 RLS 遷移檔完整整合進 `feat/v2.4.0-cloud-sync-assisted-entry`，泛化 `pg_adapter.py`（`_begin_standard_rls_tx()` + 保留 `begin_15e()` 相容），於 `.venv` 安裝 `cryptography` 並更新 `requirements.txt`，新增 7 項專責單元測試，全套 **104 / 104 測試 PASS**。
- **批次 4（已完成）**：唯讀核實正式站 V2.3.4 狀態；強化 `v24_cloud.js` SSE→HTTP 輪詢自動降級（解決手機流動網絡／Quick Tunnel 斷流按鈕閃爍）；擴充真 PG + 4 視窗 Chrome E2E 至 **17 / 17 PASS**（涵蓋 V4 離線恢復、V5 輪詢降級與純 JSON 備份還原演練）；建立完整主程式一鍵 iPhone 真機驗收器（`scripts/Start-Real-iPhone-V24.command`，`--self-test` PASS）與 [LAUNCH_PLAN_V2.4.0.md](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/LAUNCH_PLAN_V2.4.0.md)（Raspberry-free 免費架構、成本評估、遷移及回退手冊）。
- **批次 5（已完成 — 功能凍結）**：記錄實體 iPhone 實測通過；完成最終全套 **125 / 125** 回歸（106 單元 + 18 真 PG Chrome E2E + 1 啟動器自檢）；再次唯讀核實正式站 V2.3.4；校正 `.env.v2.4.example` 與 Render Secret Files CA 憑證路徑；完成最終 [GO_NOGO_REPORT_V2.4.0.md](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/GO_NOGO_REPORT_V2.4.0.md)（**CONDITIONAL GO**）。
- **批次 5.1（已完成 — 最終上線前審核）**：以正式最小權限角色（`wb_app_user`：無 `DELETE/TRUNCATE/CREATE`、`NOBYPASSRLS`）在真本機 PostgreSQL 16 實測全部帳務功能、16/16 Sequence、24/24 Forced RLS、匯入撤銷、沖銷、加密備份、V2.3.4→V2.4.0 升級分毫不差對帳與回滾零遺失復原（`AUDIT-01`–`AUDIT-10` 全部通過），過程中發現並修復 5 項正式環境隱患（含 Render TLS 反代 `403`、NO-DELETE 軟作廢與重匯翻回 `OPEN`），全套測試達 **`137 / 137 PASS`**。
- **正式上線切換（HOLD — 待 Lawrence 明確批准）**：完成 V2.3.4 JSON 備份與正式 Supabase / Render 環境設定並獲明確授權後，才合併 `main` 與部署。
