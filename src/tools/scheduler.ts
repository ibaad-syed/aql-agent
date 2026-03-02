import { tool } from "ai";
import { z } from "zod";
import type { Scheduler } from "../scheduler.js";

export function createSchedulerTools(scheduler: Scheduler) {
  const createJobTool = tool({
    description:
      "Create a new scheduled job. Specify either a cron expression or interval in milliseconds (not both).",
    inputSchema: z.object({
      name: z.string().describe("Human-readable job name"),
      cronExpression: z
        .string()
        .nullable()
        .optional()
        .describe(
          "Cron expression (e.g. '0 */5 * * *' for every 5 hours). Null if using interval.",
        ),
      intervalMs: z
        .number()
        .nullable()
        .optional()
        .describe("Interval in milliseconds. Null if using cron."),
      prompt: z
        .string()
        .describe(
          "The prompt/instruction the agent will execute when the job runs",
        ),
      channelId: z
        .string()
        .describe(
          "Target channel in format 'type:id' (e.g. 'cli:local', 'slack:C12345')",
        ),
      enabled: z
        .boolean()
        .optional()
        .describe("Whether the job starts enabled (default: true)"),
    }),
    execute: async (params) => {
      const job = scheduler.createJob(params);
      return { job };
    },
  });

  const listJobsTool = tool({
    description: "List all scheduled jobs.",
    inputSchema: z.object({}),
    execute: async () => {
      const jobs = scheduler.listJobs();
      return { jobs, count: jobs.length };
    },
  });

  const getJobTool = tool({
    description: "Get details of a specific scheduled job by ID.",
    inputSchema: z.object({
      id: z.string().describe("The job ID"),
    }),
    execute: async ({ id }) => {
      const job = scheduler.getJob(id);
      if (!job) return { error: `Job '${id}' not found.` };
      return { job };
    },
  });

  const updateJobTool = tool({
    description: "Update an existing scheduled job.",
    inputSchema: z.object({
      id: z.string().describe("The job ID to update"),
      name: z.string().optional().describe("New job name"),
      cronExpression: z
        .string()
        .nullable()
        .optional()
        .describe("New cron expression"),
      intervalMs: z
        .number()
        .nullable()
        .optional()
        .describe("New interval in milliseconds"),
      prompt: z.string().optional().describe("New prompt"),
      channelId: z.string().optional().describe("New target channel"),
      enabled: z
        .boolean()
        .optional()
        .describe("Enable or disable the job"),
    }),
    execute: async ({ id, ...updates }) => {
      const job = scheduler.updateJob(id, updates);
      if (!job) return { error: `Job '${id}' not found.` };
      return { job };
    },
  });

  const deleteJobTool = tool({
    description: "Delete a scheduled job by ID.",
    inputSchema: z.object({
      id: z.string().describe("The job ID to delete"),
    }),
    execute: async ({ id }) => {
      const deleted = scheduler.deleteJob(id);
      if (!deleted) return { error: `Job '${id}' not found.` };
      return { deleted: id };
    },
  });

  return {
    create_job: createJobTool,
    list_jobs: listJobsTool,
    get_job: getJobTool,
    update_job: updateJobTool,
    delete_job: deleteJobTool,
  };
}
