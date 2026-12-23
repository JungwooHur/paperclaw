"""What the Notion probe keeps of an answer, and how two answers' shapes compare."""
import importlib.util
import json
import os
import re
import time
import types

import pytest

import notion_api
import notion_upload
from conftest import SCRIPTS

_SPEC = importlib.util.spec_from_file_location(
    "notion_probe", os.path.join(SCRIPTS, "tools", "notion_probe.py"))
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "notion_probe.json")
ID = "00000000-0000-4000-8000-00000000abcd"
OTHER = "00000000-0000-4111-8111-111111111111"


def answered(answer, method="GET", path="/users/me", body=None):
    return {"request": {"method": method, "path": path, "body": body},
            "answer": answer}


class TestScrubbing:

    def test_nulls_and_flags_stay(self):
        kept = answered({"has_more": False, "next_cursor": None,
                         "archived": True})
        assert probe.scrub(kept, {}) == kept

    def test_a_string_stays_only_under_a_kept_key(self):
        out = probe.scrub(answered({
            "object": "block", "type": "paragraph", "color": "default",
            "language": "python", "code": "validation_error",
            "status": "uploaded", "plain_text": "probe text",
            "name": "Integration", "emoji": "x"}), {})
        assert out["answer"] == {
            "object": "block", "type": "paragraph", "color": "default",
            "language": "python", "code": "validation_error",
            "status": "uploaded", "plain_text": "<text>", "name": "<text>",
            "emoji": "<text>"}
        assert out["request"]["method"] == "GET"

    def test_ids_urls_and_times_become_placeholders(self):
        ids = {}
        out = probe.scrub(answered({
            "id": ID, "parent": {"page_id": ID.replace("-", "").upper()},
            "after": OTHER, "url": f"https://www.notion.so/Probe-{ID}",
            "created_time": "2026-12-23T08:12:00.000Z"}), ids)
        assert out["answer"] == {
            "id": "<id-1>", "parent": {"page_id": "<id-1>"}, "after": "<id-2>",
            "url": "<url>", "created_time": "<time>"}

    def test_a_string_under_an_id_key_that_is_no_id_is_text(self):
        assert probe.scrub(answered({"id": "title"}), {})["answer"] == {
            "id": "<text>"}

    def test_every_number_becomes_zero(self):
        out = probe.scrub(answered(
            {"content_length": 67,
             "limits": {"max_file_upload_size_in_bytes": 5242880}},
            method="POST", body={"page_size": 100}), {})
        assert out["answer"] == {"content_length": 0,
                                 "limits": {"max_file_upload_size_in_bytes": 0}}
        assert out["request"]["body"] == {"page_size": 0}

    def test_the_path_keeps_its_text_with_ids_replaced(self):
        path = f"/blocks/{ID.upper()}/children?page_size=100&start_cursor={OTHER}"
        out = probe.scrub(answered({}, path=path), {})
        assert out["request"]["path"] == (
            "/blocks/<id-1>/children?page_size=100&start_cursor=<id-2>")

    def test_a_validation_refusal_keeps_its_status_and_message_s_text(self):
        refused = {"request": {"method": "PATCH", "path": "/x", "body": None},
                   "refused": {"status": 400, "code": "validation_error",
                               "message": f"No block {ID} at https://a.b/c "
                                          f"since 2026-12-23T08:12:00.000Z."}}
        assert probe.scrub(refused, {})["refused"] == {
            "status": 400, "code": "validation_error",
            "message": "No block <id-1> at <url> since <time>."}

    def test_any_other_refusal_s_message_is_text(self):
        refused = {"request": {"method": "GET", "path": "/x", "body": None},
                   "refused": {"status": 404, "code": "object_not_found",
                               "message": "Could not find block. Make sure it "
                                          "is shared with Integration."}}
        assert probe.scrub(refused, {})["refused"] == {
            "status": 404, "code": "object_not_found", "message": "<text>"}

    def test_an_id_keeps_its_placeholder_across_exchanges(self):
        ids = {}
        probe.scrub(answered({"id": ID}), ids)
        assert probe.scrub(answered({"a": OTHER, "b": ID}), ids)["answer"] == {
            "a": "<id-2>", "b": "<id-1>"}


class TestComparingShapes:

    def test_values_may_differ_where_types_agree(self):
        assert probe.shape_diff({"a": "x", "n": 1, "f": True, "z": None},
                                {"a": "y", "n": 2.5, "f": False, "z": None}) == []

    def test_a_key_on_one_side_only_is_named_with_its_place(self):
        assert probe.shape_diff({"r": [{"a": 1, "b": 2}]}, {"r": [{"a": 1}]}) == [
            "$.r[0].b: only recorded"]
        assert probe.shape_diff({"r": [{"a": 1}]}, {"r": [{"a": 1, "c": 2}]}) == [
            "$.r[0].c: only replayed"]

    def test_a_type_that_differs_is_named(self):
        assert probe.shape_diff({"a": None}, {"a": "x"}) == [
            "$.a: recorded null, replayed string"]
        assert probe.shape_diff({"a": 1}, {"a": True}) == [
            "$.a: recorded number, replayed bool"]

    def test_lists_compare_item_by_item_and_by_length(self):
        assert probe.shape_diff([{"a": 1}, 2], [{"a": 1}]) == [
            "$: recorded 2 items, replayed 1"]
        assert probe.shape_diff([1, "x"], [1, 2]) == [
            "$[1]: recorded string, replayed number"]


@pytest.fixture
def replay(in_memory_page, monkeypatch):
    """The in-memory page, recorded by the probe's `Recorder`."""
    page = in_memory_page()
    recorder = probe.Recorder(page)
    monkeypatch.setattr(notion_api, "transport", recorder)
    return page, recorder


def finish(page):
    return lambda upload: page.finish_upload(upload["id"])


def scratch_children(page):
    path = f"/blocks/{page.page_id}/children?page_size=100"
    return page.send("GET", path, None)["results"]


def lost(upload):
    raise RuntimeError("the upload failed")


class RefusingArchives:
    """A transport that refuses every page archive and passes the rest on."""

    def __init__(self, inner):
        self.inner = inner

    def send(self, method, path, body):
        if method == "PATCH" and path.startswith("/pages/") and (
                body == {"archived": True}):
            raise notion_api.Refused(f"{method} {path}", 400,
                                     "validation_error", "archive refused")
        return self.inner.send(method, path, body)


class LosingCreatedPages:
    """A transport that creates a page and loses the answer."""

    def __init__(self, inner):
        self.inner = inner

    def send(self, method, path, body):
        answer = self.inner.send(method, path, body)
        if (method, path) == ("POST", "/pages"):
            raise notion_api.NoResponse(f"{method} {path}: no response")
        return answer


class FailingASecondArchive:
    """A transport that fails the first send of a block's second archive."""

    def __init__(self, page, kind):
        self.page, self.kind, self.archived = page, kind, set()

    def send(self, method, path, body):
        if method == "PATCH" and body == {"archived": True} and (
                path.startswith("/blocks/")):
            if path in self.archived and self.kind:
                self.page.fail_next(self.kind)
                self.kind = None
            self.archived.add(path)
        return self.page.send(method, path, body)


class TestTheSecondArchive:

    def test_a_second_archive_with_no_answer_fails_the_probe(
            self, in_memory_page, monkeypatch):
        page = in_memory_page()
        monkeypatch.setattr(notion_api, "transport",
                            FailingASecondArchive(page, "dropped"))
        with pytest.raises(notion_api.NoResponse):
            probe.run(page.page_id, finish(page))

    def test_a_second_archive_met_by_a_server_error_fails_the_probe(
            self, in_memory_page, monkeypatch):
        page = in_memory_page()
        monkeypatch.setattr(notion_api, "transport",
                            FailingASecondArchive(page, "server_error"))
        with pytest.raises(notion_api.Refused) as err:
            probe.run(page.page_id, finish(page))
        assert err.value.status == 503


class TestCleaningUp:

    def test_the_probe_archives_its_own_page_last(self, replay):
        page, recorder = replay
        probe.run(page.page_id, finish(page))
        created, closing = recorder.exchanges[1], recorder.exchanges[-1]
        assert closing["request"] == {
            "method": "PATCH", "path": f"/pages/{created['answer']['id']}",
            "body": {"archived": True}}
        assert (closing["answer"]["archived"],
                closing["answer"]["in_trash"]) == (True, True)
        assert scratch_children(page) == []

    def test_a_step_that_fails_still_leaves_the_scratch_page_empty(self, replay):
        page, recorder = replay
        with pytest.raises(RuntimeError, match="the upload failed"):
            probe.run(page.page_id, lost)
        assert recorder.exchanges[-1]["request"]["body"] == {"archived": True}
        assert scratch_children(page) == []

    def test_a_failed_cleanup_is_reported_beside_the_step_s_failure(
            self, replay, monkeypatch):
        page, recorder = replay
        monkeypatch.setattr(notion_api, "transport", RefusingArchives(recorder))
        with pytest.raises(RuntimeError, match="the upload failed") as err:
            probe.run(page.page_id, lost)
        assert any("archive refused" in note for note in err.value.__notes__)

    def test_a_cleanup_that_fails_alone_is_the_failure(
            self, replay, monkeypatch):
        page, recorder = replay
        monkeypatch.setattr(notion_api, "transport", RefusingArchives(recorder))
        with pytest.raises(notion_api.Refused, match="archive refused"):
            probe.run(page.page_id, finish(page))


class TestReportingAFailure:

    def test_a_step_s_failure_is_printed_with_the_cleanup_s_beside_it(
            self, in_memory_page, monkeypatch, tmp_path):
        page = in_memory_page()
        monkeypatch.setattr(notion_api, "Http", lambda: RefusingArchives(page))
        monkeypatch.setattr(probe, "_send_png", lost)
        out = tmp_path / "fixture.json"
        with pytest.raises(SystemExit) as err:
            probe.main(["--page", page.page_id, "--out", str(out)])
        assert "the upload failed" in str(err.value)
        assert "archive refused" in str(err.value)
        assert not out.exists()

    def test_a_page_created_with_no_answer_is_said_to_maybe_remain(
            self, in_memory_page, monkeypatch, tmp_path):
        page = in_memory_page()
        monkeypatch.setattr(notion_api, "Http",
                            lambda: LosingCreatedPages(page))
        with pytest.raises(SystemExit) as err:
            probe.main(["--page", page.page_id,
                        "--out", str(tmp_path / "f.json")])
        assert "OutcomeUnknown" in str(err.value)
        assert ("a page titled 'notion_api probe' may remain under the "
                "scratch page") in str(err.value)

    def test_the_scratch_page_s_id_is_never_printed(
            self, in_memory_page, monkeypatch, tmp_path):
        page = in_memory_page()
        monkeypatch.setattr(notion_api, "Http", lambda: page)
        missing = "00000000-0000-4000-8000-0000000000ee"
        with pytest.raises(SystemExit) as err:
            probe.main(["--page", missing, "--out", str(tmp_path / "f.json")])
        assert "object_not_found" in str(err.value)
        assert missing.replace("-", "") not in str(err.value).replace("-", "")


class TestSendingTheImage:

    def test_it_goes_by_the_upload_helper_s_send(self, monkeypatch):
        sent = []

        def send_file(upload, path, content_type):
            with open(path, "rb") as fh:
                sent.append((upload["upload_url"], fh.read(), content_type))
            return "uploaded"

        monkeypatch.setattr(notion_upload, "send_file", send_file)
        probe._send_png({"upload_url": "https://upload.test/send"})
        assert sent == [("https://upload.test/send", probe._png(), "image/png")]

    def test_an_image_not_taken_fails_the_probe(self, monkeypatch):
        monkeypatch.setattr(notion_upload, "send_file",
                            lambda upload, path, content_type: "pending")
        with pytest.raises(RuntimeError, match="'pending'"):
            probe._send_png({"upload_url": "https://upload.test/send"})


def recorded():
    with open(FIXTURE, encoding="utf-8") as fh:
        return json.load(fh)


def requests(exchanges):
    """Each exchange's method, path with every id alike, and outcome."""
    return [(e["request"]["method"],
             re.sub(r"<id-\d+>", "<id>", e["request"]["path"]),
             "refused" if "refused" in e else "answer") for e in exchanges]


class Failing:
    """A transport that raises each of `failures` in turn."""

    def __init__(self, *failures):
        self.failures = list(failures)

    def send(self, method, path, body):
        raise self.failures.pop(0)


class TestTheFixture:

    def test_it_was_recorded_at_the_client_s_api_version(self):
        assert recorded()["version"] == notion_api.VERSION

    def test_an_archive_sent_again_and_refused_as_recorded_completes(
            self, monkeypatch):
        refused, = [e["refused"] for e in recorded()["exchanges"]
                    if "refused" in e
                    and e["request"]["body"] == {"archived": True}]
        monkeypatch.setattr(notion_api, "time", types.SimpleNamespace(
            monotonic=time.monotonic, sleep=lambda seconds: None))
        monkeypatch.setattr(notion_api, "transport", Failing(
            notion_api.NoResponse("PATCH /blocks/b1: no response"),
            notion_api.Refused("PATCH /blocks/b1", refused["status"],
                               refused["code"], refused["message"])))
        assert notion_api.archive_block("b1") is None

    def test_the_replay_sends_the_recorded_requests_in_order(self, replay):
        page, recorder = replay
        probe.run(page.page_id, finish(page))
        assert requests(recorder.exchanges) == requests(recorded()["exchanges"])

    def test_every_answer_has_the_shape_notion_gave(self, replay):
        page, recorder = replay
        probe.run(page.page_id, finish(page))
        assert probe.shape_diff(recorded()["exchanges"],
                                recorder.exchanges) == []
