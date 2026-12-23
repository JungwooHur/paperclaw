"""Each citation marker of a section takes the source's number at its place."""
import fitz

from in_memory_page import para, text, texts
import notion_api
import remap_citations as rc


def source_pdf(path, lines):
    """Writes a one-page PDF of `lines`; returns its path."""
    doc = fitz.open()
    page = doc.new_page()
    for i, line in enumerate(lines):
        page.insert_text((72, 72 + 14 * i), line)
    doc.save(path)
    doc.close()
    return str(path)


SOURCE = ["1 Introduction", "Prior work [7] and [9].", "3.1 Method Overview",
          "We follow [5] and [23], then [23] again [24].", "References",
          "[1] A. Author."]


def renumbered_page(in_memory_page):
    return in_memory_page([
        para(text("1 서론")),
        para(text("선행 연구 [7]와 [9].")),
        para(text("3.1 방법 개요")),
        para(text("우리는 [1]과 [2]를 따르고, "), text("다시 [2]", bold=True),
             {"type": "equation", "equation": {"expression": "x_1"}},
             text(" 그리고 [3].")),
    ])


class TestRemappingAPage:

    def test_each_marker_takes_the_source_number(self, in_memory_page,
                                                 tmp_path):
        page = renumbered_page(in_memory_page)
        rc.remap(page.page_id, source_pdf(tmp_path / "s.pdf", SOURCE),
                 apply=True)
        assert texts(notion_api.children(page.page_id))[3] == (
            "우리는 [5]과 [23]를 따르고, 다시 [23]x_1 그리고 [24].")

    def test_spans_keep_their_kind_and_annotations(self, in_memory_page,
                                                   tmp_path):
        page = renumbered_page(in_memory_page)
        rc.remap(page.page_id, source_pdf(tmp_path / "s.pdf", SOURCE),
                 apply=True)
        spans = notion_api.children(page.page_id)[3]["paragraph"]["rich_text"]
        assert [(s["type"], s["annotations"]["bold"]) for s in spans] == [
            ("text", False), ("text", True), ("equation", False),
            ("text", False)]

    def test_a_second_pass_writes_nothing(self, in_memory_page, tmp_path):
        page = renumbered_page(in_memory_page)
        pdf = source_pdf(tmp_path / "s.pdf", SOURCE)
        rc.remap(page.page_id, pdf, apply=True)
        before = notion_api.children(page.page_id)
        rep = rc.remap(page.page_id, pdf, apply=True)
        assert notion_api.children(page.page_id) == before
        assert rep["rewritten_blocks"] == 0

    def test_a_dry_run_reports_and_writes_nothing(self, in_memory_page,
                                                  tmp_path):
        page = renumbered_page(in_memory_page)
        before = notion_api.children(page.page_id)
        rep = rc.remap(page.page_id, source_pdf(tmp_path / "s.pdf", SOURCE))
        assert notion_api.children(page.page_id) == before
        assert (rep["rewritten_blocks"], rep["changed_slots"]) == (1, 4)
