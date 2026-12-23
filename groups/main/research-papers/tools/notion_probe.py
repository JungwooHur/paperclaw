#!/usr/bin/env python3
"""Records Notion's answers to `notion_api`'s operations, in a scratch page.

  tools/notion_probe.py --page <scratch-page-id> [--out <fixture.json>]

Run by hand, with NOTION_TOKEN set for an integration that can edit the
scratch page. `run` performs each operation once, and archives one block a
second time: it creates a child page of the scratch page, makes every other
write inside it, a child database included, and archives it last, even after a
failed step. Nothing else under the scratch page is read or changed.

Written to `--out` (default `tests/notion_probe.json`):

  {"version": <Notion API version>,
   "exchanges": [{"request": {"method", "path", "body"},
                  "answer": <JSON> | "refused": {"status", "code", "message"}}]}

one exchange per request answered or refused, in order, keeping only what
`scrub` keeps: the structure, the kinds of values and a few named strings. A
rate limit, a server error or a lost answer that the client sends again is left
out. The scratch page's id is never printed or stored.
"""
import argparse
import datetime
import json
import os
import re
import struct
import sys
import traceback
import urllib.request
import uuid
import zlib

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SCRIPTS)

import descent  # noqa: E402  (path set above)
import notion_api  # noqa: E402
import notion_upload  # noqa: E402
import save_qa_callout  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    SCRIPTS))), "tests", "notion_probe.json")
MANY = 101  # Children appended in one operation: more than one request takes.
TITLE = "notion_api probe"  # The title of the probe's own page.

URL = re.compile(r"https?://[^\s\"'`<>)]+")
ID = re.compile(r"\b[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?"
                r"[0-9a-f]{12}\b", re.IGNORECASE)
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
                  r"(?:Z|[+-]\d{2}:\d{2})?")
# Keys under which a recorded string is kept as it is.
KEPT = ("object", "type", "method", "code", "status", "color", "language")
# Places in an exchange whose text is kept, with ids, URLs and times replaced.
TEXTS = (("request", "path"),)
# The place of a refusal's message, kept as text when its code is `TEXT_CODE`.
MESSAGE = ("refused", "message")
TEXT_CODE = "validation_error"
# The place of a refusal's HTTP status, the one number kept.
STATUS = ("refused", "status")

ANSWER = """# Heading one

## Heading two

### Heading three

A paragraph with **bold** text and inline math $x^2 + y^2 = z^2$.

- a bullet
- a bullet with $\\alpha$

1. first
2. second

> a quote

```python
print("code")
```

```math
E = m c^2
```

---

| a | b |
|---|---|
| 1 | 2 |
"""


def scrub(exchange: dict, ids: dict) -> dict:
    """A recorded exchange with no value of the workspace left in it.

    Args:
        exchange: `{"request": ..., "answer": ...}` or
            `{"request": ..., "refused": ...}`.
        ids: Each id seen, without dashes and in lower case, mapped to its
            placeholder `<id-N>`; extended with the ids `exchange` holds.

    Returns:
        `exchange` with every leaf replaced but null and booleans: a string
        stays under a `KEPT` key, and keeps its text at a `TEXTS` place and at
        `MESSAGE` for a `TEXT_CODE` refusal (`scrub_text`); any other string
        becomes its id's `<id-N>`, `<url>`, `<time>` or `<text>`; a number
        becomes 0, but at `STATUS`.
    """
    texts = TEXTS
    if "refused" in exchange and exchange["refused"]["code"] == TEXT_CODE:
        texts += (MESSAGE,)
    return _scrub(exchange, (), ids, texts)


def _scrub(value, where, ids, texts):
    if isinstance(value, dict):
        return {k: _scrub(v, where + (k,), ids, texts)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, where, ids, texts) for v in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value if where == STATUS else 0
    if where in texts:
        return scrub_text(value, ids)
    if where and where[-1] in KEPT:
        return value
    if ID.fullmatch(value):
        return _placeholder(value, ids)
    if URL.fullmatch(value):
        return "<url>"
    if TIME.fullmatch(value):
        return "<time>"
    return "<text>"


def scrub_text(text: str, ids: dict) -> str:
    """`text` with each id its `<id-N>` (`scrub`), each URL `<url>` and each
    time `<time>`."""
    text = URL.sub("<url>", text)
    text = ID.sub(lambda m: _placeholder(m.group(), ids), text)
    return TIME.sub("<time>", text)


def _placeholder(found, ids):
    key = found.replace("-", "").lower()
    return ids.setdefault(key, f"<id-{len(ids) + 1}>")


def shape_diff(recorded, replayed, where: str = "$") -> list:
    """Where two JSON values differ in shape: keys, types and list lengths.

    Returns:
        One line per difference, naming its place from `where`; empty when
        the shapes agree, whatever the values.
    """
    kinds = (_kind(recorded), _kind(replayed))
    if kinds[0] != kinds[1]:
        return [f"{where}: recorded {kinds[0]}, replayed {kinds[1]}"]
    if isinstance(recorded, dict):
        out = []
        for key in {**recorded, **replayed}:
            if key not in replayed:
                out.append(f"{where}.{key}: only recorded")
            elif key not in recorded:
                out.append(f"{where}.{key}: only replayed")
            else:
                out += shape_diff(recorded[key], replayed[key],
                                  f"{where}.{key}")
        return out
    if isinstance(recorded, list):
        out = []
        if len(recorded) != len(replayed):
            out.append(f"{where}: recorded {len(recorded)} items, "
                       f"replayed {len(replayed)}")
        for n, (a, b) in enumerate(zip(recorded, replayed)):
            out += shape_diff(a, b, f"{where}[{n}]")
        return out
    return []


def _kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__.replace("str", "string")


class Recorder:
    """A transport that records each exchange of another one, scrubbed.

    Attributes:
        exchanges: The requests answered or refused, scrubbed, in order.
        resent: How many rate limits, server errors and lost answers passed
            through unrecorded.
        ids: The placeholder of each id seen, as `scrub` takes it.
    """

    def __init__(self, inner):
        self.inner = inner
        self.exchanges = []
        self.resent = 0
        self.ids = {}

    def send(self, method: str, path: str, body: dict | None) -> dict:
        request = {"method": method, "path": path, "body": body}
        try:
            answer = self.inner.send(method, path, body)
        except notion_api.Refused as err:
            if err.status == 429 or err.status >= 500:
                self.resent += 1
                raise
            self._record(request, refused={
                "status": err.status, "code": err.code, "message": err.message})
            raise
        except notion_api.NoResponse:
            self.resent += 1
            raise
        self._record(request, answer=answer)
        return answer

    def _record(self, request, **outcome):
        self.exchanges.append(scrub({"request": request, **outcome}, self.ids))


def _text(content):
    return {"type": "text", "text": {"content": content}}


def _link(content, url):
    return {"type": "text", "text": {"content": content, "link": {"url": url}}}


def _para(*spans):
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": list(spans)}}


def _descent_state(page_id):
    return {"version": descent.STATE_VERSION,
            "target": {"title": "Probe", "page_id": page_id},
            "nodes": [
                {"id": "n1", "status": "passed", "thesis": "a passed layer",
                 "restatement": "a restatement", "mermaid": "graph TD; A-->B",
                 "evidence": {"page": "a block", "source": "section 1"}},
                {"id": "n2", "status": "frontier", "axis": "why",
                 "label": "an open branch"},
                {"id": "n3", "status": "closed", "exit": "owned",
                 "label": "a closed branch"}],
            "findings": [{"source": "section 1", "says": "a finding",
                          "block": page_id}]}


def _expect_refusal(write) -> None:
    """Performs `write`; fails when Notion takes it, or answers it with a
    rate limit or a server error."""
    try:
        write()
    except notion_api.Refused as err:
        if err.status == 429 or err.status >= 500:
            raise
        return
    raise RuntimeError("Notion took a write it was expected to refuse")


def run(scratch_id: str, send_file) -> None:
    """Performs each operation of `notion_api` once, and archives one block
    a second time, inside `scratch_id`.

    The probe's own page, created under `scratch_id`, holds every other write
    and is archived last, whether or not the steps between succeed. When a
    step fails, its failure is raised, with a failed archive's in a note.
    When creating the probe's page gets no answer, the `OutcomeUnknown` says
    in a note that a page titled `TITLE` may remain under `scratch_id`.

    Args:
        scratch_id: The page under which the probe's own page is created.
        send_file: Sends the probe image to a started upload; takes the
            upload `notion_api.start_upload` returned.
    """
    notion_api.me()
    try:
        probe = notion_api.create_page(
            {"page_id": scratch_id}, {"title": [_text(TITLE)]},
            [_para(_text("created with the page"))])
    except notion_api.OutcomeUnknown as err:
        err.add_note(f"a page titled {TITLE!r} may remain under the scratch "
                     f"page")
        raise
    try:
        _operate(probe["id"], send_file)
    except BaseException as step:
        try:
            notion_api.archive_page(probe["id"])
        except Exception as cleanup:
            step.add_note(f"the probe's page was not archived: "
                          f"{type(cleanup).__name__}: {cleanup}")
        raise
    notion_api.archive_page(probe["id"])


def _operate(page_id, send_file):
    """The operations `run` performs inside the probe's own page."""
    notion_api.page(page_id)

    upload = notion_api.start_upload("probe.png", "image/png")
    send_file(upload)
    image = notion_upload.image_block(upload["id"])
    image["image"]["caption"] = [_text("Figure 1: a probe image")]
    notion_api.append(page_id, [
        save_qa_callout.build_callout("a probe question?", ANSWER),
        *descent.render_blocks(_descent_state(page_id)),
        _para(_text("plain "), _link("linked", "https://example.com/")),
        image])
    blocks = notion_api.children(page_id)
    callout = next(b for b in blocks if b["type"] == "callout")
    toggle, = notion_api.children(callout["id"])
    notion_api.children(toggle["id"])
    first = blocks[0]
    notion_api.block(first["id"])
    notion_api.update_block(first["id"], {"paragraph": {
        "rich_text": [_text("updated in place")]}})
    figure = next(b for b in blocks if b["type"] == "image")
    notion_api.update_block(figure["id"], {"image": {
        "caption": [_text("Figure 1: a changed caption")]}})
    archived, deleted = notion_api.append(
        page_id, [_para(_text("to archive")), _para(_text("to delete"))],
        after=first["id"])
    notion_api.archive_block(archived["id"])
    _expect_refusal(lambda: notion_api.transport.send(
        "PATCH", f"/blocks/{archived['id']}", {"archived": True}))
    notion_api.delete_block(deleted["id"])

    holder, = notion_api.append(page_id, [{
        "object": "block", "type": "toggle",
        "toggle": {"rich_text": [_text(f"{MANY} children")]}}])
    notion_api.append(holder["id"], [
        {"object": "block", "type": "divider", "divider": {}}] * MANY)
    notion_api.children(holder["id"])

    database = notion_api.transport.send("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": page_id},
        "title": [_text("probe database")],
        "properties": {"Name": {"title": {}}, "URL": {"url": {}},
                       "Notes": {"rich_text": {}}, "Year": {"number": {}},
                       "Venue": {"select": {}}, "Areas": {"multi_select": {}}}})
    row = notion_api.create_page({"database_id": database["id"]}, {
        "Name": {"title": [_text("a row")]},
        "URL": {"url": "https://example.com/"},
        "Notes": {"rich_text": [_text("a note")]},
        "Year": {"number": 2026},
        "Venue": {"select": {"name": "a venue"}},
        "Areas": {"multi_select": [{"name": "an area"},
                                   {"name": "another area"}]}})
    notion_api.update_page(row["id"], {
        "Name": {"title": [_text("an updated row")]},
        "URL": {"url": "https://example.org/"},
        "Notes": {"rich_text": [_text("an updated note")]},
        "Year": {"number": 2027},
        "Venue": {"select": {"name": "another venue"}},
        "Areas": {"multi_select": [{"name": "an area"}]}})
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        hours=1)
    notion_api.query(database["id"], filter={
        "timestamp": "last_edited_time",
        "last_edited_time": {"on_or_after": since.replace(
            microsecond=0).isoformat()}}, sorts=[
        {"timestamp": "last_edited_time", "direction": "descending"}])

    _expect_refusal(lambda: notion_api.append(
        page_id, [_para(_text("x" * 2001))]))
    _expect_refusal(lambda: notion_api.append(
        page_id, [_para(*[_text("x")] * 101)]))
    notion_api.append(page_id, [{"object": "block", "type": "equation",
                                 "equation": {"expression": "x" * 1001}}])
    _expect_refusal(lambda: notion_api.append(page_id, [_para(
        {"type": "equation", "equation": {"expression": "x" * 2001}})]))


def _png() -> bytes:
    """A one-pixel PNG image."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x30\x60\x90"))
            + chunk(b"IEND", b""))


def _send_png(upload: dict) -> None:
    """Sends `_png()` to a started upload as Notion's multipart form."""
    boundary = uuid.uuid4().hex
    data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"probe.png\"\r\nContent-Type: image/png\r\n\r\n"
            ).encode() + _png() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        upload["upload_url"], data=data, method="POST",
        headers=notion_api.headers(
            f"multipart/form-data; boundary={boundary}"))
    with urllib.request.urlopen(req, timeout=notion_api.SEND_TIMEOUT) as resp:
        status = json.load(resp)["status"]
    if status != "uploaded":
        raise RuntimeError(f"the probe image's upload ended {status!r}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--page", required=True,
                    help="the scratch page's id; never printed or stored")
    ap.add_argument("--out", default=FIXTURE, help="where the fixture goes")
    args = ap.parse_args(argv)
    recorder = Recorder(notion_api.Http())
    notion_api.transport = recorder
    try:
        run(args.page, _send_png)
    except Exception as err:
        trace = "".join(traceback.format_exception(err))
        raise SystemExit(f"probe failed:\n{scrub_text(trace, recorder.ids)}")
    text = json.dumps({"version": notion_api.VERSION,
                       "exchanges": recorder.exchanges},
                      ensure_ascii=False, indent=1) + "\n"
    folded = text.replace("-", "").lower()
    if any(i in folded for i in [*recorder.ids,
                                 args.page.replace("-", "").lower()]):
        raise SystemExit("an id survived scrubbing; nothing written")
    tmp = f"{args.out}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, args.out)
    print(f"{len(recorder.exchanges)} exchanges written to {args.out} "
          f"({recorder.resent} resent)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
