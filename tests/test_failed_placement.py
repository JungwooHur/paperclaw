"""The figure injector's and the PDF media injector's placement when one of
its writes fails, and a forced run's replacing of the old images."""
import re

import pytest

import extract_paper_figures as ef
import extract_pdf_media as pm
import heal_paper_pages as hp
import notion_api
import notion_upload
from in_memory_page import layout, nth_append, paper_row

SRC = "https://render.example/html/paper/"


def para(bid, text):
    """A paragraph reading `text`, as Notion reads it."""
    return {"id": bid, "type": "paragraph",
            "paragraph": {"rich_text": [{"plain_text": text}]}}


def image(bid, caption):
    """An uploaded image captioned `caption`, none when empty, as Notion reads
    it."""
    return {"id": bid, "type": "image", "image": {
        "type": "file", "caption": [{"plain_text": caption}] if caption else []}}


def html_figure(n, caption):
    """A source figure of one image, captioned `caption`."""
    return (f'<figure id="S1.F{n}" class="ltx_figure"><img src="fig{n}.png" '
            f'alt="Refer to caption"><figcaption class="ltx_caption">{caption}'
            f'</figcaption>\n</figure>')


def pdf_figure(n, caption):
    """A figure `render_media` cropped, captioned `caption`."""
    return {"path": f"fig{n}.png", "page": n, "box": [0, 0, 1, 1],
            "caption": caption, "roman": "", "continued": []}


# Source floats of one image that are no figures.
TABLE_FLOAT = ('<figure id="S1.T1" class="ltx_table"><img src="tab1.png" '
               'alt=""><figcaption class="ltx_caption">Table 1: Results.'
               '</figcaption>\n</figure>')
ALGORITHM_FLOAT = ('<figure id="alg1" class="ltx_float ltx_float_algorithm">'
                   '<img src="alg1.png" alt=""><figcaption class="ltx_caption">'
                   'Algorithm 1 Train</figcaption>\n</figure>')
NEW = ["Figure 1: One.", "Figure 2: Two."]
BODY = [para("p", "본문 " * 600), para("m1", "Figure 1을 보라."),
        para("m2", "Figure 2를 보라.")]
OLD = [image("old1", "Figure 1: Old one."), image("old2", "Figure 2: Old two.")]


# The row of every page held: a paper whose `Paper URL` is an arXiv address.
ARXIV_ROW = paper_row("https://arxiv.org/abs/2401.12345")


def figure_injector(in_memory_page, monkeypatch, blocks, media=(1, 2)):
    """The page holding `blocks`, and a function running the figure injector
    on it, applied, the source holding a figure of each number in `media`."""
    html = "".join(html_figure(n, NEW[n - 1]) for n in media)
    monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
    monkeypatch.setattr(ef, "upload_image_from_url", notion_upload.upload_image)
    page = in_memory_page(blocks, ARXIV_ROW)
    return page, lambda force=False: ef.inject_figures(
        page.page_id, "arxiv-id", apply=True, force=force)


def pdf_media_injector(in_memory_page, monkeypatch, blocks, media=(1, 2)):
    """The page holding `blocks`, and a function running the PDF media
    injector on it for figures, applied, the PDF holding a figure of each
    number in `media`."""
    monkeypatch.setattr(pm, "fetch_pdf", lambda _s: "paper.pdf")
    monkeypatch.setattr(pm, "render_media", lambda *_a, **_k: {
        ("figure", n): pdf_figure(n, NEW[n - 1]) for n in media})
    page = in_memory_page(blocks, ARXIV_ROW)
    return page, lambda force=False: pm.inject(
        page.page_id, "paper.pdf", apply=True, force=force, kinds=("figure",),
        keep_text=True)


@pytest.fixture(params=[figure_injector, pdf_media_injector],
                ids=["figures", "pdf-media"])
def injector(request):
    return request.param


def archives(method, path):
    """Whether `method path` archives or updates a block."""
    return method == "PATCH" and not path.endswith("/children")


# Each heal `hp.heal` runs on a page.
HEALS = ("strip_furniture", "strip_backmatter", "clean_page", "wrap_math_page",
         "heal_equations", "heal_mangled", "heal_fences", "heal_figures",
         "heal_tables", "heal_pdf_media", "heal_references", "heal_verify")


class TestAFailedAppend:

    @pytest.mark.parametrize("applied", [False, True],
                             ids=["not-applied", "applied"])
    def test_no_image_of_the_run_stays_and_the_next_run_places_them_all(
            self, in_memory_page, monkeypatch, injector, applied):
        page, run = injector(in_memory_page, monkeypatch, BODY)
        page.fail_when("server_error", nth_append(2), applied=applied)
        with pytest.raises(notion_api.OutcomeUnknown):
            run()
        assert layout(page) == ["p", "m1", "m2"]
        run()
        assert layout(page) == ["p", "m1", NEW[0], "m2", NEW[1]]

    def test_no_float_the_figure_injector_placed_stays_whatever_its_caption(
            self, in_memory_page, monkeypatch):
        held = [image("t3", "Table 3: Held."), image("hand", "")]
        page, run = figure_injector(in_memory_page, monkeypatch, BODY + held)
        html = (html_figure(1, NEW[0]) + TABLE_FLOAT + html_figure(2, NEW[1])
                + ALGORITHM_FLOAT)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
        page.fail_when("server_error", nth_append(2), applied=True)
        with pytest.raises(notion_api.OutcomeUnknown):
            run(force=True)
        assert layout(page) == ["p", "m1", "m2", "Table 3: Held.", ""]
        run(force=True)
        assert layout(page) == ["p", "m1", "Table 1: Results.", "Algorithm 1 Train",
                                NEW[0], "m2", NEW[1], "Table 3: Held.", ""]

    def test_an_image_of_a_kind_not_being_placed_stays(self, in_memory_page,
                                                        monkeypatch):
        page, run = pdf_media_injector(in_memory_page, monkeypatch,
                                       BODY + [image("t3", "Table 3: Held.")])
        page.fail_when("server_error", nth_append(2), applied=True)
        with pytest.raises(notion_api.OutcomeUnknown):
            run()
        assert layout(page) == ["p", "m1", "m2", "Table 3: Held."]


class TestAForcedRun:

    def test_one_whose_placement_fails_keeps_the_old_images(
            self, in_memory_page, monkeypatch, injector):
        page, run = injector(in_memory_page, monkeypatch, BODY + OLD)
        page.fail_when("server_error", nth_append(2), applied=True)
        with pytest.raises(notion_api.OutcomeUnknown):
            run(force=True)
        assert layout(page) == ["p", "m1", "m2", "Figure 1: Old one.",
                                "Figure 2: Old two."]

    def test_one_whose_archive_of_a_later_old_image_fails_keeps_the_new_images(
            self, in_memory_page, monkeypatch, injector):
        page, run = injector(in_memory_page, monkeypatch,
                             BODY + OLD + [image("old3", "Figure 3: Old three.")])
        page.fail_when("conflict", lambda method, path: (
            method == "PATCH" and path.rsplit("/", 1)[1] == "old2"))
        with pytest.raises(Exception) as err:
            run(force=True)
        assert layout(page) == ["p", "m1", NEW[0], "m2", NEW[1],
                                "Figure 2: Old two."]
        assert re.search(r"\b1 of 3\b", str(err.value))
        assert err.value.__cause__.status == 409

    def test_it_places_the_new_images_where_the_old_ones_stood(
            self, in_memory_page, monkeypatch, injector):
        page, run = injector(in_memory_page, monkeypatch,
                             [BODY[0], BODY[1], OLD[0], BODY[2], OLD[1]])
        rep = run(force=True)
        assert layout(page) == ["p", "m1", NEW[0], "m2", NEW[1]]
        assert rep["replaced"] == 2

    def test_its_plan_leaves_the_old_images_out(self, in_memory_page,
                                                monkeypatch, injector):
        page, run = injector(in_memory_page, monkeypatch,
                             [BODY[0], OLD[0], para("q", "끝.")], media=(2,))
        run(force=True)
        assert layout(page) == ["p", "q", NEW[1]]


class TestADryRun:

    def test_a_raise_in_its_placement_writes_nothing(self, in_memory_page,
                                                     monkeypatch):
        page, _ = pdf_media_injector(in_memory_page, monkeypatch, BODY)

        def another_writer_then_a_raise(*_args):
            notion_api.append(page.page_id, [{"type": "image", "image": {
                "type": "external",
                "external": {"url": "https://img.example/a.png"}}}])
            raise RuntimeError("caption failed")
        monkeypatch.setattr(pm, "continued_caption", another_writer_then_a_raise)
        with pytest.raises(RuntimeError):
            pm.inject(page.page_id, "paper.pdf", apply=False, kinds=("figure",),
                      keep_text=True)
        assert layout(page) == ["p", "m1", "m2", ""]


class TestTheHealersLine:

    @pytest.mark.parametrize("heal, injector, label", [
        ("heal_figures", figure_injector, "figure-heal"),
        ("heal_pdf_media", pdf_media_injector, "pdf-media-heal")],
        ids=["figures", "pdf-media"])
    def test_it_names_a_failed_placement_and_its_failed_rollback(
            self, in_memory_page, monkeypatch, capsys, heal, injector, label):
        page, _ = injector(in_memory_page, monkeypatch, BODY)
        if heal == "heal_pdf_media":
            monkeypatch.setattr(ef, "fetch_html", lambda _a: (None, None))
        monkeypatch.setattr(hp, "_skipped_pages", lambda: set())
        for name in HEALS:
            if name != heal:
                monkeypatch.setattr(hp, name,
                                    lambda *a, **k: {"dedup_refused": None})
        page.fail_when("server_error", nth_append(2))
        page.fail_when("conflict", archives)
        hp.heal([page.page_id], apply=True)
        line, = [ln for ln in capsys.readouterr().err.splitlines()
                 if f"{label} error" in ln]
        assert "503" in line and "409" in line
