#!/bin/bash
cd /home/chak/projects/polymarket-insider
source /home/chak/.hermes/hermes-agent/venv/bin/activate
set -a; source .env; set +a
python bot.py
