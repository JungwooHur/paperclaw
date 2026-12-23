"""The Q&A repair rebuilds a broken callout without duplicating or losing it.

A broken Q&A (nested under another block, in the wrong colour, or with its
question on the callout) is rebuilt as a gray callout holding the question
toggle, and the original is removed only after its replacement landed at the
top of the page. An insert is not sent again after a server error or a lost
answer, so a later run can meet an insert that landed: it then removes the
original instead of inserting a second copy.
"""
import sys

import pytest

import auto_fix_qa as aq
from in_memory_page import para, plain, text, texts
import notion_api


def equation(expression):
    return {"type": "equation", "equation": {"expression": expression}}


def image(url, caption):
    return {"type": "image", "image": {
        "type": "external", "external": {"url": url},
        "caption": [text(caption)]}}


def code(content):
    return {"type": "code", "code": {
        "rich_text": [text(content)], "language": "python"}}


def answer_blocks(answer):
    return [para(text(answer))] if isinstance(answer, str) else answer


def legacy_qa(question, answer):
    """A broken Q&A: the question on a default-colour callout.

    `answer` is one paragraph's text or a list of blocks.
    """
    return {"type": "callout", "callout": {
        "rich_text": [text(question)], "color": "default",
        "children": answer_blocks(answer)}}


def no_question_qa(answer):
    """A broken Q&A: a default-colour callout whose toggle holds no question."""
    return {"type": "callout", "callout": {
        "rich_text": [], "color": "default",
        "children": [{"type": "toggle", "toggle": {
            "rich_text": [], "children": answer_blocks(answer)}}]}}


def good_qa(question, answer):
    return {"type": "callout", "callout": {
        "rich_text": [], "color": "gray_background",
        "children": [{"type": "toggle", "toggle": {
            "rich_text": [text(question)],
            "children": answer_blocks(answer)}}]}}


def callouts(page_id):
    """(colour, question, answer) of each top-level callout, in order."""
    out = []
    for b in notion_api.children(page_id):
        if b["type"] != "callout":
            continue
        kids = notion_api.children(b["id"])
        if kids and kids[0]["type"] == "toggle":
            question, answers = plain(kids[0]), notion_api.children(
                kids[0]["id"])
        else:
            question, answers = plain(b), kids
        out.append((b["callout"]["color"], question, "".join(texts(answers))))
    return out


def shows(page_id):
    """Every block type and every string a block holds, under `page_id`."""
    found = set()

    def strings(value):
        if isinstance(value, str):
            found.add(value)
        elif isinstance(value, dict):
            for item in value.values():
                strings(item)
        elif isinstance(value, list):
            for item in value:
                strings(item)

    for b in notion_api.children(page_id):
        found.add(b["type"])
        strings(b[b["type"]])
        found |= shows(b["id"]) if b["has_children"] else set()
    return found


def research_db(page, monkeypatch, *pages):
    """The research DB, named by `NOTION_RESEARCH_DB`, holding a row per list
    of blocks in `pages`; returns the rows' ids."""
    db = page.send("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": page.page_id},
        "title": [text("Papers")], "properties": {"Paper Pages": {"title": {}}}})
    monkeypatch.setenv("NOTION_RESEARCH_DB", db["id"])
    return [notion_api.create_page({"database_id": db["id"]}, {
        "Paper Pages": {"title": [text(f"Paper {n}")]}}, blocks)["id"]
        for n, blocks in enumerate(pages)]


def unreadable(page, block_id, times=10):
    """Makes the next `times` reads of `block_id`'s children refused."""
    for _ in range(times):
        page.fail_when("conflict", lambda method, path: method == "GET" and (
            path.startswith(f"/blocks/{block_id}/children")))


def run(monkeypatch, capsys, *argv):
    """Runs the repair with `argv`; returns (exit code, out, err)."""
    monkeypatch.setattr(sys, "argv", ["auto_fix_qa.py", *argv])
    code = aq.main()
    out = capsys.readouterr()
    return code, out.out, out.err


class TestRebuildingABrokenQA:

    def test_a_legacy_q_and_a_is_rebuilt_where_it_stood(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page([para(text("intro")),
                               legacy_qa("Q: what is x", "x is y"),
                               para(text("outro"))])
        code, out, err = run(monkeypatch, capsys, "--page", page.page_id)
        assert code == 0
        assert texts(notion_api.children(page.page_id)) == ["intro", "", "outro"]
        assert callouts(page.page_id) == [
            ("gray_background", "Q: what is x", "x is y")]

    def test_a_nested_q_and_a_moves_after_the_block_that_held_it(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page([
            para(text("intro"), children=[legacy_qa("Q: what is x", "x is y")]),
            para(text("outro"))])
        run(monkeypatch, capsys, "--page", page.page_id)
        top = notion_api.children(page.page_id)
        assert texts(top) == ["intro", "", "outro"]
        assert not top[0]["has_children"]
        assert callouts(page.page_id) == [
            ("gray_background", "Q: what is x", "x is y")]


class TestAnInsertThatLandedIsNotMadeAgain:
    """A server error or a lost answer can follow an insert Notion applied."""

    @pytest.mark.parametrize("kind", ["server_error", "dropped"])
    def test_the_original_stays_and_the_next_run_removes_it(
            self, in_memory_page, monkeypatch, capsys, kind):
        page = in_memory_page([para(text("intro")),
                               legacy_qa("Q: what is x", "x is y")])
        page.fail_next_append(kind, applied=True)
        run(monkeypatch, capsys, "--page", page.page_id)
        assert callouts(page.page_id) == [
            ("gray_background", "Q: what is x", "x is y"),
            ("default", "Q: what is x", "x is y")]
        run(monkeypatch, capsys, "--page", page.page_id)
        assert callouts(page.page_id) == [
            ("gray_background", "Q: what is x", "x is y")]

    def test_a_different_answer_to_the_same_question_is_kept(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page([good_qa("Q: what is x", "x is y"),
                               legacy_qa("Q: what is x", "x is z")])
        run(monkeypatch, capsys, "--page", page.page_id)
        assert sorted(callouts(page.page_id)) == [
            ("gray_background", "Q: what is x", "x is y"),
            ("gray_background", "Q: what is x", "x is z")]

    @pytest.mark.parametrize("copy, original, kept", [
        ([para(text("The loss is")), equation(r"L = \sum_i x_i")],
         [para(text("The loss is")), equation(r"L = -\log p(y|x)")],
         {r"L = -\log p(y|x)"}),
        ([para(text("See below")), image("https://e.test/5.png", "Figure 5")],
         [para(text("See below")), image("https://e.test/3.png", "Figure 3")],
         {"https://e.test/3.png", "Figure 3"}),
        ([para(text("See below")), para(text(""))],
         [para(text("See below")), image("https://e.test/3.png", "Figure 3")],
         {"https://e.test/3.png", "Figure 3"}),
        ([para(text("use x = 1"))], [code("use x = 1")], {"code"}),
    ], ids=["equation", "image", "image-vs-empty-paragraph", "block-type"])
    def test_what_only_the_original_holds_is_not_archived(
            self, in_memory_page, monkeypatch, capsys, copy, original, kept):
        page = in_memory_page([good_qa("Q: what is the loss", copy),
                               legacy_qa("Q: what is the loss", original)])
        run(monkeypatch, capsys, "--page", page.page_id)
        assert kept <= shows(page.page_id)


class TestAnInsertWithNoAnswerFailsThePage:

    def test_the_original_stays_and_the_run_exits_one(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page([para(text("intro")),
                               legacy_qa("Q: what is x", "x is y")])
        page.fail_next_append("dropped")
        code, out, err = run(monkeypatch, capsys, "--page", page.page_id)
        assert f"{page.page_id}: error OutcomeUnknown" in err
        assert out.splitlines()[-1] == (
            "total: 0 callout(s) healed across 0 page(s) checked; "
            "1 page(s) failed")
        assert callouts(page.page_id) == [
            ("default", "Q: what is x", "x is y")]
        assert code == 1


class TestOtherQAsAreNotRead:
    """Only a Q&A asking the broken one's question can be its copy."""

    @pytest.mark.parametrize("broken, left, said", [
        (legacy_qa("Q: what is x", "x is y"),
         ("gray_background", "Q: what is x", "x is y"), "heal "),
        (no_question_qa("y"), ("default", "", "y"), "no question text"),
    ], ids=["legacy", "no-question"])
    def test_an_unreadable_answer_elsewhere_is_not_read(
            self, in_memory_page, monkeypatch, capsys, broken, left, said):
        page = in_memory_page([
            good_qa("Q: another question",
                    [para(text("a"), children=[para(text("nested"))])]),
            broken])
        toggle = notion_api.children(notion_api.children(page.page_id)[0]["id"])[0]
        unreadable(page, notion_api.children(toggle["id"])[0]["id"])
        code, out, err = run(monkeypatch, capsys, "--page", page.page_id)
        assert code == 0
        assert "cannot compare" not in err
        assert said in err
        assert callouts(page.page_id) == [
            ("gray_background", "Q: another question", "a"), left]

    def test_a_copy_that_cannot_be_read_is_no_proof(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page([good_qa("Q: what is x", "x is y"),
                               legacy_qa("Q: what is x", "x is y")])
        toggle = notion_api.children(notion_api.children(page.page_id)[0]["id"])[0]
        unreadable(page, toggle["id"])
        code, out, err = run(monkeypatch, capsys, "--page", page.page_id)
        assert code == 0
        assert [b["callout"]["color"] for b in notion_api.children(page.page_id)
                if b["type"] == "callout"] == [
            "gray_background", "gray_background"]


class TestOnePageCannotEndTheScan:

    def test_the_pages_after_a_failing_one_are_still_healed(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page()
        rows = research_db(page, monkeypatch, [],
                           [legacy_qa("Q: what is x", "x is y")])
        unreadable(page, rows[0])
        code, out, err = run(monkeypatch, capsys, "--all")
        assert f"{rows[0]}: error Refused" in err
        assert callouts(rows[1]) == [
            ("gray_background", "Q: what is x", "x is y")]
        assert code == 1

    @pytest.mark.parametrize("argv", [["--all"], ["--page", "p1"]],
                             ids=["all", "page"])
    def test_a_missing_token_ends_the_run_before_any_page(
            self, monkeypatch, capsys, argv):
        monkeypatch.delenv("NOTION_TOKEN", raising=False)
        monkeypatch.setenv("NOTION_RESEARCH_DB", "db")
        with pytest.raises(RuntimeError, match="NOTION_TOKEN"):
            run(monkeypatch, capsys, *argv)
        assert "p1" not in capsys.readouterr().err


class TestNotionDownStopsTheRun:
    """A run stops once `MAX_FAILURES_IN_A_ROW` pages in a row fail."""

    @pytest.mark.parametrize("kind", ["dropped", "server_error", "conflict"])
    def test_a_sweep_stops_once_pages_keep_failing(
            self, in_memory_page, monkeypatch, capsys, kind):
        page = in_memory_page()
        research_db(page, monkeypatch, *[[] for _ in range(40)])
        for _ in range(notion_api.MAX_SENDS * aq.MAX_FAILURES_IN_A_ROW):
            page.fail_when(kind, lambda method, path: method == "GET")
        code, out, err = run(monkeypatch, capsys, "--all")
        assert "3 page(s) failed, 37 not reached" in out
        assert "already well-formed" not in out
        assert code == 1

    def test_a_page_that_answers_resets_the_count(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page()
        rows = research_db(page, monkeypatch, *[[] for _ in range(8)])
        for n in (0, 1, 3, 4, 6, 7):
            unreadable(page, rows[n])
        code, out, err = run(monkeypatch, capsys, "--all")
        assert out.splitlines()[-1] == (
            "total: 0 callout(s) healed across 2 page(s) checked; "
            "6 page(s) failed")


class TestTheSummaryIsHonest:

    def test_a_clean_run_still_says_so(self, in_memory_page, monkeypatch,
                                       capsys):
        page = in_memory_page()
        research_db(page, monkeypatch, [good_qa("Q: what is x", "x is y")])
        code, out, err = run(monkeypatch, capsys, "--all")
        assert out.splitlines()[-1] == "all callouts already well-formed"
        assert code == 0


class TestABugKeepsItsTraceback:

    def test_a_programming_error_shows_where_it_broke(
            self, in_memory_page, monkeypatch, capsys):
        page = in_memory_page()
        rows = research_db(page, monkeypatch,
                           [good_qa("Q: on the first page", "a")],
                           [legacy_qa("Q: what is x", "x is y")])
        real = aq.block_text
        monkeypatch.setattr(aq, "block_text", lambda b: real(b) if (
            b["parent"].get("page_id") != rows[0]) else {}["no type"])
        code, out, err = run(monkeypatch, capsys, "--all")
        assert "Traceback" in err
        assert "find_qa_callouts" in err
        assert callouts(rows[1]) == [
            ("gray_background", "Q: what is x", "x is y")]
        assert code == 1


class TestListingThePapers:

    def test_every_paper_page_is_listed_in_creation_order(
            self, in_memory_page, monkeypatch):
        rows = research_db(in_memory_page(), monkeypatch,
                           *[[] for _ in range(150)])
        assert aq.query_paper_pages() == rows

    def test_the_recently_edited_pages_are_listed(self, in_memory_page,
                                                  monkeypatch):
        rows = research_db(in_memory_page(), monkeypatch,
                           *[[] for _ in range(150)])
        assert sorted(aq.query_recent_paper_pages(6)) == sorted(rows)
