# SNIPER Futures Telegram Bot — bản Paper Trading

## Bot làm gì?
- Quét hợp đồng Binance USDⓈ-M và OKX USDT Swap.
- Lọc thanh khoản, đọc nến đã đóng, cấu trúc swing HH/HL và LH/LL, BOS/CHoCH, liquidity sweep, mẫu nến và ATR.
- Đối chiếu 15m + 1h + 4h; dùng nến 5m để xác nhận trigger.
- Gửi tín hiệu LONG/SHORT chỉ khi vượt bộ lọc SNIPER; nếu chưa đủ điều kiện thì không ép lệnh.
- Paper Trading lưu SQLite, mô phỏng Entry/SL/TP1/TP2; TP1 chốt 50% và dời SL về Entry.
- Không có hàm tạo/gửi lệnh thật. Không cần API key sàn.

## Cấu trúc
- `run.py`: khởi chạy bot.
- `sniper/market.py`: dữ liệu công khai Binance/OKX qua CCXT.
- `sniper/analysis.py`: bộ phân tích SNIPER Python.
- `sniper/paper.py`: sổ Paper Trading SQLite.
- `sniper/bot.py`: Telegram commands + lịch quét.
- `.env.example`: cấu hình mẫu.

## Cài đặt trên Ubuntu VPS
```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip unzip
mkdir -p ~/sniper-bot
cd ~/sniper-bot
# Upload và giải nén file ZIP vào thư mục này
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
nano .env
```
Tạo bot Telegram:
1. Trong Telegram tìm `@BotFather`.
2. Gửi `/newbot`, đặt tên và username.
3. Copy token BotFather trả về vào `TELEGRAM_BOT_TOKEN` trong `.env`.
4. Chưa điền `TELEGRAM_ALLOWED_CHAT_ID` ở lần đầu. Chạy bot, mở bot của bạn, nhấn Start và gửi `/id`.
5. Dừng bot, dán ID vào `TELEGRAM_ALLOWED_CHAT_ID`, lưu `.env`, chạy lại. Đây là bước khóa bot riêng tư.

Chạy thử:
```bash
source .venv/bin/activate
python run.py
```
Mở Telegram gửi `/start`, sau đó `/scan`.

## Chạy 24/7 bằng systemd
Đổi `YOUR_LINUX_USER` và đường dẫn cho đúng:
```bash
sudo nano /etc/systemd/system/sniper-telegram.service
```
Dán:
```ini
[Unit]
Description=SNIPER Futures Telegram Paper Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=YOUR_LINUX_USER
WorkingDirectory=/home/YOUR_LINUX_USER/sniper-bot
ExecStart=/home/YOUR_LINUX_USER/sniper-bot/.venv/bin/python /home/YOUR_LINUX_USER/sniper-bot/run.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```
Sau đó:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now sniper-telegram
sudo systemctl status sniper-telegram
journalctl -u sniper-telegram -f
```

## Lệnh Telegram
- `/start` — menu.
- `/scan` — quét ngay.
- `/watch` — bật canh cơ hội mới và tự đăng ký chat nhận tín hiệu; lịch quét mỗi 5 phút.
- `/stopwatch` — dừng quét tự động.
- `/detail BINANCE BTC/USDT:USDT` — phân tích một hợp đồng.
- `/paper on` hoặc `/paper off` — bật/tắt mô phỏng.
- `/positions` — vị thế Paper đang mở.
- `/stats` — thống kê PnL, win/loss.
- `/history` — 10 giao dịch gần nhất.
- `/id` — lấy Chat ID để khóa bot.

## Thiết lập mặc định
- Top 35 hợp đồng mỗi sàn, volume 24h tối thiểu 5 triệu USDT.
- Quét mỗi 300 giây.
- Mỗi ngày tối đa 3 cảnh báo mới.
- Paper balance 1,000 USDT, rủi ro mô phỏng 1% số dư/vị thế.
- Tối đa 5 vị thế Paper.
- Nến đang chạy bị loại; chỉ dùng nến đã đóng.

## Lưu ý quan trọng
1. `quality >= 70` là điểm xếp hạng theo công thức, KHÔNG phải xác suất thắng 70%.
2. Đây là bản Python port theo nguyên tắc và các ngưỡng SNIPER trong HTML, không phải bản sao byte-for-byte của toàn bộ JavaScript. Các phần phức tạp như volume profile, order-book microstructure, BTC correlation và taker-flow/OI chưa được chuyển hết; funding được đọc nếu sàn hỗ trợ.
3. Paper Trading dùng polling giá khoảng 60 giây nên không mô phỏng chính xác thứ tự chạm SL/TP trong cùng một nến; hệ thống ưu tiên SL trước để thận trọng. Chưa tính funding thực tế.
4. Chạy paper tối thiểu vài tuần, đối chiếu lịch sử, phí, trượt giá và drawdown trước khi cân nhắc bất cứ quyết định nào khác. Không có chiến lược “ăn chắc”.
5. Token Telegram là bí mật. Không gửi token cho người khác, không commit `.env` lên GitHub.
