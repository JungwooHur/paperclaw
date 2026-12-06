# Agent container

`./container/build.sh` builds the agent image from `container/Dockerfile`.

## Build cache

The container buildkit caches the build context aggressively. `--no-cache` alone does NOT invalidate COPY steps — the builder's volume retains stale files. To force a truly clean rebuild, prune the builder then re-run `./container/build.sh`.

## Bash hook

The runner's PreToolUse hook (`container/agent-runner/src/bash-hook.ts`) puts
`unset ANTHROPIC_API_KEY CLAUDE_CODE_OAUTH_TOKEN 2>/dev/null; ` before every
Bash command, so the agent's commands cannot read the SDK's auth token
(docs/SECURITY.md). The command follows on the same line, last: the CLI reads
the exit status by the first word of the last command, so `grep`, `rg`,
`find`, `diff`, `test` and `[` exiting 1 stay no error.

The hook adds nothing else because the CLI bundled with the pinned SDK (CLI
2.1.337) passes a command to bash as written, with `/dev/null` for its stdin.
`container/agent-runner/test/bash-hook.test.ts` runs Bash calls through that
CLI against a fake Messages API, with and without the hook, and fails once a
command, piped or not, stops running as written. An older CLI rewrote piped
commands and erased every `$VAR` in them, which showed as the agent reporting
an empty `NOTION_TOKEN` while `env` showed it set.

## Tools

The runner offers the agent the built-in tools in `OFFERED_TOOLS`
(`container/agent-runner/src/index.ts`, passed as the SDK's `tools`) and every
MCP tool, and logs the set it was offered at each query's first turn
(`Tools offered:`). A tool the CLI adds, or a server-side flag turns on
(`PushNotification` and `DesignSync` on CLI 2.1.337), is not offered until it
is listed there. These stay out:

- `Monitor` runs a shell command the Bash hook never sees, so the command can
  read the auth token. `Workflow` runs scripts whose agents and shells no
  probe covers.
- `CronCreate`, `CronDelete`, `CronList` and `ScheduleWakeup` schedule
  prompts the CLI fires later as turns that replay nothing, which trips the
  replay guard (docs/SPEC.md, "Turn Attribution"), and the schedules die with
  the container. `RemoteTrigger` runs agents on claude.ai under the owner's
  account. The bot schedules through `mcp__paperclaw__schedule_task`.
- `EnterWorktree` and `ExitWorktree` run git, and with it any git hook,
  outside the Bash hook. `ListAgents`, `PushNotification`, `DesignSync` and
  `ReportFindings` reach outside the chat or serve a terminal UI the bot has
  none of.

The task list tools (`TaskCreate`, `TaskGet`, `TaskList`, `TaskUpdate`) run
no shell, and the probe's `task list tools` case shows their turn attributed.
CLI 2.1.337 has no `TaskOutput`, `TodoWrite`, `TeamCreate` or `TeamDelete`:
the agent reads a background agent's result from the `<result>` of the
notification that starts its next turn.

`container/agent-runner/test/turn-attribution-probe.test.ts` pins the set
the probe was offered, so an SDK bump that renames or drops a listed tool
fails there until `OFFERED_TOOLS` follows it.

## NotebookLM wrapper

Multiple paper requests are meant to run as **parallel background subagents** (the
dispatcher pattern in `groups/main/CLAUDE.md`) — the user sends N papers and must
**never** have to serialize them by hand. The catch: every subagent drives ONE
shared NotebookLM browser profile (`~/.notebooklm`), and Chrome can't be driven by
two processes at once — concurrent `notebooklm ask` calls would collide and yield
summarized/stub sections. So **`container/bin/notebooklm` is a `flock` wrapper**
installed over the real CLI in the Dockerfile: it serializes every NotebookLM call
system-wide, so parallel subagents QUEUE their asks instead of conflicting, while
the rest of each paper's pipeline (figures, tables, Notion upload) still runs in
parallel. **Do NOT advise sending papers one at a time — serialization is the
wrapper's job.** A wrapper change requires a container rebuild to take effect.
Sections dropped, duplicated or reordered by the upload are a different failure
([page audit](../groups/main/research-papers/README.md#page-audit)); don't conflate
the two.

**Serialization does not isolate the context.** The lock covers one command, not a
subagent's sequence of commands, and every call shares
`~/.notebooklm/profiles/default/context.json`: the notebook `use` picked, and the
conversation the last `ask` left. `ask -n X` resumes that cached conversation
whenever X is the cached notebook, so after another subagent's ask an answer comes
from the wrong paper's sources, and a command without `-n` adds a source to an
older paper's notebook. The wrapper therefore deletes that file (and the legacy
`~/.notebooklm/context.json`) under the lock before every call.

It refuses with exit 2 `use`, every `profile` command but `list`, the root options
`-p`/`--profile`/`--storage`, and a non-empty
`NOTEBOOKLM_PROFILE`/`NOTEBOOKLM_HOME`/`NOTEBOOKLM_AUTH_JSON`, so every command must
carry `--notebook <id>`: one without it fails with
"No notebook specified. Use 'notebooklm use <id>' ...",
a hint the wrapper refuses. It refuses the android
backend too (a root `--backend` or a non-empty `NOTEBOOKLM_BACKEND` other than
`web`): that backend signs in with `master_token.json`, a second credential beside
`storage_state.json`. It also refuses every call while `~/.notebooklm/config.json`
names a `default_profile` other than `default`: a `profile switch` on the host would
move every container call to another jar, and to a context the wrapper does not
clear.

**A private profile is not a way out:** it needs a copy of `storage_state.json`, the
two jars' cookies rotate independently, and only the one rotated last stays valid.
When a subagent uses one, the shared jar is signed out and every later resume fails
on auth (`CSRF token not found in HTML` on 0.8.1). `tests/test_notebooklm_wrapper.py`
covers the wrapper.
