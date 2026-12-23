"""A journal paper's Methods come AFTER its reference list, and are body.

Nature and its sister journals print the article, then the references, then a
Methods section that holds the actual method: the algorithm, the reward design,
the training details. Two rules written for arXiv papers treated everything past
the reference list as back matter. The processing agent therefore left Methods
out of the page, and `strip_backmatter` — which archived from the first
back-matter heading to the end of the page — would have removed a Methods
section that sat below a translated reference list.
"""
import in_memory_page as imp
import notion_api
import strip_backmatter as sb
import verify_sections as vs


def heading(text, level=1):
    kind = f"heading_{level}"
    return {"type": kind, "id": text,
            kind: {"rich_text": [{"type": "text", "plain_text": text,
                                  "text": {"content": text}}]}}


def para(text):
    return {"type": "paragraph", "id": text,
            "paragraph": {"rich_text": [{"type": "text", "plain_text": text,
                                         "text": {"content": text}}]}}


class TestTheCutStopsAtTheBody:

    def test_methods_below_the_references_survive(self):
        blocks = [heading("Conclusion (결론)"), para("본문"),
                  heading("References (참고문헌)"), para("1. 저자 그리고 저자"),
                  heading("Methods"), heading("GRPO", 2), para("방법 본문")]
        assert sb.backmatter_end(blocks, 2) == 4

    def test_data_and_code_availability_are_kept_with_methods(self):
        blocks = [heading("References"), para("목록"),
                  heading("Data availability (데이터 가용성)"), para("저장소")]
        assert sb.backmatter_end(blocks, 0) == 2

    def test_acknowledgements_after_references_are_still_back_matter(self):
        blocks = [heading("References"), para("목록"),
                  heading("Acknowledgements"), para("감사")]
        assert sb.backmatter_end(blocks, 0) == 4

    def test_a_subheading_inside_the_references_does_not_stop_it(self):
        blocks = [heading("References"), heading("Main text", 2), para("목록")]
        assert sb.backmatter_end(blocks, 0) == 3

    def test_with_nothing_after_it_the_cut_runs_to_the_end(self):
        blocks = [heading("References"), para("목록")]
        assert sb.backmatter_end(blocks, 0) == 2


def title(text):
    return {"type": "heading_1", "heading_1": {"rich_text": [imp.text(text)]}}


def paper(*tail):
    """Three translated sections, then `tail`, as written to a page."""
    body = []
    for n, name in enumerate(("Introduction (서론)", "Method (방법)",
                              "Conclusion (결론)"), 1):
        body += [title(f"{n} {name}"), imp.para(imp.text(f"본문 {n}"))]
    return body + list(tail)


TRANSLATED_LIST = [title("References (참고문헌)"),
                   imp.para(imp.text("1. 저자 그리고 저자"))]
METHODS = [title("Methods"), imp.para(imp.text("방법 본문"))]


class TestStrippingAPage:

    def test_the_translated_list_goes_and_methods_stay(self, in_memory_page):
        page = in_memory_page(paper(*TRANSLATED_LIST, *METHODS))
        sb.strip_backmatter(page.page_id, apply=True)
        assert imp.texts(notion_api.children(page.page_id))[-3:] == [
            "본문 3", "Methods", "방법 본문"]

    def test_it_reports_where_the_cut_began_and_what_it_archived(
            self, in_memory_page):
        page = in_memory_page(paper(*TRANSLATED_LIST, *METHODS))
        rep = sb.strip_backmatter(page.page_id, apply=True)
        assert (rep["backmatter_from"], rep["archived"]) == (
            "References (참고문헌)", 2)

    def test_a_second_pass_archives_nothing(self, in_memory_page):
        page = in_memory_page(paper(*TRANSLATED_LIST, *METHODS))
        sb.strip_backmatter(page.page_id, apply=True)
        rep = sb.strip_backmatter(page.page_id, apply=True)
        assert (rep["backmatter_from"], rep["archived"]) == (None, 0)

    def test_without_apply_it_reports_and_writes_nothing(self,
                                                         in_memory_page):
        page = in_memory_page(paper(*TRANSLATED_LIST, *METHODS))
        rep = sb.strip_backmatter(page.page_id)
        assert (rep["would_archive"], rep["archived"]) == (2, 0)
        assert len(notion_api.children(page.page_id)) == 10

    def test_a_cut_over_half_the_page_is_refused(self, in_memory_page):
        blocks = [title("Acknowledgments"),
                  *[imp.para(imp.text(f"문단 {n}")) for n in range(4)],
                  title("Methods"), imp.para(imp.text("방법 본문"))]
        page = in_memory_page(blocks)
        rep = sb.strip_backmatter(page.page_id, apply=True)
        assert "refused" in rep and rep["archived"] == 0
        assert len(notion_api.children(page.page_id)) == 7


SOURCE = ("Conclusion\nWe present the model.\n1. Author, A. A work (2020).\n"
          "Methods\nGRPO\nGRPO is the algorithm that we use.\n")


class TestMethodsMissingFromThePage:

    def test_a_source_with_methods_and_a_page_without_is_reported(self):
        assert vs.methods_missing(SOURCE, ["Abstract (초록)", "Conclusion (결론)"])

    def test_a_page_that_has_them_is_not(self):
        assert not vs.methods_missing(SOURCE, ["Conclusion (결론)", "Methods"])

    def test_a_translated_title_counts(self):
        assert not vs.methods_missing(SOURCE, ["Methods (방법)"])

    def test_a_source_without_a_methods_section_is_not(self):
        # "Methods" inside a sentence, even at a line break, is not a heading.
        prose = "as described in the\nMethods section below, we train.\n"
        assert not vs.methods_missing(prose, ["Conclusion (결론)"])

    def test_nothing_to_compare_is_not(self):
        assert not vs.methods_missing("", ["Conclusion (결론)"])
