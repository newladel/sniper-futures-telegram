from dataclasses import dataclass, asdict
from typing import Optional
import math

@dataclass
class Signal:
    exchange: str
    symbol: str
    side: str
    quality: int
    score: float
    entry: float
    sl: float
    tp1: float
    tp2: float
    risk: float
    atr_pct: float
    aligned: int
    frames: int
    regime: str
    structure: str
    sweep: str
    candle: str
    funding: Optional[float]
    ready: bool
    reason: str
    candle_time: int

    def to_dict(self): return asdict(self)

def _ema(values, period):
    if len(values) < period: return None
    k = 2 / (period + 1)
    v = sum(values[:period]) / period
    for x in values[period:]: v = x * k + v * (1-k)
    return v

def _atr(bars, period=14):
    if len(bars) < period + 1: return None
    trs = []
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i-1]
        trs.append(max(b["high"]-b["low"], abs(b["high"]-p["close"]), abs(b["low"]-p["close"])))
    if len(trs) < period: return None
    v = sum(trs[:period]) / period
    for x in trs[period:]: v = (v*(period-1)+x)/period
    return v

def _pivots(bars, left=3, right=3):
    highs, lows = [], []
    for i in range(left, len(bars)-right):
        h, l = bars[i]["high"], bars[i]["low"]
        if all(h > bars[j]["high"] for j in range(i-left, i)) and all(h >= bars[j]["high"] for j in range(i+1, i+right+1)):
            highs.append((i, h))
        if all(l < bars[j]["low"] for j in range(i-left, i)) and all(l <= bars[j]["low"] for j in range(i+1, i+right+1)):
            lows.append((i, l))
    return highs, lows

def _structure(bars):
    if len(bars) < 120: return 0.0, "unknown", None, None, "Thiếu 120 nến"
    hs, ls = _pivots(bars[-120:], 4, 4)
    if len(hs) < 2 or len(ls) < 2:
        return 0.0, "unknown", None, None, "Chưa đủ swing pivot"
    h0, h1 = hs[-2][1], hs[-1][1]
    l0, l1 = ls[-2][1], ls[-1][1]
    close = bars[-1]["close"]
    if h1 > h0 and l1 > l0:
        return (2.4 if close > h1 else 1.9), "trend-up", h1, l1, "HH + HL" + (" + BOS tăng" if close > h1 else "")
    if h1 < h0 and l1 < l0:
        return (-2.4 if close < l1 else -1.9), "trend-down", h1, l1, "LH + LL" + (" + BOS giảm" if close < l1 else "")
    if close > h1: return 1.1, "trend-up", h1, l1, "CHoCH / phá đỉnh swing"
    if close < l1: return -1.1, "trend-down", h1, l1, "CHoCH / thủng đáy swing"
    return 0.0, "range", h1, l1, "Sideway / tích lũy"

def _sweep(bars):
    if len(bars) < 35: return 0.0, "Không có sweep rõ"
    hs, ls = _pivots(bars[-60:-1], 3, 3)
    cur, prev = bars[-1], bars[-2]
    body = abs(cur["close"] - cur["open"])
    low, high = (ls[-1][1] if ls else None), (hs[-1][1] if hs else None)
    if low is not None and cur["low"] < low < cur["close"]:
        wick = min(cur["open"], cur["close"]) - cur["low"]
        if wick > body * .8 and cur["close"] >= prev["low"]:
            return 1.15, "Sweep đáy + rút chân"
    if high is not None and cur["high"] > high > cur["close"]:
        wick = cur["high"] - max(cur["open"], cur["close"])
        if wick > body * .8 and cur["close"] <= prev["high"]:
            return -1.15, "Sweep đỉnh + từ chối"
    return 0.0, "Chưa ghi nhận sweep"

def _regime(bars, atr):
    close = bars[-1]["close"]
    atr_pct = atr / close * 100 if close else 0
    window = bars[-20:]
    hi, lo = max(x["high"] for x in window), min(x["low"] for x in window)
    net = window[-1]["close"] - window[0]["close"]
    path = sum(abs(window[i]["close"]-window[i-1]["close"]) for i in range(1, len(window)))
    efficiency = abs(net)/path if path else 0
    slope_pct = net/window[0]["close"]*100 if window[0]["close"] else 0
    if efficiency >= .32 and abs(slope_pct) > .8 and atr_pct > .3:
        regime = "trend-up" if net > 0 else "trend-down"
    elif (hi-lo)/close*100 < max(1.4, atr_pct*3.2):
        regime = "squeeze"
    else: regime = "range"
    return regime, atr_pct

def _candle_pattern(bars):
    a, b = bars[-2], bars[-1]
    body = abs(b["close"]-b["open"])
    upper = b["high"]-max(b["close"], b["open"])
    lower = min(b["close"], b["open"])-b["low"]
    rng = b["high"]-b["low"]
    if a["close"] < a["open"] and b["close"] > b["open"] and b["close"] > a["open"] and b["open"] < a["close"]:
        return 1, "Bullish Engulfing"
    if a["close"] > a["open"] and b["close"] < b["open"] and b["close"] < a["open"] and b["open"] > a["close"]:
        return -1, "Bearish Engulfing"
    if rng > 0 and lower > body*2 and upper < body*.6: return 1, "Hammer / Pinbar đáy"
    if rng > 0 and upper > body*2 and lower < body*.6: return -1, "Shooting Star / Pinbar đỉnh"
    return 0, "Không có mẫu nến nổi bật"

def _frame_score(bars):
    structure, regime, sh, sl, detail = _structure(bars)
    if len(bars) < 120: return None
    atr = _atr(bars)
    if not atr or not bars[-1]["close"]: return None
    sw, sw_detail = _sweep(bars)
    if regime in ("range", "squeeze") and sw == 0: structure *= .65
    return {"score": structure+sw, "regime": regime, "atr": atr,
            "atr_pct": atr/bars[-1]["close"]*100, "structure": detail,
            "sweep": sw_detail, "sweep_score": sw, "swing_high": sh, "swing_low": sl}

def _entry_confirm(bars, side, swing):
    if len(bars) < 30: return False, "Thiếu dữ liệu 5M"
    b, p = bars[-1], bars[-2]
    body = abs(b["close"]-b["open"])
    rng = b["high"]-b["low"]
    if side == "LONG":
        breakout = b["close"] > p["high"] and b["close"] > b["open"]
        sweep = swing is not None and b["low"] < swing < b["close"] and min(b["open"],b["close"])-b["low"] > body*.8
        return (breakout or sweep), ("5M đóng nến phá đỉnh" if breakout else "5M sweep đáy xác nhận" if sweep else "Chưa có nến 5M xác nhận")
    breakout = b["close"] < p["low"] and b["close"] < b["open"]
    sweep = swing is not None and b["high"] > swing > b["close"] and b["high"]-max(b["open"],b["close"]) > body*.8
    return (breakout or sweep), ("5M đóng nến phá đáy" if breakout else "5M sweep đỉnh xác nhận" if sweep else "Chưa có nến 5M xác nhận")

def analyze(exchange, symbol, bars_by_tf, funding=None):
    main, mid, high, trigger = (bars_by_tf.get(t, []) for t in ("15m","1h","4h","5m"))
    frames = [_frame_score(x) for x in (main, mid, high)]
    valid = [x for x in frames if x]
    if len(valid) < 2: return None
    base, m2, m3 = frames
    if not base: return None
    score = base["score"]*.75
    if m2: score += m2["score"]*.55
    if m3: score += m3["score"]*.35
    signs = [1 if x["score"]>0 else -1 for x in valid if abs(x["score"]) >= .4]
    if len(signs)>=2 and min(signs)<0<max(signs): score *= .7
    # Volume weight (same intent as the HTML scanner)
    if len(main) >= 21:
        avg = sum(x["volume"] for x in main[-21:-1])/20
        ratio = main[-1]["volume"]/avg if avg else 1
        vw = .65 if ratio < .5 else .85 if ratio < .8 else 1.25 if ratio > 1.8 else 1.12 if ratio > 1.3 else 1
        score *= (.8 + vw*.2)
    pat_dir, pat = _candle_pattern(main)
    score += pat_dir*.35
    direction = 1 if score >= 1.4 else -1 if score <= -1.4 else 0
    aligned = sum(1 for x in valid if direction and (1 if x["score"]>0 else -1)==direction)
    frames_n = len(valid)
    side = "LONG" if direction>0 else "SHORT" if direction<0 else "WAIT"
    if side == "WAIT": return None

    # Optional funding adjustment; unavailable data never fabricates a value.
    flow_adj, flow_conflict = 0.0, False
    if funding is not None:
        fp = funding*100
        if direction>0 and fp > .05: flow_adj -= .25
        elif direction<0 and fp < -.05: flow_adj -= .25
        elif (direction>0 and fp < -.02) or (direction<0 and fp > .02): flow_adj += .10
        score += flow_adj

    entry = main[-1]["close"]
    atr = _atr(trigger, 14) if len(trigger)>=30 else None
    if not atr: return None
    atr_pct = atr/entry*100
    risk = max(atr*1.2, entry*.0015)
    sl = entry-risk if direction>0 else entry+risk
    tp1 = entry + direction*risk*1.5
    tp2 = entry + direction*risk*2.5
    swing = base["swing_low"] if direction>0 else base["swing_high"]
    confirmed, confirm_note = _entry_confirm(trigger, side, swing)
    regime = base["regime"]
    regime_ok = regime not in ("range","squeeze","unknown") or abs(base["sweep_score"])>0
    flow_conflict = False
    frames_agree = frames_n>=2 and aligned==frames_n
    vol_ok = .15 <= atr_pct <= 3.5
    plan_r = abs(tp1-entry)/risk if risk else 0
    liquidity_pts = min(15, max(0, math.log10(max(1, 5))*5))
    quality_base = min(45, abs(score)*7.5)
    mtf_ratio = aligned/frames_n if frames_n else 0
    quality = round(max(0,min(100,quality_base+mtf_ratio*25+liquidity_pts+(10 if .2<=atr_pct<=5 else 0))))
    ready = (frames_agree and vol_ok and regime_ok and confirmed and not flow_conflict and plan_r>=1.5 and quality>=70)
    reasons=[]
    if not frames_agree: reasons.append(f"MTF chưa đồng thuận hoàn toàn ({aligned}/{frames_n})")
    if not vol_ok: reasons.append("ATR% ngoài ngưỡng 0.15–3.5")
    if not regime_ok: reasons.append("Đi ngang/nén, chưa có sweep xác nhận")
    if not confirmed: reasons.append(confirm_note)
    if quality<70: reasons.append("Điểm xếp hạng dưới 70")
    if flow_conflict: reasons.append("Taker flow xung đột")
    return Signal(exchange, symbol, side, quality, round(score,3), entry, sl, tp1, tp2,
                  risk, atr_pct, aligned, frames_n, regime, base["structure"],
                  base["sweep"], pat, funding, ready,
                  "Đủ điều kiện SNIPER" if ready else " · ".join(reasons), main[-1]["time"])
