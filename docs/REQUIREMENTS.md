# PaperClaw Requirements

Original requirements and design decisions from the project creator.

---

## Why This Exists

This is a lightweight, secure alternative to OpenClaw (formerly ClawBot). That project became a monstrosity - 4-5 different processes running different gateways, endless configuration files, endless integrations. It's a security nightmare where agents don't run in isolated processes; there's all kinds of leaky workarounds trying to prevent them from accessing parts of the system they shouldn't. It's impossible for anyone to realistically understand the whole codebase. When you run it you're kind of just yoloing it.

PaperClaw gives you the core functionality without that mess.

---

## Philosophy

### Small Enough to Understand

The entire codebase should be something you can read and understand. One Node.js process. A handful of source files. No microservices, no message queues, no abstraction layers.

### Security Through True Isolation

Instead of application-level permission systems trying to prevent agents from accessing things, agents run in actual Linux containers. The isolation is at the OS level. Agents can only see what's explicitly mounted. Bash access is safe because commands run inside the container, not on your Mac.

### Built for One User

This isn't a framework or a platform. It's working software for my specific needs. I use WhatsApp and Email, so it supports WhatsApp and Email. I don't use Telegram, so it doesn't support Telegram. I add the integrations I actually want, not every possible integration.

### Customization = Code Changes

No configuration sprawl. If you want different behavior, modify the code. The codebase is small enough that this is safe and practical. Very minimal things like the trigger word are in config. Everything else - just change the code to do what you want.

### AI-Native Development

I don't need an installation wizard - Claude Code guides the setup. I don't need a monitoring dashboard - I ask Claude Code what's happening. I don't need elaborate logging UIs - I ask Claude to read the logs. I don't need debugging tools - I describe the problem and Claude fixes it.

The codebase assumes you have an AI collaborator. It doesn't need to be excessively self-documenting or self-debugging because Claude is always there.

### Skills Over Features

When people contribute, they shouldn't add "Telegram support alongside WhatsApp." They should contribute a skill like `/add-telegram` that transforms the codebase. Users fork the repo, run skills to customize, and end up with clean code that does exactly what they need - not a bloated system trying to support everyone's use case simultaneously.

---

## RFS (Request for Skills)

Skills we'd love contributors to build:

### Communication Channels
Skills to add or switch to different messaging platforms:
- `/add-telegram` - Add Telegram as an input channel
- `/add-slack` - Add Slack as an input channel
- `/add-discord` - Add Discord as an input channel
- `/add-sms` - Add SMS via Twilio or similar
- `/convert-to-telegram` - Replace WhatsApp with Telegram entirely

### Container Runtime
The project uses Docker by default (cross-platform). For macOS users who prefer Apple Container:
- `/convert-to-apple-container` - Switch from Docker to Apple Container (macOS-only)

### Platform Support
- `/setup-linux` - Make the full setup work on Linux (depends on Docker conversion)
- `/setup-windows` - Windows support via WSL2 + Docker

---

## Vision

A personal Claude assistant accessible via WhatsApp, with minimal custom code.

**Core components:**
- **Claude Agent SDK** as the core agent
- **Containers** for isolated agent execution (Linux VMs)
- **WhatsApp** as the primary I/O channel
- **Persistent memory** per conversation and globally
- **Scheduled tasks** that run Claude and can message back
- **Web access** for search and browsing
- **Browser automation** via agent-browser

**Implementation approach:**
- Use existing tools (WhatsApp connector, Claude Agent SDK, MCP servers)
- Minimal glue code
- File-based systems where possible (CLAUDE.md for memory, folders for groups)

---

## Architecture Decisions

### Message Routing
- A router listens to WhatsApp and routes messages based on configuration
- Only messages from registered groups are processed
- Trigger: `@Andy` prefix (case insensitive), configurable via `ASSISTANT_NAME` env var
- Unregistered groups are ignored completely

### Memory System
- **Per-group memory**: Each group has a folder with its own `CLAUDE.md`
- **Global memory**: Root `CLAUDE.md` is read by all groups, but only writable from "main" (self-chat)
- **Files**: Groups can create/read files in their folder and reference them
- Agent runs in the group's folder, automatically inherits both CLAUDE.md files

### Session Management
- Each group maintains a conversation session (via Claude Agent SDK)
- Sessions auto-compact when context gets too long, preserving critical information

### Container Isolation
- All agents run inside containers (lightweight Linux VMs)
- Each agent invocation spawns a container with mounted directories
- Containers provide filesystem isolation - agents can only see mounted paths
- Bash access is safe because commands run inside the container, not on the host
- Browser automation via agent-browser with Chromium in the container

### Scheduled Tasks
- Users can ask Claude to schedule recurring or one-time tasks from any group
- Tasks run as full agents in the context of the group that created them
- Tasks have access to all tools including Bash (safe in container)
- Tasks can optionally send messages to their group via `send_message` tool, or complete silently
- Task runs are logged to the database with duration and result
- Schedule types: cron expressions, intervals (ms), or one-time (ISO timestamp)
- From main: can schedule tasks for any group, view/manage all tasks
- From other groups: can only manage that group's tasks

### Group Management
- New groups are added explicitly via the main channel
- Groups are registered in SQLite (via the main channel or IPC `register_group` command)
- Each group gets a dedicated folder under `groups/`
- Groups can have additional directories mounted via `containerConfig`

### Main Channel Privileges
- Main channel is the admin/control group (typically self-chat)
- Can write to global memory (`groups/CLAUDE.md`)
- Can schedule tasks for any group
- Can view and manage tasks from all groups
- Can configure additional directory mounts for any group

---

### Guided Reading (descent records)

Decided while building the reading loop; kept here because none of it can be
read off the code.

- **The record lives on the paper page, not in a file.** The skill that drives
  the reading writes an HTML file by default. A container's filesystem does not
  survive the run, so a record written there is gone by the next question — and
  the page is the thing the reader already returns to. The skill's own
  precedence rule hands this choice to the project.
- **It sits after the injected bibliography.** That placement is the whole
  reason it is cheap: every healer works on the body, which by definition ends
  where the reference list begins, so none of them scan the record. Gated by
  `tests/test_descent.py::TestTheRecordIsOutsideTheBody` — if it ever stopped
  holding, healers would rewrite the reader's own sentences on a timer.
- **Structure is owned by the state, text by the page.** A restatement edited in
  Notion wins over the stored one. The record exists to hold the reader's
  sentences, so overwriting them would defeat it. Sections are matched by their
  thesis, not by a hidden id, because the thesis is the one thing a reader has no
  reason to retype.
- **A write puts the new record on the page before it removes the old one.** It
  appends the new blocks and then archives the old record, so an append that
  fails or is refused leaves the reader's sentences on the page, and an append
  that landed without an answer leaves two copies, which the next write makes
  one. Gated by `tests/test_descent.py::TestWritingTheRecord`. A record of more
  than 100 blocks goes up in more than one request, and a first record cut
  between them leaves blocks no later write finds: a record is found by its
  state block, which is written last.
- **The state bounds the depth.** It is stored in one block, as spans of at
  most 2,000 UTF-16 units each, and Notion takes at most 100 spans in a block,
  so a state past about 200,000 units is refused.
- **Discovery is separated from repair.** Mismatches between translation and
  source are recorded, never corrected. The reader is editing the page while the
  loop runs, and rewriting the body mid-session moves the ground under a layer
  just explained.
- **The teaching skill stays outside this public repository.** Only the field
  labels of its layer format are declared here (`layer_format.py`), because the
  build has to be able to check them. The skill is installed from a directory
  named by `EXTRA_SKILLS_DIRS` and is invoked by slash command only — verified:
  invoking it by name in prose does not load it, and the model answers in its own
  way instead.

### Citation linking

- **The numbered path renumbers on purpose; nothing else may move.** A
  translation routinely renumbers its citations, so `[1]` on the page and `[1]`
  in the reference list can be different works. Rewriting each marker to the
  source's number is the repair, not a side effect — it is the whole reason the
  alignment exists. What must never change is the prose around it, and a
  citation must still be a citation.

  (An earlier note here claimed this pass "never rewrites" and that all three
  paths refused any character change. That was simply wrong about the numbered
  path, and enforcing it would have refused the pass's own purpose. The two
  key-based paths — author-year and label — do only link, because a name is not
  a number and there is nothing to renumber.)
- **A citation's number is the label the paper prints, never the HTML id.**
  LaTeXML numbers `<li id="bib.bibN">` from the bibliography's internal order,
  which need not be the order the paper cites by: `bib.bib15` can be `[1]`. The
  id survives only to resolve the source's own anchors.
- **A citation may arrive as a LaTeX key.** The translation source is
  NotebookLM's indexed text, which leaves `\cite{key}` unresolved, so the body
  can read `[ author2024method, shortkey]` where the published HTML reads `[3, 7]`.
  Those are citations and are renumbered like any other.
- **Rebuilding the reference list orphans every link already in the body.** The
  pass therefore clears the markers it wrote before relinking. A link someone
  put on prose by hand is left alone.
- **A page may hold at most one reference list, and the heading decides.**
  Whether one already exists is answered from the heading text alone, never by
  parsing the entries. Recognising entries is the part that fails on an
  unfamiliar label style, and when it failed the tool appended a second list on
  every healer cycle. A guard that cannot be defeated by a parsing failure is
  worth more here than a better parser.
- **Partial is better than nothing.** Where a block cannot carry links for all
  of its citations, or a section's numbering cannot be verified, the provable
  part is linked and the rest is left as plain text. A citation pointing at the
  wrong paper is worse than one pointing nowhere.

### Page structure

- **Headings are the structure.** The audit groups sections by them, the
  duplicate healer keys on them, the citation alignment splits on them. A page
  without them has no sections at all, so every one of those checks silently
  does nothing — which makes "no headings" the single most expensive state a
  page can be in, and worth telling apart from the normal one.
- **A repair that reveals structure runs first, and the page is audited again.**
  The audit that ran before it could not have reported what it had no sections
  to see.

### Healers

- **Every repair must be idempotent.** Running it twice has to equal running it
  once. A repair that reports a change it did not make rewrites the same block
  on every cycle; the content never moves, so nothing looks wrong, while the
  page's last-edited time keeps it inside the healer's window and every other
  healer keeps re-running on it. One page did this for weeks.
- **"It matched" is not "I changed it".** A detector that matches bare words
  fires on prose that merely names the thing — a paper listing its training data
  writes `arXiv.org` in a sentence. Only a comparison of the content before and
  after can answer whether anything happened.

### What may be written onto a paper page

- **A request is not a question.** The single writer every Q&A goes through
  decides this, not its callers. A guard at the one place everything passes is
  worth more than a rule that each caller is asked to remember.
- **A repair that edits body text inserts; it does not replace.** Where a repair
  must touch the words a reader is reading, the invariant is checkable — remove
  what was inserted and the original returns — and it is checked against the
  real text before each write, not assumed from the tests.
- **A source that cannot be aligned against is used only for what it proves.**
  A bibliography read from a publisher's page is enough to inject a list and
  link a numbering that is already the paper's own. It is not enough to correct
  a numbering, and nothing pretends otherwise.

### Terms

- **Layer** — one step down the chain of whys, closed by the reader restating it
  without the new words.
- **Frontier** — a branch that was offered and not yet taken. Stored when
  offered, not when chosen: a thread noticed once and never pulled is what
  otherwise gets lost.
- **Exit** — how a branch ended, and always one of three: *owned* (the reader
  already had it), *floor* (nothing underneath), *boundary* (the next layer
  leaves the paper's subject). Each is a complete answer, not a failure.
- **Finding** — a mismatch between what the page says and what the source says,
  recorded with the block it is about and left uncorrected.

## Integration Points

### WhatsApp
- Using baileys library for WhatsApp Web connection
- Messages stored in SQLite, polled by router
- QR code authentication during setup

### Scheduler
- Built-in scheduler runs on the host, spawns containers for task execution
- Custom `paperclaw` MCP server (inside container) provides scheduling tools
- Tools: `schedule_task`, `list_tasks`, `pause_task`, `resume_task`, `cancel_task`, `send_message`
- Tasks stored in SQLite with run history
- Scheduler loop checks for due tasks every minute
- Tasks execute Claude Agent SDK in containerized group context

### Web Access
- Built-in WebSearch and WebFetch tools
- Standard Claude Agent SDK capabilities

### Browser Automation
- agent-browser CLI with Chromium in container
- Snapshot-based interaction with element references (@e1, @e2, etc.)
- Screenshots, PDFs, video recording
- Authentication state persistence

---

## Setup & Customization

### Philosophy
- Minimal configuration files
- Setup and customization done via Claude Code
- Users clone the repo and run Claude Code to configure
- Each user gets a custom setup matching their exact needs

### Skills
- `/setup` - Install dependencies, authenticate WhatsApp, configure scheduler, start services
- `/customize` - General-purpose skill for adding capabilities (new channels like Telegram, new integrations, behavior changes)
- `/update` - Pull upstream changes, merge with customizations, run migrations

### Deployment
- Runs on local Mac via launchd
- Single Node.js process handles everything

---

## Personal Configuration (Reference)

These are the creator's settings, stored here for reference:

- **Trigger**: `@Andy` (case insensitive)
- **Response prefix**: `Andy:`
- **Persona**: Default Claude (no custom personality)
- **Main channel**: Self-chat (messaging yourself in WhatsApp)

---

## Project Name

**PaperClaw** - A reference to Clawdbot (now OpenClaw).
