"""Depth-aware complete-set and explicitly matched cross-venue analysis."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable

from .database import Database
from .models import Book, Leg, Mapping, MarketSnapshot, Opportunity, ONE, ZERO


@dataclass(frozen=True, slots=True)
class Executable:
    contracts: Decimal
    vwap: Decimal
    fees: Decimal
    spread: Decimal
    slippage: Decimal
    midpoint: Decimal
    best_ask: Decimal


def _depth(book: Book) -> Decimal:
    return sum((level.size for level in book.asks), ZERO)


def _execute(leg: Leg, contracts: Decimal) -> Executable | None:
    asks = sorted(leg.book.asks, key=lambda item: item.price)
    if not asks:
        return None
    available = min(contracts, _depth(leg.book))
    if available <= ZERO:
        return None
    remaining = available
    notional = ZERO
    fees = ZERO
    for level in asks:
        take = min(remaining, level.size)
        notional += take * level.price
        fees += take * level.price * leg.fee_bps / Decimal("10000")
        remaining -= take
        if remaining <= ZERO:
            break
    filled = available - remaining
    if filled <= ZERO:
        return None
    vwap = notional / filled
    best_ask = asks[0].price
    midpoint = leg.book.midpoint
    if midpoint is None or midpoint > best_ask:
        midpoint = best_ask
    spread = max(ZERO, best_ask - midpoint)
    slippage = max(ZERO, vwap - best_ask)
    return Executable(filled, vwap, fees / filled, spread, slippage, midpoint, best_ask)


def evaluate(
    *,
    strategy: str,
    match_key: str,
    legs: tuple[Leg, ...],
    captured_at: str,
    requested_contracts: Decimal,
) -> Opportunity | None:
    if requested_contracts <= ZERO or len(legs) < 2:
        return None
    executions = [_execute(leg, requested_contracts) for leg in legs]
    if any(item is None for item in executions):
        return None
    filled = min((item.contracts for item in executions if item is not None), default=ZERO)
    if filled <= ZERO:
        return None
    # Re-evaluate every leg at the shared executable size to compare equal contract bundles.
    executions = [_execute(leg, filled) for leg in legs]
    if any(item is None for item in executions):
        return None
    concrete = [item for item in executions if item is not None]
    entry_cost = sum((item.vwap + item.fees for item in concrete), ZERO)
    midpoint_cost = sum((item.midpoint for item in concrete), ZERO)
    fees = sum((item.fees for item in concrete), ZERO)
    spread = sum((item.spread for item in concrete), ZERO)
    slippage = sum((item.slippage for item in concrete), ZERO)
    gross_edge = ONE - midpoint_cost
    net_edge = ONE - entry_cost
    if gross_edge <= ZERO:
        return None
    edge_pct = net_edge / entry_cost if entry_cost > ZERO else ZERO
    identity = "|".join([strategy, match_key, *(f"{x.venue}:{x.market_id}:{x.outcome}" for x in legs)])
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    details = {
        "legs": [
            {
                "venue": leg.venue,
                "market_id": leg.market_id,
                "outcome": leg.outcome,
                "vwap": str(item.vwap),
                "best_ask": str(item.best_ask),
                "midpoint": str(item.midpoint),
                "fee_bps": str(leg.fee_bps),
                "book_hash": leg.book.book_hash,
            }
            for leg, item in zip(legs, concrete)
        ],
        "formula": "net = $1 binary payout - executable VWAPs - estimated fees",
    }
    return Opportunity(
        key=key,
        strategy=strategy,
        match_key=match_key,
        legs=legs,
        captured_at=captured_at,
        requested_contracts=requested_contracts,
        executable_contracts=filled,
        gross_edge_per_contract=gross_edge,
        spread_cost_per_contract=spread,
        slippage_per_contract=slippage,
        fees_per_contract=fees,
        net_edge_per_contract=net_edge,
        net_edge_pct=edge_pct,
        entry_cost_per_contract=entry_cost,
        details=details,
    )


def _leg(snapshot: MarketSnapshot, outcome: str, fees: dict[str, Decimal]) -> Leg:
    return Leg(
        snapshot.market.venue,
        snapshot.market.market_id,
        outcome,
        snapshot.yes if outcome == "yes" else snapshot.no,
        fees.get(snapshot.market.venue, ZERO),
    )


def analyze_snapshots(
    snapshots: Iterable[MarketSnapshot],
    mappings: Iterable[Mapping],
    *,
    requested_contracts: Decimal = Decimal("10"),
    fees_bps: dict[str, Decimal] | None = None,
    max_skew_seconds: int = 30,
) -> list[Opportunity]:
    fees = fees_bps or {}
    snapshots = list(snapshots)
    results: list[Opportunity] = []
    by_market: dict[tuple[str, str], list[MarketSnapshot]] = {}
    for snapshot in snapshots:
        by_market.setdefault((snapshot.market.venue, snapshot.market.market_id), []).append(snapshot)
        for strategy, outcomes in (("complete_set_yes_no", ("yes", "no")),):
            legs = tuple(_leg(snapshot, outcome, fees) for outcome in outcomes)
            opportunity = evaluate(
                strategy=strategy,
                match_key=f"{snapshot.market.venue}:{snapshot.market.market_id}",
                legs=legs,
                captured_at=snapshot.captured_at,
                requested_contracts=requested_contracts,
            )
            if opportunity:
                results.append(opportunity)

    tolerance = max_skew_seconds
    for mapping in mappings:
        poly_rows = by_market.get(("polymarket", mapping.polymarket_id), [])
        kalshi_rows = by_market.get(("kalshi", mapping.kalshi_ticker), [])
        if not poly_rows or not kalshi_rows:
            continue
        kalshi_times = [( _parse_time(row.captured_at), row) for row in kalshi_rows]
        for poly in poly_rows:
            ptime = _parse_time(poly.captured_at)
            eligible = [(abs((ptime - ktime).total_seconds()), row) for ktime, row in kalshi_times]
            skew, kalshi = min(eligible, key=lambda item: item[0])
            if skew > tolerance:
                continue
            captured_at = max(poly.captured_at, kalshi.captured_at)
            for poly_outcome, kalshi_outcome in (("yes", "no"), ("no", "yes")):
                legs = (
                    _leg(poly, poly_outcome, fees),
                    _leg(kalshi, kalshi_outcome, fees),
                )
                opportunity = evaluate(
                    strategy=f"cross_venue_poly_{poly_outcome}_kalshi_{kalshi_outcome}",
                    match_key=mapping.match_key,
                    legs=legs,
                    captured_at=captured_at,
                    requested_contracts=requested_contracts,
                )
                if opportunity:
                    results.append(opportunity)
    return results


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def scan_database(
    database: Database,
    mappings: list[Mapping],
    *,
    replay: bool = False,
    since: str | None = None,
    until: str | None = None,
    requested_contracts: Decimal = Decimal("10"),
    fees_bps: dict[str, Decimal] | None = None,
    max_skew_seconds: int = 30,
) -> list[Opportunity]:
    snapshots = database.all_snapshots(since, until) if replay else database.latest_snapshots()
    opportunities = analyze_snapshots(
        snapshots,
        mappings,
        requested_contracts=requested_contracts,
        fees_bps=fees_bps,
        max_skew_seconds=max_skew_seconds,
    )
    database.save_opportunities(opportunities)
    return opportunities
