# Lawrence 期權策略工作台 V2（本機獨立原型）

> **獨立原型聲明**：本專案位於獨立目錄，未接入任何現有遠端原版，亦不修改 AlphaLens、雙週基本面、每日 VCP 系統或全域 Antigravity 設定。所有功能僅供個人記錄、研究與模擬，**絕不落真倉、不自動行使、不連券商下單、不索取密碼或金鑰**，離線即可完整運作。

## 啟動方式

```bash
cd /Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2
./run.sh
```

預設監聽 `http://127.0.0.1:8765`（可透過 `PORT=8765 ./run.sh` 調整），支援 Mac（1440px）及 iPhone（390px，無須橫向捲動即可看清收付方向）。

## 重跑全套驗收測試（T01–T17、S01–S14 及進階邊界測試）

```bash
cd /Users/lawrencechung/.gemini/antigravity/scratch/options-workbench-v2
./.venv/bin/python -m unittest discover -s tests -v
```

## 核心架構

- **後端**：FastAPI + SQLite（正規化事件帳本：`accounts`, `capital_pools`, `trades`, `contract_legs`, `orders`, `executions`, `position_lots`, `lot_matches`, `cash_ledger`, `settlement_events`, `quotes`, `import_batches`, `reconciliations`, `rule_cards`, `reviews`），全部金額以 `Decimal` 精準計算，費用分攤至分、尾差歸最後一筆。
- **前端**：原生 HTML5 / CSS3 / ES Modules（無需外部 CDN 或 Node 編譯，離線可用），附互動可拖動到期損益 Canvas 圖、截圖本機遮罩預覽及簡易／教學模式切換。
- **資料隔離與安全**：`DEMO`、`PAPER`、`LIVE` 帳戶完全隔離；舊表懶人／進階各 US$100,000 僅標作可改示範範本，不預填真倉；CSV 匯出防試算表公式注入；JSON 還原前自動於 `backups/` 建立 SQLite 還原點。
