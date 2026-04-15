"""
Trade ingestion via Polymarket Data API.
Polls /trades endpoint with timestamp-based pagination.
"""
import logging
import time
from datetime import datetime, timezone

import requests

from config import DATA_API, TRADES_PAGE_SIZE
from state import get_db, get_last_trade_ts, update_last_trade_ts, is_fill_seen, insert_fill, update_wallet_market_agg, update_wallet_lifetime, is_first_trade

logger = logging.getLogger(__name__)


def _ts_to_iso(ts_val) -> str:
    """Convert unix timestamp (int) or ISO string to ISO format string."""
    if isinstance(ts_val, (int, float)):
        return datetime.fromtimestamp(ts_val, tz=timezone.utc).isoformat()
    return str(ts_val)


def fetch_recent_trades(since_ts: str = None, limit: int = TRADES_PAGE_SIZE) -> list:
    """
    Fetch trades from Data API since a given timestamp.
    Returns list of normalized trade dicts.
    """
    params = {"limit": limit, "takerOnly": True}
    if since_ts:
        # Convert ISO string to unix for the API
        try:
            if "T" in str(since_ts):
                dt = datetime.fromisoformat(since_ts)
                params["after"] = int(dt.timestamp())
            else:
                params["after"] = int(since_ts)
        except (ValueError, TypeError):
            pass

    try:
        resp = requests.get(f"{DATA_API}/trades", params=params, timeout=20)
        resp.raise_for_status()
        trades = resp.json()
        if not isinstance(trades, list):
            logger.warning(f"Unexpected response type: {type(trades)}")
            return []
        return trades
    except requests.exceptions.RequestException as e:
        logger.error(f"Failed to fetch trades: {e}")
        return []


def normalize_trade(raw: dict) -> dict:
    """
    Normalize a Data API trade into our canonical schema.
    
    Data API fields: proxyWallet, side, asset, conditionId, size, price,
    timestamp, title, slug, icon, eventSlug, outcome, outcomeIndex,
    transactionHash
    """
    side = raw.get("side", "").upper()
    size = float(raw.get("size", 0))
    price = float(raw.get("price", 0))
    usdc = size * price if side == "BUY" else 0

    raw_ts = raw.get("timestamp", "")
    timestamp = _ts_to_iso(raw_ts)

    return {
        "tx_hash": raw.get("transactionHash", ""),
        "log_index": 0,  # Data API doesn't provide log_index
        "wallet": raw.get("proxyWallet", ""),
        "asset_id": raw.get("asset", ""),
        "condition_id": raw.get("conditionId", ""),
        "outcome": raw.get("outcome", ""),
        "side": side,
        "usdc_amount": usdc,
        "shares": size,
        "price": price,
        "market_title": raw.get("title", ""),
        "market_slug": raw.get("slug", ""),
        "event_slug": raw.get("eventSlug", ""),
        "timestamp": timestamp,
    }


def process_trade(conn, fill: dict) -> dict | None:
    """
    Process a single normalized trade:
    1. Deduplicate
    2. Insert raw fill
    3. Update wallet+market aggregates (only for buys)
    4. Update wallet lifetime stats
    5. Return aggregate state for rule evaluation (or None if duplicate/sell)
    """
    tx_hash = fill["tx_hash"]
    if not tx_hash or not fill["wallet"]:
        return None

    if is_fill_seen(conn, tx_hash, fill.get("log_index", 0)):
        return None

    insert_fill(conn, fill)

    # Only process buys for aggregate tracking
    if fill["side"] != "BUY" or fill["usdc_amount"] <= 0:
        return None

    wallet = fill["wallet"]
    condition_id = fill["condition_id"]
    outcome = fill["outcome"]

    # Check if this is the wallet's first trade BEFORE we insert into wallet_lifetime
    wallet_is_new = is_first_trade(conn, wallet)

    # Update wallet+market aggregates
    gross_usdc, gross_shares, avg_price = update_wallet_market_agg(
        conn, wallet, condition_id, outcome,
        fill["usdc_amount"], fill["shares"],
        fill["timestamp"],
        fill.get("market_title", ""),
        fill.get("market_slug", ""),
        fill.get("event_slug", "")
    )

    # Update wallet lifetime
    lifetime_usdc = update_wallet_lifetime(
        conn, wallet, fill["usdc_amount"],
        fill["timestamp"], tx_hash
    )

    return {
        "wallet": wallet,
        "condition_id": condition_id,
        "outcome": outcome,
        "gross_buy_usdc": gross_usdc,
        "gross_buy_shares": gross_shares,
        "avg_entry_price": avg_price,
        "lifetime_gross_usdc": lifetime_usdc,
        "market_title": fill.get("market_title", ""),
        "market_slug": fill.get("market_slug", ""),
        "event_slug": fill.get("event_slug", ""),
        "timestamp": fill["timestamp"],
        "is_first_trade": wallet_is_new,
    }


def poll_once() -> list:
    """
    Single poll cycle: fetch new trades, process them, return candidates.
    Paginates through all available trades since last checkpoint.
    Returns list of aggregate dicts ready for rule evaluation.
    """
    candidates = []

    with get_db() as conn:
        last_ts = get_last_trade_ts(conn)
        all_fills = []
        page_after = last_ts
        pages = 0

        while True:
            raw_trades = fetch_recent_trades(since_ts=page_after)
            if not raw_trades:
                break

            pages += 1
            fills = [normalize_trade(raw) for raw in raw_trades]
            fills.sort(key=lambda f: f["timestamp"])
            all_fills.extend(fills)

            # If we got a full page, there may be more — advance and fetch again
            if len(raw_trades) >= TRADES_PAGE_SIZE:
                page_after = fills[-1]["timestamp"]
            else:
                break

            # Safety: don't paginate more than 10 pages per cycle
            if pages >= 10:
                break

        if not all_fills:
            return []

        logger.info(f"Fetched {len(all_fills)} trades in {pages} page(s) since {last_ts}")

        # Deduplicate and process
        seen_tx = set()
        max_ts = last_ts
        for fill in all_fills:
            if fill["timestamp"] > max_ts:
                max_ts = fill["timestamp"]

            key = (fill["tx_hash"], fill.get("log_index", 0))
            if key in seen_tx:
                continue
            seen_tx.add(key)

            agg = process_trade(conn, fill)
            if agg:
                candidates.append(agg)

        # Advance checkpoint
        if max_ts > last_ts:
            update_last_trade_ts(conn, max_ts)

    return candidates
