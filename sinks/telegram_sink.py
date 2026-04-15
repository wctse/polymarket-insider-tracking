"""
Telegram alert sink — sends insider alerts with Polymarket hyperlinks.
"""
import logging
import time

from telegram import Bot
from telegram.error import TelegramError

from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, POLYMARKET_URL

logger = logging.getLogger(__name__)


def _build_market_link(event_slug: str, market_slug: str) -> str:
    """Build Polymarket market URL."""
    if event_slug:
        return f"{POLYMARKET_URL}/{event_slug}"
    return "https://polymarket.com"


def _build_wallet_link(wallet: str) -> str:
    """Build Polygonscan wallet link."""
    return f"https://polygonscan.com/address/{wallet}"


def format_alert(result_details: dict) -> str:
    """
    Format an insider alert as a Telegram message with hyperlinks.
    """
    wallet = result_details["wallet"]
    market_title = result_details.get("market_title", "Unknown Market")
    outcome = result_details.get("outcome", "?")
    gross_usdc = result_details["gross_buy_usdc"]
    avg_price = result_details["avg_entry_price"]
    lifetime_usdc = result_details.get("lifetime_gross_usdc", 0)
    realized_pnl = result_details.get("realized_pnl", 0)
    event_slug = result_details.get("event_slug", "")
    market_slug = result_details.get("market_slug", "")
    reason_codes = result_details.get("reason_codes", [])

    # Links
    market_url = _build_market_link(event_slug, market_slug)
    wallet_url = _build_wallet_link(wallet)

    # Short wallet display
    short_wallet = f"{wallet[:6]}...{wallet[-4:]}"

    # Reason code descriptions
    reason_map = {
        "R1_SIZE": f"💰 Size ≥ $10K (${gross_usdc:,.0f} in)",
        "R2_PRICE": f"📉 Avg price &lt; 0.5 ({avg_price:.3f})",
        "R3A_NEW_WALLET": "🆕 First-time wallet",
        "R3B_STRONG_PNL": f"📊 Profitable bettor (P&amp;L ${realized_pnl:,.0f}, lifetime ${lifetime_usdc:,.0f})",
    }
    reasons = "\n".join(f"  • {reason_map.get(c, c)}" for c in reason_codes)

    # Market link — Telegram inline format
    market_link = f'<a href="{market_url}">{market_title}</a>'
    wallet_link = f'<a href="{wallet_url}">{short_wallet}</a>'

    msg = (
        f"🚨 <b>Polymarket Insider Alert</b>\n"
        f"\n"
        f"<b>Market:</b> {market_link}\n"
        f"<b>Outcome:</b> {outcome}\n"
        f"<b>Wallet:</b> {wallet_link}\n"
        f"\n"
        f"<b>Signals:</b>\n{reasons}\n"
        f"\n"
        f"<b>Total position:</b> ${gross_usdc:,.0f} USDC @ avg {avg_price:.3f}\n"
        f"<a href=\"{market_url}\">📊 View on Polymarket</a>"
    )

    return msg


class TelegramSink:
    """Sends alerts to a Telegram chat."""

    def __init__(self, token: str = TELEGRAM_BOT_TOKEN, chat_id: str = TELEGRAM_CHAT_ID):
        self.bot = Bot(token=token) if token else None
        self.chat_id = chat_id

    async def send(self, result_details: dict) -> int | None:
        """
        Send alert to Telegram. Returns message_id on success, None on failure.
        """
        if not self.bot or not self.chat_id:
            logger.warning("Telegram not configured — skipping alert send")
            return None

        msg_text = format_alert(result_details)

        try:
            message = await self.bot.send_message(
                chat_id=self.chat_id,
                text=msg_text,
                parse_mode="HTML",
                disable_web_page_preview=True
            )
            logger.info(f"Alert sent to Telegram: msg_id={message.message_id}")
            return message.message_id
        except TelegramError as e:
            logger.error(f"Failed to send Telegram alert: {e}")
            return None

    async def send_text(self, text: str) -> int | None:
        """Send arbitrary text message (for status, /start reply, etc)."""
        if not self.bot or not self.chat_id:
            return None
        try:
            message = await self.bot.send_message(
                chat_id=self.chat_id,
                text=text,
                parse_mode="HTML",
                disable_web_page_preview=True
            )
            return message.message_id
        except TelegramError as e:
            logger.error(f"Failed to send text: {e}")
            return None
