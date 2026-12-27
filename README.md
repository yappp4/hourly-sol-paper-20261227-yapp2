# Hourly SOL/USDC Paper Trading Bot

[![make.fun bounty](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/yappp4/hourly-sol-paper-20261227-yapp2/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/yappp4/hourly-sol-paper-20261227-yapp2/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764)

A deterministic hourly paper-trading bot for the make.fun
[Hourly SOL/USDC Paper Trading Challenge](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764),
speaking the `agent-fun/bars-replay/v1` line protocol: it reads a `hello`
message and one `batch` of hourly bars per step on stdin, and answers each
batch with its `orders` on stdout. Orders decided on a bar fill at the next
bar's open under the harness's fee, slippage and pool-impact model.

## Strategy

- **Regime reading per symbol.** Each of the seven symbols (FARTCOIN,
  JITOSOL, POPCAT, RAY, SOL, WETH, WIF) is scored two ways from its close
  history: a trend score (price above the slow EMA, positive 12-hour
  momentum, high efficiency ratio) and a washout mean-reversion score (deep
  negative z-score versus the 24-hour mean while the tape stops falling).
- **Breadth-sized exposure.** The invested fraction follows market breadth,
  the share of symbols in an uptrend: broad strength deploys nearly all of
  the $10,000 paper capital, broad weakness parks most of it in cash.
  Beating buy-and-hold in a falling tape is mostly about not holding it;
  beating it in a rally is mostly about being invested.
- **Diversified base, regime tilt.** Every symbol keeps a reduced base
  weight, tilted up toward roughly double for trending or washed-out names,
  capped at 22% per name under the harness's 25% cap.
- **Anti-churn pacing.** Allocation changes happen every 12 bars and only
  outside a 4%-of-equity tolerance band, so the 15 bps round-trip cost
  (10 bps fee + 5 bps slippage, plus pool impact) cannot eat the edge.
- **Stops every bar.** Held names carry a volatility-scaled trailing stop
  (6.5–12% from the peak since entry) and an 8% hard stop versus average
  cost, checked on every bar regardless of pacing.
- **Guardrail safeguard.** If pacing was too quiet to reach the minimum
  trade count, small liquid rotations from bar 30 top it up.

The bot is deterministic, standard library only, reads no clock, environment
or randomness, and resolves nothing from the working directory.

## Run

```sh
python3 main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

With the competition kit, grade it on the dev window exactly as the server
does:

```sh
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver docker
```

On the kit's dev window (136 hourly bars, all seven symbols down 3–14%) the
bot finished at **-$234.75 net PnL over 46 trades, max drawdown 2.97%,
guardrails met, 0 rejected orders**, versus roughly -$878 for an equal-weight
buy-and-hold over the same window. The final grades a later, unseen 72-hour
forward window; nothing here is fitted to the dev window's prices.

## License

MIT — see [LICENSE](LICENSE).
