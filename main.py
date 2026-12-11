# BTC Ledger bot: trend-following with an equity drawdown guard, Python 3.13 stdlib only.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle line in per asset per 15-minute step
# (ETH, SOL, RAY quoted in BTC, prices are pBTC integer strings), one JSON decision out per
# line: {"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}, N a whole
# number 20..100 = percent of total holdings. Orders fill at the asset's next candle open
# with a 0.3% fee. Score is final BTC x (1 - worst drawdown), so the strategy's job is to
# ride real trends in size while never letting equity bleed: a hard guard flattens the book
# after a 6% peak-to-current fall and sits out a cooldown.
#
# The bot mirrors the engine's integer accounting exactly (cash, quantities, pending
# orders, fills at the next candle's open), so its sizing decisions are made against the
# same total-holdings figure the engine will use. Signal math uses floats on closes;
# accounting never does. Fully deterministic: no randomness, no clock, no I/O besides
# stdin/stdout.

import json
import sys

STEP_MS = 15 * 60_000
FEE_NUM, FEE_DEN = 9970, 10000  # 0.3% fee: keep 99.70%
START = 1_000_000_000_000  # 1 BTC in pBTC

EMA_FAST = 8        # 2 hours of 15-minute candles
EMA_SLOW = 32       # 8 hours
BAND = 0.003        # 0.3% dead band around the EMA spread to avoid whipsaw entries/exits
BUY_PCT = 20        # per-asset entry size, percent of total holdings
MAX_ASSET_PCT = 45  # one asset may not exceed this share of total holdings after a buy
MAX_INVESTED_PCT = 85
GUARD_DD = 0.06     # flatten everything when equity is 6% under its peak
COOLDOWN_STEPS = 24  # 6 hours in cash after a guard stop
HOLD = {"action": "hold"}


def value(qty, price):
    return (qty * price) // 10**12


class Asset:
    __slots__ = ("qty", "last_close", "closes", "ema_f", "ema_s", "pending", "in_trend")

    def __init__(self):
        self.qty = 0
        self.last_close = None
        self.closes = []
        self.ema_f = None
        self.ema_s = None
        self.pending = None  # (side, spend_or_None, qty_or_None, decided_t)
        self.in_trend = False


class Bot:
    def __init__(self):
        self.cash = START
        self.assets = {}
        self.peak = START
        self.cooldown_until_step = -1
        self.step = -1  # global step index, from candle t
        self.t0 = None
        self.liquidate = False

    def total_holdings(self):
        e = self.cash
        for a in self.assets.values():
            if a.qty and a.last_close:
                e += value(a.qty, a.last_close)
        return e

    def reserved(self):
        # BTC committed by buys decided but not yet filled still sits in cash.
        r = 0
        for a in self.assets.values():
            if a.pending is not None and a.pending[0] == "buy":
                r += a.pending[1]
        return r

    def settle(self, a, t, open_):
        """Apply a's pending order if this candle is the one right after the decision."""
        p = a.pending
        if p is None:
            return
        a.pending = None
        if t != p[3] + STEP_MS:
            return  # asset had no candle at the next step: the order was rejected
        if p[0] == "buy":
            spend = p[1]
            qty = ((spend * FEE_NUM // FEE_DEN) * 10**12) // open_
            if qty > 0:
                self.cash -= spend
                a.qty += qty
        else:
            qty = min(p[2], a.qty)
            if qty > 0:
                proceeds = (value(qty, open_) * FEE_NUM) // FEE_DEN
                self.cash += proceeds
                a.qty -= qty

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        open_s, close_s = c.get("open"), c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
                and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()):
            return HOLD
        if len(open_s) > 20 or len(close_s) > 20:
            return HOLD
        open_, close = int(open_s), int(close_s)
        a = self.assets.setdefault(asset, Asset())
        if self.t0 is None:
            self.t0 = t
        self.step = (t - self.t0) // STEP_MS

        # A pending order from this asset's previous line fills at this candle's open.
        self.settle(a, t, open_)
        a.last_close = close
        a.closes.append(close)

        # Indicators.
        kf = 2.0 / (EMA_FAST + 1)
        ks = 2.0 / (EMA_SLOW + 1)
        a.ema_f = close if a.ema_f is None else a.ema_f + kf * (close - a.ema_f)
        a.ema_s = close if a.ema_s is None else a.ema_s + ks * (close - a.ema_s)

        # Equity guard, evaluated on every line with the freshest closes.
        e = self.total_holdings()
        if e > self.peak:
            self.peak = e
        if e <= self.peak * (1.0 - GUARD_DD) and any(x.qty > 0 for x in self.assets.values()):
            self.liquidate = True

        if self.liquidate:
            if a.qty > 0 and a.pending is None:
                amt = (e * 100 // 100) * 10**12 // close  # sell 100% of holdings worth
                qty = min(amt, a.qty)
                if qty > 0:
                    a.pending = ("sell", None, qty, t)
                    if all(x.qty <= 0 or x is a for x in self.assets.values()):
                        self.liquidate = False
                        self.cooldown_until_step = self.step + COOLDOWN_STEPS
                    return {"action": "sell", "pct": 100}
            if all(x.qty <= 0 for x in self.assets.values()):
                self.liquidate = False
                self.cooldown_until_step = self.step + COOLDOWN_STEPS
            return HOLD

        if len(a.closes) <= EMA_SLOW:
            return HOLD

        spread = a.ema_f / a.ema_s - 1.0 if a.ema_s else 0.0
        trend_up = spread > BAND
        trend_down = spread < -BAND

        if trend_down:
            a.in_trend = False
            if a.qty > 0 and a.pending is None:
                amt = (e * 100 // 100) * 10**12 // close
                qty = min(amt, a.qty)
                if qty > 0:
                    a.pending = ("sell", None, qty, t)
                    return {"action": "sell", "pct": 100}
            return HOLD

        if trend_up and not a.in_trend:
            a.in_trend = True
            if a.qty == 0 and a.pending is None and self.step > self.cooldown_until_step:
                invested = e - self.cash
                if invested * 100 < MAX_INVESTED_PCT * e:
                    spend_cap = MAX_ASSET_PCT * e // 100
                    pct = BUY_PCT
                    spend = e * pct // 100
                    if spend > spend_cap:
                        pct = max(20, spend_cap * 100 // e)
                        spend = e * pct // 100
                    if spend <= self.cash - self.reserved() and spend > 0:
                        a.pending = ("buy", spend, None, t)
                        return {"action": "buy", "pct": pct}
            return HOLD

        if not trend_up and not trend_down:
            # Inside the dead band: keep an established trend, drop a stale one slowly.
            if a.in_trend and spread < 0:
                a.in_trend = False
        return HOLD


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
