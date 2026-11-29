"""Evaluate frozen long/cash timing rules. Requires NumPy."""
import argparse
import csv
from datetime import date
import json
import numpy as np
from fetch import ROOT, PAIRS

PERIODS = {"explore": ("2021-01-01", "2024-01-01"),
           "select": ("2024-01-01", "2026-01-01"),
           "confirm": ("2026-01-01", "2026-11-28")}
INITIAL = ["trend60", "dip3", "weekend"]
VARIANTS = ["weekly60", "band60"]


def market():
    with (ROOT / "bars.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    by_pair = [[r for r in rows if r["pair"] == p] for p in PAIRS]
    dates = [r["date"] for r in by_pair[0]]
    assert all([r["date"] for r in group] == dates for group in by_pair)
    return dates, *(np.array([[float(r[key]) for r in group] for group in by_pair]).T
                    for key in ("open", "close"))


def signals(name, ids, dates, close):
    previous = close[ids - 2]
    if name == "hold":
        return np.ones_like(previous, dtype=bool)
    if name == "weekend":
        weekend = [date.fromisoformat(dates[i]).weekday() >= 5 for i in ids]
        return np.broadcast_to(np.array(weekend)[:, None], previous.shape)
    if name == "trend60":
        return previous > close[ids - 62]
    if name == "weekly60":
        mondays = np.array([i - date.fromisoformat(dates[i]).weekday() for i in ids])
        return close[mondays - 2] > close[mondays - 62]
    if name == "band60":
        # Carry the last threshold crossing through the neutral zone, including warm-up.
        state = np.zeros(close.shape[1], dtype=bool)
        history = []
        for i in range(62, ids[-1] + 1):
            ratio = close[i - 2] / close[i - 62]
            state = (state | (ratio > 1.05)) & (ratio >= 0.95)
            if i >= ids[0]:
                history.append(state)
        return np.array(history)
    if name == "dip3":
        return previous < close[ids - 5]
    raise ValueError(name)


def simulate(pos, move, bps):
    cost = bps / 10000
    prior = np.vstack([np.zeros(pos.shape[1], dtype=bool), pos[:-1]])
    entries, exits = pos & ~prior, prior & ~pos
    factor = (1 + pos * move) * (1 - cost * exits) / (1 + cost * entries)
    factor[-1] *= 1 - cost * pos[-1]
    return factor - 1, (entries.sum(axis=0) + exits.sum(axis=0) + pos[-1])


def interval(series, length):
    rng = np.random.default_rng(493)
    n = len(series)
    draws = []
    for _ in range(100):
        starts = rng.integers(n, size=(100, (n + length - 1) // length))
        indices = (starts[:, :, None] + np.arange(length)) % n
        draws.extend(series[indices.reshape(100, -1)[:, :n]].mean(axis=1))
    return (np.quantile(draws, [.025, .975]) * 10000).round(4).tolist()


def evaluate(name, stage, bps, dates, op, close):
    start, end = PERIODS[stage]
    ids = np.arange(dates.index(start), dates.index(end))
    pos = signals(name, ids, dates, close)
    move = op[ids + 1] / op[ids] - 1
    daily, sides = simulate(pos, move, bps)
    exposure = pos.mean(axis=0)
    excess = daily - exposure * move
    equity = np.vstack([np.ones(len(PAIRS)), (1 + daily).cumprod(axis=0)])
    portfolio = equity.mean(axis=1)
    def numbers(a):
        return np.round(a, 4).tolist()
    result = dict(days=len(ids), exposure=numbers(exposure), sides=sides.tolist(),
                  net_pct=numbers(100 * (equity[-1] - 1)),
                  portfolio_pct=round(100 * (portfolio[-1] - 1), 4),
                  max_dd_pct=round(100 * (1 - portfolio / np.maximum.accumulate(portfolio)).max(), 4),
                  excess_bp=numbers(10000 * excess.mean(axis=0)),
                  mean_excess_bp=round(10000 * excess.mean(), 6))
    if stage == "confirm" and bps == 22 and name != "hold":
        result["interval_bp"] = {k: interval(excess.mean(axis=1), k) for k in [7, 14, 28]}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=PERIODS)
    args = parser.parse_args()
    data = market()
    names = INITIAL + VARIANTS + ["hold"]
    if args.stage == "confirm":
        selection = json.loads((ROOT / "select.json").read_text())
        winner = max(INITIAL + VARIANTS, key=lambda n: selection[n]["22"]["mean_excess_bp"])
        names = [winner, "hold"]
    report = {name: {str(cost): evaluate(name, args.stage, cost, *data)
                     for cost in (0, 12, 22, 42)} for name in names}
    (ROOT / f"{args.stage}.json").write_text(json.dumps(report, indent=2) + "\n")
    for name, costs in report.items():
        print(name, costs["22"])
