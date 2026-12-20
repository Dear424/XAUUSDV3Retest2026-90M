"""Utsaha Fund v2.0 | self-tests (stdlib only). Run: python3 tests_utsaha.py  -> must end with ALL TESTS PASSED"""
import io
import json
import os
import random
import tempfile
import urllib.request
from datetime import datetime, timezone

import signal_engine as se
from risk_guard import UtsahaRiskGuard, validate_spec
from shadow_core import ShadowCore, new_state

SPEC = json.load(open("utsaha_v2_spec.json", encoding="utf-8"))
results = []


def check(name, cond, detail=""):
    results.append(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))


# 1) spec + guard
validate_spec(SPEC)
check("spec valid and consistent", True)
with tempfile.TemporaryDirectory() as d:
    g = UtsahaRiskGuard("utsaha_v2_spec.json", os.path.join(d, "g.json"))
    ok, _, r1 = g.can_open_trade("V1", 1000.0, [])
    ok2, _, r2 = g.can_open_trade("2B", 1000.0, [{"pillar": "V1"}])
    check("V1 risk = 0.06%", ok and abs(r1 - 0.0006) < 1e-12, r1)
    check("2B risk = 0.24%", ok2 and abs(r2 - 0.0024) < 1e-12, r2)
    ok3, why3, _ = g.can_open_trade("2B", 1000.0, [{"pillar": "2B"}])
    check("one position per pillar", not ok3, why3)
    ok4, why4, _ = g.can_open_trade("V1", 989.0, [])
    check("daily loss cap -1% blocks", not ok4 and "DAILY" in why4, why4)
    g2 = UtsahaRiskGuard("utsaha_v2_spec.json", os.path.join(d, "g2.json"))
    g2.can_open_trade("V1", 1000.0, [])
    g2.state["day_start_equity"] = 900.0                 # isolate the breaker from the daily cap
    ok5, why5, _ = g2.can_open_trade("V1", 911.0, [])
    check("max DD breaker -8.8% blocks", not ok5 and "MAX_DD" in why5, why5)
    ok6, _, _ = g2.can_open_trade("V1", 2000.0, [])
    check("breaker is sticky (needs human reset)", not ok6)

# 2) data filter: drop forming bar, de-duplicate, merge holiday :30 bars into their hour
H = 1_766_001_600 - (1_766_001_600 % 3600)                  # an hour boundary
now = H + 1800                                              # half way through hour H
fake = {"chart": {"result": [{"timestamp": [H - 3 * 3600, H - 2 * 3600, H - 2 * 3600,
                                            H - 2 * 3600 + 1800, H - 3600, H],
                              "indicators": {"quote": [{
                                  "open":  [1, 2, 2, 5, 3, 4],
                                  "high":  [1, 2, 2, 9, 3, 4],
                                  "low":   [1, 2, 2, 0.5, 3, 4],
                                  "close": [1, 2, 2, 6, 3, 4]}]}}]}}
real_urlopen = urllib.request.urlopen


class _R(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


urllib.request.urlopen = lambda *a, **k: _R(json.dumps(fake).encode())
bars, warns = se.fetch_h1_closed(now=now)
urllib.request.urlopen = real_urlopen
check("only closed, unique H1 bars kept (forming hour dropped)",
      [b["ts"] for b in bars] == [H - 3 * 3600, H - 2 * 3600, H - 3600], bars)
m = bars[1] if len(bars) > 1 else {}
check("holiday :30 bar merged (keeps its high/low for stop checks)",
      m.get("open") == 2.0 and m.get("high") == 9.0 and m.get("low") == 0.5 and m.get("close") == 6.0, m)
check("merged bar reported", any("MERGED" in w for w in warns))

# 3) restart equivalence + BUY-only on synthetic data
random.seed(7)
t, px, h1 = 1_735_516_800 + 23 * 3600, 2000.0, []             # Sun 2024-12-29 23:00 UTC
drift = 0.0
while len(h1) < 2500:
    wd = (t // 86400 + 3) % 7                                   # Mon=0
    hr = (t // 3600) % 24
    open_mkt = not (wd == 5 or (wd == 6 and hr < 23) or (wd == 4 and hr >= 21) or (wd < 4 and hr == 21))
    if open_mkt:
        if len(h1) % 300 == 0:
            drift = random.gauss(0, 0.6)
        o = px
        c = o + drift + random.gauss(0, 3)
        h1.append({"ts": t, "open": o, "high": max(o, c) + abs(random.gauss(0, 1)),
                   "low": min(o, c) - abs(random.gauss(0, 1)), "close": c})
        px = c
    t += 3600


class G:
    def can_open_trade(self, p, eq, ol):
        return True, "APPROVED", SPEC["risk"]["v1_effective_risk_pct" if p == "V1" else "v2b_effective_risk_pct"]


def run(chunked):
    st, ev = new_state(1000.0), []
    st["last_h1"] = h1[400]["ts"]
    k = h1[400]["ts"] - h1[400]["ts"] % 14400
    st["last_h4_done"] = k if h1[400]["ts"] + 3600 >= k + 14400 else k - 14400
    if not chunked:
        ShadowCore(SPEC, st, G(), ev.append).process(h1)
    else:
        for end in range(401, len(h1) + 1, 29):
            st = json.loads(json.dumps(st))
            ShadowCore(SPEC, st, G(), ev.append).process(h1[:end])
        st = json.loads(json.dumps(st))
        ShadowCore(SPEC, st, G(), ev.append).process(h1)
    return ev, st


ev_a, st_a = run(False)
ev_b, st_b = run(True)
ex_a = [(e["pillar"], e["exit"], e["pnl_R"]) for e in ev_a if e["type"] == "EXIT"]
ex_b = [(e["pillar"], e["exit"], e["pnl_R"]) for e in ev_b if e["type"] == "EXIT"]
check("trades happened in simulation", len(ex_a) > 10, len(ex_a))
check("restart/resume gives identical trades", ex_a == ex_b and
      abs(st_a["closed_equity"] - st_b["closed_equity"]) < 1e-9)
check("BUY only (no SELL anywhere)", all(e.get("side", "BUY") == "BUY" for e in ev_a))
sl_ok = all(e["to"] > e["from"] for e in ev_a if e["type"] == "SL_MOVE")
check("trailing stop only moves up", sl_ok)
dup = len({(e["pillar"], e["signal_bar"]) for e in ev_b if e["type"] == "SIGNAL"}) == \
      len([e for e in ev_b if e["type"] == "SIGNAL"])
check("no signal is processed twice", dup)
fills = [datetime.strptime(e["bar"], "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
         for e in ev_a if e["type"] == "FILL"]
check("no entries on Sunday bars", all(f.weekday() != 6 for f in fills))

print("ALL TESTS PASSED" if all(results) else f"{results.count(False)} TEST(S) FAILED")
raise SystemExit(0 if all(results) else 1)
