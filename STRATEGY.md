# Strategy: trend-following with an equity drawdown guard

The score is final BTC multiplied by (1 - worst drawdown), so the bot is built to
capture sustained moves in ETH, SOL and RAY against BTC while keeping the equity
curve shallow. It would rather miss a move than bleed.

## Signals (per asset, on 15-minute closes quoted in BTC)

- Two exponential moving averages of the close: fast EMA over 8 candles (2 hours)
  and slow EMA over 32 candles (8 hours).
- Trend up: fast EMA is more than 0.3% above slow EMA. Trend down: more than 0.3%
  below. Inside the 0.3% dead band the asset is treated as trendless and an
  established position is kept unless the spread turns negative.
- No trades until an asset has more than 32 closes of history.

## Entries and exits

- On a fresh trend-up with no position in the asset: buy 20% of total holdings.
- Caps: one asset may not exceed 45% of total holdings after a buy, and total
  invested may not exceed 85% of total holdings.
- On trend down with a position: sell 100% of that position.
- One entry per trend episode; the bot does not pyramid.

## Drawdown guard

The bot tracks its own equity (BTC balance plus positions at latest closes) and
its running peak on every candle. If equity falls to 6% below the peak, it sells
every position at 100% and stays in cash for a 24-step (6 hour) cooldown before
any new entry. This bounds the worst drawdown the score multiplies by.

## Accounting

All money math is exact integer arithmetic in pBTC, mirroring the engine: order
sizes are computed from total holdings at decision time, pending orders are
tracked and settled at the next candle's open with the 0.3% fee, and buys are
only sent when the spend fits the BTC balance net of other pending buys.
Floats are used only for the EMA signals. The bot is fully deterministic:
no randomness, no clock, no network.
