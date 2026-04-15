"""
Test script — runs the pipeline without Telegram to verify everything works.
"""
import logging
import json
from datetime import datetime, timezone

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s"
)
logger = logging.getLogger("test")

from ingest import poll_once, fetch_recent_trades, normalize_trade
from rules import evaluate
from state import get_db, get_stats, init_db
from sinks.telegram_sink import format_alert


def main():
    print("=" * 60)
    print("  Polymarket Insider — Pipeline Test")
    print("=" * 60)

    # 1. Test API connectivity
    print("\n[1] Testing Data API connection...")
    trades = fetch_recent_trades(limit=5)
    if trades:
        print(f"  ✓ Got {len(trades)} trades")
        t = trades[0]
        print(f"  Latest: {t.get('title', '?')[:50]} | {t.get('side')} {t.get('size')} @ {t.get('price')}")
    else:
        print("  ✗ No trades returned — check network")
        return

    # 2. Test normalization
    print("\n[2] Testing trade normalization...")
    normalized = normalize_trade(trades[0])
    print(f"  Wallet: {normalized['wallet'][:16]}...")
    print(f"  Side: {normalized['side']}, USDC: {normalized['usdc_amount']:.2f}")
    print(f"  Market: {normalized['market_title'][:50]}")
    print(f"  Slug: {normalized['event_slug']}")

    # 3. Test DB
    print("\n[3] Testing database...")
    init_db()
    with get_db() as conn:
        stats = get_stats(conn)
    print(f"  ✓ DB ready — {stats['fills_processed']} fills, {stats['wallets_tracked']} wallets")

    # 4. Run a poll cycle
    print("\n[4] Running poll cycle...")
    candidates = poll_once()
    print(f"  Found {len(candidates)} buy-side candidate(s)")

    if candidates:
        print("\n  Top candidates:")
        for c in candidates[:5]:
            print(f"    {c['wallet'][:10]}.. | ${c['gross_buy_usdc']:.2f} | "
                  f"avg={c['avg_entry_price']:.3f} | {c.get('market_title', '?')[:40]}")

    # 5. Test rule evaluation
    print("\n[5] Testing rule evaluation...")
    alerts_found = 0
    for c in candidates:
        result = evaluate(c)
        if result.reason_codes:
            print(f"  {result} — {c['wallet'][:10]}.. ${c['gross_buy_usdc']:.2f}")
        if result.triggered:
            alerts_found += 1
            print(f"  🚨 ALERT: {result.reason_codes}")
            msg = format_alert(result.details)
            print(f"\n  --- Telegram message preview ---")
            print(f"  {msg[:200]}...")

    if not alerts_found:
        print("  No alerts triggered (normal — insiders are rare)")

    # 6. Final stats
    print("\n[6] Final stats:")
    with get_db() as conn:
        stats = get_stats(conn)
    for k, v in stats.items():
        print(f"  {k}: {v}")

    print("\n✓ Pipeline test complete")


if __name__ == "__main__":
    main()
