"""Frozen G4 protocol. The holdout is never passed to the G3 generator."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from engine import FEE, HALF_SPREAD, INITIAL, LOT, SLIP, simulate
from market import URL, dataset

ROOT = Path(__file__).resolve().parent
YEAR_START = 1735689600000
STRATEGIES = {
    "candidate": {"template": "momentum", "days": 10, "bps": 150},
    "shadow": {"template": "momentum", "days": 15, "bps": 250},
    "fixed": {"template": "momentum", "days": 20, "bps": 0},
    "hold": {"template": "hold"},
    "cash": {"template": "cash"},
}
PROTOCOL = {
    "version": "G4-v1", "source_commit": "6fc9857", "pair": "btc_jpy",
    "strategies": STRATEGIES, "initial_jpy": INITIAL, "fee": FEE, "lot": LOT,
    "half_spread_backtest": HALF_SPREAD, "slip": SLIP, "max_previous_volume_pct": 1,
    "live_execution": "first fresh daily bid/ask with adverse slippage",
    "holdout": "2025 UTC with 2024 warmup; positive net PnL required by AI hypothesis",
}
VERSION = sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()


def holdout(out, cache):
    out.mkdir(parents=True, exist_ok=False)
    warm, warm_hash = dataset(cache / "2024.json")
    frozen = json.loads((ROOT / "example.json").read_text(encoding="utf-8"))
    if warm_hash != frozen["sha256"]:
        raise ValueError("G3 warmup data changed")
    url = URL.rsplit("/", 1)[0] + "/2025"
    rows, digest = dataset(cache / "2025.json", url, YEAR_START, 365)
    history = warm + rows
    results = {}
    for name, strategy in STRATEGIES.items():
        score, orders, daily = simulate(history, len(warm), len(history), strategy)
        results[name] = score
        (out / f"{name}.json").write_text(json.dumps({"orders": orders, "daily": daily}))
    summary = dict(protocol=VERSION, data_sha256=digest, warmup_sha256=warm_hash,
                   source=url, days=len(rows), results=results,
                   candidate_positive=results["candidate"]["pnl"] > 0)
    reference = json.loads((ROOT / "g4_holdout.json").read_text(encoding="utf-8"))
    if reference != summary:
        raise ValueError("G4 data, protocol or result differs from the frozen holdout report")
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(holdout(args.out, ROOT / "inbox"), indent=2))
