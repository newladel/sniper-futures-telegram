from typing import Any, Dict, List, Optional
import math
from .analysis import atr_series, evaluate_core_signal_at, structure_score_at
from .market import TF_SECONDS


def run_backtest(
    bars: List[Dict[str, Any]],
    timeframe: str,
    htf2_bars: Optional[List[Dict[str, Any]]] = None,
    htf3_bars: Optional[List[Dict[str, Any]]] = None,
    tf2: Optional[str] = None,
    tf3: Optional[str] = None,
    look: int = 40,
    threshold: float = 1.8,
    be_after_tp1: bool = True,
    fee_per_side: float = 0.0005,
    slip_rate: float = 0.0002,
    funding_8h: float = 0.0001,
) -> Dict[str, Any]:
    """No-look-ahead multi-timeframe backtest matching live SNIPER Pure Price Action engine."""
    if len(bars) < 180:
        raise ValueError(f"Chỉ tải được {len(bars)} nến, cần ít nhất 180 nến.")

    base_ms = TF_SECONDS[timeframe] * 1000
    htf2_ms = TF_SECONDS.get(tf2 or "", 0) * 1000
    htf3_ms = TF_SECONDS.get(tf3 or "", 0) * 1000

    atr_main = atr_series(bars, 14)
    atr_htf2 = atr_series(htf2_bars, 14) if htf2_bars and len(htf2_bars) >= 120 else None
    atr_htf3 = atr_series(htf3_bars, 14) if htf3_bars and len(htf3_bars) >= 120 else None

    trades = []
    i = 125
    p2, p3 = 119, 119

    while i < len(bars) - look:
        cur_close_ms = bars[i]["time"] + base_ms
        mtf2_sc, mtf3_sc = None, None
        if htf2_bars and atr_htf2 and htf2_ms > 0:
            while p2 + 1 < len(htf2_bars) and htf2_bars[p2 + 1]["time"] + htf2_ms <= cur_close_ms:
                p2 += 1
            if p2 >= 119 and htf2_bars[p2]["time"] + htf2_ms <= cur_close_ms:
                mtf2_sc = structure_score_at(htf2_bars, p2, atr_htf2)
        if htf3_bars and atr_htf3 and htf3_ms > 0:
            while p3 + 1 < len(htf3_bars) and htf3_bars[p3 + 1]["time"] + htf3_ms <= cur_close_ms:
                p3 += 1
            if p3 >= 119 and htf3_bars[p3]["time"] + htf3_ms <= cur_close_ms:
                mtf3_sc = structure_score_at(htf3_bars, p3, atr_htf3)

        has_mtf = bool((mtf2_sc and mtf2_sc.get("valid")) or (mtf3_sc and mtf3_sc.get("valid")))
        ev = evaluate_core_signal_at(
            bars,
            i,
            atr_main,
            tf=timeframe,
            mtf2=mtf2_sc,
            mtf3=mtf3_sc,
            custom_thresh=threshold,
            require_mtf=has_mtf,
        )
        if not ev["valid"] or not ev["enter"] or not ev["direction"]:
            i += 1
            continue

        d = ev["direction"]
        entry_bar = bars[i + 1]
        entry = entry_bar["open"]
        av = atr_main[i] or entry * 0.01
        risk = av * (1.2 if ev["reg"].get("type") == "range" else 1.5)
        if not (entry > 0 and risk > 0):
            i += 1
            continue

        active_sl = entry - d * risk
        tp1 = entry + d * 1.5 * risk
        tp2 = entry + d * 2.5 * risk
        remaining = 1.0
        gross_r = 0.0
        result = "timeout"
        exit_time = entry_bar["time"]
        exit_idx = i + 1
        tp1_hit = False
        exit_price = entry
        mfe, mae = 0.0, 0.0

        end_j = min(i + look, len(bars) - 1)
        for j in range(i + 1, end_j + 1):
            c = bars[j]
            fav = c["high"] if d == 1 else c["low"]
            adv = c["low"] if d == 1 else c["high"]
            mfe = max(mfe, d * (fav - entry) / risk)
            mae = min(mae, d * (adv - entry) / risk)

            hit_sl = c["low"] <= active_sl if d == 1 else c["high"] >= active_sl
            hit_2 = c["high"] >= tp2 if d == 1 else c["low"] <= tp2
            hit_1 = c["high"] >= tp1 if d == 1 else c["low"] <= tp1

            if hit_sl:
                fill = min(active_sl, c["open"]) if d == 1 else max(active_sl, c["open"])
                gross_r += remaining * (d * (fill - entry) / risk)
                exit_price, exit_time, exit_idx = fill, c["time"], j
                result = ("TP1→BE" if be_after_tp1 else "TP1→SL") if tp1_hit else "SL"
                remaining = 0.0
                break
            if hit_2:
                if not tp1_hit:
                    gross_r += 0.5 * 1.5
                    remaining = 0.5
                    tp1_hit = True
                gross_r += remaining * 2.5
                exit_price, exit_time, exit_idx = tp2, c["time"], j
                result = "TP2"
                remaining = 0.0
                break
            if hit_1 and not tp1_hit:
                gross_r += 0.5 * 1.5
                remaining = 0.5
                tp1_hit = True
                result = "TP1"
                if be_after_tp1:
                    active_sl = entry
            if j == end_j:
                gross_r += remaining * (d * (c["close"] - entry) / risk)
                exit_price, exit_time, exit_idx = c["close"], c["time"], j
                result = "TP1→timeout" if tp1_hit else "timeout"
                remaining = 0.0

        held_hours = max(0.0, (exit_time - entry_bar["time"]) / 3_600_000)
        funding_events = int(held_hours // 8)
        entry_cost = (fee_per_side + slip_rate) * entry / risk
        exit_cost = (fee_per_side + slip_rate) * (0.5 * tp1 + 0.5 * exit_price if tp1_hit else exit_price) / risk
        funding_r = funding_events * funding_8h * entry / risk * (1 if d == 1 else -1)
        costs = entry_cost + exit_cost + funding_r
        net_r = gross_r - costs
        trades.append(
            {
                "time": entry_bar["time"],
                "exit_time": exit_time,
                "dir": d,
                "entry": entry,
                "exit": exit_price,
                "result": result,
                "r": net_r,
                "gross_r": gross_r,
                "costs": costs,
                "mfe": mfe,
                "mae": mae,
            }
        )
        i = max(i + 1, exit_idx)

    total_r = 0.0
    peak, dd = 0.0, 0.0
    gw, gl, wins, losses, sw, sl_sum = 0.0, 0.0, 0, 0, 0.0, 0.0
    long_n, long_r, short_n, short_r = 0, 0.0, 0, 0.0
    streak, max_streak = 0, 0
    curve = [0.0]

    for t in trades:
        total_r += t["r"]
        peak = max(peak, total_r)
        dd = min(dd, total_r - peak)
        curve.append(total_r)
        if t["dir"] == 1:
            long_n += 1
            long_r += t["r"]
        else:
            short_n += 1
            short_r += t["r"]
        if t["r"] > 0:
            wins += 1
            gw += t["r"]
            sw += t["r"]
            streak = 0
        elif t["r"] < 0:
            losses += 1
            gl += abs(t["r"])
            sl_sum += t["r"]
            streak += 1
            max_streak = max(max_streak, streak)

    n = len(trades)
    pf = (gw / gl) if gl > 0 else (math.inf if gw > 0 else 0.0)
    return {
        "bars_count": len(bars),
        "start_time": bars[0]["time"],
        "end_time": bars[-1]["time"],
        "trades_count": n,
        "total_r": total_r,
        "win_rate": (wins / n * 100) if n else 0.0,
        "profit_factor": pf,
        "expectancy": (total_r / n) if n else 0.0,
        "avg_win": (sw / wins) if wins else 0.0,
        "avg_loss": (-sl_sum / losses) if losses else 0.0,
        "avg_mfe": (sum(t["mfe"] for t in trades) / n) if n else 0.0,
        "avg_mae": (sum(t["mae"] for t in trades) / n) if n else 0.0,
        "max_drawdown": dd,
        "total_costs": sum(t["costs"] for t in trades),
        "max_loss_streak": max_streak,
        "long_n": long_n,
        "long_r": long_r,
        "short_n": short_n,
        "short_r": short_r,
        "wins": wins,
        "losses": losses,
        "evens": n - wins - losses,
        "equity_curve": curve,
        "trades": trades,
        "htf2_used": bool(atr_htf2),
        "htf3_used": bool(atr_htf3),
    }
