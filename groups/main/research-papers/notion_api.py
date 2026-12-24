#!/usr/bin/env python3
"""Notion's REST API as named operations.

A caller names an operation; this module builds the request and reads a
listing to its end. Requests go through `transport`, an object whose
`send(method, path, body)` sends one request and returns its JSON answer: `Http`
here, or the in-memory page in the tests.

Imports nothing but the standard library.
"""
import http.client
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"
TOKEN_VAR = "NOTION_TOKEN"
SEND_TIMEOUT = 30  # Seconds one send waits for an answer.
MAX_SENDS = 6  # Sends of one request, the first included.
MAX_WAIT = 30  # Seconds, the longest wait before a send again.
MIN_INTERVAL = 0.34  # Seconds between the starts of two sends.
PAGE_SIZE = 100  # Results asked for per page of a listing.
MAX_CHILDREN = 100  # Children per append request.
# Notion's message refusing a write to an archived block or page.
ARCHIVED = ("Can't edit block that is archived. You must unarchive the block "
            "before editing.")


class NotionError(Exception):
    """A Notion request that did not complete.

    Attributes:
        landed: For an append, how many of its children are known to have
            been created before this failure; None for any other operation.
    """

    landed = None

    def __str__(self):
        text = super().__str__()
        if self.landed is None:
            return text
        return f"{text} ({self.landed} children landed before it)"


class Refused(NotionError):
    """Notion answered a request with an error status.

    Attributes:
        status: The HTTP status.
        code: Notion's error code, such as `validation_error`; None when the
            body is not Notion's JSON.
        message: Notion's message; the body's text when it is not Notion's
            JSON.
        retry_after: The wait in seconds the answer states; None when it
            states none or one that is not a finite number of at least 0.
    """

    def __init__(self, request: str, status: int, code: str | None,
                 message: str, retry_after: float | None = None):
        super().__init__(f"{request} -> HTTP {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


class NoResponse(NotionError):
    """A request whose connection dropped or timed out before an answer."""


class OutcomeUnknown(NotionError):
    """A write that may or may not have applied: a server error, a dropped
    connection or a timeout met a request that is not sent twice.

    Its `__cause__` is that failure: a `Refused` holding the 5xx, or a
    `NoResponse`.
    """


def token() -> str:
    """The integration's token, read from `TOKEN_VAR`.

    Raises:
        RuntimeError: `TOKEN_VAR` is not set.
    """
    value = os.environ.get(TOKEN_VAR)
    if not value:
        raise RuntimeError(f"{TOKEN_VAR} is not set")
    return value


def headers(content_type: str) -> dict:
    """A request's headers: the token, the API version and `content_type`.

    Raises:
        RuntimeError: `TOKEN_VAR` is not set.
    """
    return {"Authorization": f"Bearer {token()}", "Notion-Version": VERSION,
            "Content-Type": content_type}


class Http:
    """Sends one request to Notion over HTTPS."""

    def send(self, method: str, path: str, body: dict | None) -> dict:
        """Sends `method path` with `body` as JSON; returns the JSON answer.

        Raises:
            RuntimeError: `TOKEN_VAR` is not set.
            Refused: Notion answered with an error status.
            NoResponse: The connection dropped or timed out, or the answer's
                body is not JSON.
        """
        req = urllib.request.Request(
            API + path, method=method,
            data=None if body is None
            else json.dumps(body, ensure_ascii=False).encode(
                "utf-8", "backslashreplace"),
            headers=headers("application/json"))
        try:
            try:
                with urllib.request.urlopen(req, timeout=SEND_TIMEOUT) as resp:
                    return _answer(resp, f"{method} {path}")
            except urllib.error.HTTPError as err:
                refusal, text = err, err.read().decode("utf-8", "replace")
        except (urllib.error.URLError, http.client.HTTPException,
                OSError) as err:
            raise NoResponse(f"{method} {path}: no response: {err}") from err
        try:
            data = json.loads(text)
            code, message = data["code"], data["message"]
        except (ValueError, KeyError, TypeError):
            code, message = None, text[:500]
        raise Refused(f"{method} {path}", refusal.code, code, message,
                      _seconds(refusal.headers.get("Retry-After"))) from refusal


def _answer(resp, request: str) -> dict:
    """The JSON body of `resp`, a successful answer to `request`.

    Raises:
        NoResponse: The body is not JSON.
    """
    try:
        return json.load(resp)
    except ValueError as err:
        raise NoResponse(f"{request}: no response: the answer is not JSON: "
                         f"{err}") from err


def _seconds(header: str | None) -> float | None:
    try:
        seconds = float(header)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


transport = Http()
# Monotonic time of the latest send in this process.
_last_send = float("-inf")


def _pace() -> None:
    """Waits until `MIN_INTERVAL` seconds have passed since the last send."""
    global _last_send
    gap = MIN_INTERVAL - (time.monotonic() - _last_send)
    if gap > 0:
        time.sleep(gap)
    _last_send = time.monotonic()


def _request(method: str, path: str, body: dict | None = None, *,
             resendable: bool = True, archiving: bool = False) -> dict | None:
    """Sends one request, again after a rate limit and, when `resendable`,
    after a server error, a dropped connection or a timeout.

    Returns:
        Notion's answer; None for an `archiving` request that Notion refused
        as already archived (`ARCHIVED`) after a send that may have applied.

    Raises:
        Refused: Notion refused it, or answered an error status to the last of
            `MAX_SENDS` sends.
        NoResponse: The last of `MAX_SENDS` sends got no answer.
        OutcomeUnknown: A request that is not `resendable` got a server error
            or no answer.
    """
    may_have_applied = False
    for send in range(1, MAX_SENDS + 1):
        _pace()
        try:
            return transport.send(method, path, body)
        except Refused as err:
            if archiving and may_have_applied and _archived(err):
                return None
            if err.status < 500 and err.status != 429:
                raise
            failure = err
        except NoResponse as err:
            failure = err
        limited = isinstance(failure, Refused) and failure.status == 429
        may_have_applied = may_have_applied or not limited
        if not limited and not resendable:
            raise OutcomeUnknown(f"{method} {path}: outcome unknown, not sent "
                                 f"again: {failure}") from failure
        if send == MAX_SENDS:
            raise failure
        stated = failure.retry_after if isinstance(failure, Refused) else None
        time.sleep(min(2 ** (send - 1) if stated is None else stated, MAX_WAIT))
    raise AssertionError("unreachable")


def _archived(refusal: Refused) -> bool:
    """Whether `refusal` is Notion's refusal of a write to what is archived."""
    return (refusal.status, refusal.code, refusal.message) == (
        400, "validation_error", ARCHIVED)


def _read_all(send, limit: int | None = None) -> list:
    """Results of every page of a listing, or its first `limit` when given;
    `send(cursor)` fetches one page."""
    results, cursor = [], None
    while True:
        answer = send(cursor)
        results += answer["results"]
        if not answer["has_more"] or (
                limit is not None and len(results) >= limit):
            return results[:limit]
        cursor = answer["next_cursor"]


def children(block_id: str) -> list:
    """Every child block of a page or block, in order."""
    def send(cursor):
        params = {"page_size": PAGE_SIZE}
        if cursor:
            params["start_cursor"] = cursor
        encoded = urllib.parse.urlencode(params)
        return _request("GET", f"/blocks/{block_id}/children?{encoded}")
    return _read_all(send)


def block(block_id: str) -> dict:
    """One block."""
    return _request("GET", f"/blocks/{block_id}")


def page(page_id: str) -> dict:
    """One page, with its properties."""
    return _request("GET", f"/pages/{page_id}")


def query(database_id: str, sorts: list, filter: dict | None = None,
          limit: int | None = None) -> list:
    """Every page of a database that `filter` admits, in `sorts`' order, or
    the first `limit` of them.

    Args:
        database_id: The database.
        sorts: Notion's sort objects, at least one: the order the pages are
            read in.
        filter: Notion's filter object; every page when None.
        limit: The most pages read, at least 1; every page when None.

    Raises:
        ValueError: `sorts` is empty, or `limit` is below 1.
    """
    if not sorts:
        raise ValueError("a database query needs at least one sort")
    if limit is not None and limit < 1:
        raise ValueError(f"a database query's limit is at least 1, not {limit}")

    def send(cursor):
        body = {"page_size": PAGE_SIZE if limit is None
                else min(PAGE_SIZE, limit), "sorts": sorts}
        if filter is not None:
            body["filter"] = filter
        if cursor:
            body["start_cursor"] = cursor
        return _request("POST", f"/databases/{database_id}/query", body)
    return _read_all(send, limit)


def me() -> dict:
    """The integration's own user."""
    return _request("GET", "/users/me")


def update_block(block_id: str, fields: dict) -> dict:
    """Sets `fields` of a block; returns the block."""
    return _request("PATCH", f"/blocks/{block_id}", fields)


def archive_block(block_id: str) -> None:
    """Archives a block."""
    _request("PATCH", f"/blocks/{block_id}", {"archived": True},
             archiving=True)


def delete_block(block_id: str) -> None:
    """Deletes a block."""
    _request("DELETE", f"/blocks/{block_id}", archiving=True)


def update_page(page_id: str, properties: dict) -> dict:
    """Sets properties of a page; returns the page."""
    return _request("PATCH", f"/pages/{page_id}", {"properties": properties})


def archive_page(page_id: str) -> None:
    """Archives a page."""
    _request("PATCH", f"/pages/{page_id}", {"archived": True}, archiving=True)


def append(parent_id: str, children: list, after: str | None = None) -> list:
    """Appends `children` under a page or block, after the child `after` when
    given; returns the blocks created, in order.

    The children go in order, `MAX_CHILDREN` to a request, each request after
    the last block the one before created. A `NotionError` raised here
    carries in `landed` the children created before it.
    """
    made = []
    for start in range(0, len(children), MAX_CHILDREN):
        batch = children[start:start + MAX_CHILDREN]
        body = {"children": batch}
        if after:
            body["after"] = after
        try:
            made += _request("PATCH", f"/blocks/{parent_id}/children", body,
                             resendable=False)["results"][:len(batch)]
        except NotionError as err:
            err.landed = len(made)
            raise
        if after:
            after = made[-1]["id"]
    return made


def create_page(parent: dict, properties: dict,
                children: list | None = None) -> dict:
    """Creates a page under `parent` (`{"page_id": ...}` or
    `{"database_id": ...}`); returns it."""
    body = {"parent": parent, "properties": properties}
    if children is not None:
        body["children"] = children
    return _request("POST", "/pages", body, resendable=False)


def start_upload(filename: str, content_type: str) -> dict:
    """Creates a file upload; returns it, with the `upload_url` to send the
    file to."""
    return _request("POST", "/file_uploads",
                    {"filename": filename, "content_type": content_type},
                    resendable=False)
