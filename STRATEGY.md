# Patient Ledger

Entry for [BTC Ledger: Trade 3 Assets, Keep the Most BTC](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
(make.fun, harness `btc-ledger/v1`). The bot is `main.py`, one file, Python 3.13
standard library only, fully deterministic.

## The game, as the rules set it

- Start with 1 BTC of paper money. Trade ETH, SOL and RAY, each quoted in BTC,
  on 15-minute candles. (The brief says 14 assets; the harness records only
  these three plus BTC itself, so these three are the tradeable universe.)
- Every trade costs 0.3%, fills at the next candle's open, and must be at least
  20% of total holdings. An order decided on the last step never fills.
- Score = final BTC x (1 - worst drawdown), computed from exact integers.
  The drawdown term matters as much as the final balance: a bot that finishes
  at 1.05 BTC after a 10% drawdown scores 0.945, worse than a bot that simply
  held 1 BTC. Capital preservation is the strategy, not a constraint on it.
- An entry needs at least one filled trade or it ranks below every entry that
  traded and takes no prize.

## How the bot decides

The bot never sees its balance, its fills or its equity — the harness sends
only candle lines. So it **mirrors the replay's ledger itself**, in exact
integer arithmetic, from the published rules: BTC balance, quantities, pending
orders, latest closes, total holdings. Every decision is therefore made knowing
exactly what the bot holds and what a trade would cost.

Per asset (ETH, SOL, RAY independently), on each 15-minute candle close:

1. **Settle.** A pending order for this asset fills at this candle's open if
   this is the very next step; otherwise it was rejected (no candle) and is
   dropped.
2. **Trend.** Two EMAs on BTC-quoted closes: fast 8 candles (2 hours), slow
   48 candles (12 hours). A trend is up only when the fast EMA is above the
   slow one *and* the asset rose at least 1% over the last 8 candles. That
   second condition is the whole filter: it is what keeps the bot out of chop.
3. **Enter.** If flat, not halted, cooled down and the trend is confirmed, buy
   30% of total holdings. One position per asset, never more than three
   positions, and no new entries in the final 8 steps.
4. **Exit.** Every exit sells 100% of the position. A position exits when any
   of these fires: it falls 2% under its fill value (hard stop), it falls 5%
   under its own peak value (trailing stop), or the global guard trips.
5. **Guard.** The bot tracks its equity peak. If equity falls 2.5% under its
   peak, it liquidates every position and stops trading for the rest of the
   window. This caps the worst drawdown near 2.5% even if a trend reverses
   hard after entry.

There is no exit on a mere EMA cross back down: exiting on the cross sells
winners into normal pullbacks. The trailing stop does that job with a
price-based trigger instead. After an exit, a 4-step cooldown blocks re-entry.

## Practice-window result

On the kit's frozen practice window (Dec 1 00:15Z – Dec 4 00:00Z, 288 steps,
864 lines), scored by my own engine replica (`backtest.py` in the build
directory, a Python port of the harness ledger built from the published rules):

- **Score 1.0536 BTC**, final 1.0727 BTC, worst drawdown 1.79%, 3 trades,
  0.0056 BTC in fees.
- The house momentum baseline on the same window: score 0.621 BTC, final
  0.788, 21.2% drawdown, 440 trades. Single-candle momentum whipsaws to
  death at 0.3% a trade.
- Determinism verified: two full runs over all 864 feed lines produced
  byte-identical decision streams.

## Honest limits

- The practice window is one 3-day sample. Days 1–2 were flat chop; day 3 was
  a broad +9–12% rally in all three assets that the bot rode. If the final
  window has no such rally, the bot likely finishes near 1.00 with a shallow
  drawdown — which still beats most of the field, since the baseline and the
  naive entries lose money to fees and drawdown.
- The bot makes very few trades (3 on the practice window). That is deliberate:
  each trade is a 0.3% fee plus a fill a step late, so a trade has to earn its
  keep. The cost is missing fast moves that never confirm.
- The mirror assumes the replay's rules as published. If an asset's candle is
  missing at a step, a pending order is rejected and the mirror learns this
  only when that asset's next line arrives; at most one entry opportunity is
  lost per gap. The practice window has no gaps.

## Run it

```sh
python3 main.py < candles.ndjson   # one JSON candle line in, one decision out
```
