"""The citation audit on a page: what it finds, strips and leaves alone."""
import sys
import urllib.error
import urllib.request

import pytest

from in_memory_page import heading, para, text, texts
import notion_api
import verify_citations as vc

SOURCE_URL = "https://arxiv.org/html/2401.12345"
ANCHORS = "".join(f'<a href="#bib.bib{n}" class="ltx_ref">Doe{n} et al.</a>, '
                  for n in range(1, 6))
ITEMS = "".join(f'<li id="bib.bib{n}" class="ltx_bibitem"><span class="ltx_tag '
                f'ltx_tag_bibitem">Doe{n} et al. [2020]</span></li>'
                for n in range(1, 6))
# An author-year paper's LaTeXML render, padded past the size a render needs.
AUTHOR_YEAR = (f'<html><body class="ltx_document"><p>{ANCHORS}</p>'
               f'<ul class="ltx_biblist">{ITEMS}</ul>' + " " * 50000
               + "</body></html>")
ENTRIES = ["[1] A. Author. A first title.", "[2] B. Author. A second title.",
           "[3] C. Author. A third title."]
PROPERTIES = {"title": {"id": "title", "type": "title", "title": []},
              "Paper URL": {"id": "u", "type": "url",
                            "url": "https://arxiv.org/abs/2401.12345"}}


class Response:
    """An answer of `urlopen` carrying `body`."""

    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body.encode()


@pytest.fixture
def source(monkeypatch):
    """Serves `AUTHOR_YEAR` at `SOURCE_URL` only, to a bounded fetch."""
    def urlopen(request, timeout):
        assert 0 < timeout < float("inf")
        if request.full_url != SOURCE_URL:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found",
                                         {}, None)
        return Response(AUTHOR_YEAR)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def fabricated_page(in_memory_page):
    return in_memory_page(
        [para(text("앞선 연구 [3]은 효과적이다 [4, 5].")),
         para(text("구간 [0, 1]에서 정의된다.")), heading("References")]
        + [para(text(e)) for e in ENTRIES], properties=PROPERTIES)


def audit(monkeypatch, page_id, *flags):
    """Runs the audit's command line; returns its exit code."""
    monkeypatch.setattr(sys, "argv", ["verify_citations.py", "--page", page_id,
                                      *flags])
    with pytest.raises(SystemExit) as end:
        vc.main()
    return end.value.code


class TestAnAuthorYearPage:

    def test_apply_strips_the_numbers_translation_invented(
            self, in_memory_page, source, monkeypatch):
        page = fabricated_page(in_memory_page)
        assert audit(monkeypatch, page.page_id, "--apply") == 1
        assert texts(notion_api.children(page.page_id))[0] == (
            "앞선 연구은 효과적이다.")

    def test_an_interval_and_the_reference_list_are_left_alone(
            self, in_memory_page, source, monkeypatch):
        page = fabricated_page(in_memory_page)
        assert audit(monkeypatch, page.page_id, "--apply") == 1
        assert texts(notion_api.children(page.page_id))[1:] == [
            "구간 [0, 1]에서 정의된다.", "References"] + ENTRIES

    def test_it_reports_what_it_found_and_stripped(
            self, in_memory_page, source, monkeypatch, capsys):
        page = fabricated_page(in_memory_page)
        audit(monkeypatch, page.page_id, "--apply")
        out = capsys.readouterr().out.splitlines()
        first = notion_api.children(page.page_id)[0]["id"]
        assert out[0] == "paper 2401.12345: citation style = author-year"
        assert out[1] == (f"page {page.page_id}: 3 inline citation tokens "
                          f"across 2 blocks")
        assert out[3:] == [f"  stripped {first[:8]}: 2 token(s)",
                           "APPLIED: stripped fabricated citations from 1 "
                           "block(s)."]

    def test_a_dry_run_writes_nothing(self, in_memory_page, source,
                                      monkeypatch, capsys):
        page = fabricated_page(in_memory_page)
        before = notion_api.children(page.page_id)
        assert audit(monkeypatch, page.page_id) == 1
        assert notion_api.children(page.page_id) == before
        assert capsys.readouterr().out.splitlines()[-1].startswith("DRY-RUN")

    def test_an_update_lost_to_a_server_error_is_sent_again(
            self, in_memory_page, source, monkeypatch):
        page = fabricated_page(in_memory_page)
        page.fail_when("server_error", lambda method, path: method == "PATCH")
        assert audit(monkeypatch, page.page_id, "--apply") == 1
        assert texts(notion_api.children(page.page_id))[0] == (
            "앞선 연구은 효과적이다.")
