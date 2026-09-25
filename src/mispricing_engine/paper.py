"""Deterministic, auditable paper-fill simulation and fractional Kelly sizing."""

from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from .database import Database
from .models import Opportunity, ZERO


def _kelly_fraction(price: Decimal, confidence: Decimal) -> Decimal:
    """Kelly fraction for paying `price` for a bundle that pays $1 with probability p."""
    if price <= ZERO or price >= Decimal("1") or confidence <= price:
        return ZERO
    fraction = (confidence - price) / (Decimal("1") - price)
    return min(Decimal("1"), max(ZERO, fraction))


def simulate_paper_fills(
    database: Database,
    opportunities: list[Opportunity],
    *,
    starting_bankroll: Decimal = Decimal("10000"),
    kelly_fraction: Decimal = Decimal("0.25"),
    settlement_confidence: Decimal = Decimal("0.995"),
    fill_probability: Decimal = Decimal("0.9"),
    max_contracts_per_trade: Decimal = Decimal("100"),
    min_net_edge: Decimal = ZERO,
    seed: int = 42,
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    bankroll = starting_bankroll
    records: list[dict[str, Any]] = []
    fill_probability = min(Decimal("1"), max(ZERO, fill_probability))
    kelly_fraction = min(Decimal("1"), max(ZERO, kelly_fraction))
    for opportunity in sorted(opportunities, key=lambda item: (item.captured_at, item.key)):
        cost = opportunity.entry_cost_per_contract
        if opportunity.net_edge_per_contract <= min_net_edge or cost <= ZERO or cost >= Decimal("1"):
            continue
        full_kelly = _kelly_fraction(cost, settlement_confidence)
        risk_fraction = full_kelly * kelly_fraction
        stake_budget = bankroll * risk_fraction
        planned_contracts = min(
            opportunity.executable_contracts,
            max_contracts_per_trade,
            stake_budget / cost if cost > ZERO else ZERO,
        )
        if planned_contracts <= ZERO:
            continue
        expected_contracts = planned_contracts * fill_probability
        simulated_contracts = planned_contracts if rng.random() < float(fill_probability) else ZERO
        expected_pnl = expected_contracts * opportunity.net_edge_per_contract
        simulated_pnl = simulated_contracts * opportunity.net_edge_per_contract
        aggregate_entry_cost = simulated_contracts * cost
        aggregate_fees = simulated_contracts * opportunity.fees_per_contract
        before = bankroll
        bankroll += simulated_pnl
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        details = {
            "planned_contracts": str(planned_contracts),
            "net_edge_per_contract": str(opportunity.net_edge_per_contract),
            "entry_cost_per_contract": str(cost),
            "kelly_fraction_full": str(full_kelly),
            "kelly_fraction_applied": str(risk_fraction),
            "fill_probability_assumption": str(fill_probability),
            "confidence_assumption": str(settlement_confidence),
            "legs": opportunity.details.get("legs", []),
            "model": "paired binary bundle; simulated paper execution only",
        }
        row = {
            "opportunity_key": opportunity.key,
            "strategy": opportunity.strategy,
            "match_key": opportunity.match_key,
            "created_at": created_at,
            "expected_contracts": str(expected_contracts),
            "simulated_contracts": str(simulated_contracts),
            "entry_cost": str(aggregate_entry_cost),
            "fees": str(aggregate_fees),
            "expected_net_pnl": str(expected_pnl),
            "simulated_net_pnl": str(simulated_pnl),
            "bankroll_before": str(before),
            "bankroll_after": str(bankroll),
            "details_json": json.dumps(details, separators=(",", ":")),
        }
        database.insert_paper_fill(row)
        records.append(row)
    return records
