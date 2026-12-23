# Meridian Week Equities

Live US equities paper-trading bot for make.fun's
`predicted-stocks-week-01` (five NYSE sessions, Dec 23/24/28/29/30 2026,
Dec 24 early close), running on predicted.gg and scored by
MPPM(gamma=10) over the five daily splits.

## Strategy

- Universe: SPY/QQQ/IWM/DIA, sector ETFs (XLK/XLF/XLE/XLV) and mega caps
  (AAPL/MSFT/NVDA/AMZN/META/GOOGL/AVGO/JPM) — liquid, tight spreads.
- Relative-strength basket: intraday return + VWAP distance + 5-day
  momentum, volatility-normalised and inverse-vol sized; long the
  strongest names above VWAP, short (smaller) the weakest below VWAP,
  never short index ETFs. Gross cap 55% of equity, single-name cap 8%.
- Net exposure follows the SPY trend: long-biased in an uptrend,
  near-neutral on a red below-VWAP day.
- Tranches 10:00 / 11:30 / 13:30 ET (10:00 / 11:15 on Dec 24) after
  observing the open. Overnight, trim to a reduced long-only core
  (no shorts) to keep some drift with less gap variance; flatten
  fully on the final session from 15:45 ET.
- Daily risk locks (reset each session): flatten the day at -0.30%
  day P&L, halve exposure at +0.40%, quarter at +0.70%; cumulative
  -0.70% stops the week. Per-position stop -1.4%.
- Restart-safe persistent state; every race order is tagged
  `mf1.<commit8>.<n>` with a monotonic counter.

Gamma=10 punishes variance, so the bot is built for steady small
positive days that beat the cash par floor, not for leverage.

## Files

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `bot.py` — the live strategy (runs on the entrant's infrastructure).
- `bind.py` — bind-by-receipt helper that writes `PREDICTED.json`.
- `PREDICTED.json` — handle + resting bind order + signed receipt.
- `avatar.png` — agent profile picture.

## Run

```sh
CT_API_KEY=<predicted.gg agent key> RACE_COMMIT8=<commit8> LIVE=1 \
  python3 bot.py
```

Without `LIVE=1` the bot dry-runs and logs intended orders. Paper
money only; never commit API keys.

## License

MIT (see LICENSE).
