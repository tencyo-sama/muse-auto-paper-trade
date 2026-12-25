"""SQLite データベースアクセス層（全クエリ完全パラメータ化）."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Any, Iterator

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS seasons (
    season_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    initial_cash REAL NOT NULL,
    cash REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'BANKRUPT', 'CLOSED')),
    final_equity REAL,
    bankrupt_at TEXT,
    last_prepared_date TEXT
);

CREATE TABLE IF NOT EXISTS positions (
    season_id INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    shares INTEGER NOT NULL CHECK (shares > 0),
    avg_cost REAL NOT NULL CHECK (avg_cost > 0),
    last_price REAL NOT NULL CHECK (last_price > 0),
    last_price_date TEXT NOT NULL,
    PRIMARY KEY (season_id, ticker),
    FOREIGN KEY (season_id) REFERENCES seasons(season_id)
);

CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    season_id INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    requested_shares INTEGER,
    budget_yen REAL,
    filled_shares INTEGER NOT NULL DEFAULT 0,
    fill_price REAL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'FILLED', 'PARTIAL_FILLED', 'CANCELLED')),
    order_date TEXT NOT NULL,
    target_exec_date TEXT NOT NULL,
    executed_date TEXT,
    reason TEXT NOT NULL DEFAULT '',
    status_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    executed_at TEXT,
    FOREIGN KEY (season_id) REFERENCES seasons(season_id)
);

CREATE INDEX IF NOT EXISTS idx_orders_season_status
    ON orders(season_id, status, target_exec_date);

CREATE TABLE IF NOT EXISTS trades (
    trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
    season_id INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    shares INTEGER NOT NULL CHECK (shares > 0),
    price REAL NOT NULL CHECK (price > 0),
    gross_amount REAL NOT NULL,
    realized_pnl REAL,
    trade_date TEXT NOT NULL,
    executed_at TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (season_id) REFERENCES seasons(season_id),
    FOREIGN KEY (order_id) REFERENCES orders(order_id)
);

CREATE INDEX IF NOT EXISTS idx_trades_season_date
    ON trades(season_id, trade_date);

CREATE TABLE IF NOT EXISTS daily_snapshots (
    season_id INTEGER NOT NULL,
    snapshot_date TEXT NOT NULL,
    cash REAL NOT NULL,
    market_value REAL NOT NULL,
    total_equity REAL NOT NULL,
    daily_return_pct REAL,
    cumulative_return_pct REAL NOT NULL,
    positions_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (season_id, snapshot_date),
    FOREIGN KEY (season_id) REFERENCES seasons(season_id)
);

CREATE TABLE IF NOT EXISTS split_events (
    season_id INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    split_date TEXT NOT NULL,
    ratio REAL NOT NULL CHECK (ratio > 0),
    old_shares INTEGER NOT NULL,
    new_shares INTEGER NOT NULL,
    old_avg_cost REAL NOT NULL,
    new_avg_cost REAL NOT NULL,
    cash_adjustment REAL NOT NULL DEFAULT 0.0,
    applied_at TEXT NOT NULL,
    PRIMARY KEY (season_id, ticker, split_date),
    FOREIGN KEY (season_id) REFERENCES seasons(season_id)
);
"""


class SimDatabase:
    """仮想売買シミュレーション用 SQLite リポジトリ."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # --- Seasons ---
    def get_latest_season(self, conn: sqlite3.Connection) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM seasons ORDER BY season_id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def get_all_seasons(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM seasons ORDER BY season_id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def create_season(
        self,
        conn: sqlite3.Connection,
        started_at: str,
        initial_cash: float,
    ) -> dict[str, Any]:
        cursor = conn.execute(
            """
            INSERT INTO seasons (started_at, initial_cash, cash, status)
            VALUES (?, ?, ?, 'ACTIVE')
            """,
            (started_at, initial_cash, initial_cash),
        )
        season_id = int(cursor.lastrowid)
        row = conn.execute(
            "SELECT * FROM seasons WHERE season_id = ?", (season_id,)
        ).fetchone()
        return dict(row)

    def close_season(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        ended_at: str,
        final_equity: float,
        status: str = "CLOSED",
    ) -> None:
        conn.execute(
            """
            UPDATE seasons
            SET status = ?, ended_at = ?, final_equity = ?
            WHERE season_id = ?
            """,
            (status, ended_at, final_equity, season_id),
        )

    def mark_season_bankrupt(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        bankrupt_at: str,
        final_equity: float,
    ) -> None:
        conn.execute(
            """
            UPDATE seasons
            SET status = 'BANKRUPT', bankrupt_at = ?, ended_at = ?, final_equity = ?
            WHERE season_id = ?
            """,
            (bankrupt_at, bankrupt_at, final_equity, season_id),
        )

    def update_season_cash(
        self, conn: sqlite3.Connection, season_id: int, cash: float
    ) -> None:
        conn.execute(
            "UPDATE seasons SET cash = ? WHERE season_id = ?",
            (round(cash, 4), season_id),
        )

    def update_season_last_prepared_date(
        self, conn: sqlite3.Connection, season_id: int, prepared_date: str
    ) -> None:
        conn.execute(
            "UPDATE seasons SET last_prepared_date = ? WHERE season_id = ?",
            (prepared_date, season_id),
        )

    # --- Positions ---
    def get_positions(
        self, conn: sqlite3.Connection, season_id: int
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM positions WHERE season_id = ? ORDER BY ticker ASC",
            (season_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_position(
        self, conn: sqlite3.Connection, season_id: int, ticker: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM positions WHERE season_id = ? AND ticker = ?",
            (season_id, ticker),
        ).fetchone()
        return dict(row) if row else None

    def upsert_position(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        ticker: str,
        name: str,
        shares: int,
        avg_cost: float,
        last_price: float,
        last_price_date: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO positions (
                season_id, ticker, name, shares, avg_cost, last_price, last_price_date
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(season_id, ticker) DO UPDATE SET
                name = excluded.name,
                shares = excluded.shares,
                avg_cost = excluded.avg_cost,
                last_price = excluded.last_price,
                last_price_date = excluded.last_price_date
            """,
            (
                season_id,
                ticker,
                name,
                int(shares),
                round(avg_cost, 6),
                round(last_price, 6),
                last_price_date,
            ),
        )

    def delete_position(
        self, conn: sqlite3.Connection, season_id: int, ticker: str
    ) -> None:
        conn.execute(
            "DELETE FROM positions WHERE season_id = ? AND ticker = ?",
            (season_id, ticker),
        )

    # --- Orders ---
    def create_order(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        ticker: str,
        name: str,
        side: str,
        requested_shares: int | None,
        budget_yen: float | None,
        order_date: str,
        target_exec_date: str,
        reason: str,
        created_at: str,
    ) -> dict[str, Any]:
        cursor = conn.execute(
            """
            INSERT INTO orders (
                season_id, ticker, name, side, requested_shares, budget_yen,
                status, order_date, target_exec_date, reason, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?)
            """,
            (
                season_id,
                ticker,
                name,
                side,
                requested_shares,
                budget_yen,
                order_date,
                target_exec_date,
                reason,
                created_at,
            ),
        )
        order_id = int(cursor.lastrowid)
        row = conn.execute(
            "SELECT * FROM orders WHERE order_id = ?", (order_id,)
        ).fetchone()
        return dict(row)

    def get_pending_orders(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        executable_on_or_before: str | None = None,
    ) -> list[dict[str, Any]]:
        if executable_on_or_before is None:
            rows = conn.execute(
                """
                SELECT * FROM orders
                WHERE season_id = ? AND status = 'PENDING'
                ORDER BY order_id ASC
                """,
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM orders
                WHERE season_id = ? AND status = 'PENDING' AND target_exec_date <= ?
                ORDER BY CASE WHEN side = 'SELL' THEN 0 ELSE 1 END, order_id ASC
                """,
                (season_id, executable_on_or_before),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_order_requested_shares(
        self,
        conn: sqlite3.Connection,
        order_id: int,
        requested_shares: int,
        status_note: str,
    ) -> None:
        conn.execute(
            """
            UPDATE orders
            SET requested_shares = ?, status_note = ?
            WHERE order_id = ?
            """,
            (int(requested_shares), status_note, order_id),
        )

    def finalize_order(
        self,
        conn: sqlite3.Connection,
        order_id: int,
        status: str,
        filled_shares: int,
        fill_price: float | None,
        executed_date: str,
        executed_at: str,
        status_note: str = "",
    ) -> None:
        conn.execute(
            """
            UPDATE orders
            SET status = ?, filled_shares = ?, fill_price = ?,
                executed_date = ?, executed_at = ?, status_note = ?
            WHERE order_id = ?
            """,
            (
                status,
                int(filled_shares),
                round(fill_price, 6) if fill_price is not None else None,
                executed_date,
                executed_at,
                status_note,
                order_id,
            ),
        )

    def cancel_all_pending_orders(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        executed_date: str,
        executed_at: str,
        status_note: str,
    ) -> int:
        cursor = conn.execute(
            """
            UPDATE orders
            SET status = 'CANCELLED', executed_date = ?, executed_at = ?, status_note = ?
            WHERE season_id = ? AND status = 'PENDING'
            """,
            (executed_date, executed_at, status_note, season_id),
        )
        return int(cursor.rowcount)

    # --- Trades ---
    def record_trade(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        order_id: int,
        ticker: str,
        name: str,
        side: str,
        shares: int,
        price: float,
        gross_amount: float,
        realized_pnl: float | None,
        trade_date: str,
        executed_at: str,
        reason: str,
    ) -> dict[str, Any]:
        cursor = conn.execute(
            """
            INSERT INTO trades (
                season_id, order_id, ticker, name, side, shares, price,
                gross_amount, realized_pnl, trade_date, executed_at, reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                season_id,
                order_id,
                ticker,
                name,
                side,
                int(shares),
                round(price, 6),
                round(gross_amount, 4),
                round(realized_pnl, 4) if realized_pnl is not None else None,
                trade_date,
                executed_at,
                reason,
            ),
        )
        trade_id = int(cursor.lastrowid)
        row = conn.execute(
            "SELECT * FROM trades WHERE trade_id = ?", (trade_id,)
        ).fetchone()
        return dict(row)

    def get_trades(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        since_date: str | None = None,
    ) -> list[dict[str, Any]]:
        if since_date is None:
            rows = conn.execute(
                """
                SELECT * FROM trades
                WHERE season_id = ?
                ORDER BY trade_date DESC, trade_id DESC
                """,
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM trades
                WHERE season_id = ? AND trade_date >= ?
                ORDER BY trade_date ASC, trade_id ASC
                """,
                (season_id, since_date),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Daily Snapshots ---
    def upsert_daily_snapshot(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        snapshot_date: str,
        cash: float,
        market_value: float,
        total_equity: float,
        daily_return_pct: float | None,
        cumulative_return_pct: float,
        positions_json: str,
        created_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO daily_snapshots (
                season_id, snapshot_date, cash, market_value, total_equity,
                daily_return_pct, cumulative_return_pct, positions_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(season_id, snapshot_date) DO UPDATE SET
                cash = excluded.cash,
                market_value = excluded.market_value,
                total_equity = excluded.total_equity,
                daily_return_pct = excluded.daily_return_pct,
                cumulative_return_pct = excluded.cumulative_return_pct,
                positions_json = excluded.positions_json,
                created_at = excluded.created_at
            """,
            (
                season_id,
                snapshot_date,
                round(cash, 4),
                round(market_value, 4),
                round(total_equity, 4),
                round(daily_return_pct, 4) if daily_return_pct is not None else None,
                round(cumulative_return_pct, 4),
                positions_json,
                created_at,
            ),
        )

    def get_daily_snapshots(
        self,
        conn: sqlite3.Connection,
        season_id: int,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT * FROM daily_snapshots
            WHERE season_id = ?
            ORDER BY snapshot_date ASC
            """,
            (season_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Split Events ---
    def has_split_event(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        ticker: str,
        split_date: str,
    ) -> bool:
        row = conn.execute(
            """
            SELECT 1 FROM split_events
            WHERE season_id = ? AND ticker = ? AND split_date = ?
            """,
            (season_id, ticker, split_date),
        ).fetchone()
        return row is not None

    def record_split_event(
        self,
        conn: sqlite3.Connection,
        season_id: int,
        ticker: str,
        split_date: str,
        ratio: float,
        old_shares: int,
        new_shares: int,
        old_avg_cost: float,
        new_avg_cost: float,
        cash_adjustment: float,
        applied_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT OR IGNORE INTO split_events (
                season_id, ticker, split_date, ratio, old_shares, new_shares,
                old_avg_cost, new_avg_cost, cash_adjustment, applied_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                season_id,
                ticker,
                split_date,
                ratio,
                int(old_shares),
                int(new_shares),
                round(old_avg_cost, 6),
                round(new_avg_cost, 6),
                round(cash_adjustment, 4),
                applied_at,
            ),
        )
