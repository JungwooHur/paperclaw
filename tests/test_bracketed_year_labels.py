"""A reference list labelled `Doe et al. [2021]` must be recognised as one.

natbib's author-year style puts the year in square brackets, so LaTeXML writes
the entry's tag as `Doe et al. [2021]`. Two halves disagreed about it:

  * the parser stripped EVERY leading and trailing bracket from the tag, the
    year's closing one included, so the list went out as `[Doe et al. [2021] …`;
  * the boundary refused any label holding a bracket at all.

Neither alone loses the list, but together they meant no entry was an entry. The
back-matter healer archived the list as a translated bibliography, the reference
healer found none and wrote it again, and that repeated on every cycle — each
edit keeping the page inside the window that brings the healers back.

The names below are invented.
"""
import pytest

import extract_paper_figures as ef
import link_references as lr
from in_memory_page import paper_row
import notion_api
import reference_section as rs
import strip_backmatter as sb


def natbib_item(num, tag, authors, title):
    return (f'<li id="bib.bib{num}" class="ltx_bibitem">'
            f'<span class="ltx_tag ltx_role_refnum ltx_tag_bibitem">{tag}</span>\n'
            f'<span class="ltx_bibblock">\n{authors}\n</span>\n'
            f'<span class="ltx_bibblock">{title}\n</span></li>\n')


NATBIB = ('<ul class="ltx_biblist">\n'
          + natbib_item(1, "Doe et&nbsp;al. [2021]", "Jane Doe, Ann Two, and Bo Three.",
                        "A first invented title.")
          + natbib_item(2, "Roe and Poe [2019]", "Rick Roe and Pat Poe.",
                        "A second invented title.")
          + natbib_item(3, "Smith [2020a]", "Sam Smith.", "A third invented title.")
          + '</ul>\n')
LABELS = ["Doe et al. [2021]", "Roe and Poe [2019]", "Smith [2020a]"]


def rich(text):
    return [{"type": "text", "text": {"content": text}, "plain_text": text}]


def block(bid, kind, text):
    return {"id": bid, "type": kind, kind: {"rich_text": rich(text)}}


def para(text):
    return block("p", "paragraph", text)


SENTENCE = "이 문장은 번역된 본문 한 문단을 흉내 낸 예시 문장이다. "


def body(sections=6, chars=1500):
    """A translated page: headings, each with a Korean paragraph of `chars`."""
    text = (SENTENCE * (chars // len(SENTENCE) + 1))[:chars]
    out = []
    for n in range(1, sections + 1):
        out += [block(f"h{n}", "heading_1", f"{n} Section {n} (섹션 {n})"),
                block(f"b{n}", "paragraph", text)]
    return out


def unsaved(b):
    """`b` as a write takes it: without its id."""
    return {k: v for k, v in b.items() if k != "id"}


def live(page_id):
    """The page's blocks, as Notion reads them."""
    return notion_api.children(page_id)


def written_entries(in_memory_page, entries):
    """The paragraph text `inject_references` writes for each entry."""
    page = in_memory_page()
    lr.inject_references(page.page_id, entries, apply=True)
    return [rs.block_text(b) for b in live(page.page_id)[1:]]


class TestTheLabelKeepsItsYear:

    def test_the_year_keeps_its_closing_bracket(self):
        assert [e["label"] for e in lr.parse_bibliography(NATBIB)] == LABELS

    def test_only_one_enclosing_pair_is_removed(self):
        wrapped = natbib_item(1, "[Doe et al. [2021]]", "Jane Doe.", "A title.")
        assert lr.parse_bibliography(wrapped)[0]["label"] == "Doe et al. [2021]"

    def test_the_written_entry_opens_with_the_whole_label(self, in_memory_page):
        texts = written_entries(in_memory_page, lr.parse_bibliography(NATBIB))
        assert texts[0].startswith("[Doe et al. [2021]] Jane Doe")


class TestTheBoundarySeesTheList:

    def test_every_written_entry_is_an_entry(self, in_memory_page):
        texts = written_entries(in_memory_page, lr.parse_bibliography(NATBIB))
        assert all(rs.is_entry(para(t)) for t in texts)

    def test_the_list_has_a_span(self, in_memory_page):
        texts = written_entries(in_memory_page, lr.parse_bibliography(NATBIB))
        page = body(2) + [block("ref", "heading_1", "References")]
        page += [block(f"e{i}", "paragraph", t) for i, t in enumerate(texts)]
        assert rs.list_spans(page) == [(4, 8)]

    def test_back_matter_stripping_leaves_it_alone(self, in_memory_page):
        texts = written_entries(in_memory_page, lr.parse_bibliography(NATBIB))
        page = in_memory_page(
            [unsaved(b)
             for b in body() + [block("ref", "heading_1", "References")]
             + [block(f"e{i}", "paragraph", t) for i, t in enumerate(texts)]])
        report = sb.strip_backmatter(page.page_id, apply=True)
        assert (report["backmatter_from"], report["archived"]) == (None, 0)
        assert len(notion_api.children(page.page_id)) == 16


class TestTheGuardsStillHold:
    """Allowing an inner bracket must not let prose in. These pass on the old,
    stricter pattern too; they pin what the loosened one may not accept."""

    def test_an_aside_citing_something_mid_bracket_is_prose(self):
        assert not rs.is_entry(para("[see [12] below] for the derivation"))

    def test_an_inner_group_alone_is_not_a_label(self):
        assert not rs.is_entry(para("[[2021]] for the derivation"))

    def test_an_inner_group_with_no_digit_is_not_a_label(self):
        assert not rs.is_entry(para("[see [below]] for the derivation"))

    def test_a_long_label_is_refused_even_with_an_inner_year(self):
        assert not rs.is_entry(para(
            "[as the authors of that study conceded [2021]] it did not hold"))

    def test_a_translated_entry_is_still_refused(self):
        assert not rs.is_entry(para("[Doe et al. [2021]] 저자. 어떤 제목."))

    def test_the_mangled_form_is_not_an_entry(self):
        # A list already written as `[Doe et al. [2021] …` is NOT protected. It
        # is replaced instead: by back-matter stripping and the injector, or by
        # the injector alone once it is too long to strip (see below).
        assert not rs.is_entry(para("[Doe et al. [2021] Jane Doe. A title."))


class TestReadingTheListBack:
    """`ref_ids_from_texts` maps blocks already on the page to their entries by
    the label each opens with. It has to read the label exactly as written."""

    def test_every_written_entry_maps_to_its_block(self, in_memory_page):
        entries = [{"num": n, "label": label, "text": f"Author {n}. A title."}
                   for n, label in enumerate(LABELS, 1)]
        texts = written_entries(in_memory_page, entries)
        found = lr.ref_ids_from_texts({f"b{i}": t for i, t in enumerate(texts)}, entries)
        assert found == {1: "b0", 2: "b1", 3: "b2"}


NOW = "2099-01-01T00:00:00.000Z"    # never older than the healer's age gate


def paper(in_memory_page, blocks):
    """An in-memory page holding `blocks`, a paper's row whose `Paper URL` is
    an arXiv address."""
    return in_memory_page(blocks, paper_row("https://arxiv.org/abs/2401.12345"))


def wire(monkeypatch, html):
    """Point the source fetch at `html`."""
    monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, "https://example.org/"))


def cycle(page_id):
    """Back-matter stripping, then the reference healer, as a healer cycle
    runs them."""
    return (sb.strip_backmatter(page_id, apply=True),
            lr.heal_references(page_id, apply=True, created_time=NOW))


class TestTheHealerCycleSettles:
    """Back-matter stripping, then the reference healer, as one healer cycle runs
    them — against a page held in memory instead of Notion."""

    def test_a_list_written_once_stays(self, monkeypatch, in_memory_page):
        page = paper(in_memory_page, body())
        wire(monkeypatch, NATBIB)
        _, first = cycle(page.page_id)
        assert first["refs"] == "injected 3"
        written = live(page.page_id)
        for _ in range(3):
            stripped, healed = cycle(page.page_id)
            assert stripped["archived"] == 0
            assert healed["refs"] == "already present"
        assert live(page.page_id) == written

    def test_a_list_already_written_mangled_is_replaced_once(
            self, monkeypatch, in_memory_page):
        # What the old parser wrote: the label lost its year's closing bracket.
        mangled = [block("old-ref", "heading_1", "References")] + [
            block(f"old{i}", "paragraph", f"[{label[:-1]}] Author {i}. A title.")
            for i, label in enumerate(LABELS)]
        page = paper(in_memory_page, body() + mangled)
        wire(monkeypatch, NATBIB)
        stripped, healed = cycle(page.page_id)
        assert stripped["archived"] == len(mangled)
        assert healed["refs"] == "injected 3"
        stripped, healed = cycle(page.page_id)
        assert (stripped["archived"], healed["refs"]) == (0, "already present")
        texts = [rs.block_text(b) for b in live(page.page_id)]
        assert texts[-3].startswith("[Doe et al. [2021]] ")


class TestAuthorYearCitationsAreLinked:
    """The body of a natbib paper cites `(Doe et al., 2021)`, and the index that
    links it is keyed by the name and year in each entry's label. The parser
    takes the label out of the entry's text, so an index read from the text was
    empty and not one such citation was ever linked."""

    def test_every_entry_is_indexed_by_its_label(self):
        index = lr.author_year_index(lr.parse_bibliography(NATBIB))
        assert index == {("doe et al", "2021"): 1, ("roe and poe", "2019"): 2,
                         ("smith", "2020a"): 3}

    def citations_linked(self, sentence):
        entries = lr.parse_bibliography(NATBIB)
        page = body(1) + [block("c", "paragraph", sentence)]
        return lr.link_author_year(
            "page", page, lr.author_year_index(entries),
            {e["num"]: f"ref{e['num']}" for e in entries},
            {e["num"]: e["text"] for e in entries}, apply=False)

    def test_a_citation_in_the_body_is_linked(self):
        assert self.citations_linked("앞선 연구 (Doe et al., 2021)에서 보였다.") == 1

    def test_a_non_breaking_space_in_the_body_still_matches(self):
        assert self.citations_linked("앞선 연구 (Doe et\xa0al., 2021)에서 보였다.") == 1

    def test_the_healer_links_them_when_it_writes_the_list(
            self, monkeypatch, in_memory_page):
        cited = block("c", "paragraph", "앞선 연구 (Roe and Poe, 2019)를 따른다.")
        page = paper(in_memory_page, body() + [cited])
        wire(monkeypatch, NATBIB)
        report = lr.heal_references(page.page_id, apply=True, created_time=NOW)
        assert (report["refs"], report["author_year_linked"]) == ("injected 3", 1)


def natbib_list(labels, author="Jane Doe{n}."):
    return ('<ul class="ltx_biblist">\n'
            + "".join(natbib_item(n, label, author.format(n=n), f"Invented title {n}.")
                      for n, label in enumerate(labels, 1))
            + '</ul>\n')


# Three labels the boundary refuses: 47 characters with the year, where a label
# may hold 40. Invented names; a consortium-style author list reaches that.
LONG = [f"Invented Consortium Number {n} Team et&nbsp;al. [20{10 + n}]" for n in (1, 2, 3)]
SOME_LONG = natbib_list(LONG + [f"Doe{n} et&nbsp;al. [20{10 + n}]" for n in range(4, 11)])


class TestTheWriterWritesOnlyWhatTheBoundaryReads:
    """`strip_backmatter` decides whether a list is ours by reading its labels;
    the injector's own guard reads only the heading. So any list with more than
    a fifth of its labels outside the boundary's grammar was archived and written
    again on every cycle. The writer now asks the boundary before it writes."""

    def test_the_label_check_agrees_with_the_boundary(self):
        for label in ["7", "ACDE12", "VSP + 17", "Doe et al. [2021]",
                      "Doe et al. (2021)", "Fou"]:
            assert rs.is_label(label), label
        for label in ["Invented Consortium Number 1 Team et al. [2011]",
                      "Doe [n.d.]", "Invented", "see below", "홍길동 [2020]"]:
            assert not rs.is_label(label), label

    def test_a_label_it_would_refuse_is_written_as_the_entry_number(
            self, in_memory_page):
        texts = written_entries(in_memory_page,
                                lr.parse_bibliography(SOME_LONG))
        assert texts[0].startswith("[1] Jane Doe1.")
        assert texts[3].startswith("[Doe4 et al. [2014]] Jane Doe4.")

    def test_every_written_entry_is_read_back(self, in_memory_page):
        entries = lr.parse_bibliography(SOME_LONG)
        texts = written_entries(in_memory_page, entries)
        found = lr.ref_ids_from_texts({f"b{i}": t for i, t in enumerate(texts)}, entries)
        assert len(found) == len(entries)

    def test_a_list_with_some_long_labels_settles(self, monkeypatch,
                                                  in_memory_page):
        page = paper(in_memory_page, body(30))
        wire(monkeypatch, SOME_LONG)
        cycle(page.page_id)
        written = live(page.page_id)
        for _ in range(3):
            cycle(page.page_id)
        assert live(page.page_id) == written
        assert rs.list_spans(written) == [(60, 71)]

    # An English bibliography that gives three authors' names in Hangul: no label
    # can make those entries readable, so the list cannot be written at all.
    HANGUL = natbib_list([f"Doe{n} et&nbsp;al. [20{10 + n}]" for n in range(1, 11)],
                         author="Jane Doe{n} and 홍길동.")

    def test_a_list_the_boundary_cannot_read_is_never_written(
            self, monkeypatch, in_memory_page):
        page = paper(in_memory_page, body(30))
        before = live(page.page_id)
        wire(monkeypatch, self.HANGUL)
        for _ in range(4):
            _, report = cycle(page.page_id)
        assert report["refs"] == "not written"
        assert live(page.page_id) == before

    def test_force_does_not_trade_a_list_for_nothing(self, monkeypatch,
                                                     in_memory_page):
        texts = written_entries(in_memory_page, lr.parse_bibliography(NATBIB))
        page = paper(
            in_memory_page, body() + [block("ref", "heading_1", "References")]
            + [block(f"e{i}", "paragraph", t) for i, t in enumerate(texts)])
        wire(monkeypatch, self.HANGUL)
        assert lr.link_page(page.page_id, apply=True,
                            force=True)["refs"] == "not written"
        assert len(rs.list_spans(live(page.page_id))) == 1

    def test_the_injector_refuses_it_whoever_calls_it(self, in_memory_page):
        for html in (self.HANGUL, natbib_list(["Doe [2021]", "Roe [2022]"])):
            with pytest.raises(lr.UnreadableList):
                written_entries(in_memory_page, lr.parse_bibliography(html))


TWENTY = natbib_list([f"Doe{n} et&nbsp;al. [20{10 + n % 10}]" for n in range(1, 21)])


def mangled_list(html):
    """The list as the old parser wrote it: every label lost its year's `]`."""
    return [block("old-ref", "heading_1", "References")] + [
        block(f"old{i}", "paragraph", f"[{e['label'][:-1]}] {e['text']}")
        for i, e in enumerate(lr.parse_bibliography(html))]


def headings_named_references(page_id):
    return [b["id"] for b in live(page_id) if rs.block_text(b) == "References"]


class TestAListWeWroteButCannotRead:
    """A list already written in the broken form is removed by back-matter
    stripping only while it is under half the page. Past that, stripping refuses
    and the injector sees a heading it cannot parse, so the broken list stayed
    for good. It is recognised by its text instead, and replaced."""

    def test_one_longer_than_half_the_page_is_replaced(self, monkeypatch,
                                                       in_memory_page):
        page = paper(in_memory_page, body(6) + mangled_list(TWENTY))
        wire(monkeypatch, TWENTY)
        stripped, healed = cycle(page.page_id)
        assert "refused" in stripped
        assert (healed["refs"], healed["replaced"]) == ("injected 20", 21)
        assert len(headings_named_references(page.page_id)) == 1
        written = live(page.page_id)
        assert rs.list_spans(written) == [(12, 33)]
        for _ in range(2):
            stripped, healed = cycle(page.page_id)
            assert (stripped["archived"], healed["refs"]) == (0, "already present")
        assert live(page.page_id) == written

    def test_force_replaces_it_instead_of_adding_a_second(self, monkeypatch,
                                                          in_memory_page):
        page = paper(in_memory_page, body(6) + mangled_list(TWENTY))
        wire(monkeypatch, TWENTY)
        lr.link_page(page.page_id, apply=True, force=True)
        assert len(headings_named_references(page.page_id)) == 1

    def test_only_the_entries_are_taken_down(self, monkeypatch, in_memory_page):
        # A translation appended below a list placed before it arrived can open
        # with a paragraph; it sits under the list's heading and is not the list.
        after = block("after", "paragraph", SENTENCE * 20)
        page = paper(in_memory_page, body(6) + mangled_list(TWENTY) + [after])
        wire(monkeypatch, TWENTY)
        lr.heal_references(page.page_id, apply=True, created_time=NOW)
        ids = {b["id"] for b in live(page.page_id)}
        assert "after" in ids and not ids & {"old-ref", "old0", "old19"}

    def test_a_list_that_is_not_ours_is_left_alone(self, monkeypatch,
                                                   in_memory_page):
        translated = [block("ref", "heading_1", "References")] + [
            block(f"t{n}", "paragraph", f"[{n}] 제인 도{n} 그리고 앤 투. 지어낸 제목 {n}.")
            for n in range(1, 21)]
        page = paper(in_memory_page, body(6) + translated)
        before = live(page.page_id)
        wire(monkeypatch, TWENTY)
        healed = lr.heal_references(page.page_id, apply=True, created_time=NOW)
        assert healed["refs"] == "already present (unparsed)"
        assert live(page.page_id) == before

    def test_nothing_is_written_when_the_old_list_will_not_go(
            self, monkeypatch, in_memory_page):
        page = paper(in_memory_page, body(6) + mangled_list(TWENTY))
        seeded = {b["id"] for b in live(page.page_id)}
        page.fail_when("conflict", lambda method, path: path == "/blocks/old7")
        wire(monkeypatch, TWENTY)
        healed = lr.heal_references(page.page_id, apply=True, created_time=NOW)
        assert "stopped with 14 block(s) left" in healed["error"]
        assert {b["id"] for b in live(page.page_id)} <= seeded
        # The heading is archived last, so the next run still finds the rest.
        assert headings_named_references(page.page_id) == ["old-ref"]

    def test_an_entry_cut_off_at_the_block_limit_is_still_ours(self):
        long_text = "Jane Doe and Ann Two. " + "An invented title that runs on. " * 80
        entries = [{"num": n, "label": f"Doe{n} et al. [2021]", "text": f"{n} {long_text}"}
                   for n in range(1, 4)]
        page = [block("ref", "heading_1", "References")] + [
            block(f"e{n}", "paragraph", f"[Doe{n} et al. [2021] {e['text']}"[:2000])
            for n, e in enumerate(entries, 1)]
        assert lr.own_unread_list(page, entries) == ("ref", ["e1", "e2", "e3"])


class TestAnAmbiguousAuthorYearIsNotLinked:
    """Two entries can carry the same label: a corporate author's two reports of
    one year, with no `a`/`b` to tell them apart. A body citation then names
    either one and the index cannot say which. Keeping the last entry linked
    every citation of the first to the wrong work."""

    TWINS = ('<ul class="ltx_biblist">\n'
             + natbib_item(1, "Acme [2022]", "Acme.", "A first invented report.")
             + natbib_item(2, "Acme [2022]", "Acme.", "A second invented report.")
             + natbib_item(3, "Roe and Poe [2019]", "Rick Roe and Pat Poe.",
                           "An invented title.")
             + '</ul>\n')

    def test_the_shared_key_is_left_out_of_the_index(self):
        index = lr.author_year_index(lr.parse_bibliography(self.TWINS))
        assert index == {("roe and poe", "2019"): 3}

    def test_a_citation_of_either_is_left_unlinked(self):
        entries = lr.parse_bibliography(self.TWINS)
        page = body(1) + [block("c", "paragraph",
                                "보고서 (Acme, 2022)와 (Roe and Poe, 2019)를 따른다.")]
        linked = lr.link_author_year(
            "page", page, lr.author_year_index(entries),
            {e["num"]: f"ref{e['num']}" for e in entries},
            {e["num"]: e["text"] for e in entries}, apply=False)
        assert linked == 1


def citation_target(page_id):
    """The block the body's author-year citation links to, without dashes."""
    cited = next(b for b in live(page_id) if b["id"] == "c")
    url = next(s["href"] for s in cited["paragraph"]["rich_text"] if s.get("href"))
    return url.rsplit("#", 1)[1]


def live_ids(page_id):
    """The ids of the page's blocks, without dashes."""
    return {b["id"].replace("-", "") for b in live(page_id)}


class TestAuthorYearLinksFollowARebuiltList:
    """Rebuilding the list gives every entry a new block. `link_author_year`
    skipped every span that already carried a link, so after a rebuild each
    author-year citation in the body pointed at an archived block, which reads
    exactly like a working link until it is clicked."""

    def linked_page(self, monkeypatch, in_memory_page):
        page = paper(in_memory_page, body() + [block(
            "c", "paragraph", "앞선 연구 (Roe and Poe, 2019)를 따른다.")])
        wire(monkeypatch, NATBIB)
        report = lr.heal_references(page.page_id, apply=True, created_time=NOW)
        assert report["author_year_linked"] == 1
        return page.page_id

    def translation_below(self, page_id):
        # The rest of the translation arrived after the list had been written.
        for n in range(7, 13):
            notion_api.append(page_id, [
                unsaved(block(f"h{n}", "heading_1",
                              f"{n} Section {n} (섹션 {n})")),
                unsaved(block(f"b{n}", "paragraph", SENTENCE * 20))])

    def test_force_repoints_them(self, monkeypatch, in_memory_page):
        page_id = self.linked_page(monkeypatch, in_memory_page)
        before = citation_target(page_id)
        report = lr.link_page(page_id, apply=True, force=True)
        assert report["author_year_linked"] == 1
        assert citation_target(page_id) != before
        assert citation_target(page_id) in live_ids(page_id)

    def test_a_link_already_on_its_entry_is_left_alone(self, monkeypatch,
                                                       in_memory_page):
        page_id = self.linked_page(monkeypatch, in_memory_page)
        before = citation_target(page_id)
        assert lr.link_page(page_id, apply=True,
                            relink=True)["author_year_linked"] == 0
        assert citation_target(page_id) == before

    def test_the_healer_leaves_a_readable_list_where_it_is(self, monkeypatch,
                                                           in_memory_page):
        # The boundary still reads this list; only `_find_refs_heading`, which
        # counts paragraphs to the end of the page, does not. Replacing it is not
        # the healer's job, and doing so stranded the links already made.
        page_id = self.linked_page(monkeypatch, in_memory_page)
        self.translation_below(page_id)
        assert rs.list_spans(live(page_id)) == [(13, 17)]
        written = headings_named_references(page_id)
        report = lr.heal_references(page_id, apply=True, created_time=NOW)
        assert "replaced" not in report
        assert headings_named_references(page_id) == written
        assert citation_target(page_id) in live_ids(page_id)

    def test_force_rebuilds_it_and_repoints_them(self, monkeypatch,
                                                 in_memory_page):
        page_id = self.linked_page(monkeypatch, in_memory_page)
        self.translation_below(page_id)
        report = lr.link_page(page_id, apply=True, force=True)
        assert report["replaced"] == 4
        assert len(headings_named_references(page_id)) == 1
        assert citation_target(page_id) in live_ids(page_id)
