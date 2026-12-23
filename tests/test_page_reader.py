"""The audit's page reader, which other areas share, reads through the client."""
from in_memory_page import para, text, texts
import verify_sections as vs

TITLE = {"Paper Pages": {"id": "title", "type": "title", "title": [
    {"type": "text", "text": {"content": "An invented title", "link": None},
     "plain_text": "An invented title", "href": None}]}}


def paragraphs(count):
    return [para(text(f"Paragraph {n}.")) for n in range(1, count + 1)]


class TestReadingAPage:

    def test_every_block_of_a_long_page_is_read_in_order(self, in_memory_page):
        page = in_memory_page(paragraphs(150))
        assert texts(vs.fetch_blocks(page.page_id)) == [
            f"Paragraph {n}." for n in range(1, 151)]

    def test_a_read_survives_a_dropped_connection(self, in_memory_page):
        page = in_memory_page(paragraphs(3))
        page.fail_next("dropped")
        assert texts(vs.fetch_blocks(page.page_id)) == [
            "Paragraph 1.", "Paragraph 2.", "Paragraph 3."]

    def test_the_title_is_read_from_the_page(self, in_memory_page):
        page = in_memory_page(properties=TITLE)
        assert vs.page_title(page.page_id) == "An invented title"
