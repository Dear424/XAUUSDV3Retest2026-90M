"""Utsaha Fund v2.0 | Shadow book: a bar-by-bar state machine that mirrors the backtest.

Order of events for every newly closed H1 bar b (same order as the backtest loop):
  a) finalize any H4 bucket that ended before b  -> 2B trailing update, then 2B signal
  1) fill pending entries at b.open + spread      (skip if the entry bar opens on Sunday UTC)
  2) exit check on b with the stop as it was before b (gap -> fill at b.open)
  3) V1 trailing: peak = max(peak, b.high); sl = max(sl, peak - k * ATR_H1)   (not on the fill bar)
  4) V1 signal on b -> pending entry at the next bar's open
  c) if b is the last hour of its H4 bucket -> finalize that bucket now
All state is plain JSON so it survives restarts; nothing is ever processed twice.
"""
from datetime import datetime, timezone

from signal_engine import H1, H4, bucket4, indicators, v1_signal, b2_signal


def _wd(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).weekday()   # Mon=0 .. Sun=6


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def new_state(start_equity):
    return {"last_h1": None, "last_h4_done": None, "pending": {}, "positions": {},
            "closed_equity": start_equity, "start_equity": start_equity,
            "trades": 0, "processed_bars": 0}


class ShadowCore:
    def __init__(self, spec, state, guard, emit):
        self.spec, self.s, self.guard, self.emit = spec, state, guard, emit
        self.p = spec["pillars"]
        self.spread = float(spec["assumed_spread_usd"])
        self.cost = float(spec["extra_cost_usd_per_trade"])

    # ---------- public ----------
    def process(self, h1):
        """h1: closed H1 bars (sorted). Returns number of new bars processed."""
        if not h1:
            return 0
        self.ind1, self.ind4 = indicators(h1, self.spec)
        s = self.s
        if s["last_h1"] is None:                       # first run: anchor, never backfill trades
            last = h1[-1]["ts"]
            s["last_h1"] = last
            k = bucket4(last)
            s["last_h4_done"] = k if (last + H1) >= k + H4 else k - H4
            self.emit({"type": "ANCHOR", "last_h1": _iso(last)})
            return 0
        new = [b for b in h1 if b["ts"] > s["last_h1"]]
        h4_keys = sorted(self.ind4.keys())
        for b in new:
            kb = bucket4(b["ts"])
            for K in h4_keys:                          # (a) buckets that ended before b
                if s["last_h4_done"] < K < kb:
                    self._finalize_h4(K)
            self._fill_pending(b)                      # (1)
            self._check_exits(b)                       # (2)
            self._trail_v1(b)                          # (3)
            self._signal_v1(b)                         # (4)
            if b["ts"] + H1 >= kb + H4:                # (c) last hour of the bucket
                self._finalize_h4(kb)
            s["last_h1"] = b["ts"]
            s["processed_bars"] += 1
        return len(new)

    def floating_equity(self, last_close):
        f = 0.0
        for pos in self.s["positions"].values():
            f += (last_close - pos["entry"]) / pos["sl_d"] * pos["risk_usd"]
        return self.s["closed_equity"] + f

    # ---------- steps ----------
    def _fill_pending(self, b):
        for pil in list(self.s["pending"].keys()):
            pend = self.s["pending"].pop(pil)
            entry_bar_ts = b["ts"] if pil == "V1" else bucket4(b["ts"])
            if _wd(entry_bar_ts) == 6:
                self.emit({"type": "SKIP_SUNDAY", "pillar": pil, "bar": _iso(b["ts"])})
                continue
            entry = b["open"] + self.spread
            pos = {"pillar": pil, "signal_bar": pend["signal_bar"], "fill_ts": b["ts"],
                   "fill_bucket": bucket4(b["ts"]), "entry": round(entry, 3),
                   "sl_d": pend["sl_d"], "sl": round(entry - pend["sl_d"], 3),
                   "peak": entry, "risk_pct": pend["risk_pct"], "risk_usd": pend["risk_usd"],
                   "size_oz": round(pend["risk_usd"] / pend["sl_d"], 4)}
            self.s["positions"][pil] = pos
            self.emit({"type": "FILL", **{k: pos[k] for k in
                       ("pillar", "entry", "sl", "sl_d", "risk_pct", "risk_usd", "size_oz")},
                       "bar": _iso(b["ts"])})

    def _check_exits(self, b):
        for pil in list(self.s["positions"].keys()):
            pos = self.s["positions"][pil]
            if b["open"] <= pos["sl"]:
                px, reason = b["open"], "GAP_SL"
            elif b["low"] <= pos["sl"]:
                px, reason = pos["sl"], "CHANDELIER_SL"
            else:
                continue
            pnl_r = (px - pos["entry"]) / pos["sl_d"] - self.cost / pos["sl_d"]
            pnl_usd = pnl_r * pos["risk_usd"]
            self.s["closed_equity"] += pnl_usd
            self.s["trades"] += 1
            del self.s["positions"][pil]
            self.emit({"type": "EXIT", "pillar": pil, "reason": reason, "entry": pos["entry"],
                       "exit": round(px, 3), "pnl_R": round(pnl_r, 4), "pnl_usd": round(pnl_usd, 2),
                       "hold_h": round((b["ts"] + H1 - pos["fill_ts"]) / 3600.0, 1),
                       "closed_equity": round(self.s["closed_equity"], 2), "bar": _iso(b["ts"])})

    def _trail_v1(self, b):
        pos = self.s["positions"].get("V1")
        if not pos or b["ts"] <= pos["fill_ts"]:
            return
        atr = self.ind1[b["ts"]]["atr"]
        pos["peak"] = max(pos["peak"], b["high"])
        new_sl = max(pos["sl"], pos["peak"] - self.p["V1"]["chandelier_k"] * atr)
        if new_sl > pos["sl"]:
            self.emit({"type": "SL_MOVE", "pillar": "V1", "from": pos["sl"], "to": round(new_sl, 3),
                       "bar": _iso(b["ts"])})
            pos["sl"] = round(new_sl, 3)

    def _signal_v1(self, b):
        if "V1" in self.s["positions"] or "V1" in self.s["pending"]:
            return
        x = self.ind1.get(b["ts"])
        if v1_signal(x):
            sl_d = max(self.p["V1"]["sl_atr"] * x["atr"], 2.0 * self.spread)
            self._new_pending("V1", b["ts"], sl_d, x["bar"]["close"])

    def _finalize_h4(self, K):
        s = self.s
        if s["last_h4_done"] is not None and K <= s["last_h4_done"]:
            return
        x = self.ind4.get(K)
        s["last_h4_done"] = K
        if x is None:
            return
        pos = s["positions"].get("2B")
        if pos and K > pos["fill_bucket"] and x["atr"] is not None:
            pos["peak"] = max(pos["peak"], x["bar"]["high"])
            new_sl = max(pos["sl"], pos["peak"] - self.p["2B"]["chandelier_k"] * x["atr"])
            if new_sl > pos["sl"]:
                self.emit({"type": "SL_MOVE", "pillar": "2B", "from": pos["sl"],
                           "to": round(new_sl, 3), "bar": _iso(K)})
                pos["sl"] = round(new_sl, 3)
        if "2B" in s["positions"] or "2B" in s["pending"]:
            return
        if b2_signal(x):
            sl_d = max(self.p["2B"]["sl_atr"] * x["atr"], 2.0 * self.spread)
            self._new_pending("2B", K, sl_d, x["bar"]["close"])

    def _new_pending(self, pil, signal_ts, sl_d, ref_close):
        eq = self.s["closed_equity"]
        open_list = [{"pillar": p} for p in list(self.s["positions"]) + list(self.s["pending"])]
        ok, reason, risk_pct = self.guard.can_open_trade(pil, eq, open_list)
        ev = {"type": "SIGNAL" if ok else "SIGNAL_BLOCKED", "pillar": pil, "side": "BUY",
              "signal_bar": _iso(signal_ts), "ref_close": round(ref_close, 3),
              "sl_d": round(sl_d, 3), "reason": reason}
        if ok:
            self.s["pending"][pil] = {"signal_bar": _iso(signal_ts), "sl_d": round(sl_d, 4),
                                      "risk_pct": risk_pct, "risk_usd": round(eq * risk_pct, 4)}
            ev.update({"risk_pct": risk_pct, "risk_usd": round(eq * risk_pct, 4),
                       "expected_sl": round(ref_close + self.spread - sl_d, 3)})
        self.emit(ev)
