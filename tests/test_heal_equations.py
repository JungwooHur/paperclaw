r"""Each `\(EXPR\)` built as `\` + `EXPR\` loses its two stray backslashes."""
import heal_equations as he
from in_memory_page import para, text
import notion_api


def eq(expr):
    return {"type": "equation", "equation": {"expression": expr}}


def spans(block):
    return [(s["type"], s["plain_text"])
            for s in block[block["type"]]["rich_text"]]


def broken_page(in_memory_page):
    return in_memory_page([
        para(text("우리는 또한 \\"), eq("100\\"), text(" 및 \\"), eq("1000\\"),
             text(" layers")),
        para(text("다음 식은 \\")),
        {"type": "equation", "equation": {"expression": "E = mc^2\\"}},
        para(text("줄바꿈 "), eq("a \\\\")),
    ])


class TestHealingAPage:

    def test_every_stray_backslash_is_gone(self, in_memory_page):
        page = broken_page(in_memory_page)
        he.heal_equations(page.page_id, apply=True)
        inline, before, block, clean = notion_api.children(page.page_id)
        assert spans(inline) == [("text", "우리는 또한 "), ("equation", "100"),
                                 ("text", " 및 "), ("equation", "1000"),
                                 ("text", " layers")]
        assert spans(before) == [("text", "다음 식은 ")]
        assert block["equation"]["expression"] == "E = mc^2"
        assert spans(clean) == [("text", "줄바꿈 "), ("equation", "a \\\\")]

    def test_it_reports_the_blocks_and_equations_it_fixed(self,
                                                          in_memory_page):
        page = broken_page(in_memory_page)
        rep = he.heal_equations(page.page_id, apply=True)
        assert (rep["scanned"], rep["edited"], rep["equations"]) == (4, 3, 3)

    def test_a_second_pass_changes_nothing(self, in_memory_page):
        page = broken_page(in_memory_page)
        he.heal_equations(page.page_id, apply=True)
        assert he.heal_equations(page.page_id, apply=True)["edited"] == 0

    def test_a_dry_run_reports_the_same_and_writes_nothing(self,
                                                           in_memory_page):
        page = broken_page(in_memory_page)
        assert he.heal_equations(page.page_id, apply=False)["edited"] == 3
        block = notion_api.children(page.page_id)[2]
        assert block["equation"]["expression"] == "E = mc^2\\"
