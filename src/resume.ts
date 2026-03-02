import { readFileSync, unlinkSync, existsSync } from "node:fs";
import { join } from "node:path";
import type { Channel } from "./channels/base.js";

const RESUME_FILE = join(process.cwd(), "data", "self-update-pending.json");

interface ResumeNote {
  timestamp: string;
  channelType: string;
  channelTarget: string;
  message: string;
}

export async function checkResumeAfterRestart(
  channels: Channel[]
): Promise<void> {
  if (!existsSync(RESUME_FILE)) return;

  let note: ResumeNote;
  try {
    note = JSON.parse(readFileSync(RESUME_FILE, "utf-8"));
  } catch (err) {
    console.error("[resume] failed to parse resume file:", err);
    unlinkSync(RESUME_FILE);
    return;
  }

  // Delete the file first so we don't loop on failure
  unlinkSync(RESUME_FILE);

  const channel = channels.find((ch) => ch.type === note.channelType);
  if (!channel) {
    console.warn(
      `[resume] no channel of type "${note.channelType}" found, logging message instead`
    );
    console.log(`[resume] ${note.message}`);
    return;
  }

  try {
    await channel.send(note.channelTarget, note.message);
    console.log(
      `[resume] sent resume message to ${note.channelType}:${note.channelTarget}`
    );
  } catch (err) {
    console.error("[resume] failed to send resume message:", err);
  }
}
