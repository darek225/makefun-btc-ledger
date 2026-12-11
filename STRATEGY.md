# BTC Ledger bot: strategy

The bot trades ETH, SOL and RAY against BTC on 15-minute candles under the
btc-ledger/v1 harness. It is a conservative trend follower: it only risks a
small, fixed slice of the portfolio when an asset's trend turns up, exits the
moment the trend turns down, and has a hard portfolio-level drawdown guard.
All accounting is exact integer pBTC mirroring the engine; the only floating
point in the program is the EMA signal math. It is fully deterministic: no
randomness, no clock, no network, standard library only.

## Signal

Per asset, two exponential moving averages of the closes: fast EMA(8) and
slow EMA(32). The trend is read from the spread of fast over slow:

- spread > +0.3% of the slow EMA: trend up
- spread < -0.3% of the slow EMA: trend down
- in between: no trend

No decision is taken on an asset until more than 32 of its closes have been
seen, so both averages are warm before anything trades.

## Entries

- On a *fresh* trend-up (the trend was not up on the asset's previous candle)
  with no position in that asset, buy 20% of total holdings.
- One entry per trend episode: the bot never pyramids, and it cannot re-enter
  an asset until its trend has left "up" and turned up again.
- Caps checked before every buy: after the buy the asset would be at most 45%
  of total holdings, and all positions together at most 85%.
- A buy is only sent when its spend fits the cash balance minus the spends of
  other buys still waiting to fill, so two buys decided in the same step can
  never overcommit the cash.

## Exits

- Trend-down while holding the asset: sell 100% of the position.
- Positions otherwise ride the trend; there is no profit target and no
  stop-loss per position. The exit is the trend itself.

## Drawdown guard

Equity (cash plus every position at its latest close) and its running peak
are tracked on every candle line. If equity falls to 6% or more below the
peak, the guard fires: every open position is sold in full (each on its own
asset's next line), the peak is reset to the current equity, and new entries
are blocked for a 24-step cooldown. The guard exists because the score is
final BTC multiplied by one minus the worst drawdown: a deep drawdown costs
more than the trades that cause it can earn back.

## Sizing and settlement, exactly as the engine does

- Total holdings E is the BTC balance plus every position valued at its
  latest close, as of the line being answered.
- A buy of N% spends floor(E * N / 100). It fills at the open of the asset's
  next candle; the quantity is floor(floor(spend * 9970 / 10000) * 10^12 /
  open), the 0.3% fee taken inside the quantity, and the cash leaves the
  balance only at the fill.
- A sell of N% sells floor(floor(E * N / 100) * 10^12 / latest close),
  capped at the whole position, fills at the next candle's open, and the
  proceeds are floor(value * 9970 / 10000).
- An order whose asset has no candle at the next step never fills; the bot
  tracks that per asset and treats the position as unchanged.

## Practice window behaviour

On the kit's practice window (288 steps, 2026-12-01 to 2026-12-04) the bot
makes 11 filled trades, finishes at about 1.0255 BTC, and its worst drawdown
is about 1.9%, for a score of about 1.0059. Most of the window it sits in
cash; that is deliberate. The score punishes drawdown directly, so capital
preservation with small, trend-confirmed entries beats frequent trading.
