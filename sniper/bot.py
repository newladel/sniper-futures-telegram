import asyncio
import html
import logging
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from .analysis import Signal, analyze_full, calculate_risk, fmt_price
from .backtest import run_backtest
from .chart import render_candles, render_equity_curve
from .config import SETTINGS
from .market import MTF_MAP, TIMEFRAMES, MarketHub
from .paper import PaperBook

log = logging.getLogger(__name__)

hub = MarketHub(SETTINGS.concurrency)
book = PaperBook(
    balance=SETTINGS.paper_balance,
    risk_percent=SETTINGS.risk_percent,
    leverage=SETTINGS.leverage,
    max_positions=SETTINGS.max_open_positions,
    fee_rate=SETTINGS.fee_rate,
    slippage_rate=SETTINGS.slippage_rate,
    funding_rate_8h=SETTINGS.funding_rate_8h,
)

# Persistent flags stored in SQLite meta table so VPS restarts keep state
def is_watching() -> bool:
    return book.get_bool("watching", False)


def set_watching(val: bool):
    book.set_bool("watching", val)


def is_paper_on() -> bool:
    return book.get_bool("paper_on", SETTINGS.paper_enabled)


def set_paper_on(val: bool):
    book.set_bool("paper_on", val)


def allowed(update: Update) -> bool:
    if not SETTINGS.allowed_chat_id:
        return True
    return str(update.effective_chat.id) == SETTINGS.allowed_chat_id


async def guard(update: Update) -> bool:
    if not allowed(update):
        if update.effective_message:
            await update.effective_message.reply_text("Bot này đã được khóa cho chủ sở hữu.")
        return False
    return True


def _esc(s: str) -> str:
    return html.escape(str(s or ""))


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


def _parse_ex_sym(raw_ex: str, raw_sym: str) -> Tuple[Optional[str], str]:
    ex = raw_ex.upper()
    if ex not in ("BINANCE", "OKX"):
        return None, ""
    return ex, hub.resolve_symbol(ex, raw_sym)


def _make_signal_keyboard(s: Signal) -> InlineKeyboardMarkup:
    raw_id = hub.raw_exchange_id(s.exchange, s.symbol)
    row1 = [
        InlineKeyboardButton("📊 Biểu đồ", callback_data=f"ch|{s.exchange}|{raw_id}|{s.timeframe}"),
        InlineKeyboardButton("🌊 Dòng tiền", callback_data=f"fl|{s.exchange}|{raw_id}"),
    ]
    row2 = [
        InlineKeyboardButton("🔄 Phân tích lại", callback_data=f"dt|{s.exchange}|{raw_id}|{s.timeframe}"),
    ]
    if s.side in ("LONG", "SHORT"):
        row2.append(InlineKeyboardButton(f"🧪 Mở Paper {s.side}", callback_data=f"op|{s.exchange}|{raw_id}|{s.timeframe}"))
    return InlineKeyboardMarkup([row1, row2])


def signal_text(s: Signal) -> str:
    icon = "🟢 LONG" if s.side == "LONG" else ("🔴 SHORT" if s.side == "SHORT" else "🟡 CHỜ / ĐỨNG NGOÀI")
    status_lbl = "ĐỦ ĐIỀU KIỆN SNIPER" if s.ready else ("THEO DÕI / CHƯA ĐỦ CHUẨN" if s.side != "WAIT" else "ĐỨNG NGOÀI")

    lines = [
        f"🎯 <b>SNIPER DESK — {icon}</b>",
        f"<b>{s.exchange} | {_esc(s.symbol)} | {s.timeframe}</b>",
        f"Điểm xếp hạng: <b>{s.quality}/100</b> · Score: <b>{s.score:+.2f}/6</b> (ngưỡng ±{s.min_thresh:.1f})",
        f"Trạng thái: <b>{status_lbl}</b>",
        "",
    ]
    if s.side != "WAIT":
        lines.extend(
            [
                f"• Entry tham chiếu: <code>{fmt_price(s.entry)}</code>",
                f"• Stop Loss ({s.sl_pct:.2f}%): <code>{fmt_price(s.sl)}</code> ({_esc(s.sl_basis)})",
                f"• TP1 ({s.rr1:.2f}R): <code>{fmt_price(s.tp1)}</code> ({_esc(s.tp1_source)})",
                f"• TP2 ({s.rr2:.2f}R): <code>{fmt_price(s.tp2)}</code> ({_esc(s.tp2_source)})",
                f"• Thanh lý ước tính ({SETTINGS.leverage}x Isolated): <code>{fmt_price(s.liq_3x)}</code>",
                "",
            ]
        )
    if s.zones:
        b_lo, b_hi = s.zones["buy"]
        s_lo, s_hi = s.zones["sell"]
        lines.append(f"• Vùng BUY: <code>{fmt_price(b_lo)} – {fmt_price(b_hi)}</code>")
        lines.append(f"• Vùng SELL: <code>{fmt_price(s_lo)} – {fmt_price(s_hi)}</code>")
    if s.vp:
        lines.append(f"• VP: POC <code>{fmt_price(s.vp['poc'])}</code> | VAH <code>{fmt_price(s.vp['vah'])}</code> | VAL <code>{fmt_price(s.vp['val'])}</code>")
    if s.fib:
        nr = s.fib["nearest"]
        lines.append(f"• Fib ({'tăng' if s.fib['dir']=='up' else 'giảm'}): gần <code>{nr['level']:.3f}</code> ({fmt_price(nr['price'])}, cách {s.fib['distance_pct']:.2f}%)")

    lines.extend(
        [
            "",
            f"<b>Đa khung (MTF {s.aligned}/{s.frames})</b>:",
        ]
    )
    for m in s.mtf_details:
        lines.append(f"  - {m['tf']} ({m['regime']}): <b>{m['score']:+.1f}</b> — {_esc(m['detail'][:70])}")

    lines.append(f"\n• Xác nhận 5M: <b>{_esc(s.confirm_5m_label)}</b> ({_esc(s.confirm_5m_reason)})")
    lines.append(f"• Mẫu nến: {_esc(s.candle)}")
    lines.append(f"• ATR: <b>{s.atr_pct:.2f}%</b> · Efficiency: <b>{s.efficiency * 100:.0f}%</b>")

    if s.vd and s.vd.get("available"):
        lines.append(f"• Volume Delta: {_esc(s.vd['detail'])}")
    if s.flow:
        f = s.flow
        fr_str = f"{f['funding']*100:.4f}%" if f.get("funding") is not None else "N/A"
        oi24 = f"{f['oi_change_24h']:+.2f}%" if f.get("oi_change_24h") is not None else "N/A"
        tk = f"{f['taker_ratio_5m']:.2f}" if f.get("taker_ratio_5m") is not None else "N/A"
        ob = f"{f['ob_imbalance']*100:+.1f}%" if f.get("ob_imbalance") is not None else "N/A"
        lines.append(f"• Flow: Funding <b>{fr_str}</b> | OI 24h <b>{oi24}</b> | Taker 5m <b>{tk}</b> | OB <b>{ob}</b>")
        if f.get("long_ratio") is not None:
            lines.append(f"• Tài khoản L/S: <b>{f['long_ratio']*100:.1f}% / {f['short_ratio']*100:.1f}%</b>")
    if s.btc_corr:
        lines.append(f"• Tương quan BTC: <b>{s.btc_corr['corr']:.2f}</b> (BTC {s.btc_corr['btc_score']:+.1f})")
    if s.fng and s.fng.get("value") is not None:
        lines.append(f"• Fear &amp; Greed (1D): <b>{s.fng['value']}</b> ({_esc(s.fng['classification'])})")

    lines.append(f"\n<i>Lý do: {_esc(s.reason)}</i>")
    lines.append("\n⚠️ <i>Phân tích nến đã đóng, không gửi lệnh thật. Tự kiểm tra giá/phí trước khi quyết định.</i>")
    return "\n".join(lines)


def flow_text(exchange: str, symbol: str, flow: Dict) -> str:
    fr = f"{flow['funding']*100:.4f}% ({flow.get('funding_trend','N/A')})" if flow.get("funding") is not None else "N/A"
    oi_c = _compact_num(flow.get("oi_contracts"))
    oi24 = f"{flow['oi_change_24h']:+.2f}%" if flow.get("oi_change_24h") is not None else "N/A"
    oi5 = f"{flow['oi_change_5m']:+.2f}%" if flow.get("oi_change_5m") is not None else "N/A"
    ls = (
        f"Long {flow['long_ratio']*100:.1f}% / Short {flow['short_ratio']*100:.1f}%"
        if flow.get("long_ratio") is not None
        else "N/A"
    )
    tk12 = f"{flow['taker_ratio_12h']:.3f}" if flow.get("taker_ratio_12h") is not None else "N/A"
    tk5 = f"{flow['taker_ratio_5m']:.3f}" if flow.get("taker_ratio_5m") is not None else "N/A"
    ob = (
        f"{flow['ob_imbalance']*100:+.1f}% (Bid {flow['ob_bid_pct']:.1f}% · Spread {flow['ob_spread_pct']:.4f}%)"
        if flow.get("ob_imbalance") is not None
        else "N/A"
    )
    notes = "\n".join(f"• {_esc(n)}" for n in (flow.get("notes") or [])) or "• Chưa có tín hiệu dòng tiền bất thường."
    return (
        f"🌊 <b>DÒNG TIỀN &amp; PHÁI SINH</b>\n"
        f"<b>{exchange} | {_esc(symbol)}</b>\n\n"
        f"• Open Interest: <code>{oi_c}</code> hợp đồng\n"
        f"• OI Δ 24h / 5m: <b>{oi24}</b> / <b>{oi5}</b>\n"
        f"• Funding Rate: <b>{fr}</b>\n"
        f"• Tỷ lệ L/S tài khoản: <b>{ls}</b>\n"
        f"• Taker B/S (12h / 5m): <b>{tk12}</b> / <b>{tk5}</b>\n"
        f"• Order Book (20 mức): <b>{ob}</b>\n"
        + (f"• Mark / Index: <code>{fmt_price(flow['mark_price'])}</code> / <code>{fmt_price(flow['index_price'])}</code>\n" if flow.get("mark_price") else "")
        + f"\n<b>Nhận định:</b>\n{notes}"
    )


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


async def scan_market(tf: Optional[str] = None) -> Tuple[List[Signal], List[str]]:
    use_tf = tf if (tf in TIMEFRAMES) else SETTINGS.default_tf
    await hub.ensure_ready()
    results: List[Signal] = []
    errors: List[str] = []

    for name in ("BINANCE", "OKX"):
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
                    # First pass without 5m/full flow to keep scanning fast
                    s_pre = analyze_full(
                        name, sym, use_tf, b_main, b_m2, b_m3,
                        bars_5m=None, tf2_name=tf2, tf3_name=tf3,
                        flow=basic_flow, btc_bars=btc_bars, fng=fng,
                        quote_volume=vol, leverage=SETTINGS.leverage, allow_wait=False,
                    )
                    if not s_pre:
                        return
                    # Second pass: enrich promising directional setups with full 5M + Flow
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
    text = signal_text(sig)
    if SETTINGS.enable_chart_attach and bars and len(bars) >= 20:
        chart = render_candles(bars, sig.exchange, sig.symbol, sig.timeframe, signal=sig)
        try:
            await bot.send_photo(chat_id=chat_id, photo=chart, reply_to_message_id=reply_to)
        except Exception:
            log.exception("Failed to send chart photo")
        finally:
            chart.close()
    await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, reply_markup=kb, reply_to_message_id=reply_to)


# ============ COMMAND HANDLERS ============

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    await update.effective_message.reply_text(
        "🤖 <b>SNIPER DESK TELEGRAM BOT v2.0</b>\n"
        "Pure Price Action · Volume Profile · Sweep · Derivatives · MTF\n"
        "Sàn: Binance USDⓈ-M &amp; OKX USDT Swap (Chỉ mô phỏng, không đặt lệnh thật)\n\n"
        "<b>Phân tích &amp; Quét kèo:</b>\n"
        "/scan [tf] — Quét thị trường (vd: <code>/scan 15m</code>)\n"
        "/detail SÀN COIN [tf] — Phân tích chi tiết + chart (vd: <code>/detail BINANCE BTC 15m</code>)\n"
        "/chart SÀN COIN [tf] — Vẽ chart nến tối + VP/Fib/Cung-Cầu\n"
        "/flow SÀN COIN — Dòng tiền OI, Funding, L/S, Taker, Order Book\n"
        "/backtest SÀN COIN [tf] [số_nến] — Kiểm thử + đường cong lợi nhuận\n"
        "/watch · /stopwatch — Bật/tắt canh tự động 5 phút (lưu qua restart)\n\n"
        "<b>Quản lý vốn &amp; Paper Trade:</b>\n"
        "/risk vốn rủi_ro% đòn_bẩy entry sl long|short\n"
        "/paper on|off — Bật/tắt bot tự vào lệnh giả lập\n"
        "/open SÀN COIN long|short entry sl tp1 tp2 [lev] — Mở lệnh tay\n"
        "/close ID — Đóng vị thế Paper theo giá thị trường\n"
        "/positions — Vị thế đang mở (+ PnL tạm tính)\n"
        "/stats — Thống kê + biểu đồ đường cong vốn\n"
        "/history [số] — Lịch sử giao dịch\n"
        "/paperreset [vốn] — Đặt lại sổ Paper\n"
        "/id — Lấy Chat ID khóa bot",
        parse_mode=ParseMode.HTML,
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start_cmd(update, context)


async def scan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    tf = context.args[0].lower() if (context.args and context.args[0].lower() in TIMEFRAMES) else SETTINGS.default_tf
    msg = await update.effective_message.reply_text(f"🔎 Đang quét Binance + OKX khung <b>{tf}</b> (MTF + Flow + 5M)...", parse_mode=ParseMode.HTML)
    try:
        results, errors = await scan_market(tf)
        ready = [x for x in results if x.ready][:10]
        watch = [x for x in results if not x.ready][:8]
        lines = [f"📡 <b>KẾT QUẢ QUÉT ({tf})</b> · {len(results)} kèo có hướng"]
        if ready:
            lines.append("\n<b>🎯 ĐỦ ĐIỀU KIỆN SNIPER</b>")
            for s in ready:
                lines.append(
                    f"• <b>{s.exchange} {_esc(s.symbol)}</b> — {s.side} — {s.quality}/100 ({s.score:+.2f}) | Entry <code>{fmt_price(s.entry)}</code>"
                )
        else:
            lines.append("\nChưa có kèo vượt đủ bộ lọc SNIPER. Đứng ngoài là lựa chọn hợp lệ.")
        if watch:
            lines.append("\n<b>👀 ĐANG CANH (CHƯA XÁC NHẬN ĐỦ)</b>")
            for s in watch:
                lines.append(f"• {s.exchange} {_esc(s.symbol)} — {s.side} — {s.quality}/100 — {_esc(s.reason[:80])}")
        if errors:
            lines.append("\n⚠️ " + _esc(" | ".join(errors)))
        lines.append(f"\nVí dụ xem chi tiết: <code>/detail BINANCE BTC {tf}</code>")
        await msg.edit_text("\n".join(lines), parse_mode=ParseMode.HTML)
    except Exception as e:
        log.exception("scan failed")
        await msg.edit_text(f"Quét lỗi: {str(e)[:300]}")


async def detail_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("Cú pháp: <code>/detail BINANCE BTC 15m</code>", parse_mode=ParseMode.HTML)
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
    status = await update.effective_message.reply_text(f"⏳ Đang phân tích {ex} {sym} ({tf})...")
    try:
        sig, bars = await run_single_analysis(ex, sym, tf, allow_wait=True)
        await status.delete()
        if not sig:
            await update.effective_message.reply_text("Chưa đủ 130 nến đã đóng để phân tích.")
            return
        await send_signal_with_optional_chart(context.bot, update.effective_chat.id, sig, bars=bars)
    except Exception as e:
        await status.edit_text(f"Lỗi phân tích: {str(e)[:280]}")


async def chart_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("Cú pháp: <code>/chart OKX ETH 15m</code>", parse_mode=ParseMode.HTML)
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
    status = await update.effective_message.reply_text("📊 Đang vẽ biểu đồ nâng cao...")
    try:
        sig, bars = await run_single_analysis(ex, sym, tf, allow_wait=True)
        chart = render_candles(bars, ex, sym, tf, signal=sig)
        try:
            await update.effective_message.reply_photo(
                photo=chart,
                caption=f"📊 {ex} | {sym} | {tf} · {sig.side if sig else 'N/A'} · Hạng {sig.quality if sig else 0}/100",
                reply_markup=_make_signal_keyboard(sig) if sig else None,
            )
        finally:
            chart.close()
        await status.delete()
    except Exception as e:
        await status.edit_text(f"Lỗi vẽ biểu đồ: {str(e)[:250]}")


async def flow_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("Cú pháp: <code>/flow BINANCE BTC</code>", parse_mode=ParseMode.HTML)
        return
    await hub.ensure_ready()
    ex, sym = _parse_ex_sym(context.args[0], context.args[1])
    if not ex:
        await update.effective_message.reply_text("Sàn phải là BINANCE hoặc OKX.")
        return
    status = await update.effective_message.reply_text(f"🌊 Đang lấy dữ liệu phái sinh {ex} {sym}...")
    try:
        bars = await hub.candles(ex, sym, "1h", 30, use_cache=True)
        pct = ((bars[-1]["close"] - bars[0]["close"]) / bars[0]["close"] * 100) if len(bars) >= 2 and bars[0]["close"] > 0 else 0.0
        flow = await hub.fetch_futures_flow(ex, sym, pct, include_orderbook=True)
        await status.edit_text(flow_text(ex, sym, flow), parse_mode=ParseMode.HTML)
    except Exception as e:
        await status.edit_text(f"Lỗi tải Flow: {str(e)[:250]}")


async def backtest_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text("Cú pháp: <code>/backtest BINANCE BTC 15m 1200</code>", parse_mode=ParseMode.HTML)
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
    status = await update.effective_message.reply_text(f"🧪 Đang chạy backtest {ex} {sym} ({tf}, {count} nến)...")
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
        caption = (
            f"📊 <b>BACKTEST {ex} | {_esc(sym)} | {tf}</b>\n"
            f"Tổng: <b>{rep['total_r']:+.2f}R</b> ({rep['trades_count']} lệnh / {rep['bars_count']} nến)\n"
            f"Win rate: <b>{rep['win_rate']:.1f}%</b> ({rep['wins']}W/{rep['losses']}L/{rep['evens']}E)\n"
            f"Profit Factor: <b>{pf_s}</b> · Expectancy: <b>{rep['expectancy']:+.2f}R</b>\n"
            f"Avg Win/Loss: +{rep['avg_win']:.2f}R / -{rep['avg_loss']:.2f}R\n"
            f"MFE / MAE TB: +{rep['avg_mfe']:.2f}R / {rep['avg_mae']:.2f}R\n"
            f"Max DD: <b>{rep['max_drawdown']:.2f}R</b> · Chuỗi thua tối đa: {rep['max_loss_streak']}\n"
            f"LONG ({rep['long_n']}): {rep['long_r']:+.2f}R | SHORT ({rep['short_n']}): {rep['short_r']:+.2f}R\n"
            f"Chi phí mô phỏng: {rep['total_costs']:.2f}R"
        )
        chart = render_equity_curve(rep["equity_curve"], f"Backtest Equity: {ex} {sym} ({tf})", baseline=0.0, unit="R")
        try:
            await update.effective_message.reply_photo(photo=chart, caption=caption, parse_mode=ParseMode.HTML)
        finally:
            chart.close()
        await status.delete()
    except Exception as e:
        log.exception("backtest failed")
        await status.edit_text(f"Backtest lỗi: {str(e)[:280]}")


async def risk_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if len(context.args) < 6:
        await update.effective_message.reply_text(
            "Cú pháp: <code>/risk vốn rủi_ro% đòn_bẩy entry sl long|short</code>\n"
            "Ví dụ: <code>/risk 1000 1 5 95000 93500 long</code>",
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
        await update.effective_message.reply_text("Các thông số số học không hợp lệ.")
        return
    r = calculate_risk(cap, rpct, lev, entry, sl, side, SETTINGS.fee_rate, SETTINGS.slippage_rate)
    if r["error"]:
        await update.effective_message.reply_text(r["error"])
        return
    warn = "\n🚨 <b>CẢNH BÁO: Giá thanh lý nằm TRƯỚC Stop Loss! Hãy giảm đòn bẩy ngay.</b>" if r["liq_before_sl"] else ""
    targets_txt = "\n".join(f"• {rr:.1f}R: <code>{fmt_price(px)}</code> (lãi ≈ +${pf:.2f})" for rr, px, pf in r["targets"])
    await update.effective_message.reply_text(
        f"🛡️ <b>RISK ENGINE — {r['side']}</b>\n"
        f"• Khối lượng: <code>{r['qty']:.5f}</code>\n"
        f"• Giá trị danh nghĩa: <b>${r['notional']:.2f}</b>\n"
        f"• Ký quỹ ({lev:.0f}x): <b>${r['margin']:.2f}</b> ({r['margin_pct']:.1f}% vốn)\n"
        f"• Rủi ro: ${r['risk_budget']:.2f} (SL {r['sl_pct']:.2f}% · phí ước tính ${r['fee_usd']:.2f})\n"
        f"• Thanh lý ước tính (Isolated): <code>{fmt_price(r['liq_price'])}</code>{warn}\n\n"
        f"<b>Mục tiêu R-Multiple:</b>\n{targets_txt}",
        parse_mode=ParseMode.HTML,
    )


async def watch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    set_watching(True)
    book.add_subscriber(update.effective_chat.id)
    await update.effective_message.reply_text(
        f"👁️ Đã bật canh cơ hội tự động (đã lưu qua restart).\n"
        f"Quét mỗi <b>{SETTINGS.scan_interval // 60} phút</b> khung <b>{SETTINGS.default_tf}</b>, tối đa <b>{SETTINGS.max_daily_alerts} kèo/ngày</b>.\n"
        "Dùng /stopwatch để dừng.",
        parse_mode=ParseMode.HTML,
    )


async def stopwatch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    set_watching(False)
    await update.effective_message.reply_text("Đã tắt canh tự động. Các vị thế Paper đang mở vẫn được giám sát.")


async def paper_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if context.args:
        arg = context.args[0].lower()
        if arg in ("on", "bat", "bật"):
            set_paper_on(True)
        elif arg in ("off", "tat", "tắt"):
            set_paper_on(False)
    await update.effective_message.reply_text(
        f"🧪 Paper Trading: <b>{'ĐANG BẬT' if is_paper_on() else 'ĐANG TẮT'}</b> (lưu bền vững qua restart).\n"
        "Dùng <code>/paper on</code> hoặc <code>/paper off</code>.",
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
        await update.effective_message.reply_text("Giá trị số không hợp lệ.")
        return
    ok, note = book.manual_open(ex, sym, side, SETTINGS.default_tf, entry, sl, tp1, tp2, lev=lev)
    await update.effective_message.reply_text(("🧪 " if ok else "⚠️ ") + note)


async def close_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("Cú pháp: <code>/close ID_VỊ_THẾ</code> (xem ID trong /positions)", parse_mode=ParseMode.HTML)
        return
    pid = int(context.args[0])
    pos = next((p for p in book.open_positions() if p["id"] == pid), None)
    if not pos:
        await update.effective_message.reply_text(f"Không tìm thấy vị thế mở #{pid}.")
        return
    await hub.ensure_ready(pos["exchange"])
    price = await hub.fetch_ticker_price(pos["exchange"], pos["symbol"]) or pos["entry"]
    ok, note = book.close_position_by_id(pid, price, reason="ĐÓNG TAY")
    await update.effective_message.reply_text(("🏁 " if ok else "⚠️ ") + note)


async def positions_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    rows = book.open_positions()
    if not rows:
        await update.effective_message.reply_text("Không có vị thế Paper đang mở.")
        return
    await hub.ensure_ready()
    out = ["🧪 <b>VỊ THẾ PAPER ĐANG MỞ</b>"]
    for p in rows:
        mark = await hub.fetch_ticker_price(p["exchange"], p["symbol"])
        unr_txt = "—"
        if mark is not None:
            direction = 1 if p["side"] == "LONG" else -1
            unr = (mark - p["entry"]) * direction * p["remaining"]
            unr_txt = f"{unr:+.2f} USDT (giá {fmt_price(mark)})"
        liq_txt = fmt_price(p["liq_price"]) if p["liq_price"] else "N/A"
        out.append(
            f"\n<b>#{p['id']} · {p['exchange']} {_esc(p['symbol'])} · {p['side']} ({p['lev']}x)</b>\n"
            f"Entry <code>{fmt_price(p['entry'])}</code> | SL <code>{fmt_price(p['sl'])}</code> | Liq <code>{liq_txt}</code>\n"
            f"TP1 <code>{fmt_price(p['tp1'])}</code>{' (xong)' if p['tp1_done'] else ''} | TP2 <code>{fmt_price(p['tp2'])}</code>\n"
            f"Còn: <code>{p['remaining']:.5f}</code> | PnL tạm: <b>{unr_txt}</b>"
        )
    out.append("\nDùng <code>/close ID</code> để đóng vị thế.")
    await update.effective_message.reply_text("\n".join(out), parse_mode=ParseMode.HTML)


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    s = book.stats()
    pf_s = "∞" if s["profit_factor"] == float("inf") else f"{s['profit_factor']:.2f}"
    caption = (
        f"📊 <b>PAPER TRADING STATISTICS</b>\n"
        f"Số dư: <b>{s['balance']:.2f} USDT</b> (gốc {s['initial']:.2f})\n"
        f"PnL đã chốt: <b>{s['pnl']:+.2f} USDT</b>\n"
        f"Giao dịch đóng: <b>{s['trades']}</b> ({s['wins']}W / {s['losses']}L) · Đang mở: {s['open']}\n"
        f"Win rate: <b>{s['win_rate']:.1f}%</b> · Profit Factor: <b>{pf_s}</b>\n"
        f"Expectancy/lệnh: <b>{s['expectancy']:+.2f} USDT</b>\n"
        f"Max Drawdown: <b>-{s['max_dd_pct']:.2f}%</b>"
    )
    chart = render_equity_curve(s["equity_curve"], "Paper Trading Equity Curve (USDT)", baseline=s["initial"], unit="USDT")
    try:
        await update.effective_message.reply_photo(photo=chart, caption=caption, parse_mode=ParseMode.HTML)
    finally:
        chart.close()


async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    lim = int(context.args[0]) if (context.args and context.args[0].isdigit()) else 12
    rows = book.history(min(30, max(1, lim)))
    if not rows:
        await update.effective_message.reply_text("Chưa có giao dịch Paper đã đóng.")
        return
    out = [f"📜 <b>{len(rows)} PAPER TRADES GẦN NHẤT</b>"]
    for r in rows:
        out.append(f"• {r['exchange']} {_esc(r['symbol'])} {r['side']} | {_esc(r['reason'])} | <b>{r['pnl']:+.2f} USDT</b>")
    await update.effective_message.reply_text("\n".join(out), parse_mode=ParseMode.HTML)


async def paperreset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    try:
        bal = float(context.args[0]) if context.args else SETTINGS.paper_balance
    except ValueError:
        await update.effective_message.reply_text("Số vốn không hợp lệ. Ví dụ: <code>/paperreset 1000</code>", parse_mode=ParseMode.HTML)
        return
    book.reset(max(10.0, bal))
    await update.effective_message.reply_text(f"Đã đặt lại sổ Paper Trading với vốn {max(10.0, bal):.2f} USDT.")


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        f"Chat ID của bạn: <code>{update.effective_chat.id}</code>\nDán số này vào TELEGRAM_ALLOWED_CHAT_ID trong .env rồi khởi động lại bot.",
        parse_mode=ParseMode.HTML,
    )


async def subscribe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    book.add_subscriber(update.effective_chat.id)
    await update.effective_message.reply_text("Đã đăng ký chat này nhận cảnh báo tín hiệu (lưu qua restart).")


# ============ INLINE CALLBACK HANDLER ============

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return
    if SETTINGS.allowed_chat_id and str(query.message.chat_id) != SETTINGS.allowed_chat_id:
        await query.answer("Bot đã được khóa.", show_alert=True)
        return
    await query.answer()
    parts = query.data.split("|")
    action = parts[0]
    try:
        if action == "ch" and len(parts) == 4:
            ex, raw_id, tf = parts[1], parts[2], parts[3]
            await hub.ensure_ready(ex)
            sym = hub.resolve_symbol(ex, raw_id)
            sig, bars = await run_single_analysis(ex, sym, tf, allow_wait=True)
            chart = render_candles(bars, ex, sym, tf, signal=sig)
            try:
                await context.bot.send_photo(chat_id=query.message.chat_id, photo=chart, caption=f"📊 {ex} | {sym} | {tf}")
            finally:
                chart.close()
        elif action == "fl" and len(parts) == 3:
            ex, raw_id = parts[1], parts[2]
            await hub.ensure_ready(ex)
            sym = hub.resolve_symbol(ex, raw_id)
            bars = await hub.candles(ex, sym, "1h", 30, use_cache=True)
            pct = ((bars[-1]["close"] - bars[0]["close"]) / bars[0]["close"] * 100) if len(bars) >= 2 and bars[0]["close"] > 0 else 0.0
            flow = await hub.fetch_futures_flow(ex, sym, pct, include_orderbook=True)
            await context.bot.send_message(chat_id=query.message.chat_id, text=flow_text(ex, sym, flow), parse_mode=ParseMode.HTML)
        elif action == "dt" and len(parts) == 4:
            ex, raw_id, tf = parts[1], parts[2], parts[3]
            await hub.ensure_ready(ex)
            sym = hub.resolve_symbol(ex, raw_id)
            sig, bars = await run_single_analysis(ex, sym, tf, allow_wait=True)
            if sig:
                await send_signal_with_optional_chart(context.bot, query.message.chat_id, sig, bars=bars)
        elif action == "op" and len(parts) == 4:
            ex, raw_id, tf = parts[1], parts[2], parts[3]
            await hub.ensure_ready(ex)
            sym = hub.resolve_symbol(ex, raw_id)
            sig, _ = await run_single_analysis(ex, sym, tf, allow_wait=True)
            if sig and sig.side in ("LONG", "SHORT"):
                ok, note = book.manual_open(ex, sym, sig.side, tf, sig.entry, sig.sl, sig.tp1, sig.tp2, lev=SETTINGS.leverage)
                await context.bot.send_message(chat_id=query.message.chat_id, text=("🧪 " if ok else "⚠️ ") + note)
    except Exception as e:
        log.exception("callback error")
        await context.bot.send_message(chat_id=query.message.chat_id, text=f"Lỗi thao tác: {str(e)[:200]}")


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
    await hub.initialize()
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
