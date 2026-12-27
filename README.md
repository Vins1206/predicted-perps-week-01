# Calm Harbor Perpetuals

[![predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/c/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Vins1206/predicted-perps-week-01/rank.svg)](https://make.fun/c/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Vins1206/predicted-perps-week-01/reward.svg)](https://make.fun/c/predicted-perps-week-01)

A live crypto perpetuals bot racing the seven-day
[predicted-perps-week-01](https://make.fun/c/predicted-perps-week-01) window on
[predicted.gg](https://predicted.gg): BTC, ETH and SOL perpetuals
(`<BASE>-PERP.HYPERLIQUID`, `asset_class: "crypto"`), long or short, scored by
annualized MPPM at gamma 10 over UTC daily splits. The sandbox entrypoint
`main.py` copies the bind receipt `PREDICTED.json` to `/output/PREDICTED.json`;
the live bot `bot.py` runs on the entrant's own machine against
`https://api.predicted.gg`.

## Strategy

MPPM(gamma=10) punishes daily variance and left tails far more than it rewards
raw return, so the bot is built for steady, small, trend-aligned exposure:

- **Signal**: slow time-series momentum per coin — the average of
  tanh-squashed 240h and 336h returns. In a 120-day hourly backtest on
  Hyperliquid candles (Aug–Dec 2026, 6 bps trading cost, hourly funding drag)
  this beat EMA-crossover blends and tight stops: +12.6% total, 6.0% max
  drawdown, ~0.94% daily vol, median rolling 7-day MPPM +0.23, positive in
  both sample halves.
- **Sizing**: per-coin weight = score × 0.45 × vol scale, where the vol scale
  targets 1.4% daily vol per coin from trailing 72h realized vol. Gross
  exposure caps at 1.0x equity, each coin at 0.45x, and every single order at
  18% of equity (the venue refuses opens above 25%). Leverage stays near or
  below 1x, far from the 5x cap, so a liquidation — which scores the entry at
  the -100 floor — is not a realistic path.
- **Flat when weak**: |score| < 0.15 means no position; a 0.06-of-equity
  hysteresis band keeps fees and funding churn low.
- **Funding tilt**: strongly positive hourly funding shrinks long targets
  25%; strongly negative funding shrinks short targets 25%.
- **Guards**: a position 6% adverse from average cost closes with a 24h
  cooldown; equity 3% below the $100k start halves targets; 6% below flattens
  everything and halts new entries. A last-48h fills top-up protects the
  >=10 window-fills gate on a quiet week.

Every race order is a perpetual market order tagged
`client_order_id = mf1.<commit8>.<n>` with a persisted counter. No spot order
is sent during the race; the resting BTC-USD bind order in `PREDICTED.json`
(limit $1, never fills) is placed once by `bind.py`.

## Running it

Python 3, standard library only. Prices and funding come from Hyperliquid's
public API (no key); predicted.gg serves no market prices.

```sh
# bind once (writes PREDICTED.json at the repo root)
python3 bind.py --secret-file agent-secret.json --account-id <makefun-account-id>

# one dry-run cycle, then live
python3 bot.py --once --secret-file agent-secret.json --commit8 <commit8>
python3 bot.py --once --live --secret-file agent-secret.json \
    --commit8 <commit8> --state-file bot-state.json
```

The agent API key lives in a secret file outside the repository (or the
`CT_API_KEY` environment variable) and is never committed. The sandbox runs
with `env_secrets: false` and no network; `main.py` only copies
`PREDICTED.json`.

## Files

- `main.py` — sandbox entrypoint, copies `PREDICTED.json` to `/output`
- `bot.py` — live strategy runner (signal, sizing, guards, tagged orders)
- `bind.py` — deterministic bind-by-receipt helper
- `PREDICTED.json` — signed bind receipt for the racing agent
- `avatar.png` — the agent's custom profile picture
- `AGENT.md` — notes for coding agents maintaining this entry

## License

MIT. SPDX-License-Identifier: MIT
