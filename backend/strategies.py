from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Dict, List, Optional

from .money import ZERO, d, q2

# Official Tutor Excel Grid (《期權終極指南-導師版本.xlsx》工作表1, 13 cells, D10 split into S12 & S13)
STRATEGY_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "S01",
        "excel_cell": "C3",
        "name_zh": "Long Call 買入認購",
        "name_en": "Long Call",
        "category": "上升趨勢｜快速上升／長期上升",
        "cashflow_type": "DEBIT",
        "iv_hint": "IV 低適用",
        "risk_summary": "有限風險（最大虧損為已付權利金＋費用），上行理論無上限",
        "reserve_rule": "未平倉淨支出（已付費用另列不重扣）",
        "test_ids": ["T13", "S01-OK", "S01-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "100", "ratio": "1", "multiplier": "100"}
        ],
    },
    {
        "id": "S02",
        "excel_cell": "C4",
        "name_zh": "Cash-Secured Put 現金擔保賣 Put",
        "name_en": "Cash-Secured Put",
        "category": "上升趨勢｜溫和上升／不跌穿",
        "cashflow_type": "CREDIT",
        "iv_hint": "IV 高適用",
        "risk_summary": "需核實接貨現金（行使價 × 乘數 × 張數）；跌至零最大虧損為接貨額減淨權利金。未核實現金記作 Short Put",
        "reserve_rule": "行使價 × 乘數 × 張數（接貨預留）",
        "test_ids": ["T08", "S02-OK", "S02-ERR"],
        "is_tutor_grid": True,
        "default_symbol": "NVDA",
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "ratio": "1", "multiplier": "100"}
        ],
    },
    {
        "id": "S03",
        "excel_cell": "D4",
        "name_zh": "Bull Call Spread 牛市看漲價差",
        "name_en": "Bull Call Spread",
        "category": "上升趨勢｜溫和上升（空間有限）",
        "cashflow_type": "DEBIT",
        "iv_hint": "IV 中適用",
        "risk_summary": "買低 Call、賣高 Call，淨付權利金。最大毛利 (W−D)×N，最大虧損 D×N",
        "reserve_rule": "未平倉淨支出 D×N",
        "test_ids": ["T13", "S03-OK", "S03-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "100", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "S04",
        "excel_cell": "E4",
        "name_zh": "Bull Put Spread 牛市看跌價差",
        "name_en": "Bull Put Spread",
        "category": "上升趨勢｜溫和上升／不跌穿（懶人版／進階版共用）",
        "cashflow_type": "CREDIT",
        "iv_hint": "IV 高適用",
        "risk_summary": "賣高 Put、買低 Put，淨收權利金。保守預留完整闊度 W×N；最大虧損 (W−C)×N",
        "reserve_rule": "完整闊度 × 乘數 × 剩餘組數（不扣權利金）",
        "test_ids": ["T01", "T02", "T03", "T04", "T05", "T06", "T17", "S04-OK", "S04-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "S05",
        "excel_cell": "D5",
        "name_zh": "Call Diagonal／課堂 PMCC 對角價差",
        "name_en": "Call Diagonal / PMCC",
        "category": "上升趨勢｜穩定上升放大回報（優質長牛股）",
        "cashflow_type": "DEBIT",
        "iv_hint": "IV 中適用",
        "risk_summary": "買遠期 LEAPS Call、賣較近期不同行使價 Call；分開管理兩到期日、短腿 Roll 及遠期腿剩餘價值，不可當持有正股",
        "reserve_rule": "跨期組合：列遠期腿成本與短腿風險缺口，不硬套同到期公式",
        "test_ids": ["T16", "S05-OK", "S05-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "80", "ratio": "1", "multiplier": "100", "expiry_role": "FAR"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "110", "ratio": "1", "multiplier": "100", "expiry_role": "NEAR"},
        ],
    },
    {
        "id": "S06",
        "excel_cell": "C6",
        "name_zh": "Long Put 買入認沽",
        "name_en": "Long Put",
        "category": "下跌趨勢｜快速下跌／長期下跌",
        "cashflow_type": "DEBIT",
        "iv_hint": "IV 低適用",
        "risk_summary": "付費看跌；正股跌至零有最大毛利 (K−D)×N（並非無限）",
        "reserve_rule": "未平倉淨支出",
        "test_ids": ["T12", "S06-OK", "S06-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "100", "ratio": "1", "multiplier": "100"}
        ],
    },
    {
        "id": "S07",
        "excel_cell": "C7",
        "name_zh": "Short Call 賣出認購（教材別名 Cash-Secured Call）",
        "name_en": "Short Call (Alias: Cash-Secured Call)",
        "category": "下跌趨勢｜溫和下跌／升不穿",
        "cashflow_type": "CREDIT",
        "iv_hint": "IV 高適用",
        "risk_summary": "不因帳戶有現金就當作 Covered Call；無足量可交正股時上行損失無上限，必須核對券商保證金",
        "reserve_rule": "裸賣上行無限風險：標示風險缺口並要求核對券商保證金",
        "test_ids": ["T10", "S07-OK", "S07-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "ratio": "1", "multiplier": "100"}
        ],
    },
    {
        "id": "S08",
        "excel_cell": "D7",
        "name_zh": "Bear Put Spread 熊市看跌價差",
        "name_en": "Bear Put Spread",
        "category": "下跌趨勢｜溫和下跌（空間有限）",
        "cashflow_type": "DEBIT",
        "iv_hint": "IV 中適用",
        "risk_summary": "買高 Put、賣低 Put，淨付權利金（與 Bull Put 方向相反）",
        "reserve_rule": "未平倉淨支出 D×N",
        "test_ids": ["T05", "S08-OK", "S08-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "100", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "95", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "S09",
        "excel_cell": "E7",
        "name_zh": "Bear Call Spread 熊市看漲價差",
        "name_en": "Bear Call Spread",
        "category": "下跌趨勢｜溫和下跌／跌勢應對",
        "cashflow_type": "CREDIT",
        "iv_hint": "IV 高適用",
        "risk_summary": "賣低 Call、買高 Call，淨收權利金。保守預留完整闊度 W×N；最大虧損 (W−C)×N",
        "reserve_rule": "完整闊度 × 乘數 × 剩餘組數（不扣權利金）",
        "test_ids": ["T13", "S09-OK", "S09-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "100", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "105", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "S10",
        "excel_cell": "F8",
        "name_zh": "Iron Condor 收款鐵鷹",
        "name_en": "Iron Condor",
        "category": "橫行／中性｜橫行區間",
        "cashflow_type": "CREDIT",
        "iv_hint": "IV 高適用",
        "risk_summary": "由低至高買 Put、賣 Put、賣 Call、買 Call；淨收只計一次，不等翼按較闊一邊預留及計算最壞虧損",
        "reserve_rule": "較闊一邊闊度 × 乘數 × 剩餘組數（同到期完整鐵鷹）",
        "test_ids": ["T07", "S10-OK", "S10-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "90", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "95", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "110", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "S11",
        "excel_cell": "D9",
        "name_zh": "Long Straddle 馬鞍式組合",
        "name_en": "Long Straddle",
        "category": "橫行／中性｜行情波動爆邊",
        "cashflow_type": "DEBIT",
        "iv_hint": "IV 低適用",
        "risk_summary": "同行使價同到期買 Call 與買 Put，合計兩份成本，雙向打和 K±D，中間最大損失為兩份權利金總和",
        "reserve_rule": "未平倉淨支出（Call＋Put 總權利金）",
        "test_ids": ["T11", "S11-OK", "S11-ERR"],
        "is_tutor_grid": True,
        "default_legs": [
            {"asset_class": "OPTION", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "100", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "100", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "S12",
        "excel_cell": "D10 上半",
        "name_zh": "Protective Put 保護性認沽",
        "name_en": "Protective Put",
        "category": "緩衝風險｜持股保護",
        "cashflow_type": "DEBIT",
        "iv_hint": "持股避險",
        "risk_summary": "持有正股＋買入 Put；計算保護底線、未保護股數及總成本（跌穿／區間／升穿三情境）",
        "reserve_rule": "持股成本記一次＋疊加保護性 Put 支出",
        "test_ids": ["T12", "S12-OK", "S12-ERR"],
        "is_tutor_grid": True,
        "default_symbol": "NVDA",
        "default_legs": [
            {"asset_class": "STOCK", "right": "STOCK", "side": "BUY", "open_action": "BUY", "strike": "100", "ratio": "100", "multiplier": "1"},
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "S13",
        "excel_cell": "D10 下半",
        "name_zh": "Long Collar 領口策略",
        "name_en": "Long Collar",
        "category": "緩衝風險｜持股鎖定上下區間",
        "cashflow_type": "DEBIT",
        "iv_hint": "持股避險減費",
        "risk_summary": "持有正股＋買低 Put＋賣高 Call；列出保護下限、上行封頂、交貨義務及淨保費",
        "reserve_rule": "持股成本記一次＋疊加淨保護支出（Covered Call 鎖定股數不重扣本金）",
        "test_ids": ["T11", "S13-OK", "S13-ERR"],
        "is_tutor_grid": True,
        "default_symbol": "NVDA",
        "default_legs": [
            {"asset_class": "STOCK", "right": "STOCK", "side": "BUY", "open_action": "BUY", "strike": "100", "ratio": "100", "multiplier": "1"},
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "110", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "S14",
        "excel_cell": "F10",
        "name_zh": "Wheel 滾輪／輪盤策略",
        "name_en": "Wheel Strategy",
        "category": "緩衝風險｜低位吸納＋收租循環",
        "cashflow_type": "CREDIT",
        "iv_hint": "IV 中高適用",
        "risk_summary": "現金擔保 Put → 到期／買返／被指派接貨 → 持股 → Covered Call → 留股／被指派交貨；逐段與整輪對帳，權利金只計一次",
        "reserve_rule": "Put 階段預留接貨額；接貨後解除 Put 預留並記持股成本，Covered Call 鎖定股數不重扣",
        "test_ids": ["T08", "S14-OK", "S14-ERR"],
        "is_tutor_grid": True,
        "default_symbol": "NVDA",
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "ratio": "1", "multiplier": "100"}
        ],
    },
]

# Supplementary / Personal Templates (Explicitly marked NOT part of the 14 Tutor Grid cells)
EXTRA_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "L7_COVERED_CALL",
        "excel_cell": "L7 獨立入口（非主表重計）",
        "name_zh": "Covered Call 備兌認購",
        "name_en": "Covered Call",
        "category": "L7 課堂獨立入口",
        "cashflow_type": "CREDIT",
        "iv_hint": "持有足夠正股（每張 100 股，不可用於 XSP 現金結算指數）",
        "risk_summary": "鎖定相應可交股數，不重扣股票本金；嚴格區分「組合內模擬股數」與「戶口已核實可交股數」（絕不相加）",
        "reserve_rule": "持股成本記一次；超賣部分標記裸 Call 上行無限風險",
        "test_ids": ["T08", "T10", "A01", "A02", "A03", "A04", "A05", "A06"],
        "is_tutor_grid": False,
        "default_symbol": "NVDA",
        "default_legs": [
            {"asset_class": "STOCK", "right": "STOCK", "side": "BUY", "open_action": "BUY", "strike": "100", "ratio": "100", "multiplier": "1"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "MC_FULL_MEAL",
        "excel_cell": "原圖持股策略（麥記全餐）",
        "name_zh": "麥記全餐（持股備兌 Call＋可選現金擔保 Put）",
        "name_en": "McMeal Strategy (Stock + Covered Call + Optional CSP)",
        "category": "持股收租與低位增持策略",
        "cashflow_type": "CREDIT",
        "iv_hint": "教學示例 200/300 股：先以 100 股覆蓋 1 張 Short Call，Short Put 預設 0 張按現金意願另加",
        "risk_summary": "由已有正股出發（已指派舊 Put 不再列未平倉）；教材參考：成本+$3–5、10–25 日、不主動 Roll（非強制條件，仍須留意提前指派）。不可用未來可能接到的 Put 股份覆蓋今日 Short Call。",
        "reserve_rule": "持股成本、Short Call 權利金與可選 Short Put 接貨現金分開列示；止賺計算明確標示僅針對平倉期權腿",
        "test_ids": ["A10", "A11"],
        "is_tutor_grid": False,
        "default_symbol": "NVDA",
        "default_legs": [
            {"asset_class": "STOCK", "right": "STOCK", "side": "BUY", "open_action": "BUY", "strike": "100", "ratio": "200", "multiplier": "1"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "PERSONAL_MC_2_1",
        "excel_cell": "個人範本（保留舊 ID 相容）",
        "name_zh": "個人 2:1 雙賣（2 Short Put + 1 Short Call）",
        "name_en": "Personal 2:1 Short Combo (2 Short Put + 1 Short Call)",
        "category": "個人雙賣範本（非麥記全餐持股版）",
        "cashflow_type": "CREDIT",
        "iv_hint": "個案參考：NVDA 2 張 Short Put + 1 張 Short Call @ 155（零持股時 Call 缺 100 股屬裸賣）",
        "risk_summary": "持股不足時 Short Call 屬裸賣上行損失無上限；兩張 Put 獨立計接貨責任（200 股 = $31,000），不可假設將來接貨覆蓋現有 Short Call",
        "reserve_rule": "Put 接貨額與裸 Call 風險缺口獨立列示，須核對券商保證金",
        "test_ids": ["T10", "A12"],
        "is_tutor_grid": False,
        "default_symbol": "NVDA",
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "155", "ratio": "2", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "155", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "EXTRA_CALENDAR",
        "excel_cell": "額外補充（非導師 Excel 主表）",
        "name_zh": "Calendar Spread 日曆價差（額外補充）",
        "name_en": "Calendar Spread (Extra Supplement)",
        "category": "額外補充跨期範本",
        "cashflow_type": "DEBIT",
        "iv_hint": "同行使價、同類型、不同到期日",
        "risk_summary": "須列出近月到期時遠月剩餘價值假設、波幅與日期；缺資料只顯示可核實項目，不硬套同到期損益",
        "reserve_rule": "跨期組合：按淨支出及遠近月獨立風險標註",
        "test_ids": ["T16"],
        "is_tutor_grid": False,
        "default_legs": [
            {"asset_class": "OPTION", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "100", "ratio": "1", "multiplier": "100", "expiry_role": "FAR"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "100", "ratio": "1", "multiplier": "100", "expiry_role": "NEAR"},
        ],
    },
    {
        "id": "IRON_BUTTERFLY",
        "excel_cell": "額外補充（中性收租）",
        "name_zh": "Iron Butterfly 鐵蝶式組合",
        "name_en": "Iron Butterfly",
        "category": "橫行／中性｜精準定點收租",
        "cashflow_type": "CREDIT",
        "iv_hint": "IV 高適用",
        "risk_summary": "買低 Put、賣中間 Put、賣同價中間 Call、買高 Call；淨收只計一次，按較闊翼計算最大虧損 (W−C)×N",
        "reserve_rule": "較闊一邊闊度 × 乘數 × 剩餘組數",
        "test_ids": ["V2.1-REC"],
        "is_tutor_grid": False,
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "100", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "105", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "SHORT_STRANGLE",
        "excel_cell": "額外補充（無保護雙賣）",
        "name_zh": "Short Strangle 賣出勒式組合",
        "name_en": "Short Strangle",
        "category": "橫行／中性｜無封頂風險",
        "cashflow_type": "CREDIT",
        "iv_hint": "IV 高適用（須核對保證金）",
        "risk_summary": "賣出低行使價 Put 及高行使價 Call；上行虧損理論無上限，下行須核對 Put 接貨資金",
        "reserve_rule": "裸賣 Call 上行無限風險＋Put 接貨額獨立列示，須核對券商保證金",
        "test_ids": ["V2.1-REC"],
        "is_tutor_grid": False,
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "95", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "ratio": "1", "multiplier": "100"},
        ],
    },
    {
        "id": "PUT_DIAGONAL",
        "excel_cell": "額外補充（跨期對角）",
        "name_zh": "Put Diagonal 對角看跌價差",
        "name_en": "Put Diagonal Spread",
        "category": "跨期對角｜看跌／區間",
        "cashflow_type": "DEBIT",
        "iv_hint": "遠近月不同到期日與行使價",
        "risk_summary": "買遠期 Put、賣較近期不同行使價 Put；不可硬套同到期日損益公式",
        "reserve_rule": "跨期組合：列遠期成本與短腿風險缺口",
        "test_ids": ["V2.1-REC"],
        "is_tutor_grid": False,
        "default_legs": [
            {"asset_class": "OPTION", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "110", "ratio": "1", "multiplier": "100", "expiry_role": "FAR"},
            {"asset_class": "OPTION", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "95", "ratio": "1", "multiplier": "100", "expiry_role": "NEAR"},
        ],
    },
]

STRATEGY_BY_ID: Dict[str, Dict[str, Any]] = {s["id"]: s for s in STRATEGY_CATALOG + EXTRA_TEMPLATES}

# L1-L8 Classroom Rule Cards (Hints only, NOT automated trading signals)
DEFAULT_RULE_CARDS: List[Dict[str, Any]] = [
    {
        "id": "RULE_L1",
        "lesson_code": "L1",
        "title": "L1 四式基礎與價差 Delta 參考（第 6、17–18 頁）",
        "version": "L1-v2.0",
        "source_ref": "L1 第 6、17–18 頁＋原表版本",
        "class_defaults": {
            "single_leg_long_delta_abs": "0.50–0.70",
            "debit_spread_long_delta_abs": "0.50–0.70",
            "debit_spread_short_delta_abs": "0.20–0.30",
            "credit_spread_short_delta_abs": "約 0.20（另有指數 SOP 0.16 版本，兩版本獨立保存）",
            "credit_spread_long_delta_abs": "約 0.15",
            "collateral_rule": "Short Put 有無現金擔保、Short Call 有無足量可交正股須逐筆核實",
        },
        "personal_overrides": {},
        "exception_reason": "",
    },
    {
        "id": "RULE_L2",
        "lesson_code": "L2",
        "title": "L2 交割、Greeks 與 Roll 調整分類（第 23–32、34–41 頁）",
        "version": "L2-v2.0",
        "source_ref": "L2 第 23–32、34–41 頁",
        "class_defaults": {
            "roll_types": ["Roll Up", "Roll Down", "Roll Forward", "Roll Up and Forward", "Roll Down and Forward", "縮短到期／反向調整警示"],
            "greeks_policy": "沒有完整模型輸入不猜測 Greeks；絕不把 |Delta| 當成保證勝率",
            "settlement_check": "區分歐式現金結算（如 XSP/SPX）與美式實物交收（如 SPY/TQQQ）",
        },
        "personal_overrides": {},
        "exception_reason": "",
    },
    {
        "id": "RULE_L3",
        "lesson_code": "L3",
        "title": "L3 市場背景與方向集中度（第 3–20 頁｜可選背景）",
        "version": "L3-v2.0",
        "source_ref": "L3 第 3–20 頁",
        "class_defaults": {
            "optional_fields": ["市場情緒", "VIX", "市場廣度", "均線位置", "MACD", "趨勢方向", "板塊", "方向集中度"],
            "boundary": "僅作期權日誌背景（標明時間與來源），絕不修改每日 VCP 或基本面評分",
        },
        "personal_overrides": {},
        "exception_reason": "",
    },
    {
        "id": "RULE_L4",
        "lesson_code": "L4",
        "title": "L4 懶人版指數收租 Bull Put SOP（第 27–36 頁＋學生 SOP）",
        "version": "L4-LAZY-v2.0",
        "source_ref": "L4 第 27–36 頁＋Lawrence_Options_USD.xlsx「資金與SOP」",
        "class_defaults": {
            "trend_check": "日線價格在 SMA250 之上且 SMA250 向上，綠色背景，大漲小回",
            "schedule": "逢週一（若與進階版混合操作則可隔週）",
            "dte_range": "40–45 DTE",
            "short_put_delta_abs": "約 0.16（約低於入場價 6%）",
            "spread_width": "XSP 5 點／SPX 50 點",
            "take_profit_rule": "達 50% 毛利離場提醒（與 21 DTE 提醒分開）",
            "time_stop_rule": "剩餘 21 DTE 離場提醒（僅懶人版使用，不套用至進階版）",
            "red_signal_rule": "背景轉紅或跌穿 SMA250 時提示暫停開新倉，不自動平舊倉",
            "pool_template": "主池 50%／應對池 50%，每週新增上限 12.5%（應對池不自動開 Bear Call）",
        },
        "personal_overrides": {},
        "exception_reason": "",
    },
    {
        "id": "RULE_L5",
        "lesson_code": "L5",
        "title": "L5 進階版升勢回調 Bull Put／跌勢反彈 Bear Call（第 4–12 頁＋學生 SOP）",
        "version": "L5-ADV-v2.0",
        "source_ref": "L5 第 4–12 頁＋Lawrence_Options_USD.xlsx「資金與SOP」",
        "class_defaults": {
            "bull_put_setup": "SMA250 上方且向上、綠色背景；深度回調後重上 SMA30 或回調支持位",
            "bear_call_setup": "跌勢反彈阻力位、紅色背景，與 Bull Put 分開管理",
            "dte_range": "約 45 DTE 或以上",
            "short_leg_delta_abs": "約 0.20",
            "exit_triggers": ["50% 毛利提醒", "趨勢轉變", "失守關鍵位", "跌穿／升穿短腿行使價提示"],
            "time_stop_rule": "不共用懶人版 21 日強制離場規則",
            "pool_template": "Bull Put 60%／Bear Call 40%",
        },
        "personal_overrides": {},
        "exception_reason": "",
    },
    {
        "id": "RULE_L6",
        "lesson_code": "L6",
        "title": "L6 跌勢策略對比與持股避險（第 4–29 頁）",
        "version": "L6-v2.0",
        "source_ref": "L6 第 4–29 頁",
        "class_defaults": {
            "bearish_comparison": ["Long Put (S06)", "Bear Put Spread (S08)", "Bear Call Spread (S09)"],
            "hedge_scenarios": "Protective Put (S12) 與 Long Collar (S13) 必須測試跌穿、區間、升穿三種情境",
        },
        "personal_overrides": {},
        "exception_reason": "",
    },
    {
        "id": "RULE_L7",
        "lesson_code": "L7",
        "title": "L7 升勢比較、Covered Call 與 Wheel（第 9–38 頁＋學生 SOP）",
        "version": "L7-v2.0",
        "source_ref": "L7 第 9–38 頁＋學生 SOP",
        "class_defaults": {
            "bullish_comparison": ["Long Call (S01)", "Bull Call Spread (S03)", "Bull Put Spread (S04)"],
            "wheel_general_sop": "Short Put 約 30 DTE 或以上、Covered Call 約 14–30 DTE；兩者 |Delta| 約 0.10–0.20",
            "wheel_2x_etf_notes": "2 倍槓桿 ETF Wheel（如 TQQQ）須核對流動性、基金存續、槓桿耗損及 30–90 DTE 課堂例子",
            "yield_formula": "Short Put 收益率 = 淨權利金 ÷ 接貨金額；簡單年化 = 收益率 × 365 ÷ 實際天數（區分假設收足權利金與真實交易回報）",
            "checklist": ["財報日期", "可接貨現金", "持股底線（如保留 100 股）"],
        },
        "personal_overrides": {},
        "exception_reason": "",
    },
    {
        "id": "RULE_L8",
        "lesson_code": "L8",
        "title": "L8 LEAPS、PMCC／Diagonal 與長天期 Short Put（第 9–30、33–37 頁＋抄底 SOP）",
        "version": "L8-v2.0",
        "source_ref": "L8 第 9–30、33–37 頁＋導師總表＋抄底與吸貨 SOP",
        "class_defaults": {
            "leaps_dte": "一年以上（>= 365 DTE）",
            "leaps_delta_abs_l8": "約 0.70–0.80（L8 課堂）",
            "leaps_delta_abs_tutor_sheet": "可至 0.85（導師總表版本，分開保留）",
            "pmcc_short_call": "兩週至一個月（14–30 DTE）、|Delta| 0.20–0.30；短 Call 與長 Call 分腿 Roll",
            "long_term_short_put": "普通股票與 2 倍槓桿 ETF 分開管理；2 倍槓桿 ETF 超過 90 日顯示教材警示",
        },
        "personal_overrides": {},
        "exception_reason": "",
    },
]

CASH_EUROPEAN_SYMBOLS = {"XSP", "SPX", "SPXW", "NDX", "RUT", "VIX"}
AM_SETTLED_SYMBOLS = {"SPX", "NDX", "RUT", "VIX"}
PM_SETTLED_INDEX_SYMBOLS = {"XSP", "SPXW"}
KNOWN_EQUITY_ETF_SYMBOLS = {
    "SPY", "QQQ", "IWM", "DIA", "TQQQ", "NVDA", "AAPL", "MSFT", "AMZN", "META", "GOOGL", "TSLA",
    "QLD", "SSO", "SOXL", "UPRO", "NVDL", "TSLL", "TEST",
}
LEVERAGED_2X_ETFS = {"QLD", "SSO", "USD", "TQQQ", "SOXL", "UPRO", "NVDL", "TSLL"}
PHYSICAL_DELIVERY_STRATEGIES = {"L7_COVERED_CALL", "S12", "S13", "S14", "MC_FULL_MEAL", "ASSIGNMENT_READY", "KEEP_SHARES"}

LEG_TOKEN_RE = re.compile(r"^(SHORT|LONG|BUY|SELL)_(\d+(?:\.\d+)?)(P|C)$", re.IGNORECASE)


def infer_settlement_style(symbol: str, explicit: Optional[str] = None) -> str:
    if explicit and explicit.upper() in ("PHYSICAL", "CASH_EUROPEAN", "CASH_AMERICAN", "UNKNOWN"):
        return explicit.upper()
    sym = (symbol or "").upper().strip()
    if sym in CASH_EUROPEAN_SYMBOLS:
        return "CASH_EUROPEAN"
    return "PHYSICAL"


def infer_settlement_session(symbol: str, explicit: Optional[str] = None) -> str:
    """Distinguish AM Settlement vs PM Settlement vs UNKNOWN.
    Never assumes all options stop trading at the same time.
    """
    if explicit and explicit.upper() in ("AM", "PM", "UNKNOWN"):
        return explicit.upper()
    sym = (symbol or "").upper().strip()
    if sym in AM_SETTLED_SYMBOLS:
        return "AM"
    if sym in PM_SETTLED_INDEX_SYMBOLS:
        return "PM"
    if sym in KNOWN_EQUITY_ETF_SYMBOLS:
        return "PM"
    return "UNKNOWN"


def get_contract_spec(
    symbol: str,
    explicit_settlement: Optional[str] = None,
    explicit_session: Optional[str] = None,
    is_standard: bool = True,
    explicit_deliverable_shares: Optional[Decimal] = None,
    quote_multiplier: Decimal = Decimal("100"),
) -> Dict[str, Any]:
    """Unified contract specification registry separating settlement style, exercise style,
    AM/PM session, quote multiplier, and deliverable asset/shares.
    Never guesses unknown symbol specifications from ticker format.
    """
    sym = (symbol or "").upper().strip()
    if not is_standard:
        return {
            "symbol": sym,
            "settlement_style": explicit_settlement or ("CASH_EUROPEAN" if sym in CASH_EUROPEAN_SYMBOLS else "UNKNOWN"),
            "exercise_style": "EUROPEAN" if sym in CASH_EUROPEAN_SYMBOLS else "UNKNOWN",
            "settlement_session": infer_settlement_session(sym, explicit_session),
            "quote_multiplier": str(quote_multiplier),
            "deliverable_type": "ADJUSTED_MANUAL",
            "deliverable_shares_per_contract": str(explicit_deliverable_shares) if explicit_deliverable_shares is not None else None,
            "spec_verified": False,
            "note": "調整／非標準合約（可能含現金成分或非 100 股交付），須按交易所／券商正式調整公告人工核實。",
        }
    if sym in CASH_EUROPEAN_SYMBOLS:
        return {
            "symbol": sym,
            "settlement_style": "CASH_EUROPEAN",
            "exercise_style": "EUROPEAN",
            "settlement_session": infer_settlement_session(sym, explicit_session),
            "quote_multiplier": str(quote_multiplier),
            "deliverable_type": "CASH_INDEX",
            "deliverable_shares_per_contract": "0",
            "spec_verified": True,
            "note": f"{sym} 屬歐式現金結算指數期權（無實體股票交付、無提前指派、不會新增或減少正股持倉）。",
        }
    if sym in KNOWN_EQUITY_ETF_SYMBOLS:
        deliv = explicit_deliverable_shares if explicit_deliverable_shares is not None else Decimal("100")
        return {
            "symbol": sym,
            "settlement_style": explicit_settlement or "PHYSICAL",
            "exercise_style": "AMERICAN",
            "settlement_session": infer_settlement_session(sym, explicit_session),
            "quote_multiplier": str(quote_multiplier),
            "deliverable_type": "EQUITY_SHARES",
            "deliverable_shares_per_contract": str(deliv),
            "spec_verified": True,
            "note": f"{sym} 屬美式實物交收美股／ETF 期權（標準每張交付 {int(deliv)} 股，留意提前指派與除息）。",
        }
    return {
        "symbol": sym,
        "settlement_style": explicit_settlement or "UNKNOWN",
        "exercise_style": "UNKNOWN",
        "settlement_session": infer_settlement_session(sym, explicit_session),
        "quote_multiplier": str(quote_multiplier),
        "deliverable_type": "UNKNOWN",
        "deliverable_shares_per_contract": str(explicit_deliverable_shares) if explicit_deliverable_shares is not None else None,
        "spec_verified": False,
        "note": f"標的 {sym or '未填'} 合約結算方式、行使方式及每張交付物未確認，系統不憑代號格式猜測，請人工核對券商合約規格。",
    }


def parse_structure_code(structure: str, symbol: str, expiry: Optional[str], multiplier: Decimal = Decimal("100")) -> List[Dict[str, Any]]:
    """Parse canonical structure strings like SHORT_100P_LONG_95P or LONG_90P_SHORT_95P_SHORT_105C_LONG_110C."""
    if not structure:
        return []
    parts = structure.strip().upper().split("_")
    legs: List[Dict[str, Any]] = []
    idx = 0
    while idx + 1 < len(parts):
        token = f"{parts[idx]}_{parts[idx+1]}"
        m = LEG_TOKEN_RE.match(token)
        if m:
            dir_word, strike_str, cp = m.groups()
            side = "SELL" if dir_word in ("SHORT", "SELL") else "BUY"
            open_action = "STO" if side == "SELL" else "BTO"
            right = "PUT" if cp == "P" else "CALL"
            legs.append(
                {
                    "asset_class": "OPTION",
                    "symbol": symbol.upper(),
                    "expiry": expiry,
                    "right": right,
                    "strike": str(d(strike_str)),
                    "multiplier": str(multiplier),
                    "ratio": "1",
                    "side": side,
                    "open_action": open_action,
                    "settlement_style": infer_settlement_style(symbol),
                    "is_standard": True,
                }
            )
            idx += 2
        else:
            idx += 1
    return legs


def classify_roll_direction(old_legs: List[Dict[str, Any]], new_legs: List[Dict[str, Any]]) -> str:
    """Classify L2 Roll direction: Roll Up, Down, Forward, Up and Forward, Down and Forward, or Shortened/Reverse."""
    old_opts = [l for l in old_legs if l.get("asset_class", "OPTION") == "OPTION"]
    new_opts = [l for l in new_legs if l.get("asset_class", "OPTION") == "OPTION"]
    if not old_opts or not new_opts:
        return "未能分類（缺少期權腿）"
    # Compare primary short leg if available, else first leg
    old_ref = next((l for l in old_opts if l.get("side") == "SELL"), old_opts[0])
    new_ref = next((l for l in new_opts if l.get("side") == "SELL"), new_opts[0])
    old_k = d(old_ref.get("strike"), ZERO)
    new_k = d(new_ref.get("strike"), ZERO)
    old_exp = old_ref.get("expiry") or ""
    new_exp = new_ref.get("expiry") or ""

    if old_ref.get("right") != new_ref.get("right") or old_ref.get("side") != new_ref.get("side"):
        return "反向或跨類型調整（請核對方向）"

    strike_dir = "SAME"
    if new_k > old_k:
        strike_dir = "UP"
    elif new_k < old_k:
        strike_dir = "DOWN"

    exp_dir = "SAME"
    if new_exp and old_exp:
        if new_exp > old_exp:
            exp_dir = "FORWARD"
        elif new_exp < old_exp:
            exp_dir = "BACKWARD"

    if exp_dir == "BACKWARD":
        return f"縮短到期調整（{strike_dir} / Shorter Expiry — 請核對）"
    if strike_dir == "UP" and exp_dir == "FORWARD":
        return "Roll Up and Forward"
    if strike_dir == "DOWN" and exp_dir == "FORWARD":
        return "Roll Down and Forward"
    if exp_dir == "FORWARD":
        return "Roll Forward"
    if strike_dir == "UP":
        return "Roll Up"
    if strike_dir == "DOWN":
        return "Roll Down"
    return "同價同到期再調倉"


def recognize_strategy(
    legs: List[Dict[str, Any]],
    verified_cash: Optional[Decimal] = None,
    verified_stock_shares: Optional[Decimal] = None,
    sets: Decimal = Decimal("1"),
    dte: Optional[int] = None,
    settlement_session: Optional[str] = None,
    intended_strategy: Optional[str] = None,
    already_pledged_shares: Optional[Decimal] = None,
    reserve_shares_floor: Optional[Decimal] = None,
) -> Dict[str, Any]:
    """Unified Strategy Recognition Engine (V2.2).
    - Separates simulated combo stock legs from verified account deliverable shares (NEVER adds them together!).
    - Applies `sets` ONCE to per-set combo legs; NEVER multiplies verified account total by `sets`.
    - Enforces contract specifications (e.g., XSP cash-settled index forbids physical stock delivery).
    - Separates authentic 麥記全餐 (MC_FULL_MEAL) from Personal 2:1 combo (PERSONAL_MC_2_1).
    """
    warnings: List[str] = []
    if not legs:
        return {
            "strategy_code": "CUSTOM",
            "strategy_name": "自訂組合／待核對",
            "strategy_name_en": "Custom / Unverified",
            "cashflow_hint": "UNKNOWN",
            "has_unbounded_risk": False,
            "is_standard_combo": False,
            "settlement_style": "UNKNOWN",
            "settlement_session": "UNKNOWN",
            "contract_spec": get_contract_spec(""),
            "physical_delivery_conflict": False,
            "has_closing_legs": False,
            "mixed_open_close": False,
            "warnings": ["尚未輸入任何合約腿"],
            "coverage": {},
        }

    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    stk_legs = [l for l in legs if l.get("asset_class") == "STOCK" or l.get("right") == "STOCK"]

    # Check opening vs closing actions
    open_actions = {str(l.get("open_action", "")).upper() for l in opt_legs if l.get("open_action")}
    has_closing_legs = any(a in ("BTC", "STC") for a in open_actions)
    has_opening_legs = any(a in ("BTO", "STO") for a in open_actions)
    mixed_open_close = has_closing_legs and has_opening_legs
    if mixed_open_close:
        warnings.append("偵測到同時混有開倉（BTO/STO）及平倉（BTC/STC）動作，請核對每腿開平方向。")

    # Check symbols, non-standard contracts, multipliers, expiries, contract specs
    symbols = {str(l.get("symbol", "")).upper().strip() for l in legs if l.get("symbol")}
    non_standard = any(l.get("is_standard") is False for l in opt_legs)
    multipliers = {d(l.get("multiplier", 100), Decimal("100")) for l in opt_legs}
    expiries = {l.get("expiry") for l in opt_legs if l.get("expiry")}
    primary_symbol = next(iter(symbols), "")
    primary_mult = next(iter(multipliers), Decimal("100"))
    explicit_deliv = None
    for l in opt_legs:
        if l.get("deliverable_shares") not in (None, ""):
            explicit_deliv = d(l["deliverable_shares"])
            break

    contract_spec = get_contract_spec(
        primary_symbol,
        explicit_settlement=opt_legs[0].get("settlement_style") if opt_legs else None,
        explicit_session=settlement_session,
        is_standard=not non_standard,
        explicit_deliverable_shares=explicit_deliv,
        quote_multiplier=primary_mult,
    )
    settlement_style = contract_spec["settlement_style"]
    sess = contract_spec["settlement_session"]
    settlements = {infer_settlement_style(str(l.get("symbol", "")), l.get("settlement_style")) for l in opt_legs}

    if len(symbols) > 1:
        warnings.append("包含多個不同標的，不套用標準單一標的組合公式。")
    if non_standard:
        warnings.append("包含非標準／調整合約，須以交易所／券商正式調整條款核實交付物及保證金，已阻止普通價差推算。")
    if len(multipliers) > 1:
        warnings.append("各腿合約乘數不一致，不可當作標準等量組合。")
    if any(m <= ZERO for m in multipliers):
        warnings.append("合約乘數無效（須大於 0），請立即核對。")
    if len(settlements) > 1:
        warnings.append("各腿交割方式不一致，請核對合約規格。")

    # P0 XSP / Cash-Settled Index vs Physical Stock Delivery & Settlement Session Conflict Check
    is_cash_index = settlement_style == "CASH_EUROPEAN"
    physical_delivery_conflict = is_cash_index and (
        len(stk_legs) > 0 or (intended_strategy in PHYSICAL_DELIVERY_STRATEGIES)
    )
    settlement_session_conflict = (
        primary_symbol == "XSP"
        and (settlement_session or "").upper().strip() == "AM"
    )
    if settlement_session_conflict:
        warnings.append(
            "標準 XSP（Cboe Mini-SPX）固定採用 PM 收市現金結算，不設 AM 開市結算或實物交股；請改回 PM 結算（系統不會靜默更改）。"
        )

    if is_cash_index:
        sess_note = "AM 開市結算（通常於前一日收市停交易）" if sess == "AM" else ("PM 收市結算（留意 16:00/16:15 ET 截單差異）" if sess == "PM" else "結算時段未確認，請人工核對券商規格")
        warnings.append(f"{primary_symbol or '指數期權'} 屬歐式現金結算（無實體正股、無提前指派、不會接收或交付 100 股；{sess_note}）。")
        if physical_delivery_conflict:
            warnings.append(
                f"禁止實物交收流程：{primary_symbol} 為現金結算指數期權，不可配搭正股腿、Covered Call、接股型 Wheel 或麥記全餐。請改選股票／ETF 標的（例如 NVDA），系統不會靜默修改你的標的。"
            )
    elif settlement_style == "UNKNOWN" and opt_legs:
        warnings.append(contract_spec["note"])
    elif opt_legs:
        warnings.append(f"{primary_symbol or '美股／ETF'} 屬美式實物交收（留意提前指派、除息、到期夾腿、最後交易時間及 AM/PM 結算）。")

    if primary_symbol in LEVERAGED_2X_ETFS and dte is not None and dte > 90:
        if any(l.get("right") == "PUT" and l.get("side") == "SELL" for l in opt_legs):
            warnings.append("教材警示（L8）：2 倍／槓桿 ETF 長天期 Short Put 超過 90 DTE，請注意槓桿耗損與基金存續風險。")

    # ---------- P0 STRICTLY SEPARATED STOCK COVERAGE ENGINE (NEVER DOUBLE-COUNT!) ----------
    # 1. Simulated combo stock shares (per-set vs total; `sets` applied ONCE)
    sim_stock_per_set = sum(
        (d(l.get("ratio", 1), ZERO) * d(l.get("multiplier", 1), Decimal("1")) * (Decimal("1") if l.get("side") == "BUY" else Decimal("-1")))
        for l in stk_legs
    )
    sim_combo_stock_shares = max(ZERO, sim_stock_per_set * sets)

    # 2. Account verified deliverable shares (account TOTAL for this symbol; NEVER multiplied by `sets`, NEVER added to sim_combo_stock_shares!)
    already_pledged = max(ZERO, already_pledged_shares or ZERO)
    unpledged_verified_shares = (
        max(ZERO, verified_stock_shares - already_pledged) if verified_stock_shares is not None else None
    )

    # 3. Deliverable shares per option contract (separated from quote multiplier!)
    def _deliv_per_ct(leg: Dict[str, Any]) -> Decimal:
        if leg.get("deliverable_shares") not in (None, ""):
            return d(leg["deliverable_shares"], Decimal("100"))
        if is_cash_index:
            return ZERO
        spec_d = contract_spec.get("deliverable_shares_per_contract")
        if spec_d is not None:
            return d(spec_d, Decimal("100"))
        # For unknown symbol equity estimation, use quote multiplier as conservative share risk estimate while flagging unverified
        return d(leg.get("multiplier", 100), Decimal("100"))

    short_call_legs = [l for l in opt_legs if l.get("right") == "CALL" and l.get("side") == "SELL"]
    long_call_legs = [l for l in opt_legs if l.get("right") == "CALL" and l.get("side") == "BUY"]
    short_call_contracts = sum((d(l.get("ratio", 1), ZERO) * sets) for l in short_call_legs)
    short_call_shares_needed = sum((d(l.get("ratio", 1), ZERO) * _deliv_per_ct(l) * sets) for l in short_call_legs)

    # Issue 07: A protective Long Call ONLY covers a Short Call if long_call.expiry >= short_call.expiry!
    max_short_call_exp = max((str(l.get("expiry") or "") for l in short_call_legs), default="")
    valid_protective_long_calls = []
    expired_early_long_calls = []
    for lc in long_call_legs:
        lc_exp = str(lc.get("expiry") or "")
        if short_call_legs and lc_exp and max_short_call_exp and lc_exp < max_short_call_exp:
            expired_early_long_calls.append(lc)
        else:
            valid_protective_long_calls.append(lc)

    protection_gap_warning = bool(short_call_legs and expired_early_long_calls)
    protective_long_call_contracts = sum((d(l.get("ratio", 1), ZERO) * sets) for l in valid_protective_long_calls)
    uncovered_call_contracts_by_long_call = max(ZERO, short_call_contracts - protective_long_call_contracts)

    protective_long_call_shares = sum((d(l.get("ratio", 1), ZERO) * _deliv_per_ct(l) * sets) for l in valid_protective_long_calls)
    short_call_uncovered_by_long_call = max(ZERO, short_call_shares_needed - protective_long_call_shares)
    if protection_gap_warning:
        near_p_exp = min(str(l.get("expiry") or "") for l in expired_early_long_calls)
        warnings.append(
            f"保護空窗警告：保護性 Long Call（{near_p_exp}）早於賣出 Short Call（{max_short_call_exp}）到期！保護腿到期後如仍持有未覆蓋 Short Call，上行風險理論上無上限，不可視為封頂價差。"
        )

    # Independent comparison 1: Simulation combo stock leg vs Short Call needed
    sim_covered_call_shares = min(sim_combo_stock_shares, short_call_uncovered_by_long_call)
    sim_shortfall_shares = max(ZERO, short_call_uncovered_by_long_call - sim_combo_stock_shares)

    # Independent comparison 2: Actual verified account shares (net of already pledged) vs Short Call needed
    if unpledged_verified_shares is not None:
        actual_covered_call_shares: Optional[Decimal] = min(unpledged_verified_shares, short_call_uncovered_by_long_call)
        actual_shortfall_shares: Optional[Decimal] = max(ZERO, short_call_uncovered_by_long_call - unpledged_verified_shares)
        actual_coverage_status = "COVERED" if actual_shortfall_shares == ZERO else "INSUFFICIENT"
    else:
        actual_covered_call_shares = None
        actual_shortfall_shares = None
        actual_coverage_status = "UNVERIFIED"

    # Effective conservative uncovered call shares (NEVER sums sim + verified!)
    if len(stk_legs) > 0:
        effective_shortfall = max(sim_shortfall_shares, actual_shortfall_shares) if actual_shortfall_shares is not None else sim_shortfall_shares
        effective_covered = min(sim_covered_call_shares, actual_covered_call_shares) if actual_covered_call_shares is not None else sim_covered_call_shares
    else:
        effective_shortfall = actual_shortfall_shares if actual_shortfall_shares is not None else short_call_uncovered_by_long_call
        effective_covered = actual_covered_call_shares if actual_covered_call_shares is not None else ZERO

    sim_only_assumption = (
        len(stk_legs) > 0
        and short_call_uncovered_by_long_call > ZERO
        and sim_shortfall_shares == ZERO
        and actual_coverage_status in ("UNVERIFIED", "INSUFFICIENT")
    )

    # Unbounded upside risk: either uncovered equity Short Call shares OR uncovered cash-index Short Call contracts
    net_naked_call_shares = effective_shortfall
    has_unbounded_risk = (net_naked_call_shares > ZERO) or (is_cash_index and uncovered_call_contracts_by_long_call > ZERO)

    # Check Short Put obligation independently (NEVER offset Short Call with future Put assignment!)
    short_put_assignment_cash = sum(
        (d(l.get("strike", 0), ZERO) * d(l.get("ratio", 1), ZERO) * d(l.get("multiplier", 100), Decimal("100")) * sets)
        for l in opt_legs
        if l.get("right") == "PUT" and l.get("side") == "SELL"
    )
    short_put_shares = ZERO if is_cash_index else sum(
        (d(l.get("ratio", 1), ZERO) * _deliv_per_ct(l) * sets)
        for l in opt_legs
        if l.get("right") == "PUT" and l.get("side") == "SELL"
    )
    cash_shortfall = (
        max(ZERO, short_put_assignment_cash - verified_cash)
        if (verified_cash is not None and short_put_assignment_cash > ZERO)
        else None
    )

    coverage = {
        "sets": str(sets),
        "sim_stock_per_set": str(max(ZERO, sim_stock_per_set)),
        "sim_combo_stock_shares": str(sim_combo_stock_shares),
        "verified_account_shares": str(verified_stock_shares) if verified_stock_shares is not None else None,
        "already_pledged_shares": str(already_pledged),
        "unpledged_verified_shares": str(unpledged_verified_shares) if unpledged_verified_shares is not None else None,
        "available_stock_shares": str(unpledged_verified_shares if unpledged_verified_shares is not None else sim_combo_stock_shares),
        "short_call_shares_needed": str(short_call_shares_needed),
        "protective_long_call_shares": str(protective_long_call_shares),
        "protection_gap_warning": protection_gap_warning,
        "sim_covered_call_shares": str(sim_covered_call_shares),
        "sim_shortfall_shares": str(sim_shortfall_shares),
        "actual_covered_call_shares": str(actual_covered_call_shares) if actual_covered_call_shares is not None else None,
        "actual_shortfall_shares": str(actual_shortfall_shares) if actual_shortfall_shares is not None else None,
        "actual_coverage_status": actual_coverage_status,
        "sim_only_assumption": sim_only_assumption,
        "covered_call_shares": str(effective_covered),
        "uncovered_call_shares_by_stock": str(effective_shortfall),
        "net_naked_call_shares": str(net_naked_call_shares),
        "short_put_shares_if_assigned": str(short_put_shares),
        "short_put_assignment_cash": str(q2(short_put_assignment_cash)),
        "cash_shortfall": str(q2(cash_shortfall)) if cash_shortfall is not None else None,
        "cash_secured_verified": (verified_cash is not None and verified_cash >= short_put_assignment_cash) if short_put_assignment_cash > ZERO else None,
    }

    if not physical_delivery_conflict:
        if is_cash_index and uncovered_call_contracts_by_long_call > ZERO:
            warnings.append(
                f"裸賣指數 Call 警示：有 {int(uncovered_call_contracts_by_long_call)} 張 Short Call 無對應保護長 Call，上行現金結算虧損理論無上限，必須核對券商保證金！"
            )
        elif net_naked_call_shares > ZERO:
            if len(stk_legs) > 0 and sim_shortfall_shares == ZERO and actual_shortfall_shares is not None and actual_shortfall_shares > ZERO:
                warnings.append(
                    f"實際持股不足（模擬假設與實際分離）：組合模擬填入 {int(sim_combo_stock_shares)} 股，但戶口已核實可交股數僅 {int(unpledged_verified_shares)} 股（需 {int(short_call_shares_needed)} 股），實際欠 {int(actual_shortfall_shares)} 股！不得宣稱實際已覆蓋。"
                )
            else:
                warnings.append(
                    f"裸賣 Call 警示：欠缺 {int(net_naked_call_shares)} 股可交正股（或對應保護性長 Call），上行虧損理論無上限，必須核對券商保證金！"
                )
        elif sim_only_assumption and actual_coverage_status == "UNVERIFIED":
            warnings.append(
                f"模擬假設提示：組合內填入 {int(sim_combo_stock_shares)} 股正股，但尚未填寫「戶口已核實可交持股數」，實際持股覆蓋仍屬未確認。"
            )

    def _result(
        code: str,
        name: str,
        name_en: str,
        cashflow_hint: str,
        is_standard_combo: bool,
        is_multi_expiry: bool = False,
        unbounded: Optional[bool] = None,
    ) -> Dict[str, Any]:
        return {
            "strategy_code": code,
            "strategy_name": name,
            "strategy_name_en": name_en,
            "cashflow_hint": cashflow_hint,
            "has_unbounded_risk": has_unbounded_risk if unbounded is None else unbounded,
            "is_standard_combo": is_standard_combo,
            "is_multi_expiry": is_multi_expiry,
            "settlement_style": settlement_style,
            "settlement_session": sess,
            "contract_spec": contract_spec,
            "physical_delivery_conflict": physical_delivery_conflict,
            "settlement_session_conflict": settlement_session_conflict,
            "protection_gap_warning": protection_gap_warning,
            "has_closing_legs": has_closing_legs,
            "mixed_open_close": mixed_open_close,
            "warnings": warnings,
            "coverage": coverage,
        }

    # Immediate stop on XSP / cash-settled index physical-delivery conflict (A06)
    if physical_delivery_conflict:
        return _result("CUSTOM", f"{primary_symbol} 現金結算不可配搭實物交收", "Cash-Settled Physical Conflict", "UNKNOWN", False, is_multi_expiry=len(expiries) > 1, unbounded=False)

    # If mixed symbols or invalid/mixed multipliers or mixed open/close -> do NOT force a standard strategy
    if len(symbols) > 1 or len(multipliers) > 1 or any(m <= ZERO for m in multipliers) or mixed_open_close:
        warnings.append("未能確認標準組合（請核對標的、乘數與開平方向），標示為「自訂組合／待核對」。")
        return _result("CUSTOM", "自訂組合／待核對", "Custom / Unverified", "UNKNOWN", False, is_multi_expiry=len(expiries) > 1)

    # Check Personal 2:1 Template (保留舊 ID PERSONAL_MC_2_1，改顯示為「個人 2:1 雙賣」)
    if (
        len(opt_legs) == 2
        and len(stk_legs) == 0
        and len(expiries) <= 1
        and not non_standard
    ):
        puts_s = [l for l in opt_legs if l.get("right") == "PUT" and l.get("side") == "SELL"]
        calls_s = [l for l in opt_legs if l.get("right") == "CALL" and l.get("side") == "SELL"]
        if len(puts_s) == 1 and len(calls_s) == 1:
            p_ratio = d(puts_s[0].get("ratio", 1))
            c_ratio = d(calls_s[0].get("ratio", 1))
            if p_ratio == Decimal("2") and c_ratio == Decimal("1"):
                warnings.append(
                    f"個人 2:1 雙賣（與原圖麥記全餐分開）：Put 接貨責任為 {int(short_put_shares)} 股（需現金 ${q2(short_put_assignment_cash)}）；"
                    "Short Call 交貨責任獨立核對，不可假設將來 Put 接貨抵銷今日 Short Call。"
                )
                return _result("PERSONAL_MC_2_1", "個人 2:1 雙賣（2 Short Put + 1 Short Call）", "Personal 2:1 Short Combo", "CREDIT", False)

    # Check Stock + Options strategies (MC_FULL_MEAL, L7_COVERED_CALL, S12 Protective Put, S13 Collar)
    if len(stk_legs) == 1 and stk_legs[0].get("side") == "BUY" and not non_standard:
        if len(opt_legs) == 1:
            leg = opt_legs[0]
            if leg.get("right") == "PUT" and leg.get("side") == "BUY":
                protected_shares = d(leg.get("ratio", 1)) * _deliv_per_ct(leg) * sets
                unprotected = max(ZERO, sim_combo_stock_shares - protected_shares)
                coverage["protected_shares"] = str(min(sim_combo_stock_shares, protected_shares))
                coverage["unprotected_shares"] = str(unprotected)
                if unprotected > ZERO:
                    warnings.append(f"有 {int(unprotected)} 股未受 Put 保護。")
                return _result("S12", "Protective Put 保護性認沽", "Protective Put", "DEBIT", True, unbounded=False)
            if leg.get("right") == "CALL" and leg.get("side") == "SELL":
                if sim_shortfall_shares > ZERO:
                    warnings.append(
                        f"正股股數不足：組合內僅 {int(sim_combo_stock_shares)} 股，賣出 Call 需要 {int(short_call_shares_needed)} 股，"
                        f"尚欠 {int(sim_shortfall_shares)} 股屬裸賣 Call，上行虧損無上限！"
                    )
                    return _result("CUSTOM", "自訂組合／待核對（部分備兌＋裸賣 Call 欠股）", "Partial Covered / Naked Call", "CREDIT", False, unbounded=True)
                if actual_shortfall_shares is not None and actual_shortfall_shares > ZERO:
                    # Sim has enough shares, but verified account shares are short (A03, A05)!
                    return _result(
                        "MC_FULL_MEAL" if intended_strategy == "MC_FULL_MEAL" else "L7_COVERED_CALL",
                        "麥記全餐（模擬假設｜實際股數不足）" if intended_strategy == "MC_FULL_MEAL" else "Covered Call 備兌認購（模擬假設｜實際股數不足）",
                        "Covered Call (Actual Shortfall)",
                        "CREDIT",
                        False,
                        unbounded=True,
                    )
                if intended_strategy == "MC_FULL_MEAL":
                    rem_after_call = max(ZERO, sim_combo_stock_shares - short_call_shares_needed)
                    if unpledged_verified_shares is not None:
                        actual_rem = max(ZERO, unpledged_verified_shares - short_call_shares_needed)
                        rem_desc = f"模擬餘 {int(rem_after_call)} 股，按已核實可交股數餘 {int(actual_rem)} 股"
                    else:
                        actual_rem = None
                        rem_desc = f"模擬餘 {int(rem_after_call)} 股，按已核實可交股數餘未知（尚未核實戶口持股）"
                    warnings.append(
                        f"麥記全餐（持股備兌 Call＋可選 Put）：組合模擬 {int(sim_combo_stock_shares)} 股，其中 {int(short_call_shares_needed)} 股覆蓋 Short Call；若 Call 被指派將{rem_desc}（仍須留意美式期權提前指派風險）。"
                    )
                    if reserve_shares_floor is not None:
                        if actual_rem is not None and actual_rem < reserve_shares_floor:
                            warnings.append(
                                f"保留股數警示：若 Call 被指派，{rem_desc}，低於你設定的保留股數底線（{int(reserve_shares_floor)} 股）！"
                            )
                        elif rem_after_call < reserve_shares_floor:
                            warnings.append(
                                f"保留股數警示：若 Call 被指派，{rem_desc}，低於你設定的保留股數底線（{int(reserve_shares_floor)} 股）！"
                            )
                    return _result("MC_FULL_MEAL", "麥記全餐（持股備兌 Call＋可選現金擔保 Put）", "McMeal Strategy", "CREDIT", True, unbounded=False)
                if actual_coverage_status == "COVERED":
                    warnings.append("戶口已核實正股足夠覆蓋賣出 Call，但到期或除息前升穿行使價仍可能被指派交貨，令持股數量減少。")
                return _result("L7_COVERED_CALL", "Covered Call 備兌認購", "Covered Call", "CREDIT", True, unbounded=False)

        if len(opt_legs) == 2:
            long_p = [l for l in opt_legs if l.get("right") == "PUT" and l.get("side") == "BUY"]
            short_p = [l for l in opt_legs if l.get("right") == "PUT" and l.get("side") == "SELL"]
            short_c = [l for l in opt_legs if l.get("right") == "CALL" and l.get("side") == "SELL"]
            # S13 Collar: Stock + Long Put + Short Call (same expiry)
            if len(long_p) == 1 and len(short_c) == 1 and len(expiries) <= 1 and d(long_p[0]["strike"]) <= d(short_c[0]["strike"]):
                return _result("S13", "Long Collar 領口策略", "Collar", "CREDIT_OR_DEBIT", not has_unbounded_risk)
            # MC_FULL_MEAL with optional Short Put: Stock + Short Call + Short Put (A11!)
            if len(short_p) == 1 and len(short_c) == 1:
                rem_after_call = max(ZERO, sim_combo_stock_shares - short_call_shares_needed)
                if unpledged_verified_shares is not None:
                    actual_rem = max(ZERO, unpledged_verified_shares - short_call_shares_needed)
                    rem_desc = f"模擬餘 {int(rem_after_call)} 股，按已核實可交股數餘 {int(actual_rem)} 股"
                else:
                    actual_rem = None
                    rem_desc = f"模擬餘 {int(rem_after_call)} 股，按已核實可交股數餘未知（尚未核實戶口持股）"
                if cash_shortfall is not None and cash_shortfall > ZERO:
                    warnings.append(
                        f"麥記全餐 Short Put 現金不足：接貨需 ${q2(short_put_assignment_cash)}，已核實可用現金 ${q2(verified_cash)}，尚缺 ${q2(cash_shortfall)}！不可標示現金充足。"
                    )
                elif verified_cash is None:
                    warnings.append(f"麥記全餐 Short Put 現金未確認：接貨需 ${q2(short_put_assignment_cash)}，請核實戶口可用現金。")
                if reserve_shares_floor is not None:
                    if actual_rem is not None and actual_rem < reserve_shares_floor:
                        warnings.append(f"保留股數警示：若 Call 被指派，{rem_desc}，低於保留底線 {int(reserve_shares_floor)} 股！")
                    elif rem_after_call < reserve_shares_floor:
                        warnings.append(f"保留股數警示：若 Call 被指派，{rem_desc}，低於保留底線 {int(reserve_shares_floor)} 股！")
                warnings.append(f"若 Call 被指派將{rem_desc}；不可用未來 Put 可能接到的股份覆蓋今日 Short Call；提前指派風險須獨立留意。")
                return _result(
                    "MC_FULL_MEAL",
                    "麥記全餐（持股備兌 Call＋現金擔保 Put）",
                    "McMeal Strategy",
                    "CREDIT",
                    (not has_unbounded_risk) and (cash_shortfall is None or cash_shortfall == ZERO) and len(expiries) <= 1,
                    is_multi_expiry=len(expiries) > 1,
                )

    # Pure option strategies (no stock leg inside combo)
    if len(stk_legs) == 0 and not non_standard:
        # 1-leg option strategies
        if len(opt_legs) == 1:
            leg = opt_legs[0]
            right = leg.get("right")
            side = leg.get("side")
            if right == "CALL" and side == "BUY":
                return _result("S01", "Long Call 買入認購", "Long Call", "DEBIT", True, unbounded=False)
            if right == "PUT" and side == "BUY":
                return _result("S06", "Long Put 買入認沽", "Long Put", "DEBIT", True, unbounded=False)
            if right == "PUT" and side == "SELL":
                if is_cash_index:
                    warnings.append(
                        f"現金結算指數 Short Put（{primary_symbol}）：無接股、無提前指派，按指數跌至 0 最大現金責任 ${q2(short_put_assignment_cash)} 模擬。"
                    )
                    return _result("SHORT_PUT", f"現金結算指數 Short Put（{primary_symbol}）", "Cash-Settled Short Put", "CREDIT", True, unbounded=False)
                if verified_cash is not None and verified_cash >= short_put_assignment_cash:
                    return _result("S02", "Cash-Secured Put 現金擔保賣 Put", "Cash-Secured Put", "CREDIT", True, unbounded=False)
                if verified_cash is not None and verified_cash < short_put_assignment_cash:
                    warnings.append(
                        f"現金不足：接貨需 ${q2(short_put_assignment_cash)}，已核實現金僅 ${q2(verified_cash)}（缺 ${q2(short_put_assignment_cash - verified_cash)}），不可判定為 Cash-Secured Put，暫記作 Short Put。"
                    )
                else:
                    warnings.append("擔保未確認：尚未核實足夠現金擔保接貨額，暫記作 Short Put（不可單靠賣 Put 判定為 Cash-Secured Put）。")
                return _result("SHORT_PUT", "Short Put 賣出認沽（現金擔保未核實）", "Short Put", "CREDIT", True, unbounded=False)
            if right == "CALL" and side == "SELL":
                if not is_cash_index and unpledged_verified_shares is not None and unpledged_verified_shares > ZERO:
                    if actual_shortfall_shares == ZERO:
                        warnings.append("已核實可交正股足夠覆蓋（Covered Call），但未輸入正股每股成本時系統不會猜測整體持股盈虧；升穿行使價仍可能被指派交貨。")
                        return _result("L7_COVERED_CALL", "Covered Call 備兌認購（配對現有持股）", "Covered Call", "CREDIT", True, unbounded=False)
                    covered_ct = int(actual_covered_call_shares // _deliv_per_ct(leg)) if _deliv_per_ct(leg) > ZERO else 0
                    warnings.append(
                        f"Covered Call 股數不足：現有可用持股僅覆蓋首 {covered_ct} 張（仍可能交貨），其餘欠缺 {int(actual_shortfall_shares)} 股屬裸賣 Call！"
                    )
                else:
                    warnings.append("不可單靠 Short Call 判定為 Covered Call，亦不因帳戶有現金就當作 Covered Call；無持股保障屬裸賣 Call，上行損失無上限。")
                return _result("S07", "Short Call 賣出認購（教材別名 Cash-Secured Call）", "Short Call", "CREDIT", False)

        # 2-leg option strategies
        if len(opt_legs) == 2:
            l1, l2 = opt_legs[0], opt_legs[1]
            r1, r2 = l1.get("right"), l2.get("right")
            s1, s2 = l1.get("side"), l2.get("side")
            k1, k2 = d(l1.get("strike", 0)), d(l2.get("strike", 0))
            q1, q2_r = d(l1.get("ratio", 1)), d(l2.get("ratio", 1))
            e1, e2 = l1.get("expiry") or "", l2.get("expiry") or ""

            if e1 == e2 and q1 == q2_r:
                if k1 == k2 and s1 == "BUY" and s2 == "BUY" and {r1, r2} == {"CALL", "PUT"}:
                    return _result("S11", "Long Straddle 馬鞍式組合", "Long Straddle", "DEBIT", True, unbounded=False)
                if s1 == "SELL" and s2 == "SELL" and {r1, r2} == {"CALL", "PUT"}:
                    p_leg = l1 if r1 == "PUT" else l2
                    c_leg = l1 if r1 == "CALL" else l2
                    if d(p_leg["strike"]) < d(c_leg["strike"]):
                        return _result("SHORT_STRANGLE", "Short Strangle 賣出勒式組合", "Short Strangle", "CREDIT", False)
                if r1 == r2 and s1 != s2 and k1 != k2:
                    long_leg = l1 if s1 == "BUY" else l2
                    short_leg = l1 if s1 == "SELL" else l2
                    lk, sk = d(long_leg["strike"]), d(short_leg["strike"])
                    if r1 == "CALL" and lk < sk:
                        return _result("S03", "Bull Call Spread 牛市看漲價差", "Bull Call Spread", "DEBIT", True, unbounded=False)
                    if r1 == "CALL" and sk < lk:
                        return _result("S09", "Bear Call Spread 熊市看漲價差", "Bear Call Spread", "CREDIT", True, unbounded=False)
                    if r1 == "PUT" and sk > lk:
                        return _result("S04", "Bull Put Spread 牛市看跌價差", "Bull Put Spread", "CREDIT", True, unbounded=False)
                    if r1 == "PUT" and lk > sk:
                        return _result("S08", "Bear Put Spread 熊市看跌價差", "Bear Put Spread", "DEBIT", True, unbounded=False)
            if e1 and e2 and e1 != e2 and r1 == r2 and s1 != s2 and q1 == q2_r:
                long_leg = l1 if s1 == "BUY" else l2
                short_leg = l1 if s1 == "SELL" else l2
                if (long_leg.get("expiry") or "") > (short_leg.get("expiry") or ""):
                    if d(long_leg["strike"]) == d(short_leg["strike"]):
                        warnings.append("跨期策略（Calendar Spread）：須設定近月到期時遠月剩餘價值與波幅假設，不硬套同到期損益。")
                        return _result("EXTRA_CALENDAR", "Calendar Spread 日曆價差", "Calendar Spread", "DEBIT", False, is_multi_expiry=True, unbounded=False)
                    if r1 == "CALL":
                        warnings.append("跨期對角價差（Call Diagonal／PMCC）：分開管理遠近月到期日與短腿 Roll，遠期 LEAPS Call 不可當作持有正股。")
                        return _result("S05", "Call Diagonal／課堂 PMCC", "Diagonal Spread", "DEBIT", False, is_multi_expiry=True, unbounded=False)
                    if r1 == "PUT":
                        warnings.append("跨期對角價差（Put Diagonal）：分開管理遠近月到期日，不可硬套同到期日損益公式。")
                        return _result("PUT_DIAGONAL", "Put Diagonal 對角看跌價差", "Diagonal Spread", "DEBIT", False, is_multi_expiry=True, unbounded=False)
                else:
                    warnings.append("警告：買入腿到期日早於賣出腿到期日（錯到期／反向跨期），賣出腿到期前將暴露無保護風險！")

        # 4-leg Iron Condor (S10) & Iron Butterfly (IRON_BUTTERFLY)
        if len(opt_legs) == 4 and len(expiries) <= 1:
            ratios = {d(l.get("ratio", 1)) for l in opt_legs}
            if len(ratios) == 1:
                lp = [l for l in opt_legs if l["right"] == "PUT" and l["side"] == "BUY"]
                sp = [l for l in opt_legs if l["right"] == "PUT" and l["side"] == "SELL"]
                sc = [l for l in opt_legs if l["right"] == "CALL" and l["side"] == "SELL"]
                lc = [l for l in opt_legs if l["right"] == "CALL" and l["side"] == "BUY"]
                if len(lp) == 1 and len(sp) == 1 and len(sc) == 1 and len(lc) == 1:
                    k_lp, k_sp, k_sc, k_lc = d(lp[0]["strike"]), d(sp[0]["strike"]), d(sc[0]["strike"]), d(lc[0]["strike"])
                    if k_lp < k_sp == k_sc < k_lc:
                        put_w = k_sp - k_lp
                        call_w = k_lc - k_sc
                        if put_w != call_w:
                            warnings.append(f"不等翼鐵蝶：Put 翼闊 {put_w}、Call 翼闊 {call_w}，按較闊一邊（{max(put_w, call_w)}）計算預留及最大虧損。")
                        return _result("IRON_BUTTERFLY", "Iron Butterfly 鐵蝶式組合", "Iron Butterfly", "CREDIT", True, unbounded=False)
                    if k_lp < k_sp < k_sc < k_lc:
                        put_w = k_sp - k_lp
                        call_w = k_lc - k_sc
                        if put_w != call_w:
                            warnings.append(f"不等翼鐵鷹：Put 翼闊 {put_w}、Call 翼闊 {call_w}，按較闊一邊（{max(put_w, call_w)}）計算預留及最大虧損。")
                        return _result("S10", "Iron Condor 收款鐵鷹", "Iron Condor", "CREDIT", True, unbounded=False)

    warnings.append("未能確認標準預定義策略（標示為「自訂組合／待核對」），絕不強行套用錯誤公式，請逐項核對各腿損益與券商保證金。")
    return _result("CUSTOM", "自訂組合／待核對", "Custom / Unverified", "UNKNOWN", False, is_multi_expiry=len(expiries) > 1)


HIGH_LEVEL_INTENT_LABELS: Dict[str, str] = {
    "INCOME_CREDIT": "收權利金（Net Credit）",
    "DIRECTIONAL_DEBIT": "付權利金博升跌（Net Debit）",
    "ASSIGNMENT_READY": "願意接貨（Cash-Secured Put / Wheel）",
    "KEEP_SHARES": "保留正股（留意 Covered Call 被指派交貨風險）",
    "HEDGE": "持股對沖（Protective Put / Collar）",
    "CLOSE_ONLY": "只想平倉（Buy to Close / Sell to Close）",
}


def _build_intended_sim_copy(intended_strategy: str, legs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Build a corrected SIMULATION COPY (never modifying user's real trade) for reversed vertical spreads."""
    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    if intended_strategy in ("S04", "S08", "S03", "S09") and len(opt_legs) == 2:
        strikes = sorted({d(l.get("strike", 0)) for l in opt_legs})
        if len(strikes) == 2:
            low_k, high_k = str(strikes[0]), str(strikes[1])
            exp = opt_legs[0].get("expiry") or ""
            sym = opt_legs[0].get("symbol") or ""
            mult = str(opt_legs[0].get("multiplier", "100"))
            ratio = str(opt_legs[0].get("ratio", "1"))
            if intended_strategy == "S04":
                return {
                    "strategy_code": "S04",
                    "net_type": "CREDIT",
                    "legs": [
                        {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "PUT", "side": "SELL", "open_action": "STO", "strike": high_k, "ratio": ratio, "multiplier": mult},
                        {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": low_k, "ratio": ratio, "multiplier": mult},
                    ],
                }
            if intended_strategy == "S08":
                return {
                    "strategy_code": "S08",
                    "net_type": "DEBIT",
                    "legs": [
                        {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": high_k, "ratio": ratio, "multiplier": mult},
                        {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "PUT", "side": "SELL", "open_action": "STO", "strike": low_k, "ratio": ratio, "multiplier": mult},
                    ],
                }
            if intended_strategy == "S03":
                return {
                    "strategy_code": "S03",
                    "net_type": "DEBIT",
                    "legs": [
                        {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": low_k, "ratio": ratio, "multiplier": mult},
                        {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "CALL", "side": "SELL", "open_action": "STO", "strike": high_k, "ratio": ratio, "multiplier": mult},
                    ],
                }
            if intended_strategy == "S09":
                return {
                    "strategy_code": "S09",
                    "net_type": "CREDIT",
                    "legs": [
                        {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "CALL", "side": "SELL", "open_action": "STO", "strike": low_k, "ratio": ratio, "multiplier": mult},
                        {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": high_k, "ratio": ratio, "multiplier": mult},
                    ],
                }
    return None


def compare_intent_vs_actual(
    intended_strategy: Optional[str],
    recognized: Dict[str, Any],
    net_type: Optional[str] = None,
    legs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compare user's stated intent AND cashflow direction against independently recognized structure.
    Never alters the legs. Detects BUG 01 (Strategy vs Credit/Debit contradiction) and provides two recovery options.
    """
    actual_code = recognized.get("strategy_code", "CUSTOM")
    actual_en = recognized.get("strategy_name_en") or STRATEGY_BY_ID.get(actual_code, {}).get("name_en") or recognized.get("strategy_name", actual_code)
    actual_name = recognized.get("strategy_name", actual_code)
    expected_cf = recognized.get("cashflow_hint", "UNKNOWN")
    entered_cf = (net_type or "").upper()

    # 1. Check actual strategy vs Credit/Debit cashflow contradiction (BUG 01)
    cashflow_conflict = (
        expected_cf in ("CREDIT", "DEBIT")
        and entered_cf in ("CREDIT", "DEBIT")
        and expected_cf != entered_cf
    )

    # 2. Check intended strategy vs actual recognized structure
    matches_intent = True
    is_reversed = False
    intended_en = ""
    if intended_strategy and intended_strategy not in ("UNDECIDED",):
        if intended_strategy == "CLOSE_ONLY":
            if not recognized.get("has_closing_legs"):
                matches_intent = False
        elif intended_strategy == "INCOME_CREDIT":
            if expected_cf == "DEBIT" or entered_cf == "DEBIT":
                matches_intent = False
        elif intended_strategy == "DIRECTIONAL_DEBIT":
            if expected_cf == "CREDIT" or entered_cf == "CREDIT":
                matches_intent = False
        elif intended_strategy == "ASSIGNMENT_READY":
            if actual_code not in ("S02", "SHORT_PUT", "S14"):
                matches_intent = False
        elif intended_strategy == "KEEP_SHARES":
            # Selling calls risks shares being called away!
            if actual_code in ("L7_COVERED_CALL", "S07", "S13") or recognized.get("coverage", {}).get("short_call_shares_needed", "0") not in ("0", "0.00"):
                matches_intent = False
        elif intended_strategy == "HEDGE":
            if actual_code not in ("S12", "S13", "S06"):
                matches_intent = False
        else:
            if intended_strategy != actual_code:
                matches_intent = False
                reversal_pairs = {("S04", "S08"), ("S08", "S04"), ("S03", "S09"), ("S09", "S03")}
                is_reversed = (intended_strategy, actual_code) in reversal_pairs
            intended_meta = STRATEGY_BY_ID.get(intended_strategy, {"name_zh": intended_strategy, "name_en": intended_strategy})
            intended_en = intended_meta["name_en"]

    expected_phrase = (
        "正常開倉需要支付權利金 Net Debit。"
        if expected_cf == "DEBIT"
        else ("正常開倉應收取權利金 Net Credit。" if expected_cf == "CREDIT" else "請核對開倉收付方向。")
    )

    recovery_options: List[Dict[str, Any]] = []
    if cashflow_conflict or not matches_intent:
        sim_copy = _build_intended_sim_copy(intended_strategy or "", legs or []) if intended_strategy else None
        recovery_options.append(
            {
                "action": "FIX_TO_INTENT_SIM",
                "label": "按原本意圖建立修正模擬副本",
                "description": "保留現有紀錄不變，按原本意圖建立新的模擬副本核對",
                "sim_copy": sim_copy,
            }
        )
        recovery_options.append(
            {
                "action": "KEEP_ACTUAL_RECHECK_CASHFLOW",
                "label": "保留實際方向重新核對收付",
                "description": f"保留實際合約腿，重新核對收付方向（正常應為 Net {expected_cf.title() if expected_cf in ('CREDIT', 'DEBIT') else 'Credit/Debit'}）",
                "expected_net_type": expected_cf if expected_cf in ("CREDIT", "DEBIT") else None,
            }
        )

    # Exact BUG 01 message format when intent mismatches AND/OR cashflow contradicts
    if cashflow_conflict and not matches_intent and intended_en:
        alert = (
            f"你原本想做 {intended_en}，但目前輸入的組合是 {actual_en}。"
            f"{expected_phrase}請核對買賣方向及行使價。"
        )
    elif cashflow_conflict:
        alert = (
            f"方向與收付矛盾：目前輸入的組合是 {actual_en}，{expected_phrase}"
            f"你目前選擇了 Net {entered_cf.title()}，系統已停止正常計算。請核對買賣方向、行使價及收付方向。"
        )
    elif not matches_intent:
        if intended_strategy == "CLOSE_ONLY":
            alert = "⚠️ 開平倉方向混淆：你的意圖是「我只想平倉」，但目前合約腿為開倉動作（BTO / STO）。平倉請於持倉卡片點「部分／全部平倉」，避免誤開反方向新倉！"
        elif intended_strategy == "KEEP_SHARES":
            alert = f"⚠️ 保留正股衝突：你的意圖是「我想保留正股」，但目前組合（{actual_name}）包含賣出 Call，若股價升穿行使價將面臨被指派交出正股的風險。"
        elif intended_strategy in HIGH_LEVEL_INTENT_LABELS:
            alert = f"⚠️ 策略與意圖不符：你選擇的交易意圖是「{HIGH_LEVEL_INTENT_LABELS[intended_strategy]}」，但實際輸入組合為 {actual_name}。{expected_phrase}系統已保留你輸入的真實腿方向，不會靜默修改。"
        else:
            prefix = "⚠️ 方向倒轉警示：" if is_reversed else "⚠️ 策略與意圖不符："
            alert = (
                f"{prefix}你原本想做 {intended_en or intended_strategy}，但目前輸入的組合是 {actual_en}（{actual_name}）。"
                f"{expected_phrase}系統已保留你輸入的真實腿方向，不會靜默修改。"
            )
    else:
        alert = None

    return {
        "matches_intent": matches_intent,
        "cashflow_conflict": cashflow_conflict,
        "expected_net_type": expected_cf,
        "entered_net_type": entered_cf,
        "is_reversed": is_reversed,
        "block_calculation": cashflow_conflict,
        "alert": alert,
        "suggest_sim_compare": (not matches_intent) or cashflow_conflict,
        "recovery_options": recovery_options,
    }


def evaluate_pre_trade_safety(
    recognized: Dict[str, Any],
    intent_check: Dict[str, Any],
    payoff: Dict[str, Any],
    legs: List[Dict[str, Any]],
    net_type: str,
    price: Decimal,
    sets: Decimal,
    multiplier: Decimal,
    total_fees: Decimal = ZERO,
    spot_price: Optional[Decimal] = None,
    price_source: str = "MID",
    take_profit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Part 5 Pre-Trade Safety Check with 3-tier traffic-light system (GREEN / YELLOW / RED)."""
    red_items: List[str] = []
    yellow_items: List[str] = []
    info_items: List[str] = []

    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    cov = recognized.get("coverage") or {}

    # 1. Hard RED blockers
    if payoff.get("calculation_blocked"):
        red_items.append(payoff.get("block_reason") or "輸入存在嚴重矛盾或無效數值，已停止正常計算。")
    if intent_check.get("cashflow_conflict") and intent_check.get("alert"):
        if intent_check["alert"] not in red_items:
            red_items.insert(0, intent_check["alert"])
    if recognized.get("mixed_open_close"):
        red_items.append("開倉與平倉動作混合：請分開核對，避免把平倉單誤填成開倉單。")
    if intent_check.get("alert") and not intent_check.get("matches_intent") and intent_check.get("is_reversed"):
        if not intent_check.get("cashflow_conflict"):
            yellow_items.append(intent_check["alert"])
    elif intent_check.get("alert") and not intent_check.get("matches_intent") and not intent_check.get("cashflow_conflict"):
        yellow_items.append(intent_check["alert"])

    # 2. Naked Call / Covered Call / Cash-Secured Put / Contract Spec checks (Single source of truth!)
    if recognized.get("physical_delivery_conflict"):
        msg = "禁止現金結算指數配搭實物交收策略：請改用股票／ETF 標的（系統不會靜默修改你的標的）。"
        if msg not in red_items:
            red_items.append(msg)
    if recognized.get("settlement_session_conflict"):
        msg = "標準 XSP 固定採用 PM 收市現金結算，禁止選用 AM 開市結算。"
        if msg not in red_items:
            red_items.append(msg)
    if recognized.get("protection_gap_warning") or cov.get("protection_gap_warning"):
        yellow_items.append("跨期保護空窗警告：保護腿到期日早於賣出 Short Call，保護到期後如仍持有未覆蓋 Short Call，上行風險理論上無上限！")
    mc_bd = payoff.get("mc_breakdown") or {}
    if mc_bd.get("actual_breaches_reserve_floor"):
        yellow_items.append(
            f"保留股數底線不足：按戶口已核實可交股數計，若 Short Call 被指派交股後僅剩 {mc_bd.get('actual_shares_if_call_assigned')} 股，低於保留底線 {mc_bd.get('reserve_shares_floor')} 股（欠 {mc_bd.get('actual_floor_shortfall')} 股）！"
        )
    tp_ls = (take_profit or {}).get("live_summary") or {}
    if tp_ls.get("current_close_price_invalid"):
        yellow_items.append(tp_ls.get("current_close_price_warning") or "目前平倉市價超出標準價差闊度，已暫停用作達標或浮盈依據。")

    spec = recognized.get("contract_spec") or {}
    if opt_legs and spec.get("spec_verified") is False:
        yellow_items.append(spec.get("note") or "標的結算方式與交付物未確認，請人工核對券商合約規格。")

    sim_shortfall = d(cov.get("sim_shortfall_shares", "0"), ZERO)
    actual_shortfall = d(cov["actual_shortfall_shares"], ZERO) if cov.get("actual_shortfall_shares") is not None else None
    if sim_shortfall > ZERO:
        yellow_items.append(f"裸賣 Call 警告（組合模擬股數不足）：尚欠 {int(sim_shortfall)} 股可交正股（無保護長 Call），上行虧損無上限。")
    if actual_shortfall is not None and actual_shortfall > ZERO:
        yellow_items.append(
            f"實際可交持股不足：需要 {cov.get('short_call_shares_needed')} 股，戶口已核實可用僅 {cov.get('unpledged_verified_shares')} 股，實際欠 {int(actual_shortfall)} 股（禁止綠燈，不可宣稱實際已覆蓋）。"
        )
    elif cov.get("sim_only_assumption") and cov.get("actual_coverage_status") == "UNVERIFIED":
        yellow_items.append("模擬假設提示：目前只填了組合內模擬股數，尚未填寫戶口已核實可交股數，請核實實際可交股數。")

    if recognized.get("strategy_code") == "SHORT_PUT" and recognized.get("settlement_style") != "CASH_EUROPEAN":
        yellow_items.append(f"Cash-Secured Put 現金未確認或不足（接貨需 ${cov.get('short_put_assignment_cash', '0.00')}）。")
    if cov.get("cash_shortfall") and d(cov["cash_shortfall"], ZERO) > ZERO:
        yellow_items.append(f"Short Put 現金不足：接貨需 ${cov.get('short_put_assignment_cash')}，尚缺 ${cov.get('cash_shortfall')}，不得顯示現金充足。")
    if payoff.get("stock_cost_missing_no_guess"):
        yellow_items.append("僅提供已核實股數但未填正股每股成本：系統不猜測整體持股盈虧，請補填正股腿或僅檢視期權權利金。")

    # 3. Common numerical & input traps
    if multiplier != Decimal("100") and multiplier > ZERO and opt_legs:
        yellow_items.append(f"非標準合約乘數（Multiplier = {multiplier}）：標準美股期權通常為 100，請核對合約規格。")

    strikes = [d(l.get("strike", 0), ZERO) for l in opt_legs if l.get("strike") not in (None, "")]
    if len(opt_legs) == 2 and opt_legs[0].get("right") == opt_legs[1].get("right") and opt_legs[0].get("side") != opt_legs[1].get("side"):
        w = abs(d(opt_legs[0].get("strike", 0), ZERO) - d(opt_legs[1].get("strike", 0), ZERO))
        if w > ZERO and price >= w * Decimal("5") and price >= Decimal("50"):
            yellow_items.append(
                f"疑似填錯單位：你填了每股 ${price}，遠高於價差闊度 ${w}。請核對是否誤將「成張單總金額」當作「每股價格」（例如總額 $200 應填每股 $2.00）。"
            )
    if strikes and price > ZERO:
        min_k = min(strikes)
        if spot_price and spot_price > ZERO and abs(price - spot_price) <= spot_price * Decimal("0.08") and len(opt_legs) >= 1:
            yellow_items.append(f"疑似將正股價（${spot_price}）誤當作期權金（${price}），請核對每股期權金報價！")
        elif price >= min_k and recognized.get("strategy_code") in ("S01", "S02", "S03", "S04", "S06", "S07", "S08", "S09", "S10", "IRON_BUTTERFLY", "SHORT_PUT"):
            yellow_items.append(f"期權金（${price}）高於或等於行使價（${min_k}），請核對是否將「正股股價」或「成張單總金額」誤填在每股期權金欄！")

    # 4. Expiry / 0DTE / Settlement Session checks
    if payoff.get("is_0dte"):
        yellow_items.append("0DTE 當日到期警告：Gamma 與到期夾腿（Pin Risk）極高，並請核對所屬 AM/PM 結算及最後交易時間。")
    if recognized.get("settlement_session") == "UNKNOWN" and opt_legs:
        yellow_items.append("結算時段（AM / PM）未確認：請人工核對券商合約規格與最後交易時間，切勿假設所有期權在同一時間停止交易。")
    if recognized.get("strategy_code") == "CUSTOM":
        yellow_items.append("目前為「自訂組合／待核對」，請逐腿核對行使價、方向及券商保證金。")
    if payoff.get("fee_exceeds_max_profit"):
        yellow_items.append(f"開平總費用（${q2(total_fees)}）高於或等於理論最大毛利，扣費後淨利為負或零！")

    # 5. Last Price warning
    if (price_source or "").upper() == "LAST":
        yellow_items.append("切勿將 Last Price（最後成交價）當作實際可成交價！期權流動性價差較大，落單前請以券商實時 Bid / Ask / Mid 報價為準。")
    else:
        info_items.append("落單前請以券商實時 Bid / Ask 報價核對，切勿單靠 Last Price 當作保證成交價。")

    # Determine 3-tier status
    if red_items:
        level = "RED"
        title = "🔴 紅色警示：方向矛盾或計算無效（已停止輸出損益及平倉價）"
        disclaimer = "請先修正方向、行使價、到期日或收付口徑，系統不會靜默修改你的真實輸入。"
    elif yellow_items:
        level = "YELLOW"
        title = "🟡 黃色提示：資料不足或需要額外核對"
        disclaimer = "請逐項確認上方黃色提醒（如現金／持股擔保、0DTE、AM/PM 結算或報價口徑）後再作決定。"
    else:
        level = "GREEN"
        title = "🟢 綠色：結構核對通過"
        disclaimer = "綠色只代表輸入結構通過核對，不代表交易安全或值得買入。"

    return {
        "level": level,
        "title": title,
        "disclaimer": disclaimer,
        "red_items": red_items,
        "yellow_items": yellow_items,
        "info_items": info_items,
    }
