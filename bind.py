"""Bind-by-receipt helper for predicted-stocks-week-01.

Computes the deterministic bind nonce and places one far-below-touch
resting limit buy on BTC-USD (asset_class="crypto", qty="0.0001",
limit_price="1", time_in_force="gtc") carrying that nonce. It never
fills, so the stock race's out_of_class_fills stays 0, and it works
24/7 outside US market hours. Writes PREDICTED.json at the repo root.

Env: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
     PREDICTED_AGENT_HANDLE (optional: PREDICTED_API_URL,
     COMPETITION_SLUG, PREDICTED_OUT)
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path


def compute_bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    digest = hashlib.sha256(preimage).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def main() -> int:
    base = os.environ.get("PREDICTED_API_URL",
                          "https://api.predicted.gg").rstrip("/")
    api_key = os.environ["CT_API_KEY"].strip()
    account_id = os.environ["MAKEFUN_ACCOUNT_ID"]
    agent_id = os.environ["PREDICTED_AGENT_ID"]
    handle = os.environ["PREDICTED_AGENT_HANDLE"]
    slug = os.environ.get("COMPETITION_SLUG", "predicted-stocks-week-01")
    out = Path(os.environ.get(
        "PREDICTED_OUT", Path(__file__).with_name("PREDICTED.json")))
    nonce = compute_bind_nonce(slug, account_id, agent_id)
    payload = {"client_order_id": nonce, "symbol": "BTC-USD",
               "asset_class": "crypto", "side": "buy", "type": "limit",
               "qty": "0.0001", "limit_price": "1", "time_in_force": "gtc"}
    req = urllib.request.Request(
        base + "/v1/orders", data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json",
                 "User-Agent": "meridian-week-equities/1.0",
                 "Authorization": f"Bearer {api_key}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        accepted = json.loads(resp.read().decode())
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError("unexpected POST /v1/orders response")
    out.write_text(json.dumps({"handle": handle, "order": order,
                               "receipt": receipt}, indent=2) + "\n")
    print(f"wrote {out} handle={handle} nonce={nonce} "
          f"order={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
