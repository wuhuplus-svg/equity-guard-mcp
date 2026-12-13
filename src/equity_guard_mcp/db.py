"""Local DuckDB storage & sub-10ms analytical query layer for EquityGuard MCP."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import duckdb

from .detector import CrossChainConsensus, VenueQuote

_DEFAULT_DB = Path(__file__).resolve().parents[2] / "data" / "equity_guard.duckdb"


def get_db_path() -> Path:
    return Path(os.environ.get("EQUITY_GUARD_DB", str(_DEFAULT_DB)))


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS equity_venue_quotes (
    snapshot_id VARCHAR NOT NULL,
    captured_at_utc TIMESTAMP NOT NULL,
    us_session VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,
    raw_symbol VARCHAR NOT NULL,
    chain VARCHAR NOT NULL,
    venue VARCHAR NOT NULL,
    pair_label VARCHAR NOT NULL,
    pool_address VARCHAR NOT NULL,
    price_usd DOUBLE NOT NULL,
    liquidity_usd DOUBLE NOT NULL,
    volume_24h_usd DOUBLE NOT NULL,
    is_24_7_reference BOOLEAN NOT NULL,
    consensus_price_usd DOUBLE NOT NULL,
    dislocation_pct DOUBLE NOT NULL,
    status VARCHAR NOT NULL,
    agent_buy_action VARCHAR NOT NULL,
    agent_sell_action VARCHAR NOT NULL,
    lending_oracle_action VARCHAR NOT NULL,
    recommended_hook_fee_bps DOUBLE NOT NULL,
    reason VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS equity_consensus_snapshots (
    snapshot_id VARCHAR NOT NULL,
    captured_at_utc TIMESTAMP NOT NULL,
    us_session VARCHAR NOT NULL,
    oracle_freeze_risk VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,
    consensus_price_usd DOUBLE NOT NULL,
    perp_reference_usd DOUBLE,
    friday_close_usd DOUBLE,
    independent_chain_count INTEGER NOT NULL,
    healthy_chain_count INTEGER NOT NULL,
    global_regime VARCHAR NOT NULL,
    best_buy_chain VARCHAR,
    best_buy_venue VARCHAR,
    best_buy_price_usd DOUBLE,
    max_abs_dislocation_pct DOUBLE NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_quotes_sym_snap ON equity_venue_quotes(symbol, snapshot_id);
CREATE INDEX IF NOT EXISTS idx_cons_snap ON equity_consensus_snapshots(snapshot_id, symbol);
"""


def ensure_schema(db_path: Path | None = None) -> Path:
    target = db_path or get_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(target))
    try:
        con.execute(SCHEMA_SQL)
    finally:
        con.close()
    return target


def write_snapshot(
    snapshot_id: str,
    captured_at_utc: str,
    us_session: str,
    oracle_freeze_risk: str,
    results: list[CrossChainConsensus],
    db_path: Path | None = None,
) -> int:
    """Persist a full multi-chain consensus & venue diagnosis batch to DuckDB."""
    target = ensure_schema(db_path)
    con = duckdb.connect(str(target))
    inserted = 0
    try:
        for res in results:
            max_abs = max((abs(d.dislocation_pct) for d in res.diagnoses), default=0.0)
            con.execute(
                """
                INSERT INTO equity_consensus_snapshots VALUES (
                    ?, CAST(? AS TIMESTAMP), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    snapshot_id,
                    captured_at_utc,
                    us_session,
                    oracle_freeze_risk,
                    res.symbol,
                    res.consensus_price_usd,
                    res.perp_reference_usd,
                    res.friday_close_usd,
                    res.independent_chain_count,
                    res.healthy_chain_count,
                    res.global_regime,
                    res.best_buy_venue.chain if res.best_buy_venue else None,
                    res.best_buy_venue.venue if res.best_buy_venue else None,
                    res.best_buy_venue.price_usd if res.best_buy_venue else None,
                    round(max_abs, 3),
                ),
            )
            for d in res.diagnoses:
                q = d.quote
                con.execute(
                    """
                    INSERT INTO equity_venue_quotes VALUES (
                        ?, CAST(? AS TIMESTAMP), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        snapshot_id,
                        captured_at_utc,
                        us_session,
                        q.symbol,
                        q.raw_symbol,
                        q.chain,
                        q.venue,
                        q.pair_label,
                        q.pool_address,
                        q.price_usd,
                        q.liquidity_usd,
                        float(q.volume_24h_usd if q.volume_24h_usd is not None else -1.0),
                        q.is_24_7_reference,
                        d.consensus_price_usd,
                        d.dislocation_pct,
                        d.status,
                        d.agent_buy_action,
                        d.agent_sell_action,
                        d.lending_oracle_action,
                        d.recommended_hook_fee_bps,
                        d.reason,
                    ),
                )
                inserted += 1
    finally:
        con.close()
    return inserted


def query_rows(sql: str, params: tuple[Any, ...] = (), db_path: Path | None = None) -> list[dict[str, Any]]:
    target = db_path or get_db_path()
    if not target.exists():
        return []
    con = duckdb.connect(str(target), read_only=True)
    try:
        cur = con.execute(sql, params) if params else con.execute(sql)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        con.close()


def latest_snapshot_id(db_path: Path | None = None) -> str | None:
    rows = query_rows(
        "SELECT snapshot_id FROM equity_consensus_snapshots ORDER BY captured_at_utc DESC LIMIT 1",
        db_path=db_path,
    )
    return str(rows[0]["snapshot_id"]) if rows else None


def load_latest_quotes_for_symbol(symbol: str, db_path: Path | None = None) -> list[VenueQuote]:
    snap = latest_snapshot_id(db_path)
    if not snap:
        return []
    rows = query_rows(
        """
        SELECT symbol, raw_symbol, chain, venue, pair_label, pool_address,
               price_usd, liquidity_usd, volume_24h_usd, is_24_7_reference
        FROM equity_venue_quotes
        WHERE snapshot_id = ? AND symbol = ?
        ORDER BY liquidity_usd DESC
        """,
        (snap, symbol.upper()),
        db_path=db_path,
    )
    return [
        VenueQuote(
            symbol=r["symbol"],
            raw_symbol=r["raw_symbol"],
            chain=r["chain"],
            venue=r["venue"],
            pair_label=r["pair_label"],
            pool_address=r["pool_address"],
            price_usd=float(r["price_usd"]),
            liquidity_usd=float(r["liquidity_usd"]),
            volume_24h_usd=None if float(r["volume_24h_usd"]) < 0 else float(r["volume_24h_usd"]),
            is_24_7_reference=bool(r["is_24_7_reference"]),
        )
        for r in rows
    ]
