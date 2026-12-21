/**
 * Closing text: the text of a non-error result of an attributed turn (its
 * result carries a `turn`) whose main agent (no `parent_tool_use_id`) ended
 * on send_message: the last API response in which it called tools called
 * only send_message, and every one of those calls succeeded. Nothing may
 * follow them but the text: no replayed input (one merged into the turn), no
 * task notification. Each result ends a turn.
 *
 * The CLI yields one API response as several assistant messages sharing its
 * `message.id`, and runs each tool as soon as its tool_use block ends, so a
 * call's result can come before a later call of the same response. The
 * response, not the order, tells calls made together from calls made one
 * after another.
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
  message?: { id?: unknown; content?: unknown } | string;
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
   * The main agent's last API response that called tools, while nothing but
   * its own tool results followed it: its `message.id`, whether every call in
   * it was a send_message, and the calls whose results have not come back
   * without error.
   */
  private last:
    | { id: unknown; onlySends: boolean; open: Set<unknown> }
    | undefined;

  constructor(private readonly log: (message: string) => void = () => {}) {}

  /** Every stream message, in the order the CLI yields it. */
  see(message: StreamMessage): void {
    if (message.type === 'user' && message.isReplay) {
      this.last = undefined;
      return;
    }
    if (message.type === 'system' && message.subtype === 'task_notification') {
      this.last = undefined;
      return;
    }
    if (message.parent_tool_use_id) return;
    const id =
      typeof message.message === 'object' ? message.message?.id : undefined;
    for (const block of blocks(message)) {
      if (message.type === 'assistant' && block.type === 'tool_use') {
        if (this.last === undefined || this.last.id !== id) {
          this.last = { id, onlySends: true, open: new Set() };
        }
        if (block.name !== SEND_MESSAGE) this.last.onlySends = false;
        this.last.open.add(block.id);
      } else if (
        message.type === 'user' &&
        block.type === 'tool_result' &&
        this.last !== undefined
      ) {
        if (block.is_error === true || !this.last.open.has(block.tool_use_id)) {
          this.last.onlySends = false;
        }
        this.last.open.delete(block.tool_use_id);
      }
    }
  }

  /**
   * A result's text as the runner writes it: wrapped in `<internal>`, its own
   * tags taken out, when the attributed turn ended on send_message and the
   * text shows anything; else unchanged. Ends the turn.
   */
  result(
    text: string | null,
    isError: boolean,
    attributed: boolean,
  ): string | null {
    const ended =
      this.last !== undefined &&
      this.last.onlySends &&
      this.last.open.size === 0;
    this.last = undefined;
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
