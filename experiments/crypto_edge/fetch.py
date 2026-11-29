"""Archive aligned bitbank open/close observations with strict daily OHLCV checks."""
import csv
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
PAIRS = ("btc_jpy", "eth_jpy", "xrp_jpy", "ltc_jpy")
START, END = date(2020, 9, 1), date(2026, 11, 28)


def download():
    import math
    observations = []
    for pair in PAIRS:
        expected = START
        for year in range(START.year, END.year + 1):
            url = f"https://public.bitbank.cc/{pair}/candlestick/1day/{year}"
            with urlopen(url, timeout=30) as response:
                payload = json.load(response)
            group, = payload["data"]["candlestick"]
            if payload["success"] != 1 or group["type"] != "1day":
                raise ValueError(url)
            for op, high, low, close, vol, stamp in group["ohlcv"]:
                dt = datetime.fromtimestamp(stamp / 1000, timezone.utc)
                day = dt.date()
                if not START <= day <= END:
                    continue
                o, h, l, c, v = map(float, (op, high, low, close, vol))
                if (day != expected or stamp % 86400000 or v <= 0
                        or not all(map(math.isfinite, (o, h, l, c, v)))
                        or not 0 < l <= min(o, c) <= max(o, c) <= h):
                    raise ValueError((url, day, expected))
                observations.append((pair, day, op, close))
                expected += timedelta(days=1)
        if expected != END + timedelta(days=1):
            raise ValueError((pair, expected))
    with (ROOT / "bars.csv").open("w", newline="", encoding="ascii") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(("pair", "date", "open", "close"))
        writer.writerows(observations)


if __name__ == "__main__":
    download()
