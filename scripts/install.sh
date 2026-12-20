#!/usr/bin/env bash
# Set up (or update) the bot on this machine. Idempotent. Run from the checkout: scripts/install.sh
# Needs: python3 (>= 3.11) with venv, Claude Code, a .env (copy .env.example). See README for the full setup.
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"
[ -f .env ] || { echo "no .env: cp .env.example .env and fill it in"; exit 1; }
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | sed 's/^"//; s/"$//'; }
NAME="$(get BOT_NAME)"; NAME="${NAME:-AQL}"
OWNER="$(get OWNER_NAME)"
SLUG="$(echo "$NAME" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9\n' '-')"

# 1. python env
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -c "import slack_bolt, slack_sdk; from mcp.server.mcpserver import MCPServer" && echo "python env ok"

# 2. the bot's own mind, from the template (never overwrites what it has grown)
[ -f SOUL.md ] || sed "s/{{BOT_NAME}}/$NAME/g; s/{{OWNER_NAME}}/${OWNER:-its owner}/g" template/SOUL.md > SOUL.md
mkdir -p memory/journal people state files
for f in template/memory/*.md; do [ -f "memory/$(basename "$f")" ] || cp "$f" memory/; done

# 3. git: the secret scan runs before every push
git config core.hooksPath scripts/hooks

# 4. systemd service (starts at boot, restarts on crash) + log rotation
sed "s#__USER__#$USER#g; s#__HOME__#$HOME#g; s#__DIR__#$DIR#g" systemd/aql.service | sudo tee "/etc/systemd/system/$SLUG.service" >/dev/null
printf '%s/bot.log {\n  weekly\n  rotate 8\n  compress\n  missingok\n  notifempty\n  copytruncate\n}\n' "$DIR" | sudo tee "/etc/logrotate.d/$SLUG" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable "$SLUG.service"
echo "service $SLUG.service enabled: sudo systemctl restart $SLUG; tail -f $DIR/bot.log"

# 5. never sleep
"$DIR/scripts/never-sleep.sh"
