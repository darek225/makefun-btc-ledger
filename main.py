# BTC Ledger entry: EMA trend-following with exact integer pBTC accounting, Python 3.13, standard library only.
#
# Strategy (see STRATEGY.md): per asset, EMA fast 8 / EMA slow 32 on closes. A spread of fast over slow above
# +0.3% is trend-up, below -0.3% trend-down. On a fresh trend-up with no position, buy 20% of total holdings
# (one entry per trend episode, no pyramiding; one asset capped at 45% of holdings, total invested at 85%).
# On trend-down with a position, sell 100%. A portfolio drawdown guard watches equity against its running
# peak on every line: 6% below peak it liquidates everything and blocks new entries for 24 steps.
#
# Accounting mirrors the engine exactly, in integers: total holdings E is cash plus positions at their latest
# closes; a buy's spend is floor(E * pct / 100), decided now and settled at the asset's next candle open with
# the 0.3% fee (x 9970 / 10000) taken inside the quantity; a sell's quantity is floor(floor(E * pct / 100) *
# 10^12 / latest close), capped at the position. A buy is sent only when its spend fits the cash left after
# other pending buys' spends. Prices are compared as integers from the strings; floats touch only the EMAs.
# Fully deterministic: no randomness, no clock, no network.

import json
import sys

STEP_MS = 15 * 60_000
START_PBTC = 1_000_000_000_000
UNIT = 10 ** 12
FEE_NUM = 9970
FEE_DEN = 10000

EMA_FAST = 8
EMA_SLOW = 32
WARMUP = 32            # no trades until more than this many closes seen for the asset
SPREAD = 0.003         # trend band: +/-0.3% of the slow EMA
BUY_PCT = 20
SELL_PCT = 100
ASSET_CAP_PCT = 45     # one asset at most this share of total holdings after a buy
INVESTED_CAP_PCT = 85  # all positions together at most this share of total holdings
GUARD_DD_PCT = 6       # equity this far below its peak triggers liquidation
COOLDOWN_STEPS = 24

HOLD = {"action": "hold"}

cash = START_PBTC
latest_close = {}      # asset -> int price (pBTC per whole unit)
peak = START_PBTC
step_t = None          # close time of the step currently being answered
step_index = -1
cooldown_until = -1    # buys blocked while step_index < cooldown_until
liquidating = False

# Per asset: count, ema_f, ema_s, trend_prev, entered, qty, pending.
# pending is None or ("buy", decided_t, spend) or ("sell", decided_t, qty).
views = {}


def value(qty, price):
    return qty * price // UNIT


def total_holdings():
    total = cash
    for asset, qty in ((a, v["qty"]) for a, v in views.items()):
        if qty and asset in latest_close:
            total += value(qty, latest_close[asset])
    return total


def settle(view, asset, t, open_):
    """Settle the asset's pending order at this candle's open when this is the very next step; an order whose
    asset had no candle at the next step (t later than decided + one step) was rejected and changes nothing."""
    global cash
    pending = view["pending"]
    if pending is None:
        return
    view["pending"] = None
    if t != pending[1] + STEP_MS:
        return
    if pending[0] == "buy":
        spend = pending[2]
        qty = (spend * FEE_NUM // FEE_DEN) * UNIT // open_
        if qty > 0:
            cash -= spend
            view["qty"] += qty
    else:
        qty = pending[2]
        if qty > 0 and view["qty"] >= qty:
            cash += value(qty, open_) * FEE_NUM // FEE_DEN
            view["qty"] -= qty


def make_sell(view, asset, equity):
    """Record and return a SELL_PCT sell of the asset's position, sized exactly as the engine sizes it."""
    close = latest_close[asset]
    amount = (equity * SELL_PCT // 100) * UNIT // close
    qty = view["qty"] if amount >= view["qty"] else amount
    if qty <= 0:
        return HOLD
    view["pending"] = ("sell", view["last_t"], qty)
    return {"action": "sell", "pct": SELL_PCT}


def decide(line):
    global cash, peak, step_t, step_index, cooldown_until, liquidating
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset, t, open_, close = c.get("asset"), c.get("t"), c.get("open"), c.get("close")
    if not isinstance(asset, str) or type(t) is not int:
        return HOLD
    if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
            and isinstance(close, str) and close.isascii() and close.isdigit()):
        return HOLD
    if len(open_) > 20 or len(close) > 20:
        return HOLD
    o, k = int(open_), int(close)

    if step_t is None or t > step_t:
        step_t = t
        step_index += 1

    view = views.setdefault(asset, {"count": 0, "ema_f": None, "ema_s": None,
                                    "trend_prev": 0, "entered": False, "qty": 0,
                                    "pending": None, "last_t": t})
    settle(view, asset, t, o)
    view["last_t"] = t
    latest_close[asset] = k

    # EMAs on closes; the first close seeds both.
    price = float(k)
    if view["count"] == 0:
        view["ema_f"] = price
        view["ema_s"] = price
    else:
        view["ema_f"] += (2.0 / (EMA_FAST + 1)) * (price - view["ema_f"])
        view["ema_s"] += (2.0 / (EMA_SLOW + 1)) * (price - view["ema_s"])
    view["count"] += 1

    trend = 0
    if view["count"] > WARMUP and view["ema_s"]:
        spread = (view["ema_f"] - view["ema_s"]) / view["ema_s"]
        if spread > SPREAD:
            trend = 1
        elif spread < -SPREAD:
            trend = -1
    fresh_up = trend == 1 and view["trend_prev"] != 1
    if trend != 1:
        view["entered"] = False

    # Drawdown guard, checked on every line against the running equity peak.
    equity = total_holdings()
    if equity > peak:
        peak = equity
    if not liquidating and peak > 0 and equity * 100 <= peak * (100 - GUARD_DD_PCT):
        liquidating = True
        cooldown_until = step_index + COOLDOWN_STEPS
        peak = equity
    if liquidating and all(v["qty"] == 0 and v["pending"] is None for v in views.values()):
        liquidating = False

    decision = HOLD
    if liquidating:
        if view["qty"] > 0:
            decision = make_sell(view, asset, total_holdings())
    elif trend == -1 and view["qty"] > 0:
        decision = make_sell(view, asset, equity)
    elif (fresh_up and not view["entered"] and view["qty"] == 0
            and view["count"] > WARMUP and step_index >= cooldown_until):
        equity = total_holdings()
        spend = equity * BUY_PCT // 100
        reserved = sum(v["pending"][2] for v in views.values()
                       if v["pending"] is not None and v["pending"][0] == "buy")
        if 0 < spend <= cash - reserved:
            qty_est = (spend * FEE_NUM // FEE_DEN) * UNIT // k
            asset_after = value(view["qty"] + qty_est, k)
            invested_after = value(qty_est, k) + sum(
                value(v["qty"], latest_close[a]) for a, v in views.items() if a in latest_close)
            if asset_after * 100 <= equity * ASSET_CAP_PCT and invested_after * 100 <= equity * INVESTED_CAP_PCT:
                view["pending"] = ("buy", t, spend)
                view["entered"] = True
                decision = {"action": "buy", "pct": BUY_PCT}

    view["trend_prev"] = trend
    return decision


def main():
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
