# SNIPER Futures Telegram Bot v2.1

Phiên bản nâng cấp đồng bộ hoàn toàn với **Sniper Desk (`tranding_web`)**, thiết kế lại giao diện di động trên Telegram, tách riêng sàn **Binance / OKX** có nút bấm chọn sàn, và tối ưu chạy **24/7 trên FadeHost Free (256 MB RAM · 1 GB traffic/ngày)**.

## Điểm mới ở bản v2.1
- **Giao diện Telegram tối ưu điện thoại (`sniper/bot.py`)**:
  - Thẻ tín hiệu gộp ảnh + bảng giá `ENTRY / SL / TP1 / TP2 / LIQ` căn cột thẳng hàng, thanh điểm `▰▰▰▰▰▰▱▱`.
  - Phần phân tích sâu (vùng Cung/Cầu, POC/VAH/VAL, Fib, MTF, Flow, Lý do) thu gọn trong mục chạm để mở (`blockquote expandable`).
  - Menu lệnh `/` gốc của Telegram, nút xem nhanh từng kèo ngay dưới `/scan`, nút đóng trực tiếp từng lệnh ở `/positions`.
- **Biểu đồ tối tối ưu mobile (`sniper/chart.py`)**:
  - 82 nến to rõ, thanh tiêu đề riêng trên cùng, hộp vùng Lãi/Lỗ xanh/đỏ, chỉ giữ 3 mốc Fib chính và tự giãn nhãn giá không đè nhau.
- **Tách riêng sàn Binance / OKX**:
  - Nút bấm `Binance` / `OKX` / `Cả hai` ngay trên `/start`, `/exchange`, và `/scan` (lưu bền vững trong SQLite).
  - Hỗ trợ `/scan binance 15m`, `/scan okx 1h`, `/scan all 15m`.
  - Chỉ nạp dữ liệu thị trường của sàn đang chọn để tiết kiệm 50% RAM & traffic.
- **Tối ưu chạy 24/7 trên FadeHost Free**:
  - Thêm `DB_PATH=/data/sniper.db` (không mất dữ liệu khi redeploy).
  - Thêm `AUTO_WATCH=true` (tự bật quét 24/7 & tự đăng ký `TELEGRAM_ALLOWED_CHAT_ID` khi khởi động).
  - Chỉ nạp `matplotlib` khi thực sự vẽ ảnh (`ENABLE_CHART_ATTACH=false` giúp giảm mạnh RAM).

## Cấu hình gợi ý cho FadeHost Free
```env
TELEGRAM_BOT_TOKEN=YOUR_TOKEN
TELEGRAM_ALLOWED_CHAT_ID=YOUR_CHAT_ID
DB_PATH=/data/sniper.db
AUTO_WATCH=true
DEFAULT_EXCHANGE=BINANCE
SCAN_INTERVAL_SECONDS=900
DEFAULT_TIMEFRAME=15m
MAX_SYMBOLS_PER_EXCHANGE=15
MIN_QUOTE_VOLUME_USDT=15000000
SCAN_CONCURRENCY=2
MAX_DAILY_ALERTS=5
ENABLE_CHART_ATTACH=true
ENABLE_FNG=true
ENABLE_BTC_CORR=true
ENABLE_ORDERBOOK=true
```

## Cập nhật lên VPS / FadeHost
1. **Xóa hoặc ghi đè hoàn toàn** thư mục `sniper/` cũ bằng thư mục `sniper/` mới trong file `sniper-futures-telegram-v2.1.zip` (giữ nguyên file `.env` và database `sniper.db`).
2. Cài lại gói nếu thiếu: `pip install -r requirements.txt`
3. **Restart** bot/server → gửi `/start` trên Telegram, nếu thấy tiêu đề **`SNIPER DESK v2.1`** và 3 nút **`Binance | OKX | Cả hai`** là đã chạy đúng bản mới.

## Danh sách lệnh Telegram
- `/start` — Menu chính + nút chọn sàn + thao tác nhanh
- `/exchange [binance|okx|all]` — Chọn sàn quét mặc định
- `/scan [binance|okx|all] [tf]` — Quét kèo thị trường
- `/detail BINANCE BTC 15m` — Phân tích chi tiết + chart
- `/chart OKX ETH 15m` — Vẽ biểu đồ nến tối
- `/flow BINANCE BTC` — OI, Funding, L/S, Taker, Order Book
- `/backtest BINANCE BTC 15m 1200` — Kiểm thử không look-ahead
- `/risk 1000 1 5 95000 93500 long` — Tính khối lượng & thanh lý
- `/watch` / `/stopwatch` — Bật/tắt tự canh 24/7
- `/paper on` / `/paper off` — Bật/tắt tự vào lệnh mô phỏng
- `/open BINANCE BTC long e sl tp1 tp2 [lev]` — Mở lệnh tay
- `/positions` / `/close ID` / `/stats` / `/history [n]` / `/paperreset [vốn]`
- `/id` — Lấy Chat ID khóa bot
