import { tool } from "ai";
import { z } from "zod";
import {
  readFileSync,
  writeFileSync,
  mkdirSync,
  existsSync,
  readdirSync,
  rmSync,
} from "node:fs";
import { resolve } from "node:path";

const SKILLS_DIR = resolve(process.cwd(), "data", "skills");
mkdirSync(SKILLS_DIR, { recursive: true });

function skillPath(name: string): string {
  return resolve(SKILLS_DIR, name, "SKILL.md");
}

function skillDir(name: string): string {
  return resolve(SKILLS_DIR, name);
}

const listSkillsTool = tool({
  description: "List all available skills. Returns skill names and their first-line descriptions.",
  inputSchema: z.object({}),
  execute: async () => {
    if (!existsSync(SKILLS_DIR)) return { skills: [] };
    const entries = readdirSync(SKILLS_DIR, { withFileTypes: true });
    const skills = entries
      .filter((e) => e.isDirectory() && existsSync(skillPath(e.name)))
      .map((e) => {
        const content = readFileSync(skillPath(e.name), "utf-8");
        const firstLine = content.split("\n").find((l) => l.trim().length > 0) ?? "";
        return { name: e.name, summary: firstLine.replace(/^#+\s*/, "") };
      });
    return { skills };
  },
});

const readSkillTool = tool({
  description: "Read the full content of a skill by name.",
  inputSchema: z.object({
    name: z.string().describe("The skill name (directory name)"),
  }),
  execute: async ({ name }) => {
    const path = skillPath(name);
    if (!existsSync(path)) {
      return { error: `Skill '${name}' not found.` };
    }
    return { name, content: readFileSync(path, "utf-8") };
  },
});

const createSkillTool = tool({
  description: "Create a new skill with the given name and markdown content.",
  inputSchema: z.object({
    name: z.string().describe("The skill name (will be used as directory name, use kebab-case)"),
    content: z.string().describe("The markdown content for SKILL.md"),
  }),
  execute: async ({ name, content }) => {
    const dir = skillDir(name);
    if (existsSync(skillPath(name))) {
      return { error: `Skill '${name}' already exists. Use update_skill to modify it.` };
    }
    mkdirSync(dir, { recursive: true });
    writeFileSync(skillPath(name), content, "utf-8");
    return { created: name };
  },
});

const updateSkillTool = tool({
  description: "Update an existing skill's content.",
  inputSchema: z.object({
    name: z.string().describe("The skill name"),
    content: z.string().describe("The new markdown content for SKILL.md"),
  }),
  execute: async ({ name, content }) => {
    if (!existsSync(skillPath(name))) {
      return { error: `Skill '${name}' not found.` };
    }
    writeFileSync(skillPath(name), content, "utf-8");
    return { updated: name };
  },
});

const deleteSkillTool = tool({
  description: "Delete a skill by name.",
  inputSchema: z.object({
    name: z.string().describe("The skill name to delete"),
  }),
  execute: async ({ name }) => {
    const dir = skillDir(name);
    if (!existsSync(dir)) {
      return { error: `Skill '${name}' not found.` };
    }
    rmSync(dir, { recursive: true });
    return { deleted: name };
  },
});

export const skillsTools = {
  list_skills: listSkillsTool,
  read_skill: readSkillTool,
  create_skill: createSkillTool,
  update_skill: updateSkillTool,
  delete_skill: deleteSkillTool,
};
