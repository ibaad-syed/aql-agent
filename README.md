# Aql: one Claude across Slack, living on a Raspberry Pi

*Aql* (عقل, said "ah-kul") is Arabic for intellect: the mind's power to reason, from a root meaning to tie or bind.

A Slack agent that runs on a small always-on computer. Every DM, group DM and channel thread its Slack app is part
of streams into **one long-lived Claude Code session, the brain**. The brain answers small things itself and hands
real work to **workers**: background Claude Code sessions that post their own progress and final answer. It runs
**scheduled jobs**, keeps a **journal**, and **dreams** every night: it folds the day into long-term memory, reflects,
and edits its own notes and soul. A **local model** (Ollama) does cheap jobs, and can be the whole brain for a while.

```
Slack app (Socket Mode) ──► bot.py ──► brain (claude -p stream-json; Opus by default, switchable in chat)
                                        │  worker start/send/stop/show/list   schedule add/list/run/pause/remove
                                        ▼
                          agent.py control API (127.0.0.1:18790)
                                        │
                          workers (claude, one per task, per-person permissions, MAX_WORKERS at once)
                                        └──► slack_say / final answer ──► Slack
local-llm ──► Ollama (qwen3:4b on the CPU)        tools/health ──► [machine: 52°C, ram …] on every message
```

This version is for a Raspberry Pi 5 (8 GB) on Raspberry Pi OS (Debian 13, aarch64), but any Linux box works.
The old TypeScript bot is on the `legacy-v1` branch (tag `v1-legacy`).

## Setup on a fresh Pi

### 1. Base packages
```bash
sudo apt update && sudo apt install -y git python3 python3-venv curl iw
git clone https://github.com/<you>/aql-agent.git ~/aql-agent && cd ~/aql-agent
```

### 2. Claude Code + the long-lived token
```bash
curl -fsSL https://claude.ai/install.sh | bash        # installs ~/.local/bin/claude (linux arm64)
```
A headless Pi has no browser login, so the bot signs in with a **long-lived token** (about a year, inference only).
Make it on any computer where you are signed in to Claude (a Claude Pro/Max plan): `claude setup-token`. Put it on
the Pi without printing it:
```bash
mkdir -p ~/.secrets && chmod 700 ~/.secrets
scp ~/.secrets/claude-oauth-token pi:.secrets/claude-oauth-token   # from that computer, or paste it into the file
chmod 600 ~/.secrets/claude-oauth-token
CLAUDE_CODE_OAUTH_TOKEN="$(cat ~/.secrets/claude-oauth-token)" claude -p "say ok"   # check: prints ok
```
`CLAUDE_AUTH=token` (the default) makes the token the sign-in. `CLAUDE_AUTH=login` uses a normal `/login` first.

### 3. Ollama + a local model
```bash
curl -fsSL https://ollama.com/install.sh | sh          # installs the ollama service
ollama pull gemma3:4b      # 3.4 GB, Q4: tools/local-llm (cheap jobs)
ollama pull qwen3:4b       # 2.5 GB, Q4: the brain after "use local" (it can call tools; gemma3 can't)
sudo mkdir -p /etc/systemd/system/ollama.service.d
printf '[Service]\nEnvironment=OLLAMA_CONTEXT_LENGTH=16384\nEnvironment=OLLAMA_KEEP_ALIVE=30m\nEnvironment=OLLAMA_MAX_LOADED_MODELS=1\n' \
  | sudo tee /etc/systemd/system/ollama.service.d/aql.conf && sudo systemctl daemon-reload && sudo systemctl restart ollama
tools/local-llm --stats "say hi in five words"          # check: an answer + tokens/s on stderr
```
Measured on a Pi 5 (8 GB, CPU only, Ollama 0.40, Dec 2026):

| model | answer speed | prompt reading | one-sentence answer | note |
|---|---|---|---|---|
| gemma3:4b | 4.7 tok/s | ~24 tok/s | 35 s | no thinking pause; default for `local-llm` |
| qwen3:4b | 3.5-4.1 tok/s | ~20-24 tok/s | 160-220 s | thinks first (500-750 tokens) even with think off; a JSON classify took 4.5 s |
| qwen3:4b as the brain (Claude Code, Bash only) | | | ~15 min | ran `date` with the Bash tool and answered right; first word after ~11 min |

Use the local model for classify / summarize / gates, not judgement.

### 4. The Slack app
Create an app at https://api.slack.com/apps (or reuse yours). It needs:
- **Socket Mode** on, and an **app-level token** (`xapp-`) with `connections:write`.
- **Bot token scopes** (OAuth & Permissions): `chat:write`, `im:history`, `im:read`, `im:write` (opening DMs), `mpim:history`,
  `mpim:read`, `channels:history`, `channels:read`, `groups:history`, `groups:read`, `users:read`,
  `reactions:write` (the 👀 seen mark), `files:read` (attachments people send), `files:write` (uploads),
  `app_mentions:read`.
- **Event subscriptions → bot events**: `message.im`, `message.mpim`, `message.channels`, `message.groups`,
  `app_mention`. Without a `message.*` event for a kind of conversation, only @-mentions get through there (the bot
  handles `app_mention` for that), and follow-ups in its threads are missed.
- **App Home → Messages tab** on, with "Allow users to send Slash commands and messages from the messages tab".
- Install (or reinstall after adding scopes) to the workspace; copy the bot token (`xoxb-`).
- Check what the token really has (a missing scope fails quietly, e.g. no 👀): `curl -sD- -o/dev/null -H "Authorization: Bearer $SLACK_BOT_TOKEN" https://slack.com/api/auth.test | grep -i x-oauth-scopes`. A `missing_scope` line in `bot.log` names the one to add.

One app = one running bot. Two bots on one app token split the Socket Mode events between them.

### 5. Configure and install
```bash
cp .env.example .env && chmod 600 .env && nano .env    # tokens, ALLOWED_USER_IDS, ADMIN_USER_IDS, BOT_NAME, ...
scripts/install.sh
```
`install.sh` makes the venv, seeds `SOUL.md` and `memory/` from `template/` (never over what the bot has grown),
turns on the pre-push secret scan, installs the systemd service (`<bot name>.service`: starts at boot,
`Restart=always`), log rotation for `bot.log`, and runs `scripts/never-sleep.sh`.

### 6. Never sleep
`scripts/never-sleep.sh` masks `sleep/suspend/hibernate/hybrid-sleep` targets, tells logind to ignore suspend keys
and idle, turns off screen blanking (`raspi-config`, `consoleblank=0`) and Wi-Fi power save (NetworkManager and a
boot service). `scripts/never-sleep.sh --check` prints the state.

### 7. Start and check
```bash
sudo systemctl restart aql && tail -f bot.log           # "AQL (one brain + workers) as U…" then "[api] listening"
```
DM the app in Slack: it answers. `sudo systemctl restart aql` and DM again: it answers again.

## Talking to it
- DM it, or @-mention it in a channel (it answers in a thread, then follows the thread).
- Admin commands (admins only, exact phrases): `use opus` / `use sonnet` / `use haiku` / `use local` switch the
  brain's model (a fresh brain session; memory and journal carry over), `which brain?`, `grant @user`,
  `revoke @user`, `admins`. `stop` interrupts the workers in that conversation.
- `use local` runs the brain on `LOCAL_BRAIN_MODEL` through Ollama's Anthropic-compatible API (Ollama ≥ 0.14),
  slimmed to the Bash tool and a short prompt (a Pi reads ~20 prompt tokens/s; the full brain prompt would take ~20
  min before the first word). A reply takes ~15 min; the bot says so when you switch. It works for "are you there"
  and a shell check, not for real work.

## WhatsApp (optional)
**Guided setup: [docs/whatsapp-setup.md](docs/whatsapp-setup.md)** (`tools/setup-whatsapp` does the technical steps; `--check` verifies; an agent can follow `.claude/skills/setup-whatsapp/`). The manual steps below are the same thing by hand.

Uses Meta's official WhatsApp Cloud API (no ban risk; replies inside the 24 h window are free up to 1,000 a month per
number as of Dec 2026, so check Meta's pricing page before relying on it). Off unless all four `WHATSAPP_*` values in `.env` are set.

1. **Meta app**: developers.facebook.com -> create an app (type Business) -> add the WhatsApp product. Create or pick a
   WhatsApp Business account.
2. **A number**: use Meta's free test number (only 5 pre-approved recipients), or add your own. A real number must not be
   registered in the normal WhatsApp app.
3. **Token**: Business settings -> System users -> make one, give it the app, generate a token with
   `whatsapp_business_messaging` and `whatsapp_business_management` (permanent; the API-setup page token lasts 24 h).
   Put it in `WHATSAPP_TOKEN`; the number's id (API setup page) in `WHATSAPP_PHONE_NUMBER_ID`; the app secret (App settings -> Basic)
   in `WHATSAPP_APP_SECRET`; and make up `WHATSAPP_VERIFY_TOKEN`.
4. **Public URL**: the bot listens on `127.0.0.1:18791/whatsapp` only. Expose just that with Tailscale Funnel
   (enable Funnel for the tailnet first): `tailscale funnel --bg --set-path /whatsapp http://127.0.0.1:18791/whatsapp`
   (check `tailscale funnel status`; the URL is `https://<machine>.<tailnet>.ts.net/whatsapp`).
5. **Webhook**: WhatsApp -> Configuration -> callback URL = that URL, verify token = `WHATSAPP_VERIFY_TOKEN` -> Verify,
   then subscribe to the `messages` field. Restart the bot: `bot.log` shows `[whatsapp] webhook listening`.
6. **Who is who**: copy `channels/identities.example.json` to `state/identities.json` and list each person's ids
   (`slack:U…`, `wa:+<country code><number>`). A number mapped to a person who has a Slack id gets that person's rights
   (admin if they are an admin). Admin rights are never granted from WhatsApp, and `grant` / `use opus` etc. only work in Slack.
   Numbers not in the file are *unknown*: answered read-only, at most `UNKNOWN_SENDER_MAX_PER_HOUR` messages an hour each, or
   dropped with `UNKNOWN_SENDERS=ignore`. Admin over WhatsApp means a shell on your machine, so map only numbers you control.

Conversation ids on other platforms look like `wa:+4915123456789` (Slack's stay `C123` / `C123/ts`); the brain's `slack_say`
sends to them. WhatsApp has no threads or history reads. Tests: `python3 tests/test_channels.py` (fake webhook payloads, no account).
New platforms are one file in `channels/` (see `channels/base.py`) plus a line in `channels/__init__.py`.

## Workers on other computers
A worker can run on another computer (`worker_start machine=<name>`, `worker start --machine <name>`); the brain
lists them with `machines()`. It is the same `claude -p` stream-json session as a local worker, run through
`ssh <machine> "cd <dir> && exec claude -p ..."`: ssh carries the pipe, so turns, answers, mid-task messages and
stop work as for a local worker, and the final answer is posted the same way. Use it for heavy work (builds,
training, big models) and for a computer's own files and apps. Remote workers don't count against `MAX_WORKERS`.
- **Machines**: `machines.json` next to the code (untracked; copy `machines.example.json`). Per machine: `ssh`
  (user@host), `note` (what it is and its rules, shown to the brain), `dir` (work folder there), `claude` and `path`
  (where Claude Code is when a plain ssh shell can't find it), `auth`, and `workers: false` for a machine reachable
  by plain ssh only (Windows: its ssh shell is cmd.exe, not the POSIX shell a worker needs).
- **Access**: this computer's ssh key (`ssh-keygen -t ed25519`) in each machine's `~/.ssh/authorized_keys`, and a
  network between them (e.g. Tailscale). Test with `ssh -o BatchMode=yes <user@host> true`. Adding a key grants
  access: the machine's owner decides.
- **Sign-in**: over ssh a Mac's Claude Code can't read its keychain login ("Not logged in"). With `auth: "token"`
  (default) the bot sends its long-lived token as the first line on the ssh pipe; the far shell reads it into
  `CLAUDE_CODE_OAUTH_TOKEN` and execs claude, so it is never on disk or on a command line there. `auth: "own"` uses
  that computer's own sign-in.
- **Progress posts**: the worker has no MCP tools there. It gets `aql-say "text"` (in `~/.aql-worker/bin/`), which
  reaches this bot's control API through a reverse tunnel ssh opens for that worker (`-R`), and posts only into the
  worker's own conversation. Its prompt and env go in `~/.aql-worker/<name>/` (mode 600).
- **Limits**: admins' workers only; no file uploads from there (`aql-say` is text); `continue_from` only from a
  worker on the same machine (its session lives there). Stopping closes ssh and kills that session's claude there.

## Memory and soul (grown on the machine, never in git)
- `SOUL.md`: who it is and how it wants to be. Seeded from `template/SOUL.md`; the bot edits it.
- `memory/`: long-term notes (`MEMORY.md` is the index loaded into every prompt), `journal/` (automatic, one file a
  day), `reflections.md`, `self-improvement.md`, `open-loops.md`, `machine.md`.
- `people/<slack id>/CLAUDE.md`: a person's working rules, given to workers started for them.
- Built-in jobs: `nightly-dream` (3 am: fold the journal into memory, reflect, improve), `health` (every 5 min:
  temperature, RAM, disk, throttling → `[machine: …]` on every message; BRAIN alert when unwell), `idle-reflect`
  (every 10 min: after an idle hour, one proactive pass).
- `.gitignore` keeps `SOUL.md`, `memory/`, `people/`, `state/`, `files/` and `.env` out of git.

## Shadow mode (optional)
A small local model can guess, for every message that reaches the brain, whether the bot should reply or stay quiet,
and the bot logs that guess next to what the brain really did. It has **no effect on replies**: the guess runs in a
background thread, is skipped when free RAM is under 1.5 GB, and every error is swallowed.
- Turn it on with `SHADOW_MODEL=<ollama model>` in `.env` (empty = off), then restart. The model gets the system
  prompt in `shadow.py` and a user line like `[DM with Dana] Dana: text`, and must answer `REPLY...` or `NO_REPLY`
  (a model fine-tuned for that; a general chat model will be near chance).
- A rule checker (`shadow.check`) derives its own verdict from the message (question or @-mention = REPLY, ack or
  talk between others = NO_REPLY, else UNSURE) and is logged next to the model's answer.
- `state/shadow.jsonl` holds metadata only (time, conversation id, venue, sender kind, model answer, checker verdict,
  latency, and at turn end whether the brain posted); never message text.
- `tools/shadow-report [days]` joins the two: agreement, false and missed replies, how often the checker escalates
  and how many wrong model answers it would have caught. Tests: `python3 tests/test_shadow.py`.

## Files
- `bot.py`: Slack intake (Socket Mode), filters, 👀, `stop`, admin and brain commands, catch-up after downtime.
- `agent.py`: `Brain` (model switch), `Workers` (cap), `Scheduler` (cron / every / once, script jobs), control API.
- `claude_proc.py`: a long-lived `claude -p --input-format stream-json` process (mid-turn messages, interrupt).
- `remote.py`: workers on other computers over ssh (`machines.json`, the sign-in pipe, `aql-say`).
- `prompts.py`: brain, worker and dream prompts (where it is, what it has; SOUL and memory index appended).
- `mcp_tools.py`: the `bot` MCP server: slack_say/read, worker_*, schedule_*.
- `tools/`: `slack-say`, `slack-read`, `worker`, `schedule`, `local-llm`, `health`, `idle-reflect`.
- `scripts/`: `install.sh`, `never-sleep.sh`, `secret-scan.sh`, `hooks/pre-push`.

## Not on a Pi
- Claude in Chrome (`USE_CHROME=1`) needs desktop Chrome, the extension and a claude.ai browser login; off by default.
- claude.ai connectors (Gmail, Drive, Docs, Calendar) come only with a browser login, not with the token.
- Heavy builds, video renders and big models don't fit in 8 GB.

## Before every push
`scripts/secret-scan.sh` (also the pre-push hook) refuses tokens and keys (Slack, Anthropic, OpenAI, GitHub, AWS,
Google, private keys, Slack webhooks), Slack member ids in code, private paths (`memory/`, `people/`, `state/`,
`SOUL.md`, `.env`), and the words in `~/.config/aql/secret-scan-words` (your company or team names, kept outside the
repo). It runs gitleaks too when installed.
