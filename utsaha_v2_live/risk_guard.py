"""Utsaha Fund v2.0 | Risk guard. Every number comes from utsaha_v2_spec.json (nothing hard-coded)."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

REQUIRED_RISK_KEYS = ("risk_per_trade_pct", "v1_effective_risk_pct", "v2b_effective_risk_pct",
                      "daily_loss_cap_pct", "max_dd_breaker_pct", "max_open_trades",
                      "max_trades_per_pillar")


def atomic_write_json(path, obj):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def validate_spec(spec):
    """Raise ValueError if the spec is incomplete or inconsistent."""
    errs = []
    risk = spec.get("risk", {})
    for k in REQUIRED_RISK_KEYS:
        if k not in risk:
            errs.append(f"missing risk.{k}")
    w = spec.get("weights", {})
    if set(w) != {"V1", "2B"}:
        errs.append(f"weights must have keys V1 and 2B, got {sorted(w)}")
    if set(spec.get("pillars", {})) != {"V1", "2B"}:
        errs.append("pillars must have keys V1 and 2B")
    if not errs:
        if abs(w["V1"] + w["2B"] - 1.0) > 1e-9:
            errs.append("weights must sum to 1.0")
        rpt = risk["risk_per_trade_pct"]
        if abs(rpt * w["V1"] - risk["v1_effective_risk_pct"]) > 1e-9:
            errs.append("V1 effective risk != risk_per_trade_pct * weight")
        if abs(rpt * w["2B"] - risk["v2b_effective_risk_pct"]) > 1e-9:
            errs.append("2B effective risk != risk_per_trade_pct * weight")
        if not 0 < risk["max_dd_breaker_pct"] < 0.25:
            errs.append("max_dd_breaker_pct out of range")
        if spec.get("direction") != "BUY_ONLY":
            errs.append("direction must be BUY_ONLY")
    if errs:
        raise ValueError("SPEC INVALID: " + "; ".join(errs))
    return True


class UtsahaRiskGuard:
    def __init__(self, spec_file="utsaha_v2_spec.json", state_file="utsaha_guard_state.json"):
        self.spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
        validate_spec(self.spec)
        self.risk = self.spec["risk"]
        self.state_file = Path(state_file)
        self.state = self._load_state()

    @staticmethod
    def _today_utc():
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _load_state(self):
        if self.state_file.exists():
            return json.loads(self.state_file.read_text(encoding="utf-8"))   # corrupt file -> crash loudly
        return {"date_utc": self._today_utc(), "day_start_equity": 0.0,
                "high_water_mark": 0.0, "halted": False, "halt_reason": ""}

    def _save_state(self):
        atomic_write_json(self.state_file, self.state)

    def risk_for(self, pillar):
        return {"V1": self.risk["v1_effective_risk_pct"],
                "2B": self.risk["v2b_effective_risk_pct"]}.get(pillar, 0.0)

    def sync_equity(self, equity):
        st = self.state
        today = self._today_utc()
        if st["date_utc"] != today or st["day_start_equity"] <= 0:
            st["date_utc"] = today
            st["day_start_equity"] = equity
            if st["halt_reason"] == "DAILY_LOSS_CAP":           # daily halt clears next UTC day
                st["halted"], st["halt_reason"] = False, ""
        st["high_water_mark"] = max(st["high_water_mark"], equity)
        hwm = st["high_water_mark"]
        if hwm > 0 and (hwm - equity) / hwm >= self.risk["max_dd_breaker_pct"]:
            st["halted"] = True                                  # sticky: needs a human reset
            st["halt_reason"] = f"MAX_DD_BREAKER ({(hwm - equity) / hwm * 100:.2f}%)"
        ds = st["day_start_equity"]
        if ds > 0 and not st["halted"] and (ds - equity) / ds >= self.risk["daily_loss_cap_pct"]:
            st["halted"], st["halt_reason"] = True, "DAILY_LOSS_CAP"
        self._save_state()

    def can_open_trade(self, pillar, equity, open_positions):
        """Blocks NEW entries only. Open positions keep being managed by their stops."""
        self.sync_equity(equity)
        if self.state["halted"]:
            return False, f"BLOCKED: {self.state['halt_reason']}", 0.0
        if len(open_positions) >= self.risk["max_open_trades"]:
            return False, f"BLOCKED: max open trades ({self.risk['max_open_trades']})", 0.0
        if sum(1 for p in open_positions if p.get("pillar") == pillar) >= self.risk["max_trades_per_pillar"]:
            return False, f"BLOCKED: pillar {pillar} already open", 0.0
        r = self.risk_for(pillar)
        if r <= 0:
            return False, f"BLOCKED: unknown pillar '{pillar}'", 0.0
        return True, "APPROVED", r
