"""Blocks written in the place of another, and the pass after an insert that
got no answer."""
import pytest

from in_memory_page import heading, nth_append, para, plain, text, texts
import notion_api
import replace_blocks


def replace(page, old, new):
    """Replaces the page's `old`-th block by `new`, as a pass that just read
    the page does."""
    siblings = notion_api.children(page.page_id)
    replace_blocks.replace(page.page_id, [siblings[old]["id"]], new, siblings)


def linked(content, url):
    return {"type": "text", "text": {"content": content, "link": {"url": url}}}


def formula(expression):
    return {"type": "equation", "equation": {"expression": expression}}


class TestWhatAlreadyStandsThere:
    """The block after the old one may be the new one, left by an insert that
    got no answer."""

    def test_the_new_block_is_not_inserted_beside_itself(self, in_memory_page):
        page = in_memory_page([para(text("옛 블록")),
                               para(text("가", bold=True), formula("x^2"),
                                    linked("나", "https://example.org/a"))])
        landed = notion_api.children(page.page_id)[1]["id"]
        replace(page, 0, [para(text("가", bold=True), formula("x^2"),
                               linked("나", "https://example.org/a"))])
        assert [b["id"] for b in notion_api.children(page.page_id)] == [landed]

    def test_text_written_in_two_spans_reads_back_as_one(self, in_memory_page):
        page = in_memory_page([para(text("옛 블록")), para(text("가나"))])
        replace(page, 0, [para(text("가"), text("나"))])
        assert texts(notion_api.children(page.page_id)) == ["가나"]

    @pytest.mark.parametrize("standing", [
        [para(text("가나다"))],
        [heading("가나")],
        [para(text("가나", bold=True))],
        [para(linked("가나", "https://example.org/a"))],
        [para(formula("가나"))],
        [para(text("사이")), para(text("가나"))]],
        ids=["other text", "another type", "another style", "a link",
             "a formula", "one block further down"])
    def test_a_block_that_differs_is_kept_and_the_new_one_inserted(
            self, in_memory_page, standing):
        page = in_memory_page([para(text("옛 블록"))] + standing)
        kept = [b["id"] for b in notion_api.children(page.page_id)][1:]
        replace(page, 0, [para(text("가나"))])
        new, *rest = notion_api.children(page.page_id)
        assert (new["type"], plain(new)) == ("paragraph", "가나")
        assert [b["id"] for b in rest] == kept


class TestSiblingsThatDoNotHoldTheOldBlock:

    def test_the_block_is_named_and_nothing_is_written(self, in_memory_page):
        page = in_memory_page([para(text("옛 블록")), para(text("뒤"))])
        before = notion_api.children(page.page_id)
        with pytest.raises(ValueError, match=before[0]["id"]):
            replace_blocks.replace(page.page_id, [before[0]["id"]],
                                   [para(text("새"))], before[1:])
        assert notion_api.children(page.page_id) == before


class TestAnInsertSentInTwoRequests:
    """An append sends 100 blocks to a request, so 101 go in two; the second
    got no answer."""

    @pytest.mark.parametrize("applied", [True, False])
    def test_the_next_pass_leaves_each_block_once(self, in_memory_page, applied):
        said = [f"문단 {n}" for n in range(101)]
        page = in_memory_page([para(text("앞")), para(text("옛 블록")),
                               para(text("뒤"))])
        page.fail_when("dropped", nth_append(2), applied=applied)
        with pytest.raises(notion_api.OutcomeUnknown):
            replace(page, 1, [para(text(s)) for s in said])
        replace(page, 1, [para(text(s)) for s in said])
        assert texts(notion_api.children(page.page_id)) == ["앞"] + said + ["뒤"]
