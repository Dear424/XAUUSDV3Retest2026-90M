# Utsaha Fund v2.0.1 — Live Shadow Deployment Record

- Deployed to VPS: 2026-12-20 09:12 (Asia/Bangkok), service `utsaha-v2.service`, folder `/root/utsaha_v2`
- Hotfix-1 (holiday :30 bars merged into their hour): prepared 2026-12-20, install with `utsaha_hotfix1.sh`
- Mode: SHADOW (signal-only, no orders). Phase 5 starts Mon 2026-12-21.

## Canonical spec (single source of truth)
`utsaha_v2_spec.json` version `2.0.1-BUY-ONLY-20-80`
- BUY only, Mon-Fri (skip entry bars that open on Sunday UTC)
- V1 H1 Breakout: HH20 + close > EMA50, SL 1.5x ATR14, Chandelier 4.5x ATR14, risk 0.06%
- 2B H4 Pullback: EMA20 > EMA50, low <= EMA20, close > EMA20, bullish, SL 1.5x ATR14, Chandelier 4.0x ATR14, risk 0.24%
- Daily loss cap -1.0% (blocks new entries, resets next UTC day); Max DD breaker -8.8% (sticky)
- Assumed spread $0.28 + extra cost $0.25/trade (same as backtest)

## Verification done
- Parity vs notebook backtest `run_buy_only` (cell 53) on synthetic M1 data: all trades matched, max |dR| 0.0004
- 16 self-tests (`tests_utsaha.py`): spec, guard, data filter, holiday merge, restart equivalence, BUY-only, no duplicates, no Sunday entries
- VPS fingerprints after deploy matched these files byte-for-byte (see FINGERPRINTS.txt)

## Known limitations (to resolve before real money)
1. Signal source is Yahoo GC=F (futures), not Exness spot — Phase 5 measures the gap
2. Swap not modelled; V1 expectancy must be re-checked with real Exness swap (kill rule: < 0.10R -> 0/100)
3. Breaker -8.8% derived from monthly closed-trade DD; recompute with trade-level + floating P/L
4. Pre-2020 (2011-2016) regime test and D1 SMA200 filter not yet run
5. Min lot vs 0.06% V1 risk not yet checked on the Cent account

## Operations
- Check: `bash /root/utsaha_v2/verify_full.sh`  (expects 0 fail)
- Daily: `journalctl -u utsaha-v2 --since today | grep -E "ok new_bars|ERR"`
- Rollback: restore the newest `/root/utsaha_v2/backup_*` folder, then `systemctl restart utsaha-v2`
- Do not change parameters or restart the service during Phase 5 unless a fix is required
