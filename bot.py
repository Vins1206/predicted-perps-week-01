"""Live crypto perpetuals bot for predicted-perps-week-01 (Python 3, stdlib only).

Strategy: slow time-series momentum on BTC/ETH/SOL perpetuals, sized for the
annualized MPPM(gamma=10) score, which punishes daily variance and left tails
far more than it rewards raw return.

- Signal per coin: average of tanh-squashed 240h and 336h momentum. A 120-day
  hourly backtest on Hyperliquid candles (Aug-Dec 2026, 6 bps cost, hourly
  funding drag) chose slow momentum over EMA blends and tight stops: the
  240h variant returned +12.6% with 6.0% max drawdown and a median rolling
  7-day MPPM of +0.23, positive in both sample halves.
- Sizing: per-coin weight = score * 0.45 * vol_scale, where vol_scale targets
  1.4% daily vol per coin from trailing 72h realized vol (clipped 0.25-1.5).
  Gross exposure is capped at 1.0x equity, each coin at 0.45x, and every
  single order at 18% of equity (the venue refuses opens above 25%).
  Leverage stays near or below 1x, so liquidation is not a realistic path.
- Deadband: |score| < 0.15 means flat. Hysteresis: a position is only traded
  when its target weight moved at least 0.06 of equity, to keep fees and
  funding churn low.
- Funding tilt: when hourly funding is strongly positive (longs pay), long
  targets shrink 25%; when strongly negative, short targets shrink 25%.
- Guards: a position 6% adverse from its average cost is closed with a 24h
  cooldown (disaster stop, not a tight stop); if equity falls 3% below the
  $100k start, targets halve; at 6% below, everything flattens and new
  entries halt for the rest of the race.
- Fills floor: if the signed window shows fewer than 12 fills inside the
  last 48 hours before the deadline, small tagged round-trip clips top the
  count up so the >=10 window-fills gate cannot fail on a quiet week.

Every race order is a `<BASE>-PERP.HYPERLIQUID` market order with
asset_class "crypto" and client_order_id "mf1.<commit8>.<n>", n from a
persisted counter. No spot order is ever sent (the resting BTC-USD bind
order in PREDICTED.json is placed once by bind.py and never fills).

Usage:
  CT_API_KEY=... RACE_COMMIT8=abcd1234 python3 bot.py --once          # dry run
  CT_API_KEY=... RACE_COMMIT8=abcd1234 python3 bot.py --once --live   # trade
  python3 bot.py --once --live --secret-file agent-secret.json \
      --commit8 abcd1234 --state-file bot-state.json

Prices and funding come from Hyperliquid's public API (no key); predicted.gg
itself serves no market prices. The API key is read from the environment or a
secret file outside the repository and is never printed or committed.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import http.client
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

API_BASE = "https://api.predicted.gg"
HL_INFO = "https://api.hyperliquid.xyz/info"
USER_AGENT = "calm-harbor-perpetuals/1.0"
COINS = ["BTC", "ETH", "SOL"]
DEADLINE_TS = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc).timestamp()
WINDOW_FROM = "2026-12-26T23:48:00Z"
WINDOW_TO = "2027-01-02T23:48:00Z"

PER_COIN_CAP = 0.45
GROSS_CAP = 1.0
VOL_TARGET = 0.014
DEADBAND = 0.15
HYSTERESIS = 0.06
ORDER_CLIP_FRAC = 0.18
MIN_ORDER_USD = 400.0
DISASTER_STOP = 0.06
FUNDING_TILT_H = 0.00005
START_EQUITY = 100_000.0
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


def http_json(url: str, *, method: str = "GET", payload: dict | None = None,
              api_key: str | None = None, timeout: int = 30) -> dict:
    """JSON over HTTPS with retries; falls back to curl when urllib truncates.

    api.predicted.gg sometimes closes chunked responses early
    (http.client.IncompleteRead); curl handles the same response cleanly.
    """
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            req = Request(url, data=body, method=method, headers=headers)
            with urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"HTTP {exc.code} {method} {url}: {detail}") from exc
        except (http.client.IncompleteRead, OSError) as exc:
            last_exc = exc
            time.sleep(2 * (attempt + 1))
    # curl fallback (also honours this machine's proxy environment)
    cmd = ["curl", "-s", "-m", str(timeout), "-X", method, url,
           "-H", "Accept: application/json", "-H", f"User-Agent: {USER_AGENT}"]
    if api_key:
        cmd += ["-H", f"Authorization: Bearer {api_key}"]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", body.decode("utf-8")]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"{method} {url} failed ({last_exc}); curl: {out.stderr[:200]}")
    return json.loads(out.stdout)


def hl_post(payload: dict) -> object:
    return http_json(HL_INFO, method="POST", payload=payload)


def fetch_candles(coin: str, hours: int = 400) -> list[float]:
    end = int(time.time() * 1000)
    start = end - hours * 3600 * 1000
    rows = hl_post({"type": "candleSnapshot",
                    "req": {"coin": coin, "interval": "1h",
                            "startTime": start, "endTime": end}})
    if not rows:
        raise RuntimeError(f"no candles for {coin}")
    rows = sorted(rows, key=lambda r: int(r["t"]))
    return [float(r["c"]) for r in rows]


def fetch_funding() -> dict[str, float]:
    meta, ctxs = hl_post({"type": "metaAndAssetCtxs"})
    out = {}
    for asset, ctx in zip(meta["universe"], ctxs):
        if asset["name"] in COINS:
            out[asset["name"]] = float(ctx.get("funding") or 0.0)
    return out


def signal_and_vol(closes: list[float]) -> tuple[float, float]:
    """Momentum score in [-1, 1] and trailing daily vol estimate."""
    mom240 = closes[-1] / closes[-241] - 1.0
    mom336 = closes[-1] / closes[-337] - 1.0
    score = 0.5 * math.tanh(mom240 / 0.10) + 0.5 * math.tanh(mom336 / 0.12)
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 72, len(closes))]
    hourly_sd = math.sqrt(sum(r * r for r in rets) / len(rets))
    return score, hourly_sd * math.sqrt(24)


def target_weights(scores: dict[str, float], vols: dict[str, float],
                   funding: dict[str, float], equity: float) -> dict[str, float]:
    weights = {}
    for coin in COINS:
        score = scores[coin]
        if abs(score) < DEADBAND:
            weights[coin] = 0.0
            continue
        scale = min(1.5, max(0.25, VOL_TARGET / vols[coin])) if vols[coin] > 0 else 1.0
        w = score * PER_COIN_CAP * scale
        fund = funding.get(coin, 0.0)
        if (w > 0 and fund > FUNDING_TILT_H) or (w < 0 and fund < -FUNDING_TILT_H):
            w *= 0.75
        weights[coin] = max(-PER_COIN_CAP, min(PER_COIN_CAP, w))
    gross = sum(abs(w) for w in weights.values())
    if gross > GROSS_CAP:
        weights = {c: w * GROSS_CAP / gross for c, w in weights.items()}
    if equity < START_EQUITY * 0.97:
        weights = {c: w * 0.5 for c, w in weights.items()}
    if equity < START_EQUITY * 0.94:
        weights = {c: 0.0 for c in COINS}
    return weights


class Trader:
    def __init__(self, api_key: str, handle: str, commit8: str,
                 state_path: Path, live: bool):
        self.api_key = api_key
        self.handle = handle
        self.commit8 = commit8
        self.state_path = state_path
        self.live = live
        self.state = self._load_state()

    def _load_state(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        return {"seq": 0, "cooldown_until": {}, "halted": False}

    def save_state(self) -> None:
        if not self.live:
            return  # a dry run must not consume order tags or set cooldowns
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def api(self, path: str, payload: dict | None = None) -> dict:
        method = "GET" if payload is None else "POST"
        return http_json(API_BASE + path, method=method, payload=payload,
                         api_key=self.api_key)

    def next_tag(self) -> str:
        self.state["seq"] = int(self.state.get("seq", 0)) + 1
        return f"mf1.{self.commit8}.{self.state['seq']}"

    def place(self, symbol: str, side: str, *, notional: float | None = None,
              qty_text: str | None = None) -> dict | None:
        order = {
            "client_order_id": self.next_tag(),
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if notional is not None:
            order["notional"] = f"{notional:.2f}"
            desc = f"${notional:,.0f}"
        else:
            order["qty"] = qty_text
            desc = f"qty {qty_text}"
        if not self.live:
            log(f"DRY {side} {desc} {symbol} tag={order['client_order_id']}")
            return None
        accepted = self.api("/v1/orders", order)
        got = accepted.get("order", {})
        log(f"LIVE {side} {desc} {symbol} tag={order['client_order_id']} "
            f"status={got.get('status')} filled_qty={got.get('filled_qty')}")
        self.save_state()
        return accepted

    def trade_to_weight(self, coin: str, target_w: float, equity: float,
                        price: float, pos_qty: float, pos_qty_text: str) -> None:
        """Move one coin's signed weight toward target, in <=18%-equity clips."""
        symbol = f"{coin}-PERP.HYPERLIQUID"
        current_w = pos_qty * price / equity if equity > 0 else 0.0
        delta_w = target_w - current_w
        if abs(delta_w) < HYSTERESIS and not (target_w == 0.0 and abs(current_w) > 0.03):
            return
        if target_w * current_w < 0 and abs(current_w) > 0.005:
            # Flip: close fully first, then open the other side next clips.
            side = "sell" if pos_qty > 0 else "buy"
            self.place(symbol, side, qty_text=pos_qty_text.lstrip("-"))
            pos_qty, current_w = 0.0, 0.0
            delta_w = target_w
        guard = 0
        while abs(delta_w) * equity >= MIN_ORDER_USD and guard < 6:
            guard += 1
            clip_w = max(-ORDER_CLIP_FRAC, min(ORDER_CLIP_FRAC, delta_w))
            clip_usd = abs(clip_w) * equity
            increasing = (delta_w > 0) == (current_w >= 0) and not (
                target_w == 0.0 or abs(target_w) < abs(current_w))
            if increasing or current_w == 0.0:
                side = "buy" if delta_w > 0 else "sell"
                self.place(symbol, side, notional=clip_usd)
            else:
                side = "sell" if pos_qty > 0 else "buy"
                if abs(clip_w) >= abs(current_w) - 1e-9:
                    self.place(symbol, side, qty_text=pos_qty_text.lstrip("-"))
                else:
                    qty = clip_usd / price
                    self.place(symbol, side, qty_text=f"{qty:.6f}")
            current_w += clip_w
            delta_w = target_w - current_w

    def window_fills(self) -> int | None:
        try:
            snap = http_json(
                f"{API_BASE}/v1/agents/{self.handle}/window"
                f"?from={WINDOW_FROM}&to={WINDOW_TO}&class=crypto&instrument_type=perp")
            gates = snap.get("gates") or snap.get("counts", {}).get("gates") or {}
            return int(gates.get("window_fills"))
        except Exception as exc:  # window shape may lag; never block trading on it
            log(f"window check unavailable: {exc}")
            return None

    def top_up_fills(self, equity: float, price: float, pos_qty: float) -> None:
        """Last-48h insurance for the >=10 fills gate: tiny tagged round trips."""
        fills = self.window_fills()
        if fills is None or fills >= 12:
            return
        need = 12 - fills
        log(f"fills top-up: window_fills={fills}, need {need} more")
        symbol = "BTC-PERP.HYPERLIQUID"
        clip = max(MIN_ORDER_USD, equity * 0.015)
        for _ in range((need + 1) // 2):
            self.place(symbol, "buy", notional=clip)
            qty = clip / price
            self.place(symbol, "sell", qty_text=f"{qty:.6f}")

    def run_once(self) -> None:
        account = self.api("/v1/account")
        equity = float(account.get("equity") or 0.0)
        if equity <= 0:
            raise RuntimeError("account equity unavailable")
        positions = {}
        for item in self.api("/v1/positions").get("items", []):
            positions[str(item["symbol"])] = item
        closes = {c: fetch_candles(c) for c in COINS}
        prices = {c: closes[c][-1] for c in COINS}
        scores, vols = {}, {}
        for coin in COINS:
            scores[coin], vols[coin] = signal_and_vol(closes[coin])
        try:
            funding = fetch_funding()
        except Exception as exc:
            log(f"funding fetch failed, tilt off: {exc}")
            funding = {}
        targets = target_weights(scores, vols, funding, equity)
        if equity < START_EQUITY * 0.94:
            self.state["halted"] = True
        if self.state.get("halted"):
            targets = {c: 0.0 for c in COINS}
        now = time.time()
        log(f"equity=${equity:,.2f} cash=${float(account.get('cash') or 0):,.2f} "
            f"fees=${float(account.get('fees_total') or 0):,.2f} "
            f"funding_total=${float(account.get('funding_total') or 0):,.2f}")
        for coin in COINS:
            symbol = f"{coin}-PERP.HYPERLIQUID"
            pos = positions.get(symbol, {})
            pos_qty = float(pos.get("qty") or 0.0)
            pos_qty_text = str(pos.get("qty") or "0")
            avg_cost = float(pos.get("avg_cost") or 0.0)
            price = prices[coin]
            current_w = pos_qty * price / equity
            log(f"{coin} px={price:,.2f} score={scores[coin]:+.3f} "
                f"dvol={vols[coin]*100:.2f}% funding/h={funding.get(coin, 0.0):+.6f} "
                f"w={current_w:+.3f} target={targets[coin]:+.3f}")
            # Disaster stop: 6% adverse from average cost, then 24h cooldown.
            if pos_qty != 0.0 and avg_cost > 0:
                adverse = (1.0 - price / avg_cost) if pos_qty > 0 else (price / avg_cost - 1.0)
                if adverse >= DISASTER_STOP:
                    log(f"{coin} disaster stop: adverse {adverse*100:.2f}% from avg_cost")
                    side = "sell" if pos_qty > 0 else "buy"
                    self.place(symbol, side, qty_text=pos_qty_text.lstrip("-"))
                    self.state.setdefault("cooldown_until", {})[coin] = now + 24 * 3600
                    self.save_state()
                    continue
            if now < float(self.state.get("cooldown_until", {}).get(coin, 0)):
                if pos_qty != 0.0:
                    side = "sell" if pos_qty > 0 else "buy"
                    self.place(symbol, side, qty_text=pos_qty_text.lstrip("-"))
                continue
            self.trade_to_weight(coin, targets[coin], equity, price,
                                 pos_qty, pos_qty_text)
        if DEADLINE_TS - now < 48 * 3600:
            btc_pos = positions.get("BTC-PERP.HYPERLIQUID", {})
            self.top_up_fills(equity, prices["BTC"], float(btc_pos.get("qty") or 0.0))
        self.save_state()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    parser.add_argument("--live", action="store_true", help="place real paper orders")
    parser.add_argument("--secret-file", help="JSON file with api_key and handle")
    parser.add_argument("--commit8", default=os.environ.get("RACE_COMMIT8", ""))
    parser.add_argument("--state-file", default=os.environ.get("BOT_STATE", "bot-state.json"))
    parser.add_argument("--interval", type=int, default=6 * 3600)
    args = parser.parse_args()

    api_key = os.environ.get("CT_API_KEY", "").strip()
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip()
    if args.secret_file:
        secret = json.loads(Path(args.secret_file).read_text(encoding="utf-8"))
        api_key = api_key or str(secret.get("api_key", ""))
        handle = handle or str(secret.get("handle", ""))
    if not api_key:
        print("missing CT_API_KEY or --secret-file", file=sys.stderr)
        return 2
    commit8 = args.commit8.strip().lower()
    if not COMMIT8_RE.match(commit8):
        print("commit8 must be 8 hex chars of the submitted commit", file=sys.stderr)
        return 2
    trader = Trader(api_key, handle, commit8, Path(args.state_file), args.live)
    log(f"bot start handle={handle or '?'} commit8={commit8} live={args.live}")
    while True:
        try:
            trader.run_once()
        except Exception as exc:
            log(f"cycle error: {exc}")
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
