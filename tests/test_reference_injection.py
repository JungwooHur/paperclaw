"""The reference list goes on the page in one append, and each entry learns
the block it was written to."""
import itertools
import re

import pytest

import extract_paper_figures as ef
import heal_paper_pages as hp
from in_memory_page import (heading, nth_append, paper_row, para, plain, text,
                            texts)
import link_references as lr
import notion_api


def entries(count, text="A. Author{n}. An invented title {n}."):
    return [{"num": n, "label": str(n), "text": text.format(n=n)}
            for n in range(1, count + 1)]


def written(count):
    """The paragraph each of `count` entries is written as."""
    return [f"[{n}] A. Author{n}. An invented title {n}."
            for n in range(1, count + 1)]


class TestWritingTheList:

    def test_a_list_longer_than_one_request_lands_whole_and_in_order(
            self, in_memory_page):
        page = in_memory_page()
        lr.inject_references(page.page_id, entries(150), apply=True)
        assert texts(notion_api.children(page.page_id)) == (
            ["References"] + written(150))

    def test_each_entry_learns_its_own_block(self, in_memory_page):
        page = in_memory_page()
        ids = lr.inject_references(page.page_id, entries(150), apply=True)
        by_id = {b["id"]: plain(b) for b in notion_api.children(page.page_id)}
        assert {num: by_id[bid] for num, bid in ids.items()} == dict(
            enumerate(written(150), 1))

    def test_an_entry_over_the_block_limit_is_cut_to_fit(self, in_memory_page):
        page = in_memory_page()
        lr.inject_references(
            page.page_id, entries(3, "An invented title that runs on. " * 80),
            apply=True)
        assert [len(t) for t in texts(notion_api.children(page.page_id))] == [
            len("References"), 2000, 2000, 2000]

    def test_a_dry_run_writes_nothing(self, in_memory_page):
        page = in_memory_page()
        assert lr.inject_references(page.page_id, entries(3), apply=False) == {}
        assert notion_api.children(page.page_id) == []

    def test_a_lost_append_reports_the_entries_known_to_have_landed(
            self, in_memory_page):
        page = in_memory_page()
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError) as err:
            lr.inject_references(page.page_id, entries(150), apply=True)
        assert isinstance(err.value.__cause__, notion_api.OutcomeUnknown)
        assert err.value.landed == 99

    def test_the_failure_counts_entries_not_children(self, in_memory_page):
        page = in_memory_page()
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError) as err:
            lr.inject_references(page.page_id, entries(150), apply=True)
        assert "99 of 150" in str(err.value)
        assert not re.search(r"\d+ children", str(err.value))


NOW = "2099-01-01T00:00:00.000Z"    # never older than the healer's age gate
SENTENCE = "이 문장은 번역된 본문 한 문단을 흉내 낸 예시 문장이다. "
CITING = "앞선 연구 (Doe120 et al., 2020)를 따른다."


def authors(n, hangul_from):
    """Entry `n`'s authors, a second one named in Hangul from entry
    `hangul_from` on; invented."""
    return f"Jane Doe{n} and 홍길동." if n >= hangul_from else f"Jane Doe{n}."


def natbib(count, hangul_from=float("inf")):
    """A LaTeXML bibliography of `count` author-year entries; invented."""
    return '<ul class="ltx_biblist">\n' + "".join(
        f'<li id="bib.bib{n}" class="ltx_bibitem"><span class="ltx_tag '
        f'ltx_role_refnum ltx_tag_bibitem">Doe{n} et&nbsp;al. [2020]</span>\n'
        f'<span class="ltx_bibblock">\n{authors(n, hangul_from)}\n</span>\n'
        f'<span class="ltx_bibblock">Invented title {n}.\n</span></li>\n'
        for n in range(1, count + 1)) + "</ul>\n"


def natbib_written(count, hangul_from=float("inf")):
    """The paragraph each of `natbib(count, hangul_from)`'s entries is
    written as."""
    return [f"[Doe{n} et al. [2020]] {authors(n, hangul_from)} "
            f"Invented title {n}." for n in range(1, count + 1)]


def translated():
    """Six translated sections, the last citing entry 120 by author and
    year, as a write takes them."""
    blocks = []
    for n in range(1, 7):
        blocks += [heading(f"{n} Section {n} (섹션 {n})"),
                   para(text(SENTENCE * 30))]
    return blocks + [para(text(CITING))]


ARXIV_ROW = paper_row("https://arxiv.org/abs/2401.12345")


def translated_page(in_memory_page):
    return in_memory_page(translated(), ARXIV_ROW)


def wire(monkeypatch, count, hangul_from=float("inf")):
    """Points the source fetch at `natbib(count, hangul_from)`."""
    monkeypatch.setattr(ef, "fetch_html", lambda _a: (
        natbib(count, hangul_from), "https://example.org/"))


def heal(page_id):
    return lr.heal_references(page_id, apply=True, created_time=NOW)


def listed(page_id):
    """The texts of the page's blocks below its first References heading."""
    lines = texts(notion_api.children(page_id))
    return lines[lines.index("References") + 1:]


class TestACutListIsRecorded:

    def test_a_cut_list_leaves_a_record(self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        assert lr.cut_record(page.page_id) == {"page": page.page_id,
                                               "landed": 99}

    def test_a_write_stopped_before_its_end_leaves_no_record(
            self, monkeypatch, in_memory_page):

        class Killed(BaseException):
            """The process stopping where it is raised."""

        def stopped(_record, f):
            f.write('{"page": ')
            raise Killed

        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        monkeypatch.setattr(lr.json, "dump", stopped)
        with pytest.raises(Killed):
            heal(page.page_id)
        assert lr.cut_record(page.page_id) is None

    def test_a_whole_list_leaves_none(self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2), applied=True)
        assert heal(page.page_id)["refs"] == "injected 150"
        assert lr.cut_record(page.page_id) is None

    def test_with_no_record_a_cut_list_is_left_unread(self, monkeypatch,
                                                      in_memory_page):
        page = in_memory_page(translated() + [heading("References")] + [
            para(text(t)) for t in natbib_written(99)], ARXIV_ROW)
        before = notion_api.children(page.page_id)
        wire(monkeypatch, 150)
        fetched, fetch = [], ef.fetch_html
        monkeypatch.setattr(ef, "fetch_html",
                            lambda arxiv: fetched.append(arxiv) or fetch(arxiv))
        assert heal(page.page_id)["refs"] == "already present"
        assert notion_api.children(page.page_id) == before
        assert fetched == []


class TestACutListIsCompleted:

    def test_the_next_run_leaves_every_entry_once(self, monkeypatch,
                                                  in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        heal(page.page_id)
        assert texts(notion_api.children(page.page_id)).count("References") == 1
        assert listed(page.page_id) == natbib_written(150)

    def test_the_rest_lands_after_the_last_entry_and_the_record_goes(
            self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        notion_api.append(page.page_id, [{"type": "callout", "callout": {
            "rich_text": [text("A saved answer.")]}}])
        assert heal(page.page_id)["refs"] == "completed 51 of 150"
        assert listed(page.page_id) == natbib_written(150) + ["A saved answer."]
        assert lr.cut_record(page.page_id) is None

    def test_the_completed_list_is_linked(self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        assert heal(page.page_id)["author_year_linked"] == 1
        blocks = notion_api.children(page.page_id)
        by_id = {b["id"].replace("-", ""): plain(b) for b in blocks}
        cited = next(b for b in blocks if plain(b) == CITING)
        hrefs = [s["href"] for s in cited["paragraph"]["rich_text"]
                 if s["href"]]
        assert [by_id[h.rsplit("#", 1)[1]] for h in hrefs] == [
            natbib_written(150)[119]]

    def test_a_cut_completion_is_completed_by_the_run_after(
            self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 250)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError) as err:
            heal(page.page_id)
        assert err.value.landed == 199
        assert lr.cut_record(page.page_id) == {"page": page.page_id,
                                               "landed": 199}
        heal(page.page_id)
        assert listed(page.page_id) == natbib_written(250)
        assert lr.cut_record(page.page_id) is None

    def test_the_healer_prints_the_completion(self, monkeypatch,
                                              in_memory_page, capsys):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        hp.report_references(page.page_id, heal(page.page_id))
        assert (f"{page.page_id}: REFERENCES completed 51 of 150 entries"
                in capsys.readouterr().out)

    def test_the_healer_prints_a_record_removed_from_a_list_left(
            self, monkeypatch, in_memory_page, capsys):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        blocks = notion_api.children(page.page_id)
        notion_api.archive_block(
            next(b for b in blocks if plain(b) == "References")["id"])
        hp.report_references(page.page_id, heal(page.page_id))
        assert (f"{page.page_id}: REFERENCES cut-list record removed: no "
                f"References heading" in capsys.readouterr().out)

    def test_a_list_a_person_changed_is_left_and_its_record_removed(
            self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        blocks = notion_api.children(page.page_id)
        edited = next(b for b in blocks if plain(b) == natbib_written(150)[49])
        notion_api.update_block(edited["id"], {"paragraph": {"rich_text": [
            text("[Doe50 et al. [2020]] Jane Doe50. Retitled.")]}})
        before = notion_api.children(page.page_id)
        report = heal(page.page_id)
        assert notion_api.children(page.page_id) == before
        assert lr.cut_record(page.page_id) is None
        assert report["record"]

    def test_a_list_whose_missing_entries_are_below_it_is_left(
            self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        notion_api.append(page.page_id, [{"type": "callout", "callout": {
            "rich_text": [text("A saved answer.")]}}] + [
                para(text(t)) for t in natbib_written(150)[99:]])
        before = notion_api.children(page.page_id)
        report = heal(page.page_id)
        assert notion_api.children(page.page_id) == before
        assert lr.cut_record(page.page_id) is None
        assert report["record"]


def nth_children_read(n):
    """A `fail_when` matcher accepting the `n`-th read of children it sees, 1
    the first."""
    seen = itertools.count(1)
    return lambda method, path: (method == "GET"
                                 and path.split("?")[0].endswith("/children")
                                 and next(seen) == n)


def linked_to(page_id):
    """The texts of the blocks the citing paragraph links to."""
    blocks = notion_api.children(page_id)
    by_id = {b["id"].replace("-", ""): plain(b) for b in blocks}
    cited = next(b for b in blocks if plain(b) == CITING)
    return [by_id[s["href"].rsplit("#", 1)[1]]
            for s in cited["paragraph"]["rich_text"] if s["href"]]


class TestALostAppendThatApplied:

    def test_a_lost_last_request_links_in_the_same_run(self, monkeypatch,
                                                       in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2), applied=True)
        assert heal(page.page_id)["refs"] == "injected 150"
        assert listed(page.page_id) == natbib_written(150)
        assert linked_to(page.page_id) == [natbib_written(150)[119]]

    def test_a_lost_middle_request_is_completed_by_the_next_run(
            self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 250)
        page.fail_when("dropped", nth_append(2), applied=True)
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        heal(page.page_id)
        assert listed(page.page_id) == natbib_written(250)
        assert linked_to(page.page_id) == [natbib_written(250)[119]]

    def test_a_lost_completion_links_in_the_same_run(self, monkeypatch,
                                                     in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 250)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        page.fail_when("dropped", nth_append(2), applied=True)
        assert heal(page.page_id)["refs"] == "completed 151 of 250"
        assert listed(page.page_id) == natbib_written(250)
        assert linked_to(page.page_id) == [natbib_written(250)[119]]

    def test_a_failed_read_after_it_lets_the_failure_stand(self, monkeypatch,
                                                           in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2), applied=True)
        page.fail_when("conflict", nth_children_read(2))
        with pytest.raises(lr.ListCutShortError) as err:
            heal(page.page_id)
        assert isinstance(err.value.__cause__, notion_api.OutcomeUnknown)
        assert listed(page.page_id) == natbib_written(150)

    def test_the_whole_list_it_recorded_is_linked_by_the_next_run(
            self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2), applied=True)
        page.fail_when("conflict", nth_children_read(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        heal(page.page_id)
        assert listed(page.page_id) == natbib_written(150)
        assert linked_to(page.page_id) == [natbib_written(150)[119]]
        assert lr.cut_record(page.page_id) is None

    def test_the_healer_prints_the_record_of_a_whole_list_removed(
            self, monkeypatch, in_memory_page, capsys):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 150)
        page.fail_when("dropped", nth_append(2), applied=True)
        page.fail_when("conflict", nth_children_read(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        hp.report_references(page.page_id, heal(page.page_id))
        assert (f"{page.page_id}: REFERENCES cut-list record removed: the "
                f"list is whole" in capsys.readouterr().out)


class TestAWholeListIsNeverCompleted:
    """101 entries, the last two naming an author in Hangul: the boundary
    reads the list only through entry 99."""

    def test_no_run_after_the_first_writes(self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 101, hangul_from=100)
        assert heal(page.page_id)["refs"] == "injected 101"
        written = notion_api.children(page.page_id)
        for _ in range(2):
            heal(page.page_id)
        assert notion_api.children(page.page_id) == written

    def test_a_relink_adds_no_entry(self, monkeypatch, in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 101, hangul_from=100)
        heal(page.page_id)
        for _ in range(3):
            lr.link_page(page.page_id, apply=True, relink=True)
        assert listed(page.page_id) == natbib_written(101, hangul_from=100)

    def test_a_completed_list_never_reads_as_cut_again(self, monkeypatch,
                                                       in_memory_page):
        page = translated_page(in_memory_page)
        wire(monkeypatch, 101, hangul_from=100)
        page.fail_when("dropped", nth_append(2))
        with pytest.raises(lr.ListCutShortError):
            heal(page.page_id)
        assert heal(page.page_id)["refs"] == "completed 2 of 101"
        completed = notion_api.children(page.page_id)
        for _ in range(2):
            heal(page.page_id)
        assert notion_api.children(page.page_id) == completed
        for _ in range(2):
            lr.link_page(page.page_id, apply=True, relink=True)
        assert listed(page.page_id) == natbib_written(101, hangul_from=100)
