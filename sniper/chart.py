
from datetime import datetime
from io import BytesIO

import matplotlib
matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from matplotlib.patches import Rectangle


def render_candles(candles, exchange, symbol, timeframe):
    """Render only real, completed OHLCV candles received from the exchange."""
    if len(candles) < 10:
        raise ValueError(
            f"Chỉ có {len(candles)} nến đã đóng; cần ít nhất 10 nến."
        )

    times = [
        datetime.fromtimestamp(c["time"] / 1000)
        for c in candles
    ]

    fig, ax = plt.subplots(figsize=(12, 6.5), dpi=140)
    fig.subplots_adjust(left=0.09, right=0.97, top=0.88, bottom=0.17)

    # Candle width in units of Matplotlib's date axis.
    if len(times) > 1:
        width = (mdates.date2num(times[-1]) -
                 mdates.date2num(times[0])) / len(times) * 0.65
    else:
        width = 0.0005

    for t, candle in zip(times, candles):
        o = candle["open"]
        h = candle["high"]
        low = candle["low"]
        c = candle["close"]
        x = mdates.date2num(t)
        rising = c >= o
        color = "#16a34a" if rising else "#dc2626"

        ax.vlines(x, low, h, color=color, linewidth=1.0)

        body_bottom = min(o, c)
        body_height = abs(c - o)

        # Make doji bodies visible without altering the wick or source data.
        visible_height = max(body_height, abs(c) * 0.00001, 1e-12)
        if body_height == 0:
            body_bottom -= visible_height / 2

        ax.add_patch(
            Rectangle(
                (x - width / 2, body_bottom),
                width,
                visible_height,
                facecolor=color,
                edgecolor=color,
                linewidth=0.7,
            )
        )

    last = candles[-1]
    ax.set_title(
        f"{exchange} | {symbol} | {timeframe}\n"
        f"OHLCV thật từ sàn — nến đã đóng",
        loc="left",
        fontsize=12,
        fontweight="bold",
    )
    ax.set_ylabel("Giá")
    ax.grid(True, alpha=0.22)
    ax.xaxis_date()
    ax.xaxis.set_major_locator(mticker.MaxNLocator(8))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M"))
    ax.tick_params(axis="x", labelrotation=25)
    ax.yaxis.set_major_formatter(
        mticker.FuncFormatter(lambda value, _: f"{value:,.8g}")
    )

    ax.text(
        0.99, 0.98,
        f"Close: {last['close']:,.8g}",
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=9,
    )

    output = BytesIO()
    fig.savefig(output, format="png", bbox_inches="tight")
    plt.close(fig)
    output.seek(0)
    output.name = "sniper_ohlcv_chart.png"
    return output
