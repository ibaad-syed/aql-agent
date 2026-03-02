import { readFileSync, existsSync } from "node:fs";
import { resolve } from "node:path";
import type { Agent } from "./agent.js";
import type { Channel } from "./channels/base.js";

const HEARTBEAT_MD = resolve(process.cwd(), "data", "memories", "HEARTBEAT.md");

interface HeartbeatConfig {
  agent: Agent;
  channels: Channel[];
  intervalMs: number;
  defaultChannel: string; // e.g. "cli:local" or "slack:C12345"
}

export function startHeartbeat(config: HeartbeatConfig): NodeJS.Timeout {
  const { agent, channels, intervalMs, defaultChannel } = config;

  return setInterval(async () => {
    // Skip heartbeat if agent is currently handling a request
    if (agent.isBusy()) {
      console.log("[health] skipping heartbeat — agent is busy");
      return;
    }

    console.log("[health] running heartbeat...");

    let prompt = "Run a heartbeat health check.";
    if (existsSync(HEARTBEAT_MD)) {
      prompt = readFileSync(HEARTBEAT_MD, "utf-8");
    }

    try {
      const reply = await agent.runSystemPrompt("heartbeat", prompt);

      // Only send a message if the heartbeat indicates a problem
      if (!reply.includes("HEARTBEAT_OK")) {
        const [channelType, channelTarget] = defaultChannel.split(":", 2);
        const channel = channels.find((ch) => ch.type === channelType);
        if (channel) {
          await channel.send(channelTarget ?? "", `[Heartbeat Alert] ${reply}`);
        } else {
          console.log(`[health] alert (no channel): ${reply}`);
        }
      } else {
        console.log("[health] heartbeat OK");
      }
    } catch (err) {
      console.error("[health] heartbeat error:", err);
    }
  }, intervalMs);
}
