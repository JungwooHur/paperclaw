"""Reading a bibliography from a Nature article page.

These papers have no arXiv source, so the whole citation pipeline — which reads
LaTeXML HTML — has nothing to work with and both pages ended up with no
reference list at all. Nature publishes the bibliography even where the full
text is paywalled, which is enough to inject the list and link the body's
`[N]` markers.

What it is NOT enough for is alignment: the article page carries no in-body
citation anchors, so there is nothing to check the page's numbering against. It
is used only where the numbering is the paper's own, which is the normal case
for a translation made from the paper itself.
"""
import os
import urllib.request

import pytest

from in_memory_page import heading, nth_append, para, plain, text, texts
import link_references as lr
import nature_source as ns
import notion_api


PAGE = '''
<ol>
<li class="c-article-references__item" data-counter="1"><p class="c-article-references__text" id="ref-CR1">Author, A. <i>A first work.</i> PhD thesis (1994)</p></li>
<li class="c-article-references__item" data-counter="2"><p class="c-article-references__text" id="ref-CR2">Second, B. A second work &amp; more. In <i>A Venue</i> (2006)</p></li>
<li class="c-article-references__item" data-counter="11"><p class="c-article-references__text" id="ref-CR11">Third, C. A third work (2006)</p></li>
</ol>
'''


class TestReadingTheList:

    def test_every_entry_is_found(self):
        assert len(ns.parse_bibliography(PAGE)) == 3

    def test_entries_are_numbered_as_the_paper_cites_them(self):
        assert [e["num"] for e in ns.parse_bibliography(PAGE)] == [1, 2, 11]

    def test_the_markup_inside_an_entry_is_dropped(self):
        first = ns.parse_bibliography(PAGE)[0]
        assert "<i>" not in first["text"] and "A first work" in first["text"]

    def test_entities_are_decoded(self):
        second = ns.parse_bibliography(PAGE)[1]
        assert "&amp;" not in second["text"] and "&" in second["text"]

    def test_the_label_is_the_number(self):
        assert [e["label"] for e in ns.parse_bibliography(PAGE)] == ["1", "2", "11"]

    def test_a_counter_written_with_a_period_is_still_read(self):
        # Nature's current markup writes `data-counter="1."`. Expecting bare
        # digits read a real 36-entry list as empty, so the page got no
        # bibliography and every marker stayed unlinked.
        dotted = PAGE.replace('data-counter="1"', 'data-counter="1."') \
                     .replace('data-counter="2"', 'data-counter="2."') \
                     .replace('data-counter="11"', 'data-counter="11."')
        assert [e["num"] for e in ns.parse_bibliography(dotted)] == [1, 2, 11]

    def test_a_page_without_a_bibliography_yields_nothing(self):
        assert ns.parse_bibliography("<p>본문뿐입니다</p>") == []


class TestRecognisingTheSource:

    def test_a_nature_article_url_is_one(self):
        assert ns.article_url("https://www.nature.com/articles/xxxxxxxxx")

    def test_the_http_form_too(self):
        assert ns.article_url("http://nature.com/articles/yyyyyyyyy")

    def test_a_nature_doi_is_one(self):
        # A page records its source as the DOI, not the article URL.
        assert (ns.article_url("https://doi.org/10.1038/s00000-000-00000-x")
                == "https://www.nature.com/articles/s00000-000-00000-x")

    def test_a_doi_from_another_publisher_is_not(self):
        assert ns.article_url("https://doi.org/10.1145/0000000.0000000") is None

    def test_another_publisher_is_not(self):
        assert ns.article_url("https://example.org/abs/paper") is None

    def test_nothing_is_not(self):
        assert ns.article_url("") is None


class TestLinkingByNumber:
    """With no source body to align against, the only honest mapping is the
    identity one: `[7]` means entry 7. That holds when the page's numbering is
    the paper's own, and the injected list makes it checkable by eye."""

    ENTRIES = [{"num": 1, "label": "1", "text": "A. Author. A first work."},
               {"num": 7, "label": "7", "text": "B. Second. A seventh work."}]

    def test_a_marker_maps_to_its_own_number(self):
        assert ns.identity_mapping("연구 [7] 참고", self.ENTRIES) == [7]

    def test_a_group_maps_each_member(self):
        assert ns.identity_mapping("연구 [1, 7] 참고", self.ENTRIES) == [1, 7]

    def test_a_number_with_no_entry_is_dropped(self):
        # Linking it would point at nothing; leaving it plain is honest.
        assert ns.identity_mapping("연구 [99] 참고", self.ENTRIES) == []

    def test_a_block_with_no_markers_maps_nothing(self):
        assert ns.identity_mapping("평범한 문단입니다.", self.ENTRIES) == []

    def test_a_range_is_expanded(self):
        entries = [{"num": n, "label": str(n), "text": f"work {n}"}
                   for n in (1, 2, 3)]
        assert ns.identity_mapping("연구 [1-3] 참고", entries) == [1, 2, 3]


ARTICLE = "https://www.nature.com/articles/s00000-000-0000-0"
WRITTEN = ["[1] Author, A. A first work. PhD thesis (1994)",
           "[2] Second, B. A second work & more. In A Venue (2006)",
           "[11] Third, C. A third work (2006)"]
CITING = "서론에서 [1]과 [2, 11]을 인용한다."


class Response:
    """An answer of `urlopen` carrying `body`."""

    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body.encode()


@pytest.fixture
def article(monkeypatch):
    """Serves `PAGE` at `ARTICLE` only, to a bounded fetch."""
    def urlopen(request, timeout):
        assert 0 < timeout < float("inf") and request.full_url == ARTICLE
        return Response(PAGE)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def cited_page(in_memory_page):
    return in_memory_page([para(text(CITING)), para(text("평범한 문단입니다."))])


class TestLinkingAPage:

    def test_the_list_lands_after_the_body(self, in_memory_page, article):
        page = cited_page(in_memory_page)
        ns.link_page(page.page_id, ARTICLE, apply=True)
        assert texts(notion_api.children(page.page_id)) == [
            CITING, "평범한 문단입니다.", "References"] + WRITTEN

    def test_each_marker_links_to_its_own_entry(self, in_memory_page, article):
        page = cited_page(in_memory_page)
        rep = ns.link_page(page.page_id, ARTICLE, apply=True)
        blocks = notion_api.children(page.page_id)
        by_id = {b["id"].replace("-", ""): plain(b) for b in blocks}
        links = [(s["plain_text"], by_id[s["href"].rsplit("#", 1)[1]])
                 for s in blocks[0]["paragraph"]["rich_text"] if s["href"]]
        assert links == [("1", WRITTEN[0]), ("2", WRITTEN[1]),
                         ("11", WRITTEN[2])]
        assert (plain(blocks[0]), rep["slots_linked"]) == (CITING, 3)

    def test_a_page_with_a_list_is_left_alone(self, in_memory_page, article):
        page = in_memory_page([para(text(CITING)), heading("References")]
                              + [para(text(t)) for t in WRITTEN])
        before = notion_api.children(page.page_id)
        rep = ns.link_page(page.page_id, ARTICLE, apply=True)
        assert rep["refs"] == "already present"
        assert notion_api.children(page.page_id) == before

    def test_a_dry_run_writes_nothing(self, in_memory_page, article):
        page = cited_page(in_memory_page)
        before = notion_api.children(page.page_id)
        rep = ns.link_page(page.page_id, ARTICLE)
        assert rep["refs"] == "would inject 3"
        assert notion_api.children(page.page_id) == before


def long_article(count):
    """An article page whose bibliography holds `count` invented entries."""
    return "<ol>\n" + "".join(
        f'<li class="c-article-references__item" data-counter="{n}"><p '
        f'class="c-article-references__text" id="ref-CR{n}">Author{n}, A. '
        f'An invented work {n} (2006)</p></li>\n'
        for n in range(1, count + 1)) + "</ol>\n"


class TestACutList:

    def test_leaves_no_record_and_reports_what_landed(self, monkeypatch,
                                                      in_memory_page):
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda request, timeout: Response(
                                long_article(150)))
        page = cited_page(in_memory_page)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError) as err:
            ns.link_page(page.page_id, ARTICLE, apply=True)
        assert err.value.landed == 99
        folder = lr.CUT_LISTS_DIR
        assert (os.listdir(folder) if os.path.isdir(folder) else []) == []
