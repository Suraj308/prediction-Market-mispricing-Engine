"""Human-readable and CSV exports for scan results and daily fill reconciliation."""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from .database import Database
from .models import Opportunity


def money(value: Decimal | str | Any) -> str:
    return f"${Decimal(str(value)):.4f}"


def print_opportunities(opportunities: list[Opportunity], min_net_edge: Decimal = Decimal("0")) -> None:
    ranked = sorted(opportunities, key=lambda item: item.net_edge_per_contract, reverse=True)
    profitable = sum(item.net_edge_per_contract > min_net_edge for item in ranked)
    print(f"Candidates: {len(ranked)} | net edge above ${min_net_edge}: {profitable}")
    if not ranked:
        print("No complete-set or mapped cross-venue opportunities with executable depth found.")
        return
    print("status | strategy | match | contracts | gross(mid) | spread | slippage | fees | net/contract | net %")
    display_rows = ranked[:50]
    for item in display_rows:
        status = "TRADE" if item.net_edge_per_contract > min_net_edge else "FILTER"
        print(
            f"{status:6} | {item.strategy} | {item.match_key} | {item.executable_contracts} | "
            f"{money(item.gross_edge_per_contract)} | {money(item.spread_cost_per_contract)} | "
            f"{money(item.slippage_per_contract)} | {money(item.fees_per_contract)} | "
            f"{money(item.net_edge_per_contract)} | {item.net_edge_pct * 100:.2f}%"
        )
    if len(ranked) > len(display_rows):
        print(f"Displayed top {len(display_rows)} by net edge; export CSV to review all {len(ranked)} rows.")


def write_opportunities_csv(opportunities: list[Opportunity], path: str | Path) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "captured_at", "strategy", "match_key", "requested_contracts", "executable_contracts",
                "gross_mid_edge_per_contract", "spread_cost_per_contract", "slippage_per_contract",
                "fees_per_contract", "net_edge_per_contract", "net_edge_pct", "entry_cost_per_contract",
                "details_json",
            ]
        )
        for item in opportunities:
            writer.writerow(
                [
                    item.captured_at,
                    item.strategy,
                    item.match_key,
                    item.requested_contracts,
                    item.executable_contracts,
                    item.gross_edge_per_contract,
                    item.spread_cost_per_contract,
                    item.slippage_per_contract,
                    item.fees_per_contract,
                    item.net_edge_per_contract,
                    item.net_edge_pct,
                    item.entry_cost_per_contract,
                    json.dumps(item.details, separators=(",", ":")),
                ]
            )


def print_daily_report(database: Database, day: str) -> None:
    rows = database.paper_fills_for_day(day)
    expected_qty = sum((Decimal(row["expected_contracts"]) for row in rows), Decimal("0"))
    simulated_qty = sum((Decimal(row["simulated_contracts"]) for row in rows), Decimal("0"))
    expected_pnl = sum((Decimal(row["expected_net_pnl"]) for row in rows), Decimal("0"))
    simulated_pnl = sum((Decimal(row["simulated_net_pnl"]) for row in rows), Decimal("0"))
    delta_qty = simulated_qty - expected_qty
    delta_pnl = simulated_pnl - expected_pnl
    fill_error_pct = (abs(delta_qty) / expected_qty * 100) if expected_qty else Decimal("0")
    print(f"Daily paper reconciliation (UTC): {day}")
    print(f"Signals/fills: {len(rows)}")
    print(f"Expected contracts:  {expected_qty:.4f}")
    print(f"Simulated contracts: {simulated_qty:.4f}")
    print(f"Fill delta:          {delta_qty:+.4f} ({fill_error_pct:.2f}% absolute error)")
    print(f"Expected net P&L:    {money(expected_pnl)}")
    print(f"Simulated net P&L:   {money(simulated_pnl)}")
    print(f"P&L delta:           {money(delta_pnl)}")
    if rows:
        print("\ncreated_at | strategy | match | expected qty | simulated qty | expected P&L | simulated P&L")
        for row in rows:
            print(
                f"{row['created_at']} | {row['strategy']} | {row['match_key']} | "
                f"{Decimal(row['expected_contracts']):.4f} | {Decimal(row['simulated_contracts']):.4f} | "
                f"{money(row['expected_net_pnl'])} | {money(row['simulated_net_pnl'])}"
            )


def export_inventory(database: Database, path: str | Path) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    rows = database.market_inventory()
    with destination.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["venue", "market_id", "question", "yes_asset_id", "no_asset_id", "latest_metadata_json"])
        for row in rows:
            writer.writerow(
                [row["venue"], row["market_id"], row["question"], row["yes_asset_id"], row["no_asset_id"], row["metadata_json"]]
            )
    print(f"Wrote {len(rows)} market rows to {destination}")
