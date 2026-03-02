import { tool } from "ai";
import { z } from "zod";
import { execFileSync } from "node:child_process";
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";

const PROJECT_DIR = process.cwd();
const RESUME_FILE = join(PROJECT_DIR, "data", "self-update-pending.json");

function run(cmd: string, args: string[]): string {
  return execFileSync(cmd, args, {
    cwd: PROJECT_DIR,
    timeout: 60_000,
    maxBuffer: 5 * 1024 * 1024,
    encoding: "utf-8",
  }).trim();
}

export const deployAndRestartTool = tool({
  description:
    "Build, commit, push, and restart the agent service. " +
    "Use after making code changes to deploy them. " +
    "Each step is guarded — if any fails, returns an error without restarting. " +
    "After restart, a resume message is sent to the originating channel.",
  inputSchema: z.object({
    commitMessage: z.string().describe("Git commit message for the changes"),
    filesToAdd: z
      .array(z.string())
      .optional()
      .describe(
        'Paths to git add (default: ["src/", "package.json", "package-lock.json"])'
      ),
    channelType: z
      .string()
      .describe('Channel type to send resume message to (e.g. "cli", "slack")'),
    channelTarget: z
      .string()
      .describe(
        "Channel target for resume message (e.g. Slack channel ID, or empty string for CLI)"
      ),
    resumeMessage: z
      .string()
      .optional()
      .describe(
        "Message to send after restart (default: confirmation of successful deploy)"
      ),
  }),
  execute: async ({
    commitMessage,
    filesToAdd,
    channelType,
    channelTarget,
    resumeMessage,
  }) => {
    const files = filesToAdd ?? ["src/", "package.json", "package-lock.json"];
    const steps: string[] = [];

    try {
      // Step 1: Build
      const buildOutput = run("npm", ["run", "build"]);
      steps.push(`Build: OK`);

      // Step 2: Git add
      run("git", ["add", ...files]);
      steps.push(`Staged: ${files.join(", ")}`);

      // Step 3: Check if there's anything to commit
      const status = run("git", ["status", "--porcelain"]);
      if (!status) {
        return {
          status: "skipped",
          message: "Nothing to commit — working tree clean after build",
          steps,
        };
      }
      steps.push(`Changes detected:\n${status}`);

      // Step 4: Commit
      run("git", ["commit", "-m", commitMessage]);
      steps.push(`Committed: ${commitMessage}`);

      // Step 5: Push
      run("git", ["push"]);
      steps.push("Pushed to remote");

      // Step 6: Write resume file
      const resume = {
        timestamp: new Date().toISOString(),
        channelType,
        channelTarget,
        message:
          resumeMessage ??
          `Deploy complete. Committed and pushed: "${commitMessage}". Service restarted successfully.`,
      };
      mkdirSync(join(PROJECT_DIR, "data"), { recursive: true });
      writeFileSync(RESUME_FILE, JSON.stringify(resume, null, 2));
      steps.push("Resume file written");

      // Step 7: Restart — this kills the process; systemd will start the new version
      steps.push("Restarting service...");

      // Use spawn so the restart command outlives this process
      const { spawn } = await import("node:child_process");
      spawn("sudo", ["systemctl", "restart", "aql-agent"], {
        detached: true,
        stdio: "ignore",
      }).unref();

      return {
        status: "restarting",
        message: "Service restart initiated. Resume message will be sent after restart.",
        steps,
      };
    } catch (err: any) {
      return {
        status: "error",
        message: err.message ?? String(err),
        steps,
      };
    }
  },
});
