"""SQLite-backed usage metering, idempotency, and settlement reconciliation ledger.

Records every metered API call across both x402 (crypto/HTTP-402) and Stripe
(owner-ready fiat billing) rails so operators can audit revenue, reconcile
settlements, and export billing reports without external database dependencies.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meter_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    rail TEXT NOT NULL,              -- 'x402' | 'stripe' | 'free'
    route TEXT NOT NULL,
    payer TEXT NOT NULL,             -- wallet address, stripe customer id, or 'anonymous'
    amount_atomic TEXT NOT NULL,     -- integer string in atomic units (e.g. USDC 6-dec)
    currency TEXT NOT NULL DEFAULT 'USDC',
    network TEXT NOT NULL DEFAULT 'eip155:84532',
    status TEXT NOT NULL DEFAULT 'pending', -- 'pending' | 'verified' | 'settled' | 'failed'
    tx_hash TEXT DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_meter_events_rail_status
    ON meter_events (rail, status);

CREATE INDEX IF NOT EXISTS idx_meter_events_route
    ON meter_events (route, created_at);
"""


@dataclass
class MeterRecord:
    event_id: str
    rail: str
    route: str
    payer: str
    amount_atomic: str
    currency: str = "USDC"
    network: str = "eip155:84532"
    status: str = "pending"
    tx_hash: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0
    updated_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "rail": self.rail,
            "route": self.route,
            "payer": self.payer,
            "amount_atomic": self.amount_atomic,
            "currency": self.currency,
            "network": self.network,
            "status": self.status,
            "tx_hash": self.tx_hash,
            "metadata": self.metadata,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class MeterLedger:
    """Durable, idempotent SQLite ledger for dual-rail (x402 + Stripe) metering."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def record_event(
        self,
        *,
        event_id: str,
        rail: str,
        route: str,
        payer: str,
        amount_atomic: str | int,
        currency: str = "USDC",
        network: str = "eip155:84532",
        status: str = "pending",
        tx_hash: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> tuple[MeterRecord, bool]:
        """Insert a metered event idempotently.

        Returns ``(record, created)`` where ``created`` is False if ``event_id``
        already existed (preventing double-charging on retries).
        """
        if rail not in ("x402", "stripe", "free"):
            raise ValueError(f"Unsupported rail: {rail}")
        if status not in ("pending", "verified", "settled", "failed"):
            raise ValueError(f"Unsupported status: {status}")

        now = time.time()
        meta_json = json.dumps(metadata or {}, separators=(",", ":"), sort_keys=True)
        amt_str = str(int(amount_atomic))

        cur = self._conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO meter_events (
                    event_id, rail, route, payer, amount_atomic, currency,
                    network, status, tx_hash, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    rail,
                    route,
                    payer,
                    amt_str,
                    currency,
                    network,
                    status,
                    tx_hash,
                    meta_json,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            return self.get_event(event_id), True  # type: ignore[return-value]
        except sqlite3.IntegrityError:
            existing = self.get_event(event_id)
            assert existing is not None
            return existing, False

    def update_status(
        self,
        event_id: str,
        status: str,
        tx_hash: Optional[str] = None,
    ) -> Optional[MeterRecord]:
        if status not in ("pending", "verified", "settled", "failed"):
            raise ValueError(f"Unsupported status: {status}")
        now = time.time()
        if tx_hash is not None:
            self._conn.execute(
                "UPDATE meter_events SET status = ?, tx_hash = ?, updated_at = ? WHERE event_id = ?",
                (status, tx_hash, now, event_id),
            )
        else:
            self._conn.execute(
                "UPDATE meter_events SET status = ?, updated_at = ? WHERE event_id = ?",
                (status, now, event_id),
            )
        self._conn.commit()
        return self.get_event(event_id)

    def get_event(self, event_id: str) -> Optional[MeterRecord]:
        row = self._conn.execute(
            "SELECT * FROM meter_events WHERE event_id = ?", (event_id,)
        ).fetchone()
        return self._row_to_record(row) if row else None

    def list_events(
        self,
        *,
        rail: Optional[str] = None,
        status: Optional[str] = None,
        route: Optional[str] = None,
        limit: int = 100,
    ) -> List[MeterRecord]:
        clauses: List[str] = []
        params: List[Any] = []
        if rail:
            clauses.append("rail = ?")
            params.append(rail)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if route:
            clauses.append("route = ?")
            params.append(route)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM meter_events {where} ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def summary(self) -> Dict[str, Any]:
        """Aggregate counts and atomic totals grouped by rail and status."""
        rows = self._conn.execute(
            """
            SELECT rail, status, currency, COUNT(*) AS cnt,
                   SUM(CAST(amount_atomic AS INTEGER)) AS total_atomic
            FROM meter_events
            GROUP BY rail, status, currency
            ORDER BY rail, status
            """
        ).fetchall()
        buckets = [
            {
                "rail": r["rail"],
                "status": r["status"],
                "currency": r["currency"],
                "count": r["cnt"],
                "total_atomic": str(r["total_atomic"] or 0),
            }
            for r in rows
        ]
        total_events = sum(b["count"] for b in buckets)
        return {"total_events": total_events, "buckets": buckets}

    def export_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "event_id",
                "rail",
                "route",
                "payer",
                "amount_atomic",
                "currency",
                "network",
                "status",
                "tx_hash",
                "created_at",
            ]
        )
        for rec in self.list_events(limit=10000):
            writer.writerow(
                [
                    rec.event_id,
                    rec.rail,
                    rec.route,
                    rec.payer,
                    rec.amount_atomic,
                    rec.currency,
                    rec.network,
                    rec.status,
                    rec.tx_hash,
                    f"{rec.created_at:.3f}",
                ]
            )
        return buf.getvalue()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> MeterRecord:
        return MeterRecord(
            event_id=row["event_id"],
            rail=row["rail"],
            route=row["route"],
            payer=row["payer"],
            amount_atomic=row["amount_atomic"],
            currency=row["currency"],
            network=row["network"],
            status=row["status"],
            tx_hash=row["tx_hash"],
            metadata=json.loads(row["metadata_json"] or "{}"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
