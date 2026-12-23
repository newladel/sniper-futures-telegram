t[Dict[str, Any]]] = None,
    bars_5m: Optional[List[Dict[str, Any]]] = None,
    tf2_name: Optional[str] = None,
    tf3_name: Optional[str] = None,
    flow: Optional[Dict[str, Any]] = None,
    btc_bars: Optional[List[Dict[str, Any]]] = None,
    fng: Optional[Dict[str, Any]] = None,
    quote_volume: float = 0.0,
    leverage: int = 3,
    allow_wait: bool = True,
) -> Optional[Signal]:
    if len(bars_main) < 130:
        return None
    atr_arr = atr_series(bars_main, 14)
    av = last_valid(atr_arr)
    if not av or av <= 0:
        return None

    mtf2 = structure_score(bars_mtf2) if bars_mtf2 and len(bars_mtf2) >= 120 else None
    mtf3 = structure_score(bars_mtf3) if bars_mtf3 and len(bars_mtf3) >= 120 else None

    btc_corr = None
    if btc_bars and len(btc_bars) >= 130 and symbol not in ("BTC/USDT:USDT", "BTCUSDT", "BTC-USDT-SWAP"):
        bmap = {b["time"]: b["close"] for b in btc_bars}
        ab, aa = [], []
        for b in bars_main[-100:]:
            bp = bmap.get(b["time"])
            if bp is not None:
                ab.append(bp)
                aa.append(b["close"])
        if len(ab) >= 30:
            btc_corr = {"corr": pearson(log_returns(ab), log_returns(aa)), "btc_score": structure_score(btc_bars)["score"]}

    fng_score = (fng.get("score") or 0.0) if (fng and timeframe in ("1h", "4h", "1d")) else 0.0
    ev = evaluate_core_signal_at(
        bars_main,
        len(bars_main) - 1,
        atr_arr,
        tf=timeframe,
        mtf2=mtf2,
        mtf3=mtf3,
        flow=flow,
        btc_corr=btc_corr,
        fng_score=fng_score,
        require_mtf=True,
    )
    if not ev["valid"]:
        return None

    clamped = ev["clamped"]
    direction = ev["direction"]
    bias_dir = direction if direction != 0 else (1 if clamped >= 0 else -1)
    side = "LONG" if direction > 0 else ("SHORT" if direction < 0 else "WAIT")
    if side == "WAIT" and not allow_wait:
        return None

    entry = bars_main[-1]["close"]
    sl, risk, sl_basis = compute_realistic_stop_loss(bias_dir, entry, bars_main, av, ev["reg"])
    tp1, tp1_src, tp2, tp2_src = build_structural_targets(bias_dir, entry, risk, bars_main, av, ev["vp"])
    sl_pct = risk / entry * 100
    rr1 = abs(tp1 - entry) / risk if risk > 0 else 0.0
    rr2 = abs(tp2 - entry) / risk if risk > 0 else 0.0
    liq_3x = estimate_liquidation_price(bias_dir, entry, leverage, 0.005)
    zones = entry_zones(bias_dir, entry, bars_main)
    fib = fibonacci_context(bars_main, bias_dir)

    last_swing = ev["base"]["last_low"] if bias_dir == 1 else ev["base"]["last_high"]
    c5_ok, c5_label, c5_reason = evaluate_5m_confirmation(
        bars_5m if bars_5m is not None else [], "LONG" if bias_dir == 1 else "SHORT", last_swing
    )

    frames_n = len(ev["valid_frames"])
    aligned = ev["aligned"]
    mtf_ratio = aligned / frames_n if frames_n else 0.0
    atr_pct = ev["reg"]["atr_pct"]
    liq_pts = min(15.0, max(0.0, math.log10(max(1.0, (quote_volume or 5_000_000) / 1_000_000)) * 5.0))
    quality = int(round(max(0.0, min(100.0, min(45.0, abs(clamped) * 7.5) + mtf_ratio * 25.0 + liq_pts + (10.0 if 0.2 <= atr_pct <= 5.0 else 0.0)))))

    taker5 = flow.get("taker_ratio_5m") if flow else None
    flow_conflict = bool(
        direction != 0 and taker5 is not None and ((direction > 0 and taker5 < 0.85) or (direction < 0 and taker5 > 1.15))
    )
    if flow:
        completeness = sum(1 for k in ("oi_change_5m", "taker_ratio_5m", "funding") if flow.get(k) is not None)
        quality = min(100, quality + completeness * 2 + (3 if abs(flow.get("score") or 0) > 0.25 else 0))

    frames_agree = frames_n >= 2 and aligned == frames_n
    regime_ok = ev["reg"]["type"] not in ("range", "squeeze", "unknown") or abs(ev["base"]["sweep_score"]) > 0
    vol_ok = 0.15 <= atr_pct <= 3.5
    reward_ok = rr1 >= 1.5
    ready = bool(
        side != "WAIT"
        and quality >= 70
        and frames_agree
        and vol_ok
        and regime_ok
        and c5_ok
        and not flow_conflict
        and reward_ok
        and not ev["low_atr_block"]
    )

    reasons = []
    if side == "WAIT":
        reasons.append(f"điểm {clamped:+.2f} chưa đạt ngưỡng ±{ev['min_thresh']:.1f}")
    if ev["low_atr_block"]:
        reasons.append("ATR% quá thấp (<0.12%)")
    if not frames_agree:
        reasons.append(f"MTF chưa đồng thuận ({aligned}/{frames_n})")
    if not vol_ok:
        reasons.append(f"ATR {atr_pct:.2f}% ngoài 0.15–3.5%")
    if not regime_ok:
        reasons.append("sideway/nén chưa sweep")
    if flow_conflict:
        reasons.append(f"Taker 5m ({taker5:.2f}) ngược hướng")
    if not c5_ok:
        reasons.append(c5_reason)
    if not reward_ok:
        reasons.append(f"TP1 chỉ đạt {rr1:.2f}R (<1.5R)")
    if quality < 70:
        reasons.append(f"điểm xếp hạng {quality} < 70")

    mtf_details = [{"tf": timeframe, "score": ev["base"]["score"], "regime": ev["reg"]["type"], "detail": ev["base"]["detail"]}]
    if mtf2 and tf2_name:
        mtf_details.append({"tf": tf2_name, "score": mtf2["score"], "regime": mtf2["regime"]["type"], "detail": mtf2["detail"]})
    if mtf3 and tf3_name:
        mtf_details.append({"tf": tf3_name, "score": mtf3["score"], "regime": mtf3["regime"]["type"], "detail": mtf3["detail"]})

    pats = ", ".join(p["name"] for p in ev["patterns"]) if ev["patterns"] else "Không có mẫu nến nổi bật"

    return Signal(
        exchange=exchange,
        symbol=symbol,
        timeframe=timeframe,
        side=side,
        quality=quality,
        score=round(clamped, 3),
        entry=entry,
        sl=sl,
        tp1=tp1,
        tp2=tp2,
        risk=risk,
        sl_pct=sl_pct,
        rr1=rr1,
        rr2=rr2,
        liq_3x=liq_3x,
        atr_pct=atr_pct,
        aligned=aligned,
        frames=frames_n,
        regime=ev["reg"]["type"],
        efficiency=ev["reg"]["efficiency"],
        structure=ev["base"]["detail"],
        sweep=ev["base"]["sweep_detail"],
        candle=pats,
        funding=flow.get("funding") if flow else None,
        ready=ready,
        reason="Đủ điều kiện SNIPER" if ready else " · ".join(reasons),
        candle_time=bars_main[-1]["time"],
        sl_basis=sl_basis,
        tp1_source=tp1_src,
        tp2_source=tp2_src,
        confirm_5m_label=c5_label,
        confirm_5m_ok=c5_ok,
        confirm_5m_reason=c5_reason,
        zones=zones,
        vp=ev["vp"],
        vd=ev["vd"],
        fib=fib,
        btc_corr=btc_corr,
        fng=fng,
        flow=flow,
        mtf_details=mtf_details,
        breakdown=ev["breakdown"],
        min_thresh=ev["min_thresh"],
        low_atr_block=ev["low_atr_block"],
        quote_volume=quote_volume,
    )


def calculate_risk(
    capital: float,
    risk_pct: float,
    lev: float,
    entry: float,
    stop: float,
    side: str,
    fee_rate: float = 0.0005,
    slip_rate: float = 0.0002,
) -> Dict[str, Any]:
    s = side.upper()
    if capital <= 0 or risk_pct <= 0 or lev < 1 or entry <= 0 or stop <= 0:
        return {"error": "Thông số phải lớn hơn 0 (đòn bẩy ≥ 1)."}
    if s == "LONG" and stop >= entry:
        return {"error": "Với LONG, Stop Loss phải thấp hơn Entry."}
    if s == "SHORT" and stop <= entry:
        return {"error": "Với SHORT, Stop Loss phải cao hơn Entry."}
    direction = 1 if s == "LONG" else -1
    dist = abs(entry - stop)
    cost_per_unit = entry * (fee_rate * 2 + slip_rate * 2)
    risk_budget = capital * risk_pct / 100.0
    qty = risk_budget / (dist + cost_per_unit)
    notional = qty * entry
    margin = notional / lev
    liq = estimate_liquidation_price(s, entry, lev, 0.005)
    liq_before_sl = (liq >= stop) if s == "LONG" else (liq <= stop)
    targets = [(r, entry + direction * dist * r, qty * dist * r - qty * cost_per_unit) for r in (1.0, 1.5, 2.0, 2.5, 3.0)]
    return {
        "error": None,
        "side": s,
        "qty": qty,
        "notional": notional,
        "margin": margin,
        "margin_pct": margin / capital * 100,
        "risk_budget": risk_budget,
        "sl_pct": dist / entry * 100,
        "fee_usd": qty * cost_per_unit,
        "liq_price": liq,
        "liq_before_sl": liq_before_sl,
        "targets": targets,
    }
