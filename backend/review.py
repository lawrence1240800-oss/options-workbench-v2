from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Optional

from .money import ZERO, current_ny_date, d, ny_week_start_for_date, q2


def _compute_stats_for_units(units: List[Dict[str, Any]], label: str) -> Dict[str, Any]:
    """Compute rigorous performance metrics on completed units ONLY (never counting partial closes as multiple wins,
    never including deposits/withdrawals in performance, labeling drawdown as '已實現曲線回撤').
    """
    completed = [u for u in units if u["is_completed"]]
    n = len(completed)
    if n == 0:
        return {
            "level": label,
            "sample_size": 0,
            "total_units_including_open": len(units),
            "win_count": 0,
            "loss_count": 0,
            "breakeven_count": 0,
            "win_rate_pct": None,
            "avg_win": None,
            "avg_loss": None,
            "payoff_ratio": None,
            "profit_factor": None,
            "avg_net_pnl": None,
            "total_realized_net_pnl": "0.00",
            "max_consecutive_losses": 0,
            "max_realized_curve_drawdown": "0.00",
            "drawdown_label": "已實現曲線回撤（欠每日權益，不含未實現及出入金）",
            "total_fees": str(q2(sum((u["fees"] for u in units), ZERO))),
            "avg_holding_days": None,
            "sop_adherence_pct": None,
            "sop_denominator": 0,
            "sop_missing_count": n,
        }

    # Sort chronologically by close date for consecutive losses & realized drawdown curve
    completed_sorted = sorted(completed, key=lambda x: (x["closed_date"] or "", x["id"]))
    wins = [u["net_pnl"] for u in completed_sorted if u["net_pnl"] > ZERO]
    losses = [u["net_pnl"] for u in completed_sorted if u["net_pnl"] < ZERO]
    breakevens = [u["net_pnl"] for u in completed_sorted if u["net_pnl"] == ZERO]

    win_rate = q2((Decimal(len(wins)) / Decimal(n)) * Decimal("100"))
    avg_win = q2(sum(wins, ZERO) / Decimal(len(wins))) if wins else None
    avg_loss = q2(sum(losses, ZERO) / Decimal(len(losses))) if losses else None
    payoff_ratio = q2(avg_win / abs(avg_loss)) if (avg_win is not None and avg_loss is not None and avg_loss != ZERO) else None

    gross_win_sum = sum(wins, ZERO)
    gross_loss_abs = abs(sum(losses, ZERO))
    profit_factor = q2(gross_win_sum / gross_loss_abs) if gross_loss_abs > ZERO else (Decimal("999.99") if gross_win_sum > ZERO else None)

    total_net = sum((u["net_pnl"] for u in completed_sorted), ZERO)
    avg_net = q2(total_net / Decimal(n))
    total_fees = sum((u["fees"] for u in completed_sorted), ZERO)

    # Max consecutive losses & max realized equity curve drawdown
    cur_streak = 0
    max_streak = 0
    cum = ZERO
    peak = ZERO
    max_dd = ZERO
    for u in completed_sorted:
        if u["net_pnl"] < ZERO:
            cur_streak += 1
            max_streak = max(max_streak, cur_streak)
        else:
            cur_streak = 0
        cum += u["net_pnl"]
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd

    # Holding days
    hold_days = [u["holding_days"] for u in completed_sorted if u["holding_days"] is not None]
    avg_hold = q2(Decimal(sum(hold_days)) / Decimal(len(hold_days))) if hold_days else None

    # SOP adherence
    sop_known = [u["followed_sop"] for u in completed_sorted if u["followed_sop"] is not None]
    sop_missing = n - len(sop_known)
    sop_pct = q2((Decimal(sum(1 for s in sop_known if s)) / Decimal(len(sop_known))) * Decimal("100")) if sop_known else None

    return {
        "level": label,
        "sample_size": n,
        "total_units_including_open": len(units),
        "win_count": len(wins),
        "loss_count": len(losses),
        "breakeven_count": len(breakevens),
        "win_rate_pct": str(win_rate),
        "avg_win": str(avg_win) if avg_win is not None else None,
        "avg_loss": str(avg_loss) if avg_loss is not None else None,
        "payoff_ratio": str(payoff_ratio) if payoff_ratio is not None else None,
        "profit_factor": str(profit_factor) if profit_factor is not None else None,
        "avg_net_pnl": str(avg_net),
        "total_realized_net_pnl": str(q2(total_net)),
        "max_consecutive_losses": max_streak,
        "max_realized_curve_drawdown": str(q2(max_dd)),
        "drawdown_label": "已實現曲線回撤（欠每日權益，不含未實現及出入金）",
        "total_fees": str(q2(total_fees)),
        "avg_holding_days": str(avg_hold) if avg_hold is not None else None,
        "sop_adherence_pct": str(sop_pct) if sop_pct is not None else None,
        "sop_denominator": len(sop_known),
        "sop_missing_count": sop_missing,
    }


def get_review_analytics(
    conn: sqlite3.Connection,
    account_id: str,
    pool_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Dual-tier review analytics:
    1. Trade-level (completed trades only; partial closes aggregated into their parent trade!)
    2. Chain-level (full Roll / Wheel chains grouped by root_trade_id!)
    3. Comparisons: pool template (Lazy vs Advanced), symbol (XSP vs SPY vs other), strategy, entry Delta, DTE, SOP adherence.
    """
    sql = "SELECT * FROM trades WHERE account_id = ? AND status != 'VOID'"
    params: List[Any] = [account_id]
    if pool_id:
        sql += " AND pool_id = ?"
        params.append(pool_id)
    trades = conn.execute(sql, params).fetchall()

    pool_map = {
        r["id"]: dict(r)
        for r in conn.execute("SELECT id, name, template_code FROM capital_pools WHERE account_id = ?", (account_id,)).fetchall()
    }

    trade_units: List[Dict[str, Any]] = []
    chains_map: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for tr in trades:
        tid = tr["id"]
        matches = conn.execute("SELECT realized_net_pnl, realized_date_ny FROM lot_matches WHERE trade_id = ?", (tid,)).fetchall()
        execs = conn.execute("SELECT total_fees FROM executions WHERE trade_id = ? AND is_void = 0", (tid,)).fetchall()
        rev = conn.execute("SELECT followed_sop FROM reviews WHERE trade_id = ?", (tid,)).fetchone()
        notes = json.loads(tr["notes_json"] or "{}")

        is_completed = tr["status"] in ("CLOSED", "EXPIRED", "ASSIGNED", "EXERCISED")
        net_pnl = sum((d(m["realized_net_pnl"]) for m in matches), ZERO)
        fees = sum((d(e["total_fees"]) for e in execs), ZERO)
        open_d_str = tr["opened_at_utc"][:10]
        closed_d_str = (matches[-1]["realized_date_ny"] if matches else (tr["closed_at_utc"][:10] if tr["closed_at_utc"] else None))
        hold_days = None
        if open_d_str and closed_d_str:
            try:
                hold_days = max(0, (date.fromisoformat(closed_d_str) - date.fromisoformat(open_d_str)).days)
            except Exception:
                hold_days = None

        followed_sop = None
        if rev and rev["followed_sop"] is not None:
            followed_sop = bool(rev["followed_sop"])
        elif "followed_sop" in notes and notes["followed_sop"] is not None:
            followed_sop = bool(notes["followed_sop"])

        pool_meta = pool_map.get(tr["pool_id"], {})
        unit = {
            "id": tid,
            "root_trade_id": tr["root_trade_id"],
            "is_completed": is_completed,
            "net_pnl": net_pnl,
            "fees": fees,
            "closed_date": closed_d_str,
            "holding_days": hold_days,
            "followed_sop": followed_sop,
            "symbol": tr["symbol"],
            "strategy_code": tr["strategy_code"],
            "pool_group": (
                "懶人版" if str(pool_meta.get("template_code", "")).startswith("LAZY")
                else ("進階版" if str(pool_meta.get("template_code", "")).startswith("ADV") else (pool_meta.get("name") or "未分池"))
            ),
            "entry_delta": notes.get("entry_delta"),
            "entry_dte": notes.get("entry_dte"),
        }
        trade_units.append(unit)
        chains_map[tr["root_trade_id"]].append(unit)

    # Build chain-level units
    chain_units: List[Dict[str, Any]] = []
    for root_id, members in chains_map.items():
        all_done = all(m["is_completed"] for m in members)
        chain_pnl = sum((m["net_pnl"] for m in members), ZERO)
        chain_fees = sum((m["fees"] for m in members), ZERO)
        closed_dates = [m["closed_date"] for m in members if m["closed_date"]]
        sops = [m["followed_sop"] for m in members if m["followed_sop"] is not None]
        chain_units.append(
            {
                "id": root_id,
                "is_completed": all_done,
                "net_pnl": chain_pnl,
                "fees": chain_fees,
                "closed_date": max(closed_dates) if closed_dates else None,
                "holding_days": sum((m["holding_days"] or 0) for m in members) if all_done else None,
                "followed_sop": all(sops) if sops else None,
            }
        )

    # Comparison breakdowns (completed trades)
    def group_compare(key_fn) -> List[Dict[str, Any]]:
        buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for u in trade_units:
            buckets[key_fn(u)].append(u)
        res = []
        for k, items in sorted(buckets.items()):
            st = _compute_stats_for_units(items, k)
            res.append(
                {
                    "group": k,
                    "sample_size": st["sample_size"],
                    "win_rate_pct": st["win_rate_pct"],
                    "total_realized_net_pnl": st["total_realized_net_pnl"],
                    "avg_net_pnl": st["avg_net_pnl"],
                    "profit_factor": st["profit_factor"],
                }
            )
        return res

    def delta_bucket(u: Dict[str, Any]) -> str:
        val = u.get("entry_delta")
        if val is None or val == "":
            return "未填寫 |Delta|"
        ad = abs(float(val))
        if ad < 0.18:
            return "|Delta| < 0.18（保守）"
        if ad <= 0.25:
            return "|Delta| 0.18–0.25（標準）"
        if ad <= 0.50:
            return "|Delta| 0.25–0.50（進取）"
        return "|Delta| > 0.50（深度/LEAPS）"

    def dte_bucket(u: Dict[str, Any]) -> str:
        val = u.get("entry_dte")
        if val is None or val == "":
            return "未填寫 DTE"
        dv = int(float(val))
        if dv <= 21:
            return "≤ 21 DTE"
        if dv <= 45:
            return "22–45 DTE"
        if dv <= 90:
            return "46–90 DTE"
        return "> 90 DTE（長天期/LEAPS）"

    return {
        "trade_level": _compute_stats_for_units(trade_units, "完整交易層（分批平倉合併為一筆交易）"),
        "chain_level": _compute_stats_for_units(chain_units, "整段 Roll／Wheel 層"),
        "comparisons": {
            "by_pool_group": group_compare(lambda u: u["pool_group"]),
            "by_symbol": group_compare(lambda u: u["symbol"]),
            "by_strategy": group_compare(lambda u: u["strategy_code"]),
            "by_entry_delta": group_compare(delta_bucket),
            "by_entry_dte": group_compare(dte_bucket),
            "by_sop_adherence": group_compare(
                lambda u: "跟足 SOP" if u["followed_sop"] is True else ("有違規／例外" if u["followed_sop"] is False else "未填寫")
            ),
        },
        "note": "僅以已完成交易計算勝率，分批平倉不計為多次勝利；出入金不計入績效。",
    }


def get_calendar_and_statements(
    conn: sqlite3.Connection,
    account_id: str,
    pool_id: Optional[str] = None,
    year: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    *, snapshot=None,
) -> Dict[str, Any]:
    """Calendar & Monthly Statement strictly by realized_date_ny (daily/weekly/monthly/YTD/custom),
    PLUS separate analysis by first_open_month!
    """
    if snapshot is not None:
        if snapshot["acc"]["id"] != account_id:
            raise ValueError("Account mismatch")
        rows = (dict(m, first_open_month=t["first_open_month"])
                for t in snapshot["trades"] if not pool_id or t["pool_id"] == pool_id
                for m in t["qa_matches"] or []
                if (not start_date or m["realized_date_ny"] >= start_date)
                and (not end_date or m["realized_date_ny"] <= end_date))
        return _calendar_from_rows(rows, year)
    sql = """
        SELECT lm.realized_net_pnl, lm.realized_gross_pnl, lm.allocated_open_fee, lm.close_fee,
               lm.realized_date_ny, t.first_open_month, t.symbol, t.strategy_code, t.id AS trade_id
        FROM lot_matches lm
        JOIN trades t ON t.id = lm.trade_id
        WHERE lm.account_id = ?
    """
    params: List[Any] = [account_id]
    if pool_id:
        sql += " AND t.pool_id = ?"
        params.append(pool_id)
    if start_date:
        sql += " AND lm.realized_date_ny >= ?"
        params.append(start_date)
    if end_date:
        sql += " AND lm.realized_date_ny <= ?"
        params.append(end_date)
    rows = conn.execute(sql, params).fetchall()

    return _calendar_from_rows(rows, year)


def _calendar_from_rows(rows, year):
    target_year = str(year or int(current_ny_date()[:4]))
    daily: Dict[str, Decimal] = defaultdict(lambda: ZERO)
    weekly: Dict[str, Decimal] = defaultdict(lambda: ZERO)
    monthly: Dict[str, Decimal] = defaultdict(lambda: ZERO)
    by_first_open_month: Dict[str, Decimal] = defaultdict(lambda: ZERO)
    ytd_total = ZERO
    period_total = ZERO
    total_fees_in_period = ZERO

    for r in rows:
        rd = r["realized_date_ny"]
        net = d(r["realized_net_pnl"])
        fees = d(r["allocated_open_fee"]) + d(r["close_fee"])
        daily[rd] += net
        weekly[ny_week_start_for_date(rd)] += net
        monthly[rd[:7]] += net
        by_first_open_month[r["first_open_month"]] += net
        period_total += net
        total_fees_in_period += fees
        if rd.startswith(target_year):
            ytd_total += net

    return {
        "year": target_year,
        "period_realized_net_pnl": str(q2(period_total)),
        "ytd_realized_net_pnl": str(q2(ytd_total)),
        "period_realized_fees": str(q2(total_fees_in_period)),
        "daily": [{"date": k, "realized_net_pnl": str(q2(v))} for k, v in sorted(daily.items())],
        "weekly": [{"ny_week_start": k, "realized_net_pnl": str(q2(v))} for k, v in sorted(weekly.items())],
        "monthly": [{"month": k, "realized_net_pnl": str(q2(v))} for k, v in sorted(monthly.items())],
        "by_first_open_month": [{"first_open_month": k, "realized_net_pnl": str(q2(v))} for k, v in sorted(by_first_open_month.items())],
    }
