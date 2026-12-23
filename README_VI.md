# SNIPER Futures Telegram Bot v2.0

Phiên bản nâng cấp đồng bộ hoàn toàn với **Sniper Desk (`tranding_web`)**, bổ sung dữ liệu phái sinh, Volume Profile, biểu đồ tối có chú thích, Backtest và lưu trạng thái bền vững bằng SQLite.

## Những nâng cấp chính so với bản v1
- **Lõi phân tích nâng cao (`sniper/analysis.py`)**:
  - Cấu trúc HH/HL/LH/LL + BOS/CHoCH, Liquidity Sweep (SFP), Market Regime (ATR% + Donchian + Efficiency).
  - **Volume Delta** (Taker Buy vs Sell thật từ Binance klines).
  - **Volume Profile** (POC / VAH / VAL + histogram).
  - **Fibonacci hồi giá** (0.382 / 0.5 / 0.618 / 0.786) & **Vùng Cung/Cầu (BUY/SELL Zone)**.
  - **Đồng thuận đa khung (MTF)** linh hoạt (`5m`, `15m`, `1h`, `4h`, `1d`) + xác nhận điểm vào khung **5M** đầy đủ.
  - **Tương quan BTC (Log-returns)** & **Fear & Greed Index (1D)**.
  - **SL theo cấu trúc swing** & **TP1/TP2 theo cụm thanh khoản / VP** (kèm ước tính giá thanh lý Isolated MMR 0.5%).
- **Dòng tiền phái sinh (`sniper/market.py`)**: Open Interest (24h & 5m), Funding Rate & xu hướng, Long/Short Account Ratio, Taker Buy/Sell Ratio, Order Book 20 mức (Imbalance & Spread). Hỗ trợ gõ tắt mã coin (`/detail BINANCE BTC 15m`).
- **Biểu đồ nền tối (`sniper/chart.py`)**: Tự vẽ Volume, vùng Cung/Cầu, POC/VAH/VAL + histogram Volume Profile bên phải, Fibonacci và Entry/SL/TP1/TP2.
- **Backtest không look-ahead (`sniper/backtest.py`)**: Chạy `/backtest` xuất đầy đủ Winrate, Profit Factor, Expectancy, MFE/MAE, Max Drawdown và **ảnh đường cong lợi nhuận**.
- **Paper Trading & Lưu trạng thái bền vững (`sniper/paper.py`)**:
  - Lưu cả `watching`, `paper_on`, `subscribers`, và `daily_alerts` vào SQLite (VPS restart không mất trạng thái, không gửi trùng kèo).
  - Tính cả **phí taker, trượt giá, funding 8h và kiểm tra thanh lý (Liquidation)**.
- **Nút bấm tương tác ngay dưới tin nhắn**: `Biểu đồ`, `Dòng tiền`, `Phân tích lại`, `Mở Paper`.

## Cài đặt / Cập nhật trên Ubuntu VPS
```bash
cd ~/sniper-bot
# Giải nén file ZIP mới đè lên thư mục code (giữ nguyên file .env và data/sniper.db của bạn!)
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```
Nếu chạy bằng `systemd`:
```bash
sudo systemctl restart sniper-telegram
journalctl -u sniper-telegram -f
```

## Danh sách lệnh Telegram
- `/scan [tf]` — Quét Binance + OKX (vd: `/scan 15m`, `/scan 1h`)
- `/detail BINANCE BTC 15m` — Phân tích chi tiết + đính kèm chart tối
- `/chart OKX ETH 15m` — Vẽ chart nến thật + VP/Fib/Cung-Cầu/Entry-SL-TP
- `/flow BINANCE BTC` — Xem dòng tiền OI, Funding, L/S, Taker, Order Book
- `/backtest BINANCE BTC 15m 1200` — Chạy backtest + biểu đồ Equity Curve
- `/risk 1000 1 5 95000 93500 long` — Tính khối lượng, ký quỹ, thanh lý & thang R
- `/watch` / `/stopwatch` — Bật/tắt canh tự động 5 phút
- `/paper on` / `/paper off` — Bật/tắt Paper Trading tự động
- `/open BINANCE BTC long 95000 93500 97250 99000 5` — Mở lệnh Paper thủ công
- `/positions` — Xem vị thế mở kèm PnL tạm tính theo giá hiện tại
- `/close ID` — Đóng vị thế Paper theo giá thị trường
- `/stats` — Thống kê + biểu đồ đường cong vốn USDT
- `/history [số]` — Lịch sử giao dịch đóng
- `/paperreset [vốn]` — Đặt lại sổ Paper Trading
- `/id` — Lấy Chat ID khóa bot
