# Prediction Market Mispricing Engine

A Python research project for collecting public Polymarket and Kalshi order books into SQLite, replaying stored snapshots, estimating executable binary arbitrage after visible costs, and reconciling paper fills each day.

The collector records **live snapshots from the moment it is started**. It does not backfill historical order books. Run it over time to build a replayable local history.

## Features

- Public REST discovery and snapshot collection for active binary markets on both venues.
- SQLite storage for market metadata and immutable YES/NO book snapshots.
- Same-market complete-set scan: buy YES and NO when the combined executable cost is below the $1 payout.
- Cross-venue scan using a curated mapping file. A mapping is a research assertion that both contracts have the same outcome and resolution rules.
- Depth-aware fills: walks visible asks and prices the requested paired size at VWAP.
- Net edge includes visible spread, book-walking slippage, and configurable estimated fees. Opportunities whose edge disappears after costs are labeled `FILTER`.
- Offline replay over any collected date range, opportunity CSV export, fractional Kelly paper sizing, seeded fill simulation, and daily expected-versus-simulated reconciliation.
- No trading credentials or live-order endpoints are used.

## Quick start

Requires Python 3.11 or newer. The runtime has no third-party dependencies.

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -e .
mispricing init
```

Collect 5,000 snapshots across up to 50 open markets on each venue. One database snapshot row contains both YES and NO books for one market; the target is the total number of market-time rows. With 100 markets discovered, the collector needs about 50 passes. The target is relative to the database's current row count.

```powershell
mispricing collect --polymarket-limit 50 --kalshi-limit 50 --target-snapshots 5000 --interval-seconds 5
```

The collector rediscovers active markets once at startup, then repeatedly fetches their current books. You can stop a run with `Ctrl+C`; the already saved rows remain available. API availability, market counts, rate limits, and connectivity determine how quickly a target is reached.

Scan the latest books for same-market complete sets:

```powershell
mispricing scan --contracts 10 --min-net-edge 0.01
```

## Cross-venue mappings

Market title similarity is not enough to establish an arbitrage. Resolution sources, deadlines, tie rules, and wording can differ. Export current inventory, compare the actual rules, and create `data/market_mappings.csv` with only reviewed pairs:

```powershell
mispricing export-markets --output data/market_inventory.csv
Copy-Item data/market_mappings.example.csv data/market_mappings.csv
```

CSV columns:

```csv
polymarket_id,kalshi_ticker,match_key,notes
<Polymarket condition ID>,<Kalshi ticker>,<stable short name>,<why their resolution rules match>
```

Then scan both cross-venue directions: Polymarket YES + Kalshi NO, and Polymarket NO + Kalshi YES.

```powershell
mispricing scan --mappings data/market_mappings.csv --contracts 10 --max-skew-seconds 30
```

The matcher assumes each mapping is the same binary proposition. It does not infer or reverse outcome semantics. Never add a pair until its rules have been reviewed.

## Replay and exports

Replay every stored snapshot chronologically, optionally with UTC bounds. Cross-venue snapshots are paired only when their capture times fall within `--max-skew-seconds`.

```powershell
mispricing scan --replay --since 2026-01-01 --until 2026-01-31 --mappings data/market_mappings.csv --output outputs/replay.csv
```

The resulting CSV has one candidate per strategy and capture time, including costs and per-contract net edge. The SQLite database remains the source of truth.

## Paper trading and reconciliation

Paper mode never submits orders. It estimates a fractional Kelly position from the paired bundle's entry cost and configurable probability that the $1 payout is valid, caps the size by displayed depth and a per-trade maximum, then simulates a full fill or no fill using a seeded random draw. Daily expected fills use `planned size × fill probability`; simulated fills use the actual seeded draw. These assumptions are stored with each row so the report can be audited.

```powershell
mispricing paper --mappings data/market_mappings.csv --contracts 10 --seed 42
mispricing report --day 2026-09-25
```

The bundled `config.json` includes a **100 bps notional fee estimate per venue** as a starting placeholder, plus conservative paper defaults. Actual venue fees can vary by market, account, and fee schedule; set the values from the applicable fee schedule before interpreting a signal. Override both venue fee estimates for a run with `--fee-bps`, or edit `fees_bps` in the config. Fee estimate per leg is `execution price × fee_bps / 10,000` per contract.

Spread and slippage are reported separately but are counted only once: the scanner starts from the midpoint edge, subtracts the ask-to-midpoint spread and VWAP-to-best-ask book-walking cost, and subtracts fee estimates. Therefore:

```text
net edge / contract = $1 payout - sum(executable leg VWAPs) - sum(estimated leg fees)
```

## Data model

- `markets`: venue identifiers, question, YES/NO asset IDs, and source metadata.
- `snapshots`: UTC capture time and complete YES/NO bid/ask levels as received and normalized.
- `opportunities`: gross midpoint edge, spread, slippage, estimated fees, executable size, and net edge.
- `paper_fills`: expected and simulated quantity/P&L, Kelly inputs, fill assumptions, and bankroll changes.

The default database is `data/markets.sqlite3` (ignored by Git because it can grow quickly). Use `--db PATH` to select another location.

## Commands

```text
mispricing init
mispricing collect [--polymarket-limit N] [--kalshi-limit N] [--cycles N | --target-snapshots N]
mispricing scan [--replay] [--since ISO] [--until ISO] [--mappings CSV] [--output CSV]
mispricing paper [--mappings CSV] [--bankroll AMOUNT] [--kelly-fraction 0..1]
mispricing report [--day YYYY-MM-DD]
mispricing export-markets [--output CSV]
```

Every command accepts `--db` and `--config`. `python -m mispricing_engine` can be used instead of the installed `mispricing` command.

## API references

- [Polymarket market discovery](https://docs.polymarket.com/market-data/discover-markets)
- [Polymarket public order books and batch endpoint](https://docs.polymarket.com/market-data/prices-order-books)
- [Kalshi market order book](https://docs.kalshi.com/api-reference/market/get-market-orderbook)
- [Kalshi batch market order books](https://docs.kalshi.com/api-reference/market/get-multiple-market-orderbooks)
- [Kalshi market listing](https://docs.kalshi.com/api-reference/market/get-markets)

## Git

The project is ready to commit and push. The SQLite database, virtual environment, and local mapping file are ignored; commit the code, config defaults, and example mapping template.

```powershell
git init
git add .
git commit -m "Build prediction market mispricing engine"
git remote add origin <your-repository-url>
git push -u origin main
```

## Scope and assumptions

This is an offline research and paper-trading tool, not an execution bot. Public book snapshots are point-in-time and can change before an order reaches a venue. The engine does not model queue priority, partial-fill dynamics, market impact beyond visible levels, settlement disputes, withdrawal/transfer costs, or all venue-specific fee rounding. A positive modeled edge is a candidate for review, not a guaranteed realized profit. Cross-venue results are only as valid as their manually reviewed contract mapping.
