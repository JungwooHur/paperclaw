"""Leaked page furniture leaves a paper's body; the prose around it stays."""
from in_memory_page import para, text, texts
import notion_api
import strip_furniture as sf

PHRASE = "Report an issue with the previous element"


def furnished_page(in_memory_page):
    return in_memory_page([
        para(text("javascript:toggleNavTOC() 목차")),
        para(text(f"본문입니다 {PHRASE} 계속")),
        para(text(PHRASE)),
        para(text("평범한 본문입니다.")),
    ])


class TestStrippingAPage:

    def test_the_page_keeps_only_its_prose(self, in_memory_page):
        page = furnished_page(in_memory_page)
        sf.strip_furniture(page.page_id, apply=True)
        assert texts(notion_api.children(page.page_id)) == [
            "본문입니다 계속", "평범한 본문입니다."]

    def test_it_reports_what_it_archived_and_edited(self, in_memory_page):
        page = furnished_page(in_memory_page)
        rep = sf.strip_furniture(page.page_id, apply=True)
        assert (rep["scanned"], rep["archived"], rep["edited"]) == (4, 2, 1)

    def test_a_second_pass_changes_nothing(self, in_memory_page):
        page = furnished_page(in_memory_page)
        sf.strip_furniture(page.page_id, apply=True)
        rep = sf.strip_furniture(page.page_id, apply=True)
        assert (rep["archived"], rep["edited"]) == (0, 0)

    def test_a_dry_run_reports_the_same_and_writes_nothing(self,
                                                           in_memory_page):
        page = furnished_page(in_memory_page)
        rep = sf.strip_furniture(page.page_id, apply=False)
        assert (rep["archived"], rep["edited"]) == (2, 1)
        assert len(notion_api.children(page.page_id)) == 4
