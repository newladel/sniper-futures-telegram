import json
import math
import sqlite3
import time
from pathlib import Path
from typing import Any, List, Optional, Set, Tuple
from .analysis import estimate_liquidation_price


class PaperBook:
    """SQLite-backed Paper Trading ledger + persistent bot settings (watching, paper_on, subscribers, daily alerts)."""

    def __init__(
        self,
        db_path: str = "data/sniper.db",
        balance: float = 1000.0,
        risk_percent: float = 1.0,
        leverage: int = 3,
        max_positions: int = 5,
        fee_rate: float = 0.0005,
        slippage_rate: float = 0.0002,
        funding_rate_8h: float = 0.0001,
    ):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.initial_balance = float(balance)
        self.balance = float(balance)
        self.risk_percent = float(risk_percent)
        self.leverage = max(1, min(125, int(leverage)))
        self.max_positions = int(max_positions)
        self.fee_rate = float(fee_rate)
        self.slippage = float(slippage_rate)
        self.funding_rate_8h = float(funding_rate_8h)

        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS positions(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              exchange TEXT, symbol TEXT, side TEXT,
              entry REAL, sl REAL, tp1 REAL, tp2 REAL,
              qty REAL, remaining REAL, opened_at INTEGER,
              status TEXT, realized REAL DEFAULT 0, tp1_done INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS trades(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              exchange TEXT, symbol TEXT, side TEXT,
              entry REAL, exit REAL, qty REAL, pnl REAL,
              reason TEXT, closed_at INTEGER
            );
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS alerts(alert_key TEXT PRIMARY KEY, day TEXT, created_at INTEGER);
            """
        )
        # Non-destructive schema migration for v1 -> v2
        self._ensure_column("positions", "tf", "TEXT DEFAULT '15m'")
        self._ensure_column("positions", "lev", "INTEGER DEFAULT 3")
        self._ensure_column("positions", "liq_price", "REAL")
        self._ensure_column("positions", "margin", "REAL DEFAULT 0")
        self._ensure_column("positions", "score", "REAL DEFAULT 0")
        self._ensure_column("positions", "funding_rate", "REAL DEFAULT 0.0001")
        self._ensure_column("positions", "source", "TEXT DEFAULT 'auto'")
        self._ensure_column("trades", "opened_at", "INTEGER DEFAULT 0")
        self._ensure_column("trades", "tf", "TEXT DEFAULT '15m'")
        self.db.commit()

        saved_bal = self.get_meta("balance")
        if saved_bal is not None:
            self.balance = float(saved_bal)
        else:
            self.set_meta("balance", str(self.balance))

        saved_init = self.get_meta("initial_balance")
        if saved_init is not None:
            self.initial_balance = float(saved_init)
        else:
            self.set_meta("initial_balance", str(self.initial_balance))

    def _ensure_column(self, table: str, col: str, col_def: str):
        cols = [r["name"] for r in self.db.execute(f"PRAGMA table_info({table})").fetchall()]
        if col not in cols:
            self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")

    def get_meta(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str):
        self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, str(value)))
        self.db.commit()

    # Persistent bot flags
    def get_bool(self, key: str, default: bool) -> bool:
        v = self.get_meta(key)
        if v is None:
            return default
        return v.lower() in ("1", "true", "yes", "on")

    def set_bool(self, key: str, val: bool):
        self.set_meta(key, "1" if val else "0")

    def get_subscribers(self) -> Set[int]:
        raw = self.get_meta("subscribers", "[]")
        try:
            arr = json.loads(raw or "[]")
            return {int(x) for x in arr}
        except Exception:
            return set()

    def add_subscriber(self, chat_id: int):
        subs = self.get_subscribers()
        subs.add(int(chat_id))
        self.set_meta("subscribers", json.dumps(sorted(subs)))

    def has_alert(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM alerts WHERE alert_key=?", (key,)).fetchone() is not None

    def count_alerts_for_day(self, day: str) -> int:
        row = self.db.execute("SELECT COUNT(*) AS c FROM alerts WHERE day=?", (day,)).fetchone()
        return int(row["c"]) if row else 0

    def record_alert(self, key: str, day: str):
        self.db.execute(
            "INSERT OR IGNORE INTO alerts(alert_key, day, created_at) VALUES(?,?,?)",
            (key, day, int(time.time())),
        )
        self.db.commit()

    def open_positions(self):
        return self.db.execute("SELECT * FROM positions WHERE status='OPEN' ORDER BY opened_at DESC").fetchall()

    def has_open(self, exchange: str, symbol: str) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM positions WHERE exchange=? AND symbol=? AND status='OPEN'",
                (exchange, symbol),
            ).fetchone()
            is not None
        )

    def _open_core(
        self,
        exchange: str,
        symbol: str,
        side: str,
        tf: str,
        entry: float,
        sl: float,
        tp1: float,
        tp2: float,
        lev: Optional[int] = None,
        risk_pct: Optional[float] = None,
        score: float = 0.0,
        funding_rate: Optional[float] = None,
        source: str = "auto",
    ) -> Tuple[bool, str]:
        if len(self.open_positions()) >= self.max_positions:
            return False, f"Đã đạt giới hạn {self.max_positions} vị thế mô phỏng."
        if self.has_open(exchange, symbol):
            return False, f"Cặp {symbol} ({exchange}) đã có vị thế đang mở."

        use_lev = max(1, min(125, int(lev if lev is not None else self.leverage)))
        use_risk = float(risk_pct if risk_pct is not None else self.risk_percent)
        side_u = side.upper()
        direction = 1 if side_u == "LONG" else -1
        dist = abs(entry - sl)
        if dist <= 0 or entry <= 0:
            return False, "Khoảng Stop Loss không hợp lệ."

        risk_cash = self.balance * use_risk / 100.0
        cost_per_unit = entry * (self.fee_rate * 2 + self.slippage * 2)
        qty = risk_cash / (dist + cost_per_unit)
        if qty <= 0 or not math.isfinite(qty):
            return False, "Khối lượng mô phỏng không hợp lệ."

        margin = qty * entry / use_lev
        if margin > self.balance * 0.85:
            return False, f"Ký quỹ ước tính (${margin:.2f}) vượt 85% số dư (${self.balance:.2f}). Giảm rủi ro hoặc chỉnh đòn bẩy."

        fill_entry = entry * (1.0 + direction * self.slippage)
        entry_fee = fill_entry * qty * self.fee_rate
        liq = estimate_liquidation_price(side_u, fill_entry, use_lev, 0.005)
        fr = funding_rate if funding_rate is not None else self.funding_rate_8h

        self.balance -= entry_fee
        self.set_meta("balance", str(self.balance))

        self.db.execute(
            """INSERT INTO positions(
                exchange, symbol, side, tf, entry, sl, tp1, tp2,
                qty, remaining, opened_at, status, realized, tp1_done,
                lev, liq_price, margin, score, funding_rate, source
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'OPEN',?,0,?,?,?,?,?,?)""",
            (
                exchange, symbol, side_u, tf, fill_entry, sl, tp1, tp2,
                qty, qty, int(time.time()), -entry_fee,
                use_lev, liq, margin, score, fr, source,
            ),
        )
        self.db.commit()
        return (
            True,
            f"Đã mở Paper {side_u} {symbol} ({exchange} · {use_lev}x) | Entry {fill_entry:.4f} | SL {sl:.4f} | Notional ≈ ${qty * fill_entry:.2f} | Liq ≈ {liq:.4f}",
        )

    def open(self, sig) -> Tuple[bool, str]:
        if not sig.ready:
            return False, "Tín hiệu chưa vượt đủ bộ lọc SNIPER."
        return self._open_core(
            exchange=sig.exchange,
            symbol=sig.symbol,
            side=sig.side,
            tf=sig.timeframe,
            entry=sig.entry,
            sl=sig.sl,
            tp1=sig.tp1,
            tp2=sig.tp2,
            score=sig.score,
            funding_rate=sig.funding if sig.funding is not None else self.funding_rate_8h,
            source="auto",
        )

    def manual_open(
        self,
        exchange: str,
        symbol: str,
        side: str,
        tf: str,
        entry: float,
        sl: float,
        tp1: float,
        tp2: float,
        lev: Optional[int] = None,
    ) -> Tuple[bool, str]:
        return self._open_core(exchange, symbol, side, tf, entry, sl, tp1, tp2, lev=lev, source="manual")

    def _exit_pnl(self, pos, exit_price: float, qty: float, now_ts: int) -> Tuple[float, float]:
        direction = 1 if pos["side"] == "LONG" else -1
        fill = exit_price * (1.0 - direction * self.slippage)
        gross = (fill - pos["entry"]) * direction * qty
        fee = fill * qty * self.fee_rate
        hours = max(0.0, (now_ts - pos["opened_at"]) / 3600.0)
        funding_events = int(hours // 8)
        fr = pos["funding_rate"] if pos["funding_rate"] is not None else self.funding_rate_8h
        funding = funding_events * fr * pos["entry"] * qty * (1 if direction == 1 else -1)
        return gross - fee - funding, fill

    def close_position_by_id(self, pos_id: int, price: float, reason: str = "MANUAL") -> Tuple[bool, str]:
        p = self.db.execute("SELECT * FROM positions WHERE id=? AND status='OPEN'", (pos_id,)).fetchone()
        if not p:
            return False, f"Không tìm thấy vị thế mở có ID #{pos_id}."
        now_ts = int(time.time())
        net, fill = self._exit_pnl(p, price, p["remaining"], now_ts)
        total = p["realized"] + net
        self.db.execute("UPDATE positions SET status='CLOSED', remaining=0, realized=? WHERE id=?", (total, p["id"]))
        self.db.execute(
            "INSERT INTO trades(exchange,symbol,side,tf,entry,exit,qty,pnl,reason,opened_at,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (p["exchange"], p["symbol"], p["side"], p["tf"], p["entry"], fill, p["qty"], total, reason, p["opened_at"], now_ts),
        )
        self.balance += net
        self.db.commit()
        self.set_meta("balance", str(self.balance))
        return True, f"Đã đóng #{pos_id} {p['symbol']} ({p['side']}) tại {fill:.4f} | PnL tổng {total:+.2f} USDT"

    def update_price(self, exchange: str, symbol: str, price: float) -> List[str]:
        rows = self.db.execute(
            "SELECT * FROM positions WHERE exchange=? AND symbol=? AND status='OPEN'",
            (exchange, symbol),
        ).fetchall()
        messages = []
        now_ts = int(time.time())
        for p in rows:
            is_long = p["side"] == "LONG"
            liq = p["liq_price"]
            liq_hit = liq is not None and ((price <= liq) if is_long else (price >= liq))
            stop_hit = (price <= p["sl"]) if is_long else (price >= p["sl"])
            tp1_hit = (price >= p["tp1"]) if is_long else (price <= p["tp1"])
            tp2_hit = (price >= p["tp2"]) if is_long else (price <= p["tp2"])
            remaining = p["remaining"]
            realized = p["realized"]

            if liq_hit:
                net, fill = self._exit_pnl(p, liq, remaining, now_ts)
                total = realized + net
                self.db.execute("UPDATE positions SET status='CLOSED', remaining=0, realized=? WHERE id=?", (total, p["id"]))
                self.db.execute(
                    "INSERT INTO trades(exchange,symbol,side,tf,entry,exit,qty,pnl,reason,opened_at,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (exchange, symbol, p["side"], p["tf"], p["entry"], fill, p["qty"], total, "LIQUIDATION", p["opened_at"], now_ts),
                )
                self.balance += net
                messages.append(f"💥 LIQUIDATION #{p['id']} {symbol} | PnL tổng {total:+.2f} USDT")
                continue

            if stop_hit:
                net, fill = self._exit_pnl(p, price, remaining, now_ts)
                total = realized + net
                reason = "BE/STOP" if p["tp1_done"] else "STOP"
                self.db.execute("UPDATE positions SET status='CLOSED', remaining=0, realized=? WHERE id=?", (total, p["id"]))
                self.db.execute(
                    "INSERT INTO trades(exchange,symbol,side,tf,entry,exit,qty,pnl,reason,opened_at,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (exchange, symbol, p["side"], p["tf"], p["entry"], fill, p["qty"], total, reason, p["opened_at"], now_ts),
                )
                self.balance += net
                messages.append(f"🛑 {reason} #{p['id']} {symbol} | PnL tổng {total:+.2f} USDT")
                continue

            if tp1_hit and not p["tp1_done"]:
                cut = p["qty"] * 0.5
                net, _ = self._exit_pnl(p, p["tp1"], cut, now_ts)
                realized += net
                remaining = max(0.0, remaining - cut)
                self.balance += net
                self.db.execute(
                    "UPDATE positions SET remaining=?, realized=?, sl=?, tp1_done=1 WHERE id=?",
                    (remaining, realized, p["entry"], p["id"]),
                )
                messages.append(f"🎯 TP1 #{p['id']} {symbol} | Chốt 50%, dời SL về Entry | +{net:.2f} USDT")

            if tp2_hit and remaining > 0:
                net, fill = self._exit_pnl(p, p["tp2"], remaining, now_ts)
                total = realized + net
                self.db.execute("UPDATE positions SET status='CLOSED', remaining=0, realized=? WHERE id=?", (total, p["id"]))
                self.db.execute(
                    "INSERT INTO trades(exchange,symbol,side,tf,entry,exit,qty,pnl,reason,opened_at,closed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (exchange, symbol, p["side"], p["tf"], p["entry"], fill, p["qty"], total, "TP2", p["opened_at"], now_ts),
                )
                self.balance += net
                messages.append(f"🏁 TP2 #{p['id']} {symbol} | PnL tổng {total:+.2f} USDT")

        self.db.commit()
        self.set_meta("balance", str(self.balance))
        return messages

    def stats(self) -> dict[str, Any]:
        rows = self.db.execute("SELECT pnl FROM trades ORDER BY id ASC").fetchall()
        wins = [r["pnl"] for r in rows if r["pnl"] > 0]
        losses = [r["pnl"] for r in rows if r["pnl"] < 0]
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        pf = (gross_win / gross_loss) if gross_loss > 0 else (math.inf if gross_win > 0 else 0.0)
        pnl = sum(r["pnl"] for r in rows)
        expectancy = (pnl / len(rows)) if rows else 0.0

        curve = [self.initial_balance]
        cur = self.initial_balance
        peak = cur
        max_dd_pct = 0.0
        for r in rows:
            cur += r["pnl"]
            curve.append(cur)
            peak = max(peak, cur)
            if peak > 0:
                max_dd_pct = max(max_dd_pct, (peak - cur) / peak * 100.0)

        return {
            "initial": self.initial_balance,
            "balance": self.balance,
            "trades": len(rows),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": (len(wins) / len(rows) * 100.0) if rows else 0.0,
            "profit_factor": pf,
            "expectancy": expectancy,
            "max_dd_pct": max_dd_pct,
            "pnl": pnl,
            "open": len(self.open_positions()),
            "equity_curve": curve,
        }

    def history(self, limit: int = 10):
        return self.db.execute("SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def reset(self, starting_balance: float):
        self.db.execute("DELETE FROM positions")
        self.db.execute("DELETE FROM trades")
        self.initial_balance = float(starting_balance)
        self.balance = float(starting_balance)
        self.set_meta("initial_balance", str(self.initial_balance))
        self.set_meta("balance", str(self.balance))
        self.db.commit()
