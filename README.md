# Polymarket Insider Bot

Real-time detection of insider-like trading activity on Polymarket.  
Sends Telegram alerts with hyperlinked Polymarket markets.

## How It Works

Polls the Polymarket Data API every 10 seconds for new trades, evaluates 3 rules per wallet+market:

| Rule | Code | Condition |
|------|------|-----------|
| Size | R1_SIZE | Cumulative gross buys ≥ $10,000 on one outcome |
| Price | R2_PRICE | Avg entry price (USDC/shares) < 0.5 |
| New wallet | R3A_NEW_WALLET | First trade ever tracked |
| Strong history | R3B_STRONG_HISTORICAL | Lifetime buys ≥ $10K |

**Alert fires when:** R1 + R2 + (R3a OR R3b)

## Files

```
polymarket-insider/
├── config.py           # Constants, thresholds, API URLs
├── state.py            # SQLite state: fills, aggregates, alerts, cooldown
├── ingest.py           # Data API polling, normalization
├── rules.py            # 3-rule engine with reason codes
├── sinks/
│   └── telegram_sink.py  # Telegram alert formatting + send
├── bot.py              # Main entry: polling loop + Telegram commands
├── test_pipeline.py    # Standalone test (no Telegram needed)
├── .env                # Telegram credentials
└── run.sh              # Launch script
```

## Quick Start

```bash
# Test the pipeline (no Telegram)
source /home/chak/.hermes/hermes-agent/venv/bin/activate
python test_pipeline.py

# Run the bot
chmod +x run.sh
./run.sh
```

## Telegram Commands

- `/start` — Welcome + rule summary
- `/status` — Bot health and processing stats
- `/recent` — Last 10 alerts
- `/help` — Same as /start

## Alert Format

Alerts include:
- Polymarket market link (click to view)
- Polygonscan wallet link (click to investigate)
- Rule breakdown (which rules fired)
- Position size and average entry price

## Configuration

Edit `config.py` or set env vars:
- `INSIDER_TELEGRAM_TOKEN` — Bot token from @BotFather
- `INSIDER_TELEGRAM_CHAT` — Chat ID for alert delivery
- `INSIDER_DB` — SQLite database path (default: insider.db)

## Architecture

See `polymarket-insider-architecture-5a972a.md` for the full spec.
