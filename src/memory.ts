import { readFileSync, readdirSync, existsSync, mkdirSync } from "node:fs";
import { resolve, join, relative } from "node:path";

const MEMORY_DIR = resolve(process.cwd(), "data", "memories");

/** Ensure the memory directory exists */
mkdirSync(MEMORY_DIR, { recursive: true });

/** Load CORE.md content, or empty string if missing */
export function loadCoreMemory(): string {
  const corePath = resolve(MEMORY_DIR, "CORE.md");
  if (!existsSync(corePath)) return "";
  return readFileSync(corePath, "utf-8");
}

/** Load journal for a date (YYYY-MM-DD), or empty string */
export function loadJournal(date: string): string {
  const journalPath = resolve(MEMORY_DIR, "journal", `${date}.md`);
  if (!existsSync(journalPath)) return "";
  return readFileSync(journalPath, "utf-8");
}

/** Assemble full context string for prepareCall injection */
export function assembleContext(basePrompt: string): string {
  const parts: string[] = [basePrompt];

  const core = loadCoreMemory();
  if (core) {
    parts.push("\n\n--- CORE MEMORY ---\n" + core);
  }

  const today = new Date().toISOString().slice(0, 10);
  const todayJournal = loadJournal(today);
  if (todayJournal) {
    parts.push("\n\n--- TODAY'S JOURNAL (" + today + ") ---\n" + todayJournal);
  }

  // Also load yesterday's journal for continuity
  const yesterday = new Date(Date.now() - 86400000).toISOString().slice(0, 10);
  const yesterdayJournal = loadJournal(yesterday);
  if (yesterdayJournal) {
    parts.push(
      "\n\n--- YESTERDAY'S JOURNAL (" + yesterday + ") ---\n" + yesterdayJournal,
    );
  }

  return parts.join("");
}

/** Recursively list all files in memory directory */
export function listMemoryFiles(): string[] {
  if (!existsSync(MEMORY_DIR)) return [];
  const results: string[] = [];

  function walk(dir: string): void {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(full);
      } else {
        results.push(relative(MEMORY_DIR, full));
      }
    }
  }

  walk(MEMORY_DIR);
  return results.sort();
}

/** Search memory files for a query string (case-insensitive substring match) */
export function searchMemory(
  query: string,
): Array<{ file: string; matches: string[] }> {
  const files = listMemoryFiles();
  const results: Array<{ file: string; matches: string[] }> = [];
  const lowerQuery = query.toLowerCase();

  for (const file of files) {
    const fullPath = resolve(MEMORY_DIR, file);
    const content = readFileSync(fullPath, "utf-8");
    const lines = content.split("\n");
    const matches = lines.filter((line) =>
      line.toLowerCase().includes(lowerQuery),
    );
    if (matches.length > 0) {
      results.push({ file, matches });
    }
  }

  return results;
}
