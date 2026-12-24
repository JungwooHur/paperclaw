"""A Notion workspace held in memory, behind `notion_api`'s operations.

`InMemoryPage` is a transport for `notion_api`: its `send(method, path, body)`
answers one request the way Notion does, so the client's paging, batching,
retry and spacing run above it unchanged. It holds one page, `page_id`, seeded
with blocks, and whatever requests create.
"""
import copy
import datetime
import itertools
import re
import urllib.parse
import uuid

import notion_api

MAX_ARRAY = 100  # Elements of one array in a request.
MAX_TEXT = 2000  # UTF-16 code units of one text content or inline equation.
DEFAULT_PAGE_SIZE = 100

ANNOTATIONS = {"bold": False, "italic": False, "strikethrough": False,
               "underline": False, "code": False, "color": "default"}
HEADINGS = {"heading_1", "heading_2", "heading_3"}
COLORED = HEADINGS | {"paragraph", "bulleted_list_item", "numbered_list_item",
                      "quote", "toggle", "callout"}
BLOCK_KINDS = COLORED | {"code", "equation", "divider", "image"}
RICH = ("rich_text", "caption", "title")
# The end of the place of a text content or an inline equation's expression.
BOUNDED = re.compile(r"\.text\.content$|\.(%s)\[\d+\]\.equation\.expression$"
                     % "|".join(RICH))
# The end of the place of an equation block's content in a request.
EQUATION_BLOCK = re.compile(r"children\[\d+\]\.equation$")
# The end of the place of an inline equation's content in a request.
INLINE_EQUATION = re.compile(r"\.(%s)\[\d+\]\.equation$" % "|".join(RICH))
# A property's value, by type, on a page that never set it.
EMPTY_PROPERTY = {"title": [], "rich_text": [], "url": None, "number": None,
                  "select": None, "multi_select": []}
# A property type a write takes, and its configuration in a database's schema.
SCHEMA = {"title": {}, "rich_text": {}, "url": {},
          "number": {"format": "number"}, "select": {"options": []},
          "multi_select": {"options": []}}
FAILURES = ("rate_limit", "server_error", "dropped", "conflict", "not_found",
            "validation_error")
# Failures Notion answers without applying the request.
UNAPPLIED = ("rate_limit", "conflict", "not_found", "validation_error")
# Keys under which a request names an object by its id.
ID_KEYS = ("id", "after", "page_id", "database_id", "block_id", "start_cursor")
# The integration's own user id, the same on every page.
BOT_ID = str(uuid.UUID(int=1))
# (property type, condition) of each property filter a query applies.
PROPERTY_FILTERS = {("url", "contains"), ("url", "equals"),
                    ("title", "contains")}


def text(content: str, **annotations) -> dict:
    """A text span as Notion takes it in a write, with `annotations` if any."""
    span = {"type": "text", "text": {"content": content}}
    if annotations:
        span["annotations"] = annotations
    return span


def para(*spans: dict, children: list | None = None) -> dict:
    """A paragraph of `spans` as Notion takes it in a write, holding
    `children` if any."""
    block = {"object": "block", "type": "paragraph",
             "paragraph": {"rich_text": list(spans)}}
    if children:
        block["paragraph"]["children"] = children
    return block


def heading(content: str, level: int = 1) -> dict:
    """A heading of `level` reading `content`, as Notion takes it in a
    write."""
    kind = f"heading_{level}"
    return {"object": "block", "type": kind,
            kind: {"rich_text": [text(content)]}}


def plain(block: dict) -> str:
    """The text of a block as Notion reads it."""
    return _plain(block[block["type"]]["rich_text"])


def texts(blocks: list) -> list:
    """The `plain` text of each block."""
    return [plain(b) for b in blocks]


def paper_row(url: str | None) -> dict:
    """A paper's properties as Notion reads them: an empty title and a
    `Paper URL` holding `url`."""
    return {"title": _property("title", "title"),
            "Paper URL": {"id": "url", "type": "url", "url": url}}


def layout(page: "InMemoryPage") -> list:
    """Each top-level block of `page`, read through `notion_api`: an image as
    its caption's text, any other block as its id."""
    return [_plain(b["image"]["caption"]) if b["type"] == "image" else b["id"]
            for b in notion_api.children(page.page_id)]


def uploaded_as(image: dict) -> str:
    """The name of the file an image block, as the page reads it, was
    uploaded as."""
    return image["image"]["file"]["url"].rsplit("/", 1)[1]


class InMemoryPage:
    """Blocks, pages, databases and file uploads, answering Notion's requests.

    Attributes:
        page_id: The id of the page seeded with blocks.
    """

    def __init__(self, blocks=(), properties=None):
        """A page holding `blocks`, nested children inside the type object.

        A block given with its own `id` is held as Notion reads it, of any
        kind; any other is given as Notion takes it in a write. `properties`
        are the page's, of any type, as Notion reads them; an empty title when
        None.
        """
        self._ids = (str(uuid.UUID(int=n)) for n in itertools.count(2))
        self._blocks = {}  # id -> block as Notion reads it, less has_children
        self._pages = {}
        self._databases = {}
        self._rows = {}  # database id -> its page ids, in creation order
        self._uploads = {}
        self._children = {}  # page or block id -> child ids, archived included
        # (kind, applied, matches) of each failure set and not yet met, in the
        # order set
        self._failures = []
        self._refused_files = []  # `refuse_files` matchers, in the order set
        # (matches, change) of each `meanwhile` change not yet made
        self._meanwhile = []
        self.bot_id = BOT_ID
        self._workspace_id = next(self._ids)
        self.page_id = next(self._ids)
        self._add_page(self.page_id, {"type": "workspace", "workspace": True},
                       {"title": _property("title", "title")}
                       if properties is None else copy.deepcopy(properties))
        staged = []
        ref = {"type": "page_id", "page_id": self.page_id}
        self._children[self.page_id] = [
            self._seed(b, ref, staged) for b in blocks]
        self._commit(staged)

    def fail_next(self, kind: str, applied: bool = False) -> None:
        """Makes the next request fail as `kind`, one of `FAILURES`, after
        applying it when `applied`."""
        self.fail_when(kind, lambda method, path: True, applied)

    def fail_next_append(self, kind: str, applied: bool = False) -> None:
        """Makes the next append fail as `fail_next` does; the requests before
        it are answered."""
        self.fail_when(kind, _appends, applied)

    def fail_when(self, kind: str, matches, applied: bool = False) -> None:
        """Makes the first request that `matches(method, path)` accepts fail
        as `fail_next` does; the requests before it are answered.

        Failures set and not yet met wait in the order set; a request meets
        the first whose `matches` accepts it, and only those before that one
        see it.

        Raises:
            ValueError: `kind` is not one of `FAILURES`, or is one of
                `UNAPPLIED` with `applied`.
        """
        if kind not in FAILURES:
            raise ValueError(f"no failure {kind!r}; one of {FAILURES}")
        if kind in UNAPPLIED and applied:
            raise ValueError(f"Notion applies nothing it answers as {kind}")
        self._failures.append((kind, applied, matches))

    def meanwhile(self, matches, change) -> None:
        """Makes `change()`, another writer's edit, just before answering the
        first request that `matches(method, path)` accepts."""
        self._meanwhile.append((matches, change))

    def finish_upload(self, upload_id: str) -> None:
        """Marks a started file upload as sent."""
        self._uploads[upload_id]["status"] = "uploaded"

    def refuse_files(self, matches) -> None:
        """Makes the file send of each file whose path `matches(path)` accepts
        answer `failed`, its upload left unsent."""
        self._refused_files.append(matches)

    def take_file(self, upload_id: str, path: str) -> str:
        """The status the file send of `path` to a started upload answers:
        `failed` for a file `refuse_files` names, else `uploaded`, the upload
        then sent."""
        if any(matches(path) for matches in self._refused_files):
            return "failed"
        self.finish_upload(upload_id)
        return "uploaded"

    def send(self, method: str, path: str, body: dict | None) -> dict:
        """Answers one request as Notion does.

        Raises:
            notion_api.Refused: Notion would refuse it, or a rate limit, a
                server error, a conflict or a not found was set to fail it.
            notion_api.NoResponse: A dropped connection was set to fail it.
        """
        request = f"{method} {path}"
        due = next((m for m in self._meanwhile if m[0](method, path)), None)
        if due:
            self._meanwhile.remove(due)
            due[1]()
        failure = next((f for f in self._failures if f[2](method, path)), None)
        if failure:
            self._failures.remove(failure)
        if failure and not failure[1]:
            raise _failure(request, failure[0])
        answer = self._answer(request, method, path, copy.deepcopy(body))
        if failure:
            raise _failure(request, failure[0])
        return copy.deepcopy({**answer, "request_id": next(self._ids)})

    def _answer(self, request, method, path, body):
        url = urllib.parse.urlsplit(path)
        params = _ids_in(dict(urllib.parse.parse_qsl(url.query)))
        if body is not None:
            _validate(request, body, "body")
            body = _ids_in(body)
        match method, [_canonical(s) for s in url.path.strip("/").split("/")]:
            case "GET", ["users", "me"]:
                return self._me()
            case "GET", ["pages", page_id]:
                return self._page(request, page_id)
            case "PATCH", ["pages", page_id]:
                return self._update_page(request, page_id, body)
            case "POST", ["pages"]:
                return self._create_page(request, body)
            case "POST", ["databases"]:
                return self._create_database(request, body)
            case "POST", ["databases", database_id, "query"]:
                return self._query(request, database_id, body)
            case "GET", ["blocks", block_id]:
                return self._view(self._block(request, block_id))
            case "PATCH", ["blocks", block_id]:
                if block_id in self._pages:
                    raise notion_api.Refused(
                        request, 400, "validation_error",
                        "Updating a page via the blocks endpoint unsupported. "
                        "Call patch /v1/pages/:page_id instead")
                return self._update_block(request, block_id, body)
            case "DELETE", ["blocks", block_id]:
                return self._update_block(request, block_id, {"archived": True})
            case "GET", ["blocks", block_id, "children"]:
                self._container(request, block_id)
                if block_id in self._pages and (
                        self._pages[block_id]["archived"]):
                    raise _not_found(request, "block", block_id)
                kids = [self._view(self._blocks[i])
                        for i in self._children[block_id]
                        if not self._blocks[i]["archived"]]
                return {**_listing(request, kids, params), "type": "block",
                        "block": {}}
            case "PATCH", ["blocks", block_id, "children"]:
                return self._append(request, block_id, body)
            case "POST", ["file_uploads"]:
                return self._start_upload(body)
        raise NotImplementedError(
            f"the in-memory page does not answer {request}")

    def _me(self):
        return {"object": "user", "id": self.bot_id,
                "name": "In-memory integration",
                "avatar_url": "https://files.in-memory.test/avatar.png",
                "type": "bot", "bot": {
                    "owner": {"type": "workspace", "workspace": True},
                    "workspace_name": "In-memory workspace",
                    "workspace_id": self._workspace_id,
                    "workspace_limits": {
                        "max_file_upload_size_in_bytes": 5 * 2 ** 20}}}

    def _stamps(self):
        now = _now()
        user = {"object": "user", "id": self.bot_id}
        return {"created_time": _stamp(now), "last_edited_time": _stamp(now),
                "created_by": user, "last_edited_by": dict(user)}

    def _page(self, request, page_id):
        if page_id not in self._pages:
            raise _not_found(request, "page", page_id)
        return self._pages[page_id]

    def _block(self, request, block_id):
        if block_id not in self._blocks:
            raise _not_found(request, "block", block_id)
        return self._blocks[block_id]

    def _container(self, request, block_id):
        if block_id not in self._pages:
            self._block(request, block_id)

    def _view(self, block):
        kids = self._children.get(block["id"], [])
        return {**block, "has_children": any(
            not self._blocks[i]["archived"] for i in kids)}

    def _parent_ref(self, parent_id):
        if parent_id in self._pages:
            return {"type": "page_id", "page_id": parent_id}
        return {"type": "block_id", "block_id": parent_id}

    def _seed(self, payload, parent, staged):
        """Holds a seeded block with its own `id` as given, its nested
        children seeded alike, or stages any other as written; returns its
        id."""
        if "id" not in payload:
            return self._build("seed", payload, parent, staged)
        block_id, kind = _canonical(payload["id"]), payload["type"]
        if block_id in self._blocks:
            raise ValueError(f"two seeded blocks have the id {block_id}")
        content = dict(payload[kind])
        nested = content.pop("children", [])
        self._blocks[block_id] = {
            "object": "block", "parent": parent, **self._stamps(),
            "archived": False, "in_trash": False,
            **{k: v for k, v in payload.items() if k != "has_children"},
            "id": block_id, kind: content}
        ref = {"type": "block_id", "block_id": block_id}
        self._children[block_id] = [self._seed(c, ref, staged)
                                    for c in nested]
        return block_id

    def _build(self, request, payload, parent, staged):
        """Stages a written block and its nested children; returns its id."""
        kinds = [k for k in payload if k not in ("object", "type")]
        if len(kinds) != 1 or payload.get("type", kinds[0]) != kinds[0]:
            raise notion_api.Refused(request, 400, "validation_error",
                                     f"a block should name one type: {payload}")
        kind = kinds[0]
        if kind not in BLOCK_KINDS:
            raise NotImplementedError(
                f"the in-memory page writes no {kind} blocks")
        content = dict(payload[kind])
        nested = content.pop("children", [])
        content = self._content(request, kind, content)
        block_id = next(self._ids)
        ref = {"type": "block_id", "block_id": block_id}
        kids = [self._build(request, c, ref, staged) for c in nested]
        staged.append(({"object": "block", "id": block_id, "parent": parent,
                        **self._stamps(), "archived": False, "in_trash": False,
                        "type": kind, kind: content}, kids))
        return block_id

    def _commit(self, staged):
        for block, kids in staged:
            self._blocks[block["id"]] = block
            self._children[block["id"]] = kids

    def _content(self, request, kind, content):
        content = _rich_fields(content)
        if kind in COLORED:
            content.setdefault("color", "default")
        if kind in HEADINGS:
            content.setdefault("is_toggleable", False)
        if kind == "paragraph":
            content.setdefault("icon", None)
        if kind == "code":
            content.setdefault("caption", [])
        if kind == "image":
            content = self._image(request, content)
        return content

    def _image(self, request, content):
        image = {"caption": content.get("caption", [])}
        if content["type"] == "external":
            return {**image, "type": "external",
                    "external": content["external"]}
        if content["type"] != "file_upload":
            raise NotImplementedError(f"the in-memory page writes no "
                                      f"{content['type']} images")
        upload_id = content["file_upload"]["id"]
        upload = self._uploads.get(upload_id)
        if upload is None or upload["status"] != "uploaded":
            raise notion_api.Refused(
                request, 400, "validation_error",
                f"File upload with ID: {upload_id} has not been uploaded.")
        return {**image, "type": "file", "file": {
            "url": f"https://files.in-memory.test/{upload_id}/"
                   f"{upload['filename']}",
            "expiry_time": _stamp(_now() + datetime.timedelta(hours=1))}}

    def _append(self, request, parent_id, body):
        """Appends `body`'s children; answers the blocks created and, after a
        child, every sibling that follows them."""
        self._container(request, parent_id)
        siblings = self._children[parent_id]
        at = len(siblings)
        if "after" in body:
            if body["after"] not in siblings:
                raise notion_api.Refused(
                    request, 400, "validation_error",
                    f"body.after: {body['after']} is not a child of "
                    f"{parent_id}.")
            at = siblings.index(body["after"]) + 1
        staged = []
        ref = self._parent_ref(parent_id)
        made = [self._build(request, c, ref, staged) for c in body["children"]]
        self._commit(staged)
        siblings[at:at] = made
        answered = made + ([i for i in siblings[at + len(made):]
                            if not self._blocks[i]["archived"]]
                           if "after" in body else [])
        return {"object": "list", "results": [self._view(self._blocks[i])
                                              for i in answered],
                "next_cursor": None, "has_more": False, "type": "block",
                "block": {}}

    def _update_block(self, request, block_id, body):
        block = self._block(request, block_id)
        _writable(request, block, body)
        changes = {}
        for key, value in body.items():
            if key == "archived":
                changes["archived"] = changes["in_trash"] = value
            elif key == block["type"]:
                if key not in BLOCK_KINDS:
                    raise NotImplementedError(
                        f"the in-memory page writes no {key} blocks")
                changes[key] = {**block[key], **_rich_fields(value)}
            else:
                raise notion_api.Refused(
                    request, 400, "validation_error",
                    f"body.{key} does not match the block's type "
                    f"{block['type']}.")
        block.update(changes, last_edited_time=_stamp(_now()))
        return self._view(block)

    def _update_page(self, request, page_id, body):
        page = self._page(request, page_id)
        _writable(request, page, body)
        self._set_properties(request, page["properties"],
                             body.get("properties", {}))
        if "archived" in body:
            page["archived"] = page["in_trash"] = body["archived"]
            if page_id in self._blocks:
                self._blocks[page_id]["archived"] = body["archived"]
                self._blocks[page_id]["in_trash"] = body["archived"]
        page["last_edited_time"] = _stamp(_now())
        return page

    def _add_page(self, page_id, parent, properties):
        self._pages[page_id] = {
            "object": "page", "id": page_id, **self._stamps(), "cover": None,
            "icon": None, "parent": parent, "archived": False,
            "in_trash": False, "is_archived": False, "is_locked": False,
            "properties": properties,
            "url": f"https://www.notion.so/{page_id.replace('-', '')}",
            "public_url": None}
        self._children[page_id] = []

    def _create_page(self, request, body):
        parent = body["parent"]
        if "page_id" in parent:
            parent_id = parent["page_id"]
            self._page(request, parent_id)
            properties = {"title": _property("title", "title")}
        elif "database_id" in parent:
            parent_id = parent["database_id"]
            if parent_id not in self._databases:
                raise _not_found(request, "database", parent_id)
            properties = {name: _property(p["id"], p["type"]) for name, p
                          in self._databases[parent_id]["properties"].items()}
        else:
            raise NotImplementedError(
                f"the in-memory page takes no parent {parent}")
        self._set_properties(request, properties, body["properties"])
        page_id = next(self._ids)
        staged = []
        ref = {"type": "page_id", "page_id": page_id}
        kids = [self._build(request, c, ref, staged)
                for c in body.get("children", [])]
        self._commit(staged)
        self._add_page(page_id, {"type": next(iter(parent)), **parent},
                       properties)
        self._children[page_id] = kids
        if "database_id" in parent:
            self._rows[parent_id].append(page_id)
        else:
            self._add_child(parent_id, page_id, "child_page", _plain(
                properties["title"]["title"]))
        return self._pages[page_id]

    def _add_child(self, parent_id, child_id, kind, title):
        self._blocks[child_id] = {
            "object": "block", "id": child_id,
            "parent": {"type": "page_id", "page_id": parent_id},
            **self._stamps(), "archived": False, "in_trash": False,
            "type": kind, kind: {"title": title}}
        self._children[parent_id].append(child_id)

    def _set_properties(self, request, properties, given):
        values = {}
        for name, value in given.items():
            if name not in properties:
                raise notion_api.Refused(
                    request, 400, "validation_error",
                    f"{name} is not a property that exists.")
            kind = properties[name]["type"]
            if kind not in SCHEMA:
                raise NotImplementedError(
                    f"the in-memory page writes no {kind} properties")
            raw = value if isinstance(value, list) else value[kind]
            values[name] = self._property_value(kind, raw)
        for name, value in values.items():
            properties[name][properties[name]["type"]] = value

    def _property_value(self, kind, raw):
        """A written property value as Notion reads it back."""
        if kind == "select":
            return raw and self._option(raw)
        if kind == "multi_select":
            return [self._option(option) for option in raw]
        return _rich_fields({kind: raw})[kind]

    def _option(self, option):
        return {"id": next(self._ids), "name": option["name"],
                "color": "default"}

    def _create_database(self, request, body):
        parent_id = body["parent"]["page_id"]
        self._page(request, parent_id)
        schema = {}
        for n, (name, spec) in enumerate(body["properties"].items()):
            kind, = spec
            if kind not in SCHEMA:
                raise NotImplementedError(
                    f"the in-memory page writes no {kind} properties")
            schema[name] = {"id": "title" if kind == "title" else f"prop{n}",
                            "name": name, "description": None, "type": kind,
                            kind: copy.deepcopy(SCHEMA[kind])}
        database_id = next(self._ids)
        title = _rich_fields({"title": body["title"]})["title"]
        self._databases[database_id] = {
            "object": "database", "id": database_id, "cover": None,
            "icon": None, **self._stamps(), "title": title, "description": [],
            "is_inline": False, "database_type": None, "properties": schema,
            "parent": {"type": "page_id", "page_id": parent_id},
            "url": f"https://www.notion.so/{database_id.replace('-', '')}",
            "public_url": None, "archived": False, "in_trash": False}
        self._rows[database_id] = []
        self._add_child(parent_id, database_id, "child_database", _plain(title))
        return self._databases[database_id]

    def _query(self, request, database_id, body):
        if database_id not in self._databases:
            raise _not_found(request, "database", database_id)
        order = {p: n for n, p in enumerate(self._rows[database_id])}
        rows = [self._pages[p] for p in order if not self._pages[p]["archived"]]
        if "filter" in body:
            name = body["filter"].get("property")
            if name is not None and (
                    name not in self._databases[database_id]["properties"]):
                raise notion_api.Refused(
                    request, 400, "validation_error",
                    f"Could not find property with name or id: {name}")
            rows = [r for r in rows if _admits(body["filter"], r)]
        for sort in reversed(body.get("sorts", [])):
            if "timestamp" not in sort:
                raise NotImplementedError(
                    f"the in-memory page sorts by no {sort}")
            rows.sort(key=lambda r: (r[sort["timestamp"]], order[r["id"]]),
                      reverse=sort["direction"] == "descending")
        return {**_listing(request, rows, body), "type": "page_or_database",
                "page_or_database": {}}

    def _start_upload(self, body):
        upload_id = next(self._ids)
        now = _now()
        self._uploads[upload_id] = {
            "object": "file_upload", "id": upload_id,
            "created_time": _stamp(now),
            "created_by": {"id": self.bot_id, "type": "bot"},
            "last_edited_time": _stamp(now),
            "expiry_time": _stamp(now + datetime.timedelta(hours=1)),
            "upload_url": f"{notion_api.API}/file_uploads/{upload_id}/send",
            "archived": False, "in_trash": False, "status": "pending",
            "filename": body["filename"], "content_type": body["content_type"],
            "content_length": None}
        return self._uploads[upload_id]


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _stamp(moment):
    """A time as Notion writes it: UTC, to the minute."""
    return moment.strftime("%Y-%m-%dT%H:%M:00.000Z")


def _time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def _property(property_id, kind):
    return {"id": property_id, "type": kind, kind: EMPTY_PROPERTY[kind]}


def _canonical(text):
    """`text` with dashes, as Notion writes an id, when it is an id with or
    without them; any other text as it is."""
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return text


def _ids_in(value, key=None):
    """`value` with each string under an `ID_KEYS` key `_canonical`."""
    if isinstance(value, dict):
        return {k: _ids_in(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_ids_in(v) for v in value]
    if key in ID_KEYS and isinstance(value, str):
        return _canonical(value)
    return value


def _plain(spans):
    return "".join(s["plain_text"] for s in spans)


def _span(span):
    """A written rich text element as Notion reads it back."""
    if "text" in span:
        content, link = span["text"]["content"], span["text"].get("link")
        out = {"type": "text", "text": {"content": content, "link": link},
               "plain_text": content, "href": link and link["url"]}
    elif "equation" in span:
        expression = span["equation"]["expression"]
        out = {"type": "equation", "equation": {"expression": expression},
               "plain_text": expression, "href": None}
    else:
        raise NotImplementedError(
            f"the in-memory page writes no rich text {span}")
    out["annotations"] = {**ANNOTATIONS, **span.get("annotations", {})}
    return out


def _rich_fields(fields):
    out = {k: [_span(s) for s in v] if k in RICH else v
           for k, v in fields.items()}
    if "rich_text" in out:
        out["rich_text"] = _merged(out["rich_text"])
    return out


def _merged(spans):
    """`spans` with each run of adjacent text spans that carry the same
    annotations and no link joined into one, as Notion reads them back."""
    out = []
    for span in spans:
        if out and _joinable(out[-1]) and _joinable(span) and (
                out[-1]["annotations"] == span["annotations"]):
            joined = out[-1]["text"]["content"] + span["text"]["content"]
            out[-1]["text"]["content"] = out[-1]["plain_text"] = joined
        else:
            out.append(span)
    return out


def _joinable(span):
    return span["type"] == "text" and span["text"]["link"] is None


def _validate(request, value, where):
    """Refuses, as Notion does, an array over `MAX_ARRAY` elements, a text
    content or an inline equation's expression over `MAX_TEXT` UTF-16 code
    units, an equation block with no expression and an inline equation with
    an empty one."""
    if isinstance(value, list):
        _bound(request, where, len(value), MAX_ARRAY)
        for n, item in enumerate(value):
            _validate(request, item, f"{where}[{n}]")
    elif isinstance(value, dict):
        if EQUATION_BLOCK.search(where) and "expression" not in value:
            raise notion_api.Refused(
                request, 400, "validation_error",
                f"body failed validation: {where}.expression should be "
                f"defined, instead was `undefined`.")
        if INLINE_EQUATION.search(where) and value.get("expression") == "":
            raise notion_api.Refused(
                request, 400, "validation_error",
                f"body failed validation: {where}.expression should be "
                f'populated, instead was `""`.')
        for key, item in value.items():
            _validate(request, item, f"{where}.{key}")
    elif isinstance(value, str) and BOUNDED.search(where):
        _bound(request, where, len(value.encode("utf-16-le")) // 2, MAX_TEXT)


def _bound(request, where, length, limit):
    if length > limit:
        raise notion_api.Refused(
            request, 400, "validation_error",
            f"body failed validation: {where}.length should be ≤ `{limit}`, "
            f"instead was `{length}`.")


def _listing(request, items, params):
    """One page of `items` at `params`' page_size and start_cursor."""
    size = int(params.get("page_size", DEFAULT_PAGE_SIZE))
    ids = [i["id"] for i in items]
    start = 0
    if params.get("start_cursor"):
        if params["start_cursor"] not in ids:
            raise notion_api.Refused(request, 400, "validation_error",
                                     "start_cursor should be a valid cursor.")
        start = ids.index(params["start_cursor"])
    more = start + size < len(items)
    return {"object": "list", "results": items[start:start + size],
            "next_cursor": ids[start + size] if more else None,
            "has_more": more}


def _admits(where, page):
    if "property" in where:
        kinds = [k for k in where if k != "property"]
        conditions = list(where[kinds[0]]) if len(kinds) == 1 else []
        held = page["properties"][where["property"]]
        if len(conditions) != 1 or held["type"] != kinds[0] or (
                (kinds[0], conditions[0]) not in PROPERTY_FILTERS):
            raise NotImplementedError(
                f"the in-memory page filters by no {where}")
        kind, condition = kinds[0], conditions[0]
        value = (_plain(held[kind]) if kind == "title" else held[kind] or "")
        wanted = where[kind][condition].lower()
        return (wanted in value.lower() if condition == "contains"
                else wanted == value.lower())
    stamp = where.get("timestamp")
    if stamp not in ("created_time", "last_edited_time") or (
            set(where[stamp]) != {"on_or_after"}):
        raise NotImplementedError(f"the in-memory page filters by no {where}")
    return _time(page[stamp]) >= _time(where[stamp]["on_or_after"])


def _writable(request, target, body):
    """Refuses, as Notion does, a write to an archived block or page."""
    if not target["archived"]:
        return
    if body.get("archived") is False:
        raise NotImplementedError("the in-memory page does not unarchive")
    raise notion_api.Refused(request, 400, "validation_error",
                             notion_api.ARCHIVED)


def _not_found(request, kind, object_id):
    return notion_api.Refused(
        request, 404, "object_not_found",
        f"Could not find {kind} with ID: {object_id}. Make sure the relevant "
        f"pages and databases are shared with your integration.")


def _appends(method, path):
    """Whether `method path` appends children."""
    return method == "PATCH" and path.endswith("/children")


def nth_append(n: int):
    """A `fail_when` matcher accepting the `n`-th append it sees, 1 the
    first."""
    seen = itertools.count(1)
    return lambda method, path: _appends(method, path) and next(seen) == n


def _failure(request, kind):
    if kind == "rate_limit":
        return notion_api.Refused(
            request, 429, "rate_limited",
            "You have been rate limited. Please try again in a few minutes.",
            retry_after=1.0)
    if kind == "server_error":
        return notion_api.Refused(
            request, 503, "service_unavailable",
            "Notion is unavailable, please try again later.")
    if kind == "conflict":
        return notion_api.Refused(
            request, 409, "conflict_error",
            "Conflict occurred while saving. Please try again.")
    if kind == "validation_error":
        return notion_api.Refused(request, 400, "validation_error",
                                  "body failed validation.")
    if kind == "not_found":
        return notion_api.Refused(
            request, 404, "object_not_found",
            "Could not find the object. Make sure the relevant pages and "
            "databases are shared with your integration.")
    return notion_api.NoResponse(f"{request}: no response: connection dropped")
