"""Shared data structures and safe price-level parsing."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

ZERO = Decimal("0")
ONE = Decimal("1")


def decimal(value: Any, default: Decimal = ZERO) -> Decimal:
    try:
        if value is None or value == "":
            return default
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default


@dataclass(frozen=True, slots=True)
class Level:
    price: Decimal
    size: Decimal

    def __post_init__(self) -> None:
        if self.price < ZERO or self.price > ONE:
            raise ValueError(f"Binary contract price must be between 0 and 1: {self.price}")
        if self.size < ZERO:
            raise ValueError("Level size cannot be negative")


@dataclass(frozen=True, slots=True)
class Book:
    bids: tuple[Level, ...] = ()
    asks: tuple[Level, ...] = ()
    book_hash: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def best_bid(self) -> Decimal | None:
        return max((level.price for level in self.bids), default=None)

    @property
    def best_ask(self) -> Decimal | None:
        return min((level.price for level in self.asks), default=None)

    @property
    def midpoint(self) -> Decimal | None:
        bid, ask = self.best_bid, self.best_ask
        if bid is None or ask is None:
            return None
        return (bid + ask) / Decimal("2")

    def to_dict(self) -> dict[str, Any]:
        return {
            "bids": [[str(x.price), str(x.size)] for x in self.bids],
            "asks": [[str(x.price), str(x.size)] for x in self.asks],
            "hash": self.book_hash,
            "raw": self.raw,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Book":
        def levels(key: str) -> tuple[Level, ...]:
            result = []
            for item in value.get(key, []):
                if isinstance(item, dict):
                    price, size = item.get("price"), item.get("size")
                else:
                    price, size = item[0], item[1]
                parsed_price, parsed_size = decimal(price), decimal(size)
                if parsed_size > ZERO and ZERO <= parsed_price <= ONE:
                    result.append(Level(parsed_price, parsed_size))
            return tuple(result)

        return cls(
            bids=levels("bids"),
            asks=levels("asks"),
            book_hash=value.get("hash"),
            raw=value.get("raw") or {},
        )


@dataclass(frozen=True, slots=True)
class Market:
    venue: str
    market_id: str
    question: str
    yes_asset_id: str
    no_asset_id: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    market: Market
    captured_at: str
    yes: Book
    no: Book


@dataclass(frozen=True, slots=True)
class Mapping:
    polymarket_id: str
    kalshi_ticker: str
    match_key: str
    notes: str = ""


@dataclass(frozen=True, slots=True)
class Leg:
    venue: str
    market_id: str
    outcome: str
    book: Book
    fee_bps: Decimal


@dataclass(frozen=True, slots=True)
class Opportunity:
    key: str
    strategy: str
    match_key: str
    legs: tuple[Leg, ...]
    captured_at: str
    requested_contracts: Decimal
    executable_contracts: Decimal
    gross_edge_per_contract: Decimal
    spread_cost_per_contract: Decimal
    slippage_per_contract: Decimal
    fees_per_contract: Decimal
    net_edge_per_contract: Decimal
    net_edge_pct: Decimal
    entry_cost_per_contract: Decimal
    payout_per_contract: Decimal = ONE
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def profitable(self) -> bool:
        return self.net_edge_per_contract > ZERO and self.executable_contracts > ZERO
