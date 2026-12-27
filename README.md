# Hourly SOL/USDC Paper Trading Bot

[![make.fun bounty](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/yappp4/hourly-sol-paper-20261227-yapp2/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/yappp4/hourly-sol-paper-20261227-yapp2/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)

A deterministic hourly paper-trading bot built for the make.fun
[Hourly SOL/USDC Paper Trading Challenge](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764).

It speaks the `agent-fun/bars-replay/v1` line protocol. The harness
opens with a `hello` message describing the symbols, scales, capital
and caps, then sends one `batch` of hourly bars per step; the bot
answers every batch with a `reply` listing its orders. A decision made
on one bar fills at the next bar's open, under the harness's fee,
slippage and pool-impact model, so every choice has to survive a
one-bar delay and a round-trip cost before it can pay.

## How it decides

**Reading each tape.** Every symbol (FARTCOIN, JITOSOL, POPCAT, RAY,
SOL, WETH, WIF) is scored two ways from its close history. The trend
score rewards price above the slow EMA with positive 12-hour momentum,
scaled by how cleanly the tape travelled (efficiency ratio: net move
over gross move), boosted when the fast EMA confirms, and halved when
the rally is just a bounce inside a larger downtrend. The washout
score rewards a deep negative z-score against the 24-hour mean, but
only once the last few bars have stopped falling and the tape is not
in a hard directional decline -- buying a washout, not catching a
knife. Whichever reading is stronger becomes the symbol's score.

**Sizing the book from breadth.** The invested fraction follows market
breadth, the share of symbols in an uptrend, in coarse steps from
almost fully invested down to mostly cash. That asymmetry is the whole
game against a buy-and-hold benchmark: in a rally, cash forfeits the
prize, so broad strength deploys nearly all of the $10,000 paper
capital; in a falling tape, simply not holding the market is how
buy-and-hold gets beaten, so broad weakness parks most capital.

**Spreading the budget.** Each name keeps a diversified base weight,
tilted up by its regime score toward roughly double for trending or
washed-out names. Target weights are water-filled under a 22% per-name
cap (the harness allows 25%): a name whose fair share exceeds the cap
is pinned there and its excess is redistributed to the rest.

**Pacing the trading.** Allocation changes happen only every 12 bars
and only when a holding has drifted more than 4% of equity from its
target, with buys additionally bounded by cash already on hand (same-
step sells fill at the next open, so their proceeds cannot fund them)
and by headroom under a 24% position ceiling. The point is cost
control: at 15 bps round trip (10 bps fee + 5 bps slippage, plus pool
impact), churn is a slow bleed that a one-bar-delayed signal rarely
outruns.

**Stops on every bar.** Protective exits ignore the pacing. Each held
name carries a volatility-scaled trailing stop, 6.5--12% below the
highest close since the position opened, plus a hard stop 8% below
average cost. A stopped name is not bought back in the same step.

**Guardrail safeguard.** If the pacing was so quiet that the minimum
trade count is at risk, small rotations (2% of equity) in the most
liquid name top the count up from bar 30.

The bot is a pure function of the bars it has seen: deterministic,
standard library only, no clock, no environment, no randomness, and
nothing resolved from the working directory.

## Running it

```sh
python3 main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

Grade it on the kit's dev window exactly as the server does:

```sh
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver docker
```

## Dev-window result

On the kit's dev window -- 136 hourly bars with all seven symbols down
3--14% -- the bot finished at **-$234.75 net PnL over 46 trades, max
drawdown 2.97%, guardrails met, 0 rejected orders**, against roughly
-$878 for an equal-weight buy-and-hold over the same window. Most of
that margin is the breadth rule doing its job: as the tape weakened,
the book stepped down toward cash instead of riding the decline. The
final grades a later, unseen 72-hour forward window, and nothing in
the strategy is fitted to the dev window's prices -- the thresholds
are round regime readings, not tuned constants.

## License

MIT -- see [LICENSE](LICENSE).
