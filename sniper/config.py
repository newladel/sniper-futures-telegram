import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    allowed_chat_id: str = os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "").strip()
    db_path: str = os.getenv("DB_PATH", "data/sniper.db").strip() or "data/sniper.db"
    auto_watch: bool = _bool("AUTO_WATCH", False)
    default_exchange: str = os.getenv("DEFAULT_EXCHANGE", "BINANCE").strip().upper()
    scan_interval: int = _int("SCAN_INTERVAL_SECONDS", 300)
    default_tf: str = os.getenv("DEFAULT_TIMEFRAME", "15m").strip().lower()
    max_symbols: int = _int("MAX_SYMBOLS_PER_EXCHANGE", 35)
    min_quote_volume: float = _float("MIN_QUOTE_VOLUME_USDT", 5_000_000)
    concurrency: int = _int("SCAN_CONCURRENCY", 5)
    max_daily_alerts: int = _int("MAX_DAILY_ALERTS", 3)
    timezone: str = os.getenv("TIMEZONE", "Asia/Ho_Chi_Minh")

    enable_chart_attach: bool = _bool("ENABLE_CHART_ATTACH", True)
    enable_fng: bool = _bool("ENABLE_FNG", True)
    enable_btc_corr: bool = _bool("ENABLE_BTC_CORR", True)
    enable_orderbook: bool = _bool("ENABLE_ORDERBOOK", True)

    paper_enabled: bool = _bool("PAPER_ENABLED", True)
    paper_balance: float = _float("PAPER_BALANCE_USDT", 1000)
    risk_percent: float = _float("PAPER_RISK_PERCENT", 1)
    leverage: int = max(1, min(125, _int("PAPER_LEVERAGE", 3)))
    max_open_positions: int = _int("PAPER_MAX_OPEN_POSITIONS", 5)
    fee_rate: float = _float("PAPER_FEE_RATE", 0.0005)
    slippage_rate: float = _float("PAPER_SLIPPAGE_RATE", 0.0002)
    funding_rate_8h: float = _float("PAPER_FUNDING_RATE_8H", 0.0001)


SETTINGS = Settings()
