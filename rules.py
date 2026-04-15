"""
Insider rule engine — evaluates the 3 rules from the architecture spec.

Rule 1 (SIZE):  cumulative gross buys >= $10,000 on one wallet + one outcome
Rule 2 (PRICE):  avg entry price (usdc/shares) < 0.5
Rule 3a:         wallet's first trade ever (new to Polymarket)
Rule 3b:         lifetime gross buys >= $10,000 AND realized P&L > 0

P&L Gate: ALL alerts require positive realized P&L (except new wallets / Rule 3a).
P&L is computed at alert-fire time (in bot.py), NOT during ingestion.

Candidate = Rule 1 AND Rule 2 AND (Rule 3a OR (Rule 3b AND positive P&L))
"""
import logging
from dataclasses import dataclass

from config import RULE1_MIN_USDC, RULE2_MAX_AVG_PRICE, RULE3B_MIN_LIFETIME

logger = logging.getLogger(__name__)


@dataclass
class RuleResult:
    triggered: bool
    reason_codes: list[str]
    details: dict

    def __str__(self):
        codes = ", ".join(self.reason_codes)
        return f"{'🚨' if self.triggered else '✓'} [{codes}]" if self.reason_codes else "No trigger"


def evaluate(agg: dict) -> RuleResult:
    """
    Evaluate insider rules against a wallet+market aggregate state.
    Fast path: checks R1+R2+R3a without any external calls.
    P&L check (Rule 3b) is deferred to bot.py at alert-fire time.
    
    Args:
        agg: dict with wallet, condition_id, outcome, gross_buy_usdc,
             avg_entry_price, lifetime_gross_usdc, market_title, etc.
    """
    reason_codes = []
    wallet = agg["wallet"]
    gross_usdc = agg["gross_buy_usdc"]
    avg_price = agg["avg_entry_price"]
    lifetime_usdc = agg.get("lifetime_gross_usdc", 0)

    # Rule 1: Size threshold
    r1 = gross_usdc >= RULE1_MIN_USDC
    if r1:
        reason_codes.append("R1_SIZE")

    # Rule 2: Price threshold (only meaningful if R1 passed)
    r2 = avg_price < RULE2_MAX_AVG_PRICE if avg_price > 0 else False
    if r2:
        reason_codes.append("R2_PRICE")

    if not (r1 and r2):
        return RuleResult(
            triggered=False,
            reason_codes=reason_codes,
            details={
                "gross_buy_usdc": gross_usdc,
                "avg_entry_price": avg_price,
                "r1": r1, "r2": r2, "r3a": None, "r3b": None
            }
        )

    # Rule 3a: New wallet — checked in process_trade() before wallet_lifetime insert
    r3a = agg.get("is_first_trade", False)

    if r3a:
        reason_codes.append("R3A_NEW_WALLET")
        # New wallet bypasses P&L gate — alert immediately
        return RuleResult(
            triggered=True,
            reason_codes=reason_codes,
            details={
                "wallet": wallet,
                "condition_id": agg["condition_id"],
                "outcome": agg["outcome"],
                "gross_buy_usdc": gross_usdc,
                "avg_entry_price": avg_price,
                "lifetime_gross_usdc": lifetime_usdc,
                "market_title": agg.get("market_title", ""),
                "market_slug": agg.get("market_slug", ""),
                "event_slug": agg.get("event_slug", ""),
                "r1": r1, "r2": r2, "r3a": r3a, "r3b": False,
                "needs_pnl_check": False,
            }
        )

    # Not a new wallet — needs P&L check at alert-fire time
    # Return as "candidate" — bot.py will compute P&L before sending
    r3b_volume = lifetime_usdc >= RULE3B_MIN_LIFETIME
    if r3b_volume:
        reason_codes.append("R3B_VOLUME")

    return RuleResult(
        triggered=r3b_volume,  # Tentative — P&L gate in bot.py
        reason_codes=reason_codes,
        details={
            "wallet": wallet,
            "condition_id": agg["condition_id"],
            "outcome": agg["outcome"],
            "gross_buy_usdc": gross_usdc,
            "avg_entry_price": avg_price,
            "lifetime_gross_usdc": lifetime_usdc,
            "market_title": agg.get("market_title", ""),
            "market_slug": agg.get("market_slug", ""),
            "event_slug": agg.get("event_slug", ""),
            "r1": r1, "r2": r2, "r3a": r3a, "r3b": False,
            "needs_pnl_check": r3b_volume,  # Flag for bot.py
        }
    )
