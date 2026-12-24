"""The Notion client: requests, retries, bounds, spacing and errors.

The HTTP call inside the client is faked, so these tests run the client's
own retry, paging, batching and spacing code.
"""
import io
import json
import types
import urllib.error

import pytest

import notion_api

API = "https://api.notion.com/v1"


class _Reply:
    """A successful response: `body` as JSON, or as it is when it is bytes."""

    def __init__(self, body):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        if isinstance(self._body, bytes):
            return self._body
        return json.dumps(self._body).encode()


def answer(status, body=None, retry_after=None):
    """An HTTP error response with a JSON body and an optional Retry-After."""
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    raw = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
    return urllib.error.HTTPError(API, status, "err", headers, io.BytesIO(raw))


def refusal(status, code, message, retry_after=None):
    """An error response in Notion's JSON form."""
    return answer(status, {"object": "error", "status": status, "code": code,
                           "message": message}, retry_after)


class FakeUrlopen:
    """`urlopen` as `notion_api.Http` calls it: answers each send with the next
    scripted outcome and records it.

    A dict is the JSON body of a success, bytes its body as it is; an
    exception is raised as it is.
    """

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.sent = []

    def __call__(self, req, timeout=None):
        self.sent.append(types.SimpleNamespace(
            method=req.get_method(), path=req.full_url[len(API):],
            body=json.loads(req.data) if req.data else None, data=req.data,
            headers={k.lower(): v for k, v in req.header_items()},
            timeout=timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return _Reply(outcome)

    def requests(self):
        return [(s.method, s.path) for s in self.sent]


class FakeClock:
    """A monotonic clock that moves only when slept on, recording each sleep."""

    def __init__(self):
        self.now = 1000.0
        self.waits = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(notion_api, "time", fake)
    monkeypatch.setattr(notion_api, "_last_send", float("-inf"))
    return fake


@pytest.fixture
def notion(monkeypatch, clock):
    """Installs a scripted Notion behind the HTTP adapter."""
    monkeypatch.setenv("NOTION_TOKEN", "test-token")
    monkeypatch.setattr(notion_api, "transport", notion_api.Http())

    def install(*outcomes):
        fake = FakeUrlopen(outcomes)
        monkeypatch.setattr(notion_api.urllib.request, "urlopen", fake)
        return fake

    return install


ORDER = [{"timestamp": "created_time", "direction": "ascending"}]


def listing(results, next_cursor=None):
    return {"object": "list", "results": results,
            "has_more": next_cursor is not None, "next_cursor": next_cursor}


class TestReadingToTheEnd:

    def test_children_are_read_across_every_page_of_the_listing(self, notion):
        fake = notion(listing([{"id": "a"}, {"id": "b"}], next_cursor="b"),
                      listing([{"id": "c"}]))
        assert [b["id"] for b in notion_api.children("blk")] == ["a", "b", "c"]
        assert fake.requests() == [
            ("GET", "/blocks/blk/children?page_size=100"),
            ("GET", "/blocks/blk/children?page_size=100&start_cursor=b"),
        ]

    def test_a_query_is_read_to_the_end_with_its_filter_and_sort(self, notion):
        where = {"timestamp": "last_edited_time",
                 "last_edited_time": {"on_or_after": "2026-01-01T00:00:00+00:00"}}
        order = [{"timestamp": "last_edited_time", "direction": "descending"}]
        fake = notion(listing([{"id": "p1"}], next_cursor="p1"),
                      listing([{"id": "p2"}]))
        pages = notion_api.query("db", filter=where, sorts=order)
        assert [p["id"] for p in pages] == ["p1", "p2"]
        assert [(s.method, s.path, s.body) for s in fake.sent] == [
            ("POST", "/databases/db/query",
             {"page_size": 100, "filter": where, "sorts": order}),
            ("POST", "/databases/db/query",
             {"page_size": 100, "filter": where, "sorts": order,
              "start_cursor": "p1"}),
        ]

    def test_a_query_without_a_filter_sends_none(self, notion):
        fake = notion(listing([]))
        assert notion_api.query("db", ORDER) == []
        assert fake.sent[0].body == {"page_size": 100, "sorts": ORDER}

    def test_a_query_with_a_limit_asks_for_that_many_and_reads_no_further(
            self, notion):
        fake = notion(listing([{"id": "p1"}, {"id": "p2"}], next_cursor="p3"))
        pages = notion_api.query("db", ORDER, limit=2)
        assert [p["id"] for p in pages] == ["p1", "p2"]
        assert [s.body for s in fake.sent] == [{"page_size": 2, "sorts": ORDER}]

    def test_a_limit_past_one_page_of_the_listing_reads_on_up_to_it(
            self, notion):
        ids = [f"p{n}" for n in range(250)]
        fake = notion(
            listing([{"id": i} for i in ids[:100]], next_cursor="p100"),
            listing([{"id": i} for i in ids[100:200]], next_cursor="p200"))
        pages = notion_api.query("db", ORDER, limit=150)
        assert [p["id"] for p in pages] == ids[:150]
        assert len(fake.sent) == 2

    def test_a_limit_below_one_is_an_error_and_sends_nothing(self, notion):
        fake = notion(listing([]))
        with pytest.raises(ValueError, match="limit"):
            notion_api.query("db", ORDER, limit=0)
        assert fake.sent == []

    def test_a_query_without_a_sort_is_an_error_and_sends_nothing(self, notion):
        fake = notion(listing([]))
        with pytest.raises(TypeError):
            notion_api.query("db")
        with pytest.raises(ValueError, match="sort"):
            notion_api.query("db", [])
        assert fake.sent == []


ROW = {"properties": {"URL": {"url": "https://example.com"}}}
PARA = {"type": "paragraph", "paragraph": {"rich_text": []}}


@pytest.mark.parametrize("call, method, path, body", [
    (lambda: notion_api.block("b1"), "GET", "/blocks/b1", None),
    (lambda: notion_api.page("p1"), "GET", "/pages/p1", None),
    (lambda: notion_api.me(), "GET", "/users/me", None),
    (lambda: notion_api.update_block("b1", {"paragraph": {"rich_text": []}}),
     "PATCH", "/blocks/b1", {"paragraph": {"rich_text": []}}),
    (lambda: notion_api.update_page("p1", ROW["properties"]),
     "PATCH", "/pages/p1", ROW),
    (lambda: notion_api.create_page({"page_id": "p1"}, {"title": []}),
     "POST", "/pages", {"parent": {"page_id": "p1"}, "properties": {"title": []}}),
    (lambda: notion_api.create_page({"page_id": "p1"}, {"title": []}, [PARA]),
     "POST", "/pages", {"parent": {"page_id": "p1"}, "properties": {"title": []},
                        "children": [PARA]}),
    (lambda: notion_api.start_upload("fig.png", "image/png"),
     "POST", "/file_uploads", {"filename": "fig.png", "content_type": "image/png"}),
])
def test_an_operation_sends_its_request_and_returns_notion_s_answer(
        notion, call, method, path, body):
    fake = notion({"object": "x", "id": "r"})
    assert call() == {"object": "x", "id": "r"}
    assert [(s.method, s.path, s.body) for s in fake.sent] == [(method, path, body)]


@pytest.mark.parametrize("call, method, path, body", [
    (lambda: notion_api.archive_block("b1"),
     "PATCH", "/blocks/b1", {"archived": True}),
    (lambda: notion_api.delete_block("b1"), "DELETE", "/blocks/b1", None),
    (lambda: notion_api.archive_page("p1"),
     "PATCH", "/pages/p1", {"archived": True}),
])
def test_an_archive_or_a_delete_sends_its_request_and_returns_nothing(
        notion, call, method, path, body):
    fake = notion({"object": "x", "id": "r"})
    assert call() is None
    assert [(s.method, s.path, s.body) for s in fake.sent] == [(method, path, body)]


def test_an_append_after_a_child_names_it_and_returns_the_new_blocks(notion):
    fake = notion(listing([{"id": "n1"}]))
    assert notion_api.append("p1", [PARA], after="b0") == [{"id": "n1"}]
    assert [(s.method, s.path, s.body) for s in fake.sent] == [
        ("PATCH", "/blocks/p1/children", {"children": [PARA], "after": "b0"})]


def test_a_body_is_sent_as_utf8_without_ascii_escapes(notion):
    fake = notion({"object": "block"})
    notion_api.update_block("b1", {"paragraph": {"rich_text": [
        {"text": {"content": "번역 ≤ 𝒳"}}]}})
    assert fake.sent[0].data == (
        '{"paragraph": {"rich_text": [{"text": {"content": "번역 ≤ 𝒳"}}]}}'
        .encode("utf-8"))


def test_a_lone_surrogate_goes_as_its_json_escape_and_the_rest_as_utf8(
        notion):
    fake = notion({"object": "block"})
    notion_api.update_block("b1", {"x": "번역 \ud83d"})
    assert fake.sent[0].data == '{"x": "번역 '.encode("utf-8") + b'\\ud83d"}'


def test_every_send_carries_the_token_and_api_version(notion):
    fake = notion({})
    notion_api.page("p1")
    headers = fake.sent[0].headers
    assert headers["authorization"] == "Bearer test-token"
    assert headers["notion-version"] == "2022-06-28"
    assert headers["content-type"] == "application/json"


def test_each_send_waits_at_most_thirty_seconds_for_a_response(notion):
    fake = notion({}, {})
    notion_api.page("p1")
    notion_api.archive_block("b1")
    assert [s.timeout for s in fake.sent] == [30, 30]


# Operations by whether sending them twice gives the same result.
RESENDABLE = {
    "children": lambda: notion_api.children("b1"),
    "block": lambda: notion_api.block("b1"),
    "page": lambda: notion_api.page("p1"),
    "query": lambda: notion_api.query("db", ORDER),
    "me": lambda: notion_api.me(),
    "update_block": lambda: notion_api.update_block("b1", {"paragraph": {}}),
    "archive_block": lambda: notion_api.archive_block("b1"),
    "delete_block": lambda: notion_api.delete_block("b1"),
    "update_page": lambda: notion_api.update_page("p1", {}),
    "archive_page": lambda: notion_api.archive_page("p1"),
}
NOT_RESENDABLE = {
    "append": lambda: notion_api.append("p1", [PARA]),
    "create_page": lambda: notion_api.create_page({"page_id": "p1"}, {}),
    "start_upload": lambda: notion_api.start_upload("f.png", "image/png"),
}
EVERY = {**RESENDABLE, **NOT_RESENDABLE}
OK = listing([{"id": "n1"}])


def dropped():
    return urllib.error.URLError(ConnectionResetError("reset by peer"))


class _LostBody:
    """An answer body whose reading fails with `error`."""

    def __init__(self, error):
        self.error = error

    def read(self, *args):
        raise self.error

    def close(self):
        pass


def lost_body(error):
    """A refusal whose body is lost to `error` while it is read."""
    return urllib.error.HTTPError(API, 400, "err", {}, _LostBody(error))


TRANSIENT = {
    "server error": lambda: answer(502),
    "dropped connection": dropped,
    "timeout": lambda: TimeoutError("timed out"),
    "error body dropped": lambda: lost_body(ConnectionResetError("reset")),
    "error body timed out": lambda: lost_body(TimeoutError("timed out")),
    "answer not JSON": lambda: b"<html>502 Bad Gateway</html>",
}


class TestARateLimitIsAlwaysSentAgain:

    @pytest.mark.parametrize("op", EVERY)
    def test_after_the_wait_the_server_states(self, notion, clock, op):
        fake = notion(refusal(429, "rate_limited", "slow down", retry_after="3"), OK)
        EVERY[op]()
        assert len(fake.sent) == 2
        assert clock.waits == [3.0]


class TestATransientFailure:

    @pytest.mark.parametrize("kind", TRANSIENT)
    @pytest.mark.parametrize("op", RESENDABLE)
    def test_is_sent_again_when_sending_twice_is_harmless(self, notion, op, kind):
        fake = notion(TRANSIENT[kind](), OK)
        RESENDABLE[op]()
        assert len(fake.sent) == 2

    @pytest.mark.parametrize("kind", TRANSIENT)
    @pytest.mark.parametrize("op", NOT_RESENDABLE)
    def test_is_an_unknown_outcome_when_it_may_have_landed(self, notion, op, kind):
        fake = notion(TRANSIENT[kind](), OK)
        with pytest.raises(notion_api.OutcomeUnknown) as err:
            NOT_RESENDABLE[op]()
        assert len(fake.sent) == 1
        assert not isinstance(err.value, notion_api.Refused)

    def test_an_unknown_outcome_is_raised_from_the_server_error(self, notion):
        notion(answer(502))
        with pytest.raises(notion_api.OutcomeUnknown) as err:
            notion_api.append("p1", [PARA])
        assert isinstance(err.value.__cause__, notion_api.Refused)
        assert err.value.__cause__.status == 502

    @pytest.mark.parametrize(
        "kind", [kind for kind in TRANSIENT if kind != "server error"])
    def test_an_unknown_outcome_is_raised_from_the_lost_answer(
            self, notion, kind):
        notion(TRANSIENT[kind]())
        with pytest.raises(notion_api.OutcomeUnknown) as err:
            notion_api.append("p1", [PARA])
        assert isinstance(err.value.__cause__, notion_api.NoResponse)


class TestARefusal:

    @pytest.mark.parametrize("status", [400, 404])
    @pytest.mark.parametrize("op", EVERY)
    def test_is_not_sent_again(self, notion, op, status):
        fake = notion(refusal(status, "validation_error", "no"), OK)
        with pytest.raises(notion_api.Refused):
            EVERY[op]()
        assert len(fake.sent) == 1

    def test_carries_the_status_and_notion_s_message(self, notion):
        message = "body.children[84].paragraph.rich_text.length should be ≤ `100`"
        notion(refusal(400, "validation_error", message))
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append("p1", [PARA])
        assert (err.value.status, err.value.code, err.value.message) == (
            400, "validation_error", message)
        assert str(err.value) == (
            f"PATCH /blocks/p1/children -> HTTP 400 validation_error: {message}"
            " (0 children landed before it)")

    def test_a_body_that_is_not_notion_s_json_is_carried_as_text(self, notion):
        notion(answer(404, b"<html>not found</html>"))
        with pytest.raises(notion_api.Refused) as err:
            notion_api.page("p1")
        assert (err.value.status, err.value.code, err.value.message) == (
            404, None, "<html>not found</html>")


ARCHIVING = {op: RESENDABLE[op]
             for op in ("archive_block", "delete_block", "archive_page")}
UPDATING = {op: RESENDABLE[op] for op in ("update_block", "update_page")}
MAY_HAVE_LANDED = {kind: TRANSIENT[kind] for kind in (
    "server error", "dropped connection", "timeout")}


def already_archived():
    """Notion's refusal of a write to what is archived."""
    return refusal(400, "validation_error",
                   "Can't edit block that is archived. You must unarchive the "
                   "block before editing.")


class TestAnArchiveOfWhatIsArchived:

    @pytest.mark.parametrize("kind", MAY_HAVE_LANDED)
    @pytest.mark.parametrize("op", ARCHIVING)
    def test_sent_again_after_it_may_have_landed_it_completes(
            self, notion, op, kind):
        fake = notion(MAY_HAVE_LANDED[kind](), already_archived())
        assert ARCHIVING[op]() is None
        assert len(fake.sent) == 2

    @pytest.mark.parametrize("op", ARCHIVING)
    def test_refused_at_the_first_send_it_is_refused(self, notion, op):
        notion(already_archived())
        with pytest.raises(notion_api.Refused):
            ARCHIVING[op]()

    @pytest.mark.parametrize("op", ARCHIVING)
    def test_sent_again_after_a_rate_limit_it_is_refused(self, notion, op):
        notion(refusal(429, "rate_limited", "slow down"), already_archived())
        with pytest.raises(notion_api.Refused):
            ARCHIVING[op]()

    @pytest.mark.parametrize("op", UPDATING)
    def test_an_update_sent_again_and_refused_so_is_refused(self, notion, op):
        notion(answer(502), already_archived())
        with pytest.raises(notion_api.Refused):
            UPDATING[op]()


class TestGivingUp:

    @pytest.mark.parametrize("op", ["page", "append"])
    def test_a_rate_limit_is_sent_six_times_at_most(self, notion, op):
        fake = notion(*[refusal(429, "rate_limited", "slow down")] * 7)
        with pytest.raises(notion_api.Refused) as err:
            EVERY[op]()
        assert err.value.status == 429
        assert len(fake.sent) == 6

    def test_a_server_error_on_a_read_is_sent_six_times_at_most(self, notion):
        fake = notion(*[answer(503)] * 7)
        with pytest.raises(notion_api.Refused) as err:
            notion_api.page("p1")
        assert err.value.status == 503
        assert len(fake.sent) == 6

    def test_a_connection_that_keeps_dropping_ends_without_a_response(self, notion):
        fake = notion(*[dropped() for _ in range(7)])
        with pytest.raises(notion_api.NoResponse) as err:
            notion_api.children("b1")
        assert str(err.value).startswith("GET /blocks/b1/children")
        assert len(fake.sent) == 6

    def test_rate_limits_server_errors_and_drops_share_the_six_sends(
            self, notion):
        mixed = [lambda: refusal(429, "rate_limited", "slow down"),
                 lambda: answer(503), dropped]
        fake = notion(*[fail() for fail in mixed * 2], {})
        with pytest.raises(notion_api.NoResponse):
            notion_api.page("p1")
        assert len(fake.sent) == 6


class TestHowLongToWait:

    def test_without_a_stated_wait_the_waits_double(self, notion, clock):
        notion(*[answer(503)] * 6)
        with pytest.raises(notion_api.Refused):
            notion_api.page("p1")
        assert clock.waits == [1, 2, 4, 8, 16]

    def test_an_unparseable_stated_wait_falls_back_to_doubling(self, notion, clock):
        notion(refusal(429, "rate_limited", "x", retry_after="soon"),
               refusal(429, "rate_limited", "x", retry_after="soon"), {})
        notion_api.page("p1")
        assert clock.waits == [1, 2]

    @pytest.mark.parametrize("stated", ["-5", "inf", "-inf", "nan"])
    def test_a_negative_or_endless_stated_wait_falls_back_to_doubling(
            self, notion, clock, stated):
        notion(refusal(429, "rate_limited", "x", retry_after=stated), {})
        notion_api.page("p1")
        assert clock.waits == [1]

    def test_the_wait_is_capped_at_thirty_seconds(self, notion, clock):
        notion(refusal(429, "rate_limited", "x", retry_after="9999"), {})
        notion_api.page("p1")
        assert clock.waits == [30]


class TestSpacing:

    def test_a_request_right_after_another_waits_out_the_interval(
            self, notion, clock):
        notion({}, {})
        notion_api.page("p1")
        notion_api.page("p2")
        assert clock.waits == [0.34]

    def test_a_request_after_the_interval_has_passed_does_not_wait(
            self, notion, clock):
        notion({}, {})
        notion_api.page("p1")
        clock.now += 0.5
        notion_api.page("p2")
        assert clock.waits == []

    def test_the_pages_of_a_listing_are_spaced_too(self, notion, clock):
        notion(listing([{"id": "a"}], next_cursor="a"), listing([{"id": "b"}]))
        notion_api.children("b1")
        assert clock.waits == [0.34]

    def test_a_retry_wait_longer_than_the_interval_needs_no_more(
            self, notion, clock):
        notion(answer(503), {})
        notion_api.page("p1")
        assert clock.waits == [1]


def paras(n):
    return [{"type": "paragraph", "paragraph": {"rich_text": [
        {"type": "text", "text": {"content": f"p{i}"}}]}} for i in range(n)]


def created(start, n):
    return listing([{"id": f"n{i}"} for i in range(start, start + n)])


def followed(answer, *ids):
    """An append's answer with the siblings that follow the new blocks."""
    return {**answer, "results": answer["results"] + [{"id": i} for i in ids]}


class TestAppendingManyChildren:

    def test_they_go_in_order_in_requests_of_at_most_a_hundred(self, notion):
        kids = paras(250)
        fake = notion(created(0, 100), created(100, 100), created(200, 50))
        made = notion_api.append("p1", kids)
        assert [b["id"] for b in made] == [f"n{i}" for i in range(250)]
        assert [s.body for s in fake.sent] == [
            {"children": kids[:100]}, {"children": kids[100:200]},
            {"children": kids[200:]}]

    def test_after_a_child_each_request_follows_the_last_one_created(self, notion):
        kids = paras(150)
        fake = notion(followed(created(0, 100), "o1", "o2"),
                      followed(created(100, 50), "o1", "o2"))
        made = notion_api.append("p1", kids, after="b0")
        assert [s.body.get("after") for s in fake.sent] == ["b0", "n99"]
        assert [b["id"] for b in made] == [f"n{i}" for i in range(150)]

    def test_an_append_after_a_child_returns_only_the_blocks_it_created(
            self, notion):
        notion(followed(created(0, 2), "o1", "o2", "o3"))
        made = notion_api.append("p1", paras(2), after="b0")
        assert [b["id"] for b in made] == ["n0", "n1"]

    def test_a_refusal_reports_how_many_children_landed_first(self, notion):
        notion(created(0, 100), created(100, 100),
               refusal(400, "validation_error", "too long"))
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append("p1", paras(250))
        assert err.value.landed == 200
        assert str(err.value).endswith("(200 children landed before it)")

    def test_an_unknown_outcome_reports_the_children_known_to_have_landed(
            self, notion):
        notion(created(0, 100), answer(502))
        with pytest.raises(notion_api.OutcomeUnknown) as err:
            notion_api.append("p1", paras(150))
        assert err.value.landed == 100

    def test_a_single_failed_request_reports_none_landed(self, notion):
        notion(answer(502))
        with pytest.raises(notion_api.OutcomeUnknown) as err:
            notion_api.append("p1", paras(3))
        assert err.value.landed == 0

    def test_other_operations_report_no_count(self, notion):
        notion(refusal(404, "object_not_found", "gone"))
        with pytest.raises(notion_api.Refused) as err:
            notion_api.page("p1")
        assert err.value.landed is None


def test_a_missing_token_is_an_error_naming_the_variable(notion, monkeypatch):
    fake = notion({})
    monkeypatch.delenv("NOTION_TOKEN")
    with pytest.raises(RuntimeError, match="^NOTION_TOKEN is not set$"):
        notion_api.page("p1")
    assert fake.sent == []
