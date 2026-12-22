import sqlite3
import time
from pathlib import Path

class PaperBook:
    def __init__(self, db_path="data/sniper.db", balance=1000, risk_percent=1,
                 max_positions=5, fee_rate=.0005, slippage_rate=.0002):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.balance = float(balance)
        self.risk_percent = float(risk_percent)
        self.max_positions = int(max_positions)
        self.fee_rate = float(fee_rate)
        self.slippage = float(slippage_rate)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS positions(
          id INTEGER PRIMARY KEY AUTOINCREMENT, exchange TEXT, symbol TEXT, side TEXT,
          entry REAL, sl REAL, tp1 REAL, tp2 REAL, qty REAL, remaining REAL,
          opened_at INTEGER, status TEXT, realized REAL DEFAULT 0, tp1_done INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS trades(
          id INTEGER PRIMARY KEY AUTOINCREMENT, exchange TEXT, symbol TEXT, side TEXT,
          entry REAL, exit REAL, qty REAL, pnl REAL, reason TEXT, closed_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        """)
        self.db.commit()
        row = self.db.execute("SELECT value FROM meta WHERE key='balance'").fetchone()
        if row: self.balance = float(row["value"])
        else: self._save_balance()

    def _save_balance(self):
        self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('balance',?)",(str(self.balance),))
        self.db.commit()

    def open_positions(self):
        return self.db.execute("SELECT * FROM positions WHERE status='OPEN' ORDER BY opened_at DESC").fetchall()

    def has_open(self, exchange, symbol):
        return self.db.execute("SELECT 1 FROM positions WHERE exchange=? AND symbol=? AND status='OPEN'",(exchange,symbol)).fetchone() is not None

    def open(self, sig):
        if not sig.ready: return False, "Tín hiệu chưa qua đủ bộ lọc"
        if len(self.open_positions()) >= self.max_positions: return False, "Đã đạt giới hạn vị thế mô phỏng"
        if self.has_open(sig.exchange, sig.symbol): return False, "Cặp này đã có vị thế mô phỏng"
        risk_cash = self.balance*self.risk_percent/100
        qty = risk_cash/sig.risk if sig.risk else 0
        if qty <= 0: return False, "Khối lượng mô phỏng không hợp lệ"
        self.db.execute("""INSERT INTO positions(exchange,symbol,side,entry,sl,tp1,tp2,qty,remaining,opened_at,status)
          VALUES(?,?,?,?,?,?,?,?,?,?, 'OPEN')""",
          (sig.exchange,sig.symbol,sig.side,sig.entry,sig.sl,sig.tp1,sig.tp2,qty,qty,int(time.time())))
        self.db.commit()
        return True, f"Đã mở Paper {sig.side} {sig.symbol}, size danh nghĩa ≈ {qty*sig.entry:.2f} USDT"

    def _pnl(self, side, entry, exit_price, qty):
        direction = 1 if side == "LONG" else -1
        gross = (exit_price-entry)*direction*qty
        fees = (entry+exit_price)*qty*self.fee_rate
        slip = (entry+exit_price)*qty*self.slippage
        return gross-fees-slip

    def update_price(self, exchange, symbol, price):
        rows = self.db.execute("SELECT * FROM positions WHERE exchange=? AND symbol=? AND status='OPEN'",(exchange,symbol)).fetchall()
        messages=[]
        for p in rows:
            long = p["side"]=="LONG"
            stop_hit = price <= p["sl"] if long else price >= p["sl"]
            tp1_hit = price >= p["tp1"] if long else price <= p["tp1"]
            tp2_hit = price >= p["tp2"] if long else price <= p["tp2"]
            remaining, realized, sl, tp1_done = p["remaining"], p["realized"], p["sl"], p["tp1_done"]
            # Price polling cannot know intrabar ordering; stop has priority for conservative accounting.
            if stop_hit:
                pnl = self._pnl(p["side"],p["entry"],price,remaining)
                total = realized+pnl
                self.db.execute("UPDATE positions SET status='CLOSED',remaining=0,realized=? WHERE id=?",(total,p["id"]))
                self.db.execute("INSERT INTO trades(exchange,symbol,side,entry,exit,qty,pnl,reason,closed_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (exchange,symbol,p["side"],p["entry"],price,p["qty"],total,"STOP",int(time.time())))
                self.balance += total
                messages.append(f"🛑 PAPER STOP {symbol} | PnL tổng {total:+.3f} USDT")
                continue
            if tp1_hit and not tp1_done:
                cut = p["qty"]*.5
                pnl = self._pnl(p["side"],p["entry"],p["tp1"],cut)
                realized += pnl
                remaining = max(0, remaining-cut)
                sl = p["entry"]
                tp1_done = 1
                self.db.execute("UPDATE positions SET remaining=?,realized=?,sl=?,tp1_done=1 WHERE id=?",(remaining,realized,sl,p["id"]))
                messages.append(f"🎯 PAPER TP1 {symbol} | Chốt 50%, dời SL về Entry | PnL đã chốt {pnl:+.3f} USDT")
            if tp2_hit and remaining>0:
                pnl = self._pnl(p["side"],p["entry"],p["tp2"],remaining)
                total = realized+pnl
                self.db.execute("UPDATE positions SET status='CLOSED',remaining=0,realized=? WHERE id=?",(total,p["id"]))
                self.db.execute("INSERT INTO trades(exchange,symbol,side,entry,exit,qty,pnl,reason,closed_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (exchange,symbol,p["side"],p["entry"],p["tp2"],p["qty"],total,"TP2",int(time.time())))
                self.balance += total
                messages.append(f"🏁 PAPER TP2 {symbol} | PnL tổng {total:+.3f} USDT")
        self.db.commit()
        self._save_balance()
        return messages

    def stats(self):
        rows=self.db.execute("SELECT pnl,reason FROM trades").fetchall()
        wins=sum(1 for r in rows if r["pnl"]>0)
        losses=sum(1 for r in rows if r["pnl"]<=0)
        pnl=sum(r["pnl"] for r in rows)
        return {"balance":self.balance,"trades":len(rows),"wins":wins,"losses":losses,"pnl":pnl,
                "open":len(self.open_positions())}

    def history(self, limit=10):
        return self.db.execute("SELECT * FROM trades ORDER BY id DESC LIMIT ?",(limit,)).fetchall()

    def reset(self, starting_balance):
        self.db.execute("DELETE FROM positions")
        self.db.execute("DELETE FROM trades")
        self.balance=float(starting_balance)
        self._save_balance()
