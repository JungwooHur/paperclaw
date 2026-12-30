# PaperClaw Specification

A personal Claude assistant accessible via WhatsApp, with persistent memory per conversation, scheduled tasks, and email integration.

---

## Table of Contents

1. [Architecture](#architecture)
2. [Configuration](#configuration)
3. [Memory System](#memory-system)
4. [Session Management](#session-management)
5. [Message Flow](#message-flow)
6. [Commands](#commands)
7. [Scheduled Tasks](#scheduled-tasks)
8. [MCP Servers](#mcp-servers)
9. [Deployment](#deployment)
10. [Security Considerations](#security-considerations)

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                        HOST (macOS)                                  │
│                   (Main Node.js Process)                             │
├─────────────────────────────────────────────────────────────────────┤
│                                                                      │
│  ┌──────────────┐                     ┌────────────────────┐        │
│  │  WhatsApp    │────────────────────▶│   SQLite Database  │        │
│  │  (baileys)   │◀────────────────────│   (messages.db)    │        │
│  └──────────────┘   store/send        └─────────┬──────────┘        │
│                                                  │                   │
│         ┌────────────────────────────────────────┘                   │
│         │                                                            │
│         ▼                                                            │
│  ┌──────────────────┐    ┌──────────────────┐    ┌───────────────┐  │
│  │  Message Loop    │    │  Scheduler Loop  │    │  IPC Watcher  │  │
│  │  (polls SQLite)  │    │  (checks tasks)  │    │  (file-based) │  │
│  └────────┬─────────┘    └────────┬─────────┘    └───────────────┘  │
│           │                       │                                  │
│           └───────────┬───────────┘                                  │
│                       │ spawns container                             │
│                       ▼                                              │
├─────────────────────────────────────────────────────────────────────┤
│                     CONTAINER (Linux VM)                              │
├─────────────────────────────────────────────────────────────────────┤
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │                    AGENT RUNNER                               │   │
│  │                                                                │   │
│  │  Working directory: /workspace/group (mounted from host)       │   │
│  │  Volume mounts:                                                │   │
│  │    • groups/{name}/ → /workspace/group                         │   │
│  │    • groups/global/ → /workspace/global/ (non-main only)        │   │
│  │    • data/sessions/{group}/.claude/ → /home/node/.claude/      │   │
│  │    • Additional dirs → /workspace/extra/*                      │   │
│  │                                                                │   │
│  │  Tools (all groups):                                           │   │
│  │    • Bash (safe - sandboxed in container!)                     │   │
│  │    • Read, Write, Edit, Glob, Grep (file operations)           │   │
│  │    • WebSearch, WebFetch (internet access)                     │   │
│  │    • agent-browser (browser automation)                        │   │
│  │    • mcp__paperclaw__* (scheduler tools via IPC)                │   │
│  │                                                                │   │
│  └──────────────────────────────────────────────────────────────┘   │
│                                                                      │
└──────────────────────────────────────────────────────────────────────┘
```

### Technology Stack

| Component | Technology | Purpose |
|-----------|------------|---------|
| WhatsApp Connection | Node.js (@whiskeysockets/baileys) | Connect to WhatsApp, send/receive messages |
| Message Storage | SQLite (better-sqlite3) | Store messages for polling |
| Container Runtime | Containers (Linux VMs) | Isolated environments for agent execution |
| Agent | @anthropic-ai/claude-agent-sdk (0.2.29) | Run Claude with tools and MCP servers |
| Browser Automation | agent-browser + Chromium | Web interaction and screenshots |
| Runtime | Node.js 20+ | Host process for routing and scheduling |

---

The repository layout and the runtime directories are in [.claude/skills/structure/SKILL.md](../.claude/skills/structure/SKILL.md).

---

## Configuration

Configuration constants are in `src/config.ts`:

```typescript
import path from 'path';

export const ASSISTANT_NAME = process.env.ASSISTANT_NAME || 'Andy';
export const POLL_INTERVAL = 2000;
export const SCHEDULER_POLL_INTERVAL = 60000;

// Paths are absolute (required for container mounts)
const PROJECT_ROOT = process.cwd();
export const STORE_DIR = path.resolve(PROJECT_ROOT, 'store');
export const GROUPS_DIR = path.resolve(PROJECT_ROOT, 'groups');
export const DATA_DIR = path.resolve(PROJECT_ROOT, 'data');

// Container configuration
export const CONTAINER_IMAGE = process.env.CONTAINER_IMAGE || 'paperclaw-agent:latest';
export const CONTAINER_TIMEOUT = parseInt(process.env.CONTAINER_TIMEOUT || '1800000', 10); // 30min default
export const IPC_POLL_INTERVAL = 1000;
export const IDLE_TIMEOUT = parseInt(process.env.IDLE_TIMEOUT || '1800000', 10); // 30min — keep container alive after last result
export const MAX_CONCURRENT_CONTAINERS = Math.max(1, parseInt(process.env.MAX_CONCURRENT_CONTAINERS || '5', 10) || 5);

export const TRIGGER_PATTERN = new RegExp(`^@${ASSISTANT_NAME}\\b`, 'i');
```

**Note:** Paths must be absolute for container volume mounts to work correctly.

### Container Configuration

Groups can have additional directories mounted via `containerConfig` in the SQLite `registered_groups` table (stored as JSON in the `container_config` column). Example registration:

```typescript
registerGroup("1234567890@g.us", {
  name: "Dev Team",
  folder: "dev-team",
  trigger: "@Andy",
  added_at: new Date().toISOString(),
  containerConfig: {
    additionalMounts: [
      {
        hostPath: "~/projects/webapp",
        containerPath: "webapp",
        readonly: false,
      },
    ],
    timeout: 600000,
  },
});
```

Additional mounts appear at `/workspace/extra/{containerPath}` inside the container.

**Mount syntax note:** Read-write mounts use `-v host:container`, but readonly mounts require `--mount "type=bind,source=...,target=...,readonly"` (the `:ro` suffix may not work on all runtimes).

### Claude Authentication

Configure authentication in a `.env` file in the project root. Two options:

**Option 1: Claude Subscription (OAuth token)**
```bash
CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-...
```
Generate it with `claude setup-token` and pick the account in the browser. Do not copy the access token out of `~/.claude/.credentials.json`: that one is short-lived and refreshed by the CLI, so a copy stops working within hours.

**Option 2: Pay-per-use API Key**
```bash
ANTHROPIC_API_KEY=sk-ant-api03-...
```

The host re-reads a fixed allowlist from `.env` on every spawn (`readSecrets()` in `src/container-runner.ts`: the two auth variables, `NOTION_TOKEN`, `NOTION_RESEARCH_DB`, `OUTPUT_LANGUAGE`) and passes it to the agent runner inside the JSON on stdin, so nothing is written to disk or mounted, and other `.env` variables are not exposed to the agent. Because it is read per spawn, a new token takes effect on the next container without a restart. See [SECURITY.md](SECURITY.md) for how the auth variables are kept from the agent's own subprocesses.

**Model.** The container is started with `ANTHROPIC_MODEL` set to `AGENT_MODEL` (`.env`, default `claude-sonnet-5-5`), and the `sonnet`/`opus`/`haiku` aliases are remapped to the same family. Without that, the CLI bundled with the agent SDK uses the default model it shipped with, which an account may not be able to use.

### Changing the Assistant Name

Set the `ASSISTANT_NAME` environment variable:

```bash
ASSISTANT_NAME=Bot npm start
```

Or edit the default in `src/config.ts`. This changes:
- The trigger pattern (messages must start with `@YourName`)
- The response prefix (`YourName:` added automatically)

### Placeholder Values in launchd

Files with `{{PLACEHOLDER}}` values need to be configured:
- `{{PROJECT_ROOT}}` - Absolute path to your paperclaw installation
- `{{NODE_PATH}}` - Path to node binary (detected via `which node`)
- `{{HOME}}` - User's home directory

---

## Memory System

PaperClaw uses a hierarchical memory system based on CLAUDE.md files.

### Memory Hierarchy

| Level | Location | Read By | Written By | Purpose |
|-------|----------|---------|------------|---------|
| **Global** | `groups/global/CLAUDE.md` | All groups | Main only | Preferences, facts, context shared across all conversations |
| **Group** | `groups/{name}/CLAUDE.md` | That group | That group | Group-specific context, conversation memory |
| **Files** | `groups/{name}/*.md` | That group | That group | Notes, research, documents created during conversation |

### How Memory Works

1. **Agent Context Loading**
   - Agent runs with `cwd` set to `groups/{group-name}/`
   - Claude Agent SDK with `settingSources: ['project']` automatically loads:
     - `../CLAUDE.md` (parent directory = global memory)
     - `./CLAUDE.md` (current directory = group memory)

2. **Writing Memory**
   - When user says "remember this", agent writes to `./CLAUDE.md`
   - When user says "remember this globally" (main channel only), agent writes to `../CLAUDE.md`
   - Agent can create files like `notes.md`, `research.md` in the group folder

3. **Main Channel Privileges**
   - Only the "main" group (self-chat) can write to global memory
   - Main can manage registered groups and schedule tasks for any group
   - Main can configure additional directory mounts for any group
   - All groups have Bash access (safe because it runs inside container)

---

## Session Management

Sessions enable conversation continuity - Claude remembers what you talked about.

### How Sessions Work

1. Each group has a session ID stored in SQLite (`sessions` table, keyed by `group_folder`)
2. Session ID is passed to Claude Agent SDK's `resume` option
3. Claude continues the conversation with full context
4. Session transcripts are stored as JSONL files in `data/sessions/{group}/.claude/`
5. A message container's error exit drops the group's session, so the next message starts a new one: a session the CLI cannot resume would otherwise fail every run. A run whose container never started (`runContainerAgent` threw, on a full disk say) is no error exit: it keeps the session, and its retry resumes it. Two error exits keep it too, and the run after them resumes it: one after a usage-limit refusal, and one that puts back an input an error result's turn took and gives nothing up ([Usage Limits](#usage-limits)), since the CLI exits 1 after an error result once its input closes, which says nothing about the session. Any other error exit drops it, one after such an input was given up included.

### Per-Group Copies: Settings and Runner

Each group gets two copies under `data/sessions/{group}/` the first time its container starts, and they are kept differently.

**`.claude/settings.json` is seeded once** and never refreshed. A change to the settings defaults in `src/container-runner.ts` therefore reaches new groups only. To apply one to an existing group, delete that group's `settings.json` and it is recreated on the next run. A setting that must reach every group is passed with `-e` on the container command instead, as the model pin is. The runner is no home for one either: a group whose runner copy was edited keeps that copy (below), while `-e` reaches every group.

**`agent-runner-src/` follows the bundled runner unless the group edited it.** The container compiles this copy, mounted writable at `/app/src`, not `container/agent-runner/src/`, so an agent can change its own runner without touching other groups. The bundle is the runner the host's own build staged: `npm run build` copies `container/agent-runner/src/` to `dist/agent-runner-src/` (`src/stage-runner.ts`), and a host running from `dist/` refreshes groups from that copy as it was when the host started (below). `npm run dev` runs the sources and refreshes from the checkout. Beside the copy, outside the mount, `agent-runner-src.seed.json` records a content hash of the copy as it was installed, taken from the copy and not the bundle, so a bundle that changes during the copy cannot make an unedited copy look edited. The hash covers the sorted relative paths and their contents, so mtimes and readdir order do not change it. At every container start, `src/runner-seed.ts` compares the copy with the bundle and the marker:

| The copy | What happens |
|----------|--------------|
| is missing or empty | the bundle is copied in and the marker written. An empty directory is what the container runtime leaves after mounting a copy that did not exist |
| equals the bundle | kept; a missing or stale marker is rewritten (this adopts a copy seeded before markers existed). The host also adopts every unmarked copy equal to the bundle when it starts, so a copy is not left unmarked until its group's next container start, which may come after the next runner change |
| equals the marker, and the bundle changed | replaced by the bundle, marker updated, logged at info with the group and both short hashes |
| differs from the marker | kept, since it was edited in place. A WARN names the group whenever the bundle has changed since seeding |
| differs from the bundle and has no marker | kept with a WARN, like an edited copy, because an old seed cannot be told from an edit |

The replaced copy is removed after the swap, so there is no older copy to fall back to. A replacement is copied into a sibling directory and swapped in by rename, so a failure never leaves a half-copied tree. A replaced copy that cannot be removed afterwards (a directory made read-only inside the container, say) is left beside the copy with a WARN naming its path, for the owner to remove by hand; it never blocks a later refresh. A failure to hash, copy or swap is logged as an error, and the container starts with the copy as it is.

A runner change therefore takes effect like a host change: with the restart. The build the restart runs (`ExecStartPre=`) stages it, and a host running from `dist/` copies the staged runner to `data/runner-bundle/` when it starts and refreshes groups only from that copy, at each unedited group's next container start. A `git pull`, or a build while the host runs (setup, `/update`, a recipe that builds before it rebuilds the image), reaches no group before the next restart. The copy is compared with the staged runner after it is taken and taken again if a build swapped it meanwhile, so it never holds half of two versions. When nothing is staged, or no whole copy can be taken, it is removed: each container start then logs a WARN and keeps the group's copy as it is, never falling back to the checkout or to an earlier host's copy.

The build stages the runner only after tsc succeeded, and a failed tsc writes nothing (`noEmitOnError`), so a failed tsc leaves the previous host and the previous runner in place together. Staging refuses a runner that does not parse (an unresolved merge conflict, say) and fails the build. That comes after tsc wrote the new host, so the new host then runs beside the previous runner. Either way, at startup a staged copy older than `container/agent-runner/src/` is named in a WARN, as a `dist/` older than `src/` is, and the cause is at the start of `logs/paperclaw.log`, where tsc and the staging step both print. The check is syntax only, because type-checking needs the runner's packages, which only the image has. The image compiles the runner at every container start, under `set -e`, so a runner that parses but does not compile is still staged, and after the restart every container of those groups exits at start. **Rebuild the image with `./container/build.sh` before the restart when a change touches `container/Dockerfile` or anything under `container/agent-runner/` outside `src/`** (`package.json` for a new package, `tsconfig.json`): the image bakes those in, and a runner that needs them fails the same way until it is rebuilt. `/update` does this.

**To take the bundled runner after an edit**, delete `data/sessions/{group}/agent-runner-src/`. The next start seeds it again, and the edits are lost. The WARN says the same.

---

## Message Flow

### Incoming Message Flow

```
1. User sends WhatsApp message
   │
   ▼
2. Baileys receives message via WhatsApp Web protocol
   │
   ▼
3. Message stored in SQLite (store/messages.db)
   │
   ▼
4. Message loop polls SQLite (every 2 seconds)
   │
   ▼
5. Router checks:
   ├── Is chat_jid in registered groups (SQLite)? → No: ignore
   └── Does message match trigger pattern? → No: store but don't process
   │
   ▼
6. Router catches up conversation:
   ├── Fetch all messages since last agent interaction
   ├── Format with timestamp and sender name
   └── Build prompt with full conversation context
   │
   ▼
7. Router invokes Claude Agent SDK:
   ├── cwd: groups/{group-name}/
   ├── prompt: conversation history + current message
   ├── resume: session_id (for continuity)
   └── mcpServers: paperclaw (scheduler)
   │
   ▼
8. Claude processes message:
   ├── Reads CLAUDE.md files for context
   └── Uses tools as needed (search, email, etc.)
   │
   ▼
9. Router prefixes response with assistant name and sends via WhatsApp
   │
   ▼
10. Router updates last agent timestamp and saves session ID
```

### Trigger Word Matching

Messages must start with the trigger pattern (default: `@Andy`):
- `@Andy what's the weather?` → ✅ Triggers Claude
- `@andy help me` → ✅ Triggers (case insensitive)
- `Hey @Andy` → ❌ Ignored (trigger not at start)
- `What's up?` → ❌ Ignored (no trigger)

### Conversation Catch-Up

When a triggered message arrives, the agent receives all messages since its last interaction in that chat. Each message is formatted with timestamp and sender name:

```
[Jan 31 2:32 PM] John: hey everyone, should we do pizza tonight?
[Jan 31 2:33 PM] Sarah: sounds good to me
[Jan 31 2:35 PM] John: @Andy what toppings do you recommend?
```

This allows the agent to understand the conversation context even if it wasn't mentioned in every message.

### Usage Limits

When the account behind the token runs out of quota, the CLI bundled with the agent SDK answers each request with a one-line refusal ("You've hit your 5-hour limit · resets …"). The agent runner passes that on as a successful result flagged `isError`, like any error result (below). `src/usage-limit.ts` recognises it by its text, on a flagged result only, and the host does not send it as a reply. Every refusal the CLI writes is flagged (the probe's refusal case), so an answer worded like one ("You've hit your Notion API rate limit, so I paused the upload") is an answer. A group running an edited runner copy that does not forward `isError` gets no refusal handling: its refusals go out as replies.

- The refused messages become pending again, and the group keeps its session, so a follow-up after the reset still has the earlier context.
- That session keeps the refused prompt too. Measured with the CLI the runner pins (`container/agent-runner/test/turn-attribution-probe.test.ts`): the request that resumes it after the reset carries the refused prompt and the copy sent again in one user message, with the refusal itself dropped, so the model reads the question twice. A delivery into that session therefore puts one short prefix before each message the refused turn took, `RESENT_PREFIX` in `src/router.ts`: `[Sent again: a usage limit stopped the earlier copy before any answer]`. The session and the ranges of those messages are kept in `router_state` (`usage_limit_refused_turn`) until a run ends with the cursor past them. Not marked: a message the window held that no turn took, a command sent bare (the CLI runs one only at the very start of a prompt), and anything once the group no longer keeps that session. A new session whose first turn was refused is never stored, so the next container starts another, with no copy in it.
- The window lives in `router_state` (`usage_limited_until`), so it survives a restart. While it is open, no container is started for messages or for scheduled runs; they wait.
- Held messages run two minutes after the reset, without a new message to trigger them, and follow the window when a scheduled run's refusal moves its reset. When the window closes, at the reset or on an answer, a group whose container is still running gets its held messages piped into that container, the way the message loop pipes a follow-up; only when it takes none does a new container start for them. A container already told to close (on idle, for a scheduled run waiting for it, or on a refusal) takes no pipe, from the message loop either, since it exits without reading new input; the messages wait for the group's next container. An answer releases the held messages only after it has settled its own prompt and let the container go idle, so they are neither settled by it nor piped into a container it closed. A container is not idle while its input dir holds a follow-up it has not read: a pipe can land while an answer is still being sent (another group's answer closing the window releases held messages then), and closing it for a waiting scheduled run would leave that follow-up to the run's container. It closes after the turn the follow-up starts. The message loop skips a group whose polled messages are already behind its cursor, because recovery piped them or a container took them at start-up between two polls. Queued for later instead, they would wait until the running container closed on idle, half an hour after its last answer.
- The group is told once per window when work will resume. A later refusal that moves the reset more than an hour past the announced time sends a corrected notice; one that moves it earlier sends none. After an answer closed the window (recorded, with the closed window's reset, in `usage_limit_closed`), a refusal within ten minutes is the retry a wrong close costs and reopens that window silently; a later one opens a new window and is announced, even while the announced reset is still ahead.
- A reset the text states, still ahead, sets the window, earlier or later than the one open. A reset the text does not state, or one already in the past, is a guess of an hour from now, and a guess never ends an open window sooner. The retry within ten minutes of a close counts the closed window as open, so a guess there reopens it to its reset instead of retrying the held work, refused again each time, every hour until then.
- An answer while the window is open closes it, and the held messages run at once instead of at the reset. Only a container already running can answer into an open window. If the close was wrong, the first held message is refused again and reopens the window without a second notice, as above.
- An answer is result text not flagged `isError`. The CLI ends a turn whose last message is an API error (a failed request, a broken stream, the refusal itself) as a `success` with `is_error: true` and the error as its text, and the runner forwards the flag on the output; the error messages the CLI makes all come from that one kind of message, so the flag covers every one.
- An error result that is not the refusal answers nothing. Its text is sent at once, as a reply is, and not filed as a Q&A. The host settles none of the inputs its `turn` names, so they stay open and the container's exit puts them back once and the queue retries them, like the input of a failed turn ([Turn Attribution](#turn-attribution), "At exit"). The user has seen the text, so that retry is for an error left unanswered, not one the user moved past: once a later input of the same container gets an answer that is no error result, the inputs the error results before it left open are given up, settled and never put back. Only the error results after the container's last such answer go back at exit. A turn no input started (a background agent's notification) answers no input and gives nothing up. The container is not closed for an error result: follow-ups keep piping in and are answered, background agents keep running, and an input still open goes back whenever the container exits, on idle after `IDLE_TIMEOUT` if nothing closes it sooner. With a background agent running, the CLI exits only after the agent, having run its notification's turn, with 0 (measured on CLI 2.1.337). When the retry's turn ends in an error result again, its text is sent too, and the exit gives the input up, as it gives up any input put back once. The exit that puts an error result's input back keeps the group's session; any other error exit drops it, one after that input was given up included ([How Sessions Work](#how-sessions-work)). An error result of a turn that took no prompt (the CLI's own turn for a background agent's notification), or one delivered after its run ended, is sent and changes nothing else. Without `turn` (attribution off) an error result is sent and settles the oldest open prompt, as before attribution. When attribution turns off mid-container, the inputs error results left open count as answered then: the oldest open prompt a later result settles is never one of them, and a later refusal holds only the inputs still open. `<Model> requires usage credits. Switch to another model to continue.` is such an error, not a window: waiting does not clear it.

Scheduled runs are deferred instead, and put nothing back after an error result; see [How Scheduling Works](#how-scheduling-works). Which messages a refusal puts back is exact when the group's runner reports `turn`: the refused ones and any other no turn answered, not one a turn answered after them ([Turn Attribution](#turn-attribution)); without it, only while each result answers one prompt (#114).

The refusal is worded by the CLI bundled with the agent SDK, not by the global `claude-code` the image also installs: the SDK spawns the native executable of its platform package (`@anthropic-ai/claude-agent-sdk-linux-x64/claude`), a Bun binary that embeds the CLI as JavaScript modules. It runs non-interactive under the SDK (its stdout is a pipe). `container/agent-runner/package.json` pins the SDK to one exact version, and `src/usage-limit-cli-sentences.json` lists every refusal that version can write, with its reset, read out of the binary's modules by `scripts/extract-usage-limit-sentences.ts`: the account's limits, its usage credits, and the org's or seat's settings that refuse them. The script reads the one builder the CLI calls for a request refused under those limits; the usage-credits error above comes from another and is not in the list. `src/usage-limit-cli.test.ts` checks the classifier against every one. The test fails for any pin the list was not read from, so an SDK bump stays red until `npx tsx scripts/extract-usage-limit-sentences.ts <claude>` reads the list again from the new binary; a reworded refusal then fails the classifier check instead of going out as a reply.

`API Error: Rate limit reached` is deliberately not treated as a usage limit. It is a 429 without the account's usage headers, a request-rate throttle rather than a quota window, and the hour's hold for an unknown reset would delay messages far longer than such a throttle. It is an error result like any other (above).

### Turn Attribution

The runner reports which inputs each result answered, and the host settles exactly those messages (#114).

- **Input ids.** An IPC input file may carry `ref` beside `type` and `text`. Its id is that `ref`, or its file name when it has none. The stdin prompt's id is `ContainerInput.promptRef`, or `stdin`. Files already waiting when a container starts are drained into its first prompt, and that prompt's ids are `[promptRef, ...files]`. The host makes each id the message-cursor range its input covers, `<from>|<to>`: `promptRef` for the prompt a container starts with, `ref` for each follow-up it pipes. A range names itself, so a file an earlier container left, and the next one drained at start-up, is still recognised, and the host registers it as a prompt of that container (below).
- **`turn`.** Every output the runner makes from an SDK result carries `turn: {inputs, internal?}`, a textless one (`result: null`) included: the ids of the inputs that result's turn took, its prompt first, then what was merged into it. `internal: true` marks a turn that took something the host never sent: a message the CLI queued itself, such as the notification that a background task finished: a background agent, which a team member is too (agent teams are on in every group's seeded `settings.json`), or a background shell call. A foreground task's notification (a shell call that runs past a few seconds, reported with `is_backgrounded: false` on its `system/task_started`) comes inside the turn that waits on it and starts none, so the runner counts only the notifications of tasks `system/task_started` or `system/task_updated` reported in the background. The CLI runs each such notification as a turn of its own, so every answer, the one that dispatched an agent and one to a follow-up sent while it runs included, reaches the host as its own output. A turn only the CLI started has `inputs: []`. The session-update marker written after a query and the runner's error outputs carry no `turn`, which tells a textless answer from the marker.
- **Closing text.** When the last API response in which the main agent called tools called only `send_message`, and every one of those calls succeeded, the runner writes that turn's result text wrapped in `<internal>`, any `<internal>` tags of its own taken out, and logs it once (`container/agent-runner/src/closing-text.ts`). Only messages with no `parent_tool_use_id` count; a subagent's are ignored. `formatOutbound` then keeps all of it out of the chat, on the message path and the scheduler's, while the host's log, `task_run_logs` and the answer check (`isAgentAnswer`, [Usage Limits](#usage-limits)) still read it. The CLI yields one response as several assistant messages sharing its `message.id`, and runs each call as soon as its block ends, so a call's result can come before a later call of the same response: the runner groups calls by that id, not by order. A response that also called another tool keeps the text as it is, since the model writes the text after seeing that tool's result. That text may be the only place a result or an open question is told, so the rule does not withhold it; the `send_message` result and the group instructions ask the model to send what is left and end with only `<internal>done</internal>`, and a model that recaps anyway sends a second copy. So does an input merged into the turn (its replay) or a task notification after the calls. So do an error result, a result with no `turn` (attribution off, when merged inputs go unseen), and text with nothing outside `<internal>` blocks. The CLI yields such a turn as the `send_message` `tool_use`, its `tool_result`, the text (a response of its own), then the result. A follow-up merged after the call reaches the model inside that `tool_result`, and its replay follows the `tool_result` in the stream.
- **How it is known.** A `result` names no input, so the runner starts the CLI with `--replay-user-messages`. Each push goes out under its own uuid and comes back once, as a replayed user message, when the CLI takes it, whether as a turn's prompt or merged into a running turn. The acknowledgements since the previous result belong to the next result. A follow-up sent while a tool runs is merged into that turn; one sent during the turn's last API call is the next turn's. The uuid must be fresh on every push, a retry included: the CLI acknowledges a uuid it has already seen at once, with the new text, but neither runs it nor sends it to the model, so a reused uuid is a false acknowledgement and the next result would claim an input nobody answered.
- **Slash commands.** A host prompt can start with `/`: when the newest message is a command, the router sends it bare (`src/router.ts`), and the CLI never acknowledges a skill or a local command that starts a turn under the uuid it was pushed with. It replays a skill expanded, and a local command's output, under uuids it makes itself; the command's output is also the result's text, so it goes to the chat as the reply (known limit: a bare `/cost` sends its cost report). An unknown command goes to the model as plain text, acknowledged like any input. The CLI takes one queued push per turn, oldest first, so the runner counts turn starts (`system/init`) to know which push each turn took, and a command is answered by the result of the turn that took it. A command sent while a tool runs is merged as plain text and acknowledged like any input; one sent during a turn's last API call runs as the next turn, whose result answers it. The runner keeps a copy of the router's pattern, and a test fails when the two differ. A turn the CLI starts itself can run ahead of a queued command: the notification of an agent that finished during the previous turn is queued first. That turn's start is first counted as the command's, but the turn replays nothing, which after a task notification (`system/task_notification`, counted by the runner) marks it as the notification's, or only what the CLI queued, a `<teammate-message>` block or the shutdown prompt it injects when its input closes with teammates up, never a command's expansion or output; either way the runner leaves the command to the turn after it. Known limit: a turn the CLI starts itself that replays anything else still takes the queued command, whose own turn then reports `inputs: []` with `internal`.
- **When it is missing or short.** Every turn replays something, the runner's push or a message the CLI made, except a rejected slash command and a background task notification's turn. So a success result after no replayed message at all, in a turn no slash command started and with no background task notification it can be, means replay is not working: the runner drops `turn` for the rest of that container and logs it once, so a missing `turn` means unknown, never "answered nothing". From the output the guard trips on, every output the runner writes carries `attribution: 'off'` instead, the session marker and error outputs included: a textless result has no `turn` either way, and only this field tells it from the marker. A group whose runner copy predates this writes no `turn` at all (see [Per-Group Copies Are Seeded Once](#per-group-copies-are-seeded-once)). A turn that fails before it acknowledges its prompt reports `inputs: []` although it took its input; one whose first response has no content at all is not such a turn: it ends as a textless success that names its input. A turn can also fail after its prompt was acknowledged: a scheduled run's turn that reaches the runner's `maxTurns` (`error_max_turns`). Its result reports `inputs: []` too, and no later result answers that input, because the CLI does not send it to the model again. It stays in the history once, where its turn left it. A message container's turn whose API stream breaks after a tool call, and again on the CLI's retry, does not fail: it ends as a success flagged `isError` with the API error as its text, which names its input; the host sends that text and leaves the input unanswered ([Usage Limits](#usage-limits)), so the exit puts it back. A later request carries it only the way it carries every earlier prompt, so a later turn answers only what it took, and a slash command that makes no API call answers only itself. When a query ends, the runner logs every input no result answered (`Input no result answered`): never acknowledged, acknowledged with no result after it, or `its turn failed`. A message container's exit puts them back (below). A scheduled run's are not put back: only a scheduled run has `maxTurns`, and the task scheduler reads no `turn`. A run that stops on the cap is logged like any other, and what it left undone waits for a later run of the task (for a paper batch, one the queue sweeper schedules).
- **How the host settles.** A message container's open prompts keep their ids, oldest first. An output with `turn`, with text or without, marks the prompts it names answered, and the answered ones at the front are settled: the end of the last is the cursor a usage-limit refusal puts back to. A refused turn's inputs stay unanswered, and so do an error result's ([Usage Limits](#usage-limits)). `inputs: []` settles nothing: a task notification's turn, or a failed turn. A file an earlier container left is a prompt of the container that drains it: before a container starts, the host reads the `ref` of each input file waiting for it, which the runner drains all into its first prompt, and registers each range as an open prompt, oldest first, ahead of the stdin prompt. The refusal rollback, the exit put-back and a full rollback after an error all start from the oldest of them. An id that is no open prompt settles nothing either, and is logged. The session marker carries no `turn` and settles nothing.
- **Without `turn`.** The first output with `attribution: 'off'` (the guard above), or the first result with text and no `turn` (a runner that predates attribution, or an edited group copy), puts the container on the old rule for the rest of its run: each result with text settles the oldest open prompt, whichever it answered (files drained at start-up settle with the stdin prompt they were pushed with), and a textless one settles nothing. Any other textless output without `turn` is the session marker and changes nothing.
- **At exit.** When a message container's results carried `turn` to the end, its exit puts back every prompt no result answered: one it took, whether its turn failed or never ended, and one whose input file it never drained. An input an error result's turn took is not among them once a later input got an answer that is no error result: it was given up then ([Usage Limits](#usage-limits)). The cursor goes back to the start of the oldest such prompt, the answered prompts after it stay answered (below), the input files after it that are still on disk are deleted, since their messages are pending again, and the queue retries. That holds after a clean exit and after an error, a reply already sent or not: a duplicate beats a silent loss. An undrained file is not left for the group's next container, which would start only on the user's next message: it is deleted, and the retry delivers its messages once. That includes a follow-up piped while the container winds down, after its run returned. A container left idle for `IDLE_TIMEOUT` after its last turn is closed: an output with `turn` starts that wait again like a result with text, a failed turn's textless result included, so a container whose last turn failed closes then, not at its hard timeout, and its input goes back then. The session marker carries no `turn` and does not start the wait. A prompt goes back once: what an exit put back is kept per group in `router_state` (`turn_put_back`), as `[from, to]`, from the start of the oldest prompt no result answered to the cursor the exit found. When the oldest prompt the next exit finds unanswered starts at `from`, the retry failed it the same way: the exit logs an error and gives up what went back, up to `to`. A message after `to` never went back, whether it was stored before the retry started and went in the same prompt, or came in a newer prompt no result answered, taken or still in its file: so the cursor goes back to `to`, or to the start of that newer prompt, instead, its files are deleted as above, and that range is kept. With no such message, the exit ends as below. A record an older process saved holds `from` alone, and gives up the whole prompt. An exit that leaves nothing unanswered forgets the group. When attribution was off (the runner said so, or a result with text came without `turn`), no result carried `turn`, or an output callback was still running when the run returned (it waits for them for `OUTPUT_SETTLE_TIMEOUT` only, so the outputs behind a stuck send are unread), the exit does what it did before: nothing after a clean exit; after an error, a full rollback, to the oldest file drained at start-up if there was one, unless a reply went out.
- **Answered ranges.** A put-back or a refusal moves the cursor back to the oldest prompt no turn answered, and keeps the answered prompts after it in `router_state` (`answered_ahead`, per group `[[from, to], ...]`). The message loop, recovery and a new container all read what is pending through one helper, `pendingMessages`, which leaves those ranges out: "m1 unanswered, m2 answered" runs only m1 again, and a turn that failed early in a long session reruns only its own input. A delivery moves the cursor past the newest message it reaches, answered or not. A run that ends without a refusal drops the ranges the cursor has passed; a refusal keeps them for the run after the reset.
- **A restart.** A restart stops the running containers. While a message container runs, `router_state` keeps the start of its oldest prompt no turn answered (`turn_open_from`), taken or still in its file, updated when a follow-up is piped and when prompts settle, with the answered prompts past it already in `answered_ahead`; its exit clears it. At start-up, once the old containers are stopped, the cursor goes back there, and an input file whose messages that makes pending is deleted, so the next container does not get them twice; a file behind the cursor stays for that container's start-up drain. A container that turned attribution off keeps none, so a restart puts nothing of it back, as before.
- **What remains.** A message stored late, with a timestamp inside an answered range, is left out like one behind the cursor. A scheduled run also drains a file an earlier container left into its first prompt, and reads no `turn`, so what it took there is not put back. A batch whose newest message is a slash command still goes as the command alone, as the router sends it (Slash commands, above): the cursor passes the messages before the command, which never reach the model. That holds for a put-back range that ends in a command too, so the question in "question, then `/command`" is not answered on the retry either. A command that went bare and goes back with a newer message is sent with it as plain text, and one piped while a turn runs can be merged into that turn as plain text. Splitting such a batch into two prompts, the command held until the turns before it ended, was tried and taken out: a failed turn that had taken two prompts never released the hold, so the group's next messages waited for the idle close, half an hour; and a held command could still drop a message stored in its second, drop commands that piled up behind it, or go as plain text. A fix has to deliver the command as a turn of its own without stalling anything newer behind a turn that may never settle. Tool calls made before a refusal or a failed turn run again with the retry.

`container/agent-runner/test/turn-attribution-probe.test.ts` checks these cases against a fixture recorded from the compiled runner, offline, with the CLI the runner pins, and the reused uuid against that CLI driven through the SDK directly, since the runner never reuses one. A background agent finishes while a follow-up's turn runs, and its notification's turn follows. Two more finish while a host turn runs, with a bare command queued behind each notification: the CLI runs the notification's turn first, then the command's. A turn runs the CLI's task list tools, and two turns each run a shell call long enough to be reported as a foreground task; each answers its own input. After the turn that fails on `maxTurns` and the one whose stream breaks, a follow-up answers with the history its request carried, which shows that turn's prompt once, where its turn left it. The one after `maxTurns` is piped into a scheduled run, which the host never does (`GroupQueue.sendMessage` refuses a task container): it is there only to show what the CLI sends after the cap. No case makes the CLI inject its shutdown prompt, so the probe reads that prompt out of the CLI's code, the modules its binary embeds, and the test checks the runner takes it for a team prompt. Two containers run the CLI through a wrapper that drops `--replay-user-messages`, so the guard trips there with no switch in the runner: in one, on the result of a turn that ran such a long shell call, whose notification excuses nothing; in the other, each output carries `attribution: 'off'`, from the textless result the guard trips on to a session marker and an error output. The fixture also records the tools the runner was offered, and the test pins that set ([container/README.md](../container/README.md), "Tools"). Two more containers measure what a usage-limit refusal leaves in the session ([Usage Limits](#usage-limits)): they sign in with a subscription token, since the CLI words a refusal only for one. A container's turn calls `send_message` and then ends with text, which the runner withholds; in its next turn a follow-up merged after the call keeps the text, and so does a shell call made in the same response in the turn after. The same two turns, with the CLI driven through the SDK directly and the runner's MCP server, record the order the CLI yields their messages in. It fails for any other SDK version, and for any runner source or probe other than the ones the fixture was recorded from (a hash of both). After a change to the runner or the probe, run `scripts/probe-turn-attribution.sh` again; after an SDK bump, rebuild the image first.

---

## Commands

### Commands Available in Any Group

| Command | Example | Effect |
|---------|---------|--------|
| `@Assistant [message]` | `@Andy what's the weather?` | Talk to Claude |

### Commands Available in Main Channel Only

| Command | Example | Effect |
|---------|---------|--------|
| `@Assistant add group "Name"` | `@Andy add group "Family Chat"` | Register a new group |
| `@Assistant remove group "Name"` | `@Andy remove group "Work Team"` | Unregister a group |
| `@Assistant list groups` | `@Andy list groups` | Show registered groups |
| `@Assistant remember [fact]` | `@Andy remember I prefer dark mode` | Add to global memory |

---

## Scheduled Tasks

PaperClaw has a built-in scheduler that runs tasks as full agents in their group's context.

### How Scheduling Works

1. **Group Context**: Tasks created in a group run with that group's working directory and memory
2. **Full Agent Capabilities**: Scheduled tasks have access to all tools (WebSearch, file operations, etc.)
3. **Optional Messaging**: Tasks can send messages to their group using the `send_message` tool, or complete silently. Each turn's text is sent too, less any `<internal>` block, unless the turn ended right after a `send_message` call ([Turn Attribution](#turn-attribution), "Closing text").
4. **Main Channel Privileges**: The main channel can schedule tasks for any group and view all tasks
5. **One Run per Due Time**: A task's `next_run` advances only when its run finishes, so every 60-second scheduler poll during a long run finds it due again. The queue skips a task that is already running or queued. A queued task is re-read when its turn comes, and does not run if it was paused or cancelled while it waited.
6. **Usage Limits**: A run refused by the usage limit sends nothing to the group. If no turn of it ended with an answer, its `next_run` moves to five minutes after the reset for that run only, and a `once` task stays `active` so that it runs then. A run that answered on one turn and was refused on another, in either order, is not run again, since that would send the answer twice: its run is logged as an error naming the limit, `next_run` follows the schedule, and a `once` task completes. What counts as an answer is defined under [Usage Limits](#usage-limits); an error result is not one. A scheduled run puts nothing back: an error result's text is sent to the group, and the run is not retried, so the task runs again at its next scheduled time. Output sent only through `send_message` is not seen, so a run that sent its work that way and was then refused still runs again in full. While a window is open, a due run starts no container: its `next_run` moves the same way, and its run log says the window was open. That time stands even if an answer closes the window sooner.
7. **Closing a Run**: A task container takes no piped messages (`src/group-queue.ts`), so a scheduled run gets ONE prompt. The runner writes a success marker when a query turn ends. On every success marker, with or without text (the SDK result for `error_max_turns` carries none), `task-scheduler.ts` writes the close sentinel `TASK_CLOSE_DELAY_MS` later, and the runner ends the CLI's input. The CLI exits only once no background agent of the run is running: each one that finishes starts a turn of its own from its notification, whose result reaches the scheduler like the first and is sent to the group with any `<internal>` block stripped (`formatOutbound`, as for a message reply; none of it when the turn ended right after a `send_message` call), and that turn can dispatch more. So a batch keeps the text of the turn that dispatches its agents, and of each notification turn, inside `<internal>` until the last agent it dispatched has reported, then sends one report through `send_message`, as that turn's last action. Measured on CLI 2.1.337: input closed 0.5 s after a turn that dispatched a background agent, and the CLI ran on until the agent finished 12 s later, ran its notification's turn, and exited 0; the probe's `task notification after its input closed` case holds it (`container/agent-runner/test/turn-attribution-probe.test.ts`). The SDK and the CLI each wait like this only up to `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS` after the last turn, 10 minutes by default; both read the variable. Past that the CLI stops the agents: each one's next tool call gets `The user doesn't want to take this action right now. STOP …`, and the agent reports it as a refused command and stops. The same happens to a message container closed on idle while an agent runs. `src/container-runner.ts` passes the variable as 0, no ceiling, with `-e` so every group gets it. An agent that never finishes then holds the container until the group's container timeout. Measured with a background agent running 150 s shell steps and input closed 10 s after the dispatch: on the default, the call at 602 s was refused; with 0, all six steps ran and the run exited 0 after its notification turn. So a batch ends its turn after dispatching and handles each agent's `<result>` in the turn that agent's notification starts. The runner gives the run `maxTurns: 50`. A run that was not closed would wait on IPC until the group's no-output timeout (5 h for the main group), and until the run exits the group's queue is blocked.

### Schedule Types

| Type | Value Format | Example |
|------|--------------|---------|
| `cron` | Cron expression | `0 9 * * 1` (Mondays at 9am) |
| `interval` | Milliseconds | `3600000` (every hour) |
| `once` | ISO timestamp | `2024-12-25T09:00:00Z` |

### Creating a Task

```
User: @Andy remind me every Monday at 9am to review the weekly metrics

Claude: [calls mcp__paperclaw__schedule_task]
        {
          "prompt": "Send a reminder to review weekly metrics. Be encouraging!",
          "schedule_type": "cron",
          "schedule_value": "0 9 * * 1"
        }

Claude: Done! I'll remind you every Monday at 9am.
```

### One-Time Tasks

```
User: @Andy at 5pm today, send me a summary of today's emails

Claude: [calls mcp__paperclaw__schedule_task]
        {
          "prompt": "Search for today's emails, summarize the important ones, and send the summary to the group.",
          "schedule_type": "once",
          "schedule_value": "2024-01-31T17:00:00Z"
        }
```

### Managing Tasks

From any group:
- `@Andy list my scheduled tasks` - View tasks for this group
- `@Andy pause task [id]` - Pause a task
- `@Andy resume task [id]` - Resume a paused task
- `@Andy cancel task [id]` - Delete a task

From main channel:
- `@Andy list all tasks` - View tasks from all groups
- `@Andy schedule task for "Family Chat": [prompt]` - Schedule for another group

---

## MCP Servers

### PaperClaw MCP (built-in)

The `paperclaw` MCP server is created dynamically per agent call with the current group's context.

**Available Tools:**
| Tool | Purpose |
|------|---------|
| `schedule_task` | Schedule a recurring or one-time task |
| `list_tasks` | Show tasks (group's tasks, or all if main) |
| `get_task` | Get task details and run history |
| `update_task` | Modify task prompt or schedule |
| `pause_task` | Pause a task |
| `resume_task` | Resume a paused task |
| `cancel_task` | Delete a task |
| `send_message` | Send a WhatsApp message to the group |

---

## Deployment

PaperClaw runs as a single macOS launchd service.

### Startup Sequence

When PaperClaw starts, it:
1. **Ensures container runtime is running** - Automatically starts it if needed; kills orphaned PaperClaw containers from previous runs
2. Initializes the SQLite database (migrates from JSON files if they exist)
3. Loads state from SQLite (registered groups, sessions, router state), puts each group's cursor back to the oldest prompt a stopped container left unanswered, and deletes the input files whose messages are pending again (see [Turn Attribution](#turn-attribution), "A restart")
4. Connects to WhatsApp (on `connection.open`):
   - Starts the scheduler loop
   - Starts the IPC watcher for container messages
   - Sets up the per-group queue with `processGroupMessages`
   - Recovers any unprocessed messages from before shutdown
   - Starts the message polling loop

### Service: com.paperclaw

**launchd/com.paperclaw.plist:**
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "...">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.paperclaw</string>
    <key>ProgramArguments</key>
    <array>
        <string>{{NODE_PATH}}</string>
        <string>{{PROJECT_ROOT}}/dist/index.js</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{{PROJECT_ROOT}}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>{{HOME}}/.local/bin:/usr/local/bin:/usr/bin:/bin</string>
        <key>HOME</key>
        <string>{{HOME}}</string>
        <key>ASSISTANT_NAME</key>
        <string>Andy</string>
    </dict>
    <key>StandardOutPath</key>
    <string>{{PROJECT_ROOT}}/logs/paperclaw.log</string>
    <key>StandardErrorPath</key>
    <string>{{PROJECT_ROOT}}/logs/paperclaw.error.log</string>
</dict>
</plist>
```

### Managing the Service

```bash
# Install service
cp launchd/com.paperclaw.plist ~/Library/LaunchAgents/

# Start service
launchctl load ~/Library/LaunchAgents/com.paperclaw.plist

# Stop service
launchctl unload ~/Library/LaunchAgents/com.paperclaw.plist

# Check status
launchctl list | grep paperclaw

# View logs
tail -f logs/paperclaw.log
```

---

## Security Considerations

### Container Isolation

All agents run inside containers (lightweight Linux VMs), providing:
- **Filesystem isolation**: Agents can only access mounted directories
- **Safe Bash access**: Commands run inside the container, not on your Mac
- **Network isolation**: Can be configured per-container if needed
- **Process isolation**: Container processes can't affect the host
- **Non-root user**: Container runs as unprivileged `node` user (uid 1000)

### Prompt Injection Risk

WhatsApp messages could contain malicious instructions attempting to manipulate Claude's behavior.

**Mitigations:**
- Container isolation limits blast radius
- Only registered groups are processed
- Trigger word required (reduces accidental processing)
- Agents can only access their group's mounted directories
- Main can configure additional directories per group
- Claude's built-in safety training

**Recommendations:**
- Only register trusted groups
- Review additional directory mounts carefully
- Review scheduled tasks periodically
- Monitor logs for unusual activity

### Credential Storage

| Credential | Storage Location | Notes |
|------------|------------------|-------|
| Claude CLI Auth | data/sessions/{group}/.claude/ | Per-group isolation, mounted to /home/node/.claude/ |
| WhatsApp Session | store/auth/ | Auto-created, persists ~20 days |

### File Permissions

The groups/ folder contains personal memory and should be protected:
```bash
chmod 700 groups/
```

---

## Troubleshooting

### Common Issues

| Issue | Cause | Solution |
|-------|-------|----------|
| No response to messages | Service not running | Check `launchctl list | grep paperclaw` |
| "Claude Code process exited with code 1" | Container runtime failed to start | Check logs; PaperClaw auto-starts container runtime but may fail |
| "Claude Code process exited with code 1" | Session mount path wrong | Ensure mount is to `/home/node/.claude/` not `/root/.claude/` |
| Session not continuing | Session ID not saved | Check SQLite: `sqlite3 store/messages.db "SELECT * FROM sessions"` |
| Session not continuing | Mount path mismatch | Container user is `node` with HOME=/home/node; sessions must be at `/home/node/.claude/` |
| "QR code expired" | WhatsApp session expired | Delete store/auth/ and restart |
| "No groups registered" | Haven't added groups | Use `@Andy add group "Name"` in main |

### Log Location

- `logs/paperclaw.log` - stdout
- `logs/paperclaw.error.log` - stderr

### Debug Mode

Run manually for verbose output:
```bash
npm run dev
# or
node dist/index.js
```
