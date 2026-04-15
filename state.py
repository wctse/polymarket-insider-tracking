"""
SQLite state management — per-wallet+market aggregates, wallet lifetime stats,
alert deduplication, and checkpoint tracking.
"""
import sqlite3
import time
from contextlib import contextmanager
from config import DB_PATH


def init_db(path: str = DB_PATH) -> sqlite3.Connection:
    """Create tables if needed and return connection."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")

    conn.executescript("""
    -- Raw fills we've already processed (dedupe by tx_hash + log_index)
    CREATE TABLE IF NOT EXISTS fills (
        tx_hash        TEXT NOT NULL,
        log_index      INTEGER NOT NULL DEFAULT 0,
        wallet         TEXT NOT NULL,
        asset_id       TEXT NOT NULL,
        condition_id   TEXT NOT NULL,
        outcome        TEXT NOT NULL,
        side           TEXT NOT NULL,
        usdc_amount    REAL NOT NULL,
        shares         REAL NOT NULL,
        price          REAL NOT NULL,
        market_title   TEXT DEFAULT '',
        market_slug    TEXT DEFAULT '',
        event_slug     TEXT DEFAULT '',
        timestamp      TEXT NOT NULL,
        ingested_at    REAL NOT NULL,
        PRIMARY KEY (tx_hash, log_index)
    );

    -- Per (wallet, condition_id, outcome) aggregates
    CREATE TABLE IF NOT EXISTS wallet_market_agg (
        wallet          TEXT NOT NULL,
        condition_id    TEXT NOT NULL,
        outcome         TEXT NOT NULL,
        gross_buy_usdc  REAL NOT NULL DEFAULT 0,
        gross_buy_shares REAL NOT NULL DEFAULT 0,
        avg_entry_price REAL NOT NULL DEFAULT 0,
        first_buy_ts    TEXT DEFAULT '',
        last_buy_ts     TEXT DEFAULT '',
        market_title    TEXT DEFAULT '',
        market_slug     TEXT DEFAULT '',
        event_slug      TEXT DEFAULT '',
        updated_at      REAL NOT NULL,
        PRIMARY KEY (wallet, condition_id, outcome)
    );

    -- Per-wallet lifetime stats
    CREATE TABLE IF NOT EXISTS wallet_lifetime (
        wallet              TEXT PRIMARY KEY,
        first_seen_ts       TEXT NOT NULL,
        first_seen_tx       TEXT NOT NULL,
        lifetime_gross_usdc REAL NOT NULL DEFAULT 0,
        realized_pnl        REAL NOT NULL DEFAULT 0,
        pnl_computed_at     REAL DEFAULT 0,
        updated_at          REAL NOT NULL
    );

    -- Alert deduplication
    CREATE TABLE IF NOT EXISTS alerts (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        wallet          TEXT NOT NULL,
        condition_id    TEXT NOT NULL,
        outcome         TEXT NOT NULL,
        reason_codes    TEXT NOT NULL,
        gross_buy_usdc  REAL NOT NULL,
        avg_entry_price REAL NOT NULL,
        alert_key       TEXT NOT NULL,
        alerted_at      REAL NOT NULL,
        telegram_msg_id INTEGER DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_alerts_key ON alerts(alert_key, alerted_at);

    -- Checkpoint: last processed trade timestamp
    CREATE TABLE IF NOT EXISTS checkpoint (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );

    -- Wallet + market alerts sent (for cooldown)
    CREATE TABLE IF NOT EXISTS alert_cooldown (
        wallet       TEXT NOT NULL,
        condition_id TEXT NOT NULL,
        outcome      TEXT NOT NULL,
        last_alert   REAL NOT NULL,
        PRIMARY KEY (wallet, condition_id, outcome)
    );
    """)

    # Migrate: add pnl_computed_at column if missing (existing DBs)
    try:
        conn.execute("SELECT pnl_computed_at FROM wallet_lifetime LIMIT 1")
    except sqlite3.OperationalError:
        conn.execute("ALTER TABLE wallet_lifetime ADD COLUMN pnl_computed_at REAL DEFAULT 0")
        conn.commit()

    # Seed checkpoint if empty
    row = conn.execute("SELECT value FROM checkpoint WHERE key='last_trade_ts'").fetchone()
    if not row:
        conn.execute(
            "INSERT INTO checkpoint(key,value) VALUES('last_trade_ts', ?)",
            (_initial_timestamp(),)
        )
        conn.commit()

    return conn


def _initial_timestamp() -> str:
    """Start from 5 minutes ago on first run to catch recent trades."""
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()


@contextmanager
def get_db(path: str = DB_PATH):
    """Context manager for database access."""
    conn = init_db(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_last_trade_ts(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM checkpoint WHERE key='last_trade_ts'").fetchone()
    return row[0] if row else _initial_timestamp()


def update_last_trade_ts(conn: sqlite3.Connection, ts: str):
    conn.execute(
        "INSERT OR REPLACE INTO checkpoint(key,value) VALUES('last_trade_ts', ?)",
        (ts,)
    )


def is_fill_seen(conn: sqlite3.Connection, tx_hash: str, log_index: int = 0) -> bool:
    row = conn.execute(
        "SELECT 1 FROM fills WHERE tx_hash=? AND log_index=?", (tx_hash, log_index)
    ).fetchone()
    return row is not None


def insert_fill(conn: sqlite3.Connection, fill: dict):
    conn.execute("""
        INSERT OR IGNORE INTO fills
        (tx_hash, log_index, wallet, asset_id, condition_id, outcome, side,
         usdc_amount, shares, price, market_title, market_slug, event_slug,
         timestamp, ingested_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        fill["tx_hash"], fill.get("log_index", 0),
        fill["wallet"], fill.get("asset_id", ""),
        fill["condition_id"], fill["outcome"], fill["side"],
        fill["usdc_amount"], fill["shares"], fill["price"],
        fill.get("market_title", ""), fill.get("market_slug", ""),
        fill.get("event_slug", ""), fill["timestamp"], time.time()
    ))


def update_wallet_market_agg(conn: sqlite3.Connection, wallet: str,
                              condition_id: str, outcome: str,
                              buy_usdc: float, buy_shares: float,
                              trade_ts: str, market_title: str = "",
                              market_slug: str = "", event_slug: str = ""):
    """Update per-wallet+market aggregates and return new state."""
    row = conn.execute("""
        SELECT gross_buy_usdc, gross_buy_shares, first_buy_ts
        FROM wallet_market_agg
        WHERE wallet=? AND condition_id=? AND outcome=?
    """, (wallet, condition_id, outcome)).fetchone()

    if row:
        old_usdc, old_shares, first_ts = row
        new_usdc = old_usdc + buy_usdc
        new_shares = old_shares + buy_shares
        avg_price = new_usdc / new_shares if new_shares > 0 else 0
        conn.execute("""
            UPDATE wallet_market_agg SET
                gross_buy_usdc=?, gross_buy_shares=?, avg_entry_price=?,
                last_buy_ts=?, market_title=?, market_slug=?, event_slug=?,
                updated_at=?
            WHERE wallet=? AND condition_id=? AND outcome=?
        """, (new_usdc, new_shares, avg_price, trade_ts,
              market_title, market_slug, event_slug, time.time(),
              wallet, condition_id, outcome))
    else:
        new_usdc = buy_usdc
        new_shares = buy_shares
        avg_price = buy_usdc / buy_shares if buy_shares > 0 else 0
        conn.execute("""
            INSERT INTO wallet_market_agg
            (wallet, condition_id, outcome, gross_buy_usdc, gross_buy_shares,
             avg_entry_price, first_buy_ts, last_buy_ts, market_title,
             market_slug, event_slug, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (wallet, condition_id, outcome, new_usdc, new_shares, avg_price,
              trade_ts, trade_ts, market_title, market_slug, event_slug, time.time()))

    return new_usdc, new_shares, new_usdc / new_shares if new_shares > 0 else 0


def update_wallet_lifetime(conn: sqlite3.Connection, wallet: str,
                             buy_usdc: float, trade_ts: str, tx_hash: str):
    """Update wallet lifetime stats."""
    row = conn.execute(
        "SELECT lifetime_gross_usdc FROM wallet_lifetime WHERE wallet=?",
        (wallet,)
    ).fetchone()

    if row:
        conn.execute("""
            UPDATE wallet_lifetime SET
                lifetime_gross_usdc = lifetime_gross_usdc + ?, updated_at=?
            WHERE wallet=?
        """, (buy_usdc, time.time(), wallet))
        return row[0] + buy_usdc
    else:
        conn.execute("""
            INSERT INTO wallet_lifetime
            (wallet, first_seen_ts, first_seen_tx, lifetime_gross_usdc,
             realized_pnl, updated_at)
            VALUES (?, ?, ?, ?, 0, ?)
        """, (wallet, trade_ts, tx_hash, buy_usdc, time.time()))
        return buy_usdc


def get_cached_pnl(conn: sqlite3.Connection, wallet: str,
                    max_age_sec: int = 3600) -> tuple[float | None, bool]:
    """
    Get cached P&L for a wallet.
    Returns (pnl_value, is_stale) — pnl_value is None if never computed.
    is_stale=True means cache needs recomputation.
    """
    row = conn.execute("""
        SELECT realized_pnl, pnl_computed_at FROM wallet_lifetime WHERE wallet=?
    """, (wallet,)).fetchone()
    if not row:
        return None, True
    pnl, computed_at = row
    # pnl_computed_at=0 means never computed
    if computed_at is None or computed_at == 0:
        return None, True
    # Stale if older than max_age_sec
    if (time.time() - computed_at) > max_age_sec:
        return pnl, True  # Return stale value, not None — we know it was computed
    return pnl, False


def update_cached_pnl(conn: sqlite3.Connection, wallet: str, pnl: float):
    """Update the cached P&L and timestamp for a wallet."""
    conn.execute("""
        UPDATE wallet_lifetime SET realized_pnl=?, pnl_computed_at=?, updated_at=?
        WHERE wallet=?
    """, (pnl, time.time(), time.time(), wallet))


def is_first_trade(conn: sqlite3.Connection, wallet: str) -> bool:
    """Check if this is the wallet's first trade (Rule 3a)."""
    row = conn.execute(
        "SELECT first_seen_ts FROM wallet_lifetime WHERE wallet=?",
        (wallet,)
    ).fetchone()
    return row is None


def is_alert_on_cooldown(conn: sqlite3.Connection, wallet: str,
                          condition_id: str, outcome: str,
                          cooldown_sec: int) -> bool:
    row = conn.execute("""
        SELECT last_alert FROM alert_cooldown
        WHERE wallet=? AND condition_id=? AND outcome=?
    """, (wallet, condition_id, outcome)).fetchone()
    if not row:
        return False
    return (time.time() - row[0]) < cooldown_sec


def set_alert_cooldown(conn: sqlite3.Connection, wallet: str,
                        condition_id: str, outcome: str):
    conn.execute("""
        INSERT OR REPLACE INTO alert_cooldown(wallet, condition_id, outcome, last_alert)
        VALUES (?, ?, ?, ?)
    """, (wallet, condition_id, outcome, time.time()))


def insert_alert(conn: sqlite3.Connection, alert: dict):
    conn.execute("""
        INSERT INTO alerts
        (wallet, condition_id, outcome, reason_codes, gross_buy_usdc,
         avg_entry_price, alert_key, alerted_at, telegram_msg_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        alert["wallet"], alert["condition_id"], alert["outcome"],
        alert["reason_codes"], alert["gross_buy_usdc"],
        alert["avg_entry_price"], alert["alert_key"],
        time.time(), alert.get("telegram_msg_id", 0)
    ))


def get_recent_alerts(conn: sqlite3.Connection, limit: int = 10) -> list:
    rows = conn.execute("""
        SELECT wallet, condition_id, outcome, reason_codes, gross_buy_usdc,
               avg_entry_price, alerted_at
        FROM alerts ORDER BY alerted_at DESC LIMIT ?
    """, (limit,)).fetchall()
    return [{
        "wallet": r[0], "condition_id": r[1], "outcome": r[2],
        "reason_codes": r[3], "gross_buy_usdc": r[4],
        "avg_entry_price": r[5], "alerted_at": r[6]
    } for r in rows]


def get_stats(conn: sqlite3.Connection) -> dict:
    fills = conn.execute("SELECT COUNT(*) FROM fills").fetchone()[0]
    wallets = conn.execute("SELECT COUNT(*) FROM wallet_lifetime").fetchone()[0]
    aggs = conn.execute("SELECT COUNT(*) FROM wallet_market_agg").fetchone()[0]
    alerts = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    last_ts = get_last_trade_ts(conn)
    return {
        "fills_processed": fills,
        "wallets_tracked": wallets,
        "market_aggregates": aggs,
        "alerts_fired": alerts,
        "last_trade_ts": last_ts
    }
