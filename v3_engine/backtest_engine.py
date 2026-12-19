import os, hashlib, shutil
from datetime import datetime
import yaml
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt

def run_backtest(config_path, run_id=None):
    with open(config_path, 'r', encoding='utf-8') as f:
        cfg = yaml.safe_load(f)

    if run_id is None:
        run_id = datetime.utcnow().strftime("run_%Y%m%d_%H%M%S")

    out_dir = os.path.join(os.path.dirname(config_path), 'runs', run_id)
    os.makedirs(out_dir, exist_ok=True)
    shutil.copy2(config_path, os.path.join(out_dir, 'config.yaml'))

    blacklist_utc = set(cfg['blacklist_utc'])
    skip_weekdays = set(cfg['skip_weekdays'])
    extra_cost = float(cfg['extra_cost_usd'])

    trades_rows = []
    for y in cfg['data_years']:
        p = os.path.join(cfg['data_dir'], f"XAUUSD_{y}_M1_real_spread.parquet")
        if not os.path.exists(p):
            continue
        df = pd.read_parquet(p)
        d = df.resample(cfg['timeframe']).agg({
            'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last',
            'spread_avg': 'mean', 'tick_count': 'sum'
        }).dropna()

        tr = pd.concat([
            d['high'] - d['low'],
            (d['high'] - d['close'].shift(1)).abs(),
            (d['low'] - d['close'].shift(1)).abs()
        ], axis=1).max(axis=1)
        d['atr'] = tr.rolling(cfg['atr_period']).mean()
        d['ema'] = d['close'].ewm(span=cfg['ema_span'], adjust=False).mean()
        d['hh'] = d['high'].rolling(cfg['breakout_n']).max().shift(1)
        d['ll'] = d['low'].rolling(cfg['breakout_n']).min().shift(1)
        d['vol_ma'] = d['tick_count'].rolling(cfg['vol_ma_period']).mean().shift(1)
        d['vol_ratio'] = d['tick_count'] / d['vol_ma']
        d['hour_utc'] = d.index.hour
        d['weekday'] = d.index.dayofweek
        d = d.dropna()

        opens, highs, lows, closes = d['open'].values, d['high'].values, d['low'].values, d['close'].values
        spreads, atrs, emas = d['spread_avg'].values, d['atr'].values, d['ema'].values
        hhs, lls, vrs = d['hh'].values, d['ll'].values, d['vol_ratio'].values
        hours, wds, idx = d['hour_utc'].values, d['weekday'].values, d.index

        in_pos, consec, cd = False, 0, 0
        for i in range(1, len(d)):
            sp = spreads[i]
            if in_pos:
                if side == 1:
                    peak = max(peak, highs[i-1])
                    sl = max(sl, peak - (atrs[i-1] * cfg['chandelier_k']))
                    mfe_price = max(mfe_price, highs[i])
                    mae_price = min(mae_price, lows[i])
                    if lows[i] <= sl:
                        exit_p = sl
                        raw_r = (exit_p - entry_p) / sl_d
                        cost_r = extra_cost / sl_d
                        pnl_r = raw_r - cost_r
                        mfe_r = (mfe_price - entry_p) / sl_d
                        mae_r = (mae_price - entry_p) / sl_d
                        held_we = int(idx[i].isocalendar().week != entry_t.isocalendar().week or idx[i].year != entry_t.year)
                        trades_rows.append({
                            'entry_time': str(entry_t), 'exit_time': str(idx[i]),
                            'side': 'BUY', 'entry_price': round(entry_p, 4),
                            'exit_price': round(exit_p, 4), 'sl_initial': round(sl_init, 4),
                            'sl_dist_usd': round(sl_d, 4), 'exit_reason': 'CHANDELIER_SL',
                            'pnl_R': round(pnl_r, 6), 'cost_R': round(cost_r, 6),
                            'mfe_R': round(mfe_r, 4), 'mae_R': round(mae_r, 4),
                            'bars_held': i - entry_i, 'held_over_weekend': held_we,
                            'hour_utc': int(entry_hour), 'weekday': int(entry_wd),
                            'atr_pct_at_entry': round(entry_atr_pct, 5),
                            'spread_at_entry': round(entry_sp, 4),
                        })
                        in_pos = False
                        consec = consec + 1 if pnl_r < 0 else 0
                        if consec >= cfg['cb_max_consec_losses']:
                            cd = cfg['cb_cooldown_bars']
                else:
                    trough = min(trough, lows[i-1])
                    sl = min(sl, trough + (atrs[i-1] * cfg['chandelier_k']))
                    mfe_price = min(mfe_price, lows[i])
                    mae_price = max(mae_price, highs[i])
                    if highs[i] >= sl:
                        exit_p = sl
                        raw_r = (entry_p - exit_p) / sl_d
                        cost_r = extra_cost / sl_d
                        pnl_r = raw_r - cost_r
                        mfe_r = (entry_p - mfe_price) / sl_d
                        mae_r = (entry_p - mae_price) / sl_d
                        held_we = int(idx[i].isocalendar().week != entry_t.isocalendar().week or idx[i].year != entry_t.year)
                        trades_rows.append({
                            'entry_time': str(entry_t), 'exit_time': str(idx[i]),
                            'side': 'SELL', 'entry_price': round(entry_p, 4),
                            'exit_price': round(exit_p, 4), 'sl_initial': round(sl_init, 4),
                            'sl_dist_usd': round(sl_d, 4), 'exit_reason': 'CHANDELIER_SL',
                            'pnl_R': round(pnl_r, 6), 'cost_R': round(cost_r, 6),
                            'mfe_R': round(mfe_r, 4), 'mae_R': round(mae_r, 4),
                            'bars_held': i - entry_i, 'held_over_weekend': held_we,
                            'hour_utc': int(entry_hour), 'weekday': int(entry_wd),
                            'atr_pct_at_entry': round(entry_atr_pct, 5),
                            'spread_at_entry': round(entry_sp, 4),
                        })
                        in_pos = False
                        consec = consec + 1 if pnl_r < 0 else 0
                        if consec >= cfg['cb_max_consec_losses']:
                            cd = cfg['cb_cooldown_bars']
                continue

            if cd > 0:
                cd -= 1
                continue
            if sp > cfg['spread_max_usd'] or int(hours[i]) in blacklist_utc or vrs[i-1] < cfg['vol_ratio_min']:
                continue
            if int(wds[i]) in skip_weekdays:
                continue
            atr_pct = (atrs[i-1] / closes[i-1]) * 100.0
            if atr_pct <= cfg['atr_pct_min']:
                continue

            sl_d = max(atrs[i-1] * cfg['sl_atr_mult'], sp * 2.0)
            if closes[i-1] > hhs[i-1] and closes[i-1] > emas[i-1]:
                in_pos, side = True, 1
                entry_p = opens[i] + sp / 2.0
                sl = entry_p - sl_d; sl_init = sl; peak = entry_p
                mfe_price, mae_price = entry_p, entry_p
                entry_t, entry_i, entry_hour, entry_wd = idx[i], i, hours[i], wds[i]
                entry_atr_pct, entry_sp = atr_pct, sp
            elif closes[i-1] < lls[i-1] and closes[i-1] < emas[i-1]:
                in_pos, side = True, -1
                entry_p = opens[i] - sp / 2.0
                sl = entry_p + sl_d; sl_init = sl; trough = entry_p
                mfe_price, mae_price = entry_p, entry_p
                entry_t, entry_i, entry_hour, entry_wd = idx[i], i, hours[i], wds[i]
                entry_atr_pct, entry_sp = atr_pct, sp

    tdf = pd.DataFrame(trades_rows)
    tdf.to_csv(os.path.join(out_dir, 'trades.csv'), index=False)

    t = tdf['pnl_R'].values
    wins, losses = t[t > 0].sum(), abs(t[t < 0].sum())
    eq = np.cumsum(np.insert(t, 0, 0.0))
    peak_eq = np.maximum.accumulate(eq)
    max_dd_r = float((peak_eq - eq).max())

    summary = {
        'run_id': run_id,
        'version': cfg['version'],
        'trades': int(len(t)),
        'win_rate_pct': round(float((t > 0).mean() * 100), 2),
        'profit_factor': round(float(wins / losses), 3) if losses > 0 else 999.0,
        'net_R': round(float(t.sum()), 4),
        'max_dd_R': round(max_dd_r, 4),
        'trades_sha256': hashlib.sha256(open(os.path.join(out_dir, 'trades.csv'), 'rb').read()).hexdigest()
    }
    pd.DataFrame([summary]).to_csv(os.path.join(out_dir, 'summary.csv'), index=False)

    plt.figure(figsize=(10, 4))
    plt.plot(eq, linewidth=1.5)
    plt.title(f"Equity Curve (R) — {run_id} | PF {summary['profit_factor']} | Net {summary['net_R']}R")
    plt.ylabel('Cumulative R')
    plt.grid(alpha=0.3); plt.tight_layout()
    plt.savefig(os.path.join(out_dir, 'equity.png'), dpi=120)
    plt.close()
    return summary

if __name__ == '__main__':
    import sys
    print(run_backtest(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
