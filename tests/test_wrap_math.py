"""Bare LaTeX in a paper's body text becomes equations on the page."""
from in_memory_page import para, text, texts
import notion_api
import wrap_math as wm

BARE = r"상태 \mathbf{x}_{t} 를 쓴다"
# Sixty bare symbols: wrapped, they need more than Notion's 100 rich-text
# elements in one block.
CROWDED = " 와 ".join(r"\alpha_{%d}" % i for i in range(60))
LINKED = {"type": "text",
          "text": {"content": BARE, "link": {"url": "https://example.com"}}}


def spans(block):
    return [(s["type"], s["plain_text"])
            for s in block[block["type"]]["rich_text"]]


class TestWrappingAPage:

    def test_bare_latex_becomes_an_equation(self, in_memory_page):
        page = in_memory_page([para(text(BARE)), para(text("평범한 문단."))])
        wm.wrap_math_page(page.page_id, apply=True)
        first, second = notion_api.children(page.page_id)
        assert spans(first) == [("text", "상태 "),
                                ("equation", r"\mathbf{x}_{t}"),
                                ("text", " 를 쓴다")]
        assert spans(second) == [("text", "평범한 문단.")]

    def test_it_reports_the_blocks_it_edited(self, in_memory_page):
        page = in_memory_page([para(text(BARE)), para(text("평범한 문단."))])
        rep = wm.wrap_math_page(page.page_id, apply=True)
        assert (rep["scanned"], rep["edited"]) == (2, 1)

    def test_a_second_pass_changes_nothing(self, in_memory_page):
        page = in_memory_page([para(text(BARE))])
        wm.wrap_math_page(page.page_id, apply=True)
        assert wm.wrap_math_page(page.page_id, apply=True)["edited"] == 0

    def test_a_dry_run_reports_the_same_and_writes_nothing(self,
                                                           in_memory_page):
        page = in_memory_page([para(text(BARE))])
        assert wm.wrap_math_page(page.page_id, apply=False)["edited"] == 1
        assert texts(notion_api.children(page.page_id)) == [BARE]

    def test_a_block_too_crowded_to_wrap_is_left_alone(self, in_memory_page):
        page = in_memory_page([para(text(CROWDED))])
        assert wm.wrap_math_page(page.page_id, apply=True)["edited"] == 0
        assert texts(notion_api.children(page.page_id)) == [CROWDED]

    def test_a_linked_block_keeps_its_link(self, in_memory_page):
        page = in_memory_page([para(LINKED)])
        wm.wrap_math_page(page.page_id, apply=True)
        block, = notion_api.children(page.page_id)
        assert block["paragraph"]["rich_text"][0]["href"] == (
            "https://example.com")
