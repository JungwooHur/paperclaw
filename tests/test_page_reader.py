"""The audit reads a page's title through the client."""
import verify_sections as vs

TITLE = {"Paper Pages": {"id": "title", "type": "title", "title": [
    {"type": "text", "text": {"content": "An invented title", "link": None},
     "plain_text": "An invented title", "href": None}]}}


class TestReadingAPage:

    def test_the_title_is_read_from_the_page(self, in_memory_page):
        page = in_memory_page(properties=TITLE)
        assert vs.page_title(page.page_id) == "An invented title"
