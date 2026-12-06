#!/usr/bin/env npx tsx
/**
 * Reads every usage-limit refusal the CLI bundled with the agent SDK can write
 * as a turn's result, with the reset each one states, and writes them to
 * src/usage-limit-cli-sentences.json, which src/usage-limit-cli.test.ts checks
 * the classifier against.
 *
 * Run it whenever the SDK pin in container/agent-runner/package.json moves:
 * that test fails until the file's version matches the pin. If the classifier
 * then fails on a sentence, the CLI reworded its refusal.
 *
 * Usage:
 *   npx tsx scripts/extract-usage-limit-sentences.ts <claude> [sdk-version]
 *
 * <claude> is the SDK's own native CLI, the executable of the platform
 * package beside it, not the global claude-code the image also installs:
 *   container/agent-runner/node_modules/@anthropic-ai/claude-agent-sdk-linux-x64/claude
 * Without a version, the package.json beside it is read (the platform package
 * carries the SDK's version).
 *
 * It reads one builder: the function the CLI calls for the message of a
 * request the API refused under the account's limits (unified rate-limit
 * status "rejected"), at its one call site
 * `if(<limits>.status==="rejected")return{message:<builder>(...`. Every
 * sentence in the list is that builder's. The CLI's other refusal of a
 * request, "<Model> requires usage credits. Switch to another model to
 * continue.", comes from a builder this does not read: waiting does not clear
 * it, so it is no usage-limit window (src/usage-limit.test.ts), and the host
 * takes it as the error result it is (docs/SPEC.md, "Usage Limits").
 *
 * The executable embeds the CLI's JavaScript as Bun modules, code-split into
 * chunks that import each other, minified with names that repeat across
 * chunks, so nothing here is found by name. The builder is found by that call
 * site, and run in a vm on every value it tells apart: the functions of its
 * own chunk run as they are, the reset formatter runs with a fixed clock and
 * zone, and every other function it reaches (plan, settings and flag lookups)
 * is a choice point, each path through them run. When the bundle's shape no
 * longer fits, the script stops and says where; read the bundle by hand then,
 * starting from "You've hit your".
 */
import fs from 'fs';
import path from 'path';
import vm from 'vm';

import { cliModules } from '../container/agent-runner/test/probe/cli-modules.mjs';

/** The zone the sentences are written in; the container runs in the host's. */
const ZONE = 'Asia/Seoul';
/** Resets to word, from the point in time each is refused at. */
const CASES: { now: string; resetsAt: string | null }[] = [
  { now: '2026-10-13T12:00:00.000Z', resetsAt: null },
  // Within a day: the time alone, with minutes only when they are not zero.
  { now: '2026-10-13T12:00:00.000Z', resetsAt: '2026-10-13T16:00:00.000Z' },
  { now: '2026-10-13T12:00:00.000Z', resetsAt: '2026-10-13T16:30:00.000Z' },
  // More than a day ahead: the date too.
  { now: '2026-10-13T12:00:00.000Z', resetsAt: '2026-10-16T14:00:00.000Z' },
  { now: '2026-10-13T12:00:00.000Z', resetsAt: '2026-10-16T14:30:00.000Z' },
  // In the next year: the year too.
  { now: '2026-12-28T03:00:00.000Z', resetsAt: '2027-01-01T16:00:00.000Z' },
];
/** What a sentence shows where the CLI fills in what a lookup returned. */
const VALUE = '{value}';
/** The limit's fields that hold a reset, in epoch seconds. */
const RESET_FIELDS = ['resetsAt', 'overageResetsAt'];
const MAX_RUNS = 5_000_000;
const OUT = path.join(
  path.dirname(new URL(import.meta.url).pathname),
  '..',
  'src',
  'usage-limit-cli-sentences.json',
);

function fail(message: string): never {
  console.error(`extract-usage-limit-sentences: ${message}`);
  process.exit(1);
}

/**
 * Index of the first character at or after `start`, outside any bracket,
 * string or template that opens after it, that is one of `stops`; -1 when
 * none comes before `limit`. Regex literals and comments are not skipped.
 */
function scanTo(
  src: string,
  start: number,
  stops: string,
  limit = src.length,
): number {
  // '(' '[' '{' a bracket, '${' a template expression, '`' inside a template.
  const stack: string[] = [];
  const end = Math.min(src.length, limit);
  for (let i = start; i < end; i++) {
    const c = src[i];
    if (stack.at(-1) === '`') {
      if (c === '\\') i++;
      else if (c === '`') stack.pop();
      else if (c === '$' && src[i + 1] === '{') {
        stack.push('${');
        i++;
      }
      continue;
    }
    if (stack.length === 0 && stops.includes(c)) return i;
    if (c === '"' || c === "'") {
      for (i++; i < end && src[i] !== c; i++) {
        if (src[i] === '\\') i++;
      }
    } else if (c === '`') stack.push('`');
    else if (c === '(' || c === '[' || c === '{') stack.push(c);
    else if (c === ')' || c === ']' || c === '}') stack.pop();
  }
  return -1;
}

/** The source of the function declared at `start`. */
function functionAt(src: string, start: number): string {
  const close = scanTo(src, src.indexOf('(', start) + 1, ')');
  const open = close < 0 ? -1 : src.indexOf('{', close);
  const end = open < 0 ? -1 : scanTo(src, open + 1, '}');
  if (end < 0) fail(`unbalanced function at offset ${start}`);
  return src.slice(start, end + 1);
}

/** Names a source calls that are not member calls. */
function calledNames(source: string): string[] {
  return [
    ...new Set([...source.matchAll(/(?<![\w$.])([\w$]+)\(/g)].map((m) => m[1])),
  ];
}

/** What a name in a chunk stands for. */
type Binding =
  | { kind: 'function'; chunk: string; name: string; source: string }
  | { kind: 'value'; value: unknown }
  | { kind: 'unknown' };

/** The CLI's modules, with each name resolved the way its chunk resolves it. */
class Chunks {
  private readonly imports = new Map<string, Map<string, [string, string]>>();
  private readonly exports = new Map<string, Map<string, string>>();

  constructor(readonly modules: Map<string, string>) {}

  source(chunk: string): string {
    const src = this.modules.get(chunk);
    if (src === undefined) fail(`no module ${chunk}`);
    return src;
  }

  /** The source of the function `name` declares in `chunk`, if it is one. */
  functionIn(chunk: string, name: string): string | undefined {
    const src = this.source(chunk);
    const declaration = new RegExp(
      `(?<![\\w$])function ${name.replace(/\$/g, '\\$')}\\(`,
      'g',
    );
    const at = [...src.matchAll(declaration)];
    if (at.length > 1) fail(`${chunk} declares ${name} twice`);
    return at.length === 0 ? undefined : functionAt(src, at[0].index);
  }

  resolve(chunk: string, name: string, seen = 0): Binding {
    if (seen > 20) fail(`${name} is re-exported in a loop from ${chunk}`);
    const fn = this.functionIn(chunk, name);
    if (fn !== undefined) return { kind: 'function', chunk, name, source: fn };
    const imported = this.importsOf(chunk).get(name);
    if (imported) {
      const [from, exported] = imported;
      const local = this.exportsOf(from).get(exported);
      if (local === undefined) fail(`${from} exports no ${exported}`);
      return this.resolve(from, local, seen + 1);
    }
    return this.constantIn(chunk, name);
  }

  /** A name the chunk assigns once, to an expression of literals only. */
  private constantIn(chunk: string, name: string): Binding {
    const src = this.source(chunk);
    const escaped = name.replace(/\$/g, '\\$');
    const at = [
      ...src.matchAll(new RegExp(`(?<![\\w$.])${escaped}=(?![=>])`, 'g')),
    ];
    if (at.length !== 1) return { kind: 'unknown' };
    const from = at[0].index + at[0][0].length;
    const to = scanTo(src, from, ',;');
    try {
      const value = vm.runInNewContext(
        `(${src.slice(from, to)})`,
        {},
        { timeout: 100 },
      );
      return { kind: 'value', value };
    } catch {
      return { kind: 'unknown' };
    }
  }

  private importsOf(chunk: string): Map<string, [string, string]> {
    let map = this.imports.get(chunk);
    if (!map) {
      map = new Map();
      for (const m of this.source(chunk).matchAll(
        /import\{([^}]*)\}from"([^"]+)"/g,
      )) {
        for (const spec of m[1].split(',')) {
          const [exported, local = exported] = spec.trim().split(/\s+as\s+/);
          map.set(local, [m[2], exported]);
        }
      }
      this.imports.set(chunk, map);
    }
    return map;
  }

  private exportsOf(chunk: string): Map<string, string> {
    let map = this.exports.get(chunk);
    if (!map) {
      map = new Map();
      for (const m of this.source(chunk).matchAll(/export\{([^}]*)\}/g)) {
        for (const spec of m[1].split(',')) {
          const [local, exported = local] = spec.trim().split(/\s+as\s+/);
          map.set(exported, local);
        }
      }
      this.exports.set(chunk, map);
    }
    return map;
  }
}

/**
 * A vm where functions of the CLI run with their free names resolved per
 * chunk, through `bind`, which says what the binding of each name stands for
 * in a mode.
 */
class Runner {
  private readonly context: vm.Context;
  private readonly global: Record<string, unknown>;
  private readonly scopes = new Map<string, string>();
  private readonly cache = new Map<string, unknown>();

  constructor(
    private readonly chunks: Chunks,
    globals: Record<string, unknown>,
    private readonly bind: (
      binding: Binding,
      mode: string,
      name: string,
    ) => unknown,
  ) {
    this.context = vm.createContext({ ...globals });
    this.global = vm.runInContext('globalThis', this.context);
  }

  /** The function `source` of `chunk`, with its names bound in `mode`. */
  evaluate(chunk: string, source: string, mode: string): unknown {
    const key = `${mode} ${chunk}`;
    let scope = this.scopes.get(key);
    if (scope === undefined) {
      scope = `__scope${this.scopes.size}`;
      this.scopes.set(key, scope);
      this.global[scope] = new Proxy(
        {},
        {
          has: (_t, name) => typeof name === 'string' && !(name in this.global),
          get: (_t, name) =>
            typeof name === 'string'
              ? this.lookUp(chunk, name, mode)
              : undefined,
        },
      );
    }
    return vm.runInContext(`with(${scope}){(${source})}`, this.context);
  }

  private lookUp(chunk: string, name: string, mode: string): unknown {
    const key = `${mode} ${chunk} ${name}`;
    if (!this.cache.has(key)) {
      this.cache.set(
        key,
        this.bind(this.chunks.resolve(chunk, name), mode, name),
      );
    }
    return this.cache.get(key);
  }
}

/** The usage-limit refusals, with the reset each one states. */
function refusalSentences(
  chunks: Chunks,
): { text: string; now: string; resetsAt: string | null }[] {
  // The message for a rejected request: {message: builder(limits, ...)}.
  const sites = [...chunks.modules].flatMap(([chunk, src]) =>
    [...src.matchAll(/status==="rejected"\)return\{message:([\w$]+)\(/g)].map(
      (m) => ({ chunk, name: m[1] }),
    ),
  );
  if (sites.length !== 1) {
    fail(`${sites.length} builders for a rejected request's message, not one`);
  }
  const [{ chunk: home, name: builderName }] = sites;
  const builder = chunks.functionIn(home, builderName);
  if (!builder) fail(`no function ${builderName} in ${home}`);

  // The reset formatter is called as fmt(seconds, true): with the zone.
  const formatterName = /([\w$]+)\([\w$.]+,!0\)/.exec(builder)?.[1];
  if (!formatterName) fail(`no reset formatter called in ${builderName}`);
  const formatter = chunks.resolve(home, formatterName);
  if (formatter.kind !== 'function') {
    fail(`the reset formatter ${formatterName} is no function`);
  }

  // The builder and the functions of its chunk it reaches: the values they
  // tell apart are the values to run them on.
  const own = new Map<string, string>([[builderName, builder]]);
  for (const [, source] of own) {
    for (const name of calledNames(source)) {
      const fn = own.has(name) ? undefined : chunks.functionIn(home, name);
      if (fn !== undefined) own.set(name, fn);
    }
  }
  const read = [...own.values()].join('\n');
  for (const field of RESET_FIELDS) {
    if (!read.includes(`.${field}`)) fail(`${builderName} reads no ${field}`);
  }

  // Each field of the limit takes nothing or any value it is compared with:
  // a string, true, a case label, a member of a Set it is looked up in.
  const fields = new Map<string, Set<unknown>>();
  const add = (field: string, value: unknown) => {
    if (field === 'status' || RESET_FIELDS.includes(field)) return;
    if (!fields.has(field)) fields.set(field, new Set([undefined]));
    fields.get(field)!.add(value);
  };
  for (const m of read.matchAll(/\??\.([\w$]+)[!=]==("(?:[^"\\]|\\.)*"|!0)/g)) {
    add(m[1], m[2] === '!0' ? true : JSON.parse(m[2]));
  }
  for (const m of read.matchAll(/switch\([\w$]+\??\.([\w$]+)\)\{/g)) {
    const from = m.index + m[0].length;
    const body = read.slice(from, scanTo(read, from, '}'));
    for (const c of body.matchAll(/case"((?:[^"\\]|\\.)*)":/g)) {
      add(m[1], c[1]);
    }
  }
  for (const m of read.matchAll(/([\w$]+)\.has\([\w$]+\??\.([\w$]+)\)/g)) {
    const set = chunks.resolve(home, m[1]);
    if (
      set.kind !== 'value' ||
      typeof (set.value as Iterable<unknown>)?.[Symbol.iterator] !== 'function'
    ) {
      fail(`${m[1]}, looked up with .has, is no constant`);
    }
    for (const v of set.value as Iterable<unknown>) add(m[2], v);
  }

  // A lookup returns nothing, a value to fill in, or a string or flag its
  // result is compared with, directly or through the name it is assigned
  // to. Within one run it answers the same question the same way.
  const filled = new Set<string>();
  const lookup = (name: string) => {
    const compared = new Set<unknown>();
    const comparedTo = (left: string) => {
      for (const m of read.matchAll(
        new RegExp(`${left}[!=]==("(?:[^"\\\\]|\\\\.)*"|!0|!1)`, 'g'),
      )) {
        compared.add(m[1] === '!0' || (m[1] !== '!1' && JSON.parse(m[1])));
      }
    };
    const call = `(?<![\\w$.])${name.replace(/\$/g, '\\$')}\\([^()]*\\)`;
    comparedTo(call);
    for (const m of read.matchAll(
      new RegExp(`(?<![\\w$.])([\\w$]+)=${call}(?=[,;)])`, 'g'),
    )) {
      comparedTo(`(?<![\\w$.])${m[1].replace(/\$/g, '\\$')}`);
    }
    for (const v of compared) if (typeof v === 'string') filled.add(v);
    const values: unknown[] = [undefined, VALUE, ...compared];
    return (...args: unknown[]) => {
      const key = `${name}(${JSON.stringify(args)})`;
      if (!asked.has(key)) {
        if (depth === taken.length) {
          taken.push(0);
          bounds.push(values.length);
        }
        asked.set(key, values[taken[depth++]]);
      }
      return asked.get(key);
    };
  };
  let taken: number[] = [];
  let bounds: number[] = [];
  let depth = 0;
  let asked = new Map<string, unknown>();

  let nowMs = 0;
  const runner: Runner = new Runner(
    chunks,
    {
      Date: class extends Date {
        constructor(...args: unknown[]) {
          if (args.length === 0) super(nowMs);
          else super(...(args as [number]));
        }
        static now(): number {
          return nowMs;
        }
      },
    },
    (binding, mode, name) => {
      if (binding.kind === 'value') return binding.value;
      if (mode === 'format') {
        // As it is, except that a call with nothing to format asks for the
        // zone.
        if (binding.kind === 'unknown') return () => ZONE;
        const fn = runner.evaluate(binding.chunk, binding.source, mode) as (
          ...a: unknown[]
        ) => unknown;
        return (...a: unknown[]) => (a.length === 0 ? ZONE : fn(...a));
      }
      if (binding.kind === 'function' && binding.chunk === home) {
        return runner.evaluate(home, binding.source, mode);
      }
      if (
        binding.kind === 'function' &&
        binding.chunk === formatter.chunk &&
        binding.name === formatter.name
      ) {
        return runner.evaluate(binding.chunk, binding.source, 'format');
      }
      return lookup(name);
    },
  );
  const build = runner.evaluate(home, builder, 'build') as (
    limits: Record<string, unknown>,
  ) => unknown;

  const domains = [...fields].map(([field, values]) =>
    [...values].map((value) => [field, value] as const),
  );
  let runs = 0;
  const word = (now: string, resetsAt: string | null) => {
    nowMs = Date.parse(now);
    const at = resetsAt === null ? undefined : Date.parse(resetsAt) / 1000;
    const texts = new Set<string>();
    for (const values of product(domains)) {
      for (const [reset, overageReset] of [
        [at, undefined],
        [undefined, at],
        [at, at],
      ]) {
        const limits = {
          ...Object.fromEntries(values),
          status: 'rejected',
          resetsAt: reset,
          overageResetsAt: overageReset,
        };
        taken = [];
        bounds = [];
        do {
          depth = 0;
          asked = new Map();
          if (++runs > MAX_RUNS) fail(`more than ${MAX_RUNS} runs`);
          const text = build(limits);
          if (typeof text !== 'string' || /NaN|Invalid|\[object/.test(text)) {
            fail(`implausible sentence ${JSON.stringify(text)}`);
          }
          // Kept only with text where a lookup's text is filled in.
          if (!text.includes('undefined')) texts.add(text);
          taken.length = bounds.length = depth;
          while (taken.length && ++taken[depth - 1] >= bounds[depth - 1]) {
            taken.pop();
            bounds.pop();
            depth--;
          }
        } while (taken.length);
      }
    }
    // A compared string filled in where a value is: the same sentence.
    return new Set(
      [...texts].filter(
        (t) =>
          ![...filled].some(
            (c) => t.includes(c) && texts.has(t.replaceAll(c, VALUE)),
          ),
      ),
    );
  };

  const sentences = new Map<string, { now: string; resetsAt: string | null }>();
  for (const { now, resetsAt } of CASES) {
    const unstated = resetsAt === null ? new Set<string>() : word(now, null);
    for (const text of word(now, resetsAt)) {
      // A branch that leaves the reset out words it the same either way.
      const key = `${now} ${text}`;
      if (!unstated.has(text) && !sentences.has(key)) {
        sentences.set(key, { now, resetsAt });
      }
    }
  }
  console.log(`${runs} runs over ${[...fields.keys()].join(', ')}.`);

  return [...sentences.entries()]
    .map(([key, value]) => ({
      text: key.slice(value.now.length + 1),
      ...value,
    }))
    .sort((a, b) =>
      a.now === b.now
        ? a.text.localeCompare(b.text)
        : a.now.localeCompare(b.now),
    );
}

function* product<T>(lists: T[][]): Generator<T[]> {
  if (lists.length === 0) {
    yield [];
    return;
  }
  const [first, ...rest] = lists;
  for (const item of first) {
    for (const tail of product(rest)) yield [item, ...tail];
  }
}

function main(): void {
  const [cliPath, versionArg] = process.argv.slice(2);
  if (!cliPath) fail('usage: <claude> [sdk-version]');
  // The formatter reads the process zone, as the CLI does in the container.
  process.env.TZ = ZONE;
  const version =
    versionArg ??
    (() => {
      const pkg = path.join(path.dirname(cliPath), 'package.json');
      if (!fs.existsSync(pkg)) fail(`no ${pkg}; pass the SDK version`);
      return JSON.parse(fs.readFileSync(pkg, 'utf-8')).version as string;
    })();

  const out = {
    _comment:
      'Generated by scripts/extract-usage-limit-sentences.ts from the CLI bundled with the agent SDK. Do not edit by hand.',
    sdkVersion: version,
    zone: ZONE,
    sentences: refusalSentences(new Chunks(cliModules(cliPath))),
  };
  fs.writeFileSync(OUT, `${JSON.stringify(out, null, 2)}\n`);
  console.log(
    `${out.sentences.length} refusals from SDK ${version} -> ${path.relative(process.cwd(), OUT)}`,
  );
}

main();
