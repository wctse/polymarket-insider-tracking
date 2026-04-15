"""
Polymarket Insider Telegram Bot — main entry point.

Runs two tasks concurrently:
1. Trade polling loop (every POLL_INTERVAL_SEC)
2. Telegram bot command handler

Usage:
    INSIDER_TELEGRAM_TOKEN=<token> INSIDER_TELEGRAM_CHAT=<chat_id> python bot.py
"""
import asyncio
import logging
import os
import signal
import sys
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
from telegram.request import HTTPXRequest

from config import (
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, POLL_INTERVAL_SEC,
    RULE1_MIN_USDC, RULE2_MAX_AVG_PRICE
)
from state import get_db, get_stats, get_recent_alerts, is_alert_on_cooldown, set_alert_cooldown, insert_alert, get_cached_pnl, update_cached_pnl
from ingest import poll_once
from rules import evaluate
from pnl import compute_wallet_pnl
from sinks.telegram_sink import TelegramSink


def _authorized(update: Update) -> bool:
    """Check if the incoming message is from the configured chat."""
    if not TELEGRAM_CHAT_ID:
        return True  # No restriction if chat_id not configured
    return str(update.effective_chat.id) == str(TELEGRAM_CHAT_ID)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("insider-bot")

# ── Global state ──
sink: TelegramSink = None
running = True
poll_count = 0


def _check_pnl(wallet: str) -> tuple[float, bool]:
    """
    Check wallet P&L (designed to run in thread pool).
    Returns (pnl, is_positive).
    """
    try:
        with get_db() as conn:
            cached_pnl, is_stale = get_cached_pnl(conn, wallet, max_age_sec=3600)
            if cached_pnl is not None and not is_stale:
                return cached_pnl, cached_pnl > 0

        # Cache miss or stale — compute
        pnl = compute_wallet_pnl(wallet)
        with get_db() as conn:
            update_cached_pnl(conn, wallet, pnl)
        return pnl, pnl > 0
    except Exception as e:
        logger.error(f"P&L check error for {wallet[:10]}..: {e}")
        return 0.0, False


async def polling_loop():
    """Main trade polling loop — runs forever."""
    global poll_count
    logger.info("Polling loop started")

    while running:
        try:
            candidates = poll_once()
            poll_count += 1

            if candidates:
                logger.info(f"Poll #{poll_count}: {len(candidates)} buy-side updates")

            for agg in candidates:
                result = evaluate(agg)

                if not result.triggered:
                    continue

                details = result.details
                details["reason_codes"] = result.reason_codes
                wallet = details["wallet"]
                cond = details["condition_id"]
                outcome = details["outcome"]

                # P&L gate: check if wallet has positive P&L (non-blocking via thread pool)
                needs_pnl = details.get("needs_pnl_check", False)
                if needs_pnl:
                    loop = asyncio.get_event_loop()
                    try:
                        pnl_value, pnl_positive = await asyncio.wait_for(
                            loop.run_in_executor(None, _check_pnl, wallet),
                            timeout=30
                        )
                    except asyncio.TimeoutError:
                        logger.warning(f"P&L check timed out for {wallet[:10]}..")
                        continue
                    except Exception as e:
                        logger.warning(f"P&L check failed for {wallet[:10]}..: {e}")
                        continue

                    if not pnl_positive:
                        logger.info(
                            f"P&L gate: {wallet[:10]}.. ${details['gross_buy_usdc']:,.0f} buy "
                            f"but P&L=${pnl_value:,.2f} — blocked"
                        )
                        continue

                    # P&L positive — add to alert details
                    details["realized_pnl"] = pnl_value
                    details["reason_codes"].append("R3B_STRONG_PNL")
                    # Remove the volume-only code
                    details["reason_codes"] = [c for c in details["reason_codes"] if c != "R3B_VOLUME"]

                # Check cooldown
                with get_db() as conn:
                    if is_alert_on_cooldown(conn, wallet, cond, outcome, 3600):
                        logger.debug(f"Alert on cooldown: {wallet[:8]}.. {cond[:8]}..")
                        continue

                # Send alert
                logger.info(f"🚨 INSIDER ALERT: {wallet[:10]}.. on {details.get('market_title', '?')[:50]} — {details['reason_codes']}")
                msg_id = await sink.send(details)

                # Record alert + cooldown
                with get_db() as conn:
                    alert_key = f"{wallet}:{cond}:{outcome}"
                    insert_alert(conn, {
                        "wallet": wallet,
                        "condition_id": cond,
                        "outcome": outcome,
                        "reason_codes": ",".join(details["reason_codes"]),
                        "gross_buy_usdc": details["gross_buy_usdc"],
                        "avg_entry_price": details["avg_entry_price"],
                        "alert_key": alert_key,
                        "telegram_msg_id": msg_id or 0
                    })
                    set_alert_cooldown(conn, wallet, cond, outcome)

        except Exception as e:
            logger.error(f"Poll error: {e}", exc_info=True)

        await asyncio.sleep(POLL_INTERVAL_SEC)


# ── Telegram Commands ──

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    text = (
        "🔍 <b>Polymarket Insider Bot</b>\n"
        "\n"
        "Monitoring Polymarket for insider-like activity:\n"
        f"  • Rule 1: Gross buys ≥ ${RULE1_MIN_USDC:,.0f}\n"
        f"  • Rule 2: Avg entry price &lt; {RULE2_MAX_AVG_PRICE}\n"
        "  • Rule 3: New wallet OR profitable bettor (positive P&amp;L)\n"
        "\n"
        "Commands:\n"
        "/status — Bot health and stats\n"
        "/recent — Last 10 alerts\n"
        "/help — This message"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    with get_db() as conn:
        stats = get_stats(conn)
    text = (
        "📊 <b>Bot Status</b>\n"
        f"\n"
        f"Polls completed: {poll_count}\n"
        f"Fills processed: {stats['fills_processed']:,}\n"
        f"Wallets tracked: {stats['wallets_tracked']:,}\n"
        f"Market aggregates: {stats['market_aggregates']:,}\n"
        f"Alerts fired: {stats['alerts_fired']:,}\n"
        f"Last trade: {stats['last_trade_ts'][:19]}Z"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def cmd_recent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return
    with get_db() as conn:
        alerts = get_recent_alerts(conn, limit=10)
    if not alerts:
        await update.message.reply_text("No alerts yet.")
        return
    lines = ["🚨 <b>Recent Alerts</b>\n"]
    for a in alerts:
        ts = datetime.fromtimestamp(a["alerted_at"], tz=timezone.utc).strftime("%m-%d %H:%M")
        short = f"{a['wallet'][:6]}...{a['wallet'][-4:]}"
        lines.append(
            f"{ts} | ${a['gross_buy_usdc']:,.0f} @ {a['avg_entry_price']:.3f}\n"
            f"  {short} → {a['outcome'][:30]} [{a['reason_codes']}]"
        )
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await cmd_start(update, context)


def main():
    global sink, running

    token = TELEGRAM_BOT_TOKEN or os.getenv("INSIDER_TELEGRAM_TOKEN", "")
    chat_id = TELEGRAM_CHAT_ID or os.getenv("INSIDER_TELEGRAM_CHAT", "")

    if not token:
        print("ERROR: Set INSIDER_TELEGRAM_TOKEN environment variable")
        sys.exit(1)

    if not chat_id:
        print("ERROR: Set INSIDER_TELEGRAM_CHAT environment variable")
        sys.exit(1)

    sink = TelegramSink(token=token, chat_id=chat_id)

    # Build Telegram application with generous timeouts
    request = HTTPXRequest(
        read_timeout=40,
        write_timeout=40,
        connect_timeout=20,
        pool_timeout=20,
    )
    app = Application.builder().token(token).request(request).build()

    # Register commands
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("recent", cmd_recent))
    app.add_handler(CommandHandler("help", cmd_help))

    # Graceful shutdown
    def handle_signal(sig, frame):
        global running
        running = False
        logger.info("Shutdown signal received")
        loop = asyncio.get_event_loop()
        loop.call_soon_threadsafe(loop.stop)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    logger.info("Starting Polymarket Insider Bot...")

    # Run both the polling loop and Telegram bot concurrently
    async def combined():
        # Send startup notification
        try:
            await sink.send_text(
                "🟢 <b>Polymarket Insider Bot started</b>\n"
                f"Polling every {POLL_INTERVAL_SEC}s for insider activity..."
            )
        except Exception as e:
            logger.warning(f"Could not send startup message: {e}")

        # Start trade polling
        poll_task = asyncio.create_task(polling_loop())

        # Let Telegram run polling in its own way
        # We use a simpler approach: just run polling loop and handle Telegram via raw API
        await poll_task

    # Simple approach: run trade polling in background, Telegram in foreground
    import threading

    def run_polling_in_thread():
        """Run the async polling loop in a separate thread."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(polling_loop())

    poll_thread = threading.Thread(target=run_polling_in_thread, daemon=True)
    poll_thread.start()

    # Run Telegram bot in main thread
    app.run_polling(
        drop_pending_updates=True,
        poll_interval=2.0,
        timeout=30,
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
