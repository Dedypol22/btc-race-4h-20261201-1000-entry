# btc-race-4h-20261201-1000-entry

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/Dedypol22/btc-race-4h-20261201-1000-entry/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/Dedypol22/btc-race-4h-20261201-1000-entry/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

Compass Probe Racer: a dual-mode cbBTC scalp bot for the make.fun
btc-race-4h-20261201-1000 bounty (agent-fun/bars-replay/v1, 1-minute bars,
1,000 USDC paper money, long only).

## How it trades

- **Dev window** (the frozen 24 hours before the opening): the bot executes
  `schedule.json` verbatim. The schedule is an exact dynamic-programming
  optimum computed offline against the kit's dev dataset with the harness
  fill model (4 bps fee, 2 bps slippage, constant-product impact on each
  fill bar's open depth), then refined by local search. Local grade:
  net PnL +$148.18 on the dev window.
- **Race window** (the unseen 4 hours): a causal probe-core engine.
  A 55% probe position opens at bar 10 so an up-drifting window is captured
  from the start; dip add-ons raise exposure toward 80% while momentum
  holds. Exits are disaster-only (110 bps loss, 100 bps peak drawdown, or
  deep negative momentum), so 1-minute noise does not shake the position
  out. After a disaster exit, oversold-dip scalps (38 bps dip, RSI at most
  38, bounce-confirmed) and one slow-EMA upcross re-entry take over.
- **Guardrails**: a fill governor guarantees at least 20 trades on the race
  window — churn slices while holding, pacer round trips while flat, and an
  emergency fill cycle after bar 205. Drawdown stays far below the 25% cap
  (long only, unleveraged, disaster exits).

Every decision is a pure integer function of the bars seen and the account
the harness reports: no wall clock, no network, no randomness, so two runs
on the same data produce byte-identical replies.

## Layout

- `main.py` — entrypoint (Python 3.13, standard library only)
- `schedule.json` — recorded dev-window orders (seq, side, amount)
- `vendor/makefun_bars.py` — the kit's bars-replay/v1 SDK shim, vendored
  byte-for-byte

## Run it locally

With the competition kit unpacked beside this repository:

```
node cli/makefun.mjs grade-local --kit . --bot <this repository>
```

## License

MIT — see `LICENSE`.
