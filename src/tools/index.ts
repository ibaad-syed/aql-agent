import { systemInfoTool } from "./system-info.js";
import { getTimeTool } from "./get-time.js";
import { anthropicTools } from "./anthropic.js";
import { memoryTools } from "./memory-tools.js";
import { skillsTools } from "./skills.js";
import { claudeCodeTool } from "./claude-code.js";
import { createSchedulerTools } from "./scheduler.js";
import { deployAndRestartTool } from "./deploy.js";
import type { Scheduler } from "../scheduler.js";

export function buildToolSet(scheduler: Scheduler) {
  return {
    get_system_info: systemInfoTool,
    get_time: getTimeTool,
    ...anthropicTools,
    ...memoryTools,
    ...skillsTools,
    spawn_claude_code: claudeCodeTool,
    ...createSchedulerTools(scheduler),
    deploy_and_restart: deployAndRestartTool,
  };
}
