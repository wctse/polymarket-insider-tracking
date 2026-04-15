#!/bin/bash
# Run Polymarket Insider Bot
# Loads .env and starts the bot with polling + Telegram command handler

cd "$(dirname "$0")"

# Load env
set -a
source .env
set +a

# Activate venv
source /home/chak/.hermes/hermes-agent/venv/bin/activate

echo "Starting Polymarket Insider Bot..."
exec python bot.py
