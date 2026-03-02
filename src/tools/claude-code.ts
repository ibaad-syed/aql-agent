import { tool } from "ai";
import { z } from "zod";
import { execFile } from "node:child_process";

const PROJECT_DIR = process.cwd();
const TIMEOUT_MS = 5 * 60 * 1000; // 5 minutes
const MAX_BUFFER = 5 * 1024 * 1024; // 5MB

export const claudeCodeTool = tool({
  description:
    "Spawn Claude Code CLI to make changes to this project's codebase. " +
    "Use this for self-modification tasks like fixing bugs, adding features, or refactoring. " +
    "The command runs in non-interactive mode with scoped tool access.",
  inputSchema: z.object({
    prompt: z.string().describe("The instruction for Claude Code to execute"),
    allowedTools: z
      .array(z.string())
      .optional()
      .describe(
        "List of tools Claude Code is allowed to use (e.g. ['Read', 'Edit', 'Write', 'Glob', 'Grep', 'Bash']). Defaults to read-only tools if not specified."
      ),
  }),
  execute: async ({ prompt, allowedTools }) => {
    const tools = allowedTools ?? ["Read", "Glob", "Grep"];
    const args = ["--print", "--allowedTools", tools.join(","), prompt];

    return new Promise<{ output: string } | { error: string }>((resolve) => {
      execFile(
        "claude",
        args,
        {
          cwd: PROJECT_DIR,
          timeout: TIMEOUT_MS,
          maxBuffer: MAX_BUFFER,
          env: { ...process.env },
        },
        (err, stdout, stderr) => {
          if (err) {
            const errMsg = stderr || err.message;
            resolve({ error: `Claude Code failed: ${errMsg}` });
            return;
          }
          resolve({ output: stdout || "(no output)" });
        }
      );
    });
  },
});
