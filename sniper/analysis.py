from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple
import math


@dataclass
class Signal:
    exchange: str
    symbol: str
    timeframe: str
    side: str  # LONG / SHORT / WAIT
    quality: int
    score: float
    entry: float
    sl: float
    tp1: float
    tp2: float
    risk: float
    sl_pct: float
    rr1: float
    rr2: float
    liq_3x: Optional[float]
    atr_pct: float
    aligned: int
    frames: int
    regime: str
    efficiency: float
    structure: str
    sweep: str
    candle: str
    funding: Optional[float]
    ready: bool
    reason: str
    candle_time: int
    sl_basis: str = ""
    tp1_source: str = ""
    tp2_source: str = ""
    confirm_5m_label: str = ""
    confirm_5m_ok: bool = False
    confirm_5m_reason: str = ""
    zones: Optional[Dict[str, Tuple[float, float]]] = None
    vp: Optional[Dict[str, Any]] = None
    vd: Optional[Dict[str, Any]] = None
    fib: Optional[Dict[str, Any]] = None
    btc_corr: Optional[Dict[str, float]] = None
    fng: Optional[Dict[str, Any]] = None
    flow: Optional[Dict[str, Any]] = None
    mtf_details: List[Dict[str, Any]] = field(default_factory=list)
    breakdown: Dict[str, Any] = field(default_factory=dict)
    min_thresh: float = 1.4
    low_atr_block: bool = False
    quote_volume: float = 0.0

    def to_dict(self):
        return asdict(self)


def fmt_price(x: Optional[float]) -> str:
    if x is None or not math.isfinite(x):
        return "—"
    ax = abs(x)
    if ax >= 1000:
        return f"{x:,.2f}"
    if ax >= 1:
        return f"{x:.4f}"
    return f"{x:.8f}".rstrip("0").rstrip(".")


def atr_series(bars: List[Dict[str, Any]], period: int = 14) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(bars)
    if len(bars) <= period:
        return out
    trs = [None]
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]
        trs.append(max(b["high"] - b["low"], abs(b["high"] - p["close"]), abs(b["low"] - p["close"])))
    val = sum(trs[1 : period + 1]) / period
    out[period] = val
    for i in range(period + 1, len(bars)):
        val = (val * (period - 1) + trs[i]) / period
        out[i] = val
    return out


def last_valid(arr: List[Optional[float]]) -> Optional[float]:
    for x in reversed(arr):
        if x is not None and math.isfinite(x):
            return x
    return None


def log_returns(prices: List[float]) -> List[float]:
    out = []
    for i in range(1, len(prices)):
        if prices[i - 1] > 0 and prices[i] > 0:
            out.append(math.log(prices[i] / prices[i - 1]))
    return out


def pearson(x: List[float], y: List[float]) -> float:
    n = min(len(x), len(y))
    if n < 5:
        return 0.0
    xs, ys = x[-n:], y[-n:]
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    dx = sum((a - mx) ** 2 for a in xs)
    dy = sum((b - my) ** 2 for b in ys)
    den = math.sqrt(dx * dy)
    return num / den if den > 0 else 0.0


def pivots(bars: List[Dict[str, Any]], left: int = 4, right: int = 4):
    highs, lows = [], []
    for i in range(left, len(bars) - right):
        h, l = bars[i]["high"], bars[i]["low"]
        if all(h > bars[j]["high"] for j in range(i - left, i)) and all(
            h > bars[j]["high"] for j in range(i + 1, i + right + 1)
        ):
            highs.append((i, h))
        if all(l < bars[j]["low"] for j in range(i - left, i)) and all(
            l < bars[j]["low"] for j in range(i + 1, i + right + 1)
        ):
            lows.append((i, l))
    return highs, lows


def analyze_structure(bars: List[Dict[str, Any]]):
    hs, ls = pivots(bars, 4, 4)
    if len(hs) < 2 or len(ls) < 2:
        return 0.0, 0, "Chưa đủ swing pivot", None, None
    h0, h1 = hs[-2][1], hs[-1][1]
    l0, l1 = ls[-2][1], ls[-1][1]
    close = bars[-1]["close"]
    bos_up = close > h1
    bos_down = close < l1
    if h1 > h0 and l1 > l0:
        return (2.4 if bos_up else 1.9), 1, ("HH + HL + BOS tăng" if bos_up else "HH + HL (cấu trúc tăng)"), h1, l1
    if h1 < h0 and l1 < l0:
        return (-2.4 if bos_down else -1.9), -1, ("LH + LL + BOS giảm" if bos_down else "LH + LL (cấu trúc giảm)"), h1, l1
    if bos_up:
        return 1.1, 1, "CHoCH / Phá đỉnh swing gần nhất", h1, l1
    if bos_down:
        return -1.1, -1, "CHoCH / Thủng đáy swing gần nhất", h1, l1
    return 0.0, 0, "Sideway / Tích lũy biên độ", h1, l1


def detect_sweep_at(bars: List[Dict[str, Any]], idx: int):
    if idx < 35:
        return 0.0, "Không có sweep rõ ràng"
    hs, ls = pivots(bars[max(0, idx - 60) : idx], 3, 3)
    cur, prev = bars[idx], bars[idx - 1]
    body = abs(cur["close"] - cur["open"])
    rng = cur["high"] - cur["low"]
    if rng <= 0:
        return 0.0, "Biên độ nến bằng 0"
    if ls:
        low = ls[-1][1]
        if cur["low"] < low < cur["close"]:
            wick = min(cur["open"], cur["close"]) - cur["low"]
            if wick > body * 0.8 and cur["close"] >= prev["low"]:
                return 1.15, f"Quét thanh khoản đáy {fmt_price(low)} & rút chân"
    if hs:
        high = hs[-1][1]
        if cur["high"] > high > cur["close"]:
            wick = cur["high"] - max(cur["open"], cur["close"])
            if wick > body * 0.8 and cur["close"] <= prev["high"]:
                return -1.15, f"Quét thanh khoản đỉnh {fmt_price(high)} & từ chối"
    return 0.0, "Chưa ghi nhận quét thanh khoản"


def detect_regime_at(bars: List[Dict[str, Any]], idx: int, atr_arr: List[Optional[float]]):
    if idx < 49:
        return {"type": "unknown", "atr_pct": 0.0, "range_pct": 0.0, "slope_pct": 0.0, "efficiency": 0.0}
    last_atr = atr_arr[idx] or 0.0
    last_close = bars[idx]["close"]
    atr_pct = last_atr / last_close * 100 if last_close > 0 else 0.0
    window = bars[idx - 19 : idx + 1]
    hi = max(b["high"] for b in window)
    lo = min(b["low"] for b in window)
    range_pct = (hi - lo) / last_close * 100 if last_close > 0 else 0.0
    net = window[-1]["close"] - window[0]["close"]
    path = sum(abs(window[k]["close"] - window[k - 1]["close"]) for k in range(1, len(window)))
    efficiency = abs(net) / path if path > 0 else 0.0
    slope_pct = net / window[0]["close"] * 100 if window[0]["close"] > 0 else 0.0
    if efficiency >= 0.32 and abs(slope_pct) > 0.8 and atr_pct > 0.3:
        rtype = "trend-up" if net > 0 else "trend-down"
    elif range_pct < max(1.4, atr_pct * 3.2):
        rtype = "squeeze"
    else:
        rtype = "range"
    return {"type": rtype, "atr_pct": atr_pct, "range_pct": range_pct, "slope_pct": slope_pct, "efficiency": efficiency}


def volume_weight_at(bars: List[Dict[str, Any]], idx: int) -> float:
    if idx < 20:
        return 1.0
    avg = sum(bars[k]["volume"] for k in range(idx - 20, idx)) / 20
    if avg <= 0:
        return 1.0
    r = bars[idx]["volume"] / avg
    if r < 0.5:
        return 0.65
    if r < 0.8:
        return 0.85
    if r > 1.8:
        return 1.25
    if r > 1.3:
        return 1.12
    return 1.0


def volume_delta_at(bars: List[Dict[str, Any]], idx: int) -> Dict[str, Any]:
    if idx < 0 or not bars or bars[idx].get("buy_vol") is None:
        return {"available": False, "score": 0.0, "detail": "Sàn không cung cấp taker volume"}
    look = min(idx + 1, 30)
    b_s = sum(bars[i].get("buy_vol") or 0.0 for i in range(idx - look + 1, idx + 1))
    s_s = sum(max(0.0, bars[i]["volume"] - (bars[i].get("buy_vol") or 0.0)) for i in range(idx - look + 1, idx + 1))
    total = b_s + s_s
    if total <= 0:
        return {"available": False, "score": 0.0, "detail": "Không đủ volume"}
    delta = (b_s - s_s) / total
    n10 = min(idx + 1, 10)
    b10 = sum(bars[i].get("buy_vol") or 0.0 for i in range(idx - n10 + 1, idx + 1))
    s10 = sum(max(0.0, bars[i]["volume"] - (bars[i].get("buy_vol") or 0.0)) for i in range(idx - n10 + 1, idx + 1))
    recent = (b10 - s10) / ((b10 + s10) or 1.0)
    score = 0.0
    if delta > 0.03:
        score += 0.45
    elif delta < -0.03:
        score -= 0.45
    if recent > 0.08 and delta > 0:
        score += 0.35
    if recent < -0.08 and delta < 0:
        score -= 0.35
    buy_pct = b_s / total * 100
    return {
        "available": True,
        "score": score,
        "delta": delta,
        "recent": recent,
        "buy_pct": buy_pct,
        "detail": f"Buy {buy_pct:.1f}% / Sell {100 - buy_pct:.1f}% (30 nến)",
    }


def volume_profile_at(bars: List[Dict[str, Any]], idx: int, buckets: int = 24) -> Optional[Dict[str, Any]]:
    if idx < 49:
        return None
    look = bars[max(0, idx - 199) : idx + 1]
    lo = min(b["low"] for b in look)
    hi = max(b["high"] for b in look)
    if hi <= lo:
        return None
    step = (hi - lo) / buckets
    vols = [0.0] * buckets
    for b in look:
        mid = (b["high"] + b["low"] + b["close"]) / 3
        bi = min(buckets - 1, max(0, int((mid - lo) / step)))
        vols[bi] += b["volume"]
    total = sum(vols)
    if total <= 0:
        return None
    poc_idx = max(range(buckets), key=lambda i: vols[i])
    poc = lo + step * (poc_idx + 0.5)
    sorted_v = sorted([(v, i) for i, v in enumerate(vols)], reverse=True)
    acc = 0.0
    va = set()
    for v, i in sorted_v:
        acc += v
        va.add(i)
        if acc >= total * 0.7:
            break
    val = lo + step * min(va)
    vah = lo + step * (max(va) + 1)
    last_price = bars[idx]["close"]
    if last_price > vah:
        pos = "Trên VAH (Acceptance cao)"
    elif last_price < val:
        pos = "Dưới VAL (Acceptance thấp)"
    else:
        pos = "Trong Value Area"
    return {
        "poc": poc,
        "val": val,
        "vah": vah,
        "position": pos,
        "lo": lo,
        "hi": hi,
        "buckets": [{"price": lo + step * (i + 0.5), "volume": vols[i], "is_poc": i == poc_idx, "in_va": i in va} for i in range(buckets)],
    }


def candle_patterns_at(bars: List[Dict[str, Any]], idx: int) -> List[Dict[str, Any]]:
    out = []
    if idx < 2:
        return out
    b2, b3 = bars[idx - 1], bars[idx]
    body = abs(b3["close"] - b3["open"])
    rng = b3["high"] - b3["low"]
    upper = b3["high"] - max(b3["close"], b3["open"])
    lower = min(b3["close"], b3["open"]) - b3["low"]
    if b2["close"] < b2["open"] and b3["close"] > b3["open"] and b3["close"] > b2["open"] and b3["open"] < b2["close"]:
        out.append({"name": "Bullish Engulfing", "dir": 1})
    if b2["close"] > b2["open"] and b3["close"] < b3["open"] and b3["close"] < b2["open"] and b3["open"] > b2["close"]:
        out.append({"name": "Bearish Engulfing", "dir": -1})
    if rng > 0:
        if lower > body * 2 and upper < body * 0.6:
            out.append({"name": "Hammer / Pinbar đáy", "dir": 1})
        if upper > body * 2 and lower < body * 0.6:
            out.append({"name": "Shooting Star / Pinbar đỉnh", "dir": -1})
        if body / rng < 0.1:
            out.append({"name": "Doji lưỡng lự", "dir": 0})
    return out


def structure_score_at(bars: List[Dict[str, Any]], idx: int, atr_arr: List[Optional[float]]) -> Dict[str, Any]:
    if idx < 120:
        return {"valid": False, "score": 0.0, "detail": "Cần ≥120 nến"}
    sl = bars[max(0, idx - 119) : idx + 1]
    st_score, bias, st_text, last_hi, last_lo = analyze_structure(sl)
    reg = detect_regime_at(bars, idx, atr_arr)
    sw_score, sw_detail = detect_sweep_at(bars, idx)
    score = st_score + sw_score
    if reg["type"] in ("range", "squeeze") and sw_score == 0:
        score *= 0.65
    return {
        "valid": True,
        "score": score,
        "bias": bias,
        "regime": reg,
        "sweep_score": sw_score,
        "sweep_detail": sw_detail,
        "last_high": last_hi,
        "last_low": last_lo,
        "detail": f"{st_text}; {reg['type']} (Eff {reg['efficiency'] * 100:.0f}%); {sw_detail}",
    }


def structure_score(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    if len(bars) < 120:
        return {"valid": False, "score": 0.0, "detail": "Cần ≥120 nến"}
    return structure_score_at(bars, len(bars) - 1, atr_series(bars, 14))


def min_threshold_for_tf(tf: str) -> float:
    if tf in ("1m", "5m"):
        return 1.8
    if tf == "15m":
        return 1.4
    return 1.1


def evaluate_core_signal_at(
    bars: List[Dict[str, Any]],
    idx: int,
    atr_arr: List[Optional[float]],
    tf: str,
    mtf2: Optional[Dict[str, Any]] = None,
    mtf3: Optional[Dict[str, Any]] = None,
    flow: Optional[Dict[str, Any]] = None,
    btc_corr: Optional[Dict[str, float]] = None,
    fng_score: float = 0.0,
    custom_thresh: Optional[float] = None,
    require_mtf: bool = True,
) -> Dict[str, Any]:
    base = structure_score_at(bars, idx, atr_arr)
    if not base["valid"]:
        return {
            "valid": False,
            "score": 0.0,
            "clamped": 0.0,
            "direction": 0,
            "enter": False,
            "aligned": 0,
            "valid_frames": [],
            "base": base,
            "reg": {"type": "unknown", "atr_pct": 0.0, "efficiency": 0.0},
            "min_thresh": min_threshold_for_tf(tf),
            "low_atr_block": False,
        }
    reg = base["regime"]
    vd = volume_delta_at(bars, idx)
    vp = volume_profile_at(bars, idx, 24)
    pats = candle_patterns_at(bars, idx)
    vw = volume_weight_at(bars, idx)

    score = base["score"] * 0.75
    breakdown: Dict[str, Any] = {"Cấu trúc & Sweep": round(base["score"], 2)}

    if mtf2 and mtf2.get("valid"):
        score += mtf2["score"] * 0.55
        breakdown["Khung lớn 1"] = round(mtf2["score"], 2)
    if mtf3 and mtf3.get("valid"):
        score += mtf3["score"] * 0.35
        breakdown["Khung lớn 2"] = round(mtf3["score"], 2)

    signs = [1 if x["score"] > 0 else -1 for x in (base, mtf2, mtf3) if x and x.get("valid") and abs(x["score"]) >= 0.4]
    if len(signs) >= 2 and min(signs) < 0 < max(signs):
        score *= 0.7
        breakdown["Xung đột MTF"] = "Có (×0.7)"

    if vd["available"] and vd["score"] != 0:
        score += vd["score"] * 0.9
        breakdown["Volume Delta"] = round(vd["score"], 2)

    score *= 0.8 + vw * 0.2
    breakdown["Hệ số Volume"] = round(vw, 2)

    pat_dir = sum(p["dir"] for p in pats)
    if pat_dir != 0:
        score += pat_dir * 0.35
        breakdown["Mẫu nến"] = ", ".join(p["name"] for p in pats)

    if vp:
        if vp["position"].startswith("Trên VAH") and score > 0:
            score += 0.3
            breakdown["Volume Profile"] = "Acceptance trên VAH"
        elif vp["position"].startswith("Dưới VAL") and score < 0:
            score -= 0.3
            breakdown["Volume Profile"] = "Acceptance dưới VAL"

    if flow and flow.get("score"):
        score += flow["score"]
        breakdown["Dòng tiền Futures"] = round(flow["score"], 2)

    if btc_corr and btc_corr["corr"] > 0.7:
        d = 1 if score > 0 else -1 if score < 0 else 0
        if d != 0 and (1 if btc_corr["btc_score"] > 0 else -1) != d:
            score *= 0.82
            breakdown["Lệch pha BTC"] = "Có (×0.82)"

    if fng_score:
        score += fng_score
        breakdown["Fear & Greed"] = round(fng_score, 2)

    if flow and flow.get("ob_imbalance") is not None:
        imb = flow["ob_imbalance"]
        ob_sc = 0.4 if imb > 0.15 else (-0.4 if imb < -0.15 else 0.0)
        if ob_sc != 0:
            score += ob_sc * 0.65
            breakdown["Order Book"] = round(ob_sc, 2)

    low_atr_block = tf in ("1m", "5m", "15m") and reg["atr_pct"] < 0.12
    if low_atr_block:
        breakdown["Lọc biên độ thấp"] = "Bị khóa (<0.12%)"

    min_thresh = custom_thresh if custom_thresh is not None else min_threshold_for_tf(tf)
    clamped = max(-6.0, min(6.0, score))
    direction = (1 if clamped > 0 else -1) if (not low_atr_block and abs(clamped) >= min_thresh) else 0
    valid_frames = [x for x in (base, mtf2, mtf3) if x and x.get("valid")]
    aligned = sum(1 for x in valid_frames if direction and (1 if x["score"] > 0 else -1) == direction)
    enough = len(valid_frames) >= 2 if require_mtf else len(valid_frames) >= 1
    enter = direction != 0 and enough and aligned >= math.ceil(len(valid_frames) * 0.67)

    return {
        "valid": True,
        "score": score,
        "clamped": clamped,
        "direction": direction,
        "enter": enter,
        "aligned": aligned,
        "valid_frames": valid_frames,
        "base": base,
        "reg": reg,
        "vd": vd,
        "vp": vp,
        "patterns": pats,
        "breakdown": breakdown,
        "min_thresh": min_thresh,
        "low_atr_block": low_atr_block,
    }


def estimate_liquidation_price(side: str | int, entry: float, lev: float, mmr: float = 0.005) -> Optional[float]:
    if not (entry > 0 and lev >= 1):
        return None
    if side in ("LONG", "long", 1):
        return max(0.0, entry * (1.0 - (1.0 / lev) + mmr))
    return entry * (1.0 + (1.0 / lev) - mmr)


def compute_realistic_stop_loss(direction: int, entry: float, bars: List[Dict[str, Any]], av: float, regime=None):
    sl_slice = bars[-120:]
    _, _, _, last_hi, last_lo = analyze_structure(sl_slice)
    hi3, lo3 = pivots(sl_slice, 3, 3)
    hi2, lo2 = pivots(sl_slice, 2, 2)
    buf = max(0.2 * av, entry * 0.0008)

    if direction == 1:
        cands = [p for _, p in lo3 if p < entry][-4:] + [p for _, p in lo2 if p < entry][-3:]
        if last_lo is not None and last_lo < entry:
            cands.append(last_lo)
    else:
        cands = [p for _, p in hi3 if p > entry][-4:] + [p for _, p in hi2 if p > entry][-3:]
        if last_hi is not None and last_hi > entry:
            cands.append(last_hi)

    for sw in sorted(cands, key=lambda x: abs(entry - x)):
        inv = (sw - buf) if direction == 1 else (sw + buf)
        dist = abs(entry - inv)
        if 0.25 * av <= dist <= 5.5 * av:
            return inv, dist, f"Swing {'low' if direction == 1 else 'high'} {fmt_price(sw)} + đệm ATR"

    mult = 1.2 if (regime and regime.get("type") == "range") else 1.5
    risk = mult * av
    return entry - direction * risk, risk, f"SL dự phòng ({mult} ATR)"


def build_structural_targets(direction: int, entry: float, risk: float, bars: List[Dict[str, Any]], av: float, vp=None):
    hi, lo = pivots(bars[-140:], 3, 3)
    raw = sorted([p for _, p in hi if p > entry]) if direction > 0 else sorted([p for _, p in lo if p < entry], reverse=True)
    tol = max(av * 0.25, entry * 0.0012)
    clusters = []
    for p in raw:
        if clusters and abs(p - clusters[-1]["price"]) <= tol:
            c = clusters[-1]
            c["count"] += 1
            c["price"] = (c["price"] * (c["count"] - 1) + p) / c["count"]
            c["kind"] = "Cụm thanh khoản"
        else:
            clusters.append({"price": p, "count": 1, "kind": "Swing đối diện"})

    candidates = []
    for c in clusters:
        r_dist = direction * (c["price"] - entry) / risk
        if r_dist >= 0.8:
            candidates.append({"price": c["price"], "r": r_dist, "src": f"{c['kind']} ({r_dist:.2f}R)"})
    if vp:
        for lbl, lvl in (("VP POC", vp["poc"]), ("VP VAL", vp["val"]), ("VP VAH", vp["vah"])):
            r_dist = direction * (lvl - entry) / risk
            if r_dist >= 1.0:
                candidates.append({"price": lvl, "r": r_dist, "src": f"{lbl} ({r_dist:.2f}R)"})

    candidates.sort(key=lambda x: abs(x["price"] - entry))
    tp1_obj = next((c for c in candidates if c["r"] >= 1.0), None)
    tp2_obj = next((c for c in candidates if c["r"] >= 1.8 and (not tp1_obj or abs(c["price"] - tp1_obj["price"]) > av * 0.4)), None)
    tp1 = tp1_obj["price"] if tp1_obj else entry + direction * risk * 1.5
    tp1_src = tp1_obj["src"] if tp1_obj else "Dự phòng 1.5R"
    tp2 = tp2_obj["price"] if tp2_obj else entry + direction * risk * 2.5
    tp2_src = tp2_obj["src"] if tp2_obj else "Dự phòng 2.5R"
    return tp1, tp1_src, tp2, tp2_src


def entry_zones(direction: int, price: float, bars: List[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    av = last_valid(atr_series(bars, 14)) or price * 0.01
    hi, lo = pivots(bars, 3, 3)
    lows = [p for _, p in lo if p < price][-8:]
    highs = [p for _, p in hi if p > price][-8:]

    def cluster(arr, fallback, tol):
        if not arr:
            return fallback
        near = [v for v in arr if abs(v - fallback) <= tol]
        return sum(near) / len(near) if near else arr[-1]

    demand = cluster(lows, price - av * 1.2, av * 1.1)
    supply = cluster(highs, price + av * 1.2, av * 1.1)
    w = max(av * 0.28, price * 0.0008)
    buy = (min(demand - w, price - av * 1.25), max(demand + w, price - av * 0.45))
    sell = (min(supply - w, price + av * 0.45), max(supply + w, price + av * 1.25))
    return {"buy": buy, "sell": sell, "chosen": buy if direction == 1 else sell}


def fibonacci_context(bars: List[Dict[str, Any]], direction: int) -> Optional[Dict[str, Any]]:
    if len(bars) < 80:
        return None
    hi, lo = pivots(bars[:-1], 4, 4)
    swings = sorted([(i, p, "H") for i, p in hi] + [(i, p, "L") for i, p in lo], key=lambda x: x[0])
    if len(swings) < 2:
        return None
    av = last_valid(atr_series(bars, 14)) or bars[-1]["close"] * 0.01
    best = None
    for i in range(max(0, len(swings) - 40), len(swings) - 1):
        a, b = swings[i], swings[i + 1]
        if a[2] == b[2]:
            continue
        move = abs(b[1] - a[1])
        if move < 2.2 * av:
            continue
        d = "up" if b[1] > a[1] else "down"
        if (direction == 1 and d == "up") or (direction == -1 and d == "down") or best is None:
            best = (a, b, d, move)
    if not best:
        return None
    a, b, d, move = best
    cur = bars[-1]["close"]
    levels = [{"level": lv, "price": (b[1] - move * lv) if d == "up" else (b[1] + move * lv)} for lv in (0.382, 0.5, 0.618, 0.786)]
    nearest = min(levels, key=lambda x: abs(cur - x["price"]))
    tol = max(av * 0.35, cur * 0.0015)
    aligned = (direction == 1 and d == "up") or (direction == -1 and d == "down")
    return {
        "dir": d,
        "a": a[1],
        "b": b[1],
        "levels": levels,
        "nearest": nearest,
        "near": abs(cur - nearest["price"]) <= tol,
        "aligned": aligned,
        "distance_pct": abs(cur - nearest["price"]) / cur * 100 if cur > 0 else 0.0,
    }


def evaluate_5m_confirmation(bars5m: List[Dict[str, Any]], side: str, last_swing: Optional[float] = None):
    if len(bars5m) < 120:
        return False, "Chưa đủ 120 nến 5M", "Thiếu dữ liệu 5M đã đóng"
    cur, prev = bars5m[-1], bars5m[-2]
    st = structure_score(bars5m)
    pats = candle_patterns_at(bars5m, len(bars5m) - 1)
    direction = 1 if side == "LONG" else -1
    aligned = st["valid"] and ((1 if st["score"] > 0 else -1) == direction)
    has_candle = any(p["dir"] == direction for p in pats)
    has_break = (cur["close"] > prev["high"] and cur["close"] > cur["open"]) if direction > 0 else (cur["close"] < prev["low"] and cur["close"] < cur["open"])
    av5 = last_valid(atr_series(bars5m, 14)) or cur["close"] * 0.005
    stretched = (abs(cur["close"] - last_swing) > 3.2 * av5) if last_swing is not None else False
    reasons = []
    if not aligned:
        reasons.append("cấu trúc 5M chưa thuận hướng")
    if not has_candle and not has_break:
        reasons.append("chưa có nến kích hoạt/phá biên 5M")
    if stretched:
        reasons.append("giá giãn xa swing (rủi ro đuổi)")
    ok = aligned and (has_candle or has_break) and not stretched
    label = "Xác nhận vào lệnh" if ok else "Chờ điểm vào 5M"
    reason = ("Cấu trúc 5M thuận + " + ("nến kích hoạt" if has_candle else "đóng cửa phá biên")) if ok else "; ".join(reasons)
    return ok, label, reason


def analyze_full(
    exchange: str,
    symbol: str,
    timeframe: str,
    bars_main: List[Dict[str, Any]],
    bars_mtf2: Optional[List[Dict[str, Any]]] = None,
    bars_mtf3: Optional[List[Dict[str, Any]]] = None,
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
