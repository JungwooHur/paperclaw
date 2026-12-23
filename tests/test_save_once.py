"""Saving a Q&A twice leaves one callout, not two.

The writer inserted the callout, then read the page back to check where it
landed — and that read hit a Notion 429. The read had no retry, so the script
died with a traceback and exit 1 AFTER the write had succeeded. The caller saw
a failure, ran it again, and the page got a second identical callout.

Two layers: reads retry the way every other script's reads do, and a question
that is already on the page is not written again, so a caller that retries for
any reason cannot duplicate it.
"""
import itertools

import pytest

from in_memory_page import heading, para, plain, text, texts
import notion_api
import save_qa_callout as sq

QUESTION = "Q: 왜 이렇게 설계했나요?"
TITLE = {"Paper Pages": {"id": "title", "type": "title", "title": [
    {"type": "text", "text": {"content": "An Invented Paper", "link": None},
     "plain_text": "An Invented Paper", "href": None}]}}
SECTIONS = [heading("1. Introduction"), para(text("a")),
            heading("2. Method"), para(text("b")),
            heading("3. Results"), para(text("c"))]


class TestAQuestionAlreadyOnThePage:

    def test_the_same_question_is_found(self):
        assert sq.already_saved(["Q: 왜 이렇게 설계했나요?"], "Q: 왜 이렇게 설계했나요?")

    def test_the_marker_and_spacing_do_not_matter(self):
        assert sq.already_saved(["Q: 왜  이렇게 설계했나요?"], "왜 이렇게 설계했나요?")

    def test_a_different_question_is_not(self):
        assert not sq.already_saved(["Q: 왜 이렇게 설계했나요?"], "Q: 학습률은 얼마인가요?")

    def test_an_empty_page_has_nothing(self):
        assert not sq.already_saved([], "Q: 왜 이렇게 설계했나요?")


def save(page_id, monkeypatch, *extra):
    """Runs the writer on `page_id` with `QUESTION` and a one-line answer."""
    monkeypatch.setattr("sys.argv", [
        "save_qa_callout.py", "--page", page_id, "--expect-title", "invented",
        "--question", QUESTION, "--answer", "답변 문단입니다.", *extra])
    sq.main()


def questions(page_id):
    """The question of each callout at the top of the page, in order."""
    return [plain(notion_api.children(b["id"])[0])
            for b in notion_api.children(page_id) if b["type"] == "callout"]


def nth_read_of(block_id, n):
    """A `fail_when` matcher accepting the `n`-th read of `block_id`'s
    children it sees, 1 the first."""
    seen = itertools.count(1)
    return lambda method, path: method == "GET" and path.startswith(
        f"/blocks/{block_id}/children") and next(seen) == n


class TestSavingOnThePage:

    def test_the_callout_closes_the_section_it_is_about(self, in_memory_page,
                                                        monkeypatch):
        page = in_memory_page(SECTIONS, properties=TITLE)
        save(page.page_id, monkeypatch, "--section", "2")
        assert texts(notion_api.children(page.page_id)) == [
            "1. Introduction", "a", "2. Method", "b", "", "3. Results", "c"]
        assert questions(page.page_id) == [QUESTION]

    def test_an_insert_lost_after_it_landed_is_not_written_again(
            self, in_memory_page, monkeypatch):
        page = in_memory_page(SECTIONS, properties=TITLE)
        page.fail_next_append("dropped", applied=True)
        with pytest.raises(SystemExit) as failed:
            save(page.page_id, monkeypatch)
        assert failed.value.code not in (None, 0)
        save(page.page_id, monkeypatch)
        assert questions(page.page_id) == [QUESTION]

    def test_a_rate_limit_on_the_read_back_does_not_fail_the_save(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page(SECTIONS, properties=TITLE)
        page.fail_when("rate_limit", nth_read_of(page.page_id, 2))
        save(page.page_id, monkeypatch)
        assert "OK: top-level callout" in capsys.readouterr().out
        assert questions(page.page_id) == [QUESTION]

    def test_a_missing_page_is_refused_and_nothing_written(
            self, in_memory_page, monkeypatch):
        page = in_memory_page(SECTIONS, properties=TITLE)
        with pytest.raises(notion_api.Refused) as refused:
            save("0000000000000000000000000000dead", monkeypatch)
        assert refused.value.status == 404
        assert questions(page.page_id) == []
