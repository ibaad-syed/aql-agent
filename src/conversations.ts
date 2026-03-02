import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { resolve } from "node:path";
import type { ModelMessage } from "ai";

const CONVERSATIONS_DIR = resolve(process.cwd(), "data", "conversations");
mkdirSync(CONVERSATIONS_DIR, { recursive: true });

export const MAX_HISTORY_MESSAGES = 100;

/** Sanitize a conversation key to a safe filename */
function sanitizeKey(key: string): string {
  return key.replace(/[^a-zA-Z0-9_:-]/g, "_");
}

function conversationPath(key: string): string {
  return resolve(CONVERSATIONS_DIR, `${sanitizeKey(key)}.json`);
}

/** Load conversation history from disk. Returns empty array if not found. */
export function loadConversation(key: string): ModelMessage[] {
  const filePath = conversationPath(key);
  if (!existsSync(filePath)) return [];
  try {
    const raw = readFileSync(filePath, "utf-8");
    return JSON.parse(raw) as ModelMessage[];
  } catch {
    console.warn(`[conversations] failed to load ${key}, starting fresh`);
    return [];
  }
}

/** Save conversation history to disk, trimming to MAX_HISTORY_MESSAGES. */
export function saveConversation(key: string, messages: ModelMessage[]): void {
  // Keep only the most recent messages
  const trimmed = messages.length > MAX_HISTORY_MESSAGES
    ? messages.slice(-MAX_HISTORY_MESSAGES)
    : messages;
  const filePath = conversationPath(key);
  writeFileSync(filePath, JSON.stringify(trimmed, null, 2), "utf-8");
}
