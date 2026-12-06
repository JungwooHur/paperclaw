#!/usr/bin/env python3
"""Detect a STRANDED paper batch queue and re-dispatch it. Runs on the host from
paperclaw-qa-heal.service (systemd timer), like the other healers.

Why this exists
---------------
`papers_queue.json` is owned by an agent running INSIDE a container, and the
dispatcher pattern (groups/main/CLAUDE.md) has it fan out background subagents and
then *wait* for their task_notifications. That works in INTERACTIVE mode, where an
incoming WhatsApp message re-invokes the agent. A SCHEDULED task takes no
messages: task-scheduler closes the container's input after its first turn, and the
CLI exits once no background subagent is running, having run a turn for each one's
notification (docs/SPEC.md, "How Scheduling Works").

Observed twice, in two different ways:
  * a watchdog restart detached the batch's containers mid-run (fixed separately by
    the liveness heartbeat), and
  * a scheduled resume dispatched 3 subagents, said "now I'll wait for
    task_notification", ended its turn 147s in, and the container exited — leaving
    3 papers frozen `in_progress` and 10 `pending` for TWO DAYS with zero progress.

In both cases the queue is simply abandoned: nothing re-enters the loop, so a batch
stays dead until a human notices. Prose can't fix this — the agent did exactly what
it said it would; the RUNTIME killed it. So recovery has to be structural and live
outside the container, on the same timer as the other healers:

  * Detect  — a queue that still has pending/in_progress work but hasn't been
              touched for --stale-min minutes while NO agent container is running.
  * Repair  — reconcile the dead `in_progress` entries back to `pending` (their
              containers are gone) and schedule a resume task, which the scheduler
              runs in a fresh container.

The resume prompt it writes tells the agent to end each turn after dispatching and
to carry the batch on in the turn each subagent's notification starts (see
RESUME_PROMPT).

A third limit: one session cannot hold a whole batch.
A scheduled run is capped at 50 turns by the runner, and two resumes each stopped
there after about 10 papers with 3 subagents still in flight. So each resume gets a
session-sized chunk: BATCH_CHUNK papers, or fewer when NotebookLM's live budget
pays for fewer (budget_chunk), and none when it pays for none. The rest waits in
BACKLOG, a host-only file no agent prompt names, and the sweeper hands out the next
chunk once a queue drains:

  * Trim    — a stranded queue keeps its first chunk of pending papers; the rest
              go to the FRONT of the backlog, in order.
  * Refill  — no queue (or a drained one), a non-empty backlog, nothing running:
              the next chunk becomes a fresh queue and a resume is scheduled.

Never lose a paper: both files are written atomically, and a paper is written to
its destination before it is removed from its source. A crash between the two
writes can duplicate a paper, which the subagent's dedup check makes harmless; it
cannot drop one. The queue is the agent's file, so right before any write the sweep
runs `docker ps` again and compares the queue with its first read, and writes
nothing if either changed (see still_quiet): an agent that started during the
seconds-long NotebookLM probes writes the queue too.

Idempotent and cheap. It writes neither file while the queue is still being worked
or a container is up, and never schedules a second resume while one is already
scheduled or ran within the cooldown. It writes them in three cases only:

  * a stranded queue, no resume scheduled or recent: reconcile, trim, and schedule
    a resume;
  * a stranded queue with a resume already scheduled or recent: trim only, so the
    run that fires next still gets a session-sized queue;
  * no queue or a drained one, a non-empty backlog, no resume scheduled or recent:
    refill, and schedule a resume.

A resume that settles no paper backs off. The auth probe runs `notebooklm list`,
which still works while NotebookLM throttles its CHAT, so a throttled resume fails
in minutes, leaves its papers pending and messages the owner, and without a
backoff the next one would follow a cooldown later, all night. So each scheduled
resume is recorded in SWEEP_STATE, a host-only file like the backlog: the batch it
was handed and how many of its papers were settled then, `done` or `failed` for a
reason of their own (an env-failed paper is retried, so it settles nothing). When
the next stranded check finds the same batch with no more papers settled, the
quiet time since that resume doubles per resume in a row that got nowhere
(cooldown * 2**n, capped at BACKOFF_CAP_MIN). The check runs before the probe, so
a backing-off sweep never drives the browser. A new batch, a drained queue, or a missing or unreadable
state file counts from n=0, so the state can delay a resume but never block one.

  sweep_batch_queue.py [--dry-run] [--stale-min N] [--cooldown-min N]
"""
import argparse
import datetime
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
from typing import NamedTuple

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
QUEUE = os.path.join(HERE, "papers_queue.json")
# Papers waiting for a later session, {"papers": [...]}. Host-only: no agent prompt
# names it, so an agent that deletes the queue at the end of a batch cannot lose it.
BACKLOG = os.path.join(HERE, "papers_backlog.json")
# What the last scheduled resume was handed, so the next sweep can tell whether it
# got anywhere. Host-only, like the backlog: no agent prompt names it.
SWEEP_STATE = os.path.join(HERE, "papers_sweep_state.json")
DB = os.path.join(REPO, "store", "messages.db")

# The longest quiet time the backoff asks for. However long a throttle lasts, a
# resume is still tried twice a day, so the batch picks up within half a day of
# the throttle lifting.
BACKOFF_CAP_MIN = 12 * 60

# Papers per resume session. A scheduled run is capped at 50 turns by the runner
# (container/agent-runner/src/index.ts), and a paper costs the main agent about 5
# of them (dispatch, record, polls), so both resumes that ran out stopped after
# about 10 papers; 6 leaves room for retries and the summary. A scheduled run also
# emits nothing until its one turn ends, so the whole session must fit inside the
# group's 5 h no-output timeout: at 3 in parallel, 6 papers is two waves, well
# inside it. Raising the turn cap alone would only move the boundary to that kill.
BATCH_CHUNK = 6

# The queue lives at a different path inside the container.
QUEUE_IN_CONTAINER = "/workspace/group/research-papers/papers_queue.json"

RESUME_PROMPT = f"""[배치 자동 재개]

중단된 논문 배치를 이어서 처리한다. 큐: {QUEUE_IN_CONTAINER}
groups/main/CLAUDE.md의 "Paper Processing (Background Subagent Dispatcher)"를 따르되,
아래 **턴 규칙**이 그것보다 우선한다.

🚨 턴 규칙
이 세션은 예약 실행이라 메시지를 받지 않는 컨테이너다. 네 턴이 끝나면 곧 입력이
닫히지만, CLI는 백그라운드 subagent가 모두 끝날 때까지 기다리고, subagent 하나가
끝날 때마다 그 `<task-notification>`으로 네 턴을 새로 시작한다. 그러니:

- dispatch한 뒤에는 턴을 끝내라. 기다리거나 확인하려고 턴을 붙잡지 마라.
  subagent를 조회하는 도구는 없고, 필요도 없다. 출력 파일도 읽지 마라.
- 알림으로 시작된 턴에서 `<result>`의 마지막 줄 JSON을 읽어 `<task-id>`가 같은
  큐 항목에 반영하고, 즉시 다음 pending을 dispatch한 뒤 턴을 끝내라.
- 턴마다 네 텍스트는 사용자에게 전달된다(`<internal>` 안은 빼고). 마지막으로
  dispatch한 subagent가 보고할 때까지, subagent를 dispatch하는 이 첫 턴과 각 알림
  턴의 텍스트 전체를 `<internal>` 안에 넣어라.
- **큐가 완전히 빌 때까지(pending=0 이고 in_progress=0)** 이를 반복한 다음에만
  최종 요약 하나를 보내라(절차 5의 send_message, 그 턴의 텍스트도 `<internal>` 안에).

절차
1. 큐를 읽는다. 새로 논문을 추가(ingest)하지 말고 이미 있는 pending만 처리한다.
2. in_progress가 3개 미만이고 pending이 남아있는 동안: pending 하나를 in_progress로
   바꿔 큐에 저장하고 Task(subagent_type:"general-purpose", run_in_background:true)로
   subagent 1개를 dispatch한 뒤 반환된 agentId를 task_id로 큐에 기록한다.
3. subagent는 Subagent Prompt Template을 그대로 따른다 — **DEDUP CHECK 먼저**(이미
   Notion에 있으면 재번역 없이 done), NotebookLM 섹션별 전문 번역, 그림/표 주입,
   collect_papers.py --add-paper로 페이지 생성, verify_sections.py exit 0 확인.
4. 위 턴 규칙대로 알림마다 이어서 끝까지 진행한다.
5. 전부 끝나면 결과 요약을 send_message로 보내고 큐 파일을 삭제한다. 큐 파일 삭제는
   그대로 맞다 — 이 큐에는 한 세션 분량만 들어 있고, 나머지 논문은 호스트가 따로
   보관하다가 다음 세션에 자동으로 넘긴다. 큐의 "backlog_remaining" 값이 0보다 크면
   요약 끝에 "남은 N편은 이후 세션에서 자동으로 이어서 처리됩니다"라고 적어라.

🚨 환경성 실패는 논문 실패가 아니다 — 즉시 중단해라
NotebookLM 인증 만료("authentication expired", "run notebooklm login")나 rate limit을
만나면, 그건 그 논문의 문제가 아니라 **환경 문제**라서 남은 논문도 100% 똑같이 실패한다.
이때:
- 해당 논문을 failed로 기록하지 마라. **pending 그대로 두고 배치를 즉시 중단**해라.
  (실제로 인증이 만료된 상태에서 재개가 돌아 5편이 2분 만에 failed로 묻힌 적이 있다.)
- 남은 pending도 dispatch하지 말고, 사용자에게 "NotebookLM 인증 만료 — 호스트에서
  `notebooklm login` 필요"라고 알린 뒤 종료해라. 인증이 복구되면 자동으로 재개된다.

주의
- status가 "failed"인 항목은 건드리지 마라. 이미 Notion 페이지가 있어 dedup에 걸리며
  별도 재처리 대상이다.
- 토큰/시간이 부족해 남은 것을 이번에 못 끝내겠으면, 큐를 pending 상태로 정확히
  남겨두고 사용자에게 몇 편이 남았는지 알려라. 큐만 올바르면 자동 재개가 이어받는다.
"""


# An ENVIRONMENTAL failure — the shared NotebookLM session died or is throttled, so
# EVERY paper fails instantly and identically. Such a paper isn't broken and must not
# be buried as permanently `failed`; it's retryable the moment the environment is fixed.
_ENV_FAIL = re.compile(
    r"auth\w*\s+(expired|invalid)|re-?authenticate|notebooklm login"
    r"|rate.?limit|quota", re.I)


def notebooklm_auth_ok():
    """True/False if we can tell whether the NotebookLM session is alive, None if not.

    Probed ONLY when we're about to schedule a resume (rare), because it drives a real
    browser session and isn't free. An expired session is the difference between a
    resume that works and one that marches through the queue marking every paper
    `failed` in a couple of minutes."""
    try:
        p = subprocess.run(["notebooklm", "list", "--json"],
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None                                   # can't tell — don't block recovery
    blob = (p.stdout or "") + (p.stderr or "")
    if _ENV_FAIL.search(blob):
        return False
    return True if p.returncode == 0 else None


# Percent of each NotebookLM usage window that one paper takes.
PAPER_FIVE_HOUR_PERCENT = 20.0
PAPER_WEEKLY_PERCENT = 1.0

# The length of NotebookLM's five-hour usage window.
FIVE_HOUR_WINDOW = datetime.timedelta(hours=5)


class Window(NamedTuple):
    """One NotebookLM usage window: the percent of its allowance used and left,
    and when it starts over (an aware datetime)."""
    used: float
    left: float
    resets: datetime.datetime


class Budget(NamedTuple):
    """What `notebooklm usage --json` reports: whether the active window is spent,
    and the five-hour and weekly windows."""
    exhausted: bool
    five_hour: Window
    weekly: Window


class BudgetUnreadable(Exception):
    """The meter gave no ready budget. The message says what was missing."""


def _is_number(v):
    """True for a finite int or float, bools excluded."""
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


def _window(windows, kind):
    """The Window of `kind` in the meter's `windows` list. Raises BudgetUnreadable."""
    found = [w for w in windows if isinstance(w, dict) and w.get("kind") == kind]
    if len(found) != 1:
        raise BudgetUnreadable(f"{len(found) or 'no'} {kind} window(s), not one")
    w = found[0]
    for key in ("used_percent", "remaining_percent"):
        if not _is_number(w.get(key)):
            raise BudgetUnreadable(f"{kind} {key} is {w.get(key)!r}, not a number")
    resets = _parse_iso(w.get("resets_at"))
    if resets is None:
        raise BudgetUnreadable(f"{kind} resets_at is {w.get('resets_at')!r}, not a time")
    if resets.tzinfo is None:
        raise BudgetUnreadable(f"{kind} resets_at is {w.get('resets_at')!r}, a time "
                               f"with no zone")
    return Window(float(w["used_percent"]), float(w["remaining_percent"]), resets)


def parse_usage(text):
    """The Budget in `notebooklm usage --json` output. Raises BudgetUnreadable."""
    try:
        u = json.loads(text)
    except (ValueError, RecursionError) as e:          # as in _load_json
        raise BudgetUnreadable(f"usage printed no JSON ({type(e).__name__})") from e
    if not isinstance(u, dict):
        raise BudgetUnreadable(f"usage printed a JSON {type(u).__name__}, not an object")
    if u.get("status") != "ready":
        raise BudgetUnreadable(f"status is {u.get('status')!r}, not 'ready'")
    if u.get("enabled") is not True:
        raise BudgetUnreadable(f"enabled is {u.get('enabled')!r}, not true")
    if not isinstance(u.get("is_exhausted"), bool):
        raise BudgetUnreadable(f"is_exhausted is {u.get('is_exhausted')!r}, "
                               f"not true or false")
    windows = u.get("windows")
    if not isinstance(windows, list):
        raise BudgetUnreadable(f"windows is a {type(windows).__name__}, not a list")
    return Budget(u["is_exhausted"], _window(windows, "five_hour"),
                  _window(windows, "weekly"))


def notebooklm_budget():
    """The live Budget, from the host CLI. Raises BudgetUnreadable."""
    try:
        p = subprocess.run(["notebooklm", "usage", "--json"],
                           capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as e:
        raise BudgetUnreadable("`notebooklm usage --json` timed out after 120 s") from e
    except (OSError, subprocess.SubprocessError) as e:
        raise BudgetUnreadable(f"cannot run notebooklm: {type(e).__name__}: {e}") from e
    if p.returncode != 0:
        last = (p.stderr or p.stdout or "").strip().splitlines()[-1:]
        raise BudgetUnreadable(f"`notebooklm usage --json` exited {p.returncode}"
                               + (f": {last[0][:200]}" if last else ""))
    return parse_usage(p.stdout)


def window_papers(budget):
    """(papers the five-hour window's remaining percent pays for, papers the
    weekly window's does), as fractions; below 0 for a window spent past its
    allowance."""
    return (budget.five_hour.left / PAPER_FIVE_HOUR_PERCENT,
            budget.weekly.left / PAPER_WEEKLY_PERCENT)


def papers_affordable(budget):
    """Whole papers the budget still pays for, in the window that covers fewer;
    0 when it is exhausted. Never negative."""
    if budget.exhausted:
        return 0
    return max(0, math.floor(min(window_papers(budget))))


def weekly_binds(budget):
    """True when the weekly window pays for no more papers than the five-hour one."""
    five_hour, weekly = window_papers(budget)
    return weekly <= five_hour


def budget_text(budget):
    """`five-hour <x>% left (resets <local HH:MM>), weekly <y>% left`, followed by
    `(resets <local YYYY-MM-DD HH:MM>)` when the weekly window binds."""
    resets = budget.five_hour.resets.astimezone().strftime("%H:%M")
    text = (f"five-hour {budget.five_hour.left:.1f}% left (resets {resets}), "
            f"weekly {budget.weekly.left:.1f}% left")
    if weekly_binds(budget):
        text += f" (resets {budget.weekly.resets.astimezone():%Y-%m-%d %H:%M})"
    return text


def _now():
    """The one clock every time comparison here reads, so a test can move it."""
    return datetime.datetime.now(datetime.timezone.utc)


class Unreadable(Exception):
    """A queue or backlog exists but cannot be parsed. Never write over it: the
    papers in it would be gone."""


def _load_json(path):
    """The parsed file, or None when it does not exist. Raises Unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    # ValueError covers JSONDecodeError and UnicodeDecodeError, and also what
    # json.load raises past Python's integer digit limit; deep nesting raises
    # RecursionError.
    except (ValueError, OSError, RecursionError) as e:
        raise Unreadable(f"{os.path.basename(path)}: {type(e).__name__}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("papers", []), list):
        raise Unreadable(f"{os.path.basename(path)}: not a {{\"papers\": [...]}} object")
    return data


def load_queue():
    return _load_json(QUEUE)


def queue_snapshot():
    """The queue's bytes, or None when there is no queue. Raises Unreadable."""
    try:
        with open(QUEUE, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise Unreadable(f"{os.path.basename(QUEUE)}: {type(e).__name__}: {e}") from e


def still_quiet(snapshot) -> bool:
    """Checked right before writing, against the queue as `main` first read it.

    The queue belongs to the agent. Between the first look and a write, the sweep
    runs the NotebookLM probe (seconds) and waits on the DB (up to 15 s), and a
    paper request landing in that window starts the main container, whose agent
    writes the queue too. Writing over that would drop the agent's paper, or, on a
    refill, the chunk just taken out of the backlog: its only other copy. So stand
    down if a container is up now or the queue changed, and let the next cycle look
    again. `docker ps` goes first because it is the slow one: the queue is read
    last, leaving only the write itself after it."""
    if agent_container_running():
        print("sweep: an agent container started during the sweep — writing nothing")
        return False
    try:
        now = queue_snapshot()
    except Unreadable:
        now = not snapshot          # anything but the snapshot
    if now != snapshot:
        print("sweep: the queue changed during the sweep — writing nothing")
        return False
    return True


def load_backlog():
    data = _load_json(BACKLOG)
    return list(data.get("papers", [])) if data else []


def _write_json(path, data):
    """Atomic: a reader sees the old file or the new one, never half of one."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def paper_key(p):
    """What makes two entries the same paper: the arxiv id, else the url. An entry
    with neither has no key and is never merged into another."""
    aid = str(p.get("arxiv_id") or "").strip().lower()
    if aid:
        return "arxiv:" + re.sub(r"v\d+$", "", aid)
    url = str(p.get("url") or "").strip()
    return "url:" + url if url else None


def push_front(backlog, papers):
    """`papers` ahead of `backlog`, both in order, one entry per paper key."""
    out, seen = [], set()
    for p in list(papers) + list(backlog):
        k = paper_key(p)
        if k is not None:
            if k in seen:
                continue
            seen.add(k)
        out.append(p)
    return out


def split_chunk(papers, limit):
    """(papers kept in the queue, pending papers past the first `limit`)."""
    pending = [p for p in papers if p.get("status") == "pending"]
    excess = pending[limit:]
    moved = {id(p) for p in excess}
    return [p for p in papers if id(p) not in moved], excess


def as_pending(p):
    p = dict(p)
    p["status"] = "pending"
    p["task_id"] = None
    p["error"] = None
    return p


def write_trimmed(q, backlog, limit):
    """Write `q` holding at most `limit` pending papers, the rest moved to the
    front of the backlog. Returns (papers moved, backlog length).

    Queue -> backlog, so the backlog is written FIRST: a crash before the queue
    write leaves the moved papers in both files, never in neither."""
    kept, excess = split_chunk(q.get("papers", []), limit)
    if excess:
        backlog = push_front(backlog, excess)
        _write_json(BACKLOG, {"papers": backlog})
    q["papers"] = kept
    q["backlog_remaining"] = len(backlog)
    _write_json(QUEUE, q)
    return len(excess), len(backlog)


def schedule_resume(conn, chat_jid):
    now = _now().replace(microsecond=0)
    tid = "papers-batch-resume-" + now.strftime("%Y%m%dT%H%M%S")
    conn.execute(
        "INSERT INTO scheduled_tasks (id, group_folder, chat_jid, prompt,"
        " schedule_type, schedule_value, context_mode, next_run, status, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (tid, "main", chat_jid, RESUME_PROMPT, "once", "", "isolated",
         now.isoformat(), "active", now.isoformat()))
    conn.commit()
    return tid


def main_chat_jid(conn):
    row = conn.execute(
        "SELECT jid FROM registered_groups WHERE folder = 'main' LIMIT 1").fetchone()
    if not row:
        print("sweep: no 'main' group registered", file=sys.stderr)
    return row[0] if row else None


def auth_expired():
    """Don't resume into a broken environment. With a dead NotebookLM session every
    paper fails within seconds, so an unguarded resume doesn't stall — it marches
    through the queue burning each remaining paper into `failed` (observed: 5
    papers buried in ~2 minutes). Better to stay put and say why."""
    if notebooklm_auth_ok() is False:
        print("sweep: NotebookLM session is EXPIRED — refusing to resume (a resume "
              "now would mark every remaining paper failed). Run `notebooklm login` "
              "on the host; the batch resumes automatically after that.",
              file=sys.stderr)
        return True
    return False


def agent_container_running() -> bool:
    """True if any agent container is up — the batch may legitimately be working, so
    we must not reconcile its in_progress entries out from under it."""
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return True          # can't tell -> assume alive, never re-dispatch blindly
    return any(n.startswith("paperclaw-") for n in out.split())


def recent_resume(conn, cooldown_min: int) -> bool:
    """True if a resume task is already queued to run, or ran within the cooldown —
    so a slow-starting batch isn't piled up with duplicate resumes."""
    row = conn.execute(
        "SELECT 1 FROM scheduled_tasks WHERE id LIKE 'papers-batch-resume-%'"
        " AND status = 'active' AND next_run IS NOT NULL LIMIT 1").fetchone()
    if row:
        return True
    cutoff = (_now() - datetime.timedelta(minutes=cooldown_min)).isoformat()
    row = conn.execute(
        "SELECT 1 FROM scheduled_tasks WHERE id LIKE 'papers-batch-resume-%'"
        " AND last_run IS NOT NULL AND last_run > ? LIMIT 1", (cutoff,)).fetchone()
    return bool(row)


def batch_id(q):
    """What makes a queue the same batch from one session to the next: its
    created_at, else the set of papers in it."""
    created = (q or {}).get("created_at")
    if created:
        return f"created_at:{created}"
    keys = sorted({k for k in map(paper_key, (q or {}).get("papers", [])) if k})
    return "papers:" + " ".join(keys)


def env_failed(p):
    """A paper an environmental failure (dead NotebookLM session, rate limit)
    buried as `failed`: retryable, not broken."""
    return (p.get("status") == "failed"
            and bool(_ENV_FAIL.search(str(p.get("error") or ""))))


def settled_count(q):
    """Papers of `q` no session will run again: `done`, or `failed` for a reason of
    their own, such as a page verify_sections refused. An env-failed paper is
    retried, so it is not settled; a throttled session settles nothing."""
    return sum(1 for p in (q or {}).get("papers", [])
               if p.get("status") == "done"
               or (p.get("status") == "failed" and not env_failed(p)))


def _is_count(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _parse_iso(s):
    """The datetime in an ISO stamp (the DB's JS `...Z` form included), naive when
    the stamp names no zone, or None for anything else."""
    if not isinstance(s, str):
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_time(s):
    """An aware datetime from an ISO stamp, one that names no zone read as UTC, or
    None for anything else."""
    t = _parse_iso(s)
    if t is None:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def read_state():
    """(the backoff state, None), or (None, why there is none to trust).

    Never raises: a missing or broken file means n=0, which costs at most the
    resumes the backoff would have saved, while raising would stop recovery."""
    try:
        with open(SWEEP_STATE, encoding="utf-8") as f:
            s = json.load(f)
    except FileNotFoundError:
        return None, "no backoff state"
    except (ValueError, OSError, RecursionError) as e:    # as in _load_json
        return None, f"backoff state unreadable ({type(e).__name__})"
    if not (isinstance(s, dict) and isinstance(s.get("batch"), str)
            and _is_count(s.get("settled_at_resume"))
            and _is_count(s.get("resumes_without_progress"))):
        return None, "backoff state malformed"
    return s, None


def load_state():
    """The backoff state, or None, saying why when it is None."""
    s, why = read_state()
    if why:
        print(f"sweep: {why} — counting this batch from n=0")
    return s


def save_state(q, n, budget):
    """Record what the resume just scheduled was handed (`handed`: the pending
    papers in `q`), and the five-hour window as `budget` read it then. The resume
    is already in the DB, so a failed write only costs the count, never the resume.

    A failed write leaves the previous file in place (_write_json replaces it
    whole or not at all). With n > 0 that file is this batch's, written by the
    last resume with n - 1, so the next check counts n again: the wait stops
    growing instead of starting over. With n == 0 whatever is there reads as
    n=0 next time: no state, another batch's, or this batch's from before the
    progress just counted."""
    try:
        _write_json(SWEEP_STATE, {
            "batch": batch_id(q),
            "settled_at_resume": settled_count(q),
            "resumes_without_progress": n,
            "handed": sum(1 for p in q.get("papers", [])
                          if p.get("status") == "pending"),
            "resumed_at": _now().isoformat(),
            "five_hour_used": budget.five_hour.used,
            "five_hour_resets_at": budget.five_hour.resets.isoformat(),
        })
    except OSError as e:
        then = (f"the last one stays, so the next check counts n={n} again, not "
                f"n={n + 1}" if n else "the next check counts from n=0")
        print(f"sweep: could not record the backoff state ({type(e).__name__}: {e})"
              f" — {then}", file=sys.stderr)


def clear_state():
    """The batch is over: whatever comes next counts from n=0."""
    try:
        os.remove(SWEEP_STATE)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"sweep: could not clear the backoff state ({type(e).__name__}: {e})",
              file=sys.stderr)


def no_progress_streak(q, state):
    """Resumes in a row, the last one included, that settled no paper of this
    batch. Computed, not stored, so a sweep that only looks writes nothing."""
    if state is None or state["batch"] != batch_id(q):
        return 0
    if settled_count(q) > state["settled_at_resume"]:
        return 0
    return state["resumes_without_progress"] + 1


def backoff_min(cooldown_min, n):
    """The quiet time owed after the last resume: the cooldown, doubled per resume
    in a row that got nowhere, capped."""
    return min(BACKOFF_CAP_MIN, cooldown_min * 2 ** min(n, 32))


def backoff_left(conn, state, wait_min):
    """Minutes of `wait_min` still to run since the last resume: when it ended
    (`last_run`, the anchor recent_resume uses too) or, with no DB row left, when
    it was scheduled. 0 when there is no anchor at all, which never blocks."""
    row = conn.execute(
        "SELECT MAX(last_run) FROM scheduled_tasks WHERE id LIKE 'papers-batch-resume-%'"
        " AND last_run IS NOT NULL").fetchone()
    stamps = [t for t in (_parse_time(row[0] if row else None),
                          _parse_time(state.get("resumed_at"))) if t]
    if not stamps:
        return 0.0
    since = (_now() - max(stamps)).total_seconds() / 60
    return max(0.0, wait_min - since)


def same_window(state, budget):
    """True when the five-hour window `budget` reads is the one `state` recorded:
    the same resets_at, or, when the recorded window was unused, a resets_at in
    [the recorded one, the recorded one + FIVE_HOUR_WINDOW). An unused window's
    resets_at slides with the clock until its first use anchors it
    (vendor/notebooklm-py/docs/adr/0037-live-usage-and-quota-api.md)."""
    used = state.get("five_hour_used")
    recorded = _parse_time(state.get("five_hour_resets_at"))
    if not _is_number(used) or recorded is None:
        return False
    resets = budget.five_hour.resets
    if used == 0:
        return recorded <= resets < recorded + FIVE_HOUR_WINDOW
    return resets == recorded


def drained(q):
    """True when `q` is None or holds no paper a session still owes a run: none
    pending, in_progress or env-failed."""
    return not any(p.get("status") in ("pending", "in_progress") or env_failed(p)
                   for p in (q or {}).get("papers", []))


def report_spend(q, state, budget):
    """Print the five-hour percent the last resume's session used, when the window
    `budget` reads is the one `state` recorded, `q` is None or the batch `state`
    recorded, and `state` names when its resume started. The line counts the
    papers the session settled while `q` still holds work, and the papers it was
    handed once `q` is drained or None, and ends with the resume's local start
    time, the same in every later sweep's copy of the line."""
    if state is None or not same_window(state, budget):
        return
    if q is not None and state["batch"] != batch_id(q):
        return
    started = _parse_time(state.get("resumed_at"))
    if started is None:
        return
    spent = (f"sweep: last session used "
             f"{budget.five_hour.used - state['five_hour_used']:.1f}% of the "
             f"five-hour budget for")
    resumed = started.astimezone().strftime("%Y-%m-%d %H:%M")
    if not drained(q):
        print(f"{spent} {settled_count(q) - state['settled_at_resume']} "
              f"settled paper(s), resumed {resumed}")
    elif _is_count(state.get("handed")):
        print(f"{spent} {state['handed']} paper(s), resumed {resumed}")


def budget_chunk(q, state):
    """(the live Budget, papers the resume about to be scheduled is handed: at most
    BATCH_CHUNK, at most papers_affordable). Prints report_spend, and the budget
    when the chunk is 0. Raises BudgetUnreadable."""
    budget = notebooklm_budget()
    report_spend(q, state, budget)
    chunk = min(BATCH_CHUNK, papers_affordable(budget))
    if not chunk:
        print(f"sweep: NotebookLM budget covers no paper — {budget_text(budget)} — "
              f"writing nothing")
    return budget, chunk


def refill(q, backlog, a, snapshot) -> int:
    """No batch in flight: hand the next chunk of the backlog to a fresh session."""
    if not backlog:
        if not a.dry_run:
            clear_state()                           # the batch it described is over
        return 0                                    # nothing waiting
    if agent_container_running():
        print(f"sweep: {len(backlog)} papers in the backlog but an agent container "
              f"is up — waiting")
        return 0
    if not os.path.exists(DB):
        print(f"sweep: no DB at {DB}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(DB, timeout=15)
    try:
        if recent_resume(conn, a.cooldown_min):
            print(f"sweep: {len(backlog)} papers in the backlog but a resume is already "
                  f"scheduled/recent — skipping")
            return 0
        chat_jid = main_chat_jid(conn)
        if chat_jid is None:
            return 1

        if auth_expired():
            return 0
        budget, size = budget_chunk(q, read_state()[0])
        if not size:
            return 0
        chunk, rest = backlog[:size], backlog[size:]
        print(f"sweep: REFILL — next {len(chunk)} of {len(backlog)} backlog papers, "
              f"no batch in flight{' (dry-run)' if a.dry_run else ''}")
        if a.dry_run or not still_quiet(snapshot):
            return 0

        # A drained queue still holds the last session's results. `done` ones were
        # reported and go. `failed` ones are real failures (an env-failed one would
        # have kept the queue from counting as drained) and stay visible, as does
        # anything in a status this script does not know, rather than be dropped.
        kept = [p for p in (q or {}).get("papers", []) if p.get("status") != "done"]
        fresh = {
            "papers": kept + [as_pending(p) for p in chunk],
            "created_at": _now().isoformat(),
            "session_processed": 0,
            "backlog_remaining": len(rest),
        }
        _write_json(QUEUE, fresh)
        # Backlog -> queue, so the queue is written FIRST: a crash before this line
        # leaves the chunk in both files, never in neither.
        _write_json(BACKLOG, {"papers": rest})

        tid = schedule_resume(conn, chat_jid)
        save_state(fresh, 0, budget)
        print(f"sweep: queued {len(chunk)} papers, {len(rest)} left in the backlog, "
              f"scheduled {tid}; budget covers {papers_affordable(budget)}: "
              f"{budget_text(budget)}")
        return 0
    finally:
        conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="report without writing")
    ap.add_argument("--stale-min", type=float, default=20.0,
                    help="queue untouched this long counts as stranded (default 20)")
    ap.add_argument("--cooldown-min", type=float, default=30.0,
                    help="don't re-schedule a resume this soon after the last (default 30)")
    a = ap.parse_args(argv)
    try:
        return sweep(a)
    except BudgetUnreadable as e:
        print(f"sweep: cannot read the NotebookLM budget ({e}) — writing nothing",
              file=sys.stderr)
        return 1


def sweep(a) -> int:
    """One sweep with the parsed arguments `a`. Returns the exit status. Raises
    BudgetUnreadable."""
    try:
        # Taken before the parse, so a write that lands between the two still
        # reads as a change in still_quiet.
        snapshot = queue_snapshot()
        q = load_queue()
        backlog = load_backlog()
    except Unreadable as e:
        print(f"sweep: unreadable {e} — leaving both files alone", file=sys.stderr)
        return 1

    papers = q.get("papers", []) if q else []
    pending = [p for p in papers if p.get("status") == "pending"]
    running = [p for p in papers if p.get("status") == "in_progress"]
    # Papers buried by an environmental failure (dead NotebookLM session, rate limit)
    # are retryable, not broken — count them as work so a queue that a bad session
    # marked "all failed" is still recovered once the environment is healthy again.
    retryable = [p for p in papers if env_failed(p)]
    if drained(q):
        return refill(q, backlog, a, snapshot)

    age_min = (_now().timestamp() - os.path.getmtime(QUEUE)) / 60
    if age_min < a.stale_min:
        return 0                                    # someone is actively working it

    if agent_container_running():
        print(f"sweep: queue idle {age_min:.0f}m but an agent container is up — waiting")
        return 0

    if not os.path.exists(DB):
        print(f"sweep: no DB at {DB}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(DB, timeout=15)
    try:
        if recent_resume(conn, a.cooldown_min):
            # No second resume, but whichever run fires next still gets a
            # session-sized queue.
            over = len(pending) > BATCH_CHUNK
            print(f"sweep: stranded ({len(pending)} pending, {len(running)} in_progress) "
                  f"but a resume is already scheduled/recent — "
                  + (f"no new resume, trimming the queue to {BATCH_CHUNK} pending"
                     if over else "skipping"))
            if over:
                if a.dry_run:
                    print(f"sweep: would move {len(pending) - BATCH_CHUNK} pending papers "
                          f"to the backlog (dry-run)")
                elif still_quiet(snapshot):
                    moved, left = write_trimmed(q, backlog, BATCH_CHUNK)
                    print(f"sweep: moved {moved} pending papers to the backlog "
                          f"({left} waiting)")
            return 0

        # A resume that settled nothing hit something the auth probe cannot see,
        # such as a chat throttle, and the next one would fail the same way. Checked
        # before the probe, so a sweep that is backing off never drives the browser.
        state = load_state()
        n = no_progress_streak(q, state)
        if n:
            wait = backoff_min(a.cooldown_min, n)
            owed = backoff_left(conn, state, wait)
            if owed > 0:
                print(f"sweep: backing off — n={n} resume(s) in a row settled no "
                      f"paper of this batch; next resume in {math.ceil(owed)}m of a "
                      f"{wait:.0f}m wait, writing nothing")
                return 0

        chat_jid = main_chat_jid(conn)
        if chat_jid is None:
            return 1

        print(f"sweep: STRANDED batch — {len(pending)} pending, {len(running)} in_progress, "
              f"{len(retryable)} env-failed, queue idle {age_min:.0f}m, no agent container"
              f"{f', n={n} resume(s) without progress' if n else ''}"
              f"{' (dry-run)' if a.dry_run else ''}")
        if auth_expired():
            return 0
        budget, size = budget_chunk(q, state)
        if not size or a.dry_run or not still_quiet(snapshot):
            return 0

        # Their containers are gone, so in_progress can never complete — hand them back
        # to pending. The subagent's own dedup check keeps already-finished work cheap.
        # Same for papers a dead session / rate limit buried: the environment is healthy
        # again (checked just above), so give them another go instead of losing them.
        for p in running + retryable:
            p.update(as_pending(p))
        q["session_processed"] = 0                  # fresh session -> fresh cap
        moved, left = write_trimmed(q, backlog, size)

        tid = schedule_resume(conn, chat_jid)
        save_state(q, n, budget)
        print(f"sweep: reconciled {len(running)} in_progress + {len(retryable)} env-failed "
              f"-> pending, kept up to {size} pending, moved {moved} to the backlog "
              f"({left} waiting), scheduled {tid}; budget covers "
              f"{papers_affordable(budget)}: {budget_text(budget)}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
