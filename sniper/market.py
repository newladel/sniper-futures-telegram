import asyncio
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import aiohttp
import ccxt.async_support as ccxt

log = logging.getLogger(__name__)

TIMEFRAMES = ("5m", "15m", "1h", "4h", "1d")
EXTENDED_TFS = ("1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w")
TF_SECONDS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
    "1w": 604800,
}

MTF_MAP: Dict[str, Tuple[Optional[str], Optional[str]]] = {
    "1m": ("15m", "1h"),
    "5m": ("30m", "4h"),
    "15m": ("1h", "4h"),
    "1h": ("4h", "1d"),
    "4h": ("1d", "1w"),
    "1d": ("1w", None),
}


def normalize_token(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", raw.upper())


class MarketHub:
    """Public market data only (Binance USD-M & OKX USDT Swap). No API keys, no order methods."""

    def __init__(self, concurrency: int = 5):
        self.exchanges = {
            "BINANCE": ccxt.binanceusdm({"enableRateLimit": True, "options": {"defaultType": "future"}}),
            "OKX": ccxt.okx({"enableRateLimit": True, "options": {"defaultType": "swap"}}),
        }
        self.sem = asyncio.Semaphore(max(1, concurrency))
        self.ready = set()
        self._http: Optional[aiohttp.ClientSession] = None
        self._candle_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._fng_cache: Tuple[float, Dict[str, Any]] = (0.0, {"value": None, "classification": "", "score": 0.0})

    async def _session(self) -> aiohttp.ClientSession:
        if self._http is None or self._http.closed:
            timeout = aiohttp.ClientTimeout(total=15)
            self._http = aiohttp.ClientSession(timeout=timeout)
        return self._http

    async def _json_get(self, url: str, params: Optional[Dict[str, Any]] = None) -> Any:
        session = await self._session()
        async with session.get(url, params=params) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status} for {url}")
            return await resp.json()

    async def initialize(self, only: Optional[Tuple[str, ...]] = None):
        targets = [n for n in (only or tuple(self.exchanges.keys())) if n in self.exchanges]
        for name in targets:
            if name in self.ready:
                continue
            ex = self.exchanges[name]
            try:
                await ex.load_markets()
                self.ready.add(name)
                log.info("%s markets loaded (%d markets)", name, len(ex.markets))
            except Exception:
                log.exception("Cannot initialize %s", name)

    async def ensure_ready(self, name: Optional[str] = None, only: Optional[Tuple[str, ...]] = None):
        if name:
            if name not in self.ready:
                await self.initialize((name,))
            return
        targets = tuple(only) if only else tuple(self.exchanges.keys())
        missing = tuple(n for n in targets if n in self.exchanges and n not in self.ready)
        if missing:
            await self.initialize(missing)

    def symbols(self, name: str) -> List[str]:
        ex = self.exchanges[name]
        out = []
        for sym, m in ex.markets.items():
            if not m.get("active", True):
                continue
            if not m.get("swap") or not m.get("linear"):
                continue
            if m.get("quote") != "USDT":
                continue
            if m.get("settle") != "USDT":
                continue
            out.append(sym)
        return sorted(out)

    def resolve_symbol(self, name: str, raw: str) -> str:
        """Accepts BTC, BTCUSDT, BTC-USDT-SWAP, or BTC/USDT:USDT and resolves to canonical CCXT symbol."""
        if name not in self.exchanges:
            return raw.upper()
        ex = self.exchanges[name]
        upper = raw.strip().upper()
        if upper in ex.markets:
            return upper

        target = normalize_token(upper)
        if target.endswith("USDTSWAP"):
            target_base = target[: -len("USDTSWAP")]
        elif target.endswith("USDT"):
            target_base = target[: -len("USDT")]
        else:
            target_base = target

        candidate = f"{target_base}/USDT:USDT"
        if candidate in ex.markets:
            return candidate

        for sym in self.symbols(name):
            base = sym.split("/")[0].upper()
            if base == target_base or normalize_token(sym) == target:
                return sym
        return candidate

    def raw_exchange_id(self, name: str, symbol: str) -> str:
        """Returns BTCUSDT (Binance) or BTC-USDT-SWAP (OKX)."""
        ex = self.exchanges[name]
        if symbol in ex.markets:
            return ex.markets[symbol]["id"]
        base = symbol.split("/")[0].replace("USDT", "")
        return f"{base}-USDT-SWAP" if name == "OKX" else f"{base}USDT"

    async def liquid_symbols(self, name: str, limit: int, min_volume: float) -> List[Tuple[str, float, float, float]]:
        """Returns list of (symbol, quote_volume_usdt, last_price, pct_change_24h)."""
        ex = self.exchanges[name]
        symbols = self.symbols(name)
        async with self.sem:
            tickers = await ex.fetch_tickers(symbols)
        rows = []
        for sym, t in tickers.items():
            qv = t.get("quoteVolume")
            last = t.get("last")
            pct = t.get("percentage") or 0.0
            if qv is None and t.get("baseVolume") and last:
                qv = t["baseVolume"] * last
            if last and qv and qv >= min_volume:
                rows.append((sym, float(qv), float(last), float(pct)))
        rows.sort(key=lambda x: x[1], reverse=True)
        return rows[:limit] if limit > 0 else rows

    async def candles(self, name: str, symbol: str, timeframe: str, limit: int = 220, use_cache: bool = True) -> List[Dict[str, Any]]:
        cache_key = f"{name}|{symbol}|{timeframe}|{limit}"
        if use_cache:
            hit = self._candle_cache.get(cache_key)
            if hit and time.time() - hit[0] < 35:
                return hit[1]

        now_ms = int(time.time() * 1000)
        duration = TF_SECONDS[timeframe] * 1000
        out: List[Dict[str, Any]] = []

        if name == "BINANCE":
            raw_id = self.raw_exchange_id("BINANCE", symbol)
            async with self.sem:
                raw = await self._json_get(
                    "https://fapi.binance.com/fapi/v1/klines",
                    params={"symbol": raw_id, "interval": timeframe, "limit": min(limit, 1000)},
                )
            for k in raw:
                t_ms = int(k[0])
                if t_ms + duration <= now_ms:
                    out.append(
                        {
                            "time": t_ms,
                            "open": float(k[1]),
                            "high": float(k[2]),
                            "low": float(k[3]),
                            "close": float(k[4]),
                            "volume": float(k[5]),
                            "buy_vol": float(k[9]),
                        }
                    )
        else:
            ex = self.exchanges[name]
            async with self.sem:
                rows = await ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=min(limit, 300))
            for r in rows:
                if len(r) >= 6 and int(r[0]) + duration <= now_ms:
                    out.append(
                        {
                            "time": int(r[0]),
                            "open": float(r[1]),
                            "high": float(r[2]),
                            "low": float(r[3]),
                            "close": float(r[4]),
                            "volume": float(r[5]),
                            "buy_vol": None,
                        }
                    )

        if use_cache and out:
            self._candle_cache[cache_key] = (time.time(), out)
        return out

    async def candles_paginated(self, name: str, symbol: str, timeframe: str, target: int = 1200) -> List[Dict[str, Any]]:
        """Fetches paginated closed historical candles for backtesting (no API key needed)."""
        target = max(200, min(3000, int(target)))
        now_ms = int(time.time() * 1000)
        duration = TF_SECONDS[timeframe] * 1000
        collected: List[Dict[str, Any]] = []

        if name == "BINANCE":
            raw_id = self.raw_exchange_id("BINANCE", symbol)
            end_time = now_ms
            for _ in range(5):
                if len(collected) >= target:
                    break
                async with self.sem:
                    raw = await self._json_get(
                        "https://fapi.binance.com/fapi/v1/klines",
                        params={"symbol": raw_id, "interval": timeframe, "limit": 1000, "endTime": end_time},
                    )
                if not raw:
                    break
                batch = [
                    {
                        "time": int(k[0]),
                        "open": float(k[1]),
                        "high": float(k[2]),
                        "low": float(k[3]),
                        "close": float(k[4]),
                        "volume": float(k[5]),
                        "buy_vol": float(k[9]),
                    }
                    for k in raw
                    if int(k[0]) + duration <= now_ms
                ]
                collected = batch + collected
                if len(raw) < 1000:
                    break
                end_time = int(raw[0][0]) - 1
        else:
            okx_tf_map = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H", "1d": "1D", "1w": "1W"}
            bar = okx_tf_map.get(timeframe, timeframe)
            raw_id = self.raw_exchange_id("OKX", symbol)
            after: Optional[str] = None
            for _ in range(10):
                if len(collected) >= target:
                    break
                params: Dict[str, Any] = {"instId": raw_id, "bar": bar, "limit": 300}
                url = "https://www.okx.com/api/v5/market/candles"
                if after:
                    url = "https://www.okx.com/api/v5/market/history-candles"
                    params["after"] = after
                async with self.sem:
                    j = await self._json_get(url, params=params)
                data = j.get("data") or []
                if not data:
                    break
                batch = [
                    {
                        "time": int(r[0]),
                        "open": float(r[1]),
                        "high": float(r[2]),
                        "low": float(r[3]),
                        "close": float(r[4]),
                        "volume": float(r[5]),
                        "buy_vol": None,
                    }
                    for r in reversed(data)
                    if int(r[0]) + duration <= now_ms
                ]
                collected = batch + collected
                if len(data) < 300:
                    break
                after = data[-1][0]

        seen = set()
        dedup = []
        for b in sorted(collected, key=lambda x: x["time"]):
            if b["time"] not in seen:
                seen.add(b["time"])
                dedup.append(b)
        return dedup[-target:]

    async def funding(self, name: str, symbol: str) -> Optional[float]:
        try:
            ex = self.exchanges[name]
            async with self.sem:
                d = await ex.fetch_funding_rate(symbol)
            v = d.get("fundingRate")
            return float(v) if v is not None else None
        except Exception:
            return None

    async def fetch_fng(self) -> Dict[str, Any]:
        ts, cached = self._fng_cache
        if time.time() - ts < 900 and cached.get("value") is not None:
            return cached
        try:
            j = await self._json_get("https://api.alternative.me/fng/?limit=1")
            item = (j.get("data") or [{}])[0]
            v = int(item.get("value"))
            cls = str(item.get("value_classification") or "")
            score = 0.5 if v <= 15 else (-0.5 if v >= 85 else 0.0)
            res = {"value": v, "classification": cls, "score": score}
            self._fng_cache = (time.time(), res)
            return res
        except Exception:
            return {"value": None, "classification": "", "score": 0.0}

    async def fetch_futures_flow(
        self,
        name: str,
        symbol: str,
        price_change_pct: float = 0.0,
        include_orderbook: bool = True,
    ) -> Dict[str, Any]:
        """Fetches real derivatives & orderbook microstructure metrics."""
        out: Dict[str, Any] = {
            "score": 0.0,
            "notes": [],
            "funding": None,
            "funding_trend": "N/A",
            "oi_contracts": None,
            "oi_change_24h": None,
            "oi_change_5m": None,
            "long_ratio": None,
            "short_ratio": None,
            "taker_ratio_12h": None,
            "taker_ratio_5m": None,
            "ob_imbalance": None,
            "ob_spread_pct": None,
            "ob_bid_pct": None,
            "mark_price": None,
            "index_price": None,
        }
        raw_id = self.raw_exchange_id(name, symbol)

        if name == "OKX":
            async def _safe(url, params=None):
                try:
                    return await self._json_get(url, params)
                except Exception:
                    return None

            fr, oi, book = await asyncio.gather(
                _safe("https://www.okx.com/api/v5/public/funding-rate", {"instId": raw_id}),
                _safe("https://www.okx.com/api/v5/public/open-interest", {"instType": "SWAP", "instId": raw_id}),
                _safe("https://www.okx.com/api/v5/market/books", {"instId": raw_id, "sz": 20}) if include_orderbook else asyncio.sleep(0, None),
            )
            if fr and fr.get("data"):
                rate = float(fr["data"][0]["fundingRate"])
                out["funding"] = rate
                if rate > 0.0005:
                    out["score"] -= 0.5
                    out["notes"].append("Funding dương cao (rủi ro long squeeze)")
                elif rate < -0.0003:
                    out["score"] += 0.5
                    out["notes"].append("Funding âm (rủi ro short squeeze)")
            if oi and oi.get("data"):
                out["oi_contracts"] = float(oi["data"][0]["oi"])
            if book and book.get("data"):
                d = book["data"][0]
                bids = d.get("bids") or []
                asks = d.get("asks") or []
                if bids and asks:
                    bid_n = sum(float(r[0]) * float(r[1]) for r in bids[:20])
                    ask_n = sum(float(r[0]) * float(r[1]) for r in asks[:20])
                    total = bid_n + ask_n
                    if total > 0:
                        imb = (bid_n - ask_n) / total
                        out["ob_imbalance"] = imb
                        out["ob_bid_pct"] = bid_n / total * 100
                        out["ob_spread_pct"] = (float(asks[0][0]) - float(bids[0][0])) / float(bids[0][0]) * 100
            return out

        async def _safe(url, params=None):
            try:
                async with self.sem:
                    return await self._json_get(url, params)
            except Exception:
                return None

        tasks = [
            _safe("https://fapi.binance.com/futures/data/globalLongShortAccountRatio", {"symbol": raw_id, "period": "1h", "limit": 24}),
            _safe("https://fapi.binance.com/futures/data/openInterestHist", {"symbol": raw_id, "period": "1h", "limit": 24}),
            _safe("https://fapi.binance.com/futures/data/openInterestHist", {"symbol": raw_id, "period": "5m", "limit": 2}),
            _safe("https://fapi.binance.com/fapi/v1/fundingRate", {"symbol": raw_id, "limit": 8}),
            _safe("https://fapi.binance.com/futures/data/takerlongshortRatio", {"symbol": raw_id, "period": "1h", "limit": 12}),
            _safe("https://fapi.binance.com/futures/data/takerlongshortRatio", {"symbol": raw_id, "period": "5m", "limit": 2}),
            _safe("https://fapi.binance.com/fapi/v1/premiumIndex", {"symbol": raw_id}),
            _safe("https://fapi.binance.com/fapi/v1/openInterest", {"symbol": raw_id}),
            _safe("https://fapi.binance.com/fapi/v1/depth", {"symbol": raw_id, "limit": 50}) if include_orderbook else asyncio.sleep(0, None),
        ]
        ls_r, oi24_r, oi5_r, fr_r, tk12_r, tk5_r, pr_r, oic_r, ob_r = await asyncio.gather(*tasks)

        if isinstance(ls_r, list) and ls_r:
            l_ratio = float(ls_r[-1]["longAccount"])
            out["long_ratio"] = l_ratio
            out["short_ratio"] = 1.0 - l_ratio
            if l_ratio > 0.7:
                out["score"] -= 0.5
                out["notes"].append("Tài khoản lẻ nghiêng Long quá đông")
            elif l_ratio < 0.3:
                out["score"] += 0.5
                out["notes"].append("Tài khoản lẻ nghiêng Short quá đông")

        if isinstance(oi24_r, list) and len(oi24_r) >= 6:
            vals = [float(x["sumOpenInterest"]) for x in oi24_r]
            if vals[0] > 0:
                ch = (vals[-1] - vals[0]) / vals[0] * 100
                out["oi_change_24h"] = ch
                if ch > 2.5 and price_change_pct > 0.5:
                    out["score"] += 0.35
                    out["notes"].append("Giá tăng + OI tăng (dòng tiền Long mới)")
                elif ch > 2.5 and price_change_pct < -0.5:
                    out["score"] -= 0.35
                    out["notes"].append("Giá giảm + OI tăng (dòng tiền Short mới)")
                elif ch < -2.5 and price_change_pct > 0.5:
                    out["score"] -= 0.15
                    out["notes"].append("Giá tăng nhưng OI giảm (Short covering)")
                elif ch < -2.5 and price_change_pct < -0.5:
                    out["score"] += 0.15
                    out["notes"].append("Giá giảm nhưng OI giảm (Long liquidation)")

        if isinstance(oi5_r, list) and len(oi5_r) >= 2:
            a = float(oi5_r[-2]["sumOpenInterestValue"])
            b = float(oi5_r[-1]["sumOpenInterestValue"])
            if a > 0:
                out["oi_change_5m"] = (b / a - 1) * 100

        if isinstance(fr_r, list) and fr_r:
            rates = [float(x["fundingRate"]) for x in fr_r]
            last_fr = rates[-1]
            avg_fr = sum(rates) / len(rates)
            out["funding"] = last_fr
            out["funding_trend"] = ("Dương bền" if avg_fr > 0 else "Âm bền") if abs(avg_fr) > 0.0003 else "Trung tính"
            if last_fr > 0.0005:
                out["score"] -= 0.5
                out["notes"].append("Funding dương cao")
            elif last_fr < -0.0003:
                out["score"] += 0.5
                out["notes"].append("Funding âm")

        if isinstance(tk12_r, list) and tk12_r:
            avg_tk = sum(float(x["buySellRatio"]) for x in tk12_r) / len(tk12_r)
            out["taker_ratio_12h"] = avg_tk
            if avg_tk > 1.15:
                out["score"] += 0.35
                out["notes"].append("Taker mua chủ động ưu thế")
            elif avg_tk < 0.87:
                out["score"] -= 0.35
                out["notes"].append("Taker bán chủ động ưu thế")

        if isinstance(tk5_r, list) and tk5_r:
            out["taker_ratio_5m"] = float(tk5_r[-1]["buySellRatio"])

        if isinstance(pr_r, dict):
            if pr_r.get("markPrice"):
                out["mark_price"] = float(pr_r["markPrice"])
            if pr_r.get("indexPrice"):
                out["index_price"] = float(pr_r["indexPrice"])
            if out["funding"] is None and pr_r.get("lastFundingRate") is not None:
                out["funding"] = float(pr_r["lastFundingRate"])

        if isinstance(oic_r, dict) and oic_r.get("openInterest"):
            out["oi_contracts"] = float(oic_r["openInterest"])

        if isinstance(ob_r, dict) and ob_r.get("bids") and ob_r.get("asks"):
            bids = ob_r["bids"][:20]
            asks = ob_r["asks"][:20]
            bid_n = sum(float(p) * float(q) for p, q in bids)
            ask_n = sum(float(p) * float(q) for p, q in asks)
            total = bid_n + ask_n
            if total > 0:
                imb = (bid_n - ask_n) / total
                best_bid = float(bids[0][0])
                best_ask = float(asks[0][0])
                out["ob_imbalance"] = imb
                out["ob_bid_pct"] = bid_n / total * 100
                out["ob_spread_pct"] = (best_ask - best_bid) / best_bid * 100 if best_bid > 0 else 0.0

        return out

    async def fetch_funding_map_binance(self) -> Dict[str, float]:
        try:
            prem = await self._json_get("https://fapi.binance.com/fapi/v1/premiumIndex")
            if isinstance(prem, list):
                return {str(x["symbol"]): float(x["lastFundingRate"]) for x in prem if "lastFundingRate" in x}
        except Exception:
            pass
        return {}

    async def fetch_ticker_price(self, name: str, symbol: str) -> Optional[float]:
        try:
            ex = self.exchanges[name]
            async with self.sem:
                t = await ex.fetch_ticker(symbol)
            v = t.get("last")
            return float(v) if v is not None else None
        except Exception:
            return None

    async def close(self):
        if self._http and not self._http.closed:
            await self._http.close()
        await asyncio.gather(*(e.close() for e in self.exchanges.values()), return_exceptions=True)
