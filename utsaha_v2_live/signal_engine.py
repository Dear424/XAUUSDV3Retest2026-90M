"""Utsaha Fund v2.0 | data + indicators (stdlib only).

Matches backtest_engine_v3_continuous / run_buy_only:
- EMA = pandas ewm(span, adjust=False), seeded with the first close
- ATR = simple mean of the last N true ranges (first TR = high - low)
- HH20 at bar j = highest high of the 20 bars before j
- H4 buckets aligned to UTC 00/04/08/12/16/20
"""
import json
import time
import urllib.request

H1 = 3600
H4 = 14400


def fetch_h1_closed(symbol="GC=F", range_str="120d", now=None):
    """Return only H1 bars that have fully closed, sorted, de-duplicated.

    Holiday sessions: Yahoo sometimes starts bars at :30 (e.g. 27 Nov 2026). Those bars are
    MERGED into their hour (open=first, high=max, low=min, close=last) instead of being dropped,
    so a stop touched during a short session is never missed. Returns (bars, warnings)."""
    now = time.time() if now is None else now
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?interval=60m&range={range_str}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    res = data["chart"]["result"][0]
    ts_list = res.get("timestamp") or []
    q = res["indicators"]["quote"][0]
    raw = {}
    for i, ts in enumerate(ts_list):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        raw[int(ts)] = (float(o), float(h), float(l), float(c))     # de-duplicate by timestamp
    buckets, forming, warnings = {}, set(), []
    for ts in sorted(raw):
        o, h, l, c = raw[ts]
        hour = ts - (ts % H1)
        if ts != hour and ts >= now - 2 * 86400:          # report only recent ones (no hourly log spam)
            warnings.append(f"MERGED_MISALIGNED ts={ts} -> hour={hour}")
        if ts + H1 > now:                  # this piece is still forming -> its hour is not closed
            forming.add(hour)
        b = buckets.get(hour)
        if b is None:
            buckets[hour] = {"ts": hour, "open": o, "high": h, "low": l, "close": c}
        else:
            b["high"], b["low"], b["close"] = max(b["high"], h), min(b["low"], l), c
    bars = [buckets[k] for k in sorted(buckets) if k not in forming and k + H1 <= now]
    return bars, warnings


def bucket4(ts):
    return ts - (ts % H4)


def build_h4(h1_bars):
    """Aggregate H1 bars into UTC-aligned H4 buckets (same as pandas resample label/closed='left')."""
    out, idx = [], {}
    for b in h1_bars:
        k = bucket4(b["ts"])
        if k not in idx:
            idx[k] = len(out)
            out.append({"ts": k, "open": b["open"], "high": b["high"],
                        "low": b["low"], "close": b["close"]})
        else:
            x = out[idx[k]]
            x["high"] = max(x["high"], b["high"])
            x["low"] = min(x["low"], b["low"])
            x["close"] = b["close"]
    return out


def ema_series(values, span):
    a = 2.0 / (span + 1.0)
    out, prev = [], None
    for v in values:
        prev = v if prev is None else a * v + (1.0 - a) * prev
        out.append(prev)
    return out


def atr_series(bars, period=14):
    trs = []
    for i, b in enumerate(bars):
        if i == 0:
            trs.append(b["high"] - b["low"])
        else:
            pc = bars[i - 1]["close"]
            trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    out = [None] * len(bars)
    s = 0.0
    for i, tr in enumerate(trs):
        s += tr
        if i >= period:
            s -= trs[i - period]
        if i >= period - 1:
            out[i] = s / period
    return out


def hh_series(bars, n=20):
    """Highest high of the n bars BEFORE bar j (excludes bar j)."""
    out = [None] * len(bars)
    for j in range(n, len(bars)):
        out[j] = max(b["high"] for b in bars[j - n:j])
    return out


def indicators(h1, spec):
    """Indicator arrays for both pillars, keyed by bar timestamp."""
    v1, b2 = spec["pillars"]["V1"], spec["pillars"]["2B"]
    h1_close = [b["close"] for b in h1]
    e50 = ema_series(h1_close, v1["ema_trend"])
    atr1 = atr_series(h1, v1["atr"])
    hh = hh_series(h1, v1["breakout_n"])
    h4 = build_h4(h1)
    h4_close = [b["close"] for b in h4]
    e20_4 = ema_series(h4_close, b2["ema_fast"])
    e50_4 = ema_series(h4_close, b2["ema_slow"])
    atr4 = atr_series(h4, b2["atr"])
    ind1 = {b["ts"]: {"bar": b, "ema50": e50[i], "atr": atr1[i], "hh": hh[i]}
            for i, b in enumerate(h1)}
    ind4 = {b["ts"]: {"bar": b, "ema20": e20_4[i], "ema50": e50_4[i], "atr": atr4[i]}
            for i, b in enumerate(h4)}
    return ind1, ind4


def v1_signal(x):
    """V1 H1 Breakout (BUY only): close > HH20 and close > EMA50."""
    if x is None or x["atr"] is None or x["hh"] is None:
        return False
    b = x["bar"]
    return b["close"] > x["hh"] and b["close"] > x["ema50"]


def b2_signal(x):
    """2B H4 Pullback (BUY only): EMA20 > EMA50, low touches EMA20, close above EMA20, bullish candle."""
    if x is None or x["atr"] is None:
        return False
    b = x["bar"]
    return (x["ema20"] > x["ema50"] and b["low"] <= x["ema20"]
            and b["close"] > x["ema20"] and b["close"] > b["open"])
