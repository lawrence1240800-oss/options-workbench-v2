# Options Workbench V2.4.0 — DECISIONS.md（技術決策與教學紀錄）

> 本文件記錄本專案的關鍵工程決策（ADR），並以淺白實用的方式保留**技術教學紀錄**，幫助 Lawrence 理解每個架構選擇背後的「為什麼」與風險取捨。

---

## ADR-001：為何桌面端用 SSE，而手機跨網絡暫時通道改用 HTTP 長輪詢（Long Polling）？
- **決策**：Mac 本機測試端經 `/events`（SSE）接收即時更新；iPhone 經 Cloudflare Quick Tunnel 時改由後端內層訂閱 SSE，外層對手機提供單次 JSON 回應的 `/next` HTTP 長輪詢。
- **技術教學（為什麼這樣設計）**：
  - **SSE（Server-Sent Events）** 是一條長開不斷的單向 HTTP 串流，本機或穩定伺服器下延遲極低（實測 `~190–229 ms`）。
  - 但 **Cloudflare Quick Tunnel 及流動網絡電訊商代理（Carrier NAT / Proxy）** 經常會緩衝或中斷未結束的長連線串流，導致手機收不到事件或卡死。
  - **短時長輪詢（每次最長等 6 秒就回傳 JSON，有事件立即回傳）** 對流動網絡與穿透代理的兼容性高得多，同時由 Mac 上獨立的受控 worker 維持真正資料庫連線，手機既拿到 < 3 秒的即時性（實測本機回環 `~193–197 ms`），又不必直接暴露資料庫或 SSE 連線。

---

## ADR-002：為何採用 `FORCE ROW LEVEL SECURITY` + 單請求交易邊界 + Advisory Lock？
- **決策**：PostgreSQL 全部 24 張資料表同時啟用 `ENABLE ROW LEVEL SECURITY` 與 `FORCE ROW LEVEL SECURITY`；每個 HTTP 請求由 `PgUnit` 統一控制單一 `COMMIT`/`ROLLBACK`，並在讀寫前取得 `pg_advisory_xact_lock('owner:' || user_id)`（讀取可用共享鎖 `shared`，寫入與登出用獨佔鎖）。
- **技術教學（為什麼這樣設計）**：
  - **Forced RLS 的意義**：就算應用程式某段 SQL 忘記寫 `WHERE owner_user_id = ...`，資料庫引擎層級也會硬性攔截，確保用戶 A 絕對讀不到用戶 B 的持倉（縱深防禦）。
  - **Advisory Lock（交易級諮詢鎖）**：當電腦與手機在同一毫秒對同一張 XSP Iron Condor 按平倉或同步寫入時，獨佔鎖會將同一個用戶的寫入排成安全順序，配合 `expected_ledger_version` 樂觀鎖與 `X-Idempotency-Key` 冪等鍵，徹底杜絕「雙擊變兩筆」或「兩部機互相覆蓋」。
  - **psycopg3 Pipeline（`backend/trade_io.py`）**：連 Supabase 遠端 Transaction Pooler 時，若一次平倉要來回 10 次 SQL round-trip，每次 40ms 就會拖慢 400ms；Pipeline 把多條查詢打包在同一網絡往返批次送出，既維持嚴格的鎖內最新數據，又把延遲大幅壓低。

---

## ADR-003：為何 iPhone 黑畫面重開 QR 只包含根網域（`https://<host>/`），嚴禁夾帶配對碼或 Token？
- **決策**：`qa/bridge.py` 產生的 `restore_url` 只輸出 `self.origins[1] + '/'`，且 `qa/qr.js` 嚴格檢查 `restore=true` 時 `u.hash === ''` 及必須為 `https://*.trycloudflare.com/`。
- **技術教學（為什麼這樣設計）**：
  - 第一次配對成功後，Safari 已經持有 `__Host-` 前綴的 `HttpOnly; Secure; SameSite=Strict` Session Cookie（JavaScript 讀不到、不會跨網域傳送）。
  - 若重開 QR 夾帶 Token 或邀請碼，萬一畫面被旁人掃到就能劫持工作階段；改為**純根網址**後，只有「原本已經完成配對的同一台 iPhone、同一個 Safari 設定檔」掃碼開新分頁時會自動帶上原有 Cookie 恢復同步，任何未配對的新手機或新瀏覽器掃同一個 QR 只會收到 `401 Unauthorized`，安全風險為零。

---

## ADR-004：為何資料庫清理 SQL 一律用 `RESTRICT` 而禁止使用 `CASCADE`？
- **決策**：`Cleanup.sql.txt` 採用 `DROP TABLE ... RESTRICT` 與 `DROP SCHEMA ... RESTRICT`，並先核對物件註解標記（`obj_description` / `shobj_description`）與角色權限特徵才執行移除。
- **技術教學（為什麼這樣設計）**：
  - `DROP ... CASCADE` 非常危險——只要有任何外鍵、View 或物件意外依賴到它，PostgreSQL 會無聲把關聯物件全部連根拔起。
  - `RESTRICT` 加上嚴格的 `marker` 標記比對，代表「只要結構有一丁點不符合預期，寧可停止並撤銷登入權限（`NOLOGIN`），也絕不誤刪任何正式或未知資料」。

---

## ADR-005：為何不直接把 `WB-Step16C3` 覆蓋進 `options-workbench-v2`？
- **決策**：在 Batch 1 先保留原工作樹（`b24cc52`）與 `WB-Step16C3` 各自獨立，透過 `scripts/run_qa_batch.py --diff-16c3` 精準盤點差異，排入 Batch 2 逐項審核合併。
- **技術教學（為什麼這樣設計）**：
  - 審核程式碼時發現 16C3 的 `backend/pg_adapter.py:173` 刻意加上 `raw.begin_15e()`，用來強制保證 QA 套件只能跑在 15E/16C 測試殼內、不會誤觸正式 schema。
  - 如果直接整包覆蓋進主專案，日常運行反而會因找不到 `begin_15e()` 而啟動失敗。先做靜態差異稽核、再有計劃地把強化邏輯（`trade_io.py`、`merge_history.py`、`magic_link.py`、CTE snapshot）乾淨合回主專案，是最穩健的工程做法。

---

## ADR-006：為何把重複檢查寫成普通 Python 腳本（`scripts/run_qa_batch.py`）而非每次交給 AI 逐條執行？
- **決策**：建立單一無外部依賴的 `scripts/run_qa_batch.py`，統一負責埠號與 `/tmp` 清理稽核、97 項回歸測試、SHA-256 校驗、安全規則靜態掃描與檔案差異報表。
- **技術教學（為什麼這樣設計）**：
  - AI 擅長做架構分析、定位複雜 Bug 與撰寫新邏輯；重複性的「查埠、跑測試、算 SHA-256、比對檔案清單」交給確定性的普通程式執行，只需 1.5 秒、零幻覺、結果 100% 可重現，並大幅節省 AI Token 與等待時間。

---

## ADR-007：Batch 2 泛化 `pg_adapter.py`、升級 AES-256-GCM 加密備份與原子歷史遷移（教學紀錄）
- **決策**：
  1. 在 `backend/pg_adapter.py` 的 `transaction()` 中保留 `if hasattr(raw, 'begin_15e'): raw.begin_15e()`（相容 QA 測試殼），同時對一般 PostgreSQL / Supabase 連線實作 `_begin_standard_rls_tx(raw)`。
  2. 加密備份正式升級至 v2 **AES-256-GCM（PBKDF2 600,000 次迭代 + Header AAD 驗證）**，同時保留 v1 唯讀解密相容，確保舊備份永遠可讀。
  3. 歷史合併統一經由 `backend/merge_history.py` 執行，於單一交易內核對 4 項會計不變量（餘量、現金流、平倉配對量、費用分攤），任一項不符立即整批 `ROLLBACK`。
- **技術教學（為什麼這樣設計）**：
  - **為何 Transaction Pooler 下每筆交易開頭都要重置 `app.*` GUC**：連線池會把同一條底層 PostgreSQL 連線輪流借給不同請求。如果前一個請求遺留了 `app.current_user_id` 或 `search_path`，就會出現跨用戶洩漏風險。使用 `SET LOCAL` 與在交易起點主動清空 5 個 `app.*` 變數並驗證 `NOT (rolsuper OR rolbypassrls)`，就能保證「每條連線借出來都是乾淨且受 RLS 鎖死的」。
  - **為何 AES-256-GCM 加上 Header AAD 比單純加密內容更安全**：AAD（Additional Authenticated Data）會把備份檔頭（版本號、迭代次數、鹽值、時間戳）一併納入認證標籤計算；哪怕攻擊者沒有動密文、只改了檔頭任一個字元，解密也會直接拋出 `PermissionError` 拒絕載入。
  - **為何歷史匯入一定要「先驗不變量再提交」**：期權帳本最怕匯入半套資料（例如有交易紀錄卻少了手續費或平倉配對），導致長期損益與資金池永遠對不上。用 `SAVEPOINT`／交易回滾把 4 條會計等式綁死，就能做到「要麼帳目 100% 吻合一次成功，要麼 0 筆寫入完全不污染」。

---

## ADR-008：為何用獨立非敏感遮罩層 + 單調 `visibilityEpoch` 取代 `document.body.style.visibility='hidden'`？（教學紀錄）
- **決策**：移除直接隱藏整個 `document.body` 的做法，改為用 CSS 類別 `body.wb-privacy-concealed` 單獨隱藏私人介面容器（`.app-shell`、`.mobile-bottom-nav`、`#modalBackdrop`、`#toast`），並於外層顯示零敏感資料的 `#v24PrivacyShield`；同時於每次 `pagehide` 與每次恢復嘗試遞增 `visibilityEpoch`。
- **技術教學（為什麼這樣設計）**：
  - **解耦「隱藏私人資料」與「顯示錯誤重試按鈕」**：若直接把 `document.body` 設為 `hidden`，一旦伺服器暫時回傳 `503` 或手機暫時離線，連重試按鈕本身都被藏起來，用戶只能看到死黑／死白畫面。把遮罩層獨立在私人容器之外，就能在「私人帳本 100% 不可見」的同時，仍安全提供「重試恢復」或「切回訪客示範」按鈕。
  - **為何單調遞增 `visibilityEpoch` 能根治非同步競態（Race Condition）**：瀏覽器網絡請求是異步的——第 1 次回到頁面發出的 `/api/auth/status` 可能在 500ms 後才回來，但用戶在 200ms 時已經再次切換離開（觸發第 2 次 `pagehide`）。每次離開或返回都把 `visibilityEpoch` 加 1，請求回來時只要發現「自己出發時的世代編號 ≠ 目前最新世代編號」或頁面正處於隱藏狀態，就立刻丟棄結果、絕不解鎖畫面，從根源杜絕舊回應掀開私隱遮罩。

---

## ADR-009：為何主程式同步引擎內建「SSE → HTTP 輪詢自動降級」與「免 SQL 一鍵真機啟動器」？（教學紀錄）
- **決策**：
  1. 在 `frontend/js/v24_cloud.js` 加入連續 SSE 失敗計數（`sseConsecutiveFailures >= 2`），自動平滑降級為 2.2 秒 HTTP 輪詢（狀態燈顯示 `·輪詢` 並保持綠燈與操作按鈕可用）。
  2. 以 `scripts/Start-Real-iPhone-V24.command` 取代獨立舊測試頁，直接把完整主程式（含 ADR-008 私隱遮罩）掛載至本機臨時 PostgreSQL 16，僅於本人確認 `YES TUNNEL` 後才開短期 Quick Tunnel。
- **技術教學（為什麼這樣設計）**：
  - **優雅降級（Graceful Degradation）**：桌面 Wi-Fi 與 Render 直連環境享受低延遲 SSE（~200ms），但 iPhone 流動網絡代理或臨時穿透通道經常截斷長連線串流。如果前端死纏爛打重連 SSE，介面就會不斷「已同步 ↔ 離線」閃爍甚至鎖死記帳按鈕；連續失敗兩次後自動改走短連線 HTTP 輪詢，既維持 3 秒內跨裝置同步，又令按鈕始終穩定可按。
  - **驗收必須測「將來真正每日使用的程式」**：獨立小測試頁只驗網絡管道，驗唔到完整工作台的私隱遮罩、表單與真實平倉流；一鍵啟動完整主程式並內置臨時 PostgreSQL，令 Lawrence 唔使貼任何 SQL，一次過驗晒正式上線前的真實手感。

---

## ADR-010：為何區分「申請限流（429）」與「驗證已有 OTP」，並由前端提供防連點倒數？（教學紀錄）
- **決策**：保留原有安全限制（邀請制 403、15 分鐘最多申請 5 次、單碼 5 分鐘有效且最多錯 5 次），把申請頻率上限改為明確回傳 `HTTP 429` + `Retry-After` + `can_enter_existing_otp: true`，前端同時提供「已有驗證碼，直接輸入」入口、429 自動展開輸入框與防重複點擊倒數。
- **技術教學（為什麼這樣設計）**：
  - **「發送頻率限制」同「驗證現有挑戰碼」係兩條獨立安全閘口**：限制申請次數是為了防止濫發電郵或刷額度（Supabase 免費版每小時限 2 封），但如果用戶手上已經有一組尚未過期、未用過的 6 位驗證碼，封鎖佢輸入反而會令正常用戶被鎖喺門外。將申請（`request-otp` 429）同驗證（`verify-otp` 繼續執行原本嚴格的 TTL + 5 次錯碼上限）解耦，既唔降低一絲安全性，又徹底解決手機網絡延遲時多撳兩下就被鎖死嘅問題。

---

## ADR-011：為何最小權限 PostgreSQL 角色禁用 `DELETE`，而改以「軟作廢（Soft-Void）＋唯讀復原匯出」保障帳目與回滾零遺失？（教學紀錄）
- **決策**：
  1. 應用角色 `wb_app_user` 在 PostgreSQL 僅獲授 `SELECT, INSERT, UPDATE`（**零 `DELETE` / `TRUNCATE` / `CREATE`**）；在 PostgreSQL 模式下，匯入批次撤銷（`rollback_import_batch`）與成交沖銷（`reverse_execution`）改採純 `UPDATE` 軟作廢（`lot_matches` 歸零並寫入 `voided` 審計標記、`cash_ledger.is_void=1`、`position_lots.status='VOID'`、`executions.is_void=1`、`trades.status='VOID'`），重匯同一 CSV 時由 `open_trade` 自動將軟作廢交易翻回 `OPEN`；而 SQLite 專用的 `/api/backup` 與破壞性 `/api/restore/json/commit` 則在 PostgreSQL 模式直接回傳 `HTTP 409`。
  2. 針對 Render 反向代理終止 TLS 的特性，調整 `postgres_request_unit` 改用 `_is_https_request()` 識別 `X-Forwarded-Proto: https` 並放行容器內部 `/api/health` 探針，同時於 `render.yaml` 啟用 `--proxy-headers --forwarded-allow-ips='*'`，避免正式上線後所有 `/api/*` 被誤判為 HTTP 而回傳 `403`。
  3. 提供唯讀災難復原工具 `scripts/export_pg_owner_backup.py`（`SET TRANSACTION READ ONLY` + Forced RLS），確保即使 Render 已緊急回滾至 V2.3.4，仍可隨時將 V2.4.0 PostgreSQL 期間新增的交易原封不動匯出並還原。
- **技術教學（為什麼這樣設計）**：
  - **為何財務帳本寧可「軟作廢」也不開放 `DELETE`**：資料庫層級直接收回 `DELETE` 權限後，就算未來有任何程式 Bug 或錯誤呼叫，也絕對不可能硬刪歷史成交或整個帳本。但上線前實測揭露原本的「匯入撤銷」與「平倉沖銷」還留有 SQLite 時代的 `DELETE FROM`，若未改為純 `UPDATE` 軟作廢，在正式最小權限角色上就會直接報 `permission denied`。
  - **為何反向代理下必須留意 `request.url.scheme`**：在 Render／Cloudflare／Nginx 架構下，瀏覽器與邊緣節點之間是 HTTPS，但邊緣節點轉發給容器內 uvicorn 時是內部 HTTP（並附上 `X-Forwarded-Proto: https`）。如果在中繼層硬查 `request.url.scheme != 'https'`，本機測試永遠不會觸發，一上正式 Render 就會連健康檢查 `/api/health` 都 `403` 失敗——這正是上線前嚴格模擬 `RENDER=true` 審核的價值所在。

---

## ADR-012：為何將正式初始化拆分為「`NOLOGIN` 零密碼建表」與「單一交易 `psql \password` SCRAM-SHA-256 啟用」？（教學紀錄）
- **決策**：
  1. [01_PRODUCTION_INIT.sql](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/migrations/prod/01_PRODUCTION_INIT.sql) 完全移除 `v_app_pw` 與任何密碼處理，建立 `wb_app_user NOLOGIN`（最小權限 + 24 表強制 RLS）。
  2. 提供 Mac 一鍵工具 [03_SET_PASSWORD_AND_VERIFY.command](file:///Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2/migrations/prod/03_SET_PASSWORD_AND_VERIFY.command)，以 `psql \password wb_app_user`（終端機隱藏輸入 + 客戶端 SCRAM-SHA-256 雜湊）與 `ALTER ROLE wb_app_user LOGIN` 包在同一交易內提交，並強制 `sslmode=verify-full` 實測登入；全程零密碼寫入 SQL、檔案、Git、命令列、日誌或剪貼板。
- **技術教學（為什麼這樣設計）**：
  - **消除「貼上 SQL 歷史記錄」與「明文密碼殘留」風險**：Supabase SQL Editor 會保留查詢歷史紀錄；如果在 SQL 編輯器內填過明文密碼，即使之後刪掉也可能留存在瀏覽器或伺服器語句日誌。改用 `NOLOGIN` 初始化＋本機 `psql \password` 後，密碼先在你的 Mac 記憶體內以 **SCRAM-SHA-256** 計算出不可逆驗證值（verifier）才經 `sslmode=verify-full` TLS 傳送，連資料庫伺服器日誌都不會看到明文密碼。
  - **為何設密與啟用 `LOGIN` 必須在同一交易**：若分兩步做，萬一設密中途取消或兩次輸入不一致，角色可能處於半啟用或無密碼狀態；放入單一 `BEGIN; ... \password ... ALTER ROLE wb_app_user LOGIN; COMMIT;` 並配合 `ON_ERROR_STOP=1`，任何錯誤或 `Ctrl+C` 都會由 PostgreSQL 自動回滾，確保角色安全維持 `NOLOGIN`。
