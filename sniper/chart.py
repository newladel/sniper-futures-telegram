from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List, Optional

import matplotlib
matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from matplotlib.patches import Rectangle


BG_CANVAS = "#0b0e14"
BG_PANEL = "#111620"
GRID_COLOR = "#1c2433"
TEXT_MAIN = "#dce2ec"
TEXT_MUTED = "#8091a8"
GREEN = "#10b981"
RED = "#ef4444"
BLUE = "#3b82f6"
PURPLE = "#a855f7"
AMBER = "#f59e0b"


def render_candles(
    candles: List[Dict[str, Any]],
    exchange: str,
    symbol: str,
    timeframe: str,
    signal=None,
) -> BytesIO:
    """Renders a dark-terminal annotated candlestick chart with Volume, Demand/Supply, VP POC/VAH/VAL, Fib & Entry/SL/TP."""
    if len(candles) < 10:
        raise ValueError(f"Chỉ có {len(candles)} nến đã đóng; cần ít nhất 10 nến.")

    view = candles[-120:]
    times = [datetime.fromtimestamp(c["time"] / 1000) for c in view]
    xs = [mdates.date2num(t) for t in times]
    width = ((xs[-1] - xs[0]) / max(1, len(xs))) * 0.65 if len(xs) > 1 else 0.0005

    fig = plt.figure(figsize=(13, 7.6), dpi=140, facecolor=BG_CANVAS)
    gs = fig.add_gridspec(2, 2, width_ratios=[5.2, 0.85], height_ratios=[3.6, 1.0], wspace=0.03, hspace=0.06)

    ax = fig.add_subplot(gs[0, 0], facecolor=BG_CANVAS)
    ax_vp = fig.add_subplot(gs[0, 1], sharey=ax, facecolor=BG_CANVAS)
    ax_vol = fig.add_subplot(gs[1, 0], sharex=ax, facecolor=BG_CANVAS)
    ax_empty = fig.add_subplot(gs[1, 1], facecolor=BG_CANVAS)
    ax_empty.axis("off")

    # 1. Candlesticks & Volume
    for x, c in zip(xs, view):
        o, h, low, cl = c["open"], c["high"], c["low"], c["close"]
        rising = cl >= o
        color = GREEN if rising else RED
        ax.vlines(x, low, h, color=color, linewidth=1.0, zorder=3)
        b_bot = min(o, cl)
        b_h = max(abs(cl - o), abs(cl) * 0.00008, 1e-12)
        if abs(cl - o) == 0:
            b_bot -= b_h / 2
        ax.add_patch(Rectangle((x - width / 2, b_bot), width, b_h, facecolor=color, edgecolor=color, linewidth=0.5, zorder=4))
        ax_vol.add_patch(Rectangle((x - width / 2, 0), width, c["volume"], facecolor=color, alpha=0.45, linewidth=0))

    x_left, x_right = xs[0] - width, xs[-1] + width * 10
    ax.set_xlim(x_left, x_right)

    # 2. Demand / Supply Zones
    if signal and signal.zones:
        buy_lo, buy_hi = signal.zones["buy"]
        sell_lo, sell_hi = signal.zones["sell"]
        ax.axhspan(buy_lo, buy_hi, color=GREEN, alpha=0.09, zorder=1)
        ax.axhspan(sell_lo, sell_hi, color=RED, alpha=0.09, zorder=1)

    # 3. Fibonacci Retracement Levels
    if signal and signal.fib:
        for lv in signal.fib.get("levels", []):
            p = lv["price"]
            lbl = lv["level"]
            if min(c["low"] for c in view) * 0.92 <= p <= max(c["high"] for c in view) * 1.08:
                ax.axhline(p, color="#64748b", linestyle=":", linewidth=0.8, alpha=0.55, zorder=2)
                ax.text(xs[1], p, f" Fib {lbl}", color="#94a3b8", fontsize=6.8, va="bottom", zorder=5)

    # 4. Volume Profile (POC / VAH / VAL + right-side histogram)
    if signal and signal.vp:
        vp = signal.vp
        ax.axhline(vp["poc"], color=PURPLE, linestyle="--", linewidth=1.2, alpha=0.85, zorder=2)
        ax.axhline(vp["vah"], color="#64748b", linestyle="-.", linewidth=0.8, alpha=0.6, zorder=2)
        ax.axhline(vp["val"], color="#64748b", linestyle="-.", linewidth=0.8, alpha=0.6, zorder=2)
        buckets = vp.get("buckets", [])
        if buckets:
            b_prices = [b["price"] for b in buckets]
            b_vols = [b["volume"] for b in buckets]
            step = (vp["hi"] - vp["lo"]) / max(1, len(buckets))
            colors = [PURPLE if b["is_poc"] else (BLUE if b["in_va"] else "#334158") for b in buckets]
            ax_vp.barh(b_prices, b_vols, height=step * 0.85, color=colors, alpha=0.65)
            ax_vp.set_xlim(0, max(b_vols) * 1.15)
    ax_vp.tick_params(axis="both", which="both", bottom=False, left=False, labelbottom=False, labelleft=False)
    for sp in ax_vp.spines.values():
        sp.set_color(GRID_COLOR)

    # 5. Forecast Entry / SL / TP1 / TP2
    def _tag_line(price: float, color: str, label: str, ls: str = "--", lw: float = 1.2):
        ax.axhline(price, color=color, linestyle=ls, linewidth=lw, alpha=0.95, zorder=5)
        ax.text(
            xs[-1] + width * 1.2,
            price,
            f" {label}: {price:,.6g}",
            color=color,
            fontsize=7.3,
            fontweight="bold",
            va="center",
            bbox=dict(boxstyle="round,pad=0.18", facecolor=BG_PANEL, edgecolor=color, linewidth=0.6, alpha=0.92),
            zorder=6,
        )

    if signal and signal.side != "WAIT":
        _tag_line(signal.entry, BLUE, f"ENTRY {signal.side[0]}", ls="-", lw=1.3)
        _tag_line(signal.sl, RED, "SL", ls="-", lw=1.2)
        _tag_line(signal.tp1, GREEN, "TP1", ls="--", lw=1.1)
        _tag_line(signal.tp2, "#34d399", "TP2", ls="--", lw=1.0)

    # 6. Titles & Styling
    last = view[-1]
    verdict_str = ""
    if signal:
        verdict_str = (
            f"   |   {signal.side} ({'ĐỦ CHUẨN' if signal.ready else 'CANH'})   |   "
            f"Score {signal.score:+.2f}/6   |   Hạng {signal.quality}/100   |   MTF {signal.aligned}/{signal.frames}"
        )
    ax.set_title(
        f"{exchange} · {symbol} · {timeframe}{verdict_str}",
        loc="left",
        fontsize=11,
        fontweight="bold",
        color="#f8fafc",
        pad=10,
    )
    ax.text(
        0.005,
        0.025,
        f"Close: {last['close']:,.8g}  |  OHLCV thật (nến đã đóng)"
        + (f"  |  POC: {signal.vp['poc']:,.6g}" if (signal and signal.vp) else "")
        + (f"  |  ATR: {signal.atr_pct:.2f}%" if signal else ""),
        transform=ax.transAxes,
        fontsize=8,
        color=TEXT_MUTED,
        va="bottom",
    )

    for a in (ax, ax_vol):
        a.grid(True, color=GRID_COLOR, linewidth=0.6, alpha=0.75)
        a.tick_params(colors=TEXT_MUTED, labelsize=8)
        for sp in a.spines.values():
            sp.set_color(GRID_COLOR)

    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: f"{v:,.6g}"))
    ax.tick_params(labelbottom=False)
    ax_vol.set_ylabel("Vol", color=TEXT_MUTED, fontsize=8)
    ax_vol.xaxis_date()
    ax_vol.xaxis.set_major_locator(mticker.MaxNLocator(8))
    ax_vol.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M"))
    ax_vol.tick_params(axis="x", labelrotation=18)

    output = BytesIO()
    fig.savefig(output, format="png", facecolor=BG_CANVAS, bbox_inches="tight", pad_inches=0.2)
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
    """Renders a clean dark-theme equity curve for /backtest and /stats."""
    if len(points) < 2:
        points = [baseline, baseline]
    xs = list(range(len(points)))
    last = points[-1]
    color = GREEN if last >= baseline else RED

    fig, ax = plt.subplots(figsize=(10.5, 4.6), dpi=140, facecolor=BG_CANVAS)
    ax.set_facecolor(BG_CANVAS)
    ax.axhline(baseline, color="#475569", linestyle="--", linewidth=1.0)
    ax.plot(xs, points, color=color, linewidth=2.0)
    ax.fill_between(xs, baseline, points, color=color, alpha=0.18)
    ax.scatter([xs[-1]], [last], color=color, s=36, zorder=5)

    ax.set_title(title, loc="left", fontsize=11, fontweight="bold", color="#f8fafc", pad=10)
    ax.set_xlabel("Số lệnh", color=TEXT_MUTED, fontsize=9)
    ax.set_ylabel(unit, color=TEXT_MUTED, fontsize=9)
    ax.grid(True, color=GRID_COLOR, linewidth=0.6, alpha=0.8)
    ax.tick_params(colors=TEXT_MUTED, labelsize=8)
    for sp in ax.spines.values():
        sp.set_color(GRID_COLOR)

    ax.text(
        0.99,
        0.96,
        f"Cuối kỳ: {last:+.2f}{unit}" if unit == "R" else f"Hiện tại: {last:,.2f} {unit}",
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=9,
        fontweight="bold",
        color=color,
    )

    output = BytesIO()
    fig.savefig(output, format="png", facecolor=BG_CANVAS, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    output.seek(0)
    output.name = "sniper_equity_curve.png"
    return output
