"""Public historical input, UTC. Only the development year is addressable."""
from datetime import UTC, datetime
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from urllib.request import urlopen

URL = "https://public.bitbank.cc/btc_jpy/candlestick/1day/2024"
START = 1704067200000
DAY = 86400000


def normalize(payload, now):
    if payload["success"] != 1:
        raise ValueError("public API error")
    group, = payload["data"]["candlestick"]
    rows = group["ohlcv"]
    if group["type"] != "1day" or len(rows) != 366:
        raise ValueError("incomplete daily series")
    clean = []
    for i, (op, hi, lo, close, vol, stamp) in enumerate(rows):
        if stamp != START + i * DAY or stamp + DAY > now:
            raise ValueError("missing, duplicate, unsorted or unfinished candle")
        o, h, l, c, v = map(float, (op, hi, lo, close, vol))
        if not all(map(math.isfinite, (o, h, l, c, v))) or not (
                0 < l <= min(o, c) <= max(o, c) <= h and v > 0):
            raise ValueError("invalid or illiquid candle")
        clean.append((stamp, o, h, l, c, v))
    return clean


def dataset(cache):
    if cache.exists():
        raw = cache.read_bytes()
    else:
        with urlopen(URL, timeout=30) as response:
            raw = response.read()
    rows = normalize(json.loads(raw), time.time() * 1000)
    digest = hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cache.parent) as staging:
            temp = Path(staging, "snapshot")
            temp.write_bytes(raw)
            try:
                os.link(temp, cache)
            except FileExistsError:
                return dataset(cache)
    return rows, digest


def date(stamp):
    return datetime.fromtimestamp(stamp / 1000, UTC).date().isoformat()
