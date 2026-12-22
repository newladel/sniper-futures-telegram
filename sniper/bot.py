import asyncio
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes
from .config import SETTINGS
from .market import MarketHub
from .analysis import analyze
from .paper import PaperBook
from .chart import render_candles

log = logging.getLogger(__name__)
hub = MarketHub(SETTINGS.concurrency)
book = PaperBook(balance=SETTINGS.paper_balance, risk_percent=SETTINGS.risk_percent,
                 max_positions=SETTINGS.max_open_positions, fee_rate=SETTINGS.fee_rate,
                 slippage_rate=SETTINGS.slippage_rate)
watching = False
paper_on = SETTINGS.paper_enabled
last_scan = 0
last_alerted = set()
daily_slots = {}

def allowed(update):
    if not SETTINGS.allowed_chat_id: return True
    return str(update.effective_chat.id) == SETTINGS.allowed_chat_id

async def guard(update):
    if not allowed(update):
        await update.effective_message.reply_text("Bot này đã được khóa cho chủ sở hữu.")
        return False
    return True

def fmt_price(x):
    if x >= 1000: return f"{x:,.2f}"
    if x >= 1: return f"{x:.5f}"
    return f"{x:.8f}".rstrip("0").rstrip(".")

def signal_text(s):
    side = "🟢 LONG" if s.side=="LONG" else "🔴 SHORT"
    funding_text = f"{s.funding*100:.4f}% (8h, nếu sàn cung cấp)" if s.funding is not None else "không có dữ liệu"
    return (
        f"🎯 <b>SNIPER FUTURES — {side}</b>\n"
        f"<b>{s.exchange} | {s.symbol}</b>\n"
        f"Điểm xếp hạng: <b>{s.quality}/100</b> (không phải xác suất thắng)\n"
        f"Giá tham chiếu: <code>{fmt_price(s.entry)}</code>\n"
        f"Vùng theo dõi: <code>{fmt_price(s.entry-s.risk*.15)} – {fmt_price(s.entry+s.risk*.15)}</code>\n"
        f"Stop Loss: <code>{fmt_price(s.sl)}</code>\n"
        f"TP1: <code>{fmt_price(s.tp1)}</code> | TP2: <code>{fmt_price(s.tp2)}</code>\n"
        f"ATR: {s.atr_pct:.2f}% | MTF: {s.aligned}/{s.frames}\n"
        f"Cấu trúc: {s.structure}\nSweep: {s.sweep}\nNến: {s.candle}\n"
        f"Funding: {funding_text}\n"
        f"Trạng thái: <b>{'ĐỦ ĐIỀU KIỆN SNIPER' if s.ready else 'CHỈ THEO DÕI'}</b>\n"
        f"<i>{s.reason}</i>\n\n"
        f"⚠️ Paper Trading / tín hiệu tham khảo. Giá có thể trượt; tự xác nhận trên sàn. Bot không đặt lệnh thật."
    )

async def scan_market():
    global last_scan
    if not hub.ready: await hub.initialize()
    results, errors = [], []
    for name in ("BINANCE","OKX"):
        if name not in hub.ready: continue
        try:
            liquid = await hub.liquid_symbols(name, SETTINGS.max_symbols, SETTINGS.min_quote_volume)
        except Exception as e:
            errors.append(f"{name}: {str(e)[:120]}")
            continue
        sem = asyncio.Semaphore(SETTINGS.concurrency)
        async def one(sym, vol, last):
            async with sem:
                try:
                    tasks = [hub.candles(name,sym,tf,220) for tf in ("5m","15m","1h","4h")]
                    bars_list = await asyncio.gather(*tasks)
                    data = dict(zip(("5m","15m","1h","4h"),bars_list))
                    funding = await hub.funding(name,sym)
                    s = analyze(name,sym,data,funding)
                    if s:
                        # Quality liquidity component is supplied from real 24h quote volume.
                        import math
                        liq = min(15,max(0,math.log10(max(1,vol/1_000_000))*5))
                        s.quality = min(100, round(s.quality - 15 + liq))
                        s.ready = s.ready and s.quality >= 70
                        if s.quality < 70 and s.reason == "Đủ điều kiện SNIPER":
                            s.reason = "Điểm xếp hạng sau điều chỉnh thanh khoản dưới 70"
                        results.append(s)
                except Exception as e:
                    log.debug("%s %s scan failed: %s",name,sym,e)
        await asyncio.gather(*(one(*row) for row in liquid))
    results.sort(key=lambda x:(x.ready,x.quality),reverse=True)
    last_scan = int(time.time())
    return results, errors

async def scan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update): return
    msg = await update.effective_message.reply_text("🔎 Đang quét Binance + OKX. Vui lòng chờ…")
    try:
        results, errors = await scan_market()
        ready = [x for x in results if x.ready][:10]
        watch = [x for x in results if not x.ready][:8]
        lines = [f"📡 <b>KẾT QUẢ QUÉT</b> | {len(results)} setup được phân tích"]
        if ready:
            lines.append("\n<b>🎯 ĐỦ ĐIỀU KIỆN SNIPER</b>")
            for s in ready: lines.append(f"• {s.exchange} {s.symbol} — {s.side} — {s.quality}/100")
        else: lines.append("\nChưa có setup nào vượt toàn bộ bộ lọc. Không ép lệnh.")
        if watch:
            lines.append("\n<b>👀 WATCHLIST</b>")
            for s in watch: lines.append(f"• {s.exchange} {s.symbol} — {s.side} — {s.quality}/100 — {s.reason[:90]}")
        if errors: lines.append("\n⚠️ " + " | ".join(errors))
        lines.append("\nDùng /detail BINANCE BTC/USDT:USDT để xem phân tích chi tiết.")
        await msg.edit_text("\n".join(lines),parse_mode=ParseMode.HTML)
    except Exception as e:
        log.exception("scan failed")
        await msg.edit_text(f"Quét lỗi: {str(e)[:300]}")

async def detail_cmd(update, context):
    if not await guard(update): return
    if len(context.args)<2:
        await update.effective_message.reply_text("Cú pháp: /detail BINANCE BTC/USDT:USDT")
        return
    name=context.args[0].upper()
    if name not in hub.ready:
        await update.effective_message.reply_text("Sàn phải là BINANCE hoặc OKX. Hãy chạy /scan trước.")
        return
    symbol=" ".join(context.args[1:])
    try:
        data=dict(zip(("5m","15m","1h","4h"),await asyncio.gather(*(hub.candles(name,symbol,t,220) for t in ("5m","15m","1h","4h")))))
        s=analyze(name,symbol,data,await hub.funding(name,symbol))
        if not s: await update.effective_message.reply_text("Chưa đủ dữ liệu hoặc chưa có hướng tín hiệu.")
        else: await update.effective_message.reply_text(signal_text(s),parse_mode=ParseMode.HTML)
    except Exception as e: await update.effective_message.reply_text(f"Lỗi cặp/sàn: {str(e)[:250]}")

async def chart_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return

    if len(context.args) < 2:
        await update.effective_message.reply_text(
            "Cú pháp: /chart OKX ETH/USDT:USDT 15m\n"
            "Khung hỗ trợ: 5m, 15m, 1h, 4h.\n"
            "Mặc định: 15m."
        )
        return

    name = context.args[0].upper()
    symbol = context.args[1]
    timeframe = context.args[2].lower() if len(context.args) >= 3 else "15m"

    if name not in ("BINANCE", "OKX") or name not in hub.ready:
        await update.effective_message.reply_text(
            "Sàn không hợp lệ hoặc chưa kết nối được. "
            "Chọn BINANCE hoặc OKX."
        )
        return

    if timeframe not in ("5m", "15m", "1h", "4h"):
        await update.effective_message.reply_text(
            "Khung thời gian hợp lệ: 5m, 15m, 1h, 4h."
        )
        return

    status = await update.effective_message.reply_text(
        "📊 Đang lấy OHLCV thật từ sàn và vẽ biểu đồ..."
    )

    try:
        candles = await hub.candles(name, symbol, timeframe, 120)

        if len(candles) < 10:
            await status.edit_text(
                f"Không đủ nến đã đóng từ {name} cho {symbol} "
                f"({timeframe}). Đã nhận {len(candles)} nến. "
                "Không tạo biểu đồ thay thế."
            )
            return

        chart = render_candles(candles, name, symbol, timeframe)

        try:
            await update.effective_message.reply_photo(
                photo=chart,
                caption=(
                    f"📊 {name} | {symbol}\n"
                    f"Khung: {timeframe} | "
                    f"{len(candles)} nến OHLCV đã đóng\n"
                    "Nguồn: dữ liệu thị trường trực tiếp qua CCXT.\n"
                    "Biểu đồ tham khảo, không phải lệnh giao dịch."
                ),
            )
        finally:
            chart.close()

        await status.delete()

    except Exception as e:
        await status.edit_text(
            "Không thể tạo biểu đồ từ dữ liệu sàn.\n"
            f"Lỗi: {str(e)[:250]}\n"
            "Vui lòng kiểm tra tên sàn, symbol và kết nối."
        )

async def watch_cmd(update, context):
    global watching
    if not await guard(update): return
    watching=True
    context.application.bot_data.setdefault("subscribers", set()).add(update.effective_chat.id)
    await update.effective_message.reply_text(
        f"👁️ Đã bật canh cơ hội tự động. Quét mỗi {SETTINGS.scan_interval//60} phút; "
        "chỉ báo setup mới đủ điều kiện. Chat này đã được đăng ký nhận tín hiệu. "
        "Dùng /stopwatch để dừng."
    )

async def stopwatch_cmd(update, context):
    global watching
    if not await guard(update): return
    watching=False
    await update.effective_message.reply_text("Đã dừng quét tự động. Paper position vẫn được theo dõi khi bot còn chạy.")

async def paper_cmd(update, context):
    global paper_on
    if not await guard(update): return
    if context.args and context.args[0].lower() in ("on","bat","bật"): paper_on=True
    elif context.args and context.args[0].lower() in ("off","tat","tắt"): paper_on=False
    await update.effective_message.reply_text("🧪 Paper Trading: " + ("ĐANG BẬT" if paper_on else "ĐANG TẮT") +
        "\nBot chỉ mô phỏng, không gửi lệnh đến sàn.\nDùng /paper on hoặc /paper off.")

async def positions_cmd(update, context):
    if not await guard(update): return
    rows=book.open_positions()
    if not rows:
        await update.effective_message.reply_text("Không có vị thế Paper đang mở.")
        return
    out=["🧪 <b>PAPER POSITIONS</b>"]
    for p in rows:
        out.append(f"• {p['exchange']} {p['symbol']} {p['side']} | Entry {fmt_price(p['entry'])} | SL {fmt_price(p['sl'])} | TP1 {fmt_price(p['tp1'])} | TP2 {fmt_price(p['tp2'])} | Còn {p['remaining']:.5f}")
    await update.effective_message.reply_text("\n".join(out),parse_mode=ParseMode.HTML)

async def stats_cmd(update, context):
    if not await guard(update): return
    s=book.stats()
    await update.effective_message.reply_text(
        f"📊 <b>PAPER STATISTICS</b>\nSố dư: {s['balance']:.2f} USDT\nPnL đã đóng: {s['pnl']:+.3f} USDT\nGiao dịch đóng: {s['trades']}\nThắng/Thua: {s['wins']}/{s['losses']}\nĐang mở: {s['open']}\nTỷ lệ thắng: {(s['wins']/s['trades']*100 if s['trades'] else 0):.1f}%\n\nChỉ số mô phỏng; chưa tính funding và có thể lệch do polling.",
        parse_mode=ParseMode.HTML)

async def history_cmd(update, context):
    if not await guard(update): return
    rows=book.history(10)
    if not rows:
        await update.effective_message.reply_text("Chưa có giao dịch Paper đã đóng.")
        return
    out=["📜 <b>10 PAPER TRADES GẦN NHẤT</b>"]
    for r in rows: out.append(f"• {r['exchange']} {r['symbol']} {r['side']} | {r['reason']} | {r['pnl']:+.3f} USDT")
    await update.effective_message.reply_text("\n".join(out),parse_mode=ParseMode.HTML)

async def id_cmd(update, context):
    await update.effective_message.reply_text(f"Chat ID của bạn: <code>{update.effective_chat.id}</code>\nDán số này vào TELEGRAM_ALLOWED_CHAT_ID trong file .env rồi khởi động lại bot.",parse_mode=ParseMode.HTML)

async def start_cmd(update, context):
    if not await guard(update): return
    await update.effective_message.reply_text(
        "🤖 <b>SNIPER FUTURES TELEGRAM BOT</b>\n"
        "Sàn: Binance USDⓈ-M + OKX USDT Swap\n"
        "Chế độ: Paper Trading, không đặt lệnh thật.\n\n"
        "/scan — quét thị trường ngay\n/watch — bật canh tự động\n/stopwatch — dừng quét tự động\n/detail BINANCE BTC/USDT:USDT — chi tiết cặp\n/chart OKX ETH/USDT:USDT 15m — biểu đồ nến thật\n/paper on|off — bật/tắt mô phỏng\n/positions — vị thế Paper\n/stats — thống kê\n/history — lịch sử\n/id — xem Chat ID\n/help — hướng dẫn",
        parse_mode=ParseMode.HTML)

async def help_cmd(update, context): await start_cmd(update,context)

async def background_scan(context: ContextTypes.DEFAULT_TYPE):
    if not watching: return
    try:
        results, errors = await scan_market()
        today=datetime.now(ZoneInfo(SETTINGS.timezone)).strftime("%Y-%m-%d")
        for s in [x for x in results if x.ready]:
            key=f"{today}:{s.exchange}:{s.symbol}:{s.side}"
            if key in last_alerted: continue
            # Limit to the first three qualifying opportunities per local day.
            count=sum(1 for k in last_alerted if k.startswith(today+":"))
            if count>=3: break
            last_alerted.add(key)
            subscribers = context.application.bot_data.setdefault("subscribers", set())
            for chat in tuple(subscribers):
                try:
                    await context.bot.send_message(
                        chat_id=chat, text=signal_text(s), parse_mode=ParseMode.HTML
                    )
                except Exception:
                    log.exception("Cannot send signal to chat %s", chat)
            if paper_on:
                ok, note=book.open(s)
                if ok:
                    for chat in tuple(subscribers):
                        try:
                            await context.bot.send_message(chat_id=chat, text="🧪 "+note)
                        except Exception:
                            log.exception("Cannot send paper update to chat %s", chat)
    except Exception:
        log.exception("background scan error")

async def paper_monitor(context: ContextTypes.DEFAULT_TYPE):
    if not paper_on or not book.open_positions(): return
    for p in book.open_positions():
        try:
            ex=hub.exchanges[p["exchange"]]
            async with hub.sem:
                ticker=await ex.fetch_ticker(p["symbol"])
            price=ticker.get("last")
            if price:
                notes=book.update_price(p["exchange"],p["symbol"],float(price))
                for note in notes:
                    subscribers = context.application.bot_data.setdefault("subscribers", set())
                    for chat in tuple(subscribers):
                        try:
                            await context.bot.send_message(chat_id=chat, text="🧪 "+note)
                        except Exception:
                            log.exception("Cannot send paper monitor update to chat %s", chat)
        except Exception: log.exception("paper monitor failed")

async def post_init(app: Application):
    await hub.initialize()
    app.job_queue.run_repeating(background_scan,interval=SETTINGS.scan_interval,first=10,name="market_scan")
    app.job_queue.run_repeating(paper_monitor,interval=60,first=20,name="paper_monitor")

async def post_shutdown(app: Application):
    await hub.close()

async def subscribe(update, context):
    if not await guard(update): return
    context.application.bot_data.setdefault("subscribers",set()).add(update.effective_chat.id)
    await update.effective_message.reply_text("Đã đăng ký nhận cảnh báo trong chat này.")

def main():
    if not SETTINGS.token or "PASTE_" in SETTINGS.token:
        raise SystemExit("Thiếu TELEGRAM_BOT_TOKEN. Hãy tạo bot qua @BotFather và điền token trong .env")
    app=(Application.builder().token(SETTINGS.token).post_init(post_init).post_shutdown(post_shutdown).build())
    handlers=[("start",start_cmd),("help",help_cmd),("scan",scan_cmd),("detail",detail_cmd),("chart",chart_cmd),
              ("watch",watch_cmd),("stopwatch",stopwatch_cmd),("paper",paper_cmd),
              ("positions",positions_cmd),("stats",stats_cmd),("history",history_cmd),
              ("id",id_cmd),("subscribe",subscribe)]
    for cmd,fn in handlers: app.add_handler(CommandHandler(cmd,fn))
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__=="__main__": main()
