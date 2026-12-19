import os, hashlib, shutil
from datetime import datetime
import yaml
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt

def _prepare_m15_with_m1(m1_df, cfg):
    # 1.3 resample แบบ label='left', closed='left'
    m15 = m1_df.resample(cfg['timeframe'], label='left', closed='left').agg({
        'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last',
        'spread_avg': 'first',   # 2.1 ใช้ spread ของ M1 แท่งแรก (ไม่ look-ahead)
        'tick_count': 'sum'
    }).dropna()

    # 2.7 ATR ใช้ข้อมูลถึงแท่งที่ปิดแล้ว (shift(1) ตอนเข้า/ออก)
    tr = pd.concat([
        m15['high'] - m15['low'],
        (m15['high'] - m15['close'].shift(1)).abs(),
        (m15['low'] - m15['close'].shift(1)).abs()
    ], axis=1).max(axis=1)
    m15['atr'] = tr.rolling(cfg['atr_period']).mean()
    m15['ema'] = m15['close'].ewm(span=cfg['ema_span'], adjust=False).mean()
    m15['hh'] = m15['high'].rolling(cfg['breakout_n']).max().shift(1)
    m15['ll'] = m15['low'].rolling(cfg['breakout_n']).min().shift(1)

    # 2.8 Tick Volume Ratio ของแท่งที่ปิดแล้ว เทียบค่าเฉลี่ยก่อนหน้า
    m15['vol_ma'] = m15['tick_count'].rolling(cfg['vol_ma_period']).mean().shift(1)
    m15['vol_ratio'] = m15['tick_count'] / m15['vol_ma']

    # 2.9 ATR% expanding quantile (ใช้ข้อมูลอดีตเท่านั้น ไม่ look-ahead)
    m15['atr_pct'] = (m15['atr'] / m15['close']) * 100.0
    m15['atr_pct_q'] = m15['atr_pct'].expanding(min_periods=cfg.get('atr_pct_min_bars', 1000)).quantile(
        cfg.get('atr_pct_quantile', 0.25)
    ).shift(1)

    m15['hour_utc'] = m15.index.hour
    m15['weekday'] = m15.index.dayofweek
    if cfg.get('use_ny_blacklist', False):
        m15['hour_ny'] = m15.index.tz_localize('UTC').tz_convert('America/New_York').hour
    else:
        m15['hour_ny'] = m15['hour_utc']

    # สร้าง mapping จากแท่ง M15 -> array ของ M1 ภายในแท่งนั้น
    m1_bins = m1_df.index.floor(cfg['timeframe'])
    m1_groups = {
        k: (g['open'].values, g['high'].values, g['low'].values, g['close'].values, g['spread_avg'].values, g.index)
        for k, g in m1_df.groupby(m1_bins)
    }
    return m15.dropna(subset=['atr', 'ema', 'hh', 'll', 'vol_ratio']), m1_groups

def run_engine_v2(m1_by_year, cfg, run_id=None, out_root=None):
    if run_id is None:
        run_id = datetime.utcnow().strftime("v2_%Y%m%d_%H%M%S")
    if out_root is not None:
        out_dir = os.path.join(out_root, 'runs', run_id)
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, 'config.yaml'), 'w', encoding='utf-8') as f:
            yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)

    blacklist = set(cfg['blacklist_utc'])
    skip_wds = set(cfg['skip_weekdays'])
    extra_cost = float(cfg.get('extra_cost_usd', 0.0))
    k = float(cfg['chandelier_k'])
    swap_per_night = float(cfg.get('swap_usd_per_night', 0.0))

    trades_rows = []
    for y in cfg['data_years']:
        if y not in m1_by_year:
            continue
        m15, m1_groups = _prepare_m15_with_m1(m1_by_year[y], cfg)
        opens, highs, lows, closes = m15['open'].values, m15['high'].values, m15['low'].values, m15['close'].values
        spreads, atrs, emas = m15['spread_avg'].values, m15['atr'].values, m15['ema'].values
        hhs, lls, vrs = m15['hh'].values, m15['ll'].values, m15['vol_ratio'].values
        atr_pcts, atr_qs = m15['atr_pct'].values, m15['atr_pct_q'].values
        hours = m15['hour_ny'].values if cfg.get('use_ny_blacklist', False) else m15['hour_utc'].values
        wds, idx = m15['weekday'].values, m15.index

        in_pos, consec, cd = False, 0, 0
        side, entry_p, sl, sl_init, sl_d, peak, trough = 0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0
        mfe_p, mae_p = 0.0, 0.0
        entry_t, entry_i, entry_h, entry_wd, entry_atr_p, entry_sp = None, 0, 0, 0, 0.0, 0.0

        def _check_m1_exit(bar_ts, bar_i):
            nonlocal in_pos, consec, cd, mfe_p, mae_p
            if bar_ts not in m1_groups:
                return
            m_o, m_h, m_l, m_c, m_sp, m_idx = m1_groups[bar_ts]
            for j in range(len(m_o)):
                sp_j = m_sp[j]
                if side == 1:
                    # 2.5 BUY ออกที่ bid (ราคา M1 ที่ถือว่าเป็น bid)
                    mfe_p = max(mfe_p, m_h[j])
                    mae_p = min(mae_p, m_l[j])
                    # 2.4 Gap fill: ถ้า open <= sl ให้ fill ที่ open
                    if m_o[j] <= sl:
                        exit_p = m_o[j]
                    elif m_l[j] <= sl:
                        exit_p = sl
                    else:
                        continue
                    raw_r = (exit_p - entry_p) / sl_d
                    exit_reason = 'GAP_SL' if m_o[j] <= sl else 'CHANDELIER_SL'
                else:
                    # 2.5 SELL ออกที่ ask (bid + spread)
                    ask_o, ask_h, ask_l = m_o[j] + sp_j, m_h[j] + sp_j, m_l[j] + sp_j
                    mfe_p = min(mfe_p, ask_l)
                    mae_p = max(mae_p, ask_h)
                    if ask_o >= sl:
                        exit_p = ask_o
                    elif ask_h >= sl:
                        exit_p = sl
                    else:
                        continue
                    raw_r = (entry_p - exit_p) / sl_d
                    exit_reason = 'GAP_SL' if ask_o >= sl else 'CHANDELIER_SL'

                # 2.11 คิด swap แบบหยาบตามจำนวนคืนที่ข้าม (คืนวันพุธ x3)
                nights = max(0, (m_idx[j].date() - entry_t.date()).days)
                swap_usd = nights * swap_per_night
                cost_r = (extra_cost + swap_usd) / sl_d
                pnl_r = raw_r - cost_r
                mfe_r = ((mfe_p - entry_p) / sl_d) if side == 1 else ((entry_p - mfe_p) / sl_d)
                mae_r = ((mae_p - entry_p) / sl_d) if side == 1 else ((entry_p - mae_p) / sl_d)
                held_we = int(m_idx[j].isocalendar().week != entry_t.isocalendar().week or m_idx[j].year != entry_t.year)

                trades_rows.append({
                    'entry_time': str(entry_t), 'exit_time': str(m_idx[j]),
                    'side': 'BUY' if side == 1 else 'SELL',
                    'entry_price': round(entry_p, 4), 'exit_price': round(exit_p, 4),
                    'sl_initial': round(sl_init, 4), 'sl_dist_usd': round(sl_d, 4),
                    'exit_reason': exit_reason,
                    'pnl_R': round(pnl_r, 6), 'cost_R': round(cost_r, 6),
                    'mfe_R': round(mfe_r, 4), 'mae_R': round(mae_r, 4),
                    'bars_held': bar_i - entry_i, 'held_over_weekend': held_we,
                    'hour_utc': int(entry_h), 'weekday': int(entry_wd),
                    'atr_pct_at_entry': round(entry_atr_p, 5),
                    'spread_at_entry': round(entry_sp, 4),
                })
                in_pos = False
                consec = consec + 1 if pnl_r < 0 else 0
                if consec >= cfg['cb_max_consec_losses']:
                    cd = cfg['cb_cooldown_bars']
                    if cfg.get('cb_reset_after_cooldown', True):
                        consec = 0
                return

        for i in range(1, len(m15)):
            if in_pos:
                # 2.6 ลำดับถูกต้อง: (1) เช็กทางออกด้วย stop ของแท่งก่อนหน้า -> (2) ค่อยอัปเดต peak/trough และ stop ใหม่
                _check_m1_exit(idx[i], i)
                if in_pos:
                    if side == 1:
                        peak = max(peak, highs[i])
                        sl = max(sl, peak - (atrs[i] * k))
                    else:
                        trough = min(trough, lows[i])
                        sl = min(sl, trough + (atrs[i] * k))
                continue

            if cd > 0:
                cd -= 1
                continue

            sp = spreads[i]
            if sp > cfg['spread_max_usd'] or int(hours[i]) in blacklist or vrs[i-1] < cfg['vol_ratio_min']:
                continue
            if int(wds[i]) in skip_wds:
                continue

            # 2.9 ATR% filter แบบ expanding quantile (ใช้ข้อมูลถึง i-1)
            if cfg.get('atr_pct_mode', 'expanding_q') == 'expanding_q':
                if np.isnan(atr_qs[i-1]) or atr_pcts[i-1] <= atr_qs[i-1]:
                    continue
            else:
                if atr_pcts[i-1] <= cfg.get('atr_pct_fixed', 0.0910):
                    continue

            sl_d = max(atrs[i-1] * cfg['sl_atr_mult'], sp * 2.0)
            if closes[i-1] > hhs[i-1] and closes[i-1] > emas[i-1]:
                in_pos, side = True, 1
                # 2.5 BUY เข้าที่ ask (open + spread ของ M1 แท่งแรก)
                entry_p = opens[i] + sp
                sl = entry_p - sl_d; sl_init = sl; peak = entry_p
                mfe_p, mae_p = entry_p, entry_p
                entry_t, entry_i, entry_h, entry_wd = idx[i], i, hours[i], wds[i]
                entry_atr_p, entry_sp = atr_pcts[i-1], sp
                # 2.2 แท่งที่เข้าไม้ต้องถูกเช็ก SL ด้วยทันทีด้วย M1
                _check_m1_exit(idx[i], i)
            elif closes[i-1] < lls[i-1] and closes[i-1] < emas[i-1]:
                in_pos, side = True, -1
                # 2.5 SELL เข้าที่ bid (open)
                entry_p = opens[i]
                sl = entry_p + sl_d; sl_init = sl; trough = entry_p
                mfe_p, mae_p = entry_p, entry_p
                entry_t, entry_i, entry_h, entry_wd = idx[i], i, hours[i], wds[i]
                entry_atr_p, entry_sp = atr_pcts[i-1], sp
                # 2.2 แท่งที่เข้าไม้ต้องถูกเช็ก SL ด้วยทันทีด้วย M1
                _check_m1_exit(idx[i], i)

    tdf = pd.DataFrame(trades_rows)
    if len(tdf) == 0:
        return {'run_id': run_id, 'trades': 0, 'pf': 0, 'net_R': 0, 'max_dd_R': 0}, tdf

    t = tdf['pnl_R'].values
    wins, losses = t[t > 0].sum(), abs(t[t < 0].sum())
    eq = np.cumsum(np.insert(t, 0, 0.0))
    max_dd_r = float((np.maximum.accumulate(eq) - eq).max())
    summary = {
        'run_id': run_id, 'version': cfg['version'],
        'trades': int(len(t)),
        'win_rate_pct': round(float((t > 0).mean() * 100), 2),
        'profit_factor': round(float(wins / losses), 3) if losses > 0 else 999.0,
        'net_R': round(float(t.sum()), 4),
        'max_dd_R': round(max_dd_r, 4),
    }

    if out_root is not None:
        tdf.to_csv(os.path.join(out_dir, 'trades.csv'), index=False)
        summary['trades_sha256'] = hashlib.sha256(open(os.path.join(out_dir, 'trades.csv'), 'rb').read()).hexdigest()
        pd.DataFrame([summary]).to_csv(os.path.join(out_dir, 'summary.csv'), index=False)
        plt.figure(figsize=(10, 4))
        plt.plot(eq, linewidth=1.5)
        plt.title(f"Equity (R) — {run_id} | PF {summary['profit_factor']} | Net {summary['net_R']}R")
        plt.ylabel('Cumulative R'); plt.grid(alpha=0.3); plt.tight_layout()
        plt.savefig(os.path.join(out_dir, 'equity.png'), dpi=120); plt.close()

    return summary, tdf
