#!/bin/bash
# Utsaha v2.0.1 hotfix-1: holiday :30 bars are merged into their hour (stops never missed on short sessions)
#                         + verify_full.sh (fixed checker, no false alarms). Strategy/spec unchanged.
set -euo pipefail
D="${D:-/root/utsaha_v2}"; TS=$(date +%Y%m%d_%H%M%S); B="$D/backup_$TS"; NEW=$(mktemp -d)
echo "[1/5] Backup -> $B"; mkdir -p "$B"; cp -a "$D"/*.py "$D"/*.json "$D"/*.sh "$B"/ 2>/dev/null || true
echo "[2/5] Writing new files"
cp "$D"/*.py "$D/utsaha_v2_spec.json" "$NEW"/
cat > "$NEW/signal_engine.py" <<'UTSAHA_EOF'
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
UTSAHA_EOF
cat > "$NEW/tests_utsaha.py" <<'UTSAHA_EOF'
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
UTSAHA_EOF
cat > "$NEW/verify_full.sh" <<'UTSAHA_EOF'
#!/bin/bash
# Utsaha v2.0.1 final readiness check (READ-ONLY: writes nothing except its own report in /tmp)
D=${D:-/root/utsaha_v2}; cd "$D" || { echo "no $D"; exit 1; }
P=0; F=0; W=0
ok(){ echo "  ✅ $1"; P=$((P+1)); }
bad(){ echo "  ❌ $1"; F=$((F+1)); }
warn(){ echo "  ⚠️  $1"; W=$((W+1)); }
t(){ local d="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$d"; else bad "$d"; fi; }
SINCE=$(systemctl show utsaha-v2 -p ActiveEnterTimestamp --value)
PID=$(systemctl show utsaha-v2 -p MainPID --value)
{
echo "== 1. Service"
t "service active" systemctl is-active --quiet utsaha-v2
t "service starts on boot" systemctl is-enabled --quiet utsaha-v2
t "exactly one runner process" bash -c '[ "$(ps -eo cmd | grep -c "[m]ain_shadow.py")" -eq 1 ]'
t "running process uses the NEW code" bash -c "[ \$(date -d \"\$(ps -o lstart= -p $PID)\" +%s) -ge \$(stat -c %Y main_shadow.py signal_engine.py | sort -n | tail -1) ]"
NR=$(systemctl show utsaha-v2 -p NRestarts --value); [ "$NR" = 0 ] && ok "no crash-restarts" || warn "service restarted $NR times"

echo "== 2. Files and version"
t "spec version 2.0.1-BUY-ONLY-20-80" grep -q '2.0.1-BUY-ONLY-20-80' utsaha_v2_spec.json
for f in signal_engine.py shadow_core.py risk_guard.py main_shadow.py notifier.py tests_utsaha.py; do t "$f present" test -s "$f"; done
t "no SELL logic in live code" bash -c '! grep -wn SELL signal_engine.py shadow_core.py main_shadow.py risk_guard.py'
t "old test_guard.py removed" test ! -e test_guard.py

echo "== 3. Self-tests"
t "all self-tests pass" python3 tests_utsaha.py

echo "== 4. Secrets and Telegram"
t ".env permission is 600" bash -c '[ "$(stat -c %a .env)" = 600 ]'
t "TG_BOT_TOKEN set" grep -qE '^[[:space:]]*(export[[:space:]]+)?TG_BOT_TOKEN=.+' .env
t "TG_CHAT_ID set" grep -qE '^[[:space:]]*(export[[:space:]]+)?TG_CHAT_ID=.+' .env
t "no Telegram errors since start" bash -c "! journalctl -u utsaha-v2 --since '$SINCE' | grep -qE 'TG-ERR|TG-SKIP'"
t "no cycle errors since start" bash -c "! journalctl -u utsaha-v2 --since '$SINCE' | grep -qE 'CYCLE-ERR|Traceback'"

echo "== 5. State files"
t "shadow_state.json valid" python3 -c 'import json;json.load(open("shadow_state.json"))'
t "guard not halted" python3 -c 'import json,sys;sys.exit(1 if json.load(open("utsaha_guard_state.json"))["halted"] else 0)'
t "ANCHOR event logged" grep -q '"ANCHOR"' shadow_trades.jsonl
python3 - <<'PY'
import json, datetime as dt, time
f=lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%a %Y-%m-%d %H:%M UTC') if t else '-'
s=json.load(open('shadow_state.json'))
print(f"     anchor bar = {f(s['last_h1'])} | last H4 done = {f(s['last_h4_done'])}")
print(f"     equity = {s['closed_equity']:.2f} | open = {list(s['positions'])} | pending = {list(s['pending'])} | trades = {s['trades']}")
hb=[json.loads(l) for l in open('shadow_trades.jsonl') if '"HEARTBEAT"' in l]
age=(time.time()-dt.datetime.fromisoformat(hb[-1]['ts_utc']).timestamp())/60 if hb else 999
print(f"     last heartbeat {age:.0f} min ago")
open('/tmp/.utsaha_hb','w').write('OK' if age < 70 else 'OLD')
PY
t "heartbeat within the last 70 min" grep -q OK /tmp/.utsaha_hb

echo "== 6. Live data feed (one test call to Yahoo)"
python3 - <<'PY' | tee /tmp/.utsaha_feed
import json, time, datetime as dt
import signal_engine as se
spec=json.load(open('utsaha_v2_spec.json'))
f=lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%a %Y-%m-%d %H:%M UTC')
bars,w=se.fetch_h1_closed('GC=F', spec['shadow']['h1_history_range'])
print(f"     bars={len(bars)} | {f(bars[0]['ts'])} -> last closed {f(bars[-1]['ts'])} | recent merged holiday bars={len(w)}")
i1,i4=se.indicators(bars,spec); x=i1[bars[-1]['ts']]
print(f"     H1 close {x['bar']['close']:.2f} | EMA50 {x['ema50']:.2f} | HH20 {x['hh']:.2f} | ATR {x['atr']:.2f} | V1 now: {se.v1_signal(x)}")
k=[t for t in sorted(i4) if t+14400<=bars[-1]['ts']+3600][-1]; y=i4[k]
print(f"     H4 {f(k)} | EMA20 {y['ema20']:.2f} EMA50 {y['ema50']:.2f} | ATR {y['atr']:.2f} | 2B now: {se.b2_signal(y)}")
print('FEED_OK' if len(bars)>=300 and bars[-1]['ts']>time.time()-4*86400 else 'FEED_PROBLEM')
PY
t "Yahoo feed OK (>=300 closed bars, last bar < 4 days old)" grep -q FEED_OK /tmp/.utsaha_feed

echo "== 7. Old system and conflicts"
t "all xauusd-v3 cron lines paused" bash -c '! crontab -l 2>/dev/null | grep -v "^[[:space:]]*#" | grep -q xauusd-v3'
t "old main.py not running" bash -c '! ps -eo cmd | grep -q "[x]auusd-v3/main.py"'
systemctl is-active --quiet xauusd-tg && warn "xauusd-tg (V3.2 Telegram listener) still running: decide keep or stop" || ok "xauusd-tg stopped"

echo "== 8. Server health"
t "clock synced (NTP)" bash -c 'timedatectl show -p NTPSynchronized --value | grep -q yes'
t "disk free > 2 GB" bash -c '[ "$(df --output=avail -k / | tail -1)" -gt 2000000 ]'
t "RAM available > 200 MB" bash -c '[ "$(free -m | awk "/Mem/{print \$7}")" -gt 200 ]'

echo "== 9. Rollback ready"
t "backup folder exists" bash -c 'ls -d backup_* | grep -q .'

echo "== 10. Fingerprint (copy these to Drive/GitHub notes)"
sha256sum utsaha_v2_spec.json signal_engine.py shadow_core.py risk_guard.py main_shadow.py | sed 's/^/     /'

echo; echo "RESULT: $P pass | $W warn | $F fail"
[ $F -eq 0 ] && echo "🟢 READY for Phase 5" || echo "🔴 NOT READY: send this output to Claude"
} 2>&1 | tee /tmp/utsaha_verify_report.txt
rm -f /tmp/.utsaha_hb /tmp/.utsaha_feed
UTSAHA_EOF
echo "[3/5] Self-tests (nothing installed yet)"
( cd "$NEW" && python3 -m py_compile *.py && python3 tests_utsaha.py ) || { echo "TESTS FAILED -> nothing changed"; exit 1; }
echo "[4/5] Installing"
[ "${DRY_RUN:-0}" = 1 ] || systemctl stop utsaha-v2.service
for f in signal_engine.py tests_utsaha.py verify_full.sh; do cp "$NEW/$f" "$D/$f"; done
chmod +x "$D/verify_full.sh"; rm -rf "$D/__pycache__" "$NEW"
echo "[5/5] Restarting + full verification"
if [ "${DRY_RUN:-0}" != 1 ]; then systemctl start utsaha-v2.service; sleep 10; bash "$D/verify_full.sh"; fi
echo; echo "Rollback: systemctl stop utsaha-v2 && cp -a $B/*.py $B/*.json $B/*.sh $D/ && systemctl start utsaha-v2"
