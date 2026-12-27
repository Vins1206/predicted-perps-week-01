"""Sandbox entrypoint for predicted-perps-week-01 (Python 3.13, stdlib only).

The make.fun sandbox is network-isolated and scores the signed predicted.gg
window bound by PREDICTED.json, so this entrypoint only copies that file from
the repository root (/bot) to /output/PREDICTED.json, byte for byte. The live
trading bot is bot.py, which runs on the entrant's own machine.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys

# The bind_file gate caps PREDICTED.json at 16,384 bytes of valid UTF-8 JSON
# holding a handle, an order and a signed receipt. Check that shape before
# copying so a truncated or wrong file fails loudly here instead of silently
# scoring zero; the copy itself stays byte-identical either way.
MAX_BIND_BYTES = 16_384


def check_bind_file(src: Path) -> str | None:
    try:
        raw = src.read_bytes()
    except OSError as exc:
        return f"cannot read {src}: {exc}"
    if len(raw) > MAX_BIND_BYTES:
        return f"PREDICTED.json is {len(raw)} bytes, over the {MAX_BIND_BYTES} cap"
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return f"PREDICTED.json is not valid UTF-8 JSON: {exc}"
    if not isinstance(doc, dict) or not doc.get("handle"):
        return "PREDICTED.json holds no agent handle"
    receipt = doc.get("receipt")
    if not isinstance(doc.get("order"), dict) or not isinstance(receipt, dict):
        return "PREDICTED.json holds no order/receipt pair"
    if not receipt.get("signature"):
        return "PREDICTED.json receipt carries no signature"
    return None


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    problem = check_bind_file(src)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    try:
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
