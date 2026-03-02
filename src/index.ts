import { loadSettings, type Settings } from "./config.js";
import { Agent } from "./agent.js";
import { startHeartbeat } from "./health.js";
import { loadMCPClients } from "./mcp.js";
import { buildToolSet } from "./tools/index.js";
import { Scheduler } from "./scheduler.js";
import { CLIChannel } from "./channels/cli.js";
import { SlackChannel } from "./channels/slack.js";
import { checkResumeAfterRestart } from "./resume.js";
import type { Channel } from "./channels/base.js";

function buildChannels(settings: Settings): Channel[] {
  const channels: Channel[] = [];

  for (const name of settings.enabledChannels) {
    switch (name) {
      case "cli":
        channels.push(new CLIChannel());
        break;
      case "slack": {
        if (!settings.slackBotToken || !settings.slackAppToken) {
          throw new Error("Slack channel requires SLACK_BOT_TOKEN and SLACK_APP_TOKEN");
        }
        channels.push(new SlackChannel(settings.slackBotToken, settings.slackAppToken));
        break;
      }
      default:
        console.warn(`[main] unknown channel: ${name}`);
    }
  }

  return channels;
}

async function main(): Promise<void> {
  const settings = loadSettings();
  console.log(`[main] starting aql-agent (model: ${settings.model})`);

  // Create scheduler (before tools, since tools need it)
  const scheduler = new Scheduler();

  // Build tool set with scheduler reference
  const builtInTools = buildToolSet(scheduler);

  // Load MCP clients and merge their tools with built-in tools
  const mcp = await loadMCPClients();
  let allTools: Record<string, any> = { ...builtInTools };
  for (const client of mcp.clients) {
    const mcpTools = await client.tools();
    allTools = { ...allTools, ...mcpTools };
  }

  const agent = new Agent(settings, allTools);

  // Wire up channels
  const channels = buildChannels(settings);
  for (const ch of channels) {
    ch.onMessage((msg) => agent.getReply(msg));
  }

  // Wire scheduler to agent and channels
  scheduler.setAgent(agent);
  scheduler.setChannels(channels);
  scheduler.start();

  // Start heartbeat with agentic reasoning
  const heartbeat = startHeartbeat({
    agent,
    channels,
    intervalMs: settings.heartbeatIntervalMs,
    defaultChannel: settings.heartbeatChannel,
  });

  // Graceful shutdown
  const shutdown = async () => {
    console.log("\n[main] shutting down...");
    clearInterval(heartbeat);
    scheduler.stop();
    await Promise.all(channels.map((ch) => ch.stop()));
    await mcp.shutdown();
    process.exit(0);
  };

  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);

  // Start all channels concurrently
  await Promise.all(channels.map((ch) => ch.start()));

  // Check for resume message after self-restart (delay for Slack to connect)
  setTimeout(() => {
    checkResumeAfterRestart(channels).catch((err) =>
      console.error("[main] resume check failed:", err)
    );
  }, 3000);
}

main().catch((err) => {
  console.error("[main] fatal:", err);
  process.exit(1);
});
