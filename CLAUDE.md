# CLAUDE.md

## Project Overview

aql-agent is a TypeScript AI agent for Raspberry Pi 5. It uses the Vercel AI SDK v6 with Claude (Anthropic) and supports CLI + Slack channels. It features persistent memory, scheduled jobs, self-modification via Claude Code, and self-deployment.

## Commands

- `npm run dev` -- run from source with tsx
- `npm run build` -- compile TypeScript to `dist/` and copy `system-prompt.txt`
- `npm start` -- run compiled `dist/index.js`

## Architecture

**Startup flow** (`src/index.ts`):
1. `loadSettings()` reads `.env` + `src/system-prompt.txt`
2. `Scheduler` is created (tools need a reference to it)
3. `buildToolSet(scheduler)` assembles all built-in tools
4. `loadMCPClients()` reads `.mcp.json`, connects MCP servers via stdio
5. MCP tools are merged with built-in tools
6. `Agent` is constructed with settings + merged tools
7. Channels are built and wired to `agent.getReply(msg)`
8. Scheduler and heartbeat are wired to the agent and channels
9. Channels start, then a 3-second delayed resume check runs (`checkResumeAfterRestart`)

**Agent** (`src/agent.ts`):
- Wraps `ToolLoopAgent` from AI SDK v6
- Holds a `Map<string, ModelMessage[]>` for per-conversation history
- Key is `channel:senderId` for DMs, `channel:groupId` for groups
- `getReply()` appends user message, calls `agent.generate()`, appends response, persists to disk
- `runSystemPrompt()` is stateless (fresh messages each call) to avoid token bloat for heartbeat/scheduler
- `isBusy()` tracks active requests so heartbeat can skip when agent is in-flight
- `prepareCall` injects core memory + recent journals into instructions via `assembleContext()`

**Conversations** (`src/conversations.ts`):
- Persists conversation history to `data/conversations/` as JSON
- Trimmed to `MAX_HISTORY_MESSAGES` (100) on save
- Conversations survive restarts

**Memory** (`src/memory.ts`):
- 3-tier system: CORE.md (always loaded), journals (today+yesterday loaded), long-term (searchable)
- `assembleContext()` injects core memory and recent journals into the system prompt
- All files stored in `data/memories/` (gitignored)

**Tools** (`src/tools/`):
- `system-info.ts` -- `get_system_info`: hostname, platform, arch, node version, uptime, memory
- `get-time.ts` -- `get_time`: current UTC ISO timestamp
- `anthropic.ts` -- Anthropic provider tools: `webSearch`, `webFetch` (server-side, zero-config)
- `memory-tools.ts` -- `memory` (file CRUD), `memory_search`, `memory_list`
- `skills.ts` -- `list_skills`, `read_skill`, `create_skill`, `update_skill`, `delete_skill`
- `claude-code.ts` -- `spawn_claude_code`: runs Claude Code CLI for self-modification
- `scheduler.ts` -- `create_job`, `list_jobs`, `get_job`, `update_job`, `delete_job`
- `deploy.ts` -- `deploy_and_restart`: build, commit, push, restart service with resume message
- `index.ts` -- `buildToolSet(scheduler)` merges all tools

**Scheduler** (`src/scheduler.ts`):
- Cron-based and interval-based job scheduling
- Jobs persisted to `data/jobs.json`
- Executes prompts via `agent.runSystemPrompt()` and sends results to channels
- Tick loop runs every 60 seconds

**Deploy & Resume** (`src/tools/deploy.ts`, `src/resume.ts`):
- `deploy_and_restart` tool: builds, git adds/commits/pushes, writes resume file, restarts service
- `checkResumeAfterRestart()`: on startup, checks `data/self-update-pending.json`, sends resume message to the originating channel, deletes the file
- Enables the agent to deploy its own code changes and confirm success after restart

**Heartbeat** (`src/health.ts`):
- Configurable interval via `HEARTBEAT_INTERVAL_MS` (default 5 minutes)
- Reads custom prompt from `data/memories/HEARTBEAT.md` if present
- Skips if `agent.isBusy()` to avoid rate limit collisions
- Only sends channel alerts if the response doesn't contain "HEARTBEAT_OK"

**MCP** (`src/mcp.ts`):
- Reads `.mcp.json` from project root
- Connects each server via `Experimental_StdioMCPTransport`
- Returns `{ clients, shutdown }` handle
- Currently configured with Playwright MCP (`@playwright/mcp --headless`)

**Channels** (`src/channels/`):
- `base.ts` -- abstract `Channel` with `onMessage()`, `start()`, `stop()`, `send()`
- `cli.ts` -- readline-based interactive channel
- `slack.ts` -- Slack socket mode, handles DMs, mentions, and thread replies

**Config** (`src/config.ts`):
- Loads env vars via `dotenv/config`
- System prompt loaded from `src/system-prompt.txt` (resolved via `import.meta.url`)
- Build step copies `system-prompt.txt` to `dist/`
- Settings include: `heartbeatIntervalMs`, `heartbeatChannel`, `maxSteps`

## Key Patterns

- ES modules throughout (`"type": "module"` in package.json, `Node16` module resolution)
- All local imports use `.js` extension (required by Node16 ESM)
- `ToolLoopAgent` handles the tool-calling loop; agent just manages conversations
- Anthropic provider tools (webSearch, webFetch) are server-side -- Anthropic executes them, no local config needed
- Memory and skills are client-side tools with file-based storage in `data/`
- MCP servers are defined in `.mcp.json`, not in source code
- System prompts (heartbeat, scheduler) are stateless -- no history accumulation to avoid token bloat
- Agent tracks `activeRequests` so background tasks (heartbeat) skip when busy, preventing rate limit collisions
- Skills stored in `data/skills/<name>/SKILL.md` for reusable instruction sets

## File Layout

```
src/
  index.ts              Entry point, wiring
  agent.ts              ToolLoopAgent + conversation map + busy tracking
  config.ts             Settings from .env + system-prompt.txt
  models.ts             Message type, conversationKey(), formatForAgent()
  conversations.ts      Persist/load conversation history to data/conversations/
  memory.ts             Memory system: core, journals, search, assembleContext()
  health.ts             Heartbeat with busy-check and agentic reasoning
  resume.ts             Post-restart resume message sender
  scheduler.ts          Cron/interval job scheduler
  system-prompt.txt     System prompt (plain text)
  mcp.ts                MCP client loader
  tools/
    index.ts            buildToolSet() barrel
    system-info.ts      get_system_info
    get-time.ts         get_time
    anthropic.ts        webSearch, webFetch
    memory-tools.ts     memory, memory_search, memory_list
    skills.ts           Skill CRUD tools
    claude-code.ts      spawn_claude_code
    scheduler.ts        Job CRUD tools
    deploy.ts           deploy_and_restart (build, commit, push, restart)
  channels/
    base.ts             Abstract Channel
    cli.ts              CLI channel
    slack.ts            Slack channel
data/                   (gitignored)
  conversations/        Persisted conversation histories
  memories/             Memory files (CORE.md, journal/, etc.)
  skills/               Skill definitions
  jobs.json             Scheduled jobs
  self-update-pending.json  Resume file for deploy_and_restart
scripts/
  install.sh            One-shot Pi setup
  update.sh             Git pull + rebuild + restart
systemd/
  aql-agent.service     Main service unit (Restart=always)
  aql-agent-update.*    Auto-update service + timer
```

## Platform Notes

- Target: Raspberry Pi 5 (aarch64, Debian)
- Node.js 20.x
- Playwright MCP uses system Chromium (`/usr/bin/chromium`) via `--executable-path` to avoid version mismatch with npx-cached playwright-core
- Memory files stored in `data/memories/` (gitignored)
- Agent runs as systemd service under user `ibpi`
- `ibpi` has NOPASSWD sudo for `systemctl restart/stop/start aql-agent`
- Rate limit: 30k input tokens/min on current Anthropic plan -- heartbeat skips when agent is busy to avoid collisions
