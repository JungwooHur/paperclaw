"""A formula kept as a code block becomes an equation where the code was."""
import sys

import pytest

import heal_math_fences as hf
from in_memory_page import para, text
import notion_api

TOP = r"L = \sum_i \log p(x_i)"
NESTED = r"E = m c^{2}"


def code(content, language="plain text"):
    return {"type": "code",
            "code": {"rich_text": [text(content)], "language": language}}


def nested(kind, label, children):
    return {"type": kind, kind: {"rich_text": [text(label)],
                                 "children": children}}


def describe(blocks):
    out = []
    for b in blocks:
        if b["type"] == "equation":
            out.append(("equation", b["equation"]["expression"]))
        else:
            out.append((b["type"], "".join(
                s["plain_text"] for s in b[b["type"]]["rich_text"])))
    return out


def fenced_page(in_memory_page):
    return in_memory_page([
        para(text("본문")), code(TOP), code("x = 1", "python"),
        nested("callout", "Q&A", [nested("toggle", "질문", [
            para(text("답변")), code(NESTED), para(text("끝"))])]),
    ])


def ids(page):
    return [b["id"] for b in notion_api.children(page.page_id)]


def answer(page):
    callout = notion_api.children(page.page_id)[-1]
    toggle, = notion_api.children(callout["id"])
    return notion_api.children(toggle["id"])


class TestHealingAPage:

    def test_each_formula_takes_its_code_blocks_place(self, in_memory_page):
        page = fenced_page(in_memory_page)
        hf.heal_page(page.page_id, apply=True)
        assert describe(notion_api.children(page.page_id))[:3] == [
            ("paragraph", "본문"), ("equation", TOP), ("code", "x = 1")]
        assert describe(answer(page)) == [
            ("paragraph", "답변"), ("equation", NESTED), ("paragraph", "끝")]

    def test_it_reports_the_code_blocks_it_saw_and_converted(
            self, in_memory_page):
        page = fenced_page(in_memory_page)
        rep = hf.heal_page(page.page_id, apply=True)
        assert (rep["code_blocks"], rep["converted"]) == (3, 2)

    def test_a_second_pass_converts_nothing(self, in_memory_page):
        page = fenced_page(in_memory_page)
        hf.heal_page(page.page_id, apply=True)
        assert hf.heal_page(page.page_id, apply=True)["converted"] == 0

    def test_a_dry_run_reports_the_same_and_writes_nothing(self,
                                                           in_memory_page):
        page = fenced_page(in_memory_page)
        assert hf.heal_page(page.page_id, apply=False)["converted"] == 2
        assert describe(answer(page))[1] == ("code", NESTED)

    def test_a_failed_swap_is_reported_not_raised(self, in_memory_page):
        page = fenced_page(in_memory_page)
        page.fail_next_append("server_error")
        rep = hf.heal_page(page.page_id, apply=True)
        assert rep["error"].startswith("OutcomeUnknown: ")

    @pytest.mark.parametrize("applied", [False, True])
    def test_a_failed_insert_archives_nothing(self, in_memory_page, applied):
        page = fenced_page(in_memory_page)
        before = ids(page)
        page.fail_next_append("dropped", applied=applied)
        hf.heal_page(page.page_id, apply=True)
        assert set(before) <= set(ids(page))

    def test_a_page_notion_cannot_read_is_reported_not_raised(
            self, in_memory_page):
        in_memory_page()
        rep = hf.heal_page("00000000-0000-0000-0000-0000000000ff")
        assert rep["error"].startswith("Refused: ")


def run(monkeypatch, page_id):
    """`main` on one page, as the command line runs it."""
    monkeypatch.setattr(sys, "argv", ["heal_math_fences.py", "--page", page_id])
    return hf.main()


class TestTheCommandLine:

    def test_a_failed_swap_ends_the_run_non_zero(self, in_memory_page,
                                                 monkeypatch, capsys):
        page = fenced_page(in_memory_page)
        page.fail_next_append("server_error")
        assert run(monkeypatch, page.page_id) == 1
        assert "unreachable" not in capsys.readouterr().out

    def test_a_page_notion_cannot_read_is_unreachable_and_ends_zero(
            self, in_memory_page, monkeypatch, capsys):
        in_memory_page()
        assert run(monkeypatch, "00000000-0000-0000-0000-0000000000ff") == 0
        assert capsys.readouterr().out.endswith(", 1 unreachable\n")
