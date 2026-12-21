/**
 * Closing text: the text of a non-error result whose turn's main agent (no
 * `parent_tool_use_id`) took a successful send_message call as its last
 * action, in a turn the runner attributed (its result carries a `turn`). Any
 * of these after that call means the turn did not end on it: another
 * main-agent tool call, the result of a call made alongside it, an error tool
 * result for any send_message, a replayed input (one merged into the turn), a
 * task notification. Each result ends a turn.
 *
 * The runner writes closing text wrapped in `<internal>`: the host logs it and
 * counts it as an answer, and keeps it out of the chat (src/router.ts
 * `formatOutbound`).
 *
 * Pure bookkeeping, no I/O (container/agent-runner/test/closing-text.test.ts).
 */

/** The paperclaw MCP server's send_message tool, as the CLI names it. */
export const SEND_MESSAGE = 'mcp__paperclaw__send_message';

/** A complete `<internal>` block: the host's pattern (src/router.ts `stripInternalTags`). */
const INTERNAL_BLOCK = /<internal>[\s\S]*?<\/internal>/g;
/** An `<internal>` or `</internal>` tag, paired or not. */
const INTERNAL_TAG = /<\/?internal>/g;

/** The fields of an SDK stream message the rule reads. */
export interface StreamMessage {
  type: string;
  subtype?: string;
  isReplay?: boolean;
  parent_tool_use_id?: string | null;
  /** An API message, or the text some system messages carry. */
  message?: { content?: unknown } | string;
}

interface Block {
  type?: unknown;
  id?: unknown;
  name?: unknown;
  tool_use_id?: unknown;
  is_error?: unknown;
}

function blocks(message: StreamMessage): Block[] {
  const content =
    typeof message.message === 'object' ? message.message?.content : undefined;
  return Array.isArray(content) ? content : [];
}

export class ClosingText {
  /**
   * The main agent's last tool call of the turn while it is a send_message
   * nothing followed: its tool_use id, and whether its result came back
   * without error.
   */
  private sent: { id: unknown; ok: boolean } | undefined;
  /** The tool_use ids of the turn's main-agent send_message calls. */
  private sends = new Set<unknown>();

  constructor(private readonly log: (message: string) => void = () => {}) {}

  /** Every stream message, in the order the CLI yields it. */
  see(message: StreamMessage): void {
    if (message.type === 'user' && message.isReplay) {
      this.sent = undefined;
      return;
    }
    if (message.type === 'system' && message.subtype === 'task_notification') {
      this.sent = undefined;
      return;
    }
    if (message.parent_tool_use_id) return;
    for (const block of blocks(message)) {
      if (message.type === 'assistant' && block.type === 'tool_use') {
        if (block.name === SEND_MESSAGE) this.sends.add(block.id);
        this.sent =
          block.name === SEND_MESSAGE ? { id: block.id, ok: false } : undefined;
      } else if (
        message.type === 'user' &&
        block.type === 'tool_result' &&
        this.sent !== undefined
      ) {
        if (!this.sends.has(block.tool_use_id) || block.is_error === true) {
          this.sent = undefined;
        } else if (block.tool_use_id === this.sent.id) {
          this.sent = { ...this.sent, ok: true };
        }
      }
    }
  }

  /**
   * A result's text as the runner writes it: wrapped in `<internal>`, its own
   * tags taken out, when the attributed turn ended on a successful
   * send_message and the text shows anything; else unchanged. Ends the turn.
   */
  result(
    text: string | null,
    isError: boolean,
    attributed: boolean,
  ): string | null {
    const ended = this.sent?.ok === true;
    this.sent = undefined;
    this.sends.clear();
    if (
      !ended ||
      isError ||
      !attributed ||
      !text ||
      text.replace(INTERNAL_BLOCK, '').trim() === ''
    ) {
      return text;
    }
    this.log(`Closing text withheld, the turn ended on send_message: ${text}`);
    return `<internal>${text.replace(INTERNAL_TAG, '')}</internal>`;
  }
}
