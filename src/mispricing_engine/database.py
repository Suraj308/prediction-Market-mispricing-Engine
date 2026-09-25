"""SQLite persistence for market metadata, immutable snapshots, signals, and paper fills."""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .models import Book, Market, MarketSnapshot, Mapping

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS markets (
    id INTEGER PRIMARY KEY,
    venue TEXT NOT NULL CHECK (venue IN ('polymarket', 'kalshi')),
    market_id TEXT NOT NULL,
    question TEXT NOT NULL,
    yes_asset_id TEXT NOT NULL,
    no_asset_id TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (venue, market_id)
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY,
    market_row_id INTEGER NOT NULL REFERENCES markets(id),
    captured_at TEXT NOT NULL,
    yes_book_json TEXT NOT NULL,
    no_book_json TEXT NOT NULL,
    UNIQUE (market_row_id, captured_at)
);
CREATE INDEX IF NOT EXISTS idx_snapshots_time ON snapshots(captured_at);
CREATE INDEX IF NOT EXISTS idx_snapshots_market_time ON snapshots(market_row_id, captured_at DESC);
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY,
    opportunity_key TEXT NOT NULL,
    strategy TEXT NOT NULL,
    match_key TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    requested_contracts TEXT NOT NULL,
    executable_contracts TEXT NOT NULL,
    gross_edge_per_contract TEXT NOT NULL,
    spread_cost_per_contract TEXT NOT NULL,
    slippage_per_contract TEXT NOT NULL,
    fees_per_contract TEXT NOT NULL,
    net_edge_per_contract TEXT NOT NULL,
    net_edge_pct TEXT NOT NULL,
    entry_cost_per_contract TEXT NOT NULL,
    details_json TEXT NOT NULL,
    UNIQUE (opportunity_key, captured_at)
);
CREATE INDEX IF NOT EXISTS idx_opportunities_time ON opportunities(captured_at);
CREATE TABLE IF NOT EXISTS paper_fills (
    id INTEGER PRIMARY KEY,
    opportunity_key TEXT NOT NULL,
    strategy TEXT NOT NULL,
    match_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expected_contracts TEXT NOT NULL,
    simulated_contracts TEXT NOT NULL,
    entry_cost TEXT NOT NULL,
    fees TEXT NOT NULL,
    expected_net_pnl TEXT NOT NULL,
    simulated_net_pnl TEXT NOT NULL,
    bankroll_before TEXT NOT NULL,
    bankroll_after TEXT NOT NULL,
    details_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_fills_time ON paper_fills(created_at);
"""


class Database:
    def __init__(self, path: str | Path = "data/markets.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def save_market(self, market: Market, updated_at: str) -> int:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO markets(venue,market_id,question,yes_asset_id,no_asset_id,metadata_json,updated_at)
                   VALUES(?,?,?,?,?,?,?) ON CONFLICT(venue,market_id) DO UPDATE SET
                   question=excluded.question, yes_asset_id=excluded.yes_asset_id,
                   no_asset_id=excluded.no_asset_id, metadata_json=excluded.metadata_json,
                   updated_at=excluded.updated_at""",
                (
                    market.venue,
                    market.market_id,
                    market.question,
                    market.yes_asset_id,
                    market.no_asset_id,
                    json.dumps(market.metadata, separators=(",", ":"), default=str),
                    updated_at,
                ),
            )
            row = conn.execute(
                "SELECT id FROM markets WHERE venue=? AND market_id=?", (market.venue, market.market_id)
            ).fetchone()
            return int(row["id"])

    def save_snapshot(self, snapshot: MarketSnapshot) -> int | None:
        market_row_id = self.save_market(snapshot.market, snapshot.captured_at)
        with self.connect() as conn:
            cursor = conn.execute(
                """INSERT OR IGNORE INTO snapshots(market_row_id,captured_at,yes_book_json,no_book_json)
                   VALUES(?,?,?,?)""",
                (
                    market_row_id,
                    snapshot.captured_at,
                    json.dumps(snapshot.yes.to_dict(), separators=(",", ":")),
                    json.dumps(snapshot.no.to_dict(), separators=(",", ":")),
                ),
            )
            return int(cursor.lastrowid) if cursor.rowcount else None

    def latest_snapshots(self) -> list[MarketSnapshot]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT m.venue,m.market_id,m.question,m.yes_asset_id,m.no_asset_id,m.metadata_json,
                          s.captured_at,s.yes_book_json,s.no_book_json
                   FROM snapshots s JOIN markets m ON m.id=s.market_row_id
                   JOIN (SELECT market_row_id,MAX(captured_at) AS latest FROM snapshots GROUP BY market_row_id) x
                     ON x.market_row_id=s.market_row_id AND x.latest=s.captured_at
                   ORDER BY s.captured_at"""
            ).fetchall()
        return [self._snapshot_from_row(row) for row in rows]

    def all_snapshots(self, since: str | None = None, until: str | None = None) -> list[MarketSnapshot]:
        clauses, params = [], []
        if since:
            if len(since) == 10:
                since = f"{since}T00:00:00+00:00"
            clauses.append("s.captured_at >= ?")
            params.append(since)
        if until:
            if len(until) == 10:
                until = f"{until}T23:59:59.999999+00:00"
            clauses.append("s.captured_at <= ?")
            params.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"""SELECT m.venue,m.market_id,m.question,m.yes_asset_id,m.no_asset_id,m.metadata_json,
                           s.captured_at,s.yes_book_json,s.no_book_json
                    FROM snapshots s JOIN markets m ON m.id=s.market_row_id {where}
                    ORDER BY s.captured_at,m.venue,m.market_id""",
                params,
            ).fetchall()
        return [self._snapshot_from_row(row) for row in rows]

    @staticmethod
    def _snapshot_from_row(row: sqlite3.Row) -> MarketSnapshot:
        market = Market(
            venue=row["venue"],
            market_id=row["market_id"],
            question=row["question"],
            yes_asset_id=row["yes_asset_id"],
            no_asset_id=row["no_asset_id"],
            metadata=json.loads(row["metadata_json"]),
        )
        return MarketSnapshot(
            market,
            row["captured_at"],
            Book.from_dict(json.loads(row["yes_book_json"])),
            Book.from_dict(json.loads(row["no_book_json"])),
        )

    def save_opportunities(self, opportunities: list[Any]) -> int:
        saved = 0
        with self.connect() as conn:
            for item in opportunities:
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO opportunities(
                         opportunity_key,strategy,match_key,captured_at,requested_contracts,executable_contracts,
                         gross_edge_per_contract,spread_cost_per_contract,slippage_per_contract,fees_per_contract,
                         net_edge_per_contract,net_edge_pct,entry_cost_per_contract,details_json)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        item.key,
                        item.strategy,
                        item.match_key,
                        item.captured_at,
                        str(item.requested_contracts),
                        str(item.executable_contracts),
                        str(item.gross_edge_per_contract),
                        str(item.spread_cost_per_contract),
                        str(item.slippage_per_contract),
                        str(item.fees_per_contract),
                        str(item.net_edge_per_contract),
                        str(item.net_edge_pct),
                        str(item.entry_cost_per_contract),
                        json.dumps(item.details, separators=(",", ":"), default=str),
                    ),
                )
                saved += cursor.rowcount
        return saved

    def snapshot_count(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0])

    def market_count(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM markets").fetchone()[0])

    def market_inventory(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM markets ORDER BY venue,market_id")]

    def insert_paper_fill(self, values: dict[str, Any]) -> int:
        columns = (
            "opportunity_key", "strategy", "match_key", "created_at", "expected_contracts",
            "simulated_contracts", "entry_cost", "fees", "expected_net_pnl", "simulated_net_pnl",
            "bankroll_before", "bankroll_after", "details_json",
        )
        with self.connect() as conn:
            cursor = conn.execute(
                f"INSERT INTO paper_fills({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
                [values[column] for column in columns],
            )
            return int(cursor.lastrowid)

    def paper_fills_for_day(self, day: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM paper_fills WHERE substr(created_at,1,10)=? ORDER BY created_at", (day,)
            ).fetchall()
        return [dict(row) for row in rows]

    def paper_fills(self, since: str | None = None, until: str | None = None) -> list[dict[str, Any]]:
        clauses, params = [], []
        if since:
            clauses.append("created_at >= ?")
            params.append(since)
        if until:
            clauses.append("created_at <= ?")
            params.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(f"SELECT * FROM paper_fills {where} ORDER BY created_at", params).fetchall()
        return [dict(row) for row in rows]


def load_mappings(path: str | Path) -> list[Mapping]:
    mappings = []
    with Path(path).open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(line for line in handle if not line.lstrip().startswith("#")):
            poly_id = (row.get("polymarket_id") or "").strip()
            kalshi_ticker = (row.get("kalshi_ticker") or "").strip()
            match_key = (row.get("match_key") or "").strip()
            if poly_id and kalshi_ticker and match_key:
                mappings.append(Mapping(poly_id, kalshi_ticker, match_key, (row.get("notes") or "").strip()))
    return mappings
