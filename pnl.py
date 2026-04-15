"""
Wallet P&L computation from Polymarket trade history.

Fetches all trades for a wallet via Data API, groups by (condition_id, outcome),
and computes realized P&L from closed positions and resolved markets.
"""
import logging
import json
from collections import defaultdict

import requests

from config import DATA_API, GAMMA_API

logger = logging.getLogger(__name__)


def fetch_wallet_trades(wallet: str, max_pages: int = 10) -> list:
    """
    Fetch all trades for a wallet from the Data API.
    Paginates using 'after' timestamp to get complete history.
    """
    all_trades = []
    after_ts = None

    for page in range(max_pages):
        try:
            params = {"proxyWallet": wallet, "limit": 500}
            if after_ts:
                params["after"] = after_ts

            resp = requests.get(f"{DATA_API}/trades", params=params, timeout=20)
            resp.raise_for_status()
            trades = resp.json()
            if not isinstance(trades, list) or not trades:
                break

            all_trades.extend(trades)

            # If we got a full page, there may be more — advance by last timestamp
            if len(trades) >= 500:
                last_ts = trades[-1].get("timestamp", "")
                if last_ts and last_ts != after_ts:
                    after_ts = last_ts
                else:
                    break
            else:
                break

        except requests.exceptions.RequestException as e:
            logger.error(f"Failed fetching trades for {wallet[:10]}.. (page {page}): {e}")
            break

    if len(all_trades) > 500:
        logger.info(f"Fetched {len(all_trades)} trades for {wallet[:10]}.. in {(page+1)} pages")
    return all_trades


def fetch_market_resolution(condition_id: str) -> dict | None:
    """
    Check if a market is resolved and which outcome won.
    Returns {'resolved': True, 'winning_outcome': 'Yes'|'No', 'winning_index': 0|1}
    or None if not resolved / error.
    """
    try:
        resp = requests.get(
            f"{GAMMA_API}/markets",
            params={"conditionId": condition_id, "limit": 1},
            timeout=10,
        )
        resp.raise_for_status()
        markets = resp.json()
        if not markets:
            return None

        market = markets[0]
        closed = market.get("closed", False)
        if not closed:
            return None

        # Parse outcome prices — double-encoded JSON string
        prices_raw = market.get("outcomePrices", "[]")
        if isinstance(prices_raw, str):
            prices = json.loads(prices_raw)
        else:
            prices = prices_raw

        if not prices:
            return None

        # A resolved market has exactly one outcome at "1" (or very close)
        for i, p in enumerate(prices):
            if float(p) > 0.99:
                outcomes_raw = market.get("outcomes", "[]")
                if isinstance(outcomes_raw, str):
                    outcomes = json.loads(outcomes_raw)
                else:
                    outcomes = outcomes_raw
                winning_outcome = outcomes[i] if i < len(outcomes) else str(i)
                return {
                    "resolved": True,
                    "winning_outcome": winning_outcome,
                    "winning_index": i,
                }

        # Closed but no clear winner (expired worthless / both at 0)
        return {"resolved": True, "winning_outcome": None, "winning_index": None}

    except (requests.exceptions.RequestException, json.JSONDecodeError, KeyError, ValueError) as e:
        logger.debug(f"Resolution check failed for {condition_id[:16]}..: {e}")
        return None


def compute_wallet_pnl(wallet: str) -> float:
    """
    Compute realized P&L for a wallet from all their trade history.
    
    Logic:
    - Group trades by (condition_id, outcome)
    - For each position:
      * Cost basis = sum of (size * price) for all BUYS
      * Proceeds = sum of (size * price) for all SELLS
      * If market is resolved and outcome won: remaining shares worth $1 each
      * If market is resolved and outcome lost: remaining shares worth $0
    - P&L = total_proceeds + value_of_open_positions - total_cost_basis
    
    Returns total realized P&L in USDC.
    """
    trades = fetch_wallet_trades(wallet)
    if not trades:
        return 0.0

    # Group by (condition_id, outcome)
    positions = defaultdict(lambda: {
        "buys": [],       # list of (size, price)
        "sells": [],      # list of (size, price)
        "condition_id": "",
    })

    for t in trades:
        side = t.get("side", "").upper()
        condition_id = t.get("conditionId", "")
        outcome = t.get("outcome", "")
        size = float(t.get("size", 0))
        price = float(t.get("price", 0))

        if not condition_id or size <= 0:
            continue

        key = (condition_id, outcome)
        positions[key]["condition_id"] = condition_id

        if side == "BUY":
            positions[key]["buys"].append((size, price))
        elif side == "SELL":
            positions[key]["sells"].append((size, price))

    if not positions:
        return 0.0

    # Collect unique condition_ids to batch-check resolution
    condition_ids = list({p["condition_id"] for p in positions.values()})
    resolutions = {}
    for cid in condition_ids:
        res = fetch_market_resolution(cid)
        if res:
            resolutions[cid] = res

    # Compute P&L per position
    total_pnl = 0.0

    for (condition_id, outcome), pos in positions.items():
        # Cost basis from buys
        total_bought_shares = sum(s for s, _ in pos["buys"])
        total_cost = sum(s * p for s, p in pos["buys"])

        # Proceeds from sells
        total_sold_shares = sum(s for s, _ in pos["sells"])
        total_proceeds = sum(s * p for s, p in pos["sells"])

        remaining_shares = total_bought_shares - total_sold_shares

        res = resolutions.get(condition_id)
        if res and res["resolved"]:
            # Normalize to lowercase for comparison (API may return different casing)
            winning = (res["winning_outcome"] or "").lower()
            held = (outcome or "").lower()
            is_winner = winning and winning == held

            if remaining_shares > 0:
                # Long position — value remaining shares
                if is_winner:
                    # Winning outcome — each share worth $1
                    total_proceeds += remaining_shares * 1.0
                # Losing outcome — shares worthless, no addition
            elif remaining_shares < 0:
                # Short position — must cover at resolution price
                if is_winner:
                    # Short on winning outcome — must buy back at $1, add to cost
                    total_cost += abs(remaining_shares) * 1.0
                # Short on losing outcome — expires worthless, free profit

        position_pnl = total_proceeds - total_cost
        total_pnl += position_pnl

    logger.info(
        f"P&L for {wallet[:10]}..: ${total_pnl:,.2f} "
        f"across {len(positions)} positions, {len(resolutions)} resolved"
    )

    return round(total_pnl, 2)
