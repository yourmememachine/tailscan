# TailScan

**See which new Solana tokens are real — every risk claim shows its numbers.**

TailScan screens the long tail of Solana tokens — the thousands of new,
small pools where both the opportunity and the rugs live — using the
CoinGecko API as its primary data source. Every pool gets a transparent
risk report: a 0–100 score built from named signals, each shown with its
raw value and the reason it moved the score. No black box.

Built for the Long Tail Hackathon (CoinGecko API × Superteam).

## What it does

- **Discovery views** — Trending, New pools, Top gainers, and Graduating
  (young pools that have crossed real liquidity thresholds without tripping
  the risk gates).
- **Risk engine** — six deterministic signals per pool:
  liquidity depth (25 pts), pool age (15), 24h volume/liquidity ratio (15),
  FDV/market-cap dilution gap (15), buy share of trades (15), and 24h price
  momentum — where a parabolic move *loses* points, because late entries
  fund the exit (15). Bands: **Established ≥ 70 · Watch 40–69 ·
  High-risk < 40**. A signal with no data is reported as unavailable and
  left out of the score — a thin record cannot masquerade as a clean one.
  Every row and report also leads with a one-line **verdict** naming the
  signals that drive the score ("High-risk — negligible liquidity — exit
  may be impossible; under an hour old"), identical on the dashboard, the
  JSON API and the MCP payload.
- **Token page** — OHLCV chart, the full signal table, top-holder
  concentration when the API provides it, one-click handoffs to Jupiter
  (trade) and Solscan (inspect), and the live payload an AI agent receives
  from the MCP server for the same pool.
- **Calibration view** — real pools captured from the live API, scored by
  the shipped engine as of the capture moment: the discrimination is shown,
  not claimed.
- **MCP server** — `mcp_server.py` exposes `screen_pools` and
  `token_report` over stdio JSON-RPC, so an autonomous agent can screen
  before it swaps and get the evidence, not just a verdict.

## Run it

```bash
COINGECKO_API_KEY=<your key> python3 app.py --port 8790   # dashboard + API
python3 mcp_server.py                                     # MCP over stdio
python3 -m unittest discover -s tests                     # test suite
```

Python 3.10+, standard library only — nothing to install. Without a key
the app falls back to the public GeckoTerminal API (same CoinGecko
onchain data family, same payload shapes) and labels its source as such
on every payload; the Analyst key unlocks the Pro API and the gated
enrichment endpoints (top holders).

Deploy: any host that runs Python — set `COINGECKO_API_KEY` and `PORT`
in the environment (a Render web service works out of the box:
build command empty, start command `python3 app.py`).

Try the MCP server in five seconds (stdio JSON-RPC, no install):

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize"}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | python3 mcp_server.py
```

Rate behaviour: upstream calls are spaced at least 1.1s apart and cached
in memory (30s for pool lists, 120s for charts/trades, 300s for token
info/holders), so a burst of dashboard traffic costs a handful of API
calls — under load, a token page may take a few seconds while its
upstream calls queue behind the pacing.

## CoinGecko API endpoints used

Data by CoinGecko API. Primary source for all pool, token and chart data:

- `GET /onchain/networks/solana/trending_pools` — Trending view
- `GET /onchain/networks/solana/new_pools` — New pools + Graduating views
- `GET /onchain/networks/solana/pools/{pool_address}` — token report core
- `GET /onchain/networks/solana/pools/{pool_address}/ohlcv/hour` — chart
- `GET /onchain/networks/solana/pools/{pool_address}/trades` — recent
  trades summary (sample size, largest trade share, distinct wallets)
- `GET /onchain/networks/solana/tokens/{token_address}/top_holders` —
  holder concentration (Analyst plan)
- `GET /onchain/networks/solana/tokens/{token_address}/info` — token info

## Why heuristics, and why deterministic

A screener's score is a judgement, and judgements that cannot be audited
get gamed or distrusted. TailScan's weights are constants in one file,
identical for the dashboard, the API and the MCP server, and every score
ships with the raw values that produced it — so anyone can recompute any
score by hand, challenge any threshold, and get the same answer from
every surface. A learned model could not offer that: it would hide its
reasoning, drift with retraining, and disagree with itself across
surfaces. Where the data is thin, the score says so (a coverage discount
applies when fewer than four of the six signals have data) instead of
hiding behind a confident number. The weights are static on purpose:
regime-switching weights would make last week's score incomparable with
today's and would hide a second, unaudited model inside the thresholds —
the one place TailScan does adapt to a pool's youth is the age signal
itself, which is visible in every report.

## Honesty notes

Scores are heuristics from the constants in `tailscan/risk.py` — they are
disclosed here and in the code, they are not financial advice, and every
payload carries its data source and fetch time. Social links and metadata
that originate from token creators are self-reported and unverified.

## License

MIT
