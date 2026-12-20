"""Utsaha Fund v2.0 | Shadow runner (Phase 5). Signal-only: never sends orders.

- Fetches Yahoo H1 once per hour (about 1 minute after the hour), not every minute.
- Processes each closed bar exactly once; state is saved atomically after every cycle.
- Telegram: SIGNAL, FILL, EXIT, guard halts, data-feed failures. Everything is also logged to shadow_trades.jsonl.
"""
import json
import os
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from notifier import log_signal, send_telegram
from risk_guard import UtsahaRiskGuard, atomic_write_json
from shadow_core import ShadowCore, new_state
from signal_engine import fetch_h1_closed

SPEC_FILE = "utsaha_v2_spec.json"
GUARD_STATE = "utsaha_guard_state.json"
SHADOW_STATE = Path("shadow_state.json")
LOOP_SEC = 30
FETCH_DELAY_SEC = 75          # wait after the hour so Yahoo has finalized the bar
RETRY_SEC = 120
FAIL_ALERT_AFTER = 3

TG_TYPES = {"SIGNAL", "SIGNAL_BLOCKED", "FILL", "EXIT", "SKIP_SUNDAY", "ANCHOR"}


def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def emit(ev):
    ev = dict(ev)
    log_signal(ev)
    if ev["type"] in TG_TYPES:
        t = ev["type"]
        if t == "SIGNAL":
            msg = (f"📣 [SHADOW SIGNAL] {ev['pillar']} BUY\nSignal bar: {ev['signal_bar']}\n"
                   f"Entry: next bar open (ref close {ev['ref_close']})\n"
                   f"SL dist: {ev['sl_d']} | Risk {ev['risk_pct']*100:.2f}% (${ev['risk_usd']})")
        elif t == "FILL":
            msg = (f"✅ [SHADOW FILL] {ev['pillar']} BUY @ {ev['entry']} | SL {ev['sl']}\n"
                   f"Size {ev['size_oz']} oz | Risk ${ev['risk_usd']}")
        elif t == "EXIT":
            msg = (f"🏁 [SHADOW EXIT] {ev['pillar']} {ev['reason']} @ {ev['exit']}\n"
                   f"{ev['pnl_R']:+.2f}R (${ev['pnl_usd']:+.2f}) | held {ev['hold_h']}h | "
                   f"equity ${ev['closed_equity']}")
        else:
            msg = f"ℹ️ [SHADOW {t}] " + json.dumps({k: v for k, v in ev.items() if k != 'ts_utc'},
                                                    ensure_ascii=False)
        send_telegram(msg)


def load_state(start_equity):
    if SHADOW_STATE.exists():
        return json.loads(SHADOW_STATE.read_text(encoding="utf-8"))   # corrupt -> crash loudly
    return new_state(start_equity)


def main():
    guard = UtsahaRiskGuard(SPEC_FILE, GUARD_STATE)               # validates spec, crashes if wrong
    spec = guard.spec
    state = load_state(float(spec["shadow"]["start_equity_usd"]))
    core = ShadowCore(spec, state, guard, emit)
    print(f"[{now_utc()}] Utsaha {spec['version']} shadow runner started", flush=True)
    send_telegram(f"🟢 Utsaha {spec['version']} shadow runner started\n"
                  f"Open: {list(state['positions'])} | Pending: {list(state['pending'])} | "
                  f"Equity ${state['closed_equity']:.2f}")

    last_fetch_hour, fails, alerted, next_try = None, 0, False, 0.0
    was_halted = guard.state["halted"]
    while True:
        t = time.time()
        hour = int(t // 3600) * 3600
        due = (last_fetch_hour is None or hour > last_fetch_hour) and t - hour >= FETCH_DELAY_SEC
        if due and t >= next_try:
            try:
                bars, warns = fetch_h1_closed("GC=F", spec["shadow"]["h1_history_range"])
                for w in warns[:3]:
                    log_signal({"type": "DATA_WARN", "msg": w})
                if len(bars) < 300:
                    raise RuntimeError(f"too few H1 bars: {len(bars)}")
                n = core.process(bars)
                last = bars[-1]
                eq_float = core.floating_equity(last["close"])
                guard.sync_equity(state["closed_equity"])
                atomic_write_json(SHADOW_STATE, state)
                log_signal({"type": "HEARTBEAT", "new_bars": n, "last_bar_ts": last["ts"],
                            "closed_equity": round(state["closed_equity"], 2),
                            "floating_equity": round(eq_float, 2),
                            "open": list(state["positions"]), "pending": list(state["pending"]),
                            "halted": guard.state["halted"]})
                print(f"[{now_utc()}] ok new_bars={n} eq={state['closed_equity']:.2f} "
                      f"float={eq_float:.2f} open={list(state['positions'])}", flush=True)
                if guard.state["halted"] and not was_halted:          # alert once, on transition
                    send_telegram(f"🚨 [GUARD HALT] {guard.state['halt_reason']}")
                was_halted = guard.state["halted"]
                if alerted:
                    send_telegram("✅ Data feed recovered")
                last_fetch_hour, fails, alerted = hour, 0, False
            except Exception as e:
                fails += 1
                next_try = t + RETRY_SEC
                print(f"[{now_utc()}] [CYCLE-ERR #{fails}] {e}\n{traceback.format_exc()}", flush=True)
                log_signal({"type": "CYCLE_ERR", "n": fails, "err": str(e)[:300]})
                if fails >= FAIL_ALERT_AFTER and not alerted:
                    send_telegram(f"⚠️ Utsaha shadow: {fails} failed cycles in a row\n{str(e)[:200]}")
                    alerted = True
        time.sleep(LOOP_SEC)


if __name__ == "__main__":
    main()
