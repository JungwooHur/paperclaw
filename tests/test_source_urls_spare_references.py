"""The URL cleaner leaves the injected reference list alone.

`clean_source_urls` removes arXiv links that leaked into translated BODY text.
It scanned the whole page, so it also reached the English reference list the
healer injects at the end — whose entries carry their own arXiv and DOI links
on purpose — and stripped them: "Preprint at https://… (2024)" became
"Preprint at (2024)". Every other healer already stops at that list through
`reference_section`; this one did not.
"""
import clean_source_urls as cu
from in_memory_page import para, text, texts
import notion_api


def block(kind, text, bid):
    return {"id": bid, "type": kind,
            kind: {"rich_text": [{"type": "text", "plain_text": text,
                                  "text": {"content": text}}]}}


BODY_LEAK = "결과는 Table 2 https://arxiv.org/html/xxxx#S5.T2 에 있습니다."
ENTRY = "[8] Author, A. et al. A system card. Preprint at https://arxiv.org/abs/xxxx (2024)."


ENTRIES = [ENTRY, "[9] Author, B. A book (Publisher, 2020).",
           "[10] Author, C. A paper. J. Venue 1, 2 (2021)."]


def page():
    return [block("paragraph", BODY_LEAK, "body"),
            block("heading_1", "References", "refs"),
            *[block("paragraph", entry, f"entry{n}")
              for n, entry in zip((8, 9, 10), ENTRIES)]]


class TestTheReferenceListIsLeftAlone:

    def test_an_entry_keeps_its_link(self):
        edited = {b["id"] for b, _ in cu.plan_edits(page())}
        assert "entry8" not in edited

    def test_the_body_is_still_cleaned(self):
        edited = dict((b["id"], new) for b, new in cu.plan_edits(page()))
        assert "body" in edited
        text = "".join(r["text"]["content"] for r in edited["body"])
        assert "arxiv.org" not in text and "Table 2" in text

    def test_a_page_without_a_reference_list_is_cleaned_throughout(self):
        blocks = [block("paragraph", BODY_LEAK, "body")]
        assert [b["id"] for b, _ in cu.plan_edits(blocks)] == ["body"]


def heading(label):
    return {"type": "heading_1", "heading_1": {"rich_text": [text(label)]}}


def leaky_page(in_memory_page):
    return in_memory_page([
        para(text(BODY_LEAK)),
        para(text("https://arxiv.org/html/1234.5678v1")),
        heading("References"),
        *[para(text(entry)) for entry in ENTRIES],
    ])


class TestCleaningAPage:

    def test_the_body_loses_its_urls_and_the_list_keeps_its_own(
            self, in_memory_page):
        page = leaky_page(in_memory_page)
        cu.clean_page(page.page_id, apply=True)
        assert texts(notion_api.children(page.page_id)) == [
            "결과는 Table 2 에 있습니다.", "References", *ENTRIES]

    def test_it_reports_what_it_edited_and_archived(self, in_memory_page):
        page = leaky_page(in_memory_page)
        rep = cu.clean_page(page.page_id, apply=True)
        assert (rep["scanned"], rep["edited"], rep["archived"]) == (6, 1, 1)

    def test_a_second_pass_changes_nothing(self, in_memory_page):
        page = leaky_page(in_memory_page)
        cu.clean_page(page.page_id, apply=True)
        rep = cu.clean_page(page.page_id, apply=True)
        assert (rep["edited"], rep["archived"]) == (0, 0)

    def test_a_dry_run_reports_the_same_and_writes_nothing(self,
                                                           in_memory_page):
        page = leaky_page(in_memory_page)
        rep = cu.clean_page(page.page_id, apply=False)
        assert (rep["edited"], rep["archived"]) == (1, 1)
        assert texts(notion_api.children(page.page_id))[0] == BODY_LEAK
