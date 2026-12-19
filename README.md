# XAUUSD-V3 Research & Backtest (2026)

- **Data Source:** Dukascopy Tick Data 2026 via `Touhid-HZ/xauusd-tick-data-2026` (90,401,913 ticks -> 329,794 M1 bars)
- **Raw Data:** Stored separately in Google Drive (`parquet_2026/` & `XAUUSD_2026_M1_real_spread.parquet`)
- **Strategy Tested:** M15 Breakout (N=20, RR 1:2) + EMA 200 Trend Filter + Max Spread <= $1.50 + Cooldown 4h after 3 consecutive losses + Blacklist UTC `{22, 1, 9, 10, 16}`
- **Audited Result (0 Extra Cost):** 501 Trades | WR 38.12% | PF 1.23 | Net +$72.00 | MaxDD 10.37% | MaxCL 8
