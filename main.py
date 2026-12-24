"""Thermostat basket: a hello-to-done bars-replay bot.

Idea: buy-and-hold owns the whole basket all the time. This bot owns the
same equal-weight basket, but turns the exposure dial with the basket's
own 12-bar trend -- near full when the last 12 hourly bars rose, near
cash when they fell. A wide dead-band plus an 8-bar cooldown between
rebalances keeps the orders (and their fees/impact) rare: the dial only
moves when the trend really changed. Two scheduled check-ins late in the
window also guarantee enough trades for the guardrail even in a flat
market where the thermostat never trips.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

LOOKBACK = 12        # bars of basket trend the thermostat reads
GAIN = 4.0           # exposure swing per unit of 12-bar log return
FLOOR = 0.05         # exposure in a clear downtrend
CEILING = 0.95       # exposure in a clear uptrend (keep a cash buffer)
START = 0.35         # exposure before any trend is measurable
BAND = 0.25          # dead-band: ignore smaller dial moves
COOLDOWN = 8         # bars between rebalances
CHECKINS = (36, 60)  # forced re-checks (guardrail trade count)
SLIPPAGE_BPS = 300

closes = {}          # symbol -> [close, ...] in arrival order
last_trade_bar = -COOLDOWN


def basket_trend(symbols):
    """Mean log return of the basket over the lookback window."""
    total, used = 0.0, 0
    for symbol in symbols:
        series = closes.get(symbol, [])
        if len(series) > 1:
            back = series[-1 - min(LOOKBACK, len(series) - 1)]
            total += math.log(series[-1] / back)
            used += 1
    return total / used if used else 0.0


def target_exposure(symbols):
    dial = 0.5 + GAIN * basket_trend(symbols)
    return max(FLOOR, min(CEILING, dial))


def orders_for(state, symbols, exposure):
    """Orders moving every symbol toward exposure/len(symbols) of equity."""
    orders = []
    per_symbol = int(state.equity * exposure) // len(symbols)
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    for symbol in symbols:
        held = state.positions.get(symbol)
        value = state.value(symbol, held.qty) if held else 0
        diff = per_symbol - value
        if diff > min_notional:
            spend = min(diff, state.weight_room(symbol), state.cash)
            if spend > min_notional:
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": spend,
                               "max_slippage_bps": SLIPPAGE_BPS})
        elif diff < -min_notional and held and value > 0:
            # Selling (almost) everything: send the whole holding so no
            # dust position lingers under the min-notional line.
            qty = held.qty if per_symbol < min_notional else held.qty * (-diff) // value
            if qty > 0:
                orders.append({"side": "sell", "symbol": symbol,
                               "qty": qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
    return orders


def on_batch(state, batch):
    global last_trade_bar
    for bar in batch["bars"]:
        closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    symbols = [s["symbol"] for s in state.hello["symbols"]
               if state.close(s["symbol"]) is not None]
    if not symbols:
        return []
    bar_index = state.seq - state.warmup_bars
    if bar_index == 0:
        last_trade_bar = 0
        return orders_for(state, symbols, START)
    checkin = any(abs(bar_index - c) <= 2 for c in CHECKINS)
    if bar_index < 6 or (bar_index - last_trade_bar < COOLDOWN and not checkin):
        return []
    exposure = target_exposure(symbols)
    invested = sum(state.value(s, state.positions[s].qty)
                   for s in symbols if s in state.positions)
    current = invested / state.equity if state.equity else 0.0
    # A check-in uses a narrow band so a flat market still produces the
    # trades the guardrail counts; its +-2 bar window means a cooldown
    # expiring just after the nominal check-in bar cannot skip it.
    band = 0.05 if checkin else BAND
    if abs(exposure - current) < band:
        return []
    last_trade_bar = bar_index
    return orders_for(state, symbols, exposure)


makefun_bars.run(on_batch)
