"""Public REST API adapters for Polymarket and Kalshi order books."""

from __future__ import annotations

import json
from decimal import Decimal
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import quote

from .http import request_json
from .models import Book, Level, Market, MarketSnapshot, ZERO, decimal

POLY_GAMMA = "https://gamma-api.polymarket.com"
POLY_CLOB = "https://clob.polymarket.com"
KALSHI_API = "https://external-api.kalshi.com/trade-api/v2"


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def _poly_ids(row: dict[str, Any]) -> tuple[str, str] | None:
    outcomes = _json_list(row.get("outcomes"))
    version = str(row.get("version") or "").lower()
    raw_ids = row.get("positionIds") if version == "v2" or row.get("positionIds") else row.get("clobTokenIds")
    ids = _json_list(raw_ids)
    if len(ids) < 2:
        return None
    if len(outcomes) >= 2:
        normalized = [str(x).strip().lower() for x in outcomes]
        try:
            yes_index = normalized.index("yes")
            no_index = normalized.index("no")
            return str(ids[yes_index]), str(ids[no_index])
        except (ValueError, IndexError):
            return None
    return str(ids[0]), str(ids[1])


def discover_polymarket(limit: int = 50) -> list[Market]:
    """Discover active binary markets through Gamma's public markets endpoint."""
    markets: list[Market] = []
    offset = 0
    page_size = min(100, max(1, limit))
    while len(markets) < limit:
        rows = request_json(
            f"{POLY_GAMMA}/markets",
            params={"active": "true", "closed": "false", "limit": page_size, "offset": offset},
        )
        if not isinstance(rows, list) or not rows:
            break
        offset += len(rows)
        for row in rows:
            if not isinstance(row, dict):
                continue
            assets = _poly_ids(row)
            if not assets or row.get("enableOrderBook") is False:
                continue
            market_id = str(row.get("conditionId") or row.get("condition_id") or row.get("id") or "")
            if not market_id:
                continue
            markets.append(
                Market(
                    venue="polymarket",
                    market_id=market_id,
                    question=str(row.get("question") or row.get("title") or market_id),
                    yes_asset_id=assets[0],
                    no_asset_id=assets[1],
                    metadata=row,
                )
            )
            if len(markets) >= limit:
                break
        if len(rows) < page_size:
            break
    return markets


def _poly_book(raw: dict[str, Any]) -> Book:
    def parse(key: str) -> tuple[Level, ...]:
        levels: list[Level] = []
        for item in raw.get(key, []) or []:
            price = decimal(item.get("price"))
            size = decimal(item.get("size"))
            if ZERO <= price <= Decimal("1") and size > ZERO:
                levels.append(Level(price, size))
        return tuple(levels)

    return Book(parse("bids"), parse("asks"), str(raw.get("hash") or "") or None, raw)


def _kalshi_levels(raw_levels: Any, *, legacy_cents: bool = False) -> tuple[Level, ...]:
    levels: list[Level] = []
    for item in raw_levels or []:
        try:
            if isinstance(item, dict):
                price, size = item.get("price_dollars", item.get("price")), item.get("quantity", item.get("size"))
            else:
                price, size = item[0], item[1]
            p = decimal(price)
            if legacy_cents:
                p /= Decimal("100")
            q = decimal(size)
            if ZERO <= p <= Decimal("1") and q > ZERO:
                levels.append(Level(p, q))
        except (IndexError, TypeError):
            continue
    return tuple(levels)


def _kalshi_book(raw: dict[str, Any]) -> tuple[Book, Book]:
    """Return YES and NO books; Kalshi publishes bids, so asks are complements."""
    body = raw.get("orderbook_fp") or raw.get("orderbook") or raw
    fp = "orderbook_fp" in raw or any(str(k).endswith("_dollars") for k in body)
    yes_key, no_key = ("yes_dollars", "no_dollars") if fp else ("yes", "no")
    yes_bids = _kalshi_levels(body.get(yes_key), legacy_cents=not fp)
    no_bids = _kalshi_levels(body.get(no_key), legacy_cents=not fp)
    yes_asks = tuple(sorted((Level(Decimal("1") - x.price, x.size) for x in no_bids), key=lambda x: x.price))
    no_asks = tuple(sorted((Level(Decimal("1") - x.price, x.size) for x in yes_bids), key=lambda x: x.price))
    yes = Book(tuple(sorted(yes_bids, key=lambda x: x.price, reverse=True)), yes_asks, raw=raw)
    no = Book(tuple(sorted(no_bids, key=lambda x: x.price, reverse=True)), no_asks, raw=raw)
    return yes, no


def discover_kalshi(limit: int = 50) -> list[Market]:
    markets: list[Market] = []
    cursor: str | None = None
    while len(markets) < limit:
        page_limit = min(1000, max(1, limit - len(markets)))
        data = request_json(
            f"{KALSHI_API}/markets",
            params={"status": "open", "limit": page_limit, "cursor": cursor},
        )
        rows = data.get("markets", []) if isinstance(data, dict) else []
        if not rows:
            break
        for row in rows:
            ticker = str(row.get("ticker") or "")
            if not ticker:
                continue
            markets.append(
                Market(
                    venue="kalshi",
                    market_id=ticker,
                    question=str(row.get("title") or row.get("subtitle") or ticker),
                    yes_asset_id=f"{ticker}:yes",
                    no_asset_id=f"{ticker}:no",
                    metadata=row,
                )
            )
            if len(markets) >= limit:
                break
        cursor = data.get("cursor")
        if not cursor:
            break
    return markets


def fetch_polymarket_snapshots(markets: Iterable[Market]) -> list[MarketSnapshot]:
    """Fetch YES/NO books in batches, using the documented public /books endpoint."""
    markets = list(markets)
    if not markets:
        return []
    token_to_market: dict[str, tuple[Market, str]] = {}
    requests: list[dict[str, str]] = []
    for market in markets:
        token_to_market[market.yes_asset_id] = (market, "yes")
        token_to_market[market.no_asset_id] = (market, "no")
        requests.extend(({"token_id": market.yes_asset_id}, {"token_id": market.no_asset_id}))
    books: dict[str, Book] = {}
    for start in range(0, len(requests), 500):
        response = request_json(f"{POLY_CLOB}/books", payload=requests[start : start + 500])
        if not isinstance(response, list):
            continue
        for row in response:
            asset_id = str(row.get("asset_id") or row.get("assetId") or "")
            if asset_id:
                books[asset_id] = _poly_book(row)
    captured_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    result = []
    for market in markets:
        yes, no = books.get(market.yes_asset_id), books.get(market.no_asset_id)
        if yes is not None and no is not None:
            result.append(MarketSnapshot(market, captured_at, yes, no))
    return result


def fetch_kalshi_snapshot(market: Market) -> MarketSnapshot:
    ticker = quote(market.market_id, safe="")
    raw = request_json(f"{KALSHI_API}/markets/{ticker}/orderbook")
    yes, no = _kalshi_book(raw)
    captured_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return MarketSnapshot(market, captured_at, yes, no)


def fetch_kalshi_snapshots(markets: Iterable[Market]) -> list[MarketSnapshot]:
    """Fetch public Kalshi order books in batches of up to 100 tickers."""
    markets = list(markets)
    result: list[MarketSnapshot] = []
    for start in range(0, len(markets), 100):
        batch = markets[start : start + 100]
        response = request_json(
            f"{KALSHI_API}/markets/orderbooks",
            params={"tickers": [market.market_id for market in batch]},
        )
        rows = response.get("orderbooks", []) if isinstance(response, dict) else []
        by_ticker = {str(row.get("ticker")): row for row in rows if row.get("ticker")}
        captured_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        for market in batch:
            raw = by_ticker.get(market.market_id)
            if raw is None:
                continue
            yes, no = _kalshi_book(raw)
            result.append(MarketSnapshot(market, captured_at, yes, no))
    return result
