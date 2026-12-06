/**
 * Which inputs each SDK result answered.
 *
 * A `result` names no input, so the runner asks the CLI to acknowledge what it
 * consumes (`--replay-user-messages`): every user message pushed with a uuid
 * comes back once as `{type: 'user', isReplay: true, uuid}`, between its
 * turn's start and that turn's result. That holds both for a turn's prompt and
 * for a push the CLI merges into a running turn. So the acknowledgements since
 * the previous result belong to the next result.
 *
 * Three kinds of turn break that rule:
 * - A slash command that starts a turn is never acknowledged under its own
 *   uuid. A skill is replayed expanded, and a local command's output is
 *   replayed, each under a uuid the CLI makes; an unknown command replays
 *   nothing. The CLI takes one queued push per turn, in order, so a command is
 *   credited to the turn that took it, counted off turn starts.
 * - A turn the CLI starts itself, for an agent-team message, replays that
 *   message under the CLI's own uuid. It answers no input. When a command
 *   waits behind such a message, the team turn's start is first counted as
 *   the command's; what the turn replayed (a team prompt, never a command's
 *   expansion or output) shows it was not, and the command waits for the next.
 * - A turn the CLI starts for a background task's notification (a
 *   background agent, which a team member is too, or shell call finished:
 *   `system/task_notification`) replays nothing. It answers no input, and a
 *   push queued behind it waits for its own turn. A foreground task (a shell
 *   call that runs past a few seconds) is reported the same way, inside the
 *   turn that waits on it, and starts no turn.
 *
 * Pure bookkeeping, no I/O: the runner owns the stream and the output, and
 * this module is tested on its own (container/agent-runner/test/).
 */
import { randomUUID, type UUID } from 'crypto';
import path from 'path';

/** The inputs one result answered. Written on every output made from a result. */
export interface Turn {
  /**
   * Input ids: the turn's prompt, then what was merged into it, in order.
   * None for a failed turn: it answered nothing, and no later turn answers
   * what it took.
   */
  inputs: string[];
  /**
   * The turn took something the host never sent: a message the CLI queued
   * itself (a task notification, an agent-team message).
   */
  internal?: true;
}

/**
 * What every output says once the guard switched attribution off, from the
 * output it tripped on: a textless result, the session marker and an error
 * output carry no `turn` either way, so without it the host could not tell.
 */
export interface AttributionOff {
  attribution: 'off';
}

/** A push no result was attributed to when its query ended. */
export interface UnsettledPush {
  inputs: string[];
  /** The CLI took it into a turn, but that turn produced no result. */
  acked: boolean;
  /** Its turn's result was a failure, which answers nothing. */
  failed?: true;
}

/** The stdin prompt's id when the host gave none. */
export const STDIN_INPUT_ID = 'stdin';

/**
 * A prompt the CLI runs as a slash command. A copy of the router's pattern
 * (src/router.ts), which sends such a message bare; a test keeps the two equal.
 */
export const SLASH_COMMAND = /^\/[a-z][a-z0-9_-]*(\s|$)/i;

export function isSlashCommand(text: string): boolean {
  return SLASH_COMMAND.test(text);
}

/** Team members' messages to the lead, as the CLI queues them (print mode). */
const TEAMMATE_MESSAGE = /^<teammate-message[\s>]/;
/** The prompt the CLI injects when its input closes with teammates up. */
const TEAM_SHUTDOWN_START = '<system-reminder>';
const TEAM_SHUTDOWN =
  'cannot return a response to the user until your team is shut down';

/**
 * A prompt the CLI queues itself in an agent team, as it replays it: one or
 * more team members' messages, or the shutdown prompt. Never what the host,
 * the runner or a slash command's turn replays.
 */
export function isTeamPrompt(text: string): boolean {
  return (
    TEAMMATE_MESSAGE.test(text) ||
    (text.startsWith(TEAM_SHUTDOWN_START) && text.includes(TEAM_SHUTDOWN))
  );
}

/** A replayed message's text: its content string, or its text blocks joined. */
function replayText(content: unknown): string {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content
    .map((block: { type?: unknown; text?: unknown }) =>
      block?.type === 'text' && typeof block.text === 'string'
        ? block.text
        : '',
    )
    .join('');
}

/**
 * Ids of the start-up push: the stdin prompt, by the `promptRef` of the input
 * the host wrote to stdin, then the IPC files drained into it.
 */
export function startupInputIds(
  input: { promptRef?: unknown },
  drained: string[],
): string[] {
  const promptRef =
    typeof input.promptRef === 'string' && input.promptRef !== ''
      ? input.promptRef
      : STDIN_INPUT_ID;
  return [promptRef, ...drained];
}

/** An IPC input file's id: the `ref` it carries, else its file name. */
export function ipcInputId(file: string, data: { ref?: unknown }): string {
  return typeof data.ref === 'string' && data.ref !== ''
    ? data.ref
    : path.basename(file);
}

interface Push {
  inputs: string[];
  command: boolean;
  /** A turn start was counted against it: it is that turn's prompt. */
  taken: boolean;
}

export class TurnAttribution {
  /** Pushes of the current query that no result has answered yet, in order. */
  private readonly pushes = new Map<string, Push>();
  /** Every uuid pushed in the current query. */
  private readonly own = new Set<string>();
  /** Own uuids acknowledged since the previous result, in order. */
  private acked: string[] = [];
  /** The push taken by the turn running now, if a push started it. */
  private prompt: string | undefined;
  /**
   * Replays under a uuid this runner never pushed, since the previous result:
   * team prompts, and anything else (a slash command's expansion or output).
   */
  private foreignTeam = false;
  private foreignOther = false;
  /** Ids of the query's running background tasks. */
  private readonly backgroundTasks = new Set<string>();
  /**
   * Background task notifications reported that no turn has been told apart
   * for yet.
   */
  private notifications = 0;
  private off = false;
  /**
   * Inputs the query's failed turns took. The CLI does not send them to the
   * model again: each stays in the history once, where its turn left it,
   * followed by the CLI's own "(no content)" message after a broken stream.
   * So no later result answers them, and the end of the query reports them.
   */
  private failedInputs: string[] = [];

  constructor(
    private readonly log: (message: string) => void = () => {},
    private readonly newUuid: () => UUID = randomUUID,
  ) {}

  /**
   * Records a push and returns the uuid it must be sent with, a fresh one
   * every time, a retry included. The CLI acknowledges a uuid it has already
   * seen without running it, so a reused one would be a false
   * acknowledgement: the next result would claim an input the model never saw.
   */
  push(text: string, inputs: string[]): UUID {
    const uuid = this.newUuid();
    if (!this.off) {
      this.own.add(uuid);
      this.pushes.set(uuid, {
        inputs: [...inputs],
        command: isSlashCommand(text),
        taken: false,
      });
    }
    return uuid;
  }

  /**
   * A turn started (`system/init`). The CLI takes the oldest push it has not
   * taken or merged yet as that turn's prompt.
   */
  turnStarted(): void {
    if (this.off) return;
    this.prompt = undefined;
    for (const [uuid, push] of this.pushes) {
      if (!push.taken && !this.acked.includes(uuid)) {
        push.taken = true;
        this.prompt = uuid;
        return;
      }
    }
  }

  /**
   * A replayed user message, under the runner's uuid or one the CLI made,
   * with its content as the SDK gives it (a string or content blocks).
   */
  ack(uuid: string | undefined, content?: unknown): void {
    if (uuid && this.pushes.has(uuid)) {
      if (!this.acked.includes(uuid)) this.acked.push(uuid);
    } else if (!uuid || !this.own.has(uuid)) {
      if (isTeamPrompt(replayText(content))) this.foreignTeam = true;
      else this.foreignOther = true;
    }
  }

  /**
   * A task started (`system/task_started`) or moved (`system/task_updated`):
   * whether it runs in the background now, as its `is_backgrounded` says.
   */
  taskBackgrounded(id: string, backgrounded: boolean): void {
    if (backgrounded) this.backgroundTasks.add(id);
    else this.backgroundTasks.delete(id);
  }

  /**
   * A task finished (`system/task_notification`). Counted only for a
   * background task of this query.
   */
  taskNotified(id: string): void {
    if (this.backgroundTasks.delete(id)) this.notifications++;
  }

  /**
   * The turn behind a result, or undefined once replay proved missing. A turn
   * always replays something, unless it is a rejected slash command or a
   * background task notification's: a success result after no replay at all,
   * with no notification it can be, means replay is not working here, and
   * every later turn would claim to answer nothing. Attribution stops for the
   * rest of this container rather than report that.
   */
  result(subtype: string): Turn | undefined {
    const { acked, prompt, foreignTeam, foreignOther } = this;
    this.acked = [];
    this.prompt = undefined;
    this.foreignTeam = false;
    this.foreignOther = false;
    if (this.off) return undefined;
    const foreign = foreignTeam || foreignOther;

    if (acked.length === 0 && !foreign && this.notifications > 0) {
      this.notifications--;
      if (prompt) this.pushes.get(prompt)!.taken = false;
      return { inputs: [], internal: true };
    }

    let promptPush = prompt ? this.pushes.get(prompt) : undefined;
    // A turn the CLI started for its own message while this push was queued:
    // the push is still waiting for the turn that takes it. A plain push is
    // acknowledged by the turn that takes it, so any message the CLI made in
    // its place shows that. A command never is: only a turn that replayed
    // nothing but team prompts is known not to be its turn.
    if (
      promptPush &&
      !acked.includes(prompt!) &&
      ((foreignTeam && !foreignOther) ||
        (!promptPush.command && foreign && subtype === 'success'))
    ) {
      promptPush.taken = false;
      promptPush = undefined;
    }
    const command =
      promptPush?.command && !acked.includes(prompt!) ? prompt : undefined;
    if (
      subtype === 'success' &&
      acked.length === 0 &&
      !foreign &&
      command === undefined
    ) {
      this.off = true;
      this.pushes.clear();
      this.own.clear();
      this.failedInputs = [];
      this.log(
        'Turn attribution off for this container: a success result followed no replayed input, so replay is not working',
      );
      return undefined;
    }

    const turn: Turn = { inputs: [] };
    for (const uuid of command ? [command, ...acked] : acked) {
      turn.inputs.push(...this.pushes.get(uuid)!.inputs);
      this.pushes.delete(uuid);
    }
    // Replays no host input explains: a message the CLI queued itself. A
    // command's own replay is one, under the CLI's uuid, and it is explained.
    if (foreign && turn.inputs.length === 0) turn.internal = true;
    // A failed turn (error_during_execution, error_max_turns) answered
    // nothing, though it took its inputs. They stay unanswered: no later
    // turn, a slash command that makes no API call least of all, answers
    // them.
    if (subtype !== 'success') {
      this.failedInputs.push(...turn.inputs);
      turn.inputs = [];
    }
    return turn;
  }

  /**
   * An output as the runner writes it: unchanged while attribution is on,
   * and marked `attribution: 'off'` from the output the guard trips on.
   */
  stamp<T extends object>(output: T): T | (T & AttributionOff) {
    return this.off ? { ...output, attribution: 'off' } : output;
  }

  /**
   * Ends a query: returns the pushes no result answered, and forgets them, as
   * the next query talks to a new CLI. Nothing once attribution is off.
   */
  endQuery(): UnsettledPush[] {
    const unsettled: UnsettledPush[] = [...this.pushes].map(([uuid, push]) => ({
      inputs: push.inputs,
      acked: this.acked.includes(uuid),
    }));
    if (this.failedInputs.length > 0) {
      unsettled.push({
        inputs: this.failedInputs,
        acked: true,
        failed: true,
      });
    }
    this.failedInputs = [];
    this.pushes.clear();
    this.own.clear();
    this.acked = [];
    this.prompt = undefined;
    this.foreignTeam = false;
    this.foreignOther = false;
    this.backgroundTasks.clear();
    this.notifications = 0;
    return unsettled;
  }
}
