from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List, Tuple

import matplotlib
matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from matplotlib.patches import FancyBboxPatch, Rectangle


BG_CANVAS = "#0d1117"
BG_HEADER = "#161b22"
BG_PANEL = "#1c2128"
GRID_COLOR = "#21262d"
BORDER_COLOR = "#30363d"
TEXT_MAIN = "#e6edf3"
TEXT_MUTED = "#8b949e"

GREEN = "#26a69a"
GREEN_SOFT = "#2ea043"
RED = "#ef5350"
BLUE = "#58a6ff"
PURPLE = "#bc8cff"
AMBER = "#d29922"


def _fmt_axis(v: float) -> str:
    av = abs(v)
    if av >= 1000:
        return f"{v:,.1f}"
    if av >= 10:
        return f"{v:,.2f}"
    if av >= 1:
        return f"{v:,.4f}"
    return f"{v:,.6g}"


def _short_symbol(symbol: str) -> str:
    base = symbol.split("/")[0].replace("-USDT-SWAP", "").replace("USDT", "")
    return f"{base}USDT"


def _resolve_label_offsets(
    tags: List[Tuple[float, str, str, str, float]],
    y_min: float,
    y_max: float,
    min_gap_frac: float = 0.058,
) -> List[Tuple[float, float, str, str, str, float]]:
    """Computes non-overlapping vertical label positions for price pill tags."""
    if not tags:
        return []
    span = max(y_max - y_min, 1e-12)
    min_gap = span * min_gap_frac
    ordered = sorted(tags, key=lambda t: t[0])
    placed: List[float] = []
    for price, *_ in ordered:
        y = max(y_min + span * 0.03, min(y_max - span * 0.03, price))
        if placed and y - placed[-1] < min_gap:
            y = placed[-1] + min_gap
        placed.append(y)
    # Shift down if top label pushed past top border
    overflow = placed[-1] - (y_max - span * 0.03)
    if overflow > 0:
        placed = [p - overflow for p in placed]
        for i in range(1, len(placed)):
            if placed[i] - placed[i - 1] < min_gap:
                placed[i] = placed[i - 1] + min_gap
    return [(orig[0], py, orig[1], orig[2], orig[3], orig[4]) for orig, py in zip(ordered, placed)]


def render_candles(
    candles: List[Dict[str, Any]],
    exchange: str,
    symbol: str,
    timeframe: str,
    signal=None,
) -> BytesIO:
    """Mobile-first dark trading-terminal chart optimized for Telegram screens."""
    if len(candles) < 10:
        raise ValueError(f"Chỉ có {len(candles)} nến đã đóng; cần ít nhất 10 nến.")

    view = candles[-82:]
    times = [datetime.fromtimestamp(c["time"] / 1000) for c in view]
    xs = [mdates.date2num(t) for t in times]
    step_x = ((xs[-1] - xs[0]) / max(1, len(xs) - 1)) if len(xs) > 1 else 0.001
    width = step_x * 0.66

    fig = plt.figure(figsize=(10.4, 6.8), dpi=165, facecolor=BG_CANVAS)
    # Top HUD header band (leaves crisp space for badge + symbol + KPIs)
    header_rect = Rectangle((0.0, 0.895), 1.0, 0.105, transform=fig.transFigure, facecolor=BG_HEADER, edgecolor=BORDER_COLOR, linewidth=0.8, zorder=0)
    fig.add_artist(header_rect)

    gs = fig.add_gridspec(
        2, 2,
        left=0.108, right=0.97, top=0.87, bottom=0.095,
        width_ratios=[5.35, 0.72],
        height_ratios=[3.9, 0.95],
        wspace=0.025,
        hspace=0.055,
    )

    ax = fig.add_subplot(gs[0, 0], facecolor=BG_CANVAS)
    ax_vp = fig.add_subplot(gs[0, 1], sharey=ax, facecolor=BG_CANVAS)
    ax_vol = fig.add_subplot(gs[1, 0], sharex=ax, facecolor=BG_CANVAS)
    ax_empty = fig.add_subplot(gs[1, 1], facecolor=BG_CANVAS)
    ax_empty.axis("off")

    # 1. Candlesticks & Volume Bars
    vols = [c["volume"] for c in view]
    for x, c in zip(xs, view):
        o, h, low, cl = c["open"], c["high"], c["low"], c["close"]
        color = GREEN if cl >= o else RED
        ax.vlines(x, low, h, color=color, linewidth=1.35, zorder=3)
        b_bot = min(o, cl)
        b_h = max(abs(cl - o), abs(cl) * 0.00012, 1e-12)
        if abs(cl - o) == 0:
            b_bot -= b_h / 2
        ax.add_patch(
            Rectangle((x - width / 2, b_bot), width, b_h, facecolor=color, edgecolor=color, linewidth=0.5, zorder=4)
        )
        ax_vol.add_patch(
            Rectangle((x - width / 2, 0), width, c["volume"], facecolor=color, alpha=0.55, linewidth=0)
        )

    # Volume moving average reference line (20)
    if len(vols) >= 10:
        win = min(20, len(vols))
        ma_vol = [sum(vols[max(0, i - win + 1) : i + 1]) / (i - max(0, i - win + 1) + 1) for i in range(len(vols))]
        ax_vol.plot(xs, ma_vol, color=AMBER, linewidth=1.0, alpha=0.75)

    # Compute visible price range (include Entry/SL/TP1/TP2 cleanly)
    lows = [c["low"] for c in view]
    highs = [c["high"] for c in view]
    y_lo, y_hi = min(lows), max(highs)
    if signal and signal.side != "WAIT":
        cand_prices = [signal.entry, signal.sl, signal.tp1, signal.tp2]
        p_lo, p_hi = min(cand_prices), max(cand_prices)
        span_c = max(y_hi - y_lo, y_hi * 0.005)
        y_lo = min(y_lo, max(p_lo, y_lo - span_c * 0.45))
        y_hi = max(y_hi, min(p_hi, y_hi + span_c * 0.45))
    pad = max((y_hi - y_lo) * 0.09, y_hi * 0.001)
    ax.set_ylim(y_lo - pad, y_hi + pad)

    x_left = xs[0] - step_x * 1.1
    x_right = xs[-1] + step_x * 24.0
    ax.set_xlim(x_left, x_right)

    # 2. Demand / Supply Zones (subtle bands)
    if signal and signal.zones:
        buy_lo, buy_hi = signal.zones["buy"]
        sell_lo, sell_hi = signal.zones["sell"]
        ax.axhspan(buy_lo, buy_hi, color=GREEN, alpha=0.075, zorder=1)
        ax.axhspan(sell_lo, sell_hi, color=RED, alpha=0.075, zorder=1)

    # 3. TradingView-style Risk/Reward Shaded Position Box
    if signal and signal.side != "WAIT":
        box_x = xs[-1] + step_x * 0.45
        box_w = step_x * 4.2
        # Reward box (Entry -> TP2)
        rw_bot = min(signal.entry, signal.tp2)
        rw_h = abs(signal.tp2 - signal.entry)
        ax.add_patch(Rectangle((box_x, rw_bot), box_w, rw_h, facecolor=GREEN, edgecolor=GREEN, alpha=0.18, linewidth=0.7, zorder=2))
        # Risk box (Entry -> SL)
        rk_bot = min(signal.entry, signal.sl)
        rk_h = abs(signal.entry - signal.sl)
        ax.add_patch(Rectangle((box_x, rk_bot), box_w, rk_h, facecolor=RED, edgecolor=RED, alpha=0.20, linewidth=0.7, zorder=2))

    # 4. Key Fibonacci Levels only (max 3 golden levels to prevent mobile clutter)
    if signal and signal.fib:
        key_ratios = {0.382, 0.5, 0.618}
        for lv in signal.fib.get("levels", []):
            ratio = round(float(lv["level"]), 3)
            if ratio not in key_ratios:
                continue
            p = lv["price"]
            if (y_lo - pad * 0.5) <= p <= (y_hi + pad * 0.5):
                ax.axhline(p, color="#6e7681", linestyle=":", linewidth=0.95, alpha=0.6, zorder=2)
                ax.text(
                    xs[1], p, f" Fib {ratio:.3f}",
                    color="#9da7b3", fontsize=7.8, va="bottom", zorder=5,
                )

    # 5. Volume Profile Histogram & POC/VAH/VAL
    tags: List[Tuple[float, str, str, str, float]] = []
    if signal and signal.vp:
        vp = signal.vp
        ax.axhline(vp["poc"], color=PURPLE, linestyle="--", linewidth=1.35, alpha=0.88, zorder=2)
        ax.axhline(vp["vah"], color="#6e7681", linestyle="-.", linewidth=0.8, alpha=0.45, zorder=2)
        ax.axhline(vp["val"], color="#6e7681", linestyle="-.", linewidth=0.8, alpha=0.45, zorder=2)
        tags.append((vp["poc"], PURPLE, "POC", "--", 1.1))
        buckets = vp.get("buckets", [])
        if buckets:
            b_prices = [b["price"] for b in buckets]
            b_vols = [b["volume"] for b in buckets]
            step = (vp["hi"] - vp["lo"]) / max(1, len(buckets))
            colors = [PURPLE if b["is_poc"] else (BLUE if b["in_va"] else "#30363d") for b in buckets]
            ax_vp.barh(b_prices, b_vols, height=step * 0.82, color=colors, alpha=0.72)
            ax_vp.set_xlim(0, max(b_vols) * 1.18)
    ax_vp.tick_params(axis="both", which="both", bottom=False, left=False, labelbottom=False, labelleft=False)
    for sp in ax_vp.spines.values():
        sp.set_color(GRID_COLOR)

    # 6. Anti-collision Price Pill Badges (ENTRY / SL / TP1 / TP2 / POC)
    if signal and signal.side != "WAIT":
        tags.extend(
            [
                (signal.entry, BLUE, f"ENTRY", "-", 1.5),
                (signal.sl, RED, "SL", "-", 1.3),
                (signal.tp1, GREEN_SOFT, "TP1", "--", 1.2),
                (signal.tp2, GREEN, "TP2", "--", 1.2),
            ]
        )
    else:
        tags.append((view[-1]["close"], BLUE, "CLOSE", "-", 1.0))

    placed_tags = _resolve_label_offsets(tags, y_lo - pad, y_hi + pad, min_gap_frac=0.068)
    label_x = xs[-1] + step_x * 5.2
    for orig_p, label_y, color, label, ls, lw in placed_tags:
        ax.axhline(orig_p, color=color, linestyle=ls, linewidth=lw, alpha=0.92, zorder=5)
        ax.text(
            label_x,
            label_y,
            f" {label} {_fmt_axis(orig_p)} ",
            color=color,
            fontsize=7.9,
            fontweight="bold",
            va="center",
            ha="left",
            bbox=dict(boxstyle="round,pad=0.2", facecolor=BG_PANEL, edgecolor=color, linewidth=0.85, alpha=0.96),
            zorder=7,
        )

    # 7. Crisp Top HUD Header Band
    sym_lbl = _short_symbol(symbol)
    if signal:
        side = signal.side
        badge_col = GREEN if side == "LONG" else (RED if side == "SHORT" else AMBER)
        badge_txt = f"{side}" if side != "WAIT" else "CHỜ"
    else:
        badge_col = BLUE
        badge_txt = "LIVE"

    pill = FancyBboxPatch(
        (0.032, 0.922), 0.092, 0.052,
        boxstyle="round,pad=0.004,rounding_size=0.01",
        transform=fig.transFigure,
        facecolor=badge_col, edgecolor=badge_col, linewidth=0, zorder=3,
    )
    fig.add_artist(pill)
    fig.text(0.078, 0.948, badge_txt, color="#0d1117", fontsize=10.5, fontweight="bold", ha="center", va="center", zorder=4)
    fig.text(0.14, 0.948, f"{sym_lbl}  ·  {exchange}  ·  {timeframe}", color=TEXT_MAIN, fontsize=13, fontweight="bold", ha="left", va="center", zorder=4)

    if signal:
        status_tag = "ĐỦ CHUẨN" if signal.ready else ("THEO DÕI" if signal.side != "WAIT" else "ĐỨNG NGOÀI")
        fig.text(
            0.965, 0.958,
            f"HẠNG {signal.quality}/100  ·  {status_tag}",
            color=badge_col, fontsize=10.2, fontweight="bold", ha="right", va="center", zorder=4,
        )
        fig.text(
            0.965, 0.922,
            f"Score {signal.score:+.2f}/6  ·  MTF {signal.aligned}/{signal.frames}  ·  ATR {signal.atr_pct:.2f}%",
            color=TEXT_MUTED, fontsize=8.8, ha="right", va="center", zorder=4,
        )
    else:
        fig.text(
            0.965, 0.948,
            f"Close: {_fmt_axis(view[-1]['close'])}",
            color=TEXT_MAIN, fontsize=11, fontweight="bold", ha="right", va="center", zorder=4,
        )

    # 8. Axes Styling (large crisp labels for phone screens)
    for a in (ax, ax_vol):
        a.grid(True, color=GRID_COLOR, linewidth=0.7, alpha=0.85)
        a.tick_params(colors=TEXT_MUTED, labelsize=8.8, width=0.6)
        for sp in a.spines.values():
            sp.set_color(BORDER_COLOR)

    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: _fmt_axis(v)))
    ax.yaxis.set_major_locator(mticker.MaxNLocator(7))
    ax.tick_params(labelbottom=False)
    ax_vol.set_ylabel("VOL", color=TEXT_MUTED, fontsize=8.5, fontweight="bold")
    ax_vol.yaxis.set_major_locator(mticker.MaxNLocator(3))
    ax_vol.xaxis_date()
    ax_vol.xaxis.set_major_locator(mticker.MaxNLocator(6))
    ax_vol.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M"))
    ax_vol.tick_params(axis="x", labelsize=8.6, labelrotation=0)

    # Subtle watermark footer inside bottom corner
    fig.text(0.032, 0.022, "SNIPER DESK v2.1  ·  Nến đã đóng (không vẽ nến đang chạy)  ·  Chỉ mô phỏng", color="#6e7681", fontsize=8.0, ha="left", va="center")

    output = BytesIO()
    fig.savefig(output, format="png", facecolor=BG_CANVAS, pad_inches=0.05)
    plt.close(fig)
    output.seek(0)
    output.name = "sniper_analysis_chart.png"
    return output


def render_equity_curve(
    points: List[float],
    title: str,
    baseline: float = 0.0,
    unit: str = "R",
) -> BytesIO:
    """Mobile-first dark equity curve with KPI header bar for /backtest and /stats."""
    if len(points) < 2:
        points = [baseline, baseline]
    xs = list(range(len(points)))
    last = points[-1]
    peak = max(points)
    min_val = min(points)
    delta = last - baseline
    color = GREEN if delta >= 0 else RED

    # Max drawdown calculation
    cur_peak = points[0]
    max_dd = 0.0
    for p in points:
        cur_peak = max(cur_peak, p)
        if unit == "R":
            max_dd = min(max_dd, p - cur_peak)
        elif cur_peak > 0:
            max_dd = min(max_dd, (p - cur_peak) / cur_peak * 100.0)

    fig = plt.figure(figsize=(9.6, 5.0), dpi=165, facecolor=BG_CANVAS)
    header_rect = Rectangle((0.0, 0.84), 1.0, 0.16, transform=fig.transFigure, facecolor=BG_HEADER, edgecolor=BORDER_COLOR, linewidth=0.8, zorder=0)
    fig.add_artist(header_rect)

    ax = fig.add_axes([0.11, 0.14, 0.84, 0.65], facecolor=BG_CANVAS)
    ax.axhline(baseline, color="#484f58", linestyle="--", linewidth=1.1, zorder=1)
    ax.plot(xs, points, color=color, linewidth=2.6, zorder=3)
    ax.fill_between(xs, baseline, points, color=color, alpha=0.16, zorder=2)
    ax.scatter([xs[-1]], [last], color=color, s=55, edgecolor=BG_CANVAS, linewidth=1.2, zorder=4)

    # Header title + KPI readout
    fig.text(0.04, 0.92, title, color=TEXT_MAIN, fontsize=12.5, fontweight="bold", ha="left", va="center")
    res_txt = f"{last:+.2f}R" if unit == "R" else f"{delta:+,.2f} {unit}"
    dd_txt = f"{max_dd:.2f}R" if unit == "R" else f"{max_dd:.1f}%"
    fig.text(0.95, 0.945, res_txt, color=color, fontsize=12.5, fontweight="bold", ha="right", va="center")
    fig.text(0.95, 0.885, f"Peak {peak:,.2f}  ·  Min {min_val:,.2f}  ·  Max DD {dd_txt}", color=TEXT_MUTED, fontsize=8.8, ha="right", va="center")

    ax.set_xlabel("Số lệnh", color=TEXT_MUTED, fontsize=9.5, labelpad=6)
    ax.set_ylabel(unit, color=TEXT_MUTED, fontsize=9.5, labelpad=6)
    ax.grid(True, color=GRID_COLOR, linewidth=0.7, alpha=0.9)
    ax.tick_params(colors=TEXT_MUTED, labelsize=9.0)
    ax.yaxis.set_major_locator(mticker.MaxNLocator(6))
    for sp in ax.spines.values():
        sp.set_color(BORDER_COLOR)

    # End value tag
    ax.annotate(
        f" {last:+.2f}{unit}" if unit == "R" else f" {last:,.2f}",
        xy=(xs[-1], last),
        xytext=(-6, 10),
        textcoords="offset points",
        ha="right",
        fontsize=9.2,
        fontweight="bold",
        color=color,
        bbox=dict(boxstyle="round,pad=0.22", facecolor=BG_PANEL, edgecolor=color, linewidth=0.9, alpha=0.95),
    )

    output = BytesIO()
    fig.savefig(output, format="png", facecolor=BG_CANVAS, pad_inches=0.05)
    plt.close(fig)
    output.seek(0)
    output.name = "sniper_equity_curve.png"
    return output
