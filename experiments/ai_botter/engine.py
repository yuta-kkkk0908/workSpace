"""Independent cash accounts. State advances one open and close at a time."""
from decimal import Decimal
from math import floor

from market import date

INITIAL = 14148.0
FEE = 0.0012
HALF_SPREAD = 0.0005
SLIP = 0.0005
LOT = 0.0001


def target(strategy, closes):
    kind = strategy["template"]
    if kind in ("cash", "hold"):
        return kind == "hold"
    n = strategy["days"]
    if len(closes) <= n:
        return False
    latest = Decimal(str(closes[-1]))
    previous = Decimal(str(closes[-1 - n]))
    move = (latest - previous) * 10000
    threshold = previous * strategy["bps"]
    return move > threshold if kind == "momentum" else move < -threshold


def size_order(cash, btc, buy, price, prior_volume):
    qty = floor(cash / (price * (1 + FEE)) / LOT) * LOT if buy else btc
    if qty < LOT:
        return qty, "below_minimum"
    if prior_volume is not None and qty > prior_volume * 0.01:
        return qty, "liquidity_limit"
    return qty, "filled"


def simulate(rows, start, end, strategy):
    cash = peak = INITIAL
    btc = fees = impact = dd = entry_cost = realized = 0.
    orders, account = [], []
    closed = 0
    closes = [r[4] for r in rows[:start]]
    for i in range(start, end):
        stamp, op, _, _, close, _ = rows[i]
        day = date(stamp)
        want = target(strategy, closes)
        if want != bool(btc):
            side = "buy" if want else "sell"
            price = op * (1 + (1 if want else -1) * (HALF_SPREAD + SLIP))
            prior_volume = rows[i - 1][5] if i else None
            qty, status = size_order(cash, btc, want, price, prior_volume)
            fee = 0.
            if status == "filled":
                value = qty * price
                fee = value * FEE
                fees += fee
                impact += qty * abs(price - op)
                if want:
                    entry_cost = value + fee
                    cash -= entry_cost
                    btc = qty
                else:
                    cash += value - fee
                    realized += value - fee - entry_cost
                    btc = entry_cost = 0.
                    closed += 1
            orders.append(dict(day=day, side=side, status=status, requested_btc=qty,
                               fill_price=price if status == "filled" else None, fee=fee))
        equity = cash + btc * close
        peak = max(peak, equity)
        dd = max(dd, 1 - equity / peak)
        account.append(dict(day=day, cash=cash, btc=btc, equity=equity))
        closes.append(close)
    summary = dict(end_jpy=round(equity, 2), pnl=round(equity - INITIAL, 2),
                   dd_pct=round(100 * dd, 3), fills=sum(o["status"] == "filled" for o in orders),
                   rejects=sum(o["status"] != "filled" for o in orders), closed=closed,
                   expectancy=round(realized / closed, 2) if closed else None,
                   realized=round(realized, 2), unrealized=round(btc * close - entry_cost, 2),
                   fee=round(fees, 2), impact=round(impact, 2))
    return summary, orders, account
