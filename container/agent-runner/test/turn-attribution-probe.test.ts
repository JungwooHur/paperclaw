/**
 * Ties turn attribution to the CLI that acknowledges the input.
 *
 * turn-attribution-probe.json is what the compiled runner wrote when
 * scripts/probe-turn-attribution.sh ran it in the agent image, with no network,
 * against a fake Messages API. It must come from the SDK the runner pins, so an
 * SDK bump fails here until the probe is run again, and a CLI that acknowledges
 * input differently then fails the cases below instead of misattributing
 * answers in production. It must also come from this checkout's runner source,
 * so a runner change that alters what it writes cannot stay green on an old
 * recording.
 */
import fs from 'fs';
import { fileURLToPath } from 'url';

import { describe, expect, it } from 'vitest';

import { isTeamPrompt, type Turn } from '../src/turn-attribution.js';
import { sourceHash } from './probe/source-hash.mjs';

interface ProbeOutput {
  case: string;
  status: string;
  result: string | null;
  turn: Turn | null;
  attribution?: string;
  isError?: true;
  subtype: string | null;
}

function readJson<T>(relative: string): T {
  const file = fileURLToPath(new URL(relative, import.meta.url));
  return JSON.parse(fs.readFileSync(file, 'utf-8')) as T;
}

const fixture = readJson<{
  sdkVersion: string;
  sourceHash: string;
  offeredTools: string[][];
  outputs: ProbeOutput[];
  runnerNotes: string[];
  reusedUuid?: { events: string[]; modelSaw: string[] };
  sendMessageOrder?: string[][];
  cliShutdownPrompt?: string | null;
}>('./turn-attribution-probe.json');
const runnerPackage = readJson<{ dependencies: Record<string, string> }>(
  '../package.json',
);

/** The containers whose CLI ran without --replay-user-messages. */
const REPLAY_BROKEN = [
  'long foreground shell call with replay broken',
  'textless result with replay broken',
  'answer after attribution went off',
  'session marker after attribution went off',
  'answer in a later query after attribution went off',
  'error after attribution went off',
];

describe('the turn attribution probe', () => {
  it('ran the SDK the runner pins', () => {
    // On an SDK bump: rebuild the image, then scripts/probe-turn-attribution.sh
    expect(fixture.sdkVersion).toBe(
      runnerPackage.dependencies['@anthropic-ai/claude-agent-sdk'],
    );
  });

  it('ran the runner and the probe this checkout has', () => {
    // The fixture pins what this runner writes, so a runner change fails here
    // too until scripts/probe-turn-attribution.sh runs again.
    const dir = (relative: string) =>
      fileURLToPath(new URL(relative, import.meta.url));
    expect(fixture.sourceHash).toBe(
      sourceHash({ src: dir('../src'), probe: dir('./probe') }),
    );
  });

  it('was offered every tool the runner lists, and no other', () => {
    // The runner's OFFERED_TOOLS and the MCP server's tools. A listed tool an
    // SDK bump renames or drops fails here (container/README.md, "Tools").
    expect(fixture.offeredTools).toEqual([
      [
        'Bash',
        'Edit',
        'Glob',
        'Grep',
        'NotebookEdit',
        'Read',
        'SendMessage',
        'Skill',
        'Task',
        'TaskCreate',
        'TaskGet',
        'TaskList',
        'TaskStop',
        'TaskUpdate',
        'ToolSearch',
        'WebFetch',
        'WebSearch',
        'Write',
        'mcp__paperclaw__cancel_task',
        'mcp__paperclaw__list_tasks',
        'mcp__paperclaw__pause_task',
        'mcp__paperclaw__register_group',
        'mcp__paperclaw__resume_task',
        'mcp__paperclaw__schedule_task',
        'mcp__paperclaw__send_message',
      ],
    ]);
  });

  it('saw each result answer exactly the inputs its turn took', () => {
    const seen = fixture.outputs
      .filter((o) => !REPLAY_BROKEN.includes(o.case))
      .map((o) => ({
        case: o.case,
        subtype: o.subtype,
        text: o.result !== null,
        turn: o.turn,
        // Present only once attribution is off: on none of these.
        ...('attribution' in o ? { attribution: o.attribution } : {}),
        ...(o.isError ? { isError: o.isError } : {}),
      }));
    expect(seen).toEqual([
      // The stdin prompt and the file waiting at start-up are one push.
      {
        case: 'start-up drain',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-start', 'r-leftover'] },
      },
      // A file with no ref is named by its file name.
      {
        case: 'plain',
        subtype: 'success',
        text: true,
        turn: { inputs: ['0001-plain.json'] },
      },
      // A second container resumes the session, as every later one does.
      {
        case: 'start-up drain, resumed session',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-resume', 'r-leftover-2'] },
      },
      // Sent while a tool ran: the CLI merged it into the running turn.
      {
        case: 'merged follow-up',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-tool', 'r-merged'] },
      },
      // Sent during a turn's last API call: that turn does not claim it...
      {
        case: 'turn running when a follow-up came',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-slow'] },
      },
      // ...the next one does.
      {
        case: 'follow-up as its own turn',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-own'] },
      },
      // No text is still an answer, and still names its input.
      {
        case: 'textless',
        subtype: 'success',
        text: false,
        turn: { inputs: ['r-empty'] },
      },
      // A first response with no content at all still acknowledges the
      // prompt: the turn is a textless success that names its input.
      {
        case: 'no content in the first response',
        subtype: 'success',
        text: false,
        turn: { inputs: ['r-nothing'] },
      },
      // The turn that dispatched a background agent answers at once, while
      // the agent runs...
      {
        case: 'background dispatch',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-bg'] },
      },
      // ...so does a follow-up sent while the agent runs, answered once the
      // agent finished...
      {
        case: 'follow-up while a background task runs',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-during-bg'] },
      },
      // ...and the CLI runs the agent's notification, which came during the
      // follow-up's turn, as a turn of its own, which replays nothing: no
      // input, internal, and not taken for broken replay.
      {
        case: 'task notification',
        subtype: 'success',
        text: true,
        turn: { inputs: [], internal: true },
      },
      // A skill or a local command that starts a turn is never acknowledged
      // under its own uuid: the skill is replayed expanded and the command's
      // output replayed, each under the CLI's uuid. The turn that took it
      // answers it all the same. An unknown command goes to the model as
      // text, acknowledged like any input.
      {
        case: 'slash command: skill',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-skill'] },
      },
      // Its output is the result's text.
      {
        case: 'slash command: local',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-cost'] },
      },
      {
        case: 'slash command: unknown',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-unknown'] },
      },
      // Sent during a turn's last API call: the CLI runs the command after
      // that turn, so the running turn does not claim it...
      {
        case: 'turn running when a slash command came',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-cmdslow'] },
      },
      // ...its own turn does.
      {
        case: 'slash command as its own turn',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-late-command'] },
      },
      // None of them switched attribution off.
      {
        case: 'follow-up after the slash commands',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-after-slash'] },
      },
      // A background agent finished during a host turn, and a bare command
      // landed behind its notification. The CLI runs the notification first,
      // and that turn start is counted as the command's, the oldest push; the
      // turn replayed nothing after a notification, so the command waits for
      // the next turn, which answers it.
      {
        case: 'background agent dispatched, before an unknown command',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-agent-2'] },
      },
      {
        case: 'turn running when a notification and an unknown command came',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-note-slow-2'] },
      },
      {
        case: 'notification turn ahead of an unknown command',
        subtype: 'success',
        text: true,
        turn: { inputs: [], internal: true },
      },
      {
        case: 'unknown command behind a notification turn',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-unknown-behind-note'] },
      },
      {
        case: 'follow-up after the unknown command',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-after-unknown'] },
      },
      {
        case: 'background agent dispatched, before a skill',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-agent-3'] },
      },
      {
        case: 'turn running when a notification and a skill came',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-note-slow-3'] },
      },
      {
        case: 'notification turn ahead of a skill',
        subtype: 'success',
        text: true,
        turn: { inputs: [], internal: true },
      },
      // The host sent it, so it is not internal.
      {
        case: 'skill behind a notification turn',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-skill-behind-note'] },
      },
      {
        case: 'follow-up after the skill',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-after-skill'] },
      },
      // A scheduled run's turn hit the runner's maxTurns after the CLI had
      // acknowledged its prompt. The failed result answers nothing...
      {
        case: 'turn failed after its acknowledgement',
        subtype: 'error_max_turns',
        text: false,
        turn: { inputs: [] },
        isError: true,
      },
      // ...and neither does the next success: it answers its own input only
      // (the CLI did not send the failed prompt again, below). The host never
      // pipes into a scheduled run, and its task scheduler reads no `turn`:
      // this follow-up only shows what the CLI sends after the cap.
      {
        case: 'success after a failed turn',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-after-fail'] },
      },
      // A message container's stream that broke after a tool call, and again
      // on the retry, ends in a success flagged is_error, with the API error
      // as its text: it names the input its turn took, which the host leaves
      // unanswered (docs/SPEC.md, "Usage Limits").
      {
        case: 'stream broke after its acknowledgement',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-broken'] },
        isError: true,
      },
      {
        case: 'follow-up after a broken stream',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-after-broken'] },
      },
      // A command that made no API call answers itself.
      {
        case: 'slash command after a broken stream',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-cost-after-broken'] },
      },
      // The task list tools ran in an attributed turn.
      {
        case: 'task list tools',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-task-tools'] },
      },
      // A shell call long enough to be reported as a foreground task, whose
      // notification came inside the turn: each turn answers its own input.
      {
        case: 'long foreground shell call',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-long-bash'] },
      },
      {
        case: 'second long foreground shell call',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-long-bash-2'] },
      },
      // A withheld closing text is still the turn's answer.
      {
        case: 'closing text after send_message',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-send'] },
      },
      {
        case: 'closing text after send_message and a merged follow-up',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-send-merge', 'r-send-merged'] },
      },
      {
        case: 'closing text after send_message and a call beside it',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-send-par'] },
      },
      // Input closed while a background agent ran: the CLI waited for it,
      // and its notification's turn still ran, as one no input started.
      {
        case: 'background dispatch, then its input closes',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-bg-close'] },
      },
      {
        case: 'task notification after its input closed',
        subtype: 'success',
        text: true,
        turn: { inputs: [], internal: true },
      },
      // A usage-limit refusal is an error result like the broken stream's:
      // it names the input its turn took, which the host then holds for the
      // reset.
      {
        case: 'answer before a refusal',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-before-limit'] },
      },
      {
        case: 'usage-limit refusal',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-refused'] },
        isError: true,
      },
      // Told to close, the CLI exits 1 after the refusal.
      {
        case: 'error after a refusal',
        subtype: null,
        text: false,
        turn: null,
      },
      {
        case: 'resumed after a refusal',
        subtype: 'success',
        text: true,
        turn: { inputs: ['r-resent'] },
      },
    ]);
  });

  it('saw the refused prompt stay in the session, beside the copy sent again', () => {
    // The host keeps the session the refused container ran in and resumes it
    // after the reset with the refused message sent again. The CLI kept the
    // refused prompt in that session and dropped its refusal, so the resumed
    // request carries both copies in one user message: why the host marks
    // the copy it sends again (RESENT_PREFIX in src/router.ts).
    const answer = (name: string) =>
      fixture.outputs.find((o) => o.case === name)?.result;
    expect(answer('usage-limit refusal')).toMatch(
      /^You've hit your 5-hour limit · resets /,
    );
    expect(answer('resumed after a refusal')).toBe(
      'ANSWER PROBE-RESENT after: user PROBE-BEFORELIMIT, ' +
        'assistant PROBE-BEFORELIMIT, user PROBE-REFUSED+PROBE-RESENT',
    );
  });

  it('saw the CLI keep the prompt of a failed turn where it was, not send it again', () => {
    // Each follow-up answers with the history its request carried. The
    // failed turn's prompt is in it once, where that turn left it: the CLI
    // did not send it to the model again, so no later turn answers it. The
    // follow-up shares a message with the last tool's result, and the broken
    // stream's error never reaches the model.
    const answer = (name: string) =>
      fixture.outputs.find((o) => o.case === name)?.result;
    expect(answer('success after a failed turn')).toBe(
      'ANSWER PROBE-AFTERFAIL after: user PROBE-MAXTURNS, ' +
        '(assistant tool_use, user tool_result) x49, assistant tool_use, ' +
        'user tool_result+PROBE-AFTERFAIL',
    );
    expect(answer('follow-up after a broken stream')).toBe(
      'ANSWER PROBE-AFTERBROKEN after: user PROBE-BROKEN, ' +
        'assistant tool_use, user tool_result+PROBE-AFTERBROKEN',
    );
  });

  it('saw every output say attribution is off from the one the guard tripped on', () => {
    // The CLI ran through a wrapper that drops --replay-user-messages, so it
    // acknowledged nothing. The guard trips on the first result, a textless
    // one that has no `turn` either way, so only the field tells it from the
    // session marker of a container whose attribution is on. Every output
    // after it says so too: the session marker (the CLI ended cleanly, so
    // the query ended), the next query's result, and the error output (the
    // CLI was then killed).
    const seen = fixture.outputs
      .filter((o) => REPLAY_BROKEN.includes(o.case))
      .map((o) => ({
        case: o.case,
        status: o.status,
        subtype: o.subtype,
        text: o.result !== null,
        turn: o.turn,
        attribution: o.attribution,
      }));
    const off = { turn: null, attribution: 'off' };
    expect(seen).toEqual([
      // A foreground task's notification excused no result: the guard
      // tripped on the first.
      {
        case: 'long foreground shell call with replay broken',
        status: 'success',
        subtype: 'success',
        text: true,
        ...off,
      },
      {
        case: 'textless result with replay broken',
        status: 'success',
        subtype: 'success',
        text: false,
        ...off,
      },
      {
        case: 'answer after attribution went off',
        status: 'success',
        subtype: 'success',
        text: true,
        ...off,
      },
      {
        case: 'session marker after attribution went off',
        status: 'success',
        subtype: null,
        text: false,
        ...off,
      },
      {
        case: 'answer in a later query after attribution went off',
        status: 'success',
        subtype: 'success',
        text: true,
        ...off,
      },
      {
        case: 'error after attribution went off',
        status: 'error',
        subtype: null,
        text: false,
        ...off,
      },
    ]);
  });

  it('saw the CLI run the bare commands as commands and the notification turns itself', () => {
    // The fake API answers these turns by what reached the model, so a CLI
    // that took a skill as plain text, or folded a task notification into
    // another turn, fails here.
    const answer = (name: string) =>
      fixture.outputs.find((o) => o.case === name)?.result;
    // Only an expanded skill carries the skill's body.
    expect(answer('slash command: skill')).toBe('ANSWER skill body');
    // An unknown command reaches the model as the text it is.
    expect(answer('slash command: unknown')).toBe('ANSWER PROBE-UNKNOWN');
    expect(answer('slash command as its own turn')).toBe('ANSWER PROBE-LATE');
    expect(answer('task notification')).toBe('ANSWER task notification');
    expect(answer('task notification after its input closed')).toBe(
      'ANSWER task notification',
    );
    // Every task list tool call succeeded.
    expect(answer('task list tools')).toBe('ANSWER task tools, failed: 0');
    // The notification did come first, and each command after it.
    for (const command of ['an unknown command', 'a skill']) {
      expect(
        answer(`turn running when a notification and ${command} came`),
      ).toBe('ANSWER PROBE-NOTESLOW');
      expect(answer(`notification turn ahead of ${command}`)).toBe(
        'ANSWER task notification',
      );
    }
    expect(answer('unknown command behind a notification turn')).toBe(
      'ANSWER PROBE-BEHINDNOTE',
    );
    expect(answer('skill behind a notification turn')).toBe(
      'ANSWER skill body',
    );
  });

  it('withheld the closing text of a turn that ended on send_message, and kept it after a merged follow-up or a call beside it', () => {
    const answer = (name: string) =>
      fixture.outputs.find((o) => o.case === name)?.result;
    expect(answer('closing text after send_message')).toBe(
      '<internal>ANSWER after send_message</internal>',
    );
    // The model saw the follow-up after the call, and its text answers it.
    expect(
      answer('closing text after send_message and a merged follow-up'),
    ).toBe('ANSWER after send_message PROBE-SENDMERGED');
    // The model saw the shell's output after the calls.
    expect(answer('closing text after send_message and a call beside it')).toBe(
      'ANSWER after send_message PROBE-PARWORK',
    );
  });

  it('saw the CLI yield a send_message turn in the order the closing-text rule reads', () => {
    // The CLI driven directly with the runner's MCP server: per turn, the
    // stream messages the rule reads, one per content block, a main-agent
    // assistant message's suffixed by its API response's ordinal.
    const call = 'assistant tool_use mcp__paperclaw__send_message #1';
    const [first, merged, beside] = fixture.sendMessageOrder ?? [];
    expect(first).toEqual([
      'system/init',
      'replay PROBE-SENDTEXT',
      call,
      'user tool_result',
      'assistant text #2',
      'result success',
    ]);
    // The merged follow-up's replay follows the call's result.
    expect(merged).toEqual([
      'system/init',
      'replay PROBE-SENDMERGE',
      call,
      'user tool_result',
      'replay PROBE-SENDMERGED',
      'assistant text #2',
      'result success',
    ]);
    // One response's calls share its id, in whatever order the CLI yields
    // their results among them.
    expect(beside?.filter((e) => e.startsWith('assistant'))).toEqual([
      'assistant tool_use Bash #1',
      call,
      'assistant text #2',
    ]);
    expect(beside?.filter((e) => e === 'user tool_result')).toHaveLength(2);
    expect(fixture.sendMessageOrder).toHaveLength(3);
  });

  it('turned attribution off only where replay was broken, and logged the failed input as unanswered and the withheld closing text', () => {
    expect(fixture.runnerNotes).toEqual([
      'Input no result answered: ["r-max-turns"] (its turn failed)',
      'Closing text withheld, the turn ended on send_message: ANSWER after send_message',
      'Turn attribution off for this container: a success result followed no replayed input, so replay is not working',
      'Turn attribution off for this container: a success result followed no replayed input, so replay is not working',
    ]);
  });

  it('read the shutdown prompt the CLI injects as a team prompt', () => {
    // No case here makes the CLI send it, so the probe reads it out of the
    // CLI's code, as the constant queued at its injection site. A
    // reworded one fails here: unrecognised, a shutdown turn run ahead of a
    // queued command would be taken for that command's turn.
    expect(fixture.cliShutdownPrompt).toEqual(expect.any(String));
    expect(isTeamPrompt(fixture.cliShutdownPrompt!)).toBe(true);
  });

  it('saw the CLI acknowledge a reused uuid without running it', () => {
    // Why every push needs a fresh uuid. Driven through the SDK directly, as
    // the runner never reuses one: a uuid the CLI has already seen comes back
    // at once as an acknowledgement carrying the new text, but the CLI
    // neither runs it nor sends it to the model. The next result would claim
    // an input nobody answered, so a reused uuid is a false acknowledgement.
    expect(fixture.reusedUuid).toEqual({
      events: [
        'push PROBE-FIRST as u1',
        'ack PROBE-FIRST as u1',
        'result ANSWER PROBE-FIRST',
        'push PROBE-REUSED as u1',
        'ack PROBE-REUSED as u1',
        'push PROBE-FRESH as u2',
        'ack PROBE-FRESH as u2',
        'result ANSWER PROBE-FRESH',
      ],
      modelSaw: ['PROBE-FIRST', 'PROBE-FRESH'],
    });
  });
});
