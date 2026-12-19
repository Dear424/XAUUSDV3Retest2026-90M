# XAUUSD-V3 2026 Backtest Reference Engine (M15 + Real Spread + EMA200 + CB + Blacklist)
import pandas as pd
import numpy as np

BLACKLIST_UTC = {22, 1, 9, 10, 16}

def run_full_audit(data, blacklist_utc=BLACKLIST_UTC, use_trend=True, use_cb=True, rr=2.0, N=20, extra_cost_usd=0.0):
    data = data.copy()
    data['hh'] = data['high'].rolling(N).max().shift(1)
    data['ll'] = data['low'].rolling(N).min().shift(1)
    data['ema200'] = data['close'].ewm(span=200, adjust=False).mean()
    data['hour_utc'] = data.index.hour
    
    balance = 100.0
    equity_curve = [balance]
    trades = []
    in_pos = False
    consec_losses = 0
    cooldown_bars = 0
    
    for i in range(max(N, 200) + 1, len(data)):
        row = data.iloc[i]
        prev = data.iloc[i - 1]
        spread = row['spread_avg']
        
        if in_pos:
            if pos_side == 'BUY':
                if row['low'] <= sl:
                    pnl = -1.0 - (extra_cost_usd / sl_dist)
                    trades.append({'entry_time': entry_time, 'exit_time': data.index[i], 'side': 'BUY', 'result': 'SL', 'pnl': pnl})
                    balance += pnl; equity_curve.append(balance); in_pos = False
                    consec_losses += 1
                    if use_cb and consec_losses >= 3: cooldown_bars = 16
                elif row['high'] >= tp:
                    pnl = rr - (extra_cost_usd / sl_dist)
                    trades.append({'entry_time': entry_time, 'exit_time': data.index[i], 'side': 'BUY', 'result': 'TP', 'pnl': pnl})
                    balance += pnl; equity_curve.append(balance); in_pos = False
                    consec_losses = 0
            elif pos_side == 'SELL':
                if row['high'] >= sl:
                    pnl = -1.0 - (extra_cost_usd / sl_dist)
                    trades.append({'entry_time': entry_time, 'exit_time': data.index[i], 'side': 'SELL', 'result': 'SL', 'pnl': pnl})
                    balance += pnl; equity_curve.append(balance); in_pos = False
                    consec_losses += 1
                    if use_cb and consec_losses >= 3: cooldown_bars = 16
                elif row['low'] <= tp:
                    pnl = rr - (extra_cost_usd / sl_dist)
                    trades.append({'entry_time': entry_time, 'exit_time': data.index[i], 'side': 'SELL', 'result': 'TP', 'pnl': pnl})
                    balance += pnl; equity_curve.append(balance); in_pos = False
                    consec_losses = 0
            continue
        
        if cooldown_bars > 0:
            cooldown_bars -= 1; continue
        if spread > 1.50:
            continue
        if int(row['hour_utc']) in blacklist_utc:
            continue
            
        sl_dist = max(prev['high'] - prev['low'], 2.5)
        buy_sig = (prev['close'] > prev['hh']) and (not use_trend or prev['close'] > prev['ema200'])
        sell_sig = (prev['close'] < prev['ll']) and (not use_trend or prev['close'] < prev['ema200'])
        
        if buy_sig:
            in_pos, pos_side, entry_time = True, 'BUY', data.index[i]
            entry = row['open'] + (spread / 2)
            sl, tp = entry - sl_dist, entry + (sl_dist * rr)
        elif sell_sig:
            in_pos, pos_side, entry_time = True, 'SELL', data.index[i]
            entry = row['open'] - (spread / 2)
            sl, tp = entry + sl_dist, entry - (sl_dist * rr)
            
    return pd.DataFrame(trades), equity_curve
