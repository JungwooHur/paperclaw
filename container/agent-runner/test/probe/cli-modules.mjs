// The JavaScript modules a Bun-compiled executable embeds, read from the file.
//
// The CLI bundled with the agent SDK ships as one such executable per
// platform (@anthropic-ai/claude-agent-sdk-<platform>/claude). Bun appends its
// module graph to the executable: the files' bytes and a table of modules,
// then an `Offsets` record, then TRAILER. Every offset counts from the start
// of the graph, `byte_count` bytes before the `Offsets` record.
import fs from 'fs';

const TRAILER = Buffer.from('\n---- Bun! ----\n');
/** `Offsets`: byte_count u64, modules {offset, length} u32 pairs, entry u32, ... */
const OFFSETS_BYTES = 32;
/** One table entry: six {offset, length} u32 pairs, then four u8 fields. */
const MODULE_BYTES = 52;

/**
 * Every embedded `.js` and `.mjs` module of the executable at `file`, by its path in
 * Bun's virtual filesystem (`/$bunfs/root/<name>`), in table order.
 */
export function cliModules(file) {
  const buf = fs.readFileSync(file);
  const trailer = buf.lastIndexOf(TRAILER);
  if (trailer < 0) throw new Error(`${file}: no Bun module graph`);
  const offsets = trailer - OFFSETS_BYTES;
  const base = offsets - Number(buf.readBigUInt64LE(offsets));
  const tableOffset = buf.readUInt32LE(offsets + 8);
  const tableLength = buf.readUInt32LE(offsets + 12);
  if (base < 0 || tableLength % MODULE_BYTES !== 0) {
    throw new Error(`${file}: module table of ${tableLength} bytes does not fit`);
  }
  const slice = (at) =>
    buf.subarray(base + buf.readUInt32LE(at), base + buf.readUInt32LE(at) + buf.readUInt32LE(at + 4));
  const modules = new Map();
  for (let at = base + tableOffset; at < base + tableOffset + tableLength; at += MODULE_BYTES) {
    const name = slice(at).toString('utf8');
    if (/\.m?js$/.test(name)) modules.set(name, slice(at + 8).toString('utf8'));
  }
  if (modules.size === 0) throw new Error(`${file}: no JavaScript modules`);
  return modules;
}
