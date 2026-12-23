import asyncio
import html
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from .analysis import Signal, analyze_full, calculate_risk, fmt_price
from .backtest import run_backtest
from .config import SETTINGS
from .market import MTF_MAP, TIMEFRAMES, MarketHub
from .paper import PaperBook

log = logging.getLogger(__name__)

hub = MarketHub(SETTINGS.concurrency)
book = PaperBook(
    db_path=SETTINGS.db_path,
    balance=SETTINGS.paper_balance,
    risk_percent=SETTINGS.risk_percent,
    leverage=SETTINGS.leverage,
    max_positions=SETTINGS.max_open_positions,
    fee_rate=SETTINGS.fee_rate,
    slippage_rate=SETTINGS.slippage_rate,
    funding_rate_8h=SETTINGS.funding_rate_8h,
)


# ============ PERSISTENT FLAGS ============

def is_watching() -> bool:
    return book.get_bool("watching", SETTINGS.auto_watch)


def set_watching(val: bool):
    book.set_bool("watching", val)


def is_paper_on() -> bool:
    return book.get_bool("paper_on", SETTINGS.paper_enabled)


def set_paper_on(val: bool):
    book.set_bool("paper_on", val)


VALID_EX_MODES = ("BINANCE", "OKX", "ALL")


def _norm_ex_mode(raw: Optional[str]) -> str:
    val = (raw or "").strip().upper()
    if val in ("BINANCE", "BN", "B"):
        return "BINANCE"
    if val in ("OKX", "O"):
        return "OKX"
    if val in ("ALL", "BOTH", "CAHAI", "2"):
        return "ALL"
    return "BINANCE"


def active_exchange() -> str:
    saved = book.get_meta("active_exchange")
    if saved in VALID_EX_MODES:
        return saved
    return _norm_ex_mode(SETTINGS.default_exchange)


def set_active_exchange(mode: str) -> str:
    norm = _norm_ex_mode(mode)
    book.set_meta("active_exchange", norm)
    return norm


def _ex_label(mode: Optional[str] = None) -> str:
    m = mode or active_exchange()
    return "BINANCE + OKX" if m == "ALL" else m


def _ex_tuple(mode: Optional[str] = None) -> Tuple[str, ...]:
    m = mode or active_exchange()
    return ("BINANCE", "OKX") if m == "ALL" else (m,)


def allowed(update: Update) -> bool:
    if not SETTINGS.allowed_chat_id:
        return True
    return str(update.effective_chat.id) == SETTINGS.allowed_chat_id


async def guard(update: Update) -> bool:
    if not allowed(update):
        if update.effective_message:
            await update.effective_message.reply_text("🔒 Bot này đã được khóa cho chủ sở hữu.")
        return False
    return True


# ============ VISUAL FORMATTING HELPERS ============

def _esc(s: object) -> str:
    return html.escape(str(s or ""))


def _short_sym(symbol: str) -> str:
    """Turns 'BTC/USDT:USDT' into compact 'BTCUSDT' for clean mobile cards."""
    base = symbol.split("/")[0].replace("-USDT-SWAP", "").replace("USDT", "")
    return f"{base}USDT"


def _ticker_only(symbol: str) -> str:
    """Turns 'BTC/USDT:USDT' into 'BTC' for tight buttons/tables."""
    return symbol.split("/")[0].replace("-USDT-SWAP", "").replace("USDT", "")


def _bar(value: float, max_value: float = 100.0, width: int = 10) -> str:
    if max_value <= 0:
        return "▱" * width
    ratio = max(0.0, min(1.0, value / max_value))
    filled = int(round(ratio * width))
    return "▰" * filled + "▱" * (width - filled)


def _score_gauge(score: float, limit: float = 6.0) -> str:
    mag = min(6, int(round(abs(score))))
    if score >= 0.6:
        dot = "🟢"
    elif score <= -0.6:
        dot = "🔴"
    else:
        dot = "⚪"
    return f"{dot * mag}{'▫' * (6 - mag)}"


def _side_badge(side: str) -> Tuple[str, str]:
    if side == "LONG":
        return "🟢", "LONG"
    if side == "SHORT":
        return "🔴", "SHORT"
    return "🟡", "CHỜ"


def _compact_num(v: Optional[float]) -> str:
    if v is None:
        return "N/A"
    av = abs(v)
    sign = "-" if v < 0 else ""
    if av >= 1e9:
        return f"{sign}{av / 1e9:.2f}B"
    if av >= 1e6:
        return f"{sign}{av / 1e6:.2f}M"
    if av >= 1e3:
        return f"{sign}{av / 1e3:.2f}K"
    return f"{v:.2f}"


def _html_plain_len(text: str) -> int:
    """Estimates rendered Telegram text length (without HTML tags) for caption limits."""
    stripped = re.sub(r"<[^>]+>", "", text)
    return len(html.unescape(stripped))


def _parse_ex_sym(raw_ex: str, raw_sym: str) -> Tuple[Optional[str], str]:
    ex = raw_ex.upper()
    if ex not in ("BINANCE", "OKX"):
        return None, ""
    return ex, hub.resolve_symbol(ex, raw_sym)


def _exchange_buttons(mode: Optional[str] = None, scan_tf: Optional[str] = None) -> List[InlineKeyboardButton]:
    cur = mode or active_exchange()
    def _btn(label: str, key: str) -> InlineKeyboardButton:
        mark = "✅ " if cur == key else ""
        cb = f"sc|{scan_tf}|{key}" if scan_tf else f"ex|{key}"
        return InlineKeyboardButton(f"{mark}{label}", callback_data=cb)
    return [
        _btn("Binance", "BINANCE"),
        _btn("OKX", "OKX"),
        _btn("Cả hai", "ALL"),
    ]


def _home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            _exchange_buttons(),
            [
                InlineKeyboardButton("📡 Quét 15m", callback_data="sc|15m"),
                InlineKeyboardButton("📡 Quét 1h", callback_data="sc|1h"),
                InlineKeyboardButton("📡 Quét 4h", callback_data="sc|4h"),
            ],
            [
                InlineKeyboardButton("🧪 Vị thế", callback_data="pos"),
                InlineKeyboardButton("📊 Thống kê", callback_data="st"),
                InlineKeyboardButton("📜 Lịch sử", callback_data="hi"),
            ],
        ]
    )


def _make_signal_keyboard(s: Signal) -> InlineKeyboardMarkup:
    raw_id = hub.raw_exchange_id(s.exchange, s.symbol)
    row1 = [
        InlineKeyboardButton("🔄 Làm mới", callback_data=f"dt|{s.exchange}|{raw_id}|{s.timeframe}"),
        InlineKeyboardButton("📊 Chart", callback_data=f"ch|{s.exchange}|{raw_id}|{s.timeframe}"),
        InlineKeyboardButton("🌊 Flow", callback_data=f"fl|{s.exchange}|{raw_id}"),
    ]
    row2 = []
    if s.side in ("LONG", "SHORT"):
        row2.append(
            InlineKeyboardButton(
                f"🧪 Mở Paper {s.side}",
                callback_data=f"op|{s.exchange}|{raw_id}|{s.timeframe}",
            )
        )
    row2.append(InlineKeyboardButton(f"📡 Quét {s.timeframe}", callback_data=f"sc|{s.timeframe}"))
    return InlineKeyboardMarkup([row1, row2])


# ============ MOBILE-FIRST SIGNAL CARD ============

def signal_text(s: Signal, compact: bool = False) -> str:
    icon, side_lbl = _side_badge(s.side)
    status_lbl = (
        "ĐỦ CHUẨN"
        if s.ready
        else ("ĐANG CANH" if s.side != "WAIT" else "ĐỨNG NGOÀI")
    )
    sym_short = _short_sym(s.symbol)
    q_bar = _bar(s.quality, 100, 10)

    mtf_chips = " · ".join(
        f"{m['tf']}{'🟢' if m['score'] >= 0.8 else ('🔴' if m['score'] <= -0.8 else '⚪')}"
        for m in s.mtf_details
    ) or f"{s.aligned}/{s.frames}"

    header = [
        f"<blockquote>{icon} <b>{side_lbl} · {status_lbl}</b>",
        f"<b>{_esc(sym_short)}</b>  ·  {s.exchange}  ·  <code>{s.timeframe}</code>",
        f"Hạng  <code>{q_bar}</code> <b>{s.quality}/100</b>",
        f"Điểm  <code>{s.score:+.2f}/6</code> (ngưỡng ±{s.min_thresh:.1f})",
        f"MTF   {mtf_chips} ({s.aligned}/{s.frames})</blockquote>",
    ]

    blocks = ["\n".join(header)]

    if s.side != "WAIT":
        sl_sign = "-" if s.side == "LONG" else "+"
        ticket = "\n".join(
            [
                f"ENTRY   {fmt_price(s.entry)}",
                f"SL      {fmt_price(s.sl)}  ({sl_sign}{s.sl_pct:.2f}%)",
                f"TP1     {fmt_price(s.tp1)}  ({s.rr1:.2f}R)",
                f"TP2     {fmt_price(s.tp2)}  ({s.rr2:.2f}R)",
                f"LIQ{SETTINGS.leverage:>2}x  {fmt_price(s.liq_3x)}",
            ]
        )
        blocks.append(f"<pre>{_esc(ticket)}</pre>")

    if compact:
        # Used when fitting inside a photo caption (<=1024 plain chars)
        quick_info = []
        if s.vp:
            quick_info.append(f"POC <code>{fmt_price(s.vp['poc'])}</code>")
        if s.flow and s.flow.get("oi_change_24h") is not None:
            quick_info.append(f"OI24h <b>{s.flow['oi_change_24h']:+.1f}%</b>")
        if s.flow and s.flow.get("funding") is not None:
            quick_info.append(f"FR <b>{s.flow['funding']*100:+.3f}%</b>")
        if quick_info:
            blocks.append(" · ".join(quick_info))
        blocks.append(f"<blockquote expandable><b>▸ Tóm tắt</b>\n{_esc(s.reason)}</blockquote>")
        return "\n".join(blocks)

    # Full collapsible breakdown (clean by default on mobile!)
    details: List[str] = ["<b>▸ Cấu trúc &amp; Vùng giá</b>"]
    if s.zones:
        b_lo, b_hi = s.zones["buy"]
        s_lo, s_hi = s.zones["sell"]
        details.append(f"BUY  : <code>{fmt_price(b_lo)} – {fmt_price(b_hi)}</code>")
        details.append(f"SELL : <code>{fmt_price(s_lo)} – {fmt_price(s_hi)}</code>")
    if s.vp:
        details.append(
            f"POC  : <code>{fmt_price(s.vp['poc'])}</code> "
            f"(<code>{fmt_price(s.vp['val'])}</code>–<code>{fmt_price(s.vp['vah'])}</code>)"
        )
    if s.fib:
        nr = s.fib["nearest"]
        details.append(
            f"Fib  : <code>{nr['level']:.3f}</code> ({fmt_price(nr['price'])}, cách {s.fib['distance_pct']:.2f}%)"
        )
    details.append(f"5M   : <b>{_esc(s.confirm_5m_label)}</b> · Nến: {_esc(s.candle)}")
    details.append(f"ATR  : <code>{s.atr_pct:.2f}%</code> · Hiệu quả: <code>{s.efficiency * 100:.0f}%</code>")

    details.append("\n<b>▸ Đa khung (MTF)</b>")
    for m in s.mtf_details:
        m_dot = "🟢" if m["score"] >= 0.8 else ("🔴" if m["score"] <= -0.8 else "⚪")
        details.append(f"{m_dot} <code>{m['tf']:<3} {m['regime']:<10}</code> <b>{m['score']:+.1f}</b>")

    flow_lines: List[str] = []
    if s.vd and s.vd.get("available"):
        flow_lines.append(f"Delta  : {_esc(s.vd['detail'])}")
    if s.flow:
        f = s.flow
        fr_s = f"{f['funding']*100:+.4f}%" if f.get("funding") is not None else "N/A"
        oi_s = f"{f['oi_change_24h']:+.2f}%" if f.get("oi_change_24h") is not None else "N/A"
        tk_s = f"{f['taker_ratio_5m']:.2f}" if f.get("taker_ratio_5m") is not None else "N/A"
        ob_s = f"{f['ob_imbalance']*100:+.1f}%" if f.get("ob_imbalance") is not None else "N/A"
        flow_lines.append(f"Funding: <code>{fr_s}</code>  ·  OI 24h: <code>{oi_s}</code>")
        flow_lines.append(f"Taker5m: <code>{tk_s}</code>  ·  OB: <code>{ob_s}</code>")
        if f.get("long_ratio") is not None:
            flow_lines.append(f"L/S TK : <code>{f['long_ratio']*100:.0f}% / {f['short_ratio']*100:.0f}%</code>")
    if s.btc_corr:
        flow_lines.append(f"BTC    : corr <code>{s.btc_corr['corr']:.2f}</code> ({s.btc_corr['btc_score']:+.1f})")
    if s.fng and s.fng.get("value") is not None:
        flow_lines.append(f"F&amp;G    : <b>{s.fng['value']}</b> ({_esc(s.fng['classification'])})")

    if flow_lines:
        details.append("\n<b>▸ Dòng tiền &amp; Vĩ mô</b>")
        details.extend(flow_lines)

    details.append("\n<b>▸ Lý do</b>")
    details.append(_esc(s.reason))

    blocks.append(f"<blockquote expandable>{chr(10).join(details)}</blockquote>")
    blocks.append("<i>Chạm mục trên để mở chi tiết · Chỉ mô phỏng, không gửi lệnh thật</i>")
    return "\n\n".join(blocks)


def flow_text(exchange: str, symbol: str, flow: Dict) -> str:
    sym_short = _short_sym(symbol)
    oi_c = _compact_num(flow.get("oi_contracts"))
    oi24 = f"{flow['oi_change_24h']:+.2f}%" if flow.get("oi_change_24h") is not None else "N/A"
    oi5 = f"{flow['oi_change_5m']:+.2f}%" if flow.get("oi_change_5m") is not None else "N/A"
    fr_v = f"{flow['funding']*100:+.4f}%" if flow.get("funding") is not None else "N/A"
    fr_tr = flow.get("funding_trend", "N/A")

    lines = [
        f"<blockquote>🌊 <b>DÒNG TIỀN &amp; PHÁI SINH</b>\n<b>{_esc(sym_short)}</b>  ·  {exchange}</blockquote>",
    ]
    tbl = [
        f"OI HĐ    {oi_c}",
        f"OI 24h   {oi24}",
        f"OI 5m    {oi5}",
        f"Funding  {fr_v} ({fr_tr})",
    ]
    if flow.get("mark_price"):
        tbl.append(f"Mark     {fmt_price(flow['mark_price'])}")
    if flow.get("index_price"):
        tbl.append(f"Index    {fmt_price(flow['index_price'])}")
    lines.append(f"<pre>{_esc(chr(10).join(tbl))}</pre>")

    gauges: List[str] = []
    if flow.get("long_ratio") is not None:
        lp = flow["long_ratio"] * 100
        sp = flow["short_ratio"] * 100
        gauges.append(f"<b>Tài khoản L/S</b>\n<code>{_bar(lp, 100, 12)}</code> L <b>{lp:.0f}%</b> / S <b>{sp:.0f}%</b>")
    if flow.get("taker_ratio_12h") is not None or flow.get("taker_ratio_5m") is not None:
        tk12 = flow.get("taker_ratio_12h")
        tk5 = flow.get("taker_ratio_5m")
        tk_parts = []
        if tk12 is not None:
            tk_parts.append(f"12h <code>{tk12:.2f}</code>")
        if tk5 is not None:
            tk_parts.append(f"5m <code>{tk5:.2f}</code>")
        base_r = tk5 if tk5 is not None else (tk12 or 1.0)
        buy_pct = max(0.0, min(100.0, (base_r / (1.0 + base_r)) * 100))
        gauges.append(f"<b>Taker Mua/Bán</b>\n<code>{_bar(buy_pct, 100, 12)}</code> {' · '.join(tk_parts)}")
    if flow.get("ob_imbalance") is not None:
        bid_p = flow.get("ob_bid_pct", 50.0)
        imb = flow["ob_imbalance"] * 100
        spr = flow.get("ob_spread_pct", 0.0)
        gauges.append(
            f"<b>Order Book (20 mức)</b>\n<code>{_bar(bid_p, 100, 12)}</code> "
            f"Bid <b>{bid_p:.0f}%</b> ({imb:+.1f}%)\nSpread: <code>{spr:.4f}%</code>"
        )
    if gauges:
        lines.append("\n\n".join(gauges))

    notes = flow.get("notes") or []
    note_txt = "\n".join(f"• {_esc(n)}" for n in notes) if notes else "• Chưa có tín hiệu dòng tiền bất thường."
    lines.append(f"<blockquote expandable><b>▸ Nhận định</b>\n{note_txt}</blockquote>")
    return "\n\n".join(lines)


# ============ MARKET ANALYSIS PIPELINES ============

async def run_single_analysis(exchange: str, symbol: str, tf: str, allow_wait: bool = True, quote_volume: float = 0.0):
    await hub.ensure_ready(exchange)
    tf2, tf3 = MTF_MAP.get(tf, ("1h", "4h"))
    btc_sym = "BTC/USDT:USDT"

    tasks = [
        hub.candles(exchange, symbol, tf, 240, use_cache=True),
        hub.candles(exchange, symbol, tf2, 220, use_cache=True) if tf2 else asyncio.sleep(0, None),
        hub.candles(exchange, symbol, tf3, 220, use_cache=True) if tf3 else asyncio.sleep(0, None),
        hub.candles(exchange, symbol, "5m", 220, use_cache=True) if tf != "5m" else asyncio.sleep(0, None),
        hub.fetch_fng() if SETTINGS.enable_fng else asyncio.sleep(0, None),
        hub.candles(exchange, btc_sym, tf, 220, use_cache=True)
        if (SETTINGS.enable_btc_corr and symbol != btc_sym)
        else asyncio.sleep(0, None),
    ]
    bars_main, bars_m2, bars_m3, bars_5m, fng, btc_bars = await asyncio.gather(*tasks, return_exceptions=True)
    if isinstance(bars_main, Exception) or not bars_main:
        raise RuntimeError(f"Không lấy được dữ liệu nến {symbol} ({tf}): {bars_main}")
    bars_m2 = None if isinstance(bars_m2, Exception) else bars_m2
    bars_m3 = None if isinstance(bars_m3, Exception) else bars_m3
    bars_5m = bars_main if tf == "5m" else (None if isinstance(bars_5m, Exception) else bars_5m)
    fng = None if isinstance(fng, Exception) else fng
    btc_bars = None if isinstance(btc_bars, Exception) else btc_bars

    ref = bars_main[max(0, len(bars_main) - 25)]
    pct_ch = ((bars_main[-1]["close"] - ref["close"]) / ref["close"] * 100) if ref["close"] > 0 else 0.0
    flow = await hub.fetch_futures_flow(exchange, symbol, pct_ch, include_orderbook=SETTINGS.enable_orderbook)

    sig = analyze_full(
        exchange=exchange,
        symbol=symbol,
        timeframe=tf,
        bars_main=bars_main,
        bars_mtf2=bars_m2,
        bars_mtf3=bars_m3,
        bars_5m=bars_5m,
        tf2_name=tf2,
        tf3_name=tf3,
        flow=flow,
        btc_bars=btc_bars,
        fng=fng,
        quote_volume=quote_volume,
        leverage=SETTINGS.leverage,
        allow_wait=allow_wait,
    )
    return sig, bars_main


async def scan_market(tf: Optional[str] = None, exchange_mode: Optional[str] = None) -> Tuple[List[Signal], List[str]]:
    use_tf = tf if (tf in TIMEFRAMES) else SETTINGS.default_tf
    targets = _ex_tuple(exchange_mode)
    await hub.ensure_ready(only=targets)
    results: List[Signal] = []
    errors: List[str] = []

    for name in targets:
        if name not in hub.ready:
            continue
        try:
            liquid = await hub.liquid_symbols(name, SETTINGS.max_symbols, SETTINGS.min_quote_volume)
        except Exception as e:
            errors.append(f"{name}: {str(e)[:120]}")
            continue

        tf2, tf3 = MTF_MAP.get(use_tf, ("1h", "4h"))
        funding_map = await hub.fetch_funding_map_binance() if name == "BINANCE" else {}
        fng = await hub.fetch_fng() if SETTINGS.enable_fng else None
        btc_bars = None
        if SETTINGS.enable_btc_corr:
            try:
                btc_bars = await hub.candles(name, "BTC/USDT:USDT", use_tf, 220, use_cache=True)
            except Exception:
                btc_bars = None

        sem = asyncio.Semaphore(SETTINGS.concurrency)

        async def one(sym: str, vol: float, last: float, pct: float):
            async with sem:
                try:
                    t_list = await asyncio.gather(
                        hub.candles(name, sym, use_tf, 220, use_cache=True),
                        hub.candles(name, sym, tf2, 200, use_cache=True) if tf2 else asyncio.sleep(0, None),
                        hub.candles(name, sym, tf3, 200, use_cache=True) if tf3 else asyncio.sleep(0, None),
                    )
                    b_main, b_m2, b_m3 = t_list
                    if not b_main or len(b_main) < 130:
                        return
                    raw_id = hub.raw_exchange_id(name, sym)
                    fr = funding_map.get(raw_id)
                    basic_flow = {"funding": fr, "score": 0.0} if fr is not None else None
                    s_pre = analyze_full(
                        name, sym, use_tf, b_main, b_m2, b_m3,
                        bars_5m=None, tf2_name=tf2, tf3_name=tf3,
                        flow=basic_flow, btc_bars=btc_bars, fng=fng,
                        quote_volume=vol, leverage=SETTINGS.leverage, allow_wait=False,
                    )
                    if not s_pre:
                        return
                    b5 = b_main if use_tf == "5m" else await hub.candles(name, sym, "5m", 200, use_cache=True)
                    flow = await hub.fetch_futures_flow(name, sym, pct, include_orderbook=False)
                    s_full = analyze_full(
                        name, sym, use_tf, b_main, b_m2, b_m3,
                        bars_5m=b5, tf2_name=tf2, tf3_name=tf3,
                        flow=flow, btc_bars=btc_bars, fng=fng,
                        quote_volume=vol, leverage=SETTINGS.leverage, allow_wait=False,
                    )
                    if s_full:
                        results.append(s_full)
                except Exception as e:
                    log.debug("%s %s scan skip: %s", name, sym, e)

        await asyncio.gather(*(one(*row) for row in liquid))

    results.sort(key=lambda x: (x.ready, x.quality, abs(x.score)), reverse=True)
    return results, errors


async def send_signal_with_optional_chart(bot, chat_id: int, sig: Signal, bars: Optional[List[Dict]] = None, reply_to=None):
    kb = _make_signal_keyboard(sig)
    full_text = signal_text(sig, compact=False)

    if SETTINGS.enable_chart_attach and bars and len(bars) >= 20:
        from .chart import render_candles
        chart = render_candles(bars, sig.exchange, sig.symbol, sig.timeframe, signal=sig)
        try:
            if _html_plain_len(full_text) <= 980:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=chart,
                    caption=full_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                    reply_to_message_id=reply_to,
                )
                return
            else:
                # Unified compact caption on photo + clean expandable card right below
                cap = signal_text(sig, compact=True)
                if _html_plain_len(cap) <= 980:
                    await bot.send_photo(
                        chat_id=chat_id,
                        photo=chart,
                        caption=cap,
                        parse_mode=ParseMode.HTML,
                        reply_markup=kb,
                        reply_to_message_id=reply_to,
                    )
                    return
                await bot.send_photo(chat_id=chat_id, photo=chart, reply_to_message_id=reply_to)
        except Exception:
            log.exception("Failed to send chart photo")
        finally:
            chart.close()

    await bot.send_message(
        chat_id=chat_id,
        text=full_text,
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
        reply_to_message_id=reply_to,
    )


def _format_scan_output(
    tf: str,
    results: List[Signal],
    errors: List[str],
    exchange_mode: Optional[str] = None,
) -> Tuple[str, InlineKeyboardMarkup]:
    mode = exchange_mode or active_exchange()
    ready = [x for x in results if x.ready][:8]
    watch = [x for x in results if not x.ready][:6]

    watch_state = "BẬT" if is_watching() else "TẮT"
    paper_state = "BẬT" if is_paper_on() else "TẮT"
    show_ex = mode == "ALL"

    blocks = [
        f"<blockquote>📡 <b>QUÉT {_ex_label(mode)} · <code>{tf}</code></b>\n"
        f"Đủ chuẩn: <b>{len(ready)}</b>  ·  Đang canh: <b>{len(watch)}</b>\n"
        f"Tự canh: <b>{watch_state}</b>  ·  Paper Auto: <b>{paper_state}</b></blockquote>"
    ]

    if ready:
        hdr = "S CẶP      HƯỚNG ĐIỂM ENTRY" if show_ex else "CẶP       HƯỚNG  ĐIỂM  ENTRY"
        rows = [hdr]
        for s in ready:
            side_t = "LONG " if s.side == "LONG" else "SHORT"
            tkr = _ticker_only(s.symbol)[:8]
            if show_ex:
                rows.append(f"{s.exchange[0]} {tkr:<8} {side_t} {s.quality:>3}  {fmt_price(s.entry)}")
            else:
                rows.append(f"{tkr:<9} {side_t}  {s.quality:>3}   {fmt_price(s.entry)}")
        blocks.append(f"<b>🎯 ĐỦ ĐIỀU KIỆN SNIPER</b>\n<pre>{_esc(chr(10).join(rows))}</pre>")
    else:
        blocks.append("<i>Chưa có kèo vượt đủ bộ lọc SNIPER. Đứng ngoài là lựa chọn hợp lệ.</i>")

    if watch:
        w_hdr = "S CẶP      HƯỚNG ĐIỂM SCORE" if show_ex else "CẶP       HƯỚNG  ĐIỂM  SCORE"
        w_rows = [w_hdr]
        for s in watch:
            side_t = "LONG " if s.side == "LONG" else "SHORT"
            tkr = _ticker_only(s.symbol)[:8]
            if show_ex:
                w_rows.append(f"{s.exchange[0]} {tkr:<8} {side_t} {s.quality:>3}  {s.score:+.2f}")
            else:
                w_rows.append(f"{tkr:<9} {side_t}  {s.quality:>3}   {s.score:+.2f}")
        blocks.append(f"<blockquote expandable><b>👀 Đang canh ({len(watch)})</b>\n<pre>{_esc(chr(10).join(w_rows))}</pre></blockquote>")

    if errors:
        blocks.append(f"⚠️ <i>{_esc(' | '.join(errors))}</i>")

    blocks.append("<i>Chọn sàn để quét riêng hoặc chạm kèo xem chi tiết:</i>")

    # Quick tap-to-inspect buttons for top setups (2 per row)
    pick = (ready + watch)[:6]
    btn_rows: List[List[InlineKeyboardButton]] = []
    cur: List[InlineKeyboardButton] = []
    for s in pick:
        raw_id = hub.raw_exchange_id(s.exchange, s.symbol)
        dot = "🟢" if s.side == "LONG" else "🔴"
        tag = f"({s.exchange[0]})" if show_ex else ""
        cur.append(
            InlineKeyboardButton(
                f"{dot} {_ticker_only(s.symbol)[:6]}{tag} {s.quality}",
                callback_data=f"dt|{s.exchange}|{raw_id}|{tf}",
            )
        )
        if len(cur) == 2:
            btn_rows.append(cur)
            cur = []
    if cur:
        btn_rows.append(cur)

    # Exchange switcher row (re-scans immediately on tapped exchange!)
    btn_rows.append(_exchange_buttons(mode=mode, scan_tf=tf))
    btn_rows.append(
        [
            InlineKeyboardButton(f"🔄 Quét lại {tf}", callback_data=f"sc|{tf}|{mode}"),
            InlineKeyboardButton("🧪 Vị thế", callback_data="pos"),
        ]
    )
    return "\n\n".join(blocks), InlineKeyboardMarkup(btn_rows)


async def _build_positions_view() -> Tuple[str, Optional[InlineKeyboardMarkup]]:
    rows = book.open_positions()
    if not rows:
        return (
            "<blockquote>🧪 <b>VỊ THẾ PAPER</b>\nHiện không có vị thế nào đang mở.</blockquote>",
            InlineKeyboardMarkup(
                [[InlineKeyboardButton("📡 Quét 15m", callback_data="sc|15m"), InlineKeyboardButton("📊 Thống kê", callback_data="st")]]
            ),
        )
    await hub.ensure_ready()
    total_unr = 0.0
    cards: List[str] = []
    btn_rows: List[List[InlineKeyboardButton]] = []

    for p in rows:
        mark = await hub.fetch_ticker_price(p["exchange"], p["symbol"])
        unr_val = None
        if mark is not None:
            direction = 1 if p["side"] == "LONG" else -1
            unr_val = (mark - p["entry"]) * direction * p["remaining"]
            total_unr += unr_val
        icon = "🟢" if p["side"] == "LONG" else "🔴"
        pnl_icon = "🟢" if (unr_val is not None and unr_val >= 0) else ("🔴" if unr_val is not None else "⚪")
        tkr = _ticker_only(p["symbol"])
        liq_txt = fmt_price(p["liq_price"]) if p["liq_price"] else "N/A"
        unr_txt = f"{unr_val:+.2f} USDT" if unr_val is not None else "—"
        tp1_mark = " ✓" if p["tp1_done"] else ""
        tbl = "\n".join(
            [
                f"Entry  {fmt_price(p['entry'])}  ({p['lev']}x)",
                f"Giá    {fmt_price(mark) if mark is not None else '—'}",
                f"SL     {fmt_price(p['sl'])}  | Liq {liq_txt}",
                f"TP1    {fmt_price(p['tp1'])}{tp1_mark}",
                f"TP2    {fmt_price(p['tp2'])}",
                f"PnL    {unr_txt}",
            ]
        )
        cards.append(
            f"<b>#{p['id']} · {icon} {_esc(_short_sym(p['symbol']))} · {p['side']}</b>  {pnl_icon}\n"
            f"<pre>{_esc(tbl)}</pre>"
        )
        raw_id = hub.raw_exchange_id(p["exchange"], p["symbol"])
        btn_rows.append(
            [
                InlineKeyboardButton(f"❌ Đóng #{p['id']} {tkr}", callback_data=f"cl|{p['id']}"),
                InlineKeyboardButton(f"📊 Chart {tkr}", callback_data=f"ch|{p['exchange']}|{raw_id}|{p['tf'] or SETTINGS.default_tf}"),
            ]
        )

    btn_rows.append([InlineKeyboardButton("🔄 Cập nhật giá", callback_data="pos"), InlineKeyboardButton("📊 Thống kê", callback_data="st")])
    head_icon = "🟢" if total_unr >= 0 else "🔴"
    header = (
        f"<blockquote>🧪 <b>VỊ THẾ ĐANG MỞ ({len(rows)})</b>\n"
        f"PnL tạm tính: {head_icon} <b>{total_unr:+.2f} USDT</b></blockquote>"
    )
    return header + "\n\n" + "\n\n".join(cards), InlineKeyboardMarkup(btn_rows)


def _build_stats_card(s: Dict) -> str:
    pf_s = "∞" if s["profit_factor"] == float("inf") else f"{s['profit_factor']:.2f}"
    pnl_icon = "🟢" if s["pnl"] >= 0 else "🔴"
    wr_bar = _bar(s["win_rate"], 100, 10)
    tbl = "\n".join(
        [
            f"Số dư      {s['balance']:,.2f} USDT",
            f"Vốn gốc    {s['initial']:,.2f} USDT",
            f"PnL chốt   {s['pnl']:+,.2f} USDT",
            f"Lệnh đóng  {s['trades']} ({s['wins']}W / {s['losses']}L)",
            f"Đang mở    {s['open']}",
            f"PF         {pf_s}",
            f"Kỳ vọng    {s['expectancy']:+.2f} USDT",
            f"Max DD     -{s['max_dd_pct']:.2f}%",
        ]
    )
    return (
        f"<blockquote>{pnl_icon} <b>THỐNG KÊ PAPER TRADING</b>\n"
        f"Win Rate  <code>{wr_bar}</code> <b>{s['win_rate']:.1f}%</b></blockquote>\n\n"
        f"<pre>{_esc(tbl)}</pre>"
    )


def _build_history_card(limit: int = 12) -> str:
    rows = book.history(min(30, max(1, limit)))
    if not rows:
        return "<blockquote>📜 <b>LỊCH SỬ PAPER</b>\nChưa có giao dịch đã đóng.</blockquote>"
    lines = ["CẶP      HƯỚNG  LÝ DO    PNL"]
    for r in rows:
        tkr = _ticker_only(r["symbol"])[:7]
        sd = "L" if r["side"] == "LONG" else "S"
        rs = (r["reason"] or "")[:7]
        ic = "+" if r["pnl"] > 0 else ("-" if r["pnl"] < 0 else "·")
        lines.append(f"{ic}{tkr:<7}  {sd}      {rs:<7}  {r['pnl']:+.2f}")
    return f"<blockquote>📜 <b>{len(rows)} LỆNH PAPER GẦN NHẤT</b></blockquote>\n\n<pre>{_esc(chr(10).join(lines))}</pre>"


# ============ COMMAND HANDLERS ============

def _build_home_text() -> str:
    watch_st = "🟢 BẬT" if is_watching() else "⚪ TẮT"
    paper_st = "🟢 BẬT" if is_paper_on() else "⚪ TẮT"
    return (
        f"<blockquote>🎯 <b>SNIPER DESK v2.1</b>\n"
        f"Sàn đang chọn: <b>{_ex_label()}</b>\n"
        f"Tự canh: {watch_st}  ·  Paper Auto: {paper_st}</blockquote>\n\n"
        "<i>Chọn sàn (Binance / OKX / Cả hai) và thao tác nhanh bên dưới:</i>\n\n"
        "<blockquote expandable><b>▸ Phân tích &amp; Quét kèo</b>\n"
        "<code>/exchange</code> — Chọn sàn quét mặc định\n"
        "<code>/scan 15m</code> — Quét sàn đang chọn\n"
        "<code>/scan binance 15m</code> · <code>/scan okx 1h</code>\n"
        "<code>/detail BINANCE BTC 15m</code> — Phân tích + chart\n"
        "<code>/chart OKX ETH 15m</code> — Biểu đồ nến tối\n"
        "<code>/flow BINANCE BTC</code> — OI, Funding, L/S, OB\n"
        "<code>/backtest BINANCE BTC 15m 1200</code> — Kiểm thử\n"
        "<code>/watch</code> · <code>/stopwatch</code> — Bật/tắt tự canh\n\n"
        "<b>▸ Vốn &amp; Paper Trade</b>\n"
        "<code>/risk vốn %rr lev entry sl long</code>\n"
        "<code>/paper on|off</code> — Tự vào lệnh mô phỏng\n"
        "<code>/open BINANCE BTC long e sl tp1 tp2 [lev]</code>\n"
        "<code>/close ID</code> · <code>/positions</code> · <code>/stats</code>\n"
        "<code>/history [n]</code> · <code>/paperreset [vốn]</code>\n"
        "<code>/id</code> — Lấy Chat ID khóa bot</blockquote>"
    )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    await update.effective_message.reply_text(
        _build_home_text(),
        parse_mode=ParseMode.HTML,
        reply_markup=_home_keyboard(),
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start_cmd(update, context)


async def exchange_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if context.args:
        mode = set_active_exchange(context.args[0])
        await update.effective_message.reply_text(
            f"<blockquote>🏦 Đã chuyển sàn mặc định sang: <b>{_ex_label(mode)}</b>\n"
            f"Lệnh <code>/scan</code> và tự canh 24/7 sẽ quét sàn này (lưu qua restart).</blockquote>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([_exchange_buttons(mode)]),
        )
        return
    mode = active_exchange()
    await update.effective_message.reply_text(
        f"<blockquote>🏦 <b>CHỌN SÀN QUÉT MẶC ĐỊNH</b>\n"
        f"Đang chọn: <b>{_ex_label(mode)}</b>\n"
        f"<i>Mẹo: chọn 1 sàn giúp giảm 50% RAM &amp; traffic trên host free.</i></blockquote>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([_exchange_buttons(mode)]),
    )


async def scan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    tf = SETTINGS.default_tf
    mode = active_exchange()
    for arg in (context.args or []):
        low = arg.lower()
        if low in TIMEFRAMES:
            tf = low
        elif low in ("binance", "bn", "okx", "all", "both"):
            mode = _norm_ex_mode(low)
    msg = await update.effective_message.reply_text(
        f"🔎 Đang quét <b>{_ex_label(mode)}</b> khung <code>{tf}</code>...",
        parse_mode=ParseMode.HTML,
    )
    try:
        results, errors = await scan_market(tf, exchange_mode=mode)
        text, kb = _format_scan_output(tf, results, errors, exchange_mode=mode)
        await msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception as e:
        log.exception("scan failed")
        await msg.edit_text(f"⚠️ Quét lỗi: {str(e)[:280]}")


async def detail_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text(
            "Cú pháp: <code>/detail BINANCE BTC 15m</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await hub.ensure_ready()
    ex, sym = _parse_ex_sym(context.args[0], context.args[1])
    if not ex:
        await update.effective_message.reply_text("Sàn phải là BINANCE hoặc OKX.")
        return
    tf = context.args[2].lower() if len(context.args) >= 3 else SETTINGS.default_tf
    if tf not in TIMEFRAMES:
        await update.effective_message.reply_text(f"Khung hợp lệ: {', '.join(TIMEFRAMES)}")
        return
    status = await update.effective_message.reply_text(f"⏳ Đang phân tích {_short_sym(sym)} ({tf})...")
    try:
        sig, bars = await run_single_analysis(ex, sym, tf, allow_wait=True)
        await status.delete()
        if not sig:
            await update.effective_message.reply_text("Chưa đủ 130 nến đã đóng để phân tích.")
            return
        await send_signal_with_optional_chart(context.bot, update.effective_chat.id, sig, bars=bars)
    except Exception as e:
        await status.edit_text(f"⚠️ Lỗi phân tích: {str(e)[:280]}")


async def chart_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text(
            "Cú pháp: <code>/chart OKX ETH 15m</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await hub.ensure_ready()
    ex, sym = _parse_ex_sym(context.args[0], context.args[1])
    if not ex:
        await update.effective_message.reply_text("Sàn phải là BINANCE hoặc OKX.")
        return
    tf = context.args[2].lower() if len(context.args) >= 3 else SETTINGS.default_tf
    if tf not in TIMEFRAMES:
        await update.effective_message.reply_text(f"Khung hợp lệ: {', '.join(TIMEFRAMES)}")
        return
    status = await update.effective_message.reply_text("📊 Đang vẽ biểu đồ...")
    try:
        sig, bars = await run_single_analysis(ex, sym, tf, allow_wait=True)
        from .chart import render_candles
        chart = render_candles(bars, ex, sym, tf, signal=sig)
        cap = (
            f"{_side_badge(sig.side)[0]} <b>{_short_sym(sym)}</b> · {ex} · <code>{tf}</code>\n"
            f"Hạng <b>{sig.quality}/100</b> · Score <code>{sig.score:+.2f}/6</code>"
            if sig
            else f"📊 <b>{_short_sym(sym)}</b> · {ex} · <code>{tf}</code>"
        )
        try:
            await update.effective_message.reply_photo(
                photo=chart,
                caption=cap,
                parse_mode=ParseMode.HTML,
                reply_markup=_make_signal_keyboard(sig) if sig else None,
            )
        finally:
            chart.close()
        await status.delete()
    except Exception as e:
        await status.edit_text(f"⚠️ Lỗi vẽ biểu đồ: {str(e)[:250]}")


async def flow_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text(
            "Cú pháp: <code>/flow BINANCE BTC</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await hub.ensure_ready()
    ex, sym = _parse_ex_sym(context.args[0], context.args[1])
    if not ex:
        await update.effective_message.reply_text("Sàn phải là BINANCE hoặc OKX.")
        return
    status = await update.effective_message.reply_text(f"🌊 Đang tải dòng tiền {_short_sym(sym)}...")
    try:
        bars = await hub.candles(ex, sym, "1h", 30, use_cache=True)
        pct = ((bars[-1]["close"] - bars[0]["close"]) / bars[0]["close"] * 100) if len(bars) >= 2 and bars[0]["close"] > 0 else 0.0
        flow = await hub.fetch_futures_flow(ex, sym, pct, include_orderbook=True)
        raw_id = hub.raw_exchange_id(ex, sym)
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🔄 Làm mới", callback_data=f"fl|{ex}|{raw_id}"),
                    InlineKeyboardButton("📊 Phân tích", callback_data=f"dt|{ex}|{raw_id}|{SETTINGS.default_tf}"),
                ]
            ]
        )
        await status.edit_text(flow_text(ex, sym, flow), parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception as e:
        await status.edit_text(f"⚠️ Lỗi tải Flow: {str(e)[:250]}")


async def backtest_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text(
            "Cú pháp: <code>/backtest BINANCE BTC 15m 1200</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await hub.ensure_ready()
    ex, sym = _parse_ex_sym(context.args[0], context.args[1])
    if not ex:
        await update.effective_message.reply_text("Sàn phải là BINANCE hoặc OKX.")
        return
    tf = context.args[2].lower() if len(context.args) >= 3 else "15m"
    if tf not in TIMEFRAMES:
        await update.effective_message.reply_text(f"Khung hợp lệ: {', '.join(TIMEFRAMES)}")
        return
    count = int(context.args[3]) if (len(context.args) >= 4 and context.args[3].isdigit()) else 1200
    count = max(300, min(2500, count))
    status = await update.effective_message.reply_text(f"🧪 Đang backtest {_short_sym(sym)} ({tf}, {count} nến)...")
    try:
        tf2, tf3 = MTF_MAP.get(tf, ("1h", "4h"))
        b_main = await hub.candles_paginated(ex, sym, tf, count)
        b_m2 = await hub.candles_paginated(ex, sym, tf2, 400) if tf2 else None
        b_m3 = await hub.candles_paginated(ex, sym, tf3, 300) if tf3 else None
        rep = run_backtest(
            b_main, tf, htf2_bars=b_m2, htf3_bars=b_m3, tf2=tf2, tf3=tf3,
            fee_per_side=SETTINGS.fee_rate, slip_rate=SETTINGS.slippage_rate, funding_8h=SETTINGS.funding_rate_8h,
        )
        pf_s = "∞" if rep["profit_factor"] == float("inf") else f"{rep['profit_factor']:.2f}"
        icon = "🟢" if rep["total_r"] >= 0 else "🔴"
        tbl = "\n".join(
            [
                f"Tổng R     {rep['total_r']:+.2f}R ({rep['trades_count']} lệnh)",
                f"Win/Loss   {rep['wins']}W / {rep['losses']}L / {rep['evens']}E",
                f"PF / Exp   {pf_s}  |  {rep['expectancy']:+.2f}R",
                f"Avg W / L  +{rep['avg_win']:.2f}R / -{rep['avg_loss']:.2f}R",
                f"MFE / MAE  +{rep['avg_mfe']:.2f}R / {rep['avg_mae']:.2f}R",
                f"Max DD     {rep['max_drawdown']:.2f}R (streak {rep['max_loss_streak']})",
                f"LONG       {rep['long_r']:+.2f}R ({rep['long_n']})",
                f"SHORT      {rep['short_r']:+.2f}R ({rep['short_n']})",
                f"Phí & Slip {rep['total_costs']:.2f}R",
            ]
        )
        caption = (
            f"<blockquote>{icon} <b>BACKTEST · {_esc(_short_sym(sym))} · <code>{tf}</code></b>\n"
            f"Win Rate  <code>{_bar(rep['win_rate'], 100, 10)}</code> <b>{rep['win_rate']:.1f}%</b></blockquote>\n\n"
            f"<pre>{_esc(tbl)}</pre>"
        )
        if SETTINGS.enable_chart_attach:
            from .chart import render_equity_curve
            chart = render_equity_curve(
                rep["equity_curve"],
                f"Backtest: {_short_sym(sym)} ({ex} · {tf})",
                baseline=0.0,
                unit="R",
            )
            try:
                await update.effective_message.reply_photo(photo=chart, caption=caption, parse_mode=ParseMode.HTML)
            finally:
                chart.close()
        else:
            await update.effective_message.reply_text(caption, parse_mode=ParseMode.HTML)
        await status.delete()
    except Exception as e:
        log.exception("backtest failed")
        await status.edit_text(f"⚠️ Backtest lỗi: {str(e)[:280]}")


async def risk_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 6:
        await update.effective_message.reply_text(
            "<blockquote>🛡️ <b>CÚ PHÁP TÍNH VỐN</b>\n"
            "<code>/risk vốn rủi_ro% đòn_bẩy entry sl long|short</code>\n"
            "Ví dụ: <code>/risk 1000 1 5 95000 93500 long</code></blockquote>",
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        cap = float(context.args[0])
        rpct = float(context.args[1])
        lev = float(context.args[2])
        entry = float(context.args[3])
        sl = float(context.args[4])
        side = context.args[5].upper()
    except ValueError:
        await update.effective_message.reply_text("⚠️ Các thông số số học không hợp lệ.")
        return
    r = calculate_risk(cap, rpct, lev, entry, sl, side, SETTINGS.fee_rate, SETTINGS.slippage_rate)
    if r["error"]:
        await update.effective_message.reply_text(f"⚠️ {r['error']}")
        return

    icon = "🟢" if r["side"] == "LONG" else "🔴"
    warn = (
        "\n\n<blockquote>🚨 <b>NGUY HIỂM:</b> Giá thanh lý nằm TRƯỚC Stop Loss! Hãy giảm đòn bẩy ngay.</blockquote>"
        if r["liq_before_sl"]
        else ""
    )
    info = "\n".join(
        [
            f"Khối lượng  {r['qty']:.5f}",
            f"Danh nghĩa  ${r['notional']:,.2f}",
            f"Ký quỹ {lev:.0f}x   ${r['margin']:,.2f} ({r['margin_pct']:.1f}%)",
            f"Rủi ro      ${r['risk_budget']:,.2f} (SL {r['sl_pct']:.2f}%)",
            f"Phí ước tính ${r['fee_usd']:,.2f}",
            f"Thanh lý    {fmt_price(r['liq_price'])}",
        ]
    )
    t_rows = ["MỤC TIÊU  GIÁ          LÃI ƯỚC"]
    for rr, px, pf in r["targets"]:
        t_rows.append(f"{rr:.1f}R      {fmt_price(px):<12} +${pf:,.2f}")
    await update.effective_message.reply_text(
        f"<blockquote>🛡️ <b>QUẢN LÝ VỐN · {icon} {r['side']}</b></blockquote>\n\n"
        f"<pre>{_esc(info)}</pre>\n\n"
        f"<pre>{_esc(chr(10).join(t_rows))}</pre>{warn}",
        parse_mode=ParseMode.HTML,
    )


async def watch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    set_watching(True)
    book.add_subscriber(update.effective_chat.id)
    await update.effective_message.reply_text(
        f"<blockquote>👁️ <b>ĐÃ BẬT TỰ CANH</b>\n"
        f"Chu kỳ: <b>{SETTINGS.scan_interval // 60} phút</b>  ·  Khung: <code>{SETTINGS.default_tf}</code>\n"
        f"Tối đa: <b>{SETTINGS.max_daily_alerts} kèo/ngày</b> (lưu qua restart)\n"
        "Dùng <code>/stopwatch</code> để tạm dừng.</blockquote>",
        parse_mode=ParseMode.HTML,
    )


async def stopwatch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    set_watching(False)
    await update.effective_message.reply_text(
        "<blockquote>⏸️ <b>ĐÃ TẮT TỰ CANH</b>\nCác vị thế Paper đang mở vẫn được giám sát SL/TP/Thanh lý.</blockquote>",
        parse_mode=ParseMode.HTML,
    )


async def paper_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if context.args:
        arg = context.args[0].lower()
        if arg in ("on", "bat", "bật"):
            set_paper_on(True)
        elif arg in ("off", "tat", "tắt"):
            set_paper_on(False)
    st = "🟢 ĐANG BẬT" if is_paper_on() else "⚪ ĐANG TẮT"
    await update.effective_message.reply_text(
        f"<blockquote>🧪 <b>PAPER AUTO: {st}</b>\nDùng <code>/paper on</code> hoặc <code>/paper off</code> (lưu qua restart).</blockquote>",
        parse_mode=ParseMode.HTML,
    )


async def open_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 7:
        await update.effective_message.reply_text(
            "Cú pháp: <code>/open BINANCE BTC long entry sl tp1 tp2 [đòn_bẩy]</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await hub.ensure_ready()
    ex, sym = _parse_ex_sym(context.args[0], context.args[1])
    if not ex:
        await update.effective_message.reply_text("Sàn phải là BINANCE hoặc OKX.")
        return
    try:
        side = context.args[2].upper()
        entry, sl, tp1, tp2 = map(float, context.args[3:7])
        lev = int(context.args[7]) if len(context.args) >= 8 else SETTINGS.leverage
    except ValueError:
        await update.effective_message.reply_text("⚠️ Giá trị số không hợp lệ.")
        return
    ok, note = book.manual_open(ex, sym, side, SETTINGS.default_tf, entry, sl, tp1, tp2, lev=lev)
    await update.effective_message.reply_text(("🧪 " if ok else "⚠️ ") + note)


async def close_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "Cú pháp: <code>/close ID_VỊ_THẾ</code> (xem ID trong /positions)",
            parse_mode=ParseMode.HTML,
        )
        return
    pid = int(context.args[0])
    pos = next((p for p in book.open_positions() if p["id"] == pid), None)
    if not pos:
        await update.effective_message.reply_text(f"⚠️ Không tìm thấy vị thế mở #{pid}.")
        return
    await hub.ensure_ready(pos["exchange"])
    price = await hub.fetch_ticker_price(pos["exchange"], pos["symbol"]) or pos["entry"]
    ok, note = book.close_position_by_id(pid, price, reason="ĐÓNG TAY")
    await update.effective_message.reply_text(("🏁 " if ok else "⚠️ ") + note)


async def positions_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    text, kb = await _build_positions_view()
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    s = book.stats()
    caption = _build_stats_card(s)
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🧪 Vị thế", callback_data="pos"), InlineKeyboardButton("📜 Lịch sử", callback_data="hi")]]
    )
    if SETTINGS.enable_chart_attach:
        from .chart import render_equity_curve
        chart = render_equity_curve(s["equity_curve"], "Paper Trading Equity (USDT)", baseline=s["initial"], unit="USDT")
        try:
            await update.effective_message.reply_photo(photo=chart, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
        finally:
            chart.close()
    else:
        await update.effective_message.reply_text(caption, parse_mode=ParseMode.HTML, reply_markup=kb)


async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    lim = int(context.args[0]) if (context.args and context.args[0].isdigit()) else 12
    await update.effective_message.reply_text(
        _build_history_card(lim),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📊 Thống kê", callback_data="st")]]),
    )


async def paperreset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    try:
        bal = float(context.args[0]) if context.args else SETTINGS.paper_balance
    except ValueError:
        await update.effective_message.reply_text("Số vốn không hợp lệ. Ví dụ: <code>/paperreset 1000</code>", parse_mode=ParseMode.HTML)
        return
    book.reset(max(10.0, bal))
    await update.effective_message.reply_text(
        f"<blockquote>♻️ Đã đặt lại sổ Paper Trading: <b>{max(10.0, bal):,.2f} USDT</b></blockquote>",
        parse_mode=ParseMode.HTML,
    )


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        f"Chat ID: <code>{update.effective_chat.id}</code>\nDán vào <code>TELEGRAM_ALLOWED_CHAT_ID</code> trong .env rồi khởi động lại.",
        parse_mode=ParseMode.HTML,
    )


async def subscribe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    book.add_subscriber(update.effective_chat.id)
    await update.effective_message.reply_text("✅ Đã đăng ký nhận cảnh báo tín hiệu (lưu qua restart).")


# ============ INLINE CALLBACK HANDLER ============

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data or not query.message:
        return
    chat_id = query.message.chat_id
    if SETTINGS.allowed_chat_id and str(chat_id) != SETTINGS.allowed_chat_id:
        await query.answer("Bot đã được khóa.", show_alert=True)
        return
    await query.answer()
    parts = query.data.split("|")
    action = parts[0]

    try:
        if action == "ex" and len(parts) == 2:
            prev = active_exchange()
            mode = set_active_exchange(parts[1])
            if mode == prev:
                return
            try:
                await query.edit_message_text(
                    _build_home_text(),
                    parse_mode=ParseMode.HTML,
                    reply_markup=_home_keyboard(),
                )
            except Exception:
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=f"🏦 Đã chuyển sàn mặc định sang: <b>{_ex_label(mode)}</b>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=_home_keyboard(),
                )

        elif action == "sc" and len(parts) in (2, 3):
            tf = parts[1] if parts[1] in TIMEFRAMES else SETTINGS.default_tf
            mode = _norm_ex_mode(parts[2]) if len(parts) == 3 else active_exchange()
            if len(parts) == 3:
                set_active_exchange(mode)
            wait_msg = await context.bot.send_message(
                chat_id=chat_id,
                text=f"🔎 Đang quét <b>{_ex_label(mode)}</b> khung <code>{tf}</code>...",
                parse_mode=ParseMode.HTML,
            )
            results, errors = await scan_market(tf, exchange_mode=mode)
            text, kb = _format_scan_output(tf, results, errors, exchange_mode=mode)
            await wait_msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

        elif action == "pos":
            text, kb = await _build_positions_view()
            await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, reply_markup=kb)

        elif action == "st":
            s = book.stats()
            if SETTINGS.enable_chart_attach:
                from .chart import render_equity_curve
                chart = render_equity_curve(s["equity_curve"], "Paper Trading Equity (USDT)", baseline=s["initial"], unit="USDT")
                try:
                    await context.bot.send_photo(
                        chat_id=chat_id,
                        photo=chart,
                        caption=_build_stats_card(s),
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    chart.close()
            else:
                await context.bot.send_message(chat_id=chat_id, text=_build_stats_card(s), parse_mode=ParseMode.HTML)

        elif action == "hi":
            await context.bot.send_message(chat_id=chat_id, text=_build_history_card(12), parse_mode=ParseMode.HTML)

        elif action == "cl" and len(parts) == 2 and parts[1].isdigit():
            pid = int(parts[1])
            pos = next((p for p in book.open_positions() if p["id"] == pid), None)
            if not pos:
                await context.bot.send_message(chat_id=chat_id, text=f"⚠️ Vị thế #{pid} đã đóng hoặc không tồn tại.")
                return
            await hub.ensure_ready(pos["exchange"])
            price = await hub.fetch_ticker_price(pos["exchange"], pos["symbol"]) or pos["entry"]
            ok, note = book.close_position_by_id(pid, price, reason="ĐÓNG TAY")
            await context.bot.send_message(chat_id=chat_id, text=("🏁 " if ok else "⚠️ ") + note)

        elif action == "ch" and len(parts) == 4:
            ex, raw_id, tf = parts[1], parts[2], parts[3]
            await hub.ensure_ready(ex)
            sym = hub.resolve_symbol(ex, raw_id)
            sig, bars = await run_single_analysis(ex, sym, tf, allow_wait=True)
            from .chart import render_candles
            chart = render_candles(bars, ex, sym, tf, signal=sig)
            cap = (
                f"{_side_badge(sig.side)[0]} <b>{_short_sym(sym)}</b> · {ex} · <code>{tf}</code>\n"
                f"Hạng <b>{sig.quality}/100</b> · Score <code>{sig.score:+.2f}/6</code>"
                if sig
                else f"📊 <b>{_short_sym(sym)}</b> · {ex} · <code>{tf}</code>"
            )
            try:
                await context.bot.send_photo(chat_id=chat_id, photo=chart, caption=cap, parse_mode=ParseMode.HTML)
            finally:
                chart.close()

        elif action == "fl" and len(parts) == 3:
            ex, raw_id = parts[1], parts[2]
            await hub.ensure_ready(ex)
            sym = hub.resolve_symbol(ex, raw_id)
            bars = await hub.candles(ex, sym, "1h", 30, use_cache=True)
            pct = ((bars[-1]["close"] - bars[0]["close"]) / bars[0]["close"] * 100) if len(bars) >= 2 and bars[0]["close"] > 0 else 0.0
            flow = await hub.fetch_futures_flow(ex, sym, pct, include_orderbook=True)
            await context.bot.send_message(chat_id=chat_id, text=flow_text(ex, sym, flow), parse_mode=ParseMode.HTML)

        elif action == "dt" and len(parts) == 4:
            ex, raw_id, tf = parts[1], parts[2], parts[3]
            await hub.ensure_ready(ex)
            sym = hub.resolve_symbol(ex, raw_id)
            sig, bars = await run_single_analysis(ex, sym, tf, allow_wait=True)
            if sig:
                await send_signal_with_optional_chart(context.bot, chat_id, sig, bars=bars)

        elif action == "op" and len(parts) == 4:
            ex, raw_id, tf = parts[1], parts[2], parts[3]
            await hub.ensure_ready(ex)
            sym = hub.resolve_symbol(ex, raw_id)
            sig, _ = await run_single_analysis(ex, sym, tf, allow_wait=True)
            if sig and sig.side in ("LONG", "SHORT"):
                ok, note = book.manual_open(ex, sym, sig.side, tf, sig.entry, sig.sl, sig.tp1, sig.tp2, lev=SETTINGS.leverage)
                await context.bot.send_message(chat_id=chat_id, text=("🧪 " if ok else "⚠️ ") + note)
    except Exception as e:
        log.exception("callback error")
        await context.bot.send_message(chat_id=chat_id, text=f"⚠️ Lỗi thao tác: {str(e)[:200]}")


# ============ BACKGROUND JOBS ============

async def background_scan(context: ContextTypes.DEFAULT_TYPE):
    if not is_watching():
        return
    try:
        results, _ = await scan_market(SETTINGS.default_tf)
        today = datetime.now(ZoneInfo(SETTINGS.timezone)).strftime("%Y-%m-%d")
        subs = book.get_subscribers()
        if not subs:
            return
        for s in [x for x in results if x.ready]:
            key = f"{today}:{s.exchange}:{s.symbol}:{s.side}"
            if book.has_alert(key):
                continue
            if book.count_alerts_for_day(today) >= SETTINGS.max_daily_alerts:
                break
            book.record_alert(key, today)
            bars = None
            if SETTINGS.enable_chart_attach:
                try:
                    bars = await hub.candles(s.exchange, s.symbol, s.timeframe, 140, use_cache=True)
                except Exception:
                    bars = None
            for chat in tuple(subs):
                try:
                    await send_signal_with_optional_chart(context.bot, chat, s, bars=bars)
                except Exception:
                    log.exception("Cannot send alert to %s", chat)
            if is_paper_on():
                ok, note = book.open(s)
                if ok:
                    for chat in tuple(subs):
                        try:
                            await context.bot.send_message(chat_id=chat, text="🧪 " + note)
                        except Exception:
                            pass
    except Exception:
        log.exception("background scan error")


async def paper_monitor(context: ContextTypes.DEFAULT_TYPE):
    positions = book.open_positions()
    if not positions:
        return
    subs = book.get_subscribers()
    for p in positions:
        try:
            await hub.ensure_ready(p["exchange"])
            price = await hub.fetch_ticker_price(p["exchange"], p["symbol"])
            if price is not None:
                notes = book.update_price(p["exchange"], p["symbol"], price)
                for note in notes:
                    for chat in tuple(subs):
                        try:
                            await context.bot.send_message(chat_id=chat, text="🧪 " + note)
                        except Exception:
                            pass
        except Exception:
            log.exception("paper monitor error")


async def post_init(app: Application):
    # Initialize only the selected exchange(s) at startup to save RAM on free hosts
    targets = _ex_tuple()
    await hub.initialize(only=targets)
    # Auto-subscribe owner chat ID on fresh startup when AUTO_WATCH is enabled
    if SETTINGS.auto_watch and SETTINGS.allowed_chat_id.lstrip("-").isdigit():
        book.add_subscriber(int(SETTINGS.allowed_chat_id))
        log.info("AUTO_WATCH enabled: subscribed %s (db=%s, ex=%s)", SETTINGS.allowed_chat_id, SETTINGS.db_path, active_exchange())
    try:
        await app.bot.set_my_commands(
            [
                BotCommand("start", "Menu chính & chọn sàn"),
                BotCommand("exchange", "Chọn sàn (Binance / OKX / Cả hai)"),
                BotCommand("scan", "Quét kèo thị trường (vd: /scan 15m)"),
                BotCommand("detail", "Phân tích chi tiết + chart"),
                BotCommand("chart", "Vẽ biểu đồ nến tối"),
                BotCommand("flow", "Dòng tiền OI, Funding, L/S, OB"),
                BotCommand("backtest", "Kiểm thử chiến lược"),
                BotCommand("risk", "Tính khối lượng & thanh lý"),
                BotCommand("positions", "Vị thế Paper đang mở"),
                BotCommand("stats", "Thống kê Paper & đường cong vốn"),
                BotCommand("history", "Lịch sử giao dịch"),
                BotCommand("watch", f"Bật tự canh ({max(1, SETTINGS.scan_interval // 60)} phút)"),
                BotCommand("stopwatch", "Tắt tự canh"),
            ]
        )
    except Exception:
        log.warning("Could not set bot command menu")
    app.job_queue.run_repeating(background_scan, interval=SETTINGS.scan_interval, first=15, name="market_scan")
    app.job_queue.run_repeating(paper_monitor, interval=60, first=25, name="paper_monitor")


async def post_shutdown(app: Application):
    await hub.close()


def main():
    if not SETTINGS.token or "PASTE_" in SETTINGS.token:
        raise SystemExit("Thiếu TELEGRAM_BOT_TOKEN. Hãy tạo bot qua @BotFather và điền token trong .env")
    app = Application.builder().token(SETTINGS.token).post_init(post_init).post_shutdown(post_shutdown).build()
    handlers = [
        ("start", start_cmd),
        ("help", help_cmd),
        ("exchange", exchange_cmd),
        ("scan", scan_cmd),
        ("detail", detail_cmd),
        ("chart", chart_cmd),
        ("flow", flow_cmd),
        ("backtest", backtest_cmd),
        ("risk", risk_cmd),
        ("watch", watch_cmd),
        ("stopwatch", stopwatch_cmd),
        ("paper", paper_cmd),
        ("open", open_cmd),
        ("close", close_cmd),
        ("positions", positions_cmd),
        ("stats", stats_cmd),
        ("history", history_cmd),
        ("paperreset", paperreset_cmd),
        ("id", id_cmd),
        ("subscribe", subscribe_cmd),
    ]
    for cmd, fn in handlers:
        app.add_handler(CommandHandler(cmd, fn))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
