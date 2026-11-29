"""One public market observation per invocation. Persistent paper accounts only."""
import argparse
from contextlib import closing
from datetime import UTC, datetime
import json
import math
from pathlib import Path
import sqlite3
import time
from urllib.request import urlopen

from engine import FEE, INITIAL, SLIP, size_order, target
from g4 import ROOT, STRATEGIES, VERSION
from market import DAY, normalize

PUBLIC = "https://public.bitbank.cc/btc_jpy"
MAX_AGE = 60_000
LOOKBACK = max(s.get("days", 0) for s in STRATEGIES.values()) + 1


def clock():
    return time.time_ns() // 1_000_000


def get(path):
    with urlopen(f"{PUBLIC}/{path}", timeout=15) as response:
        body = json.load(response)
    if body["success"] != 1:
        raise ValueError("bitbank public API error")
    return body["data"]


def observation():
    today = clock() // DAY * DAY
    start = today - LOOKBACK * DAY
    years = {datetime.fromtimestamp(t / 1000, UTC).year for t in (start, today - DAY)}
    raw = []
    for year in sorted(years):
        group, = get(f"candlestick/1day/{year}")["candlestick"]
        if group["type"] != "1day":
            raise ValueError("unexpected candle interval")
        for row in group["ohlcv"]:
            if row[-1] > today:
                raise ValueError("future candle")
            if start <= row[-1] < today:
                raw.append(row)
    payload = {"success": 1, "data": {"candlestick": [{"type": "1day", "ohlcv": raw}]}}
    rows = normalize(payload, clock(), start, LOOKBACK)
    ticker = get("ticker")
    return rows, ticker


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE protocol(version TEXT NOT NULL);
            CREATE TABLE ticks(day INTEGER PRIMARY KEY, stamp INTEGER, bid REAL, ask REAL,
                               closes TEXT, prior_volume REAL);
            CREATE TABLE accounts(day INTEGER REFERENCES ticks(day), name TEXT, state TEXT,
                                  PRIMARY KEY(day, name));
            CREATE TABLE health(at INTEGER, status TEXT, detail TEXT);
        """)
        db.execute("INSERT INTO protocol VALUES (?)", (VERSION,))
        db.commit()


def connect(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)
    try:
        if db.execute("SELECT version FROM protocol").fetchall() != [(VERSION,)]:
            raise ValueError("paper protocol mismatch")
        db.execute("PRAGMA foreign_keys=ON")
        return db
    except Exception:
        db.close()
        raise


def advance(old, want, bid, ask, volume):
    cash, btc = old["cash"], old["btc"]
    order = None
    if want != bool(btc):
        price = ask * (1 + SLIP) if want else bid * (1 - SLIP)
        qty, status = size_order(cash, btc, want, price, volume)
        value = qty * price
        fee = value * FEE if status == "filled" else 0.
        order = dict(side="buy" if want else "sell", qty=qty, status=status,
                     fill_price=price if status == "filled" else None, fee=fee)
        if status == "filled":
            cash += -value - fee if want else value - fee
            btc = qty if want else 0.
    return dict(cash=cash, btc=btc, equity=cash + btc * (ask + bid) / 2, order=order)


def tick(db, fetch=observation, now=clock):
    try:
        rows, quote = fetch()
        db.execute("BEGIN IMMEDIATE")
        observed = now()
        day = observed // DAY * DAY
        stamp = quote["timestamp"]
        if type(stamp) is not int or not 0 <= observed - stamp <= MAX_AGE or stamp // DAY * DAY != day:
            raise ValueError("stale, future or wrong-day ticker")
        bid, ask = float(quote["buy"]), float(quote["sell"])
        if not (0 < bid <= ask and math.isfinite(ask)):
            raise ValueError("invalid bid/ask")
        if [r[0] for r in rows] != list(range(day - LOOKBACK * DAY, day, DAY)):
            raise ValueError("missing or stale signal history")
        closes = [r[4] for r in rows]
        previous = db.execute("SELECT day,stamp FROM ticks ORDER BY day DESC LIMIT 1").fetchone()
        if previous and stamp < previous[1]:
            raise ValueError("ticker moved backwards")
        old = {name: dict(cash=INITIAL, btc=0.) for name in STRATEGIES}
        if previous:
            old = {name: json.loads(state) for name, state in db.execute(
                "SELECT name,state FROM accounts WHERE day=?", (previous[0],))}
            if old.keys() != STRATEGIES.keys() or any(
                not math.isfinite(state[k]) or state[k] < 0 for state in old.values()
                for k in ("cash", "btc", "equity")
            ):
                raise ValueError("incomplete or invalid previous accounts")
        if previous and day == previous[0]:
            status = "already_recorded"
        else:
            db.execute("INSERT INTO ticks VALUES (?,?,?,?,?,?)",
                       (day, stamp, bid, ask, json.dumps(closes), rows[-1][5]))
            for name, spec in STRATEGIES.items():
                state = advance(old[name], target(spec, closes), bid, ask, rows[-1][5])
                db.execute("INSERT INTO accounts VALUES (?,?,?)", (day, name, json.dumps(state)))
            status = "recorded"
        missed = (day - previous[0]) // DAY - 1 if previous and day > previous[0] else 0
        db.execute("INSERT INTO health VALUES (?,?,?)", (observed, status, f"missed_days={missed}"))
        db.commit()
        return status
    except Exception as error:
        db.rollback()
        db.execute("INSERT INTO health VALUES (?,?,?)", (now(), "halted", str(error)[:250]))
        db.commit()
        raise


def health(db, now):
    with db:
        db.execute("BEGIN")
        event = db.execute("SELECT at,status,detail FROM health ORDER BY rowid DESC LIMIT 1").fetchone()
        last = db.execute("SELECT day,stamp FROM ticks ORDER BY day DESC LIMIT 1").fetchone()
        accounts = {} if not last else {n: json.loads(s) for n, s in db.execute(
            "SELECT name,state FROM accounts WHERE day=?", (last[0],))}
    state = "awaiting_first_tick"
    if event and event[1] == "halted":
        state = "halted"
    elif last:
        state = "current_day_recorded" if last[0] == now // DAY * DAY else "day_due"
    return dict(protocol=VERSION, state=state, last_event=event, last_tick=last, accounts=accounts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "tick", "status"])
    parser.add_argument("--db", type=Path, default=ROOT / "runs/g4-paper.sqlite")
    args = parser.parse_args()
    if args.command == "init":
        initialize(args.db)
    with closing(connect(args.db)) as db:
        if args.command == "tick":
            print(tick(db))
        report = health(db, clock())
        print(json.dumps(report, indent=2))
        if args.command == "status" and report["state"] != "current_day_recorded":
            raise SystemExit(1)
