# Paper scripts

The paper workflow these scripts serve is in `groups/main/CLAUDE.md`. Two of them
run **on the host** from the healer unit ([systemd/README.md](systemd/README.md)), independently of the
agent: the page audit and the batch queue sweeper.

## Page audit

The agent uploads translated sections with **hand-rolled multi-batch Notion
PATCH**. Notion returns `401 "API token is invalid"` on a large `children` payload —
a SIZE issue, not auth (the `ntn_` integration token never expires; a
`GET /pages/{id}` with the same token returns 200). The agent splits/retries and
**loses track of what it uploaded**, so whole sections get DROPPED (main body gone,
only the appendix left) or DUPLICATED/reordered. Block/heading/image counts still
look fine — **do NOT judge a page healthy from counts; check section content
coverage.** The mandatory guard `verify_sections.py` (Step 2-C in
`groups/main/CLAUDE.md`) exists, but the agent runs it by PROSE rule and can skip
it. So **`heal_verify` runs the audit on the 5-minute healer** regardless of the
agent — auto-dedups duplicate sections (keep-richest, capped) and LOUDLY flags
MISSING/CONTENT_LOSS/SUMMARIZED in the journal (`AUDIT …`). It can't recreate
content the agent never uploaded (needs re-processing), but a broken page is never
silent.

**`--json` is a contract, not a formatting preference.** `heal_verify` parses
`verify_sections --json` stdout regardless of exit code and treats unparseable
output as a crash, aborting that page's entire audit. So every early-return in
`verify_sections.main()` must still emit the normal JSON shape. A page with no
headings — a not-yet-translated page, freshly added to the DB, a NORMAL state —
emits a `NOT_TRANSLATED` finding (deliberately absent from `heal_verify`'s
loud-flag list, so it's recorded without crying wolf); a bare sentence there would
surface on every healer run as `verify-heal error RuntimeError` and skip that
page's dedup/flagging. **If you add an early return to a `--json` tool here,
return JSON.**

**A section's ratio compares translated prose with source prose.** The page holds
figures and tables as images with their captions and drops back matter, so the
audit leaves out of the ratio what the page does not translate as body text:

- **Floats, body and caption, on the source side.** The source turns them into
  `_TABLE_MARK`s, which keep the span's extent. In LaTeXML a float is each outermost
  `<figure>` element: a figure (a prompt box set as text included), a table, an
  algorithm or a listing. In a PDF it is every line whose centre lies in a crop
  the renderer takes (`extract_pdf_media.float_crops`, the loop `render_media`
  renders; a table's later pages included) or in
  `extract_pdf_media.caption_regions` (the crops' caption grammar, and a line
  heading a table's later part), so a float the renderer does not crop loses its
  caption only. A block the renderer
  reads as a heading (`extract_pdf_media._is_heading`) is kept inside a crop, so a
  crop that runs past its float does not unlocate the next section. A run of blanked
  lines counts as one line break, so a float of many lines adds nothing to the span.
  The audit reads each PDF page's text once without image bytes, plus a with-images
  textpage for block bounds (`extract_pdf_media.ReadOnce`, which holds the same
  blocks): the renderer's own reads carry every image's bytes, too slow to run on
  every `--source` audit of an image-heavy PDF.
- **Captions on the page.** The page skips a body paragraph opening on a float
  label set off by a separator (`extract_pdf_media.is_caption_text`; `Figure 1
  shows …` stays), since NotebookLM often translates a caption into one. Counting
  captions on one side only would push every ratio one way.
- **Table rows.** A run of 4+ short lines with no sentence end is a table, and a
  line whose tokens are mostly numbers (`22.37 16.98 … 64.13%`) is a table fragment
  at any length.
- **Back matter**, `Acknowledgement`/`Acknowledgment` singular included.

Captions still count as content where no ratio is taken: in the CONTENT_LOSS
floor (`content_chars`), so a section of tables only is not empty, and when
choosing which duplicate copy to keep.

**The page is read in reading order.** A `column_list` (text set beside a figure),
at any depth, stands for its columns' blocks, left column first, so that text
counts in the section the list sits in.

**The dedup leaves every section's content a copy, or refuses the page.**
`heal_verify` measures and compares copies in reading order too, and archives a copy
as whole top-level blocks. Groups run parent first, so a subsection keeps one of the
copies its parent's group left standing. Before any PATCH, every section the plan
archives (its subsections left out, each checked in its own group) needs a copy
outside the plan holding its whole own text, body and translated captions, not
just the first 4000 characters `dup_confirmed` reads: at least `SHARED_WORDS` of
its distinct words of three letters or more, or all of it verbatim when it has
fewer than `MIN_WORDS` such words (an equation, symbols, digits) or fewer
characters than `EMPTY_TWIN_CHARS`, below which `dup_confirmed` takes a copy for an
empty twin whatever its words; and at least as many characters (`_holds`). A
heading with no text of its own needs none. Every block in its own span whose
content no text count reads (a type other than a heading, a body type or an
equation, or a block with children) needs an equal block in the section's copies
left standing, one for one (`_key`): the same type, caption, payload and children.
A re-upload gives a hosted file a new url, so a captioned hosted file matches by
its caption alone and an uncaptioned one matches none; an external image, a
bookmark or an embed matches only at its url. The dedup refuses the page,
archiving nothing on it, when a section has no such copy, when an archived
section's heading has children (a toggleable heading's, which no section's span
reads), when the plan would archive more than half the page's top-level blocks,
or when a copy to archive has no top-level blocks: its heading sits in a column,
or it ends inside a `column_list` holding the next section. The healer logs
`DEDUP refused` with the page and the heading or the counts beside the page's
`AUDIT` lines; the page's repairs run before the dedup in that cycle have already
applied. The copy is left to a hand fix. Known limit: a holder needs only
`SHARED_WORDS` of an archived section's distinct words of three letters or more,
so a holder as long but worded otherwise may lack up to 40% of them, and the
sentences they make. The share compares no digits, symbols or equation structure,
so where it decides, a holder with the same words but other numbers or formulas
holds the section.

**Known limits.** A SUMMARIZED or CONTENT_LOSS deserves a hand check on a section:

- right after a PDF caption set at body size with no sentence end, which also blanks
  a body paragraph in its column and font size that starts within 26 pt below it
  (the grammar `_stitched` uses for crops);
- holding a float the renderer does not crop, in PDF mode (`render_media` reports
  it unrendered, such as a table with no ruled structure or a figure of text with
  no drawing), or a later page of a table that no `Table N (continued)` line heads
  and that does not open on the table's ruled columns (below): that body counts as
  source prose;
- whose PDF text a float's crop still runs over: a line of body text between the
  float's graphics that the crop check lets through, text inside a drawing the
  crop takes (an abstract boxed over a teaser), or a title block of small print
  with no body line past it; that text, a heading aside, does not count. Body
  prose beside a figure or past its graphics is cut off (`_clear_of_body`);
- holding a figure whose own print that cut takes for body text: an unframed
  legend or title line of the figure's own (a body-size legend of 40 or more
  characters level with a plot, a small-print legend across the column wholly over
  it, a row title off-centre from its plot frames) is left out of the image and
  counts as source prose; a figure whose body-size caption sits within 4 pt under
  a column-wide body line of its own is refused and reported unrendered.

**A source is read by what it is, not by its name.** `--source` is a PDF (a URL
or a local path) or an HTML page (a URL). It is fetched or read once and read as a
PDF when its first kilobyte holds `%PDF-` (`https://arxiv.org/pdf/<id>` has no
`.pdf`), and a URL's body as HTML when served as `text/html` or
`application/xhtml+xml`. Anything else (a local file that is no PDF, a body
served as `application/pdf` that is none), a failed fetch or a missing file
raises, naming the source. `--arxiv` for a paper arXiv has no HTML of still
reports a WARN.

**A heading is found in the source by its label and title words**, the label read
as `section_key` reads it: `Appendix E. Title` is `E` + `Title` and `1) Title` is
`1` + `Title`, so a source printing `E Title`, `Appendix E Title`, `-E Title`
(LaTeXML's IEEE appendices) or `1) Title` locates it. Only title words of over two
letters are sought, after exactly as many words of one or two characters as the
title opens with, on the first word's line (`3.1 3D Title`, or `x0 5` for a title
`x₀.₅`), and with up to 8 other words between two (a title formula the source
spells in TeX). Any other word before the first title word makes no heading: for a
title `Method`, neither a list item `3) A method ...` nor `2) A baseline ...
requires each method` is one.
The label must open a line, so a cross-reference (`Results of Section 4.2 Title`,
`(Table B.3)`) or a number ending in the label (`12 Title`) is no heading. A section is measured only
when it and the section after it are located, and the page's last section only
when no located heading follows it: a heading found only in the table of contents
would otherwise run to the end.

## Batch queue sweeper

`papers_queue.json` is driven by an agent INSIDE a container, and the dispatcher
pattern has it fan out background subagents and then *wait* for their
notifications. **A scheduled task takes no piped messages**: `task-scheduler.ts`
closes the container's input shortly after its first turn ends, and the CLI exits
once no background subagent is running, having run a turn for each one's
notification (`docs/SPEC.md`, "How Scheduling Works"). So there are two layers —
`groups/main/CLAUDE.md` has a scheduled run end each turn after dispatching and
carry the batch on in the turn each notification starts, and
**`sweep_batch_queue.py` runs on the 5-minute healer** as the structural backstop
for a container that dies mid-batch (a crash, a deploy, a restart): a queue with `pending`/`in_progress` work,
untouched ≥20 min, with NO agent container alive, gets its dead `in_progress`
entries reconciled back to `pending` and a fresh resume scheduled. Guarded against
misfiring — it writes nothing while a container is up or the queue is being
touched, and schedules no second resume while one is already scheduled or ran
within the cooldown. It does write in two more cases (below): a drained or absent
queue is refilled from the backlog, and an over-full stranded queue is trimmed even
while a resume is already scheduled.

**A resume that settles no paper backs off.** The auth probe runs `notebooklm
list`, which keeps working while NotebookLM throttles its chat, so under a chat
throttle each resume fails within minutes, leaves its papers pending and messages
the owner, and without a backoff the sweeper would schedule another every cooldown
all night. So each scheduled resume is recorded in
`research-papers/papers_sweep_state.json`, a host-only file like the backlog: which
batch it got and how many of its papers were settled: `done`, or `failed` for a
reason of their own, such as a page `verify_sections` refused. An env-failed paper
is retried, so it settles nothing. When that same batch is stranded again with no
more papers settled, the quiet time after the last resume becomes
`cooldown * 2**n`, capped at 12 h. The sweep prints `sweep: backing off` with n and
the time left, and writes nothing. This check runs before the auth probe. A new
batch, a drained queue, or a missing or broken state file starts again from n=0.

### Session-sized chunks

The runner gives a scheduled run `maxTurns: 50`, and a session that polls to the
end stops there after about 10 papers. So `sweep_batch_queue.py` gives each resume a
session-sized chunk, `BATCH_CHUNK = 6` papers. The rest waits in
`research-papers/papers_backlog.json`, a host-only file that no agent prompt names,
so an agent that deletes the queue at the end cannot lose it.

- A stranded queue keeps its first 6 pending papers, fewer when the NotebookLM
  budget covers fewer (below), and the rest move to the FRONT of the backlog.
- A queue that is gone or drained is refilled with the next chunk, and a resume is
  scheduled, when no container is up and no resume is recent.
- While a resume is already scheduled, a queue with too many papers is trimmed
  anyway.
- Both files are written atomically, destination first. A crash can duplicate a
  paper, which the subagent's dedup check makes harmless, but never drop one.
- Right before any write it runs `docker ps` again and compares the queue's
  bytes with its first read, and writes nothing if either changed. The
  NotebookLM auth probe alone takes seconds, and an agent that starts in that
  window writes the queue too: overwriting it would drop that agent's paper,
  or a refilled chunk that has already left the backlog.
- The queue carries `backlog_remaining`, so the final summary can say how many
  papers continue in later sessions.

**Why chunking and not a higher cap.** The 5 h no-output timeout bounds a
session whatever `maxTurns` says, because a scheduled run emits nothing until its
one turn ends. A higher cap would only turn a clean stop into a hard kill. A new
cap would also reach the main group only while its runner copy is unedited
(`docs/SPEC.md`, "Per-Group Copies: Settings and Runner"). `tests/test_sweep_batch_queue.py` covers
the chunking, and `src/task-scheduler.test.ts` covers the close.

### The live NotebookLM budget caps each chunk

A session started with too little budget left stops its papers half-translated,
and the budget they used is lost. So at both scheduling points, after the auth
probe and the backoff, the sweep reads `notebooklm usage --json` and hands the
resume no more whole papers than both windows' `remaining_percent` pay for at
`PAPER_FIVE_HOUR_PERCENT` and `PAPER_WEEKLY_PERCENT`, and none when `is_exhausted`.
The constants come from a measured meter: an ask is about 0.52 % of the five-hour
window, a paper 30-45 asks, and weekly use about a 21st of five-hour use. A budget
that covers no paper prints `budget covers no paper` with the reset time, writes
nothing and leaves the backoff count alone. A meter it cannot read (a non-zero
exit, a status other than `ready`, a missing window or field) prints
`cannot read the NotebookLM budget (<why>)`, writes nothing and exits 1: there is
no fallback, and the next cycle tries again. To recalibrate, grep the healer
journal for `last session used`. The next sweep that reads the budget prints it
when the last resume's batch is stranded, drained or deleted and the five-hour
window is the one that resume started in, and repeats it on every later sweep until
the next resume; the line ends with that resume's start time, so the copies read as
one measurement. An unused window's `resets_at` slides until its first use, so it
matches for five hours. A drained last chunk prints none: with the backlog empty,
nothing reads the budget.

### When a batch looks stalled

- **If a batch "isn't progressing", check the queue's mtime and `docker ps` before
  assuming a per-paper failure.**
- Read `papers_backlog.json` and the `papers-batch-resume-*` tasks as well as the
  queue — the queue only ever holds one session's share.
- **If resumes come hours apart, read `papers_sweep_state.json` and the
  `backing off` lines before suspecting the sweeper.**
- Whether a service restart orphaned it: [the bot's units README](../../../systemd/README.md#whatsapp-watchdog).

## Calling Notion

A script reaches Notion through `notion_api` (standard library only) by naming
an operation; it builds no request and never sleeps between requests, but for
the upload helper: `notion_upload.upload_image` tries a file's upload (start
and file send) up to four times and waits 2 s after each failed try.
The token is read from `NOTION_TOKEN` at each send (missing: `RuntimeError`
naming it), and by `token()`, which a script calls to end before its first
page; the API version is `notion_api.VERSION`, `2022-06-28`.

| Operation | Sent again after a server error or a lost answer |
|---|---|
| `children(block_id)`: every child of a page or block, read to the end | yes |
| `block(block_id)`, `page(page_id)`, `me()` | yes |
| `query(database_id, sorts, filter=None, limit=None)`: every page, read to the end, or the first `limit` | yes |
| `update_block(block_id, fields)`, `archive_block(block_id)`, `delete_block(block_id)` | yes |
| `update_page(page_id, properties)`, `archive_page(page_id)` | yes |
| `append(parent_id, children, after=None)`: returns the blocks created | no |
| `create_page(parent, properties, children=None)` | no |
| `start_upload(filename, content_type)`: returns the upload; `notion_upload.send_file` sends the file to its `upload_url` | no |

- **The retry rule.** A rate limit (429) is always sent again, after the
  server's `Retry-After` (doubling when it states none, or no finite number of
  at least 0). A 5xx, a dropped connection or a timeout (an error answer's body
  lost while read included), or an answer whose body is not JSON, is sent
  again for an operation marked yes;
  for one marked no it raises `OutcomeUnknown`: the write may have applied, and
  it is never sent again. Any other status raises `Refused` at once.
- **An archive sent again.** Notion refuses an archive or delete of what is
  already archived, block or page (400 `validation_error`, `Can't edit block
  that is archived. You must unarchive the block before editing.`). So an
  `archive_block`, `delete_block` or `archive_page` sent again after a 5xx or a
  lost answer and refused that way completes: the earlier send landed. Refused
  that way at its first send, or after rate limits only, it raises `Refused`.
  The three return nothing.
- **The bounds.** A request is sent at most 6 times. The waits between sends
  are 1, 2, 4, 8 and 16 s, or the stated `Retry-After`, and never over 30 s.
  Each send waits at most 30 s for an answer.
- **Who paces.** The client keeps 0.34 s between the starts of two sends in one
  process. Nothing spaces requests across processes.
- **Errors.** Every failure is a `notion_api.NotionError`. `Refused`: Notion
  answered an error status, either at once or to all 6 sends; it carries
  `status`, Notion's `code` and `message`, and reads
  `METHOD path -> HTTP status code: message`. `NoResponse`: the last of the 6
  sends got no answer, or one whose body is not JSON. `OutcomeUnknown`: a write not sent again; its
  `__cause__` is the failure that hid the outcome, a `Refused` holding the 5xx
  or a `NoResponse`. A failed `append` carries `landed`, the children created
  before the failure, also at the end of its text.
- **A query takes a required sort.** `sorts` is Notion's sort list, at least one
  (an empty one raises `ValueError`): read without one, a large database ends
  near 300 rows with no sign of more.
- **An append** takes any number of children and sends them in order, 100 to a
  request, each request after the last block the one before created. It can
  carry children two levels below each appended block (a callout holding a
  toggle holding its blocks).
- **A body** is sent as UTF-8 JSON without ASCII escapes, but for a lone
  surrogate, sent as its JSON escape, under
  `Content-Type: application/json`; measured, Notion takes it and the text
  reads back equal (Hangul, symbols, a letter outside the BMP). The client
  does not check a request's size.

What Notion answered at `2022-06-28`:

- **An append after a child** answers the created blocks, then every sibling
  that follows them; an append at the end answers only the created blocks.
  `append` returns only the created ones.
- **A page is archived only through the pages endpoint.** `PATCH
  /blocks/<page id>` is refused (400 `validation_error`), a child page's id
  included: use `archive_page`, after which the page reads back `archived`
  and `in_trash` true, and `update_page` for properties.
- **What is archived takes no write.** An update, archive or delete of an
  archived block or page is refused (400 `validation_error`, the message
  quoted above); the children of an archived page are 404 `object_not_found`;
  an append after an archived sibling is taken.
- **Refused**, as 400 `validation_error` with a message naming the place
  (``body failed validation: body.children[0].paragraph.rich_text.length
  should be ≤ `100`, instead was `101`.``): more than 100 elements in one array
  (children, rich text), and over 2,000 UTF-16 code units in a text content or
  in an inline equation's expression
  (`...rich_text[0].equation.expression.length`): a letter outside the BMP
  counts two, so 1,001 of them read ``instead was `2002` ``. A refused request
  changes nothing.
- **An equation block of any length is taken** and read back whole, although
  the API reference states a limit of 1,000. An inline equation (a rich-text
  span) is not: it is refused over 2,000 UTF-16 code units, as above.
- **Adjacent text spans with the same annotations and no link read back as
  one**, in the append's answer too, even past 2,000 characters (1,500 + 1,500
  read back as one span of 3,000): a block can read back with fewer rich-text
  elements than were written, and with a span longer than a write takes, so
  compare text, not span counts.
- **A query, measured** (not in the fixture): a title `contains`, a URL
  `contains` and a URL `equals` filter ignore case; a filter on a property
  the database lacks is refused (400 `validation_error`, `Could not find
  property with name or id: <name>`); no archived row is returned; a
  `page_size` below the row count answers that many, with `has_more` true and
  a cursor; with no sort, rows come newest-created first, filtered or not and
  at a `page_size` of 1; a `created_time` sort orders rows created seconds
  apart within one minute.

### A paper whose page create got no answer

`collect_papers.py --add-paper` sends its page create once. When the create
gets no answer (`OutcomeUnknown`), it prints `ERROR notion-call ...` and exits
1, and the page may exist all the same: the next `--add-paper` or `--status`
finds it once Notion's query index holds it. A run before then creates a
second page, which `--dedupe` on the healer's timer archives.

### A reference list cut short

An append is not sent again, so a failed append of the reference list can
leave it cut. Unless the page reads back holding every entry, the injector
raises `ListCutShortError`, and `link_page` writes `cut_lists/<page id without
dashes>.json` here, holding the page and the entries known to have landed; the
Nature injector writes none, its failure naming what landed. Only a page with
that record is recovered: the next `link_page` appends the missing entries after the
last one when the paragraphs below the References heading are the source's
first entries and none of the rest is below it, links a whole list, and
otherwise leaves the page. Each removes the record, except a completion cut
again; the healer prints a removal without a completion.

### Testing a script on the in-memory page

`tests/in_memory_page.py` holds `InMemoryPage`, a transport for `notion_api`
that answers each request as Notion does, so the client's retry, paging,
batching and spacing run for real above it. The `in_memory_page` fixture
(`tests/conftest.py`) installs one, skips the client's waits and the upload
helper's, sets a stand-in `NOTION_TOKEN`, marks each file `notion_upload.send_file` sends as taken
by its upload, unread (unless `page.refuse_files(matches)` accepts its path:
then the send answers `failed`), and clears intake's cached integration id:

```python
def test_a_repair_drops_the_second_block(in_memory_page):
    page = in_memory_page([para(text("a")), para(text("b"))])
    my_repair(page.page_id, apply=True)
    assert texts(notion_api.children(page.page_id)) == ["a"]
```

The page's blocks are given as Notion takes them in a write, nested children
inside the type object (`{"toggle": {"rich_text": [...], "children": [...]}}`);
`para`, `text`, `plain` and `texts` are helpers of `tests/in_memory_page.py`,
beside `InMemoryPage`; `BOT_ID` there is the integration's own user id on every
page, the creator of whatever the page holds unless a block says otherwise, and
`paper_row(url)` the properties of a paper's row with that `Paper URL`.
A block given with its own `id` is held as Notion reads it, of any kind (a
`column_list`, a `table`, a bookmark, an image hosted as a `file`), its nested
children inside the type object too; `in_memory_page(blocks, properties=...)`
gives the page's properties, of any type, as Notion reads them. Scripts only
read such content.

- Assert on the page it leaves (read back through `notion_api`), the value
  returned or the error raised, never on the order of requests.
- `page.fail_next(kind, applied=False)` makes the next request fail as
  `"rate_limit"` (429 with a stated wait, never applied), `"server_error"`
  (503), `"dropped"` (no answer), `"conflict"` (409 `conflict_error`, never
  applied), `"not_found"` (404 `object_not_found`, never applied) or
  `"validation_error"` (400 `validation_error`, never applied);
  `applied=True` applies it first.
  `page.fail_next_append(kind, applied=False)` fails the next append alike, and
  `page.fail_when(kind, matches, applied=False)` the first request
  `matches(method, path)` accepts (`nth_append(n)`: the n-th append), each
  answering the requests before it. Failures set one after another wait in
  that order, a request meeting the first that accepts it. An `append` failed
  so raises
  `OutcomeUnknown`, with its blocks absent or present.
- `page.meanwhile(matches, change)` makes `change()`, another writer's edit
  (through `notion_api`), just before answering the first request
  `matches(method, path)` accepts.
- It refuses as Notion does, with `Refused`: the limits above, a page
  updated through the blocks endpoint, a write to an archived block or page,
  an `after` that is not a child, an image whose upload was never sent
  (`page.finish_upload(upload_id)` sends it), an equation block without an
  `expression` (``body.children[0].equation.expression should be defined,
  instead was `undefined`.``; an empty one is taken), an inline equation
  whose expression is empty (``...rich_text[0].equation.expression should be
  populated, instead was `""`.``), an unknown property, a query filter on a
  property the database lacks; an unknown id and the children of an archived page are 404 `object_not_found`. An
  unarchive raises `NotImplementedError`.
- It takes an id with or without dashes, in a path and in a body, as Notion
  does, and answers it with dashes.
- It writes paragraphs, headings 1 to 3, bulleted and numbered list items,
  quotes, toggles, callouts, code, equations, dividers and images (uploaded
  or external) with child pages and databases; title, rich text, URL, number,
  select and multi-select properties; a filter on a created or edited time
  `on_or_after`, on a URL property's `contains` or `equals` or on a title's
  `contains` (each ignoring case), and sorts by those times. Any other
  write, or a write to a held block or property of another kind, raises
  `NotImplementedError`: extend `InMemoryPage`, and keep
  `tests/test_notion_probe.py` green, which replays the probe on the page and
  compares each answer's shape (keys, kinds of values, list lengths) with the
  fixture, `tests/notion_probe.json`.
- The fixture holds Notion's answers to the probe: `me`; a page created with
  a child and read; an upload started; one append of a Q&A callout, a descent
  record, a paragraph with a link and the uploaded image; reads of the page,
  the callout and its toggle, and of one block; a paragraph's text and an
  image's caption updated; two paragraphs appended after a child, one
  archived, archived again (refused) and the other deleted; 101 dividers
  appended to a toggle and read; a database with the six property types
  above, a row created and updated; a query filtered on `last_edited_time`
  `on_or_after` and sorted by it; a text of 2,001 characters, 101 spans and
  an inline equation of 2,001 characters refused; an equation block of 1,001
  characters taken; the page archived. The query facts and the two equation
  refusals above were measured against Notion; they are not in the
  fixture.
- It cannot show what Notion does outside the fixture, the status codes and
  timing Notion really produces, or rate limiting across processes.

### Recording the fixture again

```bash
NOTION_TOKEN=... python3 groups/main/research-papers/tools/notion_probe.py --page <scratch-page-id>
```

- Run by hand, after a change to the probe's operations or to
  `notion_api.VERSION`; no test, hook or unit runs it. It writes
  `tests/notion_probe.json` (`--out` elsewhere) and nothing when it fails.
- It needs one scratch page the integration can edit. It creates a child page
  there, makes every write inside it (a child database included) and archives
  it last, even after a failed step, so the scratch page holds nothing it made.
  When creating its page gets no answer (`OutcomeUnknown`), that page may exist
  all the same: the failure says so and names its title, `notion_api probe`;
  archive it by hand. The scratch page's id is never printed or stored.
- The recording keeps only structure, the kinds of values, the strings under
  `object`, `type`, `method`, `code`, `status`, `color` and `language`, and the
  request path and a `validation_error` refusal's message with ids, URLs and
  times replaced; a rate limit or lost answer the client sent again is left
  out.
- Then make the in-memory page agree with every difference
  `tests/test_notion_probe.py` reports, one at a time; never loosen the
  comparison.

## Writing a script or a repair

- **Add the `!` line when you add a script.** `.gitignore` ignores
  `groups/main/research-papers/*` and re-admits each script by an explicit `!`
  line, so a NEW file is silently untracked — `git add` refuses it with a hint that
  is easy to read past — while it still runs here, because the container mounts the
  working tree. To audit:
  ```bash
  for f in groups/main/research-papers/*.py; do git ls-files --error-unmatch "$f" >/dev/null 2>&1 || echo "UNTRACKED $f"; done
  ```
- **A new healer that edits text must stop at the reference list**, as every other
  healer does through `reference_section` (`clean_source_urls.plan_edits` works on
  `reference_section.body_blocks`): the English list the healer injects carries its
  arXiv and DOI links on purpose.
- **A new kind of page in the DB needs its venue in `NON_PAPER_VENUES`, or the paper
  repairs will run on it.** `page_kind.is_paper` is the one place that decides, from
  the venue the owner sets, and `heal_paper_pages.heal` skips every repair on a
  non-paper page.
- **Any healer that deletes "everything after X" needs a fraction cap**, as
  `strip_backmatter` refuses a cut over half the page.
- **A repair that changes what a block is replaces it through
  `replace_blocks.replace`.** A block's type cannot be changed in place, so
  the new blocks are inserted after the old ones, which are archived only
  then: a failed insert leaves the page as it was. An append is not sent again
  ("Calling Notion"), so an insert that landed without an answer ends the run
  with both on the page. `replace` takes the parent's children as the run read
  them and inserts nothing the blocks after the old ones already hold: the
  same type and every field the write gives, rich text by its characters,
  links and annotations, however Notion cut it into spans. What landed is
  counted in the requests an append sends, 100 blocks each, so a replacement
  cut between two requests is completed. An image does not compare, its upload
  reading back as a signed URL: the table relocation finds a copy by its place,
  caption and writer (`plan_relocation`'s `landed`).
- **A loop that deletes and re-adds is invisible to a copy count; what prevents it
  is the writer and the remover consulting the same predicate.** If one ever
  recurs on the reference list, the tell is one page logging `REFERENCES injected`
  on every cycle.
- **`\b` does not hold between a Latin word or a number and a Korean particle**: in
  `XYZ논문에서`, `Table 2에` or `3.2.2는` both sides are word characters, so a
  `\b` or `(?![\w.])` boundary makes the mention invisible. Reject only what the
  boundary must exclude: a longer token in the same script
  (`(?<![A-Za-z0-9])kw(?![A-Za-z0-9])`), or a longer number (`(?![0-9])`).
- **Fix a converter defect in the converter** (`save_qa_callout._MATH`), not only in
  the healers — otherwise every new translation re-creates the damage.
- **`build_answer_blocks` cuts no equation in a paragraph**: an equation block
  is whole at any length, and an inline formula over 2,000 UTF-16 code units
  stays text with its delimiters. Headings, list items and quotes are still cut
  at 2,000 characters.
- **A 400 from Notion is always specific — never let it reach you as "Bad
  Request".** Its body names the exact block and rule
  (`body.children[84].paragraph.rich_text.length should be ≤ 100`), so a raised
  error carries the response body.
- **Validate a detector by dry-running it over the WHOLE DB, not over the page that
  motivated it.**
- **Before widening what counts as a heading, dry-run the duplicate healer over the
  pages it will touch**: a rule that CREATES headings exposes every rule that reads
  them.
- **Before landing a crop-geometry change in `extract_pdf_media`, A/B it**:
  `tools/ab_render.py` renders `render_media` against a base ref with contact
  sheets, each side's unrendered captions and the base's floats the branch lost;
  judge every added, changed and removed crop from them.
- **A table the PDF runs over several pages is one image per page**
  (`render_media`'s `continued`), placed in page order where the table goes: the
  first image carries the table's caption, each later one `Table N (continued)`
  (`continued_caption`). An uncaptioned image would count as a figure
  (`extract_paper_figures` counts every image not captioned `Table`) and could not
  be told from one placed by hand. The repeated `(continued)` caption is no copy:
  `extract_paper_tables.is_table_key` leaves it out of the runaway guard and
  `dedup_tables`. A later page is one a `Table N (continued)` line heads, or, after
  a part that ends its page's text, one whose first print is ruled rows with the
  part's rule extent and columns that no caption of that page claims; a later crop
  that meets another float of its page (`MEETS_FLOAT`) is reported, not placed.
- **A figure whose panels are separate graphics is placed whole from the PDF, or
  not at all.** `extract_paper_figures.parse_figures` reads a float's image,
  caption and graphics from its own body: the float without the floats nested in
  it that name themselves, i.e. whose own caption carries a LaTeXML tag naming a
  figure or table with a label (`Figure 2`, `Figure S1`, `TABLE II`). A float
  with no caption of its own there (a container of a captioned float) takes the
  caption of its whole body. A figure (a float with a figure label and no table
  id) is composite when more than one graphic sits in its own body outside its
  captions: an `<img>`, an svg `<object>`, or an outermost inline `<svg>`, which
  counts as the `<img>`s and svg objects it holds, at least one (a self-closing
  one is one). Its HTML holds no image of the whole figure, and its first `<img>`
  is one panel. Any other nested float is a panel (an untagged caption, a `(a)`
  tag, none at all as in `S1.F1.2` or `S1.F1.fig1`): its graphics count for its
  figure, and it never plans an image of its own. A composite goes to the PDF
  path with the figures that have no `<img>`, each unless another float plans
  its label from the HTML: `extract_pdf_media.render_media(only=...)` (lettered
  labels included) crops the whole figure, one crop per label, and the crop
  joins the HTML figures as the first float in document order with that label
  (id, label, own caption, source section), placed in the same pass, so
  `figure_anchors` and the numeric order within an anchor treat it as any other
  figure. `--force` replaces the page's old images, unless nothing would replace
  them: the placement is planned on the page without them, the new images go up
  first, and the old ones are archived once every placement succeeded, each one
  tried; an old image whose archive fails is left beside its new one, and the
  run raises `OldImagesLeftError`, saying how many of how many are left. Here
  and in `extract_pdf_media.inject`, a placement write of an applied run that
  fails ends the run with the page as it was (`undone_on_failure`): a placement
  adds top-level images only, so every top-level image the page did not hold at
  the run's first read is archived, whatever its caption, then the failure is
  raised; when an archive fails too, `PlacementNotUndoneError` is raised
  instead, its text naming both, so the healer's line shows a page left with
  part of a run's images. The next cycle runs a clean page only when that
  removal succeeded. After `PlacementNotUndoneError` here, first archive by hand
  each top-level image the run left whose caption is not a figure's (a table, an
  algorithm): a forced run keeps such an image as one placed by hand and places
  another copy; then a forced run replaces the rest, which carry a figure
  caption (`_has_our_caption`). In `extract_pdf_media`, a forced run with the
  same kinds replaces every image of those kinds, the ones the run left
  included. Old images left beside their new ones (`OldImagesLeftError`) are
  ones a forced run of that injector replaces; in `extract_pdf_media` that run
  also left the flattened text its images replace unarchived, which the forced
  run archives. The healer clears neither: `heal_figures` forces a page only
  while none of its images carries a figure caption, and that forced run keeps
  the non-figure images as above; `heal_pdf_media` never forces. A composite
  whose label another float plans, and one the PDF path does not place (crop
  refused, label not found in the PDF, upload failed), is listed in the
  injector's `unplaced` and the healer's `FIGURES not placed:` line, and no
  image of it goes up. A PDF fetch or render that raises ends the run before
  anything is archived or placed, HTML figures included: the report's `error`
  names it and the healer prints `FIGURES error`. The healer never retries a
  page that holds its captioned figures, so a page given only its HTML figures
  would keep the gaps of one transient failure, and a forced run would have
  archived good images for nothing; with nothing placed, the next cycle runs it
  as a clean page. The injector removes the PDF it fetched and its crops once
  placement ends, dry run or applied. A table, or a float with no figure label
  (an algorithm, a listing), is never composite and never reported. A dry run
  lists `composite` and the labels placed from the PDF (`pdf_plan`);
  `pdf_fallback` counts them.
  A page placed before this keeps its first-panel images: the healer leaves a
  page with captioned figures alone, and `--force` also drops images placed by
  hand.
- **A script that opens a PDF sends MuPDF's messages to stderr**
  (`fitz.set_messages(fd=2)` before `fitz.open`). PyMuPDF prints them on stdout by
  default (`MuPDF error: ...`), into any JSON the script prints there;
  `tests/test_mupdf_messages.py` runs each such script on a PDF that makes MuPDF
  print one.
- `heal_skip.txt`, beside the scripts, lists page ids the healer leaves completely
  alone, compared dash-insensitively since Notion prints both forms: the owner's
  switch for a page arranged BY HAND, whose own edits would otherwise keep it in the
  healer's window. Not a heuristic.

## Reading what the healer reports

- **When a healer's log says it skipped something, check that the code path after
  the message really ends there.**
- **When a healer keeps "fixing" pages that are already correct, check what it uses
  to recognise its own output.**
- **A number in a caption is not always arabic** (`TABLE I`, `Table A:`) — check
  before assuming a page "has no tables".
- **Missing citations are mostly an input-side limit.** The translation source is
  NotebookLM's own indexed text, which leaves `\cite{...}` keys unresolved and
  carries only part of a paper's citations; the linker links the ones that survive,
  and the rest is not a translation or linking bug — do not go looking for one.
  `link_page` reports `warning: body has no citations (N in source)` when the
  translation dropped every marker: **a page in that state needs re-translating; the
  linker cannot help it.**
- **`outcome unknown, not sent again` marks a write whose outcome is not known.**
  A server error, a dropped connection or a timeout answered an append, a page
  create or an upload start, and the client did not send it again ("Calling
  Notion"): the write may have landed. What the page needs depends on the line
  that holds the text:
  - `ERR insert:` or `<page id>: error OutcomeUnknown` from `auto_fix_qa.py`: it
    deleted nothing, and its next run finds a copy that landed. `save FAIL:`
    from `auto_save_qa.py`: the next run finds the question on the page and
    writes no second copy.
  - `reference-heal error ListCutShortError`: "A reference list cut short". A
    later `REFERENCES completed ...` closes it; `REFERENCES cut-list record
    removed: ...; the page is left as it is` leaves the list cut, and
    `link_references.py --page <id> --force` rebuilds it.
  - `figure-heal error` or `pdf-media-heal error`: the `--force` paragraph of
    "Writing a script or a repair". `PlacementNotUndoneError` in either line, or
    `OldImagesLeftError` in a `figure-heal error` line, is a page no later cycle
    repairs.
  - `text-heal error`, `fence-heal error` or `verify-heal error`: a repair
    that replaces a block inserts the new ones before it archives the old one,
    so an insert that landed leaves both. The next cycle finds the new blocks
    after the old one, archives it and inserts nothing ("Writing a script or a
    repair").
  - `table-heal error`: the injector reads the table images on the page by
    their captions, so the next cycle places only the tables still missing.
    The flattened text those images replace is archived by a run that places a
    table, so it stays when the insert that landed was that run's last:
    archive it by hand.
  - `insert after <id>: ...` in the `failed` list of
    `extract_paper_tables.py --relocate`: run it again. Its report lists under
    `landed` the old image of each copy that landed; it archives that image
    and inserts nothing.
  - `ERROR notion-call` from `collect_papers.py --add-paper`: "A paper whose page
    create got no answer".
- **`FAILED key=...` from `collect_papers.py --dedupe`** names a duplicate group
  the run stopped on because one of its pages could not be read, updated or
  archived; no archive follows a failed read. The other groups were handled and
  the next cycle takes the group up again. A key that fails on every cycle is a
  page to open by hand.

## Re-processing a page

`collect_papers.py --status … --clear-unprocessed` (the subagent's step 0 in
`groups/main/CLAUDE.md`) does not cover two runs of the same paper at once: the
second can clear what the first has uploaded so far, and the page ends up with both
copies for `heal_verify` to dedup. And a genuinely short paper (3+ figures, at most
4 sections, under 4,000 characters) reads as unfinished to both the audit and the
status, so a request re-translates it and the list never comes.
