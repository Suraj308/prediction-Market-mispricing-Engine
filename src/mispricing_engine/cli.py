"""Command-line interface for collection, replay, analysis, and paper trading."""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .analysis import scan_database
from .database import Database, load_mappings
from .http import ApiError
from .models import Market, ZERO
from .paper import simulate_paper_fills
from .reports import export_inventory, print_daily_report, print_opportunities, write_opportunities_csv
from .venues import (
    discover_kalshi,
    discover_polymarket,
    fetch_kalshi_snapshots,
    fetch_polymarket_snapshots,
)


def _decimal_arg(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"Expected a decimal, got {value!r}") from exc
    if not result.is_finite():
        raise argparse.ArgumentTypeError("Value must be finite")
    return result


def _load_config(path: str) -> dict[str, Any]:
    config_path = Path(path)
    if not config_path.exists():
        return {}
    with config_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("Config file must contain a JSON object")
    return data


def _db_path(cli_value: str | None, config: dict[str, Any]) -> str:
    return cli_value or str(config.get("database") or "data/markets.sqlite3")


def _fee_config(config: dict[str, Any], override: Decimal | None) -> dict[str, Decimal]:
    raw = config.get("fees_bps", {})
    if override is not None:
        return {"polymarket": override, "kalshi": override}
    return {
        "polymarket": Decimal(str(raw.get("polymarket", 0))),
        "kalshi": Decimal(str(raw.get("kalshi", 0))),
    }


def _add_common_db(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--db", help="SQLite database path (default: config.json setting)")
    parser.add_argument("--config", default="config.json", help="JSON settings file")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mispricing",
        description="Collect public prediction-market books, replay them, and paper-trade net opportunities.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    init_cmd = commands.add_parser("init", help="Create the SQLite database and schema")
    _add_common_db(init_cmd)

    collect = commands.add_parser("collect", help="Collect current public order-book snapshots")
    _add_common_db(collect)
    collect.add_argument("--polymarket-limit", type=int, default=50, help="Active Polymarket markets to watch")
    collect.add_argument("--kalshi-limit", type=int, default=50, help="Open Kalshi markets to watch")
    collect.add_argument("--cycles", type=int, default=1, help="Number of collection passes")
    collect.add_argument("--target-snapshots", type=int, help="Stop after this many new snapshot rows")
    collect.add_argument("--interval-seconds", type=float, default=5.0, help="Delay between passes")

    scan = commands.add_parser("scan", help="Scan latest books or replay all stored snapshots")
    _add_common_db(scan)
    scan.add_argument("--mappings", default="data/market_mappings.csv", help="Curated cross-venue mapping CSV")
    scan.add_argument("--contracts", type=_decimal_arg, default=Decimal("10"), help="Target paired size")
    scan.add_argument("--min-net-edge", type=_decimal_arg, default=Decimal("0"), help="Display/paper threshold per contract")
    scan.add_argument("--fee-bps", type=_decimal_arg, help="Override both venues' notional fee estimates")
    scan.add_argument("--max-skew-seconds", type=int, default=30, help="Max age difference for mapped books")
    scan.add_argument("--replay", action="store_true", help="Analyze every stored snapshot chronologically")
    scan.add_argument("--since", help="Replay lower bound, ISO date or timestamp")
    scan.add_argument("--until", help="Replay upper bound, ISO date or timestamp")
    scan.add_argument("--output", help="Optional CSV output path")

    paper = commands.add_parser("paper", help="Scan latest books and simulate paper fills")
    _add_common_db(paper)
    paper.add_argument("--mappings", default="data/market_mappings.csv", help="Curated cross-venue mapping CSV")
    paper.add_argument("--contracts", type=_decimal_arg, default=Decimal("10"), help="Target paired size")
    paper.add_argument("--min-net-edge", type=_decimal_arg, default=Decimal("0"), help="Minimum net edge per contract")
    paper.add_argument("--fee-bps", type=_decimal_arg, help="Override both venues' notional fee estimates")
    paper.add_argument("--max-skew-seconds", type=int, default=30, help="Max age difference for mapped books")
    paper.add_argument("--bankroll", type=_decimal_arg, help="Override starting paper bankroll")
    paper.add_argument("--kelly-fraction", type=_decimal_arg, help="Fraction of full Kelly to stake")
    paper.add_argument("--confidence", type=_decimal_arg, help="Assumed probability bundle pays $1")
    paper.add_argument("--fill-probability", type=_decimal_arg, help="Assumed probability of full visible-depth fill")
    paper.add_argument("--max-contracts", type=_decimal_arg, help="Per-trade contract cap")
    paper.add_argument("--seed", type=int, default=42, help="Deterministic fill-simulation seed")

    report = commands.add_parser("report", help="Print expected-versus-simulated daily reconciliation")
    _add_common_db(report)
    report.add_argument("--day", help="UTC report date YYYY-MM-DD (defaults to today UTC)")

    inventory = commands.add_parser("export-markets", help="Export discovered markets for mapping review")
    _add_common_db(inventory)
    inventory.add_argument("--output", default="data/market_inventory.csv")

    return parser


def _collect(args: argparse.Namespace, database: Database) -> None:
    if args.polymarket_limit < 0 or args.kalshi_limit < 0 or args.cycles < 1:
        raise ValueError("Market limits must be non-negative and cycles must be at least one")
    started_count = database.snapshot_count()
    target_total = started_count + args.target_snapshots if args.target_snapshots is not None else None
    if args.target_snapshots is not None and args.target_snapshots < 1:
        raise ValueError("--target-snapshots must be positive")
    print("Discovering active binary markets from public endpoints...")
    polymarket = discover_polymarket(args.polymarket_limit) if args.polymarket_limit else []
    kalshi = discover_kalshi(args.kalshi_limit) if args.kalshi_limit else []
    print(f"Watching {len(polymarket)} Polymarket and {len(kalshi)} Kalshi markets")
    if not polymarket and not kalshi:
        raise RuntimeError("No markets discovered; check API availability and requested limits")
    saved = 0
    cycle = 0
    while (target_total is not None and database.snapshot_count() < target_total) or (
        target_total is None and cycle < args.cycles
    ):
        cycle += 1
        loop_start = time.monotonic()
        snapshots = []
        for label, fetch in (
            ("Polymarket", lambda: fetch_polymarket_snapshots(polymarket)),
            ("Kalshi", lambda: fetch_kalshi_snapshots(kalshi)),
        ):
            try:
                snapshots.extend(fetch())
            except ApiError as exc:
                print(f"{label} collection error: {exc}", file=sys.stderr)
        cycle_saved = sum(1 for snapshot in snapshots if database.save_snapshot(snapshot) is not None)
        saved += cycle_saved
        total = database.snapshot_count()
        print(f"cycle {cycle}: saved {cycle_saved} snapshots ({total} in database)")
        if target_total is not None and total >= target_total:
            break
        should_continue = (target_total is not None and database.snapshot_count() < target_total) or (
            target_total is None and cycle < args.cycles
        )
        if should_continue and args.interval_seconds > 0:
            time.sleep(max(0.0, args.interval_seconds - (time.monotonic() - loop_start)))
    print(f"Collection complete: {saved} new snapshots, {database.market_count()} known markets")


def _mappings(path: str) -> list[Any]:
    try:
        rows = load_mappings(path)
    except FileNotFoundError:
        print(f"Mapping file not found: {path}. Same-market complete-set scan still runs.", file=sys.stderr)
        return []
    if not rows:
        print("No cross-venue mappings loaded; same-market complete-set scan still runs.")
    return rows


def _scan(args: argparse.Namespace, database: Database, config: dict[str, Any]) -> list[Any]:
    mappings = _mappings(args.mappings)
    opportunities = scan_database(
        database,
        mappings,
        replay=args.replay,
        since=args.since,
        until=args.until,
        requested_contracts=args.contracts,
        fees_bps=_fee_config(config, args.fee_bps),
        max_skew_seconds=args.max_skew_seconds,
    )
    print_opportunities(opportunities, args.min_net_edge)
    if args.output:
        write_opportunities_csv(opportunities, args.output)
        print(f"Wrote {len(opportunities)} candidates to {args.output}")
    return opportunities


def _paper(args: argparse.Namespace, database: Database, config: dict[str, Any]) -> None:
    mappings = _mappings(args.mappings)
    opportunities = scan_database(
        database,
        mappings,
        requested_contracts=args.contracts,
        fees_bps=_fee_config(config, args.fee_bps),
        max_skew_seconds=args.max_skew_seconds,
    )
    print_opportunities(opportunities, args.min_net_edge)
    settings = config.get("paper", {})
    records = simulate_paper_fills(
        database,
        opportunities,
        starting_bankroll=args.bankroll if args.bankroll is not None else Decimal(str(settings.get("starting_bankroll", 10000))),
        kelly_fraction=args.kelly_fraction if args.kelly_fraction is not None else Decimal(str(settings.get("kelly_fraction", 0.25))),
        settlement_confidence=args.confidence if args.confidence is not None else Decimal(str(settings.get("settlement_confidence", 0.995))),
        fill_probability=args.fill_probability if args.fill_probability is not None else Decimal(str(settings.get("fill_probability", 0.9))),
        max_contracts_per_trade=args.max_contracts if args.max_contracts is not None else Decimal(str(settings.get("max_contracts_per_trade", 100))),
        min_net_edge=args.min_net_edge,
        seed=args.seed,
    )
    day = datetime.now(timezone.utc).date().isoformat()
    print(f"Simulated {len(records)} paper fills; no live orders were submitted.")
    print_daily_report(database, day)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = _load_config(args.config)
        database = Database(_db_path(args.db, config))
        if args.command == "init":
            print(f"Initialized SQLite database at {database.path.resolve()}")
        elif args.command == "collect":
            _collect(args, database)
        elif args.command == "scan":
            _scan(args, database, config)
        elif args.command == "paper":
            _paper(args, database, config)
        elif args.command == "report":
            day = args.day or datetime.now(timezone.utc).date().isoformat()
            print_daily_report(database, day)
        elif args.command == "export-markets":
            export_inventory(database, args.output)
        return 0
    except KeyboardInterrupt:
        print("\nStopped by user; saved snapshots and paper records were retained.", file=sys.stderr)
        return 130
    except (ApiError, OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
