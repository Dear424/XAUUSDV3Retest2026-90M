import pandas as pd
import numpy as np

def run_continuous_trend(m1_all, tf='60min', breakout_n=20, ema_span=50, atr_period=14,
                         sl_atr_mult=1.5, chandelier_k=4.5, skip_weekdays=None,
                         spread_max=0.60, extra_cost=0.25, mode='BREAKOUT'):
    if skip_weekdays is None:
        skip_weekdays = [6]
    htf = m1_all.resample(tf, label='left', closed='left').agg({
        'open':'first', 'high':'max', 'low':'min', 'close':'last', 'spread_avg':'first'
    }).dropna()

    tr = pd.concat([
        htf['high'] - htf['low'],
        (htf['high'] - htf['close'].shift(1)).abs(),
        (htf['low'] - htf['close'].shift(1)).abs()
    ], axis=1).max(axis=1)
    htf['atr'] = tr.rolling(atr_period).mean()
    htf['ema20'] = htf['close'].ewm(span=20, adjust=False).mean()
    htf['ema50'] = htf['close'].ewm(span=ema_span, adjust=False).mean()
    htf['hh'] = htf['high'].rolling(breakout_n).max().shift(1)
    htf['ll'] = htf['low'].rolling(breakout_n).min().shift(1)
    htf = htf.dropna(subset=['atr', 'ema50', 'hh', 'll'])

    m1_bins = m1_all.index.floor(tf)
    m1_groups = {
        k: (g['open'].values, g['high'].values, g['low'].values, g['close'].values, g['spread_avg'].values, g.index)
        for k, g in m1_all.groupby(m1_bins)
    }

    op, hi, lo, cl = htf['open'].values, htf['high'].values, htf['low'].values, htf['close'].values
    sp, at = htf['spread_avg'].values, htf['atr'].values
    e20, e50, hh, ll = htf['ema20'].values, htf['ema50'].values, htf['hh'].values, htf['ll'].values
    idx = htf.index
    wds = idx.dayofweek

    trades = []
    in_pos, side, ep, sl, sl_d, peak, trough, et = False, 0, 0.0, 0.0, 1.0, 0.0, 0.0, None

    def close_trade(exit_t, exit_p, reason):
        nonlocal in_pos
        raw_r = (exit_p - ep) / sl_d if side == 1 else (ep - exit_p) / sl_d
        pnl_r = raw_r - (extra_cost / sl_d)
        trades.append({
            'entry_time': et, 'exit_time': exit_t,
            'side': 'BUY' if side == 1 else 'SELL',
            'pnl_R': round(float(pnl_r), 6), 'exit_reason': reason
        })
        in_pos = False

    def check_m1(bar_ts):
        if bar_ts not in m1_groups:
            return
        mo, mh, ml, mc, ms, mi = m1_groups[bar_ts]
        for j in range(len(mo)):
            if side == 1:
                if mo[j] <= sl:
                    close_trade(mi[j], mo[j], 'GAP_SL'); return
                elif ml[j] <= sl:
                    close_trade(mi[j], sl, 'CHANDELIER_SL'); return
            else:
                ao, ah = mo[j] + ms[j], mh[j] + ms[j]
                if ao >= sl:
                    close_trade(mi[j], ao, 'GAP_SL'); return
                elif ah >= sl:
                    close_trade(mi[j], sl, 'CHANDELIER_SL'); return

    for i in range(2, len(htf)):
        if in_pos:
            check_m1(idx[i])
            if in_pos:
                if side == 1:
                    peak = max(peak, hi[i])
                    sl = max(sl, peak - at[i] * chandelier_k)
                else:
                    trough = min(trough, lo[i])
                    sl = min(sl, trough + at[i] * chandelier_k)
            continue

        if sp[i] > spread_max or int(wds[i]) in skip_weekdays:
            continue

        sl_d = max(at[i-1] * sl_atr_mult, sp[i] * 2.0)
        if mode == 'BREAKOUT':
            if cl[i-1] > hh[i-1] and cl[i-1] > e50[i-1]:
                in_pos, side, ep, et = True, 1, op[i] + sp[i], idx[i]
                sl, peak = ep - sl_d, ep
                check_m1(idx[i])
            elif cl[i-1] < ll[i-1] and cl[i-1] < e50[i-1]:
                in_pos, side, ep, et = True, -1, op[i], idx[i]
                sl, trough = ep + sl_d, ep
                check_m1(idx[i])
        elif mode == 'PULLBACK':
            if e20[i-1] > e50[i-1] and lo[i-1] <= e20[i-1] and cl[i-1] > e20[i-1] and cl[i-1] > op[i-1]:
                in_pos, side, ep, et = True, 1, op[i] + sp[i], idx[i]
                sl, peak = ep - sl_d, ep
                check_m1(idx[i])
            elif e20[i-1] < e50[i-1] and hi[i-1] >= e20[i-1] and cl[i-1] < e20[i-1] and cl[i-1] < op[i-1]:
                in_pos, side, ep, et = True, -1, op[i], idx[i]
                sl, trough = ep + sl_d, ep
                check_m1(idx[i])

    if in_pos:
        last_p = cl[-1] if side == 1 else (cl[-1] + sp[-1])
        close_trade(idx[-1], last_p, 'EOD_MARK_TO_MARKET')

    return pd.DataFrame(trades)
