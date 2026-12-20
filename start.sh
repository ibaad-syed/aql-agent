#!/usr/bin/env bash
# Starts the bot (systemd runs this; see systemd/aql.service). Never-sleep is the OS's job (scripts/never-sleep.sh).
cd "$(dirname "$0")"
export PYTHONUNBUFFERED=1
exec .venv/bin/python bot.py
