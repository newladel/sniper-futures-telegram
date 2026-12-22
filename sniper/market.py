import asyncio
import logging
import time
from typing import Dict, List, Tuple
import ccxt.async_support as ccxt

log = logging.getLogger(__name__)

TIMEFRAMES = ("5m", "15m", "1h", "4h")
TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}

class MarketHub:
    """Public market data only. No API keys and no order methods."""
    def __init__(self, concurrency=5):
        self.exchanges = {
            "BINANCE": ccxt.binanceusdm({"enableRateLimit": True, "options": {"defaultType": "future"}}),
            "OKX": ccxt.okx({"enableRateLimit": True, "options": {"defaultType": "swap"}}),
        }
        self.sem = asyncio.Semaphore(max(1, concurrency))
        self.ready = set()

    async def initialize(self):
        for name, ex in self.exchanges.items():
            try:
                await ex.load_markets()
                self.ready.add(name)
                log.info("%s markets loaded", name)
            except Exception:
                log.exception("Cannot initialize %s", name)

    def symbols(self, name):
        ex = self.exchanges[name]
        out = []
        for sym, m in ex.markets.items():
            if not m.get("active", True): continue
            if not m.get("swap") or not m.get("linear"): continue
            if m.get("quote") != "USDT": continue
            if m.get("settle") != "USDT": continue
            out.append(sym)
        return out

    async def liquid_symbols(self, name, limit, min_volume):
        ex = self.exchanges[name]
        symbols = self.symbols(name)
        async with self.sem:
            tickers = await ex.fetch_tickers(symbols)
        rows = []
        for sym, t in tickers.items():
            qv = t.get("quoteVolume")
            last = t.get("last")
            if qv is None and t.get("baseVolume") and last:
                qv = t["baseVolume"] * last
            if last and qv and qv >= min_volume:
                rows.append((sym, float(qv), float(last)))
        rows.sort(key=lambda x: x[1], reverse=True)
        return rows[:limit]

    async def candles(self, name, symbol, timeframe, limit=220):
        ex = self.exchanges[name]
        async with self.sem:
            rows = await ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
        # Exclude the still-forming candle. Only completed candles can trigger a signal.
        now_ms = int(time.time() * 1000)
        duration = TF_SECONDS[timeframe] * 1000
        return [
            {"time": int(r[0]), "open": float(r[1]), "high": float(r[2]),
             "low": float(r[3]), "close": float(r[4]), "volume": float(r[5])}
            for r in rows if len(r) >= 6 and r[0] + duration <= now_ms
        ]

    async def funding(self, name, symbol):
        ex = self.exchanges[name]
        try:
            async with self.sem:
                d = await ex.fetch_funding_rate(symbol)
            v = d.get("fundingRate")
            return float(v) if v is not None else None
        except Exception:
            return None

    async def close(self):
        await asyncio.gather(*(e.close() for e in self.exchanges.values()), return_exceptions=True)
