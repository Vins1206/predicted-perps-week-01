"""Bind-by-receipt helper for predicted-perps-week-01 (Python 3, stdlib only).

Computes the deterministic bind nonce from the competition slug, the make.fun
account id and the predicted.gg agent id, places one far-below-touch resting
limit buy on BTC-USD (qty 0.0001 at $1, GTC, never fills) carrying that nonce
as client_order_id, and writes PREDICTED.json {handle, order, receipt} at the
repository root.

Environment (never commit keys):
  CT_API_KEY              predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID      make.fun account id
  PREDICTED_AGENT_ID      predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  predicted.gg agent handle
Or pass --secret-file with a JSON holding api_key/agent_id/handle, and
--account-id. PREDICTED_OUT overrides the output path.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import sys

from bot import http_json

SLUG = "predicted-perps-week-01"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode("utf-8")
    digest = hashlib.sha256(preimage).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--secret-file")
    parser.add_argument("--account-id", default=os.environ.get("MAKEFUN_ACCOUNT_ID", ""))
    parser.add_argument("--out", default=os.environ.get("PREDICTED_OUT", "PREDICTED.json"))
    args = parser.parse_args()

    api_key = os.environ.get("CT_API_KEY", "").strip()
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "").strip()
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "").strip()
    if args.secret_file:
        secret = json.loads(Path(args.secret_file).read_text(encoding="utf-8"))
        api_key = api_key or str(secret.get("api_key", ""))
        agent_id = agent_id or str(secret.get("agent_id", ""))
        handle = handle or str(secret.get("handle", ""))
    if not (api_key and agent_id and handle and args.account_id):
        print("missing api key / agent id / handle / account id", file=sys.stderr)
        return 2

    nonce = bind_nonce(SLUG, args.account_id.strip(), agent_id)
    order_request = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    accepted = http_json("https://api.predicted.gg/v1/orders", method="POST",
                         payload=order_request, api_key=api_key)
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print("unexpected /v1/orders response: no order/receipt", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.write_text(json.dumps({"handle": handle, "order": order, "receipt": receipt},
                              indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} handle={handle} nonce={nonce} order_id={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
