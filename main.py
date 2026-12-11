# Patient Ledger — make.fun BTC Ledger bounty (harness btc-ledger/v1).
#
# One file, Python 3.13 standard library only, fully deterministic: no
# randomness, no clock, no network, no environment reads. It answers every
# candle line with exactly one decision JSON, flushed before the next line.
#
# Strategy, per asset (ETH, SOL, RAY), on each 15-minute candle close:
#   * Trend is up only when the fast EMA (8 closes) is above the slow EMA
#     (48 closes) AND the close rose at least 1% over the last 8 candles.
#     The momentum confirmation is what keeps the bot out of chop.
#   * Enter flat, unhalted, cooled-down, trend confirmed, and not in the
#     final 8 steps of the 288-step window: buy 30% of total holdings.
#     One position per asset, no pyramiding.
#   * Exit (sell 100% of the position) on a 2% hard stop under the fill
#     value, a 5% trailing stop under the position's own peak value, or
#     the global guard. There is deliberately NO exit on an EMA cross
#     back down: that sells winners into normal pullbacks.
#   * Global guard: if equity falls 2.5% under its running peak, liquidate
#     every position and stop trading for the rest of the window.
#
# The bot never sees its balance, fills or equity from the harness, so it
# mirrors the replay's ledger itself in exact integer pBTC arithmetic,
# following the published rules: total holdings E is the BTC balance plus
# every position valued at its latest close, with no fee; a buy spends
# floor(E x N / 100) and fills at the asset's next candle open as
# floor(floor(spend x 9970 / 10000) x 10^12 / open); a sell of 100% closes
# the whole position and fills at the next open; a pending order whose
# asset has no candle at the next step is rejected and dropped.

import json
import sys

STEP_MS = 15 * 60_000
TOTAL_STEPS = 288
LAST_ENTRY_STEP = TOTAL_STEPS - 8          # no new entries in the final 8 steps
EMA_FAST_N = 8
EMA_SLOW_N = 48
MIN_CLOSES = 48                            # need the slow EMA warmed up
MOMENTUM_LOOKBACK = 8                      # candles for the 1% confirmation
MOMENTUM_PCT = 1                           # close must be up >= 1% over 8 candles
BUY_PCT = 30
SELL_PCT = 100
HARD_STOP_PCT = 2                          # under the fill value
TRAIL_STOP_PCT = 5                         # under the position's peak value
GUARD_BPS = 25                             # 2.5% under the equity peak, in per-mille
COOLDOWN_STEPS = 4                         # steps to wait after an exit
HOLD = {"action": "hold"}

SCALE = 10 ** 12                           # pBTC per BTC


class Asset:
    """One asset's view: trend state, position, and pending order."""

    def __init__(self):
        self.closes = []                   # BTC-quoted closes, pBTC ints
        self.ema_fast = None
        self.ema_slow = None
        self.qty = 0                       # units held, engine's integer units
        self.pending = None                # None or (side, spend_or_amount, t)
        self.fill_value = 0                # position value at fill, pBTC
        self.peak_value = 0                # position peak value since fill, pBTC
        self.cooldown_until = 0            # step index; entries allowed at >= this

    def settle(self, t, open_):
        """Apply a pending order at this candle's open, if this is the very
        next step after the decision; otherwise the order was rejected and
        is dropped. Returns None, or (side, qty, spend_or_proceeds) for a
        fill: a buy returns its spend, a sell returns its proceeds."""
        if self.pending is None:
            return None
        side, amount, decided_t = self.pending
        self.pending = None
        if t != decided_t + STEP_MS:
            return None                    # rejected: no candle at the next step
        if side == "buy":
            spend = amount
            bought = (spend * 9970 // 10000) * SCALE // open_
            if bought == 0:
                return None                # rejected at the fill: zero quantity
            self.qty += bought
            self.fill_value = bought * open_ // SCALE
            self.peak_value = self.fill_value
            return ("buy", bought, spend)
        # sell: amount is the whole position, in units
        qty = min(amount, self.qty)
        if qty == 0:
            return None
        proceeds = (qty * open_ // SCALE) * 9970 // 10000
        self.qty -= qty
        self.fill_value = 0
        self.peak_value = 0
        return ("sell", qty, proceeds)


class Ledger:
    """The mirrored replay ledger: cash plus positions at latest closes."""

    def __init__(self):
        self.cash = SCALE                  # 1 BTC of paper money, in pBTC
        self.assets = {}
        self.latest_close = {}             # asset -> latest close, pBTC int
        self.peak_equity = SCALE           # e_0 is 1 BTC
        self.halted = False
        self.step = 0                      # distinct t values seen, 0-based
        self.last_t = None

    def view(self, asset):
        return self.assets.setdefault(asset, Asset())

    def equity(self):
        total = self.cash
        for name, a in self.assets.items():
            if a.qty and name in self.latest_close:
                total += a.qty * self.latest_close[name] // SCALE
        return total

    def pending_buy_spends(self):
        return sum(a.pending[1] for a in self.assets.values()
                   if a.pending is not None and a.pending[0] == "buy")

    def decide(self, line):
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

        # Step bookkeeping: a new distinct t is a new 15-minute step.
        if self.last_t is None or t != self.last_t:
            if self.last_t is not None:
                self.step += 1
            self.last_t = t

        a = self.view(asset)

        # 1. Settle any pending order for this asset at this candle's open.
        fill = a.settle(t, o)
        if fill is not None:
            side, _qty, amount = fill
            if side == "buy":
                self.cash -= amount        # amount is the spend
            else:
                self.cash += amount        # amount is the proceeds

        # 2. Record this close; update the trend state.
        a.closes.append(k)
        if a.ema_fast is None:
            a.ema_fast = float(k)
            a.ema_slow = float(k)
        else:
            a.ema_fast += (2.0 / (EMA_FAST_N + 1)) * (k - a.ema_fast)
            a.ema_slow += (2.0 / (EMA_SLOW_N + 1)) * (k - a.ema_slow)
        self.latest_close[asset] = k

        # 3. Mark the position at this close; update its peak value.
        if a.qty:
            value = a.qty * k // SCALE
            if value > a.peak_value:
                a.peak_value = value

        # 4. Equity and the global guard.
        eq = self.equity()
        if eq > self.peak_equity:
            self.peak_equity = eq
        if not self.halted and eq * 1000 < self.peak_equity * (1000 - GUARD_BPS):
            self.halted = True

        # 5. Exit: the guard, a hard stop, or a trailing stop. Every exit
        #    sells 100% and starts the cooldown.
        if a.qty and a.pending is None:
            value = a.qty * k // SCALE
            guard = self.halted
            hard = value * 100 < a.fill_value * (100 - HARD_STOP_PCT)
            trail = value * 100 < a.peak_value * (100 - TRAIL_STOP_PCT)
            if guard or hard or trail:
                a.pending = ("sell", a.qty, t)
                a.cooldown_until = self.step + COOLDOWN_STEPS
                return {"action": "sell", "pct": SELL_PCT}

        # 6. Enter: flat, unhalted, cooled down, trend confirmed, and not
        #    in the final 8 steps.
        if (not self.halted and not a.qty and a.pending is None
                and self.step < LAST_ENTRY_STEP
                and self.step >= a.cooldown_until
                and len(a.closes) >= MIN_CLOSES
                and a.ema_fast is not None and a.ema_fast > a.ema_slow
                and len(a.closes) > MOMENTUM_LOOKBACK
                and k * 100 >= a.closes[-1 - MOMENTUM_LOOKBACK] * (100 + MOMENTUM_PCT)):
            total = self.equity()
            spend = total * BUY_PCT // 100
            if spend > 0 and spend <= self.cash - self.pending_buy_spends():
                a.pending = ("buy", spend, t)
                return {"action": "buy", "pct": BUY_PCT}

        return HOLD


def main():
    """Answer every line on stdin with one decision line on stdout, flushed
    at once, until end of input."""
    ledger = Ledger()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(ledger.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
