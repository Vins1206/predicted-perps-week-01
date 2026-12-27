# AGENT.md: predicted-perps-week-01 entry

Notes for a coding agent maintaining this entry during the race window
(2026-12-26T23:48Z to 2027-01-02T23:48Z).

## Hard gates (never break these)

- Perpetuals only: every race order is `<BASE>-PERP.HYPERLIQUID` with
  `asset_class: "crypto"`. A single spot fill is out of class and voids the
  entry. The only spot order ever sent is the resting BTC-USD bind order
  (limit $1, never fills) already recorded in `PREDICTED.json`.
- Every race order carries `client_order_id = mf1.<commit8>.<n>` where
  commit8 is the submitted commit and n increases monotonically (persisted in
  the state file). At least 80% of accepted orders must stay tagged, and the
  window needs >= 10 fills. Do not add commits after trading starts: tags are
  bound to the submitted commit.
- One liquidation scores the entry at the MPPM floor (-100). Keep gross
  exposure at or below 1.0x equity and every order at or below 18% of equity
  (venue cap for opens is 25%).
- Keep the agent's custom display name and avatar set through the deadline.
- Never commit the agent API key, claim code, or state file. Secrets live
  outside the repository.

## Running the bot

`bot.py --once --live --secret-file <file> --commit8 <commit8>
--state-file <file>` runs one cycle: reads equity/positions from
api.predicted.gg, hourly candles and funding from Hyperliquid's public API,
computes slow-momentum targets, and trades toward them in clips. A scheduler
runs it every few hours; each run is idempotent thanks to hysteresis and the
persisted order counter. Dry run is the same command without `--live`.

## Scoring reminder

Rank is annualized MPPM(gamma=10) over UTC daily splits; paid places need
MPPM > 0. Steady small gains beat volatile ones: do not raise exposure to
chase a drawdown, and let the equity guards (halve at -3%, flatten at -6%)
do their work.
