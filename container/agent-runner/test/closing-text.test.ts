/**
 * The runner's rule for a turn's closing text after send_message.
 *
 * Each test feeds SDK stream messages in the order the CLI yields them, every
 * message the runner reads included (a replay too), then the turn's result.
 */
import { describe, expect, it, vi } from 'vitest';

import { stripInternalTags } from '../../../src/router.js';
import {
  ClosingText,
  SEND_MESSAGE,
  type StreamMessage,
} from '../src/closing-text.js';

const SUBAGENT = 'toolu_task';

const init: StreamMessage = { type: 'system', subtype: 'init' };
/** A pushed input the CLI took: the turn's prompt, or one merged into it. */
const replay: StreamMessage = {
  type: 'user',
  isReplay: true,
  parent_tool_use_id: null,
  message: { content: 'a follow-up' },
};
const notification: StreamMessage = {
  type: 'system',
  subtype: 'task_notification',
};

/**
 * An assistant message with these tool calls. `response` is the API
 * response's `message.id`, which the CLI repeats on every message it splits
 * one response into.
 */
function call(
  calls: [name: string, id: string][],
  parent: string | null = null,
  response = `msg_${calls[0][1]}`,
): StreamMessage {
  return {
    type: 'assistant',
    parent_tool_use_id: parent,
    message: {
      id: response,
      content: calls.map(([name, id]) => ({
        type: 'tool_use',
        id,
        name,
        input: {},
      })),
    },
  };
}

function toolResult(
  id: string,
  isError = false,
  parent: string | null = null,
): StreamMessage {
  return {
    type: 'user',
    parent_tool_use_id: parent,
    message: {
      content: [
        {
          type: 'tool_result',
          tool_use_id: id,
          content: isError ? 'failed' : 'Message sent.',
          ...(isError ? { is_error: true } : {}),
        },
      ],
    },
  };
}

function text(t: string, parent: string | null = null): StreamMessage {
  return {
    type: 'assistant',
    parent_tool_use_id: parent,
    message: { content: [{ type: 'text', text: t }] },
  };
}

/** The turn's opening up to a successful main-agent send_message. */
const SENT: StreamMessage[] = [
  init,
  replay,
  call([[SEND_MESSAGE, 'toolu_send']]),
  toolResult('toolu_send'),
];

/** The output text of one turn fed through a fresh rule. */
function closingOf(
  stream: StreamMessage[],
  result: string | null,
  isError = false,
  log: (message: string) => void = () => {},
  attributed = true,
): string | null {
  const closing = new ClosingText(log);
  for (const message of stream) closing.see(message);
  return closing.result(result, isError, attributed);
}

describe('closing text after send_message', () => {
  it('is withheld when the turn ends right after a successful send_message', () => {
    const log = vi.fn();
    const out = closingOf(
      [...SENT, text('I sent the summary.')],
      'I sent the summary.',
      false,
      log,
    );
    expect(out).toBe('<internal>I sent the summary.</internal>');
    expect(stripInternalTags(out!)).toBe('');
    expect(log).toHaveBeenCalledTimes(1);
    expect(log.mock.calls[0][0]).toContain('I sent the summary.');
  });

  it('is withheld when send_message came in a response after the work', () => {
    const out = closingOf(
      [
        init,
        replay,
        call([['Bash', 'toolu_bash']]),
        toolResult('toolu_bash'),
        call([[SEND_MESSAGE, 'toolu_send']]),
        toolResult('toolu_send'),
        text('Sent.'),
      ],
      'Sent.',
    );
    expect(out).toBe('<internal>Sent.</internal>');
  });

  it('is withheld when the turn ended on parallel send_message calls', () => {
    for (const results of [
      ['toolu_send_a', 'toolu_send_b'],
      ['toolu_send_b', 'toolu_send_a'],
    ]) {
      const out = closingOf(
        [
          init,
          replay,
          call([
            [SEND_MESSAGE, 'toolu_send_a'],
            [SEND_MESSAGE, 'toolu_send_b'],
          ]),
          ...results.map((id) => toolResult(id)),
        ],
        'Done.',
      );
      expect(out, results.join()).toBe('<internal>Done.</internal>');
    }
  });

  it('is withheld for parallel send_message calls yielded one result at a time', () => {
    // The CLI runs a call as soon as its block ends, so its result can come
    // before the response's next call.
    const out = closingOf(
      [
        init,
        replay,
        call([[SEND_MESSAGE, 'toolu_send_a']], null, 'msg_1'),
        toolResult('toolu_send_a'),
        call([[SEND_MESSAGE, 'toolu_send_b']], null, 'msg_1'),
        toolResult('toolu_send_b'),
      ],
      'Done.',
    );
    expect(out).toBe('<internal>Done.</internal>');
  });

  it.each<[string, StreamMessage[]]>([
    [
      'the result of a call yielded before send_message in the same response',
      [
        init,
        replay,
        call([['Read', 'toolu_read']], null, 'msg_1'),
        toolResult('toolu_read'),
        call([[SEND_MESSAGE, 'toolu_send']], null, 'msg_1'),
        toolResult('toolu_send'),
      ],
    ],
    [
      'a failed send_message yielded before another in the same response',
      [
        init,
        replay,
        call([[SEND_MESSAGE, 'toolu_send_a']], null, 'msg_1'),
        toolResult('toolu_send_a', true),
        call([[SEND_MESSAGE, 'toolu_send_b']], null, 'msg_1'),
        toolResult('toolu_send_b'),
      ],
    ],
    [
      'a send_message whose result never came',
      [init, replay, call([[SEND_MESSAGE, 'toolu_send']])],
    ],
    [
      'another main-agent tool call',
      [...SENT, call([['Bash', 'toolu_bash']]), toolResult('toolu_bash')],
    ],
    [
      'a later call in the same message',
      [
        init,
        replay,
        call([
          [SEND_MESSAGE, 'toolu_send'],
          ['Bash', 'toolu_bash'],
        ]),
        toolResult('toolu_send'),
        toolResult('toolu_bash'),
      ],
    ],
    ...(
      [
        ['toolu_bash', 'toolu_send'],
        ['toolu_send', 'toolu_bash'],
      ] as const
    ).map((results): [string, StreamMessage[]] => [
      `the result of an earlier call in the same message (${results.join(' first, ')})`,
      [
        init,
        replay,
        call([
          ['Bash', 'toolu_bash'],
          [SEND_MESSAGE, 'toolu_send'],
        ]),
        ...results.map((id) => toolResult(id)),
      ],
    ]),
    ['an input merged into the turn', [...SENT, replay]],
    ['a task notification', [...SENT, notification]],
  ])('is kept after %s', (_case, stream) => {
    const log = vi.fn();
    expect(closingOf([...stream, text('Answer.')], 'Answer.', false, log)).toBe(
      'Answer.',
    );
    expect(log).not.toHaveBeenCalled();
  });

  it('is kept when send_message failed', () => {
    const out = closingOf(
      [
        init,
        replay,
        call([[SEND_MESSAGE, 'toolu_send']]),
        toolResult('toolu_send', true),
        text('Here it is instead.'),
      ],
      'Here it is instead.',
    );
    expect(out).toBe('Here it is instead.');
  });

  it('is kept when one of parallel send_message calls failed', () => {
    for (const [a, b] of [
      [toolResult('toolu_send_a', true), toolResult('toolu_send_b')],
      [toolResult('toolu_send_b'), toolResult('toolu_send_a', true)],
    ]) {
      const out = closingOf(
        [
          init,
          replay,
          call([
            [SEND_MESSAGE, 'toolu_send_a'],
            [SEND_MESSAGE, 'toolu_send_b'],
          ]),
          a,
          b,
          text('Here it is instead.'),
        ],
        'Here it is instead.',
      );
      expect(out).toBe('Here it is instead.');
    }
  });

  it('is kept when the runner did not attribute the turn', () => {
    // Attribution off: the result carries no `turn`, and merged inputs are
    // not seen.
    const log = vi.fn();
    expect(
      closingOf([...SENT, text('Answer.')], 'Answer.', false, log, false),
    ).toBe('Answer.');
    expect(log).not.toHaveBeenCalled();
  });

  it('is kept when the turn called no send_message', () => {
    expect(closingOf([init, replay, text('Answer.')], 'Answer.')).toBe(
      'Answer.',
    );
  });

  it("ignores a subagent's send_message and its other calls", () => {
    // A foreground subagent's messages carry its Task call's id.
    const subagentSent = [
      init,
      replay,
      call([['Task', SUBAGENT]]),
      call([[SEND_MESSAGE, 'toolu_sub_send']], SUBAGENT),
      toolResult('toolu_sub_send', false, SUBAGENT),
      toolResult(SUBAGENT),
      text('The agent reported.'),
    ];
    expect(closingOf(subagentSent, 'The agent reported.')).toBe(
      'The agent reported.',
    );

    const subagentAfter = [
      ...SENT,
      call([['Bash', 'toolu_sub_bash']], SUBAGENT),
      toolResult('toolu_sub_bash', false, SUBAGENT),
      text('Sent.'),
    ];
    expect(closingOf(subagentAfter, 'Sent.')).toBe(
      '<internal>Sent.</internal>',
    );
  });

  it('leaves an error result unchanged', () => {
    const error = 'API Error: Connection error.';
    expect(closingOf(SENT, error, true)).toBe(error);
  });

  it('leaves a textless result unchanged', () => {
    expect(closingOf(SENT, null)).toBeNull();
    expect(closingOf(SENT, '')).toBe('');
  });

  it('is fully stripped by the host when it already holds <internal> blocks', () => {
    for (const closing of [
      '<internal>noted</internal>\nI sent it.',
      'I sent it.<internal>a</internal> and <internal>b</internal>',
      'I sent it. </internal> stray close',
      'I sent it. <internal>never closed',
      '<internal>outer <internal>nested</internal> tail</internal>',
    ]) {
      const out = closingOf([...SENT, text(closing)], closing);
      expect(out, closing).not.toBe(closing);
      expect(stripInternalTags(out!), closing).toBe('');
    }
  });

  it('leaves text that is all <internal> already as it is', () => {
    const log = vi.fn();
    for (const closing of [
      '<internal>Sent the report.</internal>',
      '<internal>a</internal>\n\n<internal>b</internal>\n',
      '  \n',
    ]) {
      expect(closingOf([...SENT, text(closing)], closing, false, log)).toBe(
        closing,
      );
    }
    expect(log).not.toHaveBeenCalled();
  });

  it('decides each turn on its own', () => {
    const closing = new ClosingText();
    for (const message of [...SENT, text('Sent.')]) closing.see(message);
    expect(closing.result('Sent.', false, true)).toBe(
      '<internal>Sent.</internal>',
    );
    for (const message of [init, replay, text('Answer.')]) closing.see(message);
    expect(closing.result('Answer.', false, true)).toBe('Answer.');
  });
});
