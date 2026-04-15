"""
Configuration for Polymarket Insider bot.
Edit this file or set environment variables.
"""
import os

# ── Polymarket APIs ──
GAMMA_API = "https://gamma-api.polymarket.com"
DATA_API = "https://data-api.polymarket.com"

# ── Polling ──
POLL_INTERVAL_SEC = 10       # How often to poll for new trades
TRADES_PAGE_SIZE = 100       # Max trades per poll

# ── Insider Rules ──
RULE1_MIN_USDC = 10_000      # Cumulative gross buys threshold
RULE2_MAX_AVG_PRICE = 0.5    # Average entry price ceiling
RULE3B_MIN_LIFETIME = 10_000 # Lifetime gross buys for Rule 3b
ALERT_COOLDOWN_SEC = 3600    # Don't re-alert same wallet+market within this window

# ── Database ──
DB_PATH = os.getenv("INSIDER_DB", os.path.join(os.path.dirname(__file__), "insider.db"))

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv("INSIDER_TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("INSIDER_TELEGRAM_CHAT", "")  # Alert destination

# ── Polymarket link base ──
POLYMARKET_URL = "https://polymarket.com/event"
