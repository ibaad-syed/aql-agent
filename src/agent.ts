import { ToolLoopAgent, stepCountIs, type ModelMessage, type ToolSet } from "ai";
import { createAnthropic } from "@ai-sdk/anthropic";
import type { Settings } from "./config.js";
import type { Message } from "./models.js";
import { conversationKey, formatForAgent } from "./models.js";
import { assembleContext } from "./memory.js";
import { loadConversation, saveConversation } from "./conversations.js";

export class Agent {
  private agent: ToolLoopAgent;
  private conversations = new Map<string, ModelMessage[]>();
  private settings: Settings;
  private activeRequests = 0;

  constructor(settings: Settings, tools: ToolSet) {
    this.settings = settings;
    const anthropic = createAnthropic({ apiKey: settings.anthropicApiKey });

    this.agent = new ToolLoopAgent({
      model: anthropic(settings.model),
      instructions: settings.systemPrompt,
      tools,
      stopWhen: stepCountIs(settings.maxSteps),
      prepareCall: (options) => {
        const baseInstructions = typeof options.instructions === "string"
          ? options.instructions
          : settings.systemPrompt;
        return {
          ...options,
          instructions: assembleContext(baseInstructions),
        };
      },
    });
  }

  /** Get or load conversation history for a key */
  private getHistory(key: string): ModelMessage[] {
    let history = this.conversations.get(key);
    if (!history) {
      history = loadConversation(key);
      this.conversations.set(key, history);
    }
    return history;
  }

  /** Save conversation history to disk */
  private persistHistory(key: string, history: ModelMessage[]): void {
    this.conversations.set(key, history);
    saveConversation(key, history);
  }

  /** Check if the agent is currently processing a request */
  isBusy(): boolean {
    return this.activeRequests > 0;
  }

  async getReply(message: Message): Promise<string> {
    const key = conversationKey(message);
    const history = this.getHistory(key);

    history.push({ role: "user", content: formatForAgent(message) });

    this.activeRequests++;
    try {
      const result = await this.agent.generate({
        messages: history,
        onStepFinish({ text, toolCalls }) {
          if (toolCalls.length > 0) {
            const names = toolCalls.map((tc) => tc.toolName).join(", ");
            console.log(`[agent] tools called: ${names}`);
          }
        },
      });

      history.push(...result.response.messages);
      this.persistHistory(key, history);

      return result.text || "(no response)";
    } catch (error) {
      const errMsg = error instanceof Error ? error.message : String(error);
      console.error(`[agent] error: ${errMsg}`);
      return `Sorry, something went wrong: ${errMsg}`;
    } finally {
      this.activeRequests--;
    }
  }

  /** Run a system-initiated prompt (for heartbeat/scheduler). Stateless — no history accumulation. */
  async runSystemPrompt(systemKey: string, prompt: string): Promise<string> {
    // Use a fresh message list each time to avoid bloating token usage
    const messages: ModelMessage[] = [{ role: "user", content: prompt }];

    this.activeRequests++;
    try {
      const result = await this.agent.generate({
        messages,
        onStepFinish({ text, toolCalls }) {
          if (toolCalls.length > 0) {
            const names = toolCalls.map((tc) => tc.toolName).join(", ");
            console.log(`[agent:${systemKey}] tools called: ${names}`);
          }
        },
      });

      return result.text || "(no response)";
    } catch (error) {
      const errMsg = error instanceof Error ? error.message : String(error);
      console.error(`[agent:${systemKey}] error: ${errMsg}`);
      return `System prompt error: ${errMsg}`;
    } finally {
      this.activeRequests--;
    }
  }
}
