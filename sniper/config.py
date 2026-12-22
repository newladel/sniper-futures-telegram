import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()

def _int(name, default):
    try: return int(os.getenv(name, default))
    except (TypeError, ValueError): return default

def _float(name, default):
    try: return float(os.getenv(name, default))
    except (TypeError, ValueError): return default

@dataclass(frozen=True)
class Settings:
    token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    allowed_chat_id: str = os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "").strip()
    scan_interval: int = _int("SCAN_INTERVAL_SECONDS", 300)
    max_symbols: int = _int("MAX_SYMBOLS_PER_EXCHANGE", 35)
    min_quote_volume: float = _float("MIN_QUOTE_VOLUME_USDT", 5_000_000)
    concurrency: int = _int("SCAN_CONCURRENCY", 5)
    paper_enabled: bool = os.getenv("PAPER_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    paper_balance: float = _float("PAPER_BALANCE_USDT", 1000)
    risk_percent: float = _float("PAPER_RISK_PERCENT", 1)
    max_open_positions: int = _int("PAPER_MAX_OPEN_POSITIONS", 5)
    fee_rate: float = _float("PAPER_FEE_RATE", 0.0005)
    slippage_rate: float = _float("PAPER_SLIPPAGE_RATE", 0.0002)
    timezone: str = os.getenv("TIMEZONE", "Asia/Ho_Chi_Minh")

SETTINGS = Settings()
