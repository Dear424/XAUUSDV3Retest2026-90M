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
