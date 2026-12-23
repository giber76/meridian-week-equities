"""Meridian Week Equities - live bot for predicted-stocks-week-01.

Five NYSE sessions: 2026-12-23, 12-24 (13:00 ET early close), 12-28,
12-29, 12-30. Scored by MPPM(gamma=10) over the five daily splits, so
the objective is steady positive daily returns with small variance,
not a lottery ticket: paid places need MPPM > 0 (beat cash).

Design (improved from the one-session Harbor Steady bot):
  * Universe of liquid index/sector ETFs + mega caps; relative-strength
    basket from intraday return, VWAP distance and 5-day momentum,
    inverse-volatility sized, single-name cap 8%, gross cap 55%.
  * Net exposure follows the SPY trend (long-biased in an uptrend,
    near-neutral when SPY is below VWAP on a red day). Shorts are the
    weakest below-VWAP names, capped smaller, never index ETFs.
  * Tranches at 10:00 / 11:30 / 13:30 ET (10:00 / 11:15 on the early
    close) so the open's noise is observed before full deployment.
  * Overnight: trim to a reduced long-only core (~45% of target, no
    shorts) 15 minutes before each close except the last session,
    keeping some overnight drift while cutting gap variance. Final
    session (Dec 30) flattens fully from 15:45 ET.
  * Daily risk locks, reset each session: flatten for the day at
    -0.30% day P&L; halve at +0.40%, quarter at +0.70% (lock a good
    MPPM day). Cumulative -0.70% stops the week (protect the floor).
    Per-position stop -1.4% from average cost.
  * Restart-safe: persistent state (order counter, day anchors,
    tranches done, locks) in BOT_STATE; a restarted process resumes
    the same day without re-placing tranches or reusing order ids.
  * Every race order: asset_class="stock", market, day, no extended
    hours, client_order_id="mf1.<commit8>.<n>" monotonic.

Env: CT_API_KEY, RACE_COMMIT8, LIVE=1 to trade (else dry-run),
BOT_STATE, PREDICTED_API_URL, ONCE=1 for one tick.
Paper money only; no keys are ever committed.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
API_KEY = os.environ.get("CT_API_KEY", "").strip()
COMMIT8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
LIVE = os.environ.get("LIVE", "") == "1"
STATE_PATH = Path(os.environ.get(
    "BOT_STATE", Path(__file__).with_name("bot-state.json")))

UNIVERSE = ["SPY", "QQQ", "IWM", "DIA", "XLK", "XLF", "XLE", "XLV",
            "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AVGO", "JPM"]
INDEX_ETFS = {"SPY", "QQQ", "DIA", "IWM"}
GROSS_CAP = 0.55
SINGLE_CAP = 0.08
SHORT_SINGLE_CAP = 0.05
MIN_ORDER_USD = 700.0
MAX_CHUNK_USD = 6000.0
DAY_DD_FLATTEN = -0.0030
WEEK_DD_STOP = -0.0070
STOP_LOSS = -0.014
PROFIT_HALVE = 0.0040
PROFIT_QUARTER = 0.0070
OVERNIGHT_SCALE = 0.45

# date -> (close (h,m) ET, tranches [((h,m), fraction)], is_final)
SESSIONS = {
    "2026-12-23": ((16, 0), [((10, 0), 0.55), ((11, 30), 0.85),
                              ((13, 30), 1.0)], False),
    "2026-12-24": ((13, 0), [((10, 0), 0.65), ((11, 15), 1.0)], False),
    "2026-12-28": ((16, 0), [((10, 0), 0.55), ((11, 30), 0.85),
                              ((13, 30), 1.0)], False),
    "2026-12-29": ((16, 0), [((10, 0), 0.55), ((11, 30), 0.85),
                              ((13, 30), 1.0)], False),
    "2026-12-30": ((16, 0), [((10, 0), 0.55), ((11, 30), 0.85),
                              ((13, 30), 1.0)], True),
}
OPEN_HM = (9, 30)


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def default_state() -> dict:
    return {"seq": 0, "start_equity": None, "peak_equity": None,
            "week_stopped": False, "day": None, "day_start_equity": None,
            "day_locked": False, "tranches_done": [], "overnight_done": []}


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            state = default_state()
            state.update(json.loads(STATE_PATH.read_text()))
            return state
        except Exception:
            pass
    return default_state()


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_PATH)


def api(method: str, path: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Accept": "application/json",
                 "Content-Type": "application/json",
                 "User-Agent": "meridian-week-equities/1.0",
                 "Authorization": f"Bearer {API_KEY}"})
    last_exc: Exception | None = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")
            raise RuntimeError(
                f"HTTP {exc.code} {method} {path}: {body[:300]}") from exc
        except Exception as exc:
            last_exc = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{method} {path}: {last_exc}")


def yahoo_bars(symbol: str) -> dict | None:
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           f"{urllib.parse.quote(symbol)}?interval=5m&range=5d"
           "&includePrePost=false")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            doc = json.loads(resp.read().decode())
        result = doc["chart"]["result"][0]
        quote = result["indicators"]["quote"][0]
        bars = [(t, c, v or 0) for t, c, v in zip(
            result["timestamp"], quote["close"], quote["volume"]) if c]
        if not bars:
            return None
        meta = result.get("meta", {})
        return {"bars": bars,
                "last": float(meta.get("regularMarketPrice") or bars[-1][1])}
    except Exception as exc:
        log(f"price feed {symbol}: {exc}")
        return None


def features(symbol: str, data: dict, today_et: str) -> dict | None:
    bars = data["bars"]
    todays = [(t, c, v) for t, c, v in bars
              if datetime.fromtimestamp(t, ET).strftime("%Y-%m-%d") == today_et]
    if len(todays) < 3:
        return None
    open_px, last = todays[0][1], data["last"]
    prior = [(t, c, v) for t, c, v in bars
             if datetime.fromtimestamp(t, ET).strftime("%Y-%m-%d") < today_et]
    prev_close = prior[-1][1] if prior else open_px
    vol = sum(v for _, _, v in todays)
    vwap = (sum(c * v for _, c, v in todays) / vol) if vol > 0 else open_px
    mom5 = last / bars[0][1] - 1.0 if bars[0][1] else 0.0
    rets = [math.log(todays[i][1] / todays[i - 1][1])
            for i in range(1, len(todays))]
    vol5 = math.sqrt(sum(r * r for r in rets) / len(rets)) if rets else 0.001
    return {"symbol": symbol, "last": last,
            "ret_open": last / open_px - 1.0,
            "ret_day": last / prev_close - 1.0 if prev_close else 0.0,
            "vwap_dist": last / vwap - 1.0 if vwap else 0.0,
            "mom5": mom5, "vol5": max(vol5, 0.0004)}


def target_weights(feats: dict[str, dict]) -> dict[str, float]:
    if "SPY" not in feats or len(feats) < 8:
        return {}
    spy = feats["SPY"]
    trend = (0.5 * math.tanh(spy["vwap_dist"] / 0.0015)
             + 0.5 * math.tanh(spy["ret_day"] / 0.004))
    net_target = 0.22 + 0.22 * trend          # 0.00 .. +0.44
    long_budget = max(0.06, (GROSS_CAP + net_target) / 2)
    short_budget = max(0.0, GROSS_CAP - long_budget)
    scored = []
    for f in feats.values():
        score = (2.0 * f["ret_open"] + 0.6 * f["mom5"] / 5.0
                 + 1.0 * f["vwap_dist"]) / (f["vol5"] * 40.0)
        scored.append((score, f))
    scored.sort(key=lambda x: x[0], reverse=True)
    weights: dict[str, float] = {}
    longs = [f for s, f in scored if s > 0 and f["vwap_dist"] > -0.0005][:7]
    shorts = [f for s, f in reversed(scored)
              if s < 0 and f["vwap_dist"] < 0.0005
              and f["symbol"] not in INDEX_ETFS][:4]
    if longs:
        raw = {f["symbol"]: 1.0 / f["vol5"] for f in longs}
        tot = sum(raw.values())
        for sym, w in raw.items():
            weights[sym] = min(SINGLE_CAP, long_budget * w / tot)
    if shorts and short_budget > 0.02:
        raw = {f["symbol"]: 1.0 / f["vol5"] for f in shorts}
        tot = sum(raw.values())
        for sym, w in raw.items():
            weights[sym] = -min(SHORT_SINGLE_CAP, short_budget * w / tot)
    return weights


def place_order(state: dict, symbol: str, side: str,
                notional: float | None = None,
                qty: float | None = None) -> bool:
    state["seq"] += 1
    cid = f"mf1.{COMMIT8}.{state['seq']}"
    payload: dict = {"client_order_id": cid, "symbol": symbol,
                     "asset_class": "stock", "side": side, "type": "market",
                     "time_in_force": "day", "extended_hours": False}
    if qty is not None:
        payload["qty"] = f"{qty:.6f}"
    else:
        payload["notional"] = f"{notional:.2f}"
    if not LIVE:
        log(f"DRY-RUN {side} {symbol} "
            f"{payload.get('notional') or payload.get('qty')} id={cid}")
        save_state(state)
        return True
    try:
        accepted = api("POST", "/v1/orders", payload)
    except Exception as exc:
        log(f"ORDER FAILED {side} {symbol} id={cid}: {exc}")
        save_state(state)
        return False
    order = accepted.get("order", {})
    log(f"{side} {symbol} {payload.get('notional') or payload.get('qty')} "
        f"id={cid} status={order.get('status')} "
        f"filled={order.get('filled_qty')}")
    save_state(state)
    return True


def get_positions() -> dict[str, dict]:
    doc = api("GET", "/v1/positions")
    return {p["symbol"]: p for p in doc.get("items", [])
            if float(p.get("qty") or 0) != 0}


def flatten(state: dict, positions: dict[str, dict],
            fraction: float = 1.0) -> None:
    for sym, pos in sorted(positions.items()):
        qty = float(pos["qty"])
        close_qty = abs(qty) * fraction
        if close_qty <= 0:
            continue
        side = "sell" if qty > 0 else "buy"
        price = float(pos.get("mark_price") or pos.get("avg_cost") or 0) or 1.0
        remaining = close_qty
        while remaining > 1e-9:
            chunk_qty = min(remaining, MAX_CHUNK_USD / price)
            if not place_order(state, sym, side, qty=chunk_qty):
                break
            remaining -= chunk_qty


def rebalance(state: dict, equity: float, positions: dict[str, dict],
              weights: dict[str, float], scale: float,
              prices: dict[str, float]) -> None:
    targets = {s: w * scale * equity for s, w in weights.items()}
    for sym in sorted(set(targets) | set(positions)):
        pos = positions.get(sym)
        cur_qty = float(pos["qty"]) if pos else 0.0
        price = prices.get(sym) or (
            float(pos["mark_price"]) if pos and pos.get("mark_price") else None)
        if not price:
            continue
        delta = targets.get(sym, 0.0) - cur_qty * price
        if abs(delta) < MIN_ORDER_USD:
            continue
        side = "buy" if delta > 0 else "sell"
        remaining = abs(delta)
        while remaining >= MIN_ORDER_USD * 0.6:
            chunk = min(remaining, MAX_CHUNK_USD)
            if not place_order(state, sym, side, notional=chunk):
                break
            remaining -= chunk
            time.sleep(0.4)


def fetch_feats(today: str) -> tuple[dict, dict]:
    feats, prices = {}, {}
    for sym in UNIVERSE:
        data = yahoo_bars(sym)
        if data:
            prices[sym] = data["last"]
            f = features(sym, data, today)
            if f:
                feats[sym] = f
    return feats, prices


def tick(state: dict) -> None:
    now_et = datetime.now(ET)
    today = now_et.strftime("%Y-%m-%d")
    hm = (now_et.hour, now_et.minute)
    account = api("GET", "/v1/account")
    equity = float(account["equity"])
    if state["start_equity"] is None:
        state["start_equity"] = equity
        state["peak_equity"] = equity
        log(f"start equity {equity:.2f}")
    state["peak_equity"] = max(state["peak_equity"] or equity, equity)
    week_pnl = equity / state["start_equity"] - 1.0
    positions = get_positions()
    log(f"tick {today} ET {now_et:%H:%M} equity={equity:.2f} "
        f"week={week_pnl * 100:+.3f}% positions="
        f"{ {s: p['qty'] for s, p in positions.items()} }")

    if today not in SESSIONS:
        log("not a race session day; waiting")
        save_state(state)
        return
    close_hm, tranches, is_final = SESSIONS[today]
    if state["day"] != today:
        state["day"] = today
        state["day_start_equity"] = equity
        state["day_locked"] = False
        log(f"new session {today}: day anchor {equity:.2f} "
            f"close {close_hm} final={is_final}")
    day_pnl = equity / state["day_start_equity"] - 1.0

    if hm < OPEN_HM or hm >= close_hm:
        log("outside regular session; waiting")
        save_state(state)
        return
    if state["week_stopped"]:
        save_state(state)
        return
    if week_pnl <= WEEK_DD_STOP:
        log("week drawdown stop: flattening all, done for the week")
        flatten(state, positions)
        state["week_stopped"] = True
        save_state(state)
        return
    if state["day_locked"]:
        save_state(state)
        return
    if day_pnl <= DAY_DD_FLATTEN:
        log(f"day drawdown lock ({day_pnl * 100:+.3f}%): flatten today")
        flatten(state, positions)
        state["day_locked"] = True
        save_state(state)
        return

    # End of session: final day flattens; other days trim to overnight core.
    trim_hm = (close_hm[0] - 1, 45) if close_hm == (16, 0) else (12, 45)
    if hm >= trim_hm and today not in state["overnight_done"]:
        if is_final:
            log("final session: flattening all")
            flatten(state, positions)
            state["day_locked"] = True
        else:
            log("trimming to overnight long-only core")
            shorts = {s: p for s, p in positions.items()
                      if float(p["qty"]) < 0}
            longs = {s: p for s, p in positions.items()
                     if float(p["qty"]) > 0}
            flatten(state, shorts, 1.0)
            flatten(state, longs, 1.0 - OVERNIGHT_SCALE)
        state["overnight_done"].append(today)
        save_state(state)
        return
    if hm >= trim_hm:
        save_state(state)
        return

    # Per-position stops.
    for sym, pos in list(positions.items()):
        qty, avg = float(pos["qty"]), float(pos.get("avg_cost") or 0)
        mark = float(pos["mark_price"]) if pos.get("mark_price") else None
        if avg and mark:
            ret = (mark / avg - 1.0) * (1 if qty > 0 else -1)
            if ret <= STOP_LOSS:
                log(f"stop-loss {sym} ret={ret * 100:.2f}%")
                flatten(state, {sym: pos})
                positions.pop(sym, None)

    due = None
    for (th, tm), frac in tranches:
        key = f"{today} {th:02d}:{tm:02d}"
        if hm >= (th, tm) and key not in state["tranches_done"]:
            due = (key, frac)
    if due is None:
        save_state(state)
        return
    feats, prices = fetch_feats(today)
    weights = target_weights(feats)
    if not weights:
        log("no usable features yet; retry next tick")
        save_state(state)
        return
    scale = due[1]
    if day_pnl >= PROFIT_QUARTER:
        scale *= 0.25
        log("profit quarter: exposure x0.25")
    elif day_pnl >= PROFIT_HALVE:
        scale *= 0.5
        log("profit halve: exposure x0.5")
    log(f"tranche {due[0]} scale={scale:.2f} day={day_pnl * 100:+.3f}% "
        f"weights={ {s: round(w, 4) for s, w in sorted(weights.items())} }")
    rebalance(state, equity, positions, weights, scale, prices)
    state["tranches_done"].append(due[0])
    save_state(state)


def main() -> int:
    if not API_KEY:
        print("CT_API_KEY is required", file=sys.stderr)
        return 1
    if len(COMMIT8) != 8:
        print("RACE_COMMIT8 (8 hex chars) is required", file=sys.stderr)
        return 1
    state = load_state()
    log(f"Meridian Week Equities bot live={LIVE} commit8={COMMIT8} "
        f"seq={state['seq']}")
    while True:
        try:
            tick(state)
        except Exception as exc:
            log(f"tick error: {exc}")
        if os.environ.get("ONCE") == "1":
            break
        time.sleep(120)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
