import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { resolve } from "node:path";
import { CronExpressionParser } from "cron-parser";
import type { Channel } from "./channels/base.js";

const JOBS_FILE = resolve(process.cwd(), "data", "jobs.json");
mkdirSync(resolve(process.cwd(), "data"), { recursive: true });

export interface Job {
  id: string;
  name: string;
  cronExpression: string | null;
  intervalMs: number | null;
  prompt: string;
  channelId: string; // e.g. "cli:local" or "slack:C12345"
  enabled: boolean;
  createdAt: string;
  lastRun: string | null;
  nextRun: string | null;
}

// The agent interface we need - just the runSystemPrompt method
interface AgentLike {
  runSystemPrompt(systemKey: string, prompt: string): Promise<string>;
}

export class Scheduler {
  private jobs: Job[] = [];
  private timer: NodeJS.Timeout | null = null;
  private agent: AgentLike | null = null;
  private channels: Channel[] = [];

  constructor() {
    this.load();
  }

  setAgent(agent: AgentLike): void {
    this.agent = agent;
  }

  setChannels(channels: Channel[]): void {
    this.channels = channels;
  }

  /** Load jobs from disk */
  private load(): void {
    if (!existsSync(JOBS_FILE)) {
      this.jobs = [];
      return;
    }
    try {
      this.jobs = JSON.parse(readFileSync(JOBS_FILE, "utf-8"));
    } catch {
      console.warn("[scheduler] failed to load jobs, starting fresh");
      this.jobs = [];
    }
  }

  /** Save jobs to disk */
  private save(): void {
    writeFileSync(JOBS_FILE, JSON.stringify(this.jobs, null, 2), "utf-8");
  }

  /** Generate a short unique ID */
  private generateId(): string {
    return Math.random().toString(36).slice(2, 10);
  }

  /** Calculate next run time for a job */
  private calculateNextRun(job: Job): string | null {
    if (job.cronExpression) {
      try {
        const expr = CronExpressionParser.parse(job.cronExpression);
        const next = expr.next();
        return next.toDate().toISOString();
      } catch {
        return null;
      }
    }
    if (job.intervalMs) {
      const base = job.lastRun ? new Date(job.lastRun).getTime() : Date.now();
      return new Date(base + job.intervalMs).toISOString();
    }
    return null;
  }

  // --- CRUD operations ---

  createJob(params: {
    name: string;
    cronExpression?: string | null;
    intervalMs?: number | null;
    prompt: string;
    channelId: string;
    enabled?: boolean;
  }): Job {
    const job: Job = {
      id: this.generateId(),
      name: params.name,
      cronExpression: params.cronExpression ?? null,
      intervalMs: params.intervalMs ?? null,
      prompt: params.prompt,
      channelId: params.channelId,
      enabled: params.enabled ?? true,
      createdAt: new Date().toISOString(),
      lastRun: null,
      nextRun: null,
    };
    job.nextRun = this.calculateNextRun(job);
    this.jobs.push(job);
    this.save();
    return job;
  }

  listJobs(): Job[] {
    return [...this.jobs];
  }

  getJob(id: string): Job | undefined {
    return this.jobs.find((j) => j.id === id);
  }

  updateJob(
    id: string,
    updates: Partial<
      Pick<
        Job,
        "name" | "cronExpression" | "intervalMs" | "prompt" | "channelId" | "enabled"
      >
    >,
  ): Job | undefined {
    const job = this.jobs.find((j) => j.id === id);
    if (!job) return undefined;
    Object.assign(job, updates);
    job.nextRun = this.calculateNextRun(job);
    this.save();
    return job;
  }

  deleteJob(id: string): boolean {
    const idx = this.jobs.findIndex((j) => j.id === id);
    if (idx === -1) return false;
    this.jobs.splice(idx, 1);
    this.save();
    return true;
  }

  // --- Execution ---

  private async executeJob(job: Job): Promise<void> {
    if (!this.agent) {
      console.warn(`[scheduler] no agent set, skipping job ${job.name}`);
      return;
    }

    console.log(`[scheduler] executing job: ${job.name}`);
    try {
      const reply = await this.agent.runSystemPrompt(
        `scheduler:${job.id}`,
        job.prompt,
      );

      // Find the right channel to send to
      const [channelType, channelTarget] = job.channelId.split(":", 2);
      const channel = this.channels.find((ch) => ch.type === channelType);
      if (channel && reply) {
        await channel.send(channelTarget ?? "", reply);
      } else {
        console.log(`[scheduler] job ${job.name} reply: ${reply}`);
      }
    } catch (err) {
      console.error(`[scheduler] job ${job.name} failed:`, err);
    }

    job.lastRun = new Date().toISOString();
    job.nextRun = this.calculateNextRun(job);
    this.save();
  }

  private async tick(): Promise<void> {
    const now = Date.now();
    for (const job of this.jobs) {
      if (!job.enabled) continue;
      if (!job.nextRun) continue;
      if (new Date(job.nextRun).getTime() <= now) {
        await this.executeJob(job);
      }
    }
  }

  /** Start the scheduler tick loop (every 60 seconds) */
  start(): void {
    if (this.timer) return;
    console.log(`[scheduler] started with ${this.jobs.length} jobs`);
    this.timer = setInterval(() => {
      this.tick().catch((err) =>
        console.error("[scheduler] tick error:", err),
      );
    }, 60_000);
  }

  /** Stop the scheduler */
  stop(): void {
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }
}
