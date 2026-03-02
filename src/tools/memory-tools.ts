import { tool } from "ai";
import { z } from "zod";
import { searchMemory, listMemoryFiles } from "../memory.js";

export const memorySearchTool = tool({
  description:
    "Search through memory files for a query string. Returns matching lines from each file that contains the query.",
  inputSchema: z.object({
    query: z
      .string()
      .describe("The search query (case-insensitive substring match)"),
  }),
  execute: async ({ query }) => {
    const results = searchMemory(query);
    if (results.length === 0) {
      return { matches: [], message: "No matches found." };
    }
    return { matches: results };
  },
});

export const memoryListTool = tool({
  description: "List all files currently stored in the memory system.",
  inputSchema: z.object({}),
  execute: async () => {
    const files = listMemoryFiles();
    return { files, count: files.length };
  },
});

export const memoryTools = {
  memory_search: memorySearchTool,
  memory_list: memoryListTool,
};
