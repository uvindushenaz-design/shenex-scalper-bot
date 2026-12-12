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
import re
import sys
import time
import json
import math
import datetime
import threading
import requests

CONFIG_FILE = "shenex_config.json"
TRADES_FILE = "shenex_trades.json"

DEFAULT_CONFIG = {
    "bot_token": "8731655819:AAHlaeqEdPerKFF3DikMN4mptdEnnbbIkCQ",
    "chat_id": "",
    "free_channel_id": "-1003720028455",
    "vip_channel_id": "-1004444243332",
    "personal_chat_id": "7859791756",
    "symbol": "XAUUSD",
    "interval": "5m",
    "ema_fast": 7,
    "ema_slow": 21,
    "ema_base": 50,
    "use_trend_filter": True,
    "use_htf_filter": False,
    "max_ema21_dist_atr": 0.0,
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
    "tp2_rr": 2.0,
    "tp3_rr": 3.0,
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

def send_telegram(token, chat_ids, message, reply_markup=None):
    if not token or not chat_ids:
        return None
    if isinstance(chat_ids, (str, int)):
        chat_ids = [chat_ids]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    last_resp = None
    for cid in chat_ids:
        if not cid:
            continue
        payload = {
            "chat_id": cid,
            "text": message,
            "parse_mode": "HTML"
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            r = requests.post(url, json=payload, timeout=8)
            last_resp = r.json() if r.headers.get("content-type", "").startswith("application/json") else None
        except Exception as e:
            print(f"[ERROR] Failed to send Telegram alert to {cid}: {e}", flush=True)
    return last_resp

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

def is_time_allowed(timestamp_ms, start_str="07:00", end_str="23:00", tz_offset_hours=5.5):
    utc_dt = datetime.datetime.fromtimestamp(timestamp_ms / 1000, datetime.timezone.utc)
    wd = utc_dt.weekday()  # Mon=0 .. Sun=6
    # Forex Spot Gold is closed Fri 22:00 UTC through Sun 22:00 UTC
    if wd == 5 or (wd == 6 and utc_dt.hour < 22) or (wd == 4 and utc_dt.hour >= 22):
        local_dt = utc_dt + datetime.timedelta(hours=tz_offset_hours)
        return False, local_dt.strftime("%H:%M")
    local_dt = utc_dt + datetime.timedelta(hours=tz_offset_hours)
    t_str = local_dt.strftime("%H:%M")
    return start_str <= t_str <= end_str, t_str

def _get_htf_15m_bias(candles, ema_slow=21, ema_base=50):
    """Resample 5m candles to 15m and return (htf_bull, htf_bear) to block counter-trend traps."""
    buckets = {}
    for c in candles:
        b = (c["time"] // 900000) * 900000
        buckets[b] = c["close"]
    if len(buckets) < ema_base + 5:
        return True, True
    closes_15 = [buckets[k] for k in sorted(buckets)]
    ema21_15 = calc_ema(closes_15, ema_slow)
    ema50_15 = calc_ema(closes_15, ema_base)
    c15 = closes_15[-1]
    return (c15 > ema50_15[-1] and ema21_15[-1] > ema50_15[-1]), (c15 < ema50_15[-1] and ema21_15[-1] < ema50_15[-1])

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

def fetch_candles(symbol="XAUUSD", interval="5m", limit=600):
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

    # 6. Signal Triggers (Exact original Pine Script logic)
    trend_breakout_up   = (closes[-2] <= ema50[-2] and c_close > ema50[-1]) and is_bull_cloud
    trend_breakout_down = (closes[-2] >= ema50[-2] and c_close < ema50[-1]) and is_bear_cloud

    trend_cross_up   = (ema7[-2] <= ema21[-2] and ema7[-1] > ema21[-1]) and is_bull_regime and not is_ribbon_tangled
    trend_cross_down = (ema7[-2] >= ema21[-2] and ema7[-1] < ema21[-1]) and is_bear_regime and not is_ribbon_tangled

    bos_break_up   = (closes[-2] <= prev_structure_high_prev and c_close > prev_structure_high) and is_bull_regime and is_bull_cloud
    bos_break_down = (closes[-2] >= prev_structure_low_prev  and c_close < prev_structure_low)  and is_bear_regime and is_bear_cloud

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

    # Optional Anti-Trap Filters (disabled when set to False / 0)
    if cfg.get("use_htf_filter", False):
        htf_bull, htf_bear = _get_htf_15m_bias(candles, cfg["ema_slow"], cfg["ema_base"])
        raw_buy_trigger  = raw_buy_trigger and htf_bull
        raw_sell_trigger = raw_sell_trigger and htf_bear

    max_dist_atr = cfg.get("max_ema21_dist_atr", 0.0)
    if max_dist_atr and max_dist_atr > 0 and atr14[-1] > 0:
        not_overextended = abs(c_close - ema21[-1]) <= (atr14[-1] * max_dist_atr)
        raw_buy_trigger  = raw_buy_trigger and not_overextended
        raw_sell_trigger = raw_sell_trigger and not_overextended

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
    tf = cfg.get("interval", "5m").upper()
    is_buy = (action == "BUY")
    arrow = "▲" if is_buy else "▼"
    dot = "🟢" if is_buy else "🔴"
    fmt = "{:.2f}"
    return (
        f"{arrow} <b>XAUUSD | {action} ({tf})</b> {dot}\n"
        "───────────────\n"
        f"Entry  : <code>{fmt.format(data['entry'])}</code>\n"
        f"SL     : <code>{fmt.format(data['sl'])}</code>\n"
        "───────────────\n"
        f"TP 1   : <code>{fmt.format(data['tp1'])}</code> · {cfg['tp1_rr']}R\n"
        f"TP 2   : <code>{fmt.format(data['tp2'])}</code> · {cfg['tp2_rr']}R\n"
        f"TP 3   : <code>{fmt.format(data['tp3'])}</code> · {cfg['tp3_rr']}R\n"
        "───────────────\n"
        "<i>SHENEX VIP</i>"
    )

def build_trade_update_message(event, price, cfg, entry=None):
    div = "───────────────\n"
    footer = "<i>SHENEX VIP</i>"
    if event == "TP1":
        return (
            f"✓ <b>XAUUSD | TP 1 HIT (+{cfg['tp1_rr']}R)</b>\n{div}"
            f"Price  : <code>{price:.2f}</code>\n"
            f"Action : Move SL to BE (<code>{entry:.2f}</code>)\n{div}{footer}"
        )
    if event == "TP2":
        return (
            f"✓ <b>XAUUSD | TP 2 HIT (+{cfg['tp2_rr']}R)</b>\n{div}"
            f"Price  : <code>{price:.2f}</code>\n"
            f"Action : Trail SL to TP 1\n{div}{footer}"
        )
    if event == "TP3":
        return (
            f"✓ <b>XAUUSD | TP 3 FULL HIT (+{cfg['tp3_rr']}R)</b>\n{div}"
            f"Price  : <code>{price:.2f}</code>\n{div}{footer}"
        )
    return (
        f"✕ <b>XAUUSD | SL HIT</b>\n{div}"
        f"Exit   : <code>{price:.2f}</code>\n{div}{footer}"
    )

def _tg_api(token, method, payload, timeout=10):
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=timeout)
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    except Exception:
        return {}

def _channel_meta(ch_id, cfg):
    s = str(ch_id or "").strip()
    if s in ("-1003720028455", "@shenexfxfree"):
        return "FREE (@shenexfxfree)", "SHENEX FX · @shenexfxfree"
    if s == str(cfg.get("vip_channel_id", "-1004444243332")):
        return "VIP", "SHENEX VIP"
    return (s or "Channel"), "SHENEX FX"

def build_manual_signal_card(action, entry, sl, tps, cfg):
    tf = cfg.get("interval", "5m").upper()
    is_buy = (action == "BUY")
    arrow = "▲" if is_buy else "▼"
    dot = "🟢" if is_buy else "🔴"
    risk = max(abs(entry - sl), 0.01)
    _, footer = _channel_meta(cfg.get("free_channel_id"), cfg)

    tp_lines = []
    if len(tps) == 1:
        rr = round(abs(tps[0] - entry) / risk, 1)
        tp_lines.append(f"TP     : <code>{tps[0]:.2f}</code> · {rr}R")
    else:
        for idx, tp in enumerate(tps[:3], start=1):
            rr = round(abs(tp - entry) / risk, 1)
            tp_lines.append(f"TP {idx}   : <code>{tp:.2f}</code> · {rr}R")

    return (
        f"{arrow} <b>XAUUSD | {action} ({tf})</b> {dot}\n"
        "───────────────\n"
        f"Entry  : <code>{entry:.2f}</code>\n"
        f"SL     : <code>{sl:.2f}</code>\n"
        "───────────────\n"
        + "\n".join(tp_lines) + "\n"
        "───────────────\n"
        f"<i>{footer}</i>"
    )

QUICK_PANEL_KEYBOARD = {
    "keyboard": [
        [{"text": "🟢 BUY NOW"}, {"text": "🔴 SELL NOW"}],
        [{"text": "📊 Weekly Recap"}, {"text": "ℹ️ Help / Formats"}]
    ],
    "resize_keyboard": True,
    "is_persistent": True
}

LIVE_MARKET_STATE = {"price": None, "atr14": 6.0}
MANUAL_TRADES_LOCK = threading.Lock()
MANUAL_ACTIVE_TRADES = {}

def load_trades():
    if os.path.exists(TRADES_FILE):
        try:
            with open(TRADES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception as e:
            print(f"[WARN] Failed to read {TRADES_FILE}: {e}")
    return {}

def save_trades():
    try:
        with open(TRADES_FILE, "w", encoding="utf-8") as f:
            json.dump(MANUAL_ACTIVE_TRADES, f, indent=2)
    except Exception as e:
        print(f"[ERROR] Could not save {TRADES_FILE}: {e}")

def build_recap_card(period="week", target_channel=None, tz_offset_hours=5.5, cfg=None):
    now_local = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=tz_offset_hours)
    today_date = now_local.date()

    if period == "today":
        start_date = today_date
        end_date = today_date
        title = "DAILY RECAP"
        period_lbl = today_date.strftime("%b %d, %Y")
    elif period == "month":
        start_date = today_date.replace(day=1)
        end_date = today_date
        title = "MONTHLY RECAP"
        period_lbl = today_date.strftime("%B %Y")
    elif period == "all":
        start_date = datetime.date(2000, 1, 1)
        end_date = today_date
        title = "ALL-TIME RECAP"
        period_lbl = "All Recorded"
    else:
        start_date = today_date - datetime.timedelta(days=today_date.weekday())
        end_date = start_date + datetime.timedelta(days=6)
        title = "WEEKLY RECAP"
        period_lbl = f"{start_date.strftime('%b %d')} – {end_date.strftime('%b %d')}"

    with MANUAL_TRADES_LOCK:
        all_trades = list(MANUAL_ACTIVE_TRADES.values())

    filtered = []
    for t in all_trades:
        if target_channel and t.get("target_ch") != target_channel:
            continue
        try:
            d = datetime.date.fromisoformat(t.get("date", "1970-01-01"))
        except Exception:
            continue
        if start_date <= d <= end_date:
            filtered.append(t)

    filtered.sort(key=lambda x: x.get("timestamp", 0))
    total = len(filtered)
    wins = sum(1 for t in filtered if t.get("status") == "TP")
    losses = sum(1 for t in filtered if t.get("status") == "SL")
    bes = sum(1 for t in filtered if t.get("status") == "BE")
    opens = sum(1 for t in filtered if t.get("status", "OPEN") == "OPEN")
    decided = wins + losses
    win_rate = (wins / decided * 100.0) if decided > 0 else 0.0
    net_r = sum(float(t.get("hit_rr", 0.0)) for t in filtered if t.get("status") in ("TP", "SL", "BE"))

    lines = []
    for t in filtered[-12:]:
        st = t.get("status", "OPEN")
        icon = "✓" if st == "TP" else ("✕" if st == "SL" else ("🛡" if st == "BE" else "⏳"))
        try:
            d_lbl = datetime.date.fromisoformat(t["date"]).strftime("%b %d")
        except Exception:
            d_lbl = ""
        rr_val = float(t.get("hit_rr", 0.0))
        rr_str = f"{rr_val:+.1f}R" if st != "OPEN" else "OPEN"
        lines.append(f"• {icon} {d_lbl} · {t['action']} · <code>{rr_str}</code>")

    log_block = ("\n" + "\n".join(lines) + "\n───────────────") if lines else ""
    open_note = f" ({opens} Open)" if opens else ""
    be_part = f"  |  BE : {bes}" if bes else ""
    _, footer = _channel_meta(target_channel, cfg or {})

    return (
        f"◈ <b>XAUUSD | {title}</b>\n"
        "───────────────\n"
        f"Period : {period_lbl}\n"
        "───────────────\n"
        f"Trades : {total}{open_note}\n"
        f"TP Hit : {wins}  |  SL Hit : {losses}{be_part}\n"
        f"Win %  : <b>{win_rate:.1f}%</b>\n"
        "───────────────\n"
        f"Net    : <b>{net_r:+.1f}R</b>\n"
        "───────────────"
        f"{log_block}\n"
        f"<i>{footer}</i>"
    )

def format_manual_update(kind, tr, tp_idx=None, cfg=None):
    div = "───────────────\n"
    _, footer = _channel_meta(tr.get("target_ch") if isinstance(tr, dict) else None, cfg or {})
    footer = f"<i>{footer}</i>"
    risk = max(abs(tr["entry"] - tr["sl"]), 0.01)
    if kind == "tp":
        tps = tr["tps"]
        idx = (len(tps) - 1) if tp_idx is None else tp_idx
        tp_val = tps[idx]
        rr = round(abs(tp_val - tr["entry"]) / risk, 1)
        if len(tps) == 1:
            return f"✓ <b>XAUUSD | TP HIT (+{rr}R)</b>\n{div}Target : <code>{tp_val:.2f}</code>\n{div}{footer}"
        if idx == 0:
            return f"✓ <b>XAUUSD | TP 1 HIT (+{rr}R)</b>\n{div}Price  : <code>{tp_val:.2f}</code>\nAction : Move SL to BE (<code>{tr['entry']:.2f}</code>)\n{div}{footer}"
        if idx < len(tps) - 1:
            return f"✓ <b>XAUUSD | TP {idx+1} HIT (+{rr}R)</b>\n{div}Price  : <code>{tp_val:.2f}</code>\nAction : Trail SL to TP {idx}\n{div}{footer}"
        return f"✓ <b>XAUUSD | TP {idx+1} FULL HIT (+{rr}R)</b>\n{div}Target : <code>{tp_val:.2f}</code>\n{div}{footer}"
    if kind == "be":
        return f"🛡 <b>XAUUSD | MOVE SL TO BE</b>\n{div}Entry  : <code>{tr['entry']:.2f}</code>\nAction : Secure Risk-Free\n{div}{footer}"
    if kind == "be_hit":
        return f"🛡 <b>XAUUSD | CLOSED AT BE (0.0R)</b>\n{div}Exit   : <code>{tr['entry']:.2f}</code>\n{div}{footer}"
    return f"✕ <b>XAUUSD | SL HIT</b>\n{div}Exit   : <code>{tr['sl']:.2f}</code>\n{div}{footer}"

def _get_live_entry_and_atr():
    spot = fetch_spot_gold_price()
    price = spot if spot is not None else LIVE_MARKET_STATE.get("price")
    atr = LIVE_MARKET_STATE.get("atr14") or 6.0
    if price is None:
        c = fetch_candles("XAUUSD", "5m", limit=60)
        if c:
            price = c[-1]["close"]
            atrs = calc_atr([x["high"] for x in c], [x["low"] for x in c], [x["close"] for x in c], 14)
            atr = atrs[-1] if atrs else atr
    return price, atr

def parse_manual_command(text, cfg):
    """
    Supports ultra-fast shortcuts:
      - '🟢 BUY NOW' / 'b' / 's'           -> Live Entry + ATR SL + 1:3 TPs
      - 'b 8' / 's 8'                      -> Live Entry + 8pt SL + 1:3 TPs
      - 'b 8 24' / 's 8 24'                -> Live Entry + 8pt SL + 24pt TP
      - 'b 3779' / 's 3795'                -> Live Entry + exact SL + 1:3 TPs
      - '3779.13 3789.52 3809.40'          -> Exact Entry/SL/TP (any order!)
    """
    stripped = text.strip()
    upper = stripped.upper()

    # 0. Quick 1-Tap Keyboard Buttons
    if "BUY NOW" in upper:
        stripped = "b"
    elif "SELL NOW" in upper:
        stripped = "s"

    m = re.match(r"^[!/]?(b|buy|s|sell)(!?)(?:\s+(.*))?$", stripped, re.IGNORECASE)
    if m:
        side_tok, bang, rest = m.group(1).lower(), m.group(2), (m.group(3) or "").strip()
        action = "BUY" if side_tok.startswith("b") else "SELL"
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", rest)]
    else:
        if not re.match(r"^[\d\s.,/!+-]+$", stripped):
            return None, None
        bang = "!" if "!" in stripped else ""
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", stripped)]
        if len(nums) < 2:
            return None, None
        action = None  # auto-detect below

    # Case A: 0 numbers -> Live Entry + 1.5*ATR SL + 1.5R/2R/3R TPs
    if len(nums) == 0:
        live_px, live_atr = _get_live_entry_and_atr()
        if live_px is None:
            return None, "⚠️ Live XAUUSD මිල ගන්න බැරි වුණා. මොහොතකින් නැවත උත්සාහ කරන්න."
        sl_dist = max(live_atr * cfg.get("sl_atr_mult", 1.5), 2.0)
        entry = live_px
        sl = (entry - sl_dist) if action == "BUY" else (entry + sl_dist)
        sign = 1 if action == "BUY" else -1
        tps = [
            entry + sign * sl_dist * cfg["tp1_rr"],
            entry + sign * sl_dist * cfg["tp2_rr"],
            entry + sign * sl_dist * cfg["tp3_rr"],
        ]
        return {"action": action, "entry": entry, "sl": sl, "tps": tps, "instant": (bang == "!")}, None

    # Case B: 1 number -> either SL points (<200) or SL price (>=200) with Live Entry
    if len(nums) == 1:
        live_px, _ = _get_live_entry_and_atr()
        if live_px is None:
            return None, "⚠️ Live XAUUSD මිල ගන්න බැරි වුණා."
        val = nums[0]
        entry = live_px
        if val < 200.0:
            sl = (entry - val) if action == "BUY" else (entry + val)
        else:
            sl = val
        nums = [entry, sl]

    # Case C: 2 small numbers (<200) -> SL points & TP points with Live Entry (e.g. 'b 8 24')
    if len(nums) == 2 and nums[0] < 200.0 and nums[1] < 500.0:
        live_px, _ = _get_live_entry_and_atr()
        if live_px is None:
            return None, "⚠️ Live XAUUSD මිල ගන්න බැරි වුණා."
        sl_pts, tp_pts = nums[0], nums[1]
        entry = live_px
        sign = 1 if action == "BUY" else -1
        nums = [entry, entry - sign * sl_pts, entry + sign * tp_pts]

    # Handle 2 Gold prices when user typed SL & TP around live price (e.g. 'b 3779 3809')
    if len(nums) == 2 and action is not None and nums[0] >= 200.0 and nums[1] >= 200.0:
        live_px, _ = _get_live_entry_and_atr()
        if live_px is not None:
            if action == "BUY" and nums[0] < live_px < nums[1]:
                nums = [live_px, nums[0], nums[1]]
            elif action == "SELL" and nums[1] < live_px < nums[0]:
                nums = [live_px, nums[0], nums[1]]

    # Handle 3 numbers ordered as (SL, Entry, TP) e.g. 3779.13 3789.52 3809.40
    if len(nums) == 3:
        a, b, c = nums
        if (a < b < c) or (a > b > c):
            if action == "BUY" and a < b < c:
                nums = [b, a, c]
            elif action == "SELL" and a > b > c:
                nums = [b, a, c]
            elif action is None:
                if abs(b - a) <= abs(c - b):
                    nums = [b, a, c]
                else:
                    nums = [b, c, a]

    if action is None:
        action = "BUY" if nums[1] < nums[0] else "SELL"

    entry, sl = nums[0], nums[1]
    risk = abs(entry - sl)
    if risk < 0.1:
        return None, "⚠️ Entry සහ SL අතර වෙනස ඉතා කුඩායි."

    if action == "BUY" and sl >= entry:
        return None, "⚠️ BUY එකකදී SL අගය Entry එකට වඩා අඩු විය යුතුයි."
    if action == "SELL" and sl <= entry:
        return None, "⚠️ SELL එකකදී SL අගය Entry එකට වඩා වැඩි විය යුතුයි."

    tps = nums[2:5]
    if not tps:
        sign = 1 if action == "BUY" else -1
        tps = [
            entry + sign * risk * cfg["tp1_rr"],
            entry + sign * risk * cfg["tp2_rr"],
            entry + sign * risk * cfg["tp3_rr"],
        ]
    else:
        for tp in tps:
            if (action == "BUY" and tp <= entry) or (action == "SELL" and tp >= entry):
                return None, f"⚠️ {action} එකකදී TP අගය වැරදියි ({tp:.2f})."

    return {
        "action": action,
        "entry": entry,
        "sl": sl,
        "tps": tps,
        "instant": (bang == "!")
    }, None

def _manual_help_text(cfg):
    ch = cfg.get("free_channel_id") or "Not linked yet"
    ch_lbl, _ = _channel_meta(ch, cfg)
    return (
        "⚡ <b>1-TAP MANUAL SIGNAL POSTER</b>\n"
        "───────────────\n"
        "<b>1-Tap Button:</b> 🟢 BUY NOW / 🔴 SELL NOW\n"
        "<b>Live + ATR SL:</b> <code>b</code> හෝ <code>s</code>\n"
        "<b>Live + SL Points:</b> <code>b 8</code> (හෝ <code>b 8 24</code>)\n"
        "<b>Live + Exact SL:</b> <code>b 3779</code>\n"
        "<b>Full Custom:</b> <code>3789.5 3779.1 3809.4</code>\n"
        "───────────────\n"
        "<b>🔄 Channel Switch:</b>\n"
        "<code>/free</code> (Free @shenexfxfree) · <code>/vip</code> (VIP)\n"
        "<b>📊 Recap & Proof:</b>\n"
        "<code>/today</code> · <code>/week</code> · <code>/month</code> · <code>/history</code>\n"
        "<code>/log buy entry sl tp tp</code> (පරණ trades දාන්න)\n"
        "───────────────\n"
        f"<b>Active Target:</b> <code>{ch_lbl}</code>"
    )

def resolve_channel_id(raw_ch, token=None, cfg=None):
    """Resolve channel aliases ('free', 'vip', '@username') into numeric Telegram chat IDs."""
    s = str(raw_ch or "").strip()
    if s.lower() in ("@shenexfxfree", "shenexfxfree", "free"):
        return "-1003720028455"
    if s.lower() == "vip":
        return str((cfg or {}).get("vip_channel_id", "-1004444243332"))
    if s.startswith("@") and token:
        res = _tg_api(token, "getChat", {"chat_id": s})
        if res.get("ok") and res.get("result", {}).get("id"):
            return str(res["result"]["id"])
    return s

def telegram_command_listener(cfg):
    """Background listener allowing instant manual Entry/SL/TP posting from personal chat."""
    token = cfg.get("bot_token")
    owner_id = str(cfg.get("personal_chat_id", "")).strip()
    if not token or not owner_id:
        return

    with MANUAL_TRADES_LOCK:
        MANUAL_ACTIVE_TRADES.update(load_trades())
        existing_ids = [int(k) for k in MANUAL_ACTIVE_TRADES.keys() if str(k).isdigit()]
        seq = max(existing_ids) if existing_ids else 0

    offset = 0
    pending_signals = {}
    posted_trades = {}

    def _next_id():
        nonlocal seq
        seq += 1
        return str(seq)

    def _post_and_controls(card_text, parsed):
        target_ch = cfg.get("free_channel_id")
        if not target_ch:
            send_telegram(token, owner_id, "⚠️ මුලින්ම Channel එක Link කරන්න:\nBot ව Channel එකේ Admin කරලා ඒ Channel එකෙන් Post එකක් මෙතනට Forward කරන්න (හෝ <code>/setchannel @shenexfxfree</code>).")
            return False
        res = send_telegram(token, target_ch, card_text)
        if not res or not res.get("ok"):
            err = (res or {}).get("description", "Permission denied")
            send_telegram(token, owner_id, f"❌ Group එකට යවන්න බැරි වුණා: <code>{err}</code>\n(Bot ව Channel එකේ Admin කරලා 'Post Messages' Permission දෙන්න).")
            return False

        tid = _next_id()
        posted_trades[tid] = parsed
        now_local = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=cfg.get("session_tz_offset_hours", 5.5))
        with MANUAL_TRADES_LOCK:
            MANUAL_ACTIVE_TRADES[tid] = {
                "id": tid,
                "timestamp": int(time.time()),
                "date": now_local.strftime("%Y-%m-%d"),
                "action": parsed["action"],
                "entry": parsed["entry"],
                "sl": parsed["sl"],
                "tps": list(parsed["tps"]),
                "tp_hits": [False] * len(parsed["tps"]),
                "target_ch": target_ch,
                "created_bar_time": LIVE_MARKET_STATE.get("bar_time"),
                "status": "OPEN",
                "hit_rr": 0.0,
                "closed": False
            }
            save_trades()
        kb = {"inline_keyboard": [
            [
                {"text": "✓ TP Hit", "callback_data": f"upd_tp_{tid}"},
                {"text": "🛡 SL to BE", "callback_data": f"upd_be_{tid}"},
                {"text": "✕ SL Hit", "callback_data": f"upd_sl_{tid}"}
            ]
        ]}
        ch_lbl, _ = _channel_meta(target_ch, cfg)
        send_telegram(token, owner_id, f"✅ <b>{ch_lbl} එකට Post කළා!</b>\n<i>Trade #{tid} — Live Auto SL/TP Tracking Active 🎯</i>", reply_markup=kb)
        return True

    def _track_channel_post(cp):
        """Auto-track signal cards manually pasted/forwarded by owner into Free Channel."""
        cp_chat = cp.get("chat", {})
        cp_cid = str(cp_chat.get("id", ""))
        cp_user = str(cp_chat.get("username", "")).lower()
        free_cid = "-1003720028455"
        if cp_cid != free_cid and cp_user != "shenexfxfree":
            return
        txt = cp.get("text") or ""
        if "XAUUSD" not in txt or "Entry" not in txt or "SL" not in txt:
            return
        m_act = re.search(r"XAUUSD\s*\|\s*(BUY|SELL)", txt, re.IGNORECASE)
        m_ent = re.search(r"Entry\s*:\s*(\d+(?:\.\d+)?)", txt)
        m_sl  = re.search(r"SL\s*:\s*(\d+(?:\.\d+)?)", txt)
        tps_m = re.findall(r"TP(?:\s*\d+)?\s*:\s*(\d+(?:\.\d+)?)", txt)
        if not (m_act and m_ent and m_sl and tps_m):
            return
        action = m_act.group(1).upper()
        entry, sl = float(m_ent.group(1)), float(m_sl.group(1))
        tps = [float(x) for x in tps_m[:3]]
        now_ts = int(time.time())
        with MANUAL_TRADES_LOCK:
            for existing in MANUAL_ACTIVE_TRADES.values():
                if existing.get("target_ch") == free_cid and abs(existing.get("entry", 0) - entry) < 0.05 and abs(now_ts - existing.get("timestamp", 0)) < 30:
                    return  # Already logged by bot itself
            tid = _next_id()
            now_local = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=cfg.get("session_tz_offset_hours", 5.5))
            MANUAL_ACTIVE_TRADES[tid] = {
                "id": tid,
                "timestamp": now_ts,
                "date": now_local.strftime("%Y-%m-%d"),
                "action": action,
                "entry": entry,
                "sl": sl,
                "tps": tps,
                "tp_hits": [False] * len(tps),
                "target_ch": free_cid,
                "created_bar_time": LIVE_MARKET_STATE.get("bar_time"),
                "status": "OPEN",
                "hit_rr": 0.0,
                "closed": False
            }
            save_trades()
        send_telegram(token, owner_id, f"📌 <b>Free Channel Post Auto-Tracked!</b>\nTrade #{tid} · {action} @ <code>{entry:.2f}</code>")

    while True:
        try:
            r = requests.get(
                f"https://api.telegram.org/bot{token}/getUpdates",
                params={
                    "offset": offset,
                    "timeout": 25,
                    "allowed_updates": json.dumps(["message", "callback_query", "my_chat_member", "channel_post"])
                },
                timeout=35
            )
            data = r.json() if r.status_code == 200 else {}
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1

                if upd.get("channel_post"):
                    _track_channel_post(upd["channel_post"])
                    continue

                # 1. Auto-link when bot is made admin in a channel/group by owner
                mcm = upd.get("my_chat_member")
                if mcm and str(mcm.get("from", {}).get("id", "")) == owner_id:
                    new_status = mcm.get("new_chat_member", {}).get("status")
                    chat_obj = mcm.get("chat", {})
                    if new_status == "administrator" and chat_obj.get("type") in ("channel", "supergroup", "group"):
                        cfg["free_channel_id"] = str(chat_obj["id"])
                        save_config(cfg)
                        title = chat_obj.get("title", "Channel")
                        send_telegram(token, owner_id, f"✅ <b>Group Linked!</b>\n<code>{title}</code> (<code>{cfg['free_channel_id']}</code>)\n\nදැන් <code>b entry sl tp</code> හෝ <code>s entry sl tp</code> ගහලා Send කරන්න!")
                    continue

                # 2. Inline button callbacks
                cb = upd.get("callback_query")
                if cb:
                    cb_from = str(cb.get("from", {}).get("id", ""))
                    cb_data = cb.get("data", "")
                    cb_id = cb.get("id")
                    msg_obj = cb.get("message", {})
                    if cb_from != owner_id:
                        _tg_api(token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "Unauthorized"})
                        continue

                    _tg_api(token, "answerCallbackQuery", {"callback_query_id": cb_id})
                    if cb_data.startswith("ms_send_"):
                        pid = cb_data.replace("ms_send_", "")
                        item = pending_signals.pop(pid, None)
                        if not item:
                            _tg_api(token, "editMessageText", {"chat_id": owner_id, "message_id": msg_obj.get("message_id"), "text": "⏱ Expired."})
                        else:
                            if _post_and_controls(item["card"], item["parsed"]):
                                _tg_api(token, "editMessageText", {"chat_id": owner_id, "message_id": msg_obj.get("message_id"), "text": item["card"] + "\n\n✅ <b>Sent to Group</b>", "parse_mode": "HTML"})
                    elif cb_data.startswith("ms_cancel_"):
                        pid = cb_data.replace("ms_cancel_", "")
                        pending_signals.pop(pid, None)
                        _tg_api(token, "editMessageText", {"chat_id": owner_id, "message_id": msg_obj.get("message_id"), "text": "❌ Cancelled."})
                    elif cb_data.startswith("upd_"):
                        parts = cb_data.split("_")
                        kind, tid = parts[1], parts[2]
                        with MANUAL_TRADES_LOCK:
                            tr = MANUAL_ACTIVE_TRADES.get(tid) or posted_trades.get(tid)
                            target_ch = (tr.get("target_ch") if tr else None) or cfg.get("free_channel_id")
                            if not tr or not target_ch:
                                continue
                            txt = format_manual_update(kind, tr, cfg=cfg)
                            if kind == "be":
                                tr["sl"] = tr["entry"]
                                tr["status"] = "BE"
                                tr["hit_rr"] = 0.0
                            elif kind == "tp":
                                risk = max(abs(tr["entry"] - tr["sl"]), 0.01)
                                tr["status"] = "TP"
                                tr["hit_rr"] = round(abs(tr["tps"][-1] - tr["entry"]) / risk, 1)
                                tr["closed"] = True
                            else:
                                tr["status"] = "SL" if tr.get("status") != "BE" else "BE"
                                tr["hit_rr"] = 0.0 if tr["status"] == "BE" else -1.0
                                tr["closed"] = True
                            save_trades()
                        send_telegram(token, target_ch, txt)
                        send_telegram(token, owner_id, f"✅ Update sent to group:\n\n{txt}")
                    elif cb_data.startswith("rcp_post_"):
                        period = cb_data.replace("rcp_post_", "")
                        recap_txt = build_recap_card(period, cfg.get("free_channel_id"), cfg.get("session_tz_offset_hours", 5.5), cfg=cfg)
                        target_ch = cfg.get("free_channel_id")
                        if target_ch:
                            send_telegram(token, target_ch, recap_txt)
                            _tg_api(token, "editMessageText", {"chat_id": owner_id, "message_id": msg_obj.get("message_id"), "text": recap_txt + "\n\n✅ <b>Posted to Channel</b>", "parse_mode": "HTML"})
                    elif cb_data == "rcp_close":
                        _tg_api(token, "editMessageText", {"chat_id": owner_id, "message_id": msg_obj.get("message_id"), "text": "✓ Closed."})
                    elif cb_data == "rst_confirm":
                        with MANUAL_TRADES_LOCK:
                            MANUAL_ACTIVE_TRADES.clear()
                            save_trades()
                        _tg_api(token, "editMessageText", {"chat_id": owner_id, "message_id": msg_obj.get("message_id"), "text": "🗑 All trade history cleared."})
                    continue

                # 3. Direct messages from owner
                msg = upd.get("message")
                if not msg or str(msg.get("chat", {}).get("id", "")) != owner_id:
                    continue

                # Auto-link via forwarded channel post
                fwd_chat = msg.get("forward_from_chat") or msg.get("forward_origin", {}).get("chat")
                if fwd_chat and fwd_chat.get("type") in ("channel", "supergroup", "group"):
                    cfg["free_channel_id"] = str(fwd_chat["id"])
                    save_config(cfg)
                    send_telegram(token, owner_id, f"✅ <b>Group Linked!</b>\n<code>{fwd_chat.get('title', 'Channel')}</code> (<code>{cfg['free_channel_id']}</code>)\n\nදැන් <code>b entry sl tp</code> හෝ <code>s entry sl tp</code> Send කරන්න!")
                    continue

                text = (msg.get("text") or "").strip()
                if not text:
                    continue

                low = text.lower()
                if low in ("/start", "/help", "/panel", "help") or "help / formats" in low:
                    send_telegram(token, owner_id, _manual_help_text(cfg), reply_markup=QUICK_PANEL_KEYBOARD)
                    continue

                if low in ("/week", "/recap", "/stats") or "weekly recap" in low:
                    ch_lbl, _ = _channel_meta(cfg.get("free_channel_id"), cfg)
                    recap_txt = build_recap_card("week", cfg.get("free_channel_id"), cfg.get("session_tz_offset_hours", 5.5), cfg=cfg)
                    kb = {"inline_keyboard": [[
                        {"text": f"✅ Post to {ch_lbl.split()[0]}", "callback_data": "rcp_post_week"},
                        {"text": "❌ Close", "callback_data": "rcp_close"}
                    ]]}
                    send_telegram(token, owner_id, recap_txt, reply_markup=kb)
                    continue

                if low in ("/today", "/month", "/all"):
                    per = low.lstrip("/")
                    ch_lbl, _ = _channel_meta(cfg.get("free_channel_id"), cfg)
                    tgt = None if per == "all" else cfg.get("free_channel_id")
                    recap_txt = build_recap_card(per, tgt, cfg.get("session_tz_offset_hours", 5.5), cfg=cfg)
                    kb = {"inline_keyboard": [[
                        {"text": f"✅ Post to {ch_lbl.split()[0]}", "callback_data": f"rcp_post_{per}"},
                        {"text": "❌ Close", "callback_data": "rcp_close"}
                    ]]}
                    send_telegram(token, owner_id, recap_txt, reply_markup=kb)
                    continue

                if low == "/free":
                    cfg["free_channel_id"] = "-1003720028455"
                    save_config(cfg)
                    send_telegram(token, owner_id, "✅ Active Target switched to: <b>FREE (@shenexfxfree)</b>")
                    continue

                if low == "/vip":
                    cfg["free_channel_id"] = str(cfg.get("vip_channel_id", "-1004444243332"))
                    save_config(cfg)
                    send_telegram(token, owner_id, "✅ Active Target switched to: <b>VIP</b>")
                    continue

                if low.startswith("/log"):
                    # /log buy 3780 3772 3804 tp   (or sl / be)
                    parts = text.split()
                    if len(parts) < 6:
                        send_telegram(token, owner_id, "⚠️ Format: <code>/log buy entry sl tp tp</code> (or <code>sl</code> / <code>be</code>)")
                    else:
                        act = "BUY" if parts[1].lower().startswith("b") else "SELL"
                        ent, sl_v, tp_v = float(parts[2]), float(parts[3]), float(parts[4])
                        res_tok = parts[5].upper()
                        risk = max(abs(ent - sl_v), 0.01)
                        rr_v = round(abs(tp_v - ent) / risk, 1) if res_tok == "TP" else (0.0 if res_tok == "BE" else -1.0)
                        now_local = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=cfg.get("session_tz_offset_hours", 5.5))
                        tid = _next_id()
                        with MANUAL_TRADES_LOCK:
                            MANUAL_ACTIVE_TRADES[tid] = {
                                "id": tid,
                                "timestamp": int(time.time()),
                                "date": now_local.strftime("%Y-%m-%d"),
                                "action": act,
                                "entry": ent,
                                "sl": sl_v,
                                "tps": [tp_v],
                                "tp_hits": [res_tok == "TP"],
                                "target_ch": cfg.get("free_channel_id") or "-1003720028455",
                                "status": res_tok if res_tok in ("TP", "SL", "BE") else "TP",
                                "hit_rr": rr_v,
                                "closed": True
                            }
                            save_trades()
                        send_telegram(token, owner_id, f"✅ Logged Trade #{tid}: {act} @ {ent:.2f} → <b>{res_tok}</b> (<code>{rr_v:+.1f}R</code>)")
                    continue

                if low == "/history":
                    with MANUAL_TRADES_LOCK:
                        items = sorted(MANUAL_ACTIVE_TRADES.values(), key=lambda x: x.get("timestamp", 0))[-15:]
                    if not items:
                        send_telegram(token, owner_id, "📭 තවම Trade History එකක් නැහැ.")
                    else:
                        rows = []
                        for t in items:
                            st = t.get("status", "OPEN")
                            rr = f"{t.get('hit_rr', 0.0):+.1f}R" if st != "OPEN" else "OPEN"
                            rows.append(f"#{t['id']} · {t.get('date','')} · <b>{t['action']}</b> @ <code>{t['entry']:.2f}</code> | SL <code>{t['sl']:.2f}</code> → <b>{st}</b> (<code>{rr}</code>)")
                        send_telegram(token, owner_id, "📋 <b>RECENT TRADES (Last 15)</b>\n───────────────\n" + "\n".join(rows))
                    continue

                if low == "/resetstats":
                    kb = {"inline_keyboard": [[
                        {"text": "🗑 Confirm Clear History", "callback_data": "rst_confirm"},
                        {"text": "❌ Cancel", "callback_data": "rcp_close"}
                    ]]}
                    send_telegram(token, owner_id, "⚠️ සියලුම Trade History මකා දමන්නද?", reply_markup=kb)
                    continue

                if low in ("sl", "sl hit", "tp", "tp hit", "be", "move to be", "sl to be"):
                    kind = "sl" if "sl" in low and "be" not in low else ("be" if "be" in low else "tp")
                    with MANUAL_TRADES_LOCK:
                        open_list = [t for t in MANUAL_ACTIVE_TRADES.values() if not t.get("closed")]
                        tr = open_list[-1] if open_list else (list(MANUAL_ACTIVE_TRADES.values())[-1] if MANUAL_ACTIVE_TRADES else None)
                        if not tr:
                            send_telegram(token, owner_id, "⚠️ දැනට Active Manual Trade එකක් නැහැ.")
                            continue
                        txt = format_manual_update(kind, tr, cfg=cfg)
                        target_ch = tr.get("target_ch") or cfg.get("free_channel_id")
                        if kind == "be":
                            tr["sl"] = tr["entry"]
                            tr["status"] = "BE"
                            tr["hit_rr"] = 0.0
                        elif kind == "tp":
                            risk = max(abs(tr["entry"] - tr["sl"]), 0.01)
                            tr["status"] = "TP"
                            tr["hit_rr"] = round(abs(tr["tps"][-1] - tr["entry"]) / risk, 1)
                            tr["closed"] = True
                        else:
                            tr["status"] = "SL" if tr.get("status") != "BE" else "BE"
                            tr["hit_rr"] = 0.0 if tr["status"] == "BE" else -1.0
                            tr["closed"] = True
                        save_trades()
                    if target_ch:
                        send_telegram(token, target_ch, txt)
                        send_telegram(token, owner_id, f"✅ Update sent to group:\n\n{txt}")
                    continue

                if low.startswith("/setchannel"):
                    parts = text.split(maxsplit=1)
                    if len(parts) < 2:
                        send_telegram(token, owner_id, "⚠️ Format: <code>/setchannel @shenexfxfree</code> හෝ <code>/setchannel -100xxxxxxxxxx</code>")
                    else:
                        cfg["free_channel_id"] = resolve_channel_id(parts[1], token=token, cfg=cfg)
                        save_config(cfg)
                        ch_lbl, _ = _channel_meta(cfg["free_channel_id"], cfg)
                        send_telegram(token, owner_id, f"✅ Target Group saved: <b>{ch_lbl}</b> (<code>{cfg['free_channel_id']}</code>)")
                    continue

                parsed, err = parse_manual_command(text, cfg)
                if err:
                    send_telegram(token, owner_id, err)
                elif parsed:
                    card = build_manual_signal_card(parsed["action"], parsed["entry"], parsed["sl"], parsed["tps"], cfg)
                    if parsed["instant"]:
                        _post_and_controls(card, parsed)
                    else:
                        pid = _next_id()
                        pending_signals[pid] = {"card": card, "parsed": parsed}
                        ch_lbl, _ = _channel_meta(cfg.get("free_channel_id"), cfg)
                        btn_lbl = "✅ Send to FREE" if "FREE" in ch_lbl else ("✅ Send to VIP" if ch_lbl == "VIP" else "✅ Send to Group")
                        kb = {"inline_keyboard": [[
                            {"text": btn_lbl, "callback_data": f"ms_send_{pid}"},
                            {"text": "❌ Cancel", "callback_data": f"ms_cancel_{pid}"}
                        ]]}
                        send_telegram(token, owner_id, f"<b>PREVIEW ({ch_lbl}):</b>\n\n{card}", reply_markup=kb)
        except Exception as e:
            print(f"[TG LISTENER WARN] {e}", flush=True)
            time.sleep(5)

def main():
    print("=" * 80)
    print("        SHENEX FLOW SCALPER PRO - VIP TRADING BOT (v4.0)        ")
    print("         100% Synced with TradingView PRO Script Engine          ")
    print("=" * 80)

    cfg = load_config()
    token = cfg.get("bot_token")
    channel_id = cfg.get("chat_id")
    personal_id = cfg.get("personal_chat_id")

    resolved_free = resolve_channel_id(cfg.get("free_channel_id"), token=token, cfg=cfg)
    if resolved_free and resolved_free != cfg.get("free_channel_id"):
        cfg["free_channel_id"] = resolved_free
        save_config(cfg)

    with MANUAL_TRADES_LOCK:
        MANUAL_ACTIVE_TRADES.update(load_trades())

    target_chats = []
    if channel_id:
        target_chats.append(channel_id)
    if personal_id and personal_id != channel_id:
        target_chats.append(personal_id)

    print(f"[CONFIG] Symbol: {cfg['symbol']} | Interval: {cfg['interval']}")
    print(f"[CONFIG] Targets: TP1={cfg['tp1_rr']}R | TP2={cfg['tp2_rr']}R | TP3={cfg['tp3_rr']}R | SL={cfg['sl_atr_mult']} ATR")
    print(f"[CONFIG] Session Hours: {cfg['session_start']} - {cfg['session_end']} (UTC+5:30)")
    print(f"[TARGETS] Auto-Alerts Personal: {personal_id} | Manual Post Group: {cfg.get('free_channel_id') or 'Not Linked'}")

    # Start background Telegram listener for instant manual Entry/SL/TP commands
    listener_thread = threading.Thread(target=telegram_command_listener, args=(cfg,), daemon=True)
    listener_thread.start()
    print("[ACTIVE] Telegram Manual Signal Listener started (send /help to bot).", flush=True)

    # Synchronize with recent history
    print("\n[SYNC] Synchronizing with live market bars...", flush=True)
    candles = []
    while not candles:
        candles = fetch_candles(cfg["symbol"], cfg["interval"], limit=600)
        if not candles:
            print("[ERROR] Cannot reach market data feed (check internet/DNS). Retrying in 10s...", flush=True)
            time.sleep(10)

    # Track Active Wave & Open Trade
    last_signal_state = 0   # 1 = Bull wave, -1 = Bear wave
    last_signal_bar_idx = -100
    active_trade = None     # Holds open trade info for TP/SL tracking
    bar_index = 0

    # Backfill history to find wave state
    for i in range(max(180, len(candles) - 100), len(candles) - 1):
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
        "● <b>XAUUSD | SYSTEM ACTIVE</b>\n"
        "───────────────\n"
        f"Timeframe : {cfg['interval'].upper()}\n"
        f"Session   : {cfg['session_start']} - {cfg['session_end']} (SLT)\n"
        f"Targets   : {cfg['tp1_rr']}R · {cfg['tp2_rr']}R · {cfg['tp3_rr']}R\n"
        "───────────────\n"
        "<i>SHENEX VIP</i>"
    )
    send_telegram(token, target_chats, startup_msg, reply_markup=QUICK_PANEL_KEYBOARD)
    print("\n[ACTIVE] Live scanner monitoring market 24/7. Press Ctrl+C to stop.\n", flush=True)

    last_closed_time = 0

    while True:
        try:
            candles = fetch_candles(cfg["symbol"], cfg["interval"], limit=600)
            if not candles or len(candles) < 60:
                time.sleep(5)
                continue

            current_candle = candles[-1]
            last_finished_candle = candles[-2]
            current_closed_time = last_finished_candle["time"]
            live_price = current_candle["close"]
            LIVE_MARKET_STATE["price"] = live_price
            LIVE_MARKET_STATE["bar_time"] = current_candle["time"]
            if len(candles) >= 20:
                atrs = calc_atr([x["high"] for x in candles[-40:]], [x["low"] for x in candles[-40:]], [x["close"] for x in candles[-40:]], 14)
                if atrs:
                    LIVE_MARKET_STATE["atr14"] = atrs[-1]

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
                side_lbl = "BUY" if t_dir == 1 else "SELL"

                c_h = current_candle["high"]
                c_l = current_candle["low"]

                hit_tp1 = (c_h >= t_tp1) if t_dir == 1 else (c_l <= t_tp1)
                hit_tp2 = (c_h >= t_tp2) if t_dir == 1 else (c_l <= t_tp2)
                hit_tp3 = (c_h >= t_tp3) if t_dir == 1 else (c_l <= t_tp3)
                hit_sl  = (c_l <= t_sl)  if t_dir == 1 else (c_h >= t_sl)

                if hit_tp1 and not active_trade.get("tp1_hit"):
                    active_trade["tp1_hit"] = True
                    send_telegram(token, target_chats, build_trade_update_message("TP1", live_price, cfg, t_entry))
                    print(f"[TRADE UPDATE] {side_lbl} TP1 Hit at {live_price:.2f}!", flush=True)

                if hit_tp2 and not active_trade.get("tp2_hit"):
                    active_trade["tp2_hit"] = True
                    send_telegram(token, target_chats, build_trade_update_message("TP2", live_price, cfg))
                    print(f"[TRADE UPDATE] {side_lbl} TP2 Hit at {live_price:.2f}!", flush=True)

                if hit_tp3:
                    send_telegram(token, target_chats, build_trade_update_message("TP3", live_price, cfg))
                    print(f"[TRADE UPDATE] {side_lbl} TP3 Full Target Smashed at {live_price:.2f}!", flush=True)
                    active_trade = None
                elif hit_sl:
                    send_telegram(token, target_chats, build_trade_update_message("SL", t_sl, cfg))
                    print(f"[TRADE UPDATE] {side_lbl} SL Hit at {t_sl:.2f}.", flush=True)
                    active_trade = None

            # -------------------------------------------------------------
            # 1B. MANUAL TRADES AUTO SL / TP TRACKING
            # -------------------------------------------------------------
            with MANUAL_TRADES_LOCK:
                open_manuals = [t for t in MANUAL_ACTIVE_TRADES.values() if not t.get("closed")]
            for mtr in open_manuals:
                is_m_buy = (mtr["action"] == "BUY")
                same_entry_bar = (current_candle["time"] == mtr.get("created_bar_time"))
                m_high = live_price if same_entry_bar else max(current_candle["high"], live_price)
                m_low  = live_price if same_entry_bar else min(current_candle["low"], live_price)
                ch_list = [c for c in {mtr.get("target_ch"), personal_id} if c]

                hit_m_sl = (m_low <= mtr["sl"]) if is_m_buy else (m_high >= mtr["sl"])
                if hit_m_sl:
                    with MANUAL_TRADES_LOCK:
                        if not mtr.get("closed"):
                            mtr["closed"] = True
                            was_be = (mtr.get("status") == "BE")
                            if not was_be:
                                mtr["status"] = "SL"
                                mtr["hit_rr"] = -1.0
                            save_trades()
                            sl_txt = format_manual_update("be_hit" if was_be else "sl", mtr, cfg=cfg)
                            send_telegram(token, ch_list, sl_txt)
                            print(f"[MANUAL TRADE #{mtr['id']}] {'BE' if was_be else 'SL'} Hit at {mtr['sl']:.2f}", flush=True)
                    continue

                for idx, tp_val in enumerate(mtr["tps"]):
                    hit_tp_i = (m_high >= tp_val) if is_m_buy else (m_low <= tp_val)
                    if hit_tp_i and not mtr["tp_hits"][idx]:
                        with MANUAL_TRADES_LOCK:
                            mtr["tp_hits"][idx] = True
                            risk = max(abs(mtr["entry"] - mtr["sl"]), 0.01)
                            mtr["status"] = "TP"
                            mtr["hit_rr"] = round(abs(tp_val - mtr["entry"]) / risk, 1)
                            if idx == len(mtr["tps"]) - 1:
                                mtr["closed"] = True
                            save_trades()
                            tp_txt = format_manual_update("tp", mtr, tp_idx=idx, cfg=cfg)
                            send_telegram(token, ch_list, tp_txt)
                            print(f"[MANUAL TRADE #{mtr['id']}] TP{idx+1} Hit at {tp_val:.2f}", flush=True)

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
                    can_buy = (not cfg["single_wave_entry"] or last_signal_state != 1) and cooldown_passed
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
                    can_sell = (not cfg["single_wave_entry"] or last_signal_state != -1) and cooldown_passed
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
