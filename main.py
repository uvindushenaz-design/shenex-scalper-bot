"""
====================================================================================================
                        SHENEX FLOW SCALPER PRO - VIP TRADING BOT (v4.0)
               100% Exact Synchronization with TradingView 'Shenex Flow Scalper PRO'
               ---------------------------------------------------------------------
               • Strategy: EMA 7/21 Cloud • 50 EMA Macro Trend Lock (Zero Counter-Trend)
               • Anti-Fakeout: Break of Structure (BOS) • Tangled Ribbon Anti-Chop
               • Smart Money: Fair Value Gap (FVG) Retests • Liquidity Sweeps (BSL/SSL)
               • Order Flow: Volume Delta Surge
               • Execution: 1 Sniper Entry Per Trend Wave • 8-Bar Cooldown
               • Targets: Dynamic ATR SL • TP1 (1:1.5 RR) • TP2 (1:2.5 RR) • TP3 (1:3.5 RR)
               • Live Management: Auto-alerts for TP1 Hit (Move to BE), TP2 Hit, TP3 Hit, SL Hit
====================================================================================================
"""

import os
import sys
import time
import json
import math
import datetime
import requests

CONFIG_FILE = "shenex_config.json"

DEFAULT_CONFIG = {
    "bot_token": "8731655819:AAHlaeqEdPerKFF3DikMN4mptdEnnbbIkCQ",
    "chat_id": "-1004444243332",
    "personal_chat_id": "7859791756",
    "symbol": "XAUUSD",
    "interval": "5m",
    "ema_fast": 7,
    "ema_slow": 21,
    "ema_base": 50,
    "use_trend_filter": True,
    "min_body_percent": 45.0,
    "delta_surge_mult": 1.1,
    "bos_lookback": 8,
    "require_bos": True,
    "use_fvg_retest": True,
    "fvg_min_atr_mult": 0.25,
    "use_sweep_signals": True,
    "sweep_piv_len": 5,
    "sweep_min_wick": 30.0,
    "single_wave_entry": True,
    "cooldown_bars": 8,
    "sl_atr_mult": 1.5,
    "tp1_rr": 1.5,
    "tp2_rr": 2.5,
    "tp3_rr": 3.5,
    "session_start": "05:00",
    "session_end": "23:00",
    "session_tz_offset_hours": 5.5  # Sri Lanka / UTC+5:30
}

def load_config():
    cfg = DEFAULT_CONFIG.copy()
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
                for k, v in user_cfg.items():
                    cfg[k] = v
        except Exception as e:
            print(f"[WARN] Failed to read {CONFIG_FILE}: {e}")
    return cfg

def save_config(cfg):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=4)
    except Exception as e:
        print(f"[ERROR] Could not save config: {e}")

def send_telegram(token, chat_ids, message):
    if not token or not chat_ids:
        return
    if isinstance(chat_ids, (str, int)):
        chat_ids = [chat_ids]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for cid in chat_ids:
        payload = {
            "chat_id": cid,
            "text": message,
            "parse_mode": "HTML"
        }
        try:
            requests.post(url, json=payload, timeout=8)
        except Exception as e:
            print(f"[ERROR] Failed to send Telegram alert to {cid}: {e}", flush=True)

def calc_ema(values, length):
    if len(values) < length:
        return values[:]
    k = 2.0 / (length + 1)
    ema = [values[0]]
    for v in values[1:]:
        ema.append(v * k + ema[-1] * (1.0 - k))
    return ema

def calc_atr(highs, lows, closes, length=14):
    trs = []
    for i in range(len(closes)):
        if i == 0:
            trs.append(highs[i] - lows[i])
        else:
            tr = max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
            trs.append(tr)
    return calc_ema(trs, length)

def is_time_allowed(timestamp_ms, start_str="05:00", end_str="23:00", tz_offset_hours=5.5):
    utc_dt = datetime.datetime.fromtimestamp(timestamp_ms / 1000, datetime.timezone.utc)
    local_dt = utc_dt + datetime.timedelta(hours=tz_offset_hours)
    t_str = local_dt.strftime("%H:%M")
    return start_str <= t_str <= end_str, t_str

def fetch_spot_gold_price():
    """Fetch live Forex Spot Gold (OANDA:XAUUSD) price for basis calibration."""
    try:
        res = requests.post(
            "https://scanner.tradingview.com/cfd/scan",
            json={"symbols": {"tickers": ["OANDA:XAUUSD"]}, "columns": ["close"]},
            timeout=5
        )
        if res.status_code == 200:
            items = res.json().get("data", [])
            if items and items[0].get("d") and items[0]["d"][0]:
                return float(items[0]["d"][0])
    except Exception:
        pass

    try:
        res = requests.get(
            "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD",
            timeout=5
        )
        if res.status_code == 200:
            quotes = res.json()
            if quotes and quotes[0].get("spreadProfilePrices"):
                p = quotes[0]["spreadProfilePrices"][0]
                return (float(p["bid"]) + float(p["ask"])) / 2.0
    except Exception:
        pass

    return None

def _parse_binance_klines(data):
    return [{
        "time": int(c[0]),
        "open": float(c[1]),
        "high": float(c[2]),
        "low": float(c[3]),
        "close": float(c[4]),
        "volume": float(c[5]),
        "close_time": int(c[6])
    } for c in data]

def _calibrate_to_spot_gold(candles):
    """Shift OHLC prices to match live OANDA:XAUUSD spot price while preserving bar structure."""
    if not candles:
        return candles
    spot_price = fetch_spot_gold_price()
    if spot_price is None:
        return candles
    offset = spot_price - candles[-1]["close"]
    if abs(offset) >= 25.0:
        return candles
    for c in candles:
        c["open"] += offset
        c["high"] += offset
        c["low"] += offset
        c["close"] += offset
    return candles

def fetch_candles(symbol="XAUUSD", interval="5m", limit=250):
    """
    Fetches live 5m candles for Gold (XAUUSD) calibrated to OANDA:XAUUSD spot price.
    Uses Bybit XAUUSDT as primary bar source, falling back to Binance Futures XAUUSDT
    or Binance Spot PAXGUSDT if needed.
    """
    sym_upper = symbol.upper()
    candles = []

    # 1. Primary: Bybit XAUUSDT
    try:
        bybit_interval = interval.replace("m", "").replace("M", "")
        interval_ms = int(bybit_interval) * 60 * 1000
        bybit_sym = "XAUUSDT" if ("XAU" in sym_upper or "GOLD" in sym_upper) else sym_upper
        url_bybit = f"https://api.bybit.com/v5/market/kline?category=linear&symbol={bybit_sym}&interval={bybit_interval}&limit={limit}"
        res = requests.get(url_bybit, timeout=8)
        if res.status_code == 200:
            raw_candles = res.json().get("result", {}).get("list", [])
            if raw_candles and len(raw_candles) >= 30:
                raw_candles.reverse()  # Bybit returns newest first
                candles = [{
                    "time": int(c[0]),
                    "open": float(c[1]),
                    "high": float(c[2]),
                    "low": float(c[3]),
                    "close": float(c[4]),
                    "volume": float(c[5]),
                    "close_time": int(c[0]) + interval_ms - 1
                } for c in raw_candles]
    except Exception as e:
        print(f"[WARN] Bybit feed error: {e}. Trying fallback...", flush=True)

    # 2. Fallback 1: Binance Futures XAUUSDT
    if not candles:
        try:
            binance_sym = "XAUUSDT" if ("XAU" in sym_upper or "GOLD" in sym_upper) else sym_upper
            url_binance = f"https://fapi.binance.com/fapi/v1/klines?symbol={binance_sym}&interval={interval}&limit={limit}"
            res = requests.get(url_binance, timeout=8)
            if res.status_code == 200:
                data = res.json()
                if isinstance(data, list) and len(data) >= 30:
                    candles = _parse_binance_klines(data)
        except Exception as e:
            print(f"[WARN] Binance Futures error: {e}. Trying fallback...", flush=True)

    # 3. Fallback 2: Binance Spot (PAXGUSDT backup)
    if not candles:
        try:
            url_spot = f"https://api.binance.com/api/v3/klines?symbol=PAXGUSDT&interval={interval}&limit={limit}"
            res = requests.get(url_spot, timeout=8)
            if res.status_code == 200:
                data = res.json()
                if isinstance(data, list) and len(data) >= 30:
                    candles = _parse_binance_klines(data)
        except Exception as e:
            print(f"[ERROR] All market feeds failed: {e}", flush=True)

    return _calibrate_to_spot_gold(candles)

def evaluate_market_bar(candles, cfg):
    """
    Evaluates historical or realtime candle series according to exact Shenex Pine Script logic.
    Returns: (signal_type, price_data, debug_info)
    signal_type: 'BUY', 'SELL', or None
    """
    if len(candles) < 60:
        return None, {}, {}

    opens   = [c["open"] for c in candles]
    highs   = [c["high"] for c in candles]
    lows    = [c["low"] for c in candles]
    closes  = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]

    # Current bar
    c_open  = opens[-1]
    c_high  = highs[-1]
    c_low   = lows[-1]
    c_close = closes[-1]
    c_vol   = volumes[-1]
    c_time  = candles[-1]["time"]

    # 1. EMAs
    ema7  = calc_ema(closes, cfg["ema_fast"])
    ema21 = calc_ema(closes, cfg["ema_slow"])
    ema50 = calc_ema(closes, cfg["ema_base"])
    atr14 = calc_atr(highs, lows, closes, 14)

    is_bull_cloud = ema7[-1] > ema21[-1]
    is_bear_cloud = ema7[-1] < ema21[-1]

    # Strict Trend Regimes:
    # In Bull Regime (EMA 21 >= EMA 50 & close > EMA 50), SELLS ARE 100% FORBIDDEN.
    is_bull_regime = not cfg["use_trend_filter"] or ((c_close > ema50[-1]) and (ema21[-1] >= ema50[-1]))
    # In Bear Regime (EMA 21 <= EMA 50 & close < EMA 50), BUYS ARE 100% FORBIDDEN.
    is_bear_regime = not cfg["use_trend_filter"] or ((c_close < ema50[-1]) and (ema21[-1] <= ema50[-1]))

    # Anti-Chop: Tangled Ribbon
    ribbon_spread = abs(ema7[-1] - ema21[-1])
    is_ribbon_tangled = ribbon_spread < (atr14[-1] * 0.12)

    # 2. Candle Quality & Order Flow Delta Surge
    candle_range = max(c_high - c_low, 0.01)
    candle_body  = abs(c_close - c_open)
    is_strong_body = (candle_body / candle_range) * 100.0 >= cfg["min_body_percent"]

    raw_deltas = []
    for i in range(len(candles)):
        cr = max(highs[i] - lows[i], 0.01)
        bv = volumes[i] * ((closes[i] - lows[i]) / cr)
        sv = volumes[i] * ((highs[i] - closes[i]) / cr)
        raw_deltas.append(bv - sv)

    vol_delta = raw_deltas[-1]
    prev_delta = raw_deltas[-2] if len(raw_deltas) >= 2 else 0.0
    abs_deltas = [abs(d) for d in raw_deltas]
    avg_delta = sum(abs_deltas[-14:]) / 14.0 if len(abs_deltas) >= 14 else 1.0
    is_flow_surge = abs(vol_delta) >= (avg_delta * cfg["delta_surge_mult"])
    buy_flow_valid  = vol_delta > 0 and (is_flow_surge or vol_delta > prev_delta)
    sell_flow_valid = vol_delta < 0 and (is_flow_surge or vol_delta < prev_delta)

    # 3. Break of Structure (BOS)
    lookback = cfg["bos_lookback"]
    prev_structure_high = max(highs[-lookback-1:-1])
    prev_structure_low  = min(lows[-lookback-1:-1])
    prev_structure_high_prev = max(highs[-lookback-2:-2])
    prev_structure_low_prev  = min(lows[-lookback-2:-2])

    is_bull_regime_prev = not cfg["use_trend_filter"] or ((closes[-2] > ema50[-2]) and (ema21[-2] >= ema50[-2]))
    is_bear_regime_prev = not cfg["use_trend_filter"] or ((closes[-2] < ema50[-2]) and (ema21[-2] <= ema50[-2]))

    # 4. Fair Value Gap (FVG) Retests
    fvg_min_gap = atr14[-1] * cfg["fvg_min_atr_mult"]
    fvg_retest_buy = False
    fvg_retest_sell = False
    # Check last 10 bars for active FVGs
    for idx in range(max(2, len(candles)-10), len(candles)-1):
        # Bullish FVG
        if lows[idx] > highs[idx-2] and (lows[idx] - highs[idx-2]) >= fvg_min_gap:
            fvg_top = lows[idx]
            fvg_bot = highs[idx-2]
            if c_low <= fvg_top and c_close >= fvg_bot and c_close > c_open:
                fvg_retest_buy = True
        # Bearish FVG
        if highs[idx] < lows[idx-2] and (lows[idx-2] - highs[idx]) >= fvg_min_gap:
            fvg_top = lows[idx-2]
            fvg_bot = highs[idx]
            if c_high >= fvg_bot and c_close <= fvg_top and c_close < c_open:
                fvg_retest_sell = True

    # 5. Liquidity Sweeps (Pivot BSL / SSL)
    p_len = cfg["sweep_piv_len"]
    swept_buy_side = False
    swept_sell_side = False
    upper_wick = c_high - max(c_open, c_close)
    lower_wick = min(c_open, c_close) - c_low
    upper_wick_pct = (upper_wick / candle_range) * 100.0
    lower_wick_pct = (lower_wick / candle_range) * 100.0

    # Find recent swing pivot
    if len(candles) > p_len * 2 + 2:
        for p_idx in range(len(candles) - p_len - 1, len(candles) - 15, -1):
            is_pivot_h = all(highs[p_idx] >= highs[p_idx-k] for k in range(1, p_len+1)) and all(highs[p_idx] >= highs[p_idx+k] for k in range(1, p_len+1))
            is_pivot_l = all(lows[p_idx] <= lows[p_idx-k] for k in range(1, p_len+1)) and all(lows[p_idx] <= lows[p_idx+k] for k in range(1, p_len+1))
            if is_pivot_h and c_high > highs[p_idx] and c_close < highs[p_idx] and upper_wick_pct >= cfg["sweep_min_wick"]:
                swept_buy_side = True
            if is_pivot_l and c_low < lows[p_idx] and c_close > lows[p_idx] and lower_wick_pct >= cfg["sweep_min_wick"]:
                swept_sell_side = True

    sweep_buy  = cfg["use_sweep_signals"] and swept_sell_side and is_bull_regime and (c_close > c_open) and buy_flow_valid
    sweep_sell = cfg["use_sweep_signals"] and swept_buy_side  and is_bear_regime and (c_close < c_open) and sell_flow_valid

    # 6. Signal Triggers
    ema21_cross_up_50   = ema21[-2] <= ema50[-2] and ema21[-1] > ema50[-1]
    ema21_cross_down_50 = ema21[-2] >= ema50[-2] and ema21[-1] < ema50[-1]
    trend_breakout_up   = ((closes[-2] <= ema50[-2] and c_close > ema50[-1]) or (ema21_cross_up_50 and is_bull_regime)) and is_bull_cloud
    trend_breakout_down = ((closes[-2] >= ema50[-2] and c_close < ema50[-1]) or (ema21_cross_down_50 and is_bear_regime)) and is_bear_cloud

    trend_cross_up   = (ema7[-2] <= ema21[-2] and ema7[-1] > ema21[-1]) and is_bull_regime and not is_ribbon_tangled
    trend_cross_down = (ema7[-2] >= ema21[-2] and ema7[-1] < ema21[-1]) and is_bear_regime and not is_ribbon_tangled

    bos_break_up   = (c_close > prev_structure_high) and (closes[-2] <= prev_structure_high_prev or not is_bull_regime_prev) and is_bull_regime and is_bull_cloud
    bos_break_down = (c_close < prev_structure_low)  and (closes[-2] >= prev_structure_low_prev  or not is_bear_regime_prev) and is_bear_regime and is_bear_cloud

    fvg_entry_up   = cfg["use_fvg_retest"] and fvg_retest_buy  and is_bull_regime
    fvg_entry_down = cfg["use_fvg_retest"] and fvg_retest_sell and is_bear_regime

    sweep_entry_up   = sweep_buy
    sweep_entry_down = sweep_sell

    buy_event  = trend_breakout_up   or trend_cross_up   or (cfg["require_bos"] and bos_break_up)   or fvg_entry_up   or sweep_entry_up
    sell_event = trend_breakout_down or trend_cross_down or (cfg["require_bos"] and bos_break_down) or fvg_entry_down or sweep_entry_down

    buy_reason = "BOS" if bos_break_up else "FVG" if fvg_entry_up else "SWEEP" if sweep_entry_up else "BREAK" if trend_breakout_up else "TREND"
    sell_reason = "BOS" if bos_break_down else "FVG" if fvg_entry_down else "SWEEP" if sweep_entry_down else "BREAK" if trend_breakout_down else "TREND"

    raw_buy_trigger  = buy_event  and is_strong_body and buy_flow_valid  and is_bull_regime and not is_bear_regime and (c_close > c_open)
    raw_sell_trigger = sell_event and is_strong_body and sell_flow_valid and is_bear_regime and not is_bull_regime and (c_close < c_open)

    # Time Filter
    time_allowed, local_time_str = is_time_allowed(c_time, cfg["session_start"], cfg["session_end"], cfg["session_tz_offset_hours"])

    # Calculate Targets
    sl_dist = max(atr14[-1] * cfg["sl_atr_mult"], 0.50)

    buy_sl   = c_low - sl_dist
    buy_risk = abs(c_close - buy_sl)
    buy_tp1  = c_close + (buy_risk * cfg["tp1_rr"])
    buy_tp2  = c_close + (buy_risk * cfg["tp2_rr"])
    buy_tp3  = c_close + (buy_risk * cfg["tp3_rr"])

    sell_sl   = c_high + sl_dist
    sell_risk = abs(c_close - sell_sl)
    sell_tp1  = c_close - (sell_risk * cfg["tp1_rr"])
    sell_tp2  = c_close - (sell_risk * cfg["tp2_rr"])
    sell_tp3  = c_close - (sell_risk * cfg["tp3_rr"])

    debug_info = {
        "time_str": local_time_str,
        "time_allowed": time_allowed,
        "is_bull_regime": is_bull_regime,
        "is_bear_regime": is_bear_regime,
        "ema7": ema7[-1],
        "ema21": ema21[-1],
        "ema50": ema50[-1],
        "atr14": atr14[-1],
        "c_close": c_close
    }

    if raw_buy_trigger and time_allowed:
        return "BUY", {
            "entry": c_close,
            "sl": buy_sl,
            "tp1": buy_tp1,
            "tp2": buy_tp2,
            "tp3": buy_tp3,
            "risk": buy_risk,
            "reason": buy_reason,
            "trend": "Bullish Cloud"
        }, debug_info

    if raw_sell_trigger and time_allowed:
        return "SELL", {
            "entry": c_close,
            "sl": sell_sl,
            "tp1": sell_tp1,
            "tp2": sell_tp2,
            "tp3": sell_tp3,
            "risk": sell_risk,
            "reason": sell_reason,
            "trend": "Bearish Cloud"
        }, debug_info

    return None, {}, debug_info

def build_signal_message(action, data, cfg):
    symbol = "Gold (XAUUSD)"
    timeframe = cfg.get("interval", "5m")
    fmt = "{:.2f}"

    if action == "BUY":
        return (
            "🚀 <b>SHENEX VIP BUY SIGNAL</b> 🚀\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>Asset:</b> {symbol} ({timeframe})\n"
            "🎯 <b>Action:</b> BUY NOW 🟢\n"
            f"💵 <b>Entry:</b> {fmt.format(data['entry'])}\n"
            f"🛑 <b>Stop Loss:</b> {fmt.format(data['sl'])}\n"
            f"🎯 <b>TP1 ({cfg['tp1_rr']} RR):</b> {fmt.format(data['tp1'])}\n"
            f"🎯 <b>TP2 ({cfg['tp2_rr']} RR):</b> {fmt.format(data['tp2'])}\n"
            f"🎯 <b>TP3 ({cfg['tp3_rr']} RR):</b> {fmt.format(data['tp3'])}\n"
            f"⚡ <b>Reason:</b> [{data['reason']}]\n"
            f"🔒 <b>Trend:</b> {data['trend']}\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💡 <i>Move SL to Breakeven after TP1 hit!</i>"
        )
    else:
        return (
            "🚨 <b>SHENEX VIP SELL SIGNAL</b> 🚨\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>Asset:</b> {symbol} ({timeframe})\n"
            "🎯 <b>Action:</b> SELL NOW 🔴\n"
            f"💵 <b>Entry:</b> {fmt.format(data['entry'])}\n"
            f"🛑 <b>Stop Loss:</b> {fmt.format(data['sl'])}\n"
            f"🎯 <b>TP1 ({cfg['tp1_rr']} RR):</b> {fmt.format(data['tp1'])}\n"
            f"🎯 <b>TP2 ({cfg['tp2_rr']} RR):</b> {fmt.format(data['tp2'])}\n"
            f"🎯 <b>TP3 ({cfg['tp3_rr']} RR):</b> {fmt.format(data['tp3'])}\n"
            f"⚡ <b>Reason:</b> [{data['reason']}]\n"
            f"🔒 <b>Trend:</b> {data['trend']}\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💡 <i>Move SL to Breakeven after TP1 hit!</i>"
        )

def main():
    print("=" * 80)
    print("        SHENEX FLOW SCALPER PRO - VIP TRADING BOT (v4.0)        ")
    print("         100% Synced with TradingView PRO Script Engine          ")
    print("=" * 80)

    cfg = load_config()
    token = cfg.get("bot_token")
    channel_id = cfg.get("chat_id")
    personal_id = cfg.get("personal_chat_id")

    target_chats = []
    if channel_id:
        target_chats.append(channel_id)
    if personal_id and personal_id != channel_id:
        target_chats.append(personal_id)

    print(f"[CONFIG] Symbol: {cfg['symbol']} | Interval: {cfg['interval']}")
    print(f"[CONFIG] Targets: TP1={cfg['tp1_rr']}R | TP2={cfg['tp2_rr']}R | TP3={cfg['tp3_rr']}R | SL={cfg['sl_atr_mult']} ATR")
    print(f"[CONFIG] Session Hours: {cfg['session_start']} - {cfg['session_end']} (UTC+5:30)")
    print(f"[TARGETS] VIP Channel: {channel_id} | Personal: {personal_id}")

    # Synchronize with recent history
    print("\n[SYNC] Synchronizing with live market bars...", flush=True)
    candles = []
    while not candles:
        candles = fetch_candles(cfg["symbol"], cfg["interval"], limit=250)
        if not candles:
            print("[ERROR] Cannot reach market data feed (check internet/DNS). Retrying in 10s...", flush=True)
            time.sleep(10)

    # Track Active Wave & Open Trade
    last_signal_state = 0   # 1 = Bull wave, -1 = Bear wave
    last_signal_bar_idx = -100
    active_trade = None     # Holds open trade info for TP/SL tracking
    bar_index = 0

    # Backfill history to find wave state
    for i in range(max(60, len(candles) - 100), len(candles) - 1):
        bar_index += 1
        sub_candles = candles[:i+1]
        sig_type, sig_data, _ = evaluate_market_bar(sub_candles, cfg)
        if sig_type == "BUY" and last_signal_state != 1:
            last_signal_state = 1
            last_signal_bar_idx = bar_index
        elif sig_type == "SELL" and last_signal_state != -1:
            last_signal_state = -1
            last_signal_bar_idx = bar_index

    wave_desc = "BULL WAVE (BUY active)" if last_signal_state == 1 else "BEAR WAVE (SELL active)" if last_signal_state == -1 else "NEUTRAL"
    print(f"[SYNC COMPLETE] Active Wave State: {wave_desc}", flush=True)

    startup_msg = (
        "🚀 <b>SHENEX FLOW SCALPER PRO v4.0 ACTIVE!</b> 🚀\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>Asset:</b> Gold (XAUUSD) ({cfg['interval']})\n"
        f"🏛️ <b>Trading Session:</b> {cfg['session_start']} - {cfg['session_end']} (SL Time 🇱🇰)\n"
        f"🎯 <b>Target Strategy:</b> TP1 ({cfg['tp1_rr']} RR) • TP2 ({cfg['tp2_rr']} RR) • TP3 ({cfg['tp3_rr']} RR)\n"
        f"🛑 <b>Stop Loss:</b> Dynamic ATR ({cfg['sl_atr_mult']} Multiplier)\n"
        "💎 <b>Confirmations:</b> EMA 7/21 Cloud • 50 EMA Macro Lock • BOS • FVG & Sweeps\n"
        "🤖 <b>Status:</b> 24/7 Live Scanner Synced with TradingView PRO\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "👑 <i>Prepared for Pure Sniper Signals!</i>"
    )
    send_telegram(token, target_chats, startup_msg)
    print("\n[ACTIVE] Live scanner monitoring market 24/7. Press Ctrl+C to stop.\n", flush=True)

    last_closed_time = 0

    while True:
        try:
            candles = fetch_candles(cfg["symbol"], cfg["interval"], limit=250)
            if not candles or len(candles) < 60:
                time.sleep(5)
                continue

            current_candle = candles[-1]
            last_finished_candle = candles[-2]
            current_closed_time = last_finished_candle["time"]
            live_price = current_candle["close"]

            # -------------------------------------------------------------
            # 1. LIVE TRADE MANAGEMENT (TP1, TP2, TP3, SL TRACKING)
            # -------------------------------------------------------------
            if active_trade:
                t_dir = active_trade["direction"]
                t_entry = active_trade["entry"]
                t_sl = active_trade["sl"]
                t_tp1 = active_trade["tp1"]
                t_tp2 = active_trade["tp2"]
                t_tp3 = active_trade["tp3"]

                # High/Low of current active candle
                c_h = current_candle["high"]
                c_l = current_candle["low"]

                if t_dir == 1: # BUY Trade
                    # Check TP1
                    if c_h >= t_tp1 and not active_trade.get("tp1_hit"):
                        active_trade["tp1_hit"] = True
                        tp1_msg = (
                            "🎯 <b>SHENEX VIP: TP1 HIT! (+1.5 RR)</b> 🟢\n"
                            "━━━━━━━━━━━━━━━━━━\n"
                            f"📊 <b>Asset:</b> Gold (M5)\n"
                            f"💵 <b>Price Reached:</b> {live_price:.2f}\n"
                            f"💰 <b>Secure:</b> Lock partial profit now!\n"
                            f"🛡️ <b>Action:</b> Move Stop Loss to Entry ({t_entry:.2f}) for Risk-Free Trade!\n"
                            "━━━━━━━━━━━━━━━━━━"
                        )
                        send_telegram(token, target_chats, tp1_msg)
                        print(f"[TRADE UPDATE] BUY TP1 Hit at {live_price:.2f}!", flush=True)

                    # Check TP2
                    if c_h >= t_tp2 and not active_trade.get("tp2_hit"):
                        active_trade["tp2_hit"] = True
                        tp2_msg = (
                            "🔥 <b>SHENEX VIP: TP2 HIT! (+2.5 RR)</b> 🟢\n"
                            "━━━━━━━━━━━━━━━━━━\n"
                            f"📊 <b>Asset:</b> Gold (M5)\n"
                            f"💵 <b>Price Reached:</b> {live_price:.2f}\n"
                            "💰 <b>Super Profits Locked! Trail SL to TP1.</b>\n"
                            "━━━━━━━━━━━━━━━━━━"
                        )
                        send_telegram(token, target_chats, tp2_msg)
                        print(f"[TRADE UPDATE] BUY TP2 Hit at {live_price:.2f}!", flush=True)

                    # Check TP3
                    if c_h >= t_tp3:
                        tp3_msg = (
                            "🏆 <b>SHENEX VIP: TP3 FULL TARGET HIT! (+3.5 RR)</b> 🟢\n"
                            "━━━━━━━━━━━━━━━━━━\n"
                            f"📊 <b>Asset:</b> Gold (M5)\n"
                            f"💵 <b>Price Reached:</b> {live_price:.2f}\n"
                            "👑 <b>Full Target Achieved! Trade Closed with Massive Win!</b>\n"
                            "━━━━━━━━━━━━━━━━━━"
                        )
                        send_telegram(token, target_chats, tp3_msg)
                        print(f"[TRADE UPDATE] BUY TP3 Full Target Smashed at {live_price:.2f}!", flush=True)
                        active_trade = None

                    # Check SL
                    elif c_l <= t_sl:
                        sl_msg = (
                            "🛑 <b>SHENEX VIP: STOP LOSS HIT</b> 🔴\n"
                            "━━━━━━━━━━━━━━━━━━\n"
                            f"📊 <b>Asset:</b> Gold (M5)\n"
                            f"🛑 <b>Exit Price:</b> {t_sl:.2f}\n"
                            "📉 <i>Risk strictly contained. Wait for the next high-conviction sniper entry.</i>\n"
                            "━━━━━━━━━━━━━━━━━━"
                        )
                        send_telegram(token, target_chats, sl_msg)
                        print(f"[TRADE UPDATE] BUY SL Hit at {t_sl:.2f}.", flush=True)
                        active_trade = None
                        last_signal_state = 0

                elif t_dir == -1: # SELL Trade
                    # Check TP1
                    if c_l <= t_tp1 and not active_trade.get("tp1_hit"):
                        active_trade["tp1_hit"] = True
                        tp1_msg = (
                            "🎯 <b>SHENEX VIP: TP1 HIT! (+1.5 RR)</b> 🔴\n"
                            "━━━━━━━━━━━━━━━━━━\n"
                            f"📊 <b>Asset:</b> Gold (M5)\n"
                            f"💵 <b>Price Reached:</b> {live_price:.2f}\n"
                            f"💰 <b>Secure:</b> Lock partial profit now!\n"
                            f"🛡️ <b>Action:</b> Move Stop Loss to Entry ({t_entry:.2f}) for Risk-Free Trade!\n"
                            "━━━━━━━━━━━━━━━━━━"
                        )
                        send_telegram(token, target_chats, tp1_msg)
                        print(f"[TRADE UPDATE] SELL TP1 Hit at {live_price:.2f}!", flush=True)

                    # Check TP2
                    if c_l <= t_tp2 and not active_trade.get("tp2_hit"):
                        active_trade["tp2_hit"] = True
                        tp2_msg = (
                            "🔥 <b>SHENEX VIP: TP2 HIT! (+2.5 RR)</b> 🔴\n"
                            "━━━━━━━━━━━━━━━━━━\n"
                            f"📊 <b>Asset:</b> Gold (M5)\n"
                            f"💵 <b>Price Reached:</b> {live_price:.2f}\n"
                            "💰 <b>Super Profits Locked! Trail SL to TP1.</b>\n"
                            "━━━━━━━━━━━━━━━━━━"
                        )
                        send_telegram(token, target_chats, tp2_msg)
                        print(f"[TRADE UPDATE] SELL TP2 Hit at {live_price:.2f}!", flush=True)

                    # Check TP3
                    if c_l <= t_tp3:
                        tp3_msg = (
                            "🏆 <b>SHENEX VIP: TP3 FULL TARGET HIT! (+3.5 RR)</b> 🔴\n"
                            "━━━━━━━━━━━━━━━━━━\n"
                            f"📊 <b>Asset:</b> Gold (M5)\n"
                            f"💵 <b>Price Reached:</b> {live_price:.2f}\n"
                            "👑 <b>Full Target Achieved! Trade Closed with Massive Win!</b>\n"
                            "━━━━━━━━━━━━━━━━━━"
                        )
                        send_telegram(token, target_chats, tp3_msg)
                        print(f"[TRADE UPDATE] SELL TP3 Full Target Smashed at {live_price:.2f}!", flush=True)
                        active_trade = None

                    # Check SL
                    elif c_h >= t_sl:
                        sl_msg = (
                            "🛑 <b>SHENEX VIP: STOP LOSS HIT</b> 🔴\n"
                            "━━━━━━━━━━━━━━━━━━\n"
                            f"📊 <b>Asset:</b> Gold (M5)\n"
                            f"🛑 <b>Exit Price:</b> {t_sl:.2f}\n"
                            "📉 <i>Risk strictly contained. Wait for the next high-conviction sniper entry.</i>\n"
                            "━━━━━━━━━━━━━━━━━━"
                        )
                        send_telegram(token, target_chats, sl_msg)
                        print(f"[TRADE UPDATE] SELL SL Hit at {t_sl:.2f}.", flush=True)
                        active_trade = None
                        last_signal_state = 0

            # -------------------------------------------------------------
            # 2. NEW BAR SIGNAL EVALUATION (Fires only on Bar Close)
            # -------------------------------------------------------------
            if current_closed_time != last_closed_time:
                last_closed_time = current_closed_time
                bar_index += 1

                # Evaluate closed candles (up to last finished candle)
                eval_candles = candles[:-1]
                sig_type, sig_data, dbg = evaluate_market_bar(eval_candles, cfg)

                now_str = dbg.get("time_str", "N/A")
                p_close = dbg.get("c_close", live_price)
                trend_str = "BULL" if dbg.get("is_bull_regime") else "BEAR" if dbg.get("is_bear_regime") else "NEUTRAL"
                print(f"[{now_str}] Bar Closed @ {p_close:.2f} | Regime: {trend_str} | Active Trade: {active_trade is not None}", flush=True)

                cooldown_passed = (bar_index - last_signal_bar_idx >= cfg["cooldown_bars"])

                if sig_type == "BUY":
                    can_buy = (not cfg["single_wave_entry"] or last_signal_state != 1) and cooldown_passed and (active_trade is None)
                    if can_buy:
                        last_signal_state = 1
                        last_signal_bar_idx = bar_index
                        active_trade = {
                            "direction": 1,
                            "entry": sig_data["entry"],
                            "sl": sig_data["sl"],
                            "tp1": sig_data["tp1"],
                            "tp2": sig_data["tp2"],
                            "tp3": sig_data["tp3"],
                            "tp1_hit": False,
                            "tp2_hit": False
                        }
                        sig_msg = build_signal_message("BUY", sig_data, cfg)
                        send_telegram(token, target_chats, sig_msg)
                        print(f"\n>>> [SIGNAL FIRED] BUY @ {sig_data['entry']:.2f} | SL: {sig_data['sl']:.2f} | TP1: {sig_data['tp1']:.2f} | TP2: {sig_data['tp2']:.2f} | TP3: {sig_data['tp3']:.2f} <<<\n", flush=True)

                elif sig_type == "SELL":
                    can_sell = (not cfg["single_wave_entry"] or last_signal_state != -1) and cooldown_passed and (active_trade is None)
                    if can_sell:
                        last_signal_state = -1
                        last_signal_bar_idx = bar_index
                        active_trade = {
                            "direction": -1,
                            "entry": sig_data["entry"],
                            "sl": sig_data["sl"],
                            "tp1": sig_data["tp1"],
                            "tp2": sig_data["tp2"],
                            "tp3": sig_data["tp3"],
                            "tp1_hit": False,
                            "tp2_hit": False
                        }
                        sig_msg = build_signal_message("SELL", sig_data, cfg)
                        send_telegram(token, target_chats, sig_msg)
                        print(f"\n>>> [SIGNAL FIRED] SELL @ {sig_data['entry']:.2f} | SL: {sig_data['sl']:.2f} | TP1: {sig_data['tp1']:.2f} | TP2: {sig_data['tp2']:.2f} | TP3: {sig_data['tp3']:.2f} <<<\n", flush=True)

            time.sleep(4)

        except KeyboardInterrupt:
            print("\n[STOPPED] Bot scanner terminated by user.")
            break
        except Exception as e:
            print(f"[LOOP ERROR] {e}", flush=True)
            time.sleep(5)

if __name__ == "__main__":
    main()
