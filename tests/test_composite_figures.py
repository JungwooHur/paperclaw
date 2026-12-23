"""A figure whose panels are separate graphics is placed whole, from the PDF.

A figure is composite when more than one graphic sits outside its captions: an
`<img>`, an svg `<object>`, or an inline `<svg>` (as many as the graphics it
holds, at least one). Its HTML holds no image of the whole figure, so
it goes to the PDF path with the figures the HTML has no image for. One the PDF
path does not place is reported by label and placed nowhere: never as one panel.
"""
import os
import re

import fitz
import pytest

import extract_paper_figures as ef
import extract_pdf_media as pm
import heal_paper_pages as hp
import notion_api
import notion_upload
from in_memory_page import layout, uploaded_as

SRC = "https://render.example/html/paper/"
SVG = '<object type="image/svg+xml" data="d.svg" width="9" height="9"></object>'


def img(name):
    return f'<img src="{name}.png" alt="Refer to caption">'


def panel(fid, n, graphic):
    return (f'<figure id="{fid}.sf{n}" class="ltx_figure ltx_figure_panel">{graphic}'
            f'<figcaption>({"abc"[n - 1]}) Panel {n}.</figcaption>\n</figure>')


def bare_panel(pid, graphics):
    """An uncaptioned panel, as LaTeXML writes it: id `<figure id>.<k>` or `.fig<k>`."""
    return f'<figure id="{pid}" class="ltx_figure ltx_figure_panel">{graphics}\n</figure>'


def tag(label, text, kind="figure"):
    """A caption as LaTeXML writes it: its tag `<span>` holding `label`, then `text`."""
    return (f'<span class="ltx_tag ltx_tag_{kind}"><span class="ltx_text">{label}</span>: '
            f"</span>{text}")


def captioned_panel(pid, graphics, caption):
    return (f'<figure id="{pid}" class="ltx_figure ltx_figure_panel">{graphics}'
            f'<figcaption class="ltx_caption">{caption}</figcaption>\n</figure>')


def figure(fid, inner, caption):
    return (f'<figure id="{fid}" class="ltx_figure">{inner}'
            f'<figcaption class="ltx_caption">{caption}</figcaption>\n</figure>')


def section(n, title, inner):
    return (f'<section id="S{n}" class="ltx_section"><h2 class="ltx_title '
            f'ltx_title_section"><span class="ltx_tag ltx_tag_section">{n} </span>'
            f"{title}</h2>{inner}</section>")


PANELS = figure("S1.F1", panel("S1.F1", 1, img("a")) + panel("S1.F1", 2, img("b")),
                "Figure 1: Two panels.")
FLAT = figure("S1.F1", "<table><tr><td>" + "</td><td>".join(map(img, "abc"))
              + "</td></tr></table>", "Figure 1: Three images side by side.")
SVG_PANEL = figure("S1.F1", panel("S1.F1", 1, img("a")) + panel("S1.F1", 2, SVG),
                   "Figure 1: A panel drawn as svg.")
INLINE = '<svg width="9" height="9"><g><rect width="9" height="9"></rect></g></svg>'
IMG_AND_INLINE = figure("S1.F1", img("a") + INLINE, "Figure 1: A plot and a drawing.")
TWO_INLINE = figure("S1.F1", INLINE + INLINE, "Figure 1: Two drawings.")
SVG_OF_TWO = figure("S1.F1", f"<svg><foreignObject>{img('a')}</foreignObject>"
                    f"<foreignObject>{img('b')}</foreignObject></svg>",
                    "Figure 1: Two photos in one drawing.")
SELF_CLOSING = '<svg width="9" height="9"/>'
IMG_AND_SELF_CLOSING = figure("S1.F1", img("a") + SELF_CLOSING, "Figure 1: A plot, marked.")
SINGLE = figure("S1.F2", img("plot"), "Figure 2: One plot.")
ICON = figure("S1.F2", img("plot"), f"Figure 2: One plot, marked {img('icon')}.")
ICON_SVG = figure("S1.F2", img("plot"), f"Figure 2: One plot, marked {INLINE}.")
FLUSH = ('<figure id="S1.F2" class="ltx_figure">' + img("plot")
         + f'<figcaption class="ltx_caption">Figure 2: One plot, marked {img("icon")}.'
         '</figcaption></figure>')
COMPOSITES = [PANELS, FLAT, SVG_PANEL, IMG_AND_INLINE, TWO_INLINE, SVG_OF_TWO,
              IMG_AND_SELF_CLOSING]
COMPOSITE_IDS = ["panel-wrapped", "flat", "svg-panel", "img-and-inline-svg",
                 "two-inline-svgs", "svg-holding-two-images", "img-and-self-closing-svg"]
PANELS2 = figure("S1.F2", panel("S1.F2", 1, img("c")) + panel("S1.F2", 2, img("d")),
                 "Figure 2: Two more panels.")


def labels(name):
    """The labels of `parse_figures.composite` or `parse_figures.no_image`."""
    return [f["num"] for f in getattr(ef.parse_figures, name)]


def para(bid, text):
    return {"id": bid, "type": "paragraph",
            "paragraph": {"rich_text": [{"plain_text": text}]}}


def image(bid, caption):
    return {"id": bid, "type": "image", "image": {
        "type": "file", "caption": [{"plain_text": caption}] if caption else []}}


BODY = [para("p", "본문 " * 600), para("m", "Figure 1과 Figure 2를 보라.")]
COLLISION = (figure("S1.F3", img("p1") + img("p2"), tag("Figure 3", "First part."))
             + figure("S1.F4", img("q"), tag("Figure 3", "Second part."))
             + figure("S1.F5", img("r"), tag("Figure 4", "Other.")))


class TestACompositeFigure:

    @pytest.mark.parametrize("html", COMPOSITES, ids=COMPOSITE_IDS)
    def test_it_gets_no_first_panel_image(self, html):
        assert ef.parse_figures(html, SRC) == []
        assert labels("composite") == ["1"]
        assert labels("no_image") == []

    def test_its_label_is_the_one_its_own_caption_prints(self):
        html = figure("S1.F1", panel("S1.F1", 1, img("a")) + panel("S1.F1", 2, img("b")),
                      "Figure 5: Two panels.")
        assert ef.parse_figures(html, SRC) == []
        assert labels("composite") == ["5"]

    def test_its_caption_is_cut_as_an_html_figures_is(self):
        long = "x" * 2000
        html = (figure("S1.F1", img("a") + img("b"), f"Figure 1: {long}")
                + figure("S1.F2", img("plot"), f"Figure 2: {long}"))
        (fig,) = ef.parse_figures(html, SRC)
        assert len(fig["caption"]) == len(ef.parse_figures.composite[0]["caption"]) == 1900

    def test_it_keeps_its_id_caption_and_section_as_one_with_no_image_does(self):
        ef.parse_figures(section(2, "Method", PANELS + DRAWING), SRC)
        where = {"id": "S2", "label": 2, "title": "Method"}
        assert ef.parse_figures.composite == [
            {"id": "S1.F1", "num": "1", "caption": "Figure 1: Two panels.", "section": where}]
        assert ef.parse_figures.no_image == [
            {"id": "S1.F2", "num": "2", "caption": "Figure 2: A drawing.", "section": where}]


class TestAFigureOfUncaptionedPanels:

    @pytest.mark.parametrize("inner", [
        bare_panel("S1.F1.1", img("a")) + bare_panel("S1.F1.2", img("b")),
        bare_panel("S1.F1.2", img("a") + img("b"))
        + bare_panel("S1.F1.4", img("c") + img("d")),
        bare_panel("S1.F1.1", img("a")) + panel("S1.F1", 1, img("s1"))
        + panel("S1.F1", 2, img("s2")),
        bare_panel("S1.F1.fig1", img("a")) + bare_panel("S1.F1.fig2", img("b"))],
        ids=["one-image-panels", "two-image-panels", "mixed-with-captioned-panels",
             "fig-id-panels"])
    def test_it_is_one_composite_and_no_panel_goes_up(self, inner):
        figs = ef.parse_figures(figure("S1.F1", inner, "Figure 1: Panels.") + SINGLE, SRC)
        assert [(f["id"], f["num"], f["img_url"]) for f in figs] == [
            ("S1.F2", "2", SRC + "plot.png")]
        assert labels("composite") == ["1"]


class TestASingleGraphicFigure:

    @pytest.mark.parametrize("html", [SINGLE, ICON, ICON_SVG, FLUSH],
                             ids=["one-image", "image-in-caption", "svg-in-caption",
                                  "caption-flush-with-the-close"])
    def test_it_plans_its_image(self, html):
        (fig,) = ef.parse_figures(html, SRC)
        assert (fig["id"], fig["num"], fig["img_url"]) == ("S1.F2", "2", SRC + "plot.png")
        assert fig["caption"].startswith("Figure 2: One plot")
        assert labels("composite") == []

    @pytest.mark.parametrize("graphic", [SVG, INLINE, f"<svg>{INLINE}</svg>", SELF_CLOSING],
                             ids=["svg-object", "inline-svg", "svg-in-svg",
                                  "self-closing-svg"])
    def test_one_drawing_alone_is_no_composite(self, graphic):
        assert ef.parse_figures(figure("S1.F3", graphic, "Figure 3: A drawing."), SRC) == []
        assert (labels("composite"), labels("no_image")) == ([], ["3"])

    def test_an_image_beside_its_captioned_float_is_planned_once(self):
        html = ('<figure id="S1.SS1.fig1" class="ltx_figure"><div class="ltx_block">'
                + img("beside") + figure("S1.F4", "", tag("Figure 4", "The image above."))
                + "</div>\n</figure>")
        (fig,) = ef.parse_figures(html, SRC)
        assert (fig["id"], fig["num"], fig["img_url"], fig["caption"]) == (
            "S1.SS1.fig1", "4", SRC + "beside.png", "Figure 4: The image above.")
        assert (labels("composite"), labels("no_image")) == ([], [])

    def test_a_container_reads_its_figures_caption_not_its_tables(self):
        html = ('<figure id="S1.SS1.fig1" class="ltx_figure">' + img("beside")
                + figure("S1.T1", img("tab"), tag("Table 1", "A table.", "table"))
                + figure("S1.F2", "", tag("Figure 2", "The image above.")) + "\n</figure>")
        assert [(f["id"], f["num"], f["img_url"]) for f in ef.parse_figures(html, SRC)] == [
            ("S1.SS1.fig1", "2", SRC + "beside.png"), ("S1.T1", None, SRC + "tab.png")]
        assert (labels("composite"), labels("no_image")) == ([], [])

    @pytest.mark.parametrize("named_first", [True, False], ids=["named-first", "own-first"])
    def test_a_float_reads_its_image_and_caption_outside_its_named_floats(
            self, named_first):
        named = figure("S1.F2", img("n"), tag("Figure 2", "Named."))
        inner = named + img("p") if named_first else img("p") + named
        figs = ef.parse_figures(figure("S1.F1", inner, tag("Figure 1", "Parent.")), SRC)
        assert [(f["id"], f["num"], f["img_url"], f["caption"]) for f in figs] == [
            ("S1.F1", "1", SRC + "p.png", "Figure 1: Parent."),
            ("S1.F2", "2", SRC + "n.png", "Figure 2: Named.")]
        assert (labels("composite"), labels("no_image")) == ([], [])

    def test_a_figure_keeps_its_own_caption_over_its_panels(self):
        inner = captioned_panel("S1.F2.sf1", img("plot"), "Figure 8 trajectory")
        (fig,) = ef.parse_figures(figure("S1.F2", inner, tag("Figure 2", "One plot.")), SRC)
        assert (fig["id"], fig["num"], fig["img_url"], fig["caption"]) == (
            "S1.F2", "2", SRC + "plot.png", "Figure 2: One plot.")

    def test_an_image_inside_an_inline_svg_is_no_second_graphic(self):
        drawing = f"<svg><foreignObject>{img('inner')}</foreignObject></svg>"
        (fig,) = ef.parse_figures(figure("S1.F3", drawing, "Figure 3: A drawing."), SRC)
        assert (fig["num"], fig["img_url"]) == ("3", SRC + "inner.png")
        assert labels("composite") == []

    @pytest.mark.parametrize("html, what", [
        (figure("S1.F3", "<svg><rect></rect>", "Figure 3: Cut."), "svg"),
        (figure("S1.F3", "<rect></rect></svg>", "Figure 3: Cut."), "svg"),
        (figure("S1.F3", "</svg><svg>", "Figure 3: Cut."), "svg"),
        ('<figure id="S1.F3" class="ltx_figure">' + img("plot"), "S1.F3"),
        (figure("S1.F3", img("plot"), '<span class="ltx_tag">Figure 3: Cut.'), "tag")],
        ids=["unclosed-svg", "stray-svg-close", "stray-close-then-open", "unclosed-figure",
             "unclosed-caption-tag"])
    def test_unbalanced_markup_is_refused(self, html, what):
        with pytest.raises(ValueError, match=what):
            ef.parse_figures(html, SRC)

    @pytest.mark.parametrize("html, nums", [
        ('<figure id="S2.F3" class="ltx_figure">'
         + figure("S2.F3.fig1", img("left"), tag("Figure 2", "Left."))
         + figure("S2.F3.fig2", img("right"), tag("Figure S3", "Right.")) + "</figure>\n",
         ["2", "S3"]),
        (figure("S1.F3", img("plot") + figure("S1.T1", img("tab"),
                                              tag("Table 1", "A table.", "table")),
                "Figure 3: A plot beside a table."), ["3", None]),
        (figure("S1.F3", img("plot") + figure("S1.T1", img("tab"),
                                              tag("TABLE II", "A table.", "table")),
                tag("Figure 3", "A plot beside a table.")), ["3", None]),
        (figure("S1.F3", img("plot") + figure("S1.T1", img("tab"), tag("Table 5", "A table.")),
                tag("Figure 3", "A plot beside a table set as a figure.")), ["3", None]),
        (figure("S1.F3", img("plot") + figure(
            "S1.T1", img("tab"), '<span class="ltx_tag ltx_tag_table">Table 1: A table.</span>'),
            tag("Figure 3", "A plot beside a table.")), ["3", None])],
        ids=["two-figures-in-one-float", "table-in-a-figure", "roman-table-in-a-figure",
             "table-tagged-as-a-figure", "caption-inside-its-tag"])
    def test_a_float_nested_in_a_figure_keeps_its_graphics(self, html, nums):
        assert [f["num"] for f in ef.parse_figures(html, SRC)] == nums
        assert labels("composite") == []

    def test_a_panel_holding_a_named_float_is_still_a_panel(self):
        inner = (panel("S1.F1", 1, img("a") + figure("S1.F9", img("q"), tag("Figure 9", "Inner.")))
                 + panel("S1.F1", 2, img("b")))
        figs = ef.parse_figures(figure("S1.F1", inner, tag("Figure 1", "Two panels.")), SRC)
        assert [(f["id"], f["num"], f["img_url"]) for f in figs] == [
            ("S1.F9", "9", SRC + "q.png")]
        assert labels("composite") == ["1"]

    def test_a_panel_after_a_named_float_is_still_a_panel(self):
        inner = (figure("S1.T1", img("t"), tag("Table 1", "A table.", "table"))
                 + bare_panel("S1.F1.2", img("a")) + bare_panel("S1.F1.3", img("b")))
        html = figure("S1.F1", inner, tag("Figure 1", "Two panels beside a table."))
        assert [(f["id"], f["num"]) for f in ef.parse_figures(html, SRC)] == [("S1.T1", None)]
        assert labels("composite") == ["1"]


class TestAPanelCaption:

    @pytest.mark.parametrize("captions", [
        ("Table Wiping", "Door Opening"),
        ("Figure 8 trajectory", "Circle trajectory"),
        ('<span class="ltx_tag ltx_tag_figure">Table Wiping</span>',
         '<span class="ltx_tag ltx_tag_figure">Figure 8 trajectory</span>'),
        ('<span class="ltx_tag ltx_tag_figure">(a) </span>Table 1 rollouts',
         '<span class="ltx_tag ltx_tag_figure">(b) </span>Figure 8 trajectory'),
        ('<span class="ltx_text ltx_font_bold">Table 1:</span> Wiping',
         '<span class="ltx_text">Figure 8:</span> Trajectory')],
        ids=["untagged-table-word", "untagged-figure-word", "tag-without-a-label",
             "panel-tag", "label-in-a-span-that-is-no-tag"])
    def test_one_that_reads_like_a_float_is_still_a_panel(self, captions):
        inner = "".join(captioned_panel(f"S1.F1.sf{k}", img(name), caption)
                        for k, (name, caption) in enumerate(zip("ab", captions), 1))
        figs = ef.parse_figures(figure("S1.F1", inner, tag("Figure 5", "Two tasks."))
                                + SINGLE, SRC)
        assert [(f["id"], f["num"]) for f in figs] == [("S1.F2", "2")]
        assert labels("composite") == ["5"]


class TestAFloatThatIsNoFigure:

    @pytest.mark.parametrize("caption", ["Table 2: Two images.",
                                         "Figure 2: A table captioned as a figure."],
                             ids=["table-caption", "figure-caption"])
    def test_a_table_with_two_images_plans_as_before(self, caption):
        (fig,) = ef.parse_figures(figure("S1.T2", img("ta") + img("tb"), caption), SRC)
        assert (fig["id"], fig["img_url"]) == ("S1.T2", SRC + "ta.png")
        assert labels("composite") == []

    @pytest.mark.parametrize("html", [
        '<figure id="alg1" class="ltx_float ltx_float_algorithm">'
        '<figcaption class="ltx_caption">Algorithm 1 Train</figcaption>'
        '<div class="ltx_listing">step</div>\n</figure>',
        figure("S1.F3", img("plot") + '<figure id="S1.L1" class="ltx_float">'
               '<div class="ltx_listing">code</div>'
               '<figcaption class="ltx_caption">Listing 1: Code.</figcaption>\n</figure>',
               "Figure 3: A plot beside a listing.")],
        ids=["algorithm", "listing-in-a-figure"])
    def test_it_is_no_figure_without_an_image(self, html):
        ef.parse_figures(html, SRC)
        assert (labels("composite"), labels("no_image")) == ([], [])


def no_writes(monkeypatch, page):
    """Fails the test at a write to `page`, an upload or an image download."""
    def refuse(*_a, **_k):
        raise AssertionError("wrote to Notion")

    page.fail_when("conflict", lambda method, path: method != "GET")
    monkeypatch.setattr(notion_upload, "send_file", refuse)
    monkeypatch.setattr(ef, "upload_image_from_url", refuse)


def pdf_render(monkeypatch, tmp_path, crops=(), refused=(), error=None):
    """Stub the PDF fetch (a new file in `tmp_path` each call) and render: a crop
    of each label in `crops`, a refused crop of each (label, problem) in
    `refused`, or `error` raised; returns the render's calls as (kinds, only)."""
    calls = []

    def fetch(_source):
        path = tmp_path / "paper.pdf"
        path.write_bytes(b"%PDF-1.7")
        return str(path)

    def render(pdf, out_dir, kinds, only, unrendered):
        calls.append((kinds, only))
        if error:
            raise error
        unrendered += [{"kind": "figure", "label": label, "page": 3, "problem": problem}
                       for label, problem in refused]
        return {("figure", label): {"path": f"{out_dir}/figure{label}.png"}
                for label in crops}
    monkeypatch.setattr(pm, "fetch_pdf", fetch)
    monkeypatch.setattr(pm, "render_media", render)
    return calls


def pdf_down(_source):
    raise OSError("PDF down")


def on_page(in_memory_page, monkeypatch, blocks):
    """The in-memory page holding `blocks`; an image the source links uploads
    as the file its URL names."""
    monkeypatch.setattr(ef, "upload_image_from_url", notion_upload.upload_image)
    return in_memory_page(blocks)


def source(in_memory_page, monkeypatch, html, page=BODY):
    """`on_page` holding `page`, with `html` the paper's source."""
    monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
    return on_page(in_memory_page, monkeypatch, page)


def holding(block, children):
    """`block` with `children` nested inside its type object."""
    return {**block, block["type"]: {**block[block["type"]], "children": children}}


def captions(page):
    """The caption of each image on `page`: those at the top level, then those
    one level below."""
    top = notion_api.children(page.page_id)
    below = [c for b in top if b["has_children"]
             for c in notion_api.children(b["id"])]
    return [pm._image_caption(b) for b in top + below if b["type"] == "image"]


APPENDIX = figure("A1.F1", panel("A1.F1", 1, img("a")) + panel("A1.F1", 2, img("b")),
                  "Figure A.1: Two panels.")
DRAWING = figure("S1.F2", SVG, "Figure 2: A drawing.")


class TestTheInjector:

    @pytest.mark.parametrize("html", COMPOSITES, ids=COMPOSITE_IDS)
    def test_a_dry_run_hands_the_composite_to_the_pdf_path(
            self, in_memory_page, monkeypatch, tmp_path, html):
        page = source(in_memory_page, monkeypatch, html + SINGLE)
        no_writes(monkeypatch, page)
        calls = pdf_render(monkeypatch, tmp_path, crops=[1])
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        assert calls == [(("figure",), {"1"})]
        assert (rep["found"], rep["placed"], rep["composite"]) == (1, 1, ["1"])
        assert (rep["pdf_plan"], rep["pdf_fallback"]) == (["1"], 1)
        assert "unplaced" not in rep

    def test_an_applied_run_uploads_the_crop_and_the_single_figure(
            self, in_memory_page, monkeypatch, tmp_path):
        page = source(in_memory_page, monkeypatch, PANELS + SINGLE)
        pdf_render(monkeypatch, tmp_path, crops=[1])
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert [(uploaded_as(b), pm._image_caption(b))
                for b in notion_api.children(page.page_id)
                if b["type"] == "image"] == [
            ("figure1.png", "Figure 1: Two panels."), ("plot.png", "Figure 2: One plot.")]
        assert (rep["placed"], rep["pdf_fallback"]) == (1, 1) and "pdf_plan" not in rep

    @pytest.mark.parametrize("html", [PANELS + SINGLE, PANELS],
                             ids=["with-a-single-figure", "all-composite"])
    def test_a_forced_dry_run_counts_the_images_it_replaces(
            self, in_memory_page, monkeypatch, tmp_path, html):
        page = source(in_memory_page, monkeypatch, html,
               BODY + [image("old1", "Figure 1: Panel (a) only."), image("hand", "")])
        no_writes(monkeypatch, page)
        pdf_render(monkeypatch, tmp_path, crops=[1])
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False, force=True)
        assert (rep["replaced"], rep["kept_manual"], rep["pdf_plan"]) == (1, 1, ["1"])

    def test_a_forced_run_that_places_nothing_keeps_the_old_images(
            self, in_memory_page, monkeypatch, tmp_path):
        page = source(in_memory_page, monkeypatch, PANELS,
                      BODY + [image("old1", "Figure 1: Panel (a) only.")])
        no_writes(monkeypatch, page)
        pdf_render(monkeypatch, tmp_path)
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False, force=True)
        assert (rep["replaced"], rep["pdf_plan"]) == (0, [])
        assert rep["unplaced"] == [{"label": "1", "reason": "not found in the PDF"}]

    @pytest.mark.parametrize("render, reason", [
        ({"refused": [(1, "crop meets body text")]}, "crop refused: crop meets body text"),
        ({}, "not found in the PDF")],
        ids=["crop-refused", "not-found"])
    def test_one_the_pdf_path_does_not_place_is_reported(
            self, in_memory_page, monkeypatch, tmp_path, render, reason):
        page = source(in_memory_page, monkeypatch, PANELS + SINGLE)
        no_writes(monkeypatch, page)
        pdf_render(monkeypatch, tmp_path, **render)
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        assert rep["unplaced"] == [{"label": "1", "reason": reason}]
        assert (rep["placed"], rep["pdf_fallback"], rep["pdf_plan"]) == (1, 0, [])

    @pytest.mark.parametrize("html, label, placed", [
        (COLLISION, "3", 2),
        (APPENDIX + figure("A1.F2", img("x"), "Figure A.1: One image."), "A.1", 1)],
        ids=["numbered", "lettered"])
    def test_a_composite_whose_label_the_html_plans_is_reported_not_handed_on(
            self, in_memory_page, monkeypatch, tmp_path, html, label, placed):
        page = source(in_memory_page, monkeypatch, html)
        no_writes(monkeypatch, page)
        calls = pdf_render(monkeypatch, tmp_path, crops=[label])
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        assert calls == [] and (rep["composite"], rep["placed"]) == ([label], placed)
        assert rep["unplaced"] == [{"label": label, "reason": "label planned from HTML"}]

    def test_a_pdf_that_fails_to_render_ends_a_dry_run_with_its_error(
            self, in_memory_page, monkeypatch, tmp_path):
        page = source(in_memory_page, monkeypatch, PANELS + COLLISION)
        no_writes(monkeypatch, page)
        calls = pdf_render(monkeypatch, tmp_path, error=RuntimeError("bad PDF"))
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        assert calls[0][1] == {"1"} and rep["placed"] == 0
        assert rep["error"] == "PDF fetch or render failed: RuntimeError: bad PDF"
        assert not {"unplaced", "pdf_plan", "pdf_fallback"} & set(rep)

    def test_figures_placed_after_several_blocks_are_all_counted(
            self, in_memory_page, monkeypatch, tmp_path):
        page = source(in_memory_page, monkeypatch,
                      figure("S1.F1", img("one"), "Figure 1: One.") + SINGLE
                      + figure("S1.F3", img("a") + img("b"), "Figure 3: Two."),
                      CITES + [para("m3", "Figure 3을 보라.")])
        no_writes(monkeypatch, page)
        pdf_render(monkeypatch, tmp_path, crops=[3])
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        assert (rep["placed"], rep["pdf_fallback"], rep["pdf_plan"]) == (2, 1, ["3"])

    def test_figures_with_no_image_are_planned_and_reported_as_printed(
            self, in_memory_page, monkeypatch, tmp_path):
        page = source(in_memory_page, monkeypatch,
                      DRAWING + figure("S1.F10", SVG, "Figure 10: Another.")
                      + figure("S1.F9", SVG, "Figure 9: A third."))
        no_writes(monkeypatch, page)
        pdf_render(monkeypatch, tmp_path, crops=[2],
                   refused=[(10, "the crop holds body prose")])
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        assert (rep["no_image"], rep["pdf_plan"]) == (["2", "10", "9"], ["2"])
        assert rep["unplaced"] == [
            {"label": "9", "reason": "not found in the PDF"},
            {"label": "10", "reason": "crop refused: the crop holds body prose"}]

    def test_a_lettered_label_is_planned_from_its_pdf_caption(
            self, in_memory_page, monkeypatch, tmp_path):
        page = source(in_memory_page, monkeypatch, APPENDIX + SINGLE)
        no_writes(monkeypatch, page)
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(
            tmp_path, ["Figure A.1: A drawn figure."]))
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        assert rep["pdf_plan"] == ["A.1"] and "unplaced" not in rep

    def test_a_lettered_label_is_reported_as_printed(
            self, in_memory_page, monkeypatch, tmp_path):
        page = source(in_memory_page, monkeypatch, APPENDIX + SINGLE)
        no_writes(monkeypatch, page)
        pdf_render(monkeypatch, tmp_path)
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        assert rep["unplaced"] == [{"label": "A.1", "reason": "not found in the PDF"}]


class TestANestedBlockThatCannotBeRead:
    """An image nested under a block is counted only if that block's children
    can be read."""

    def page_with_a_nested_image(self, in_memory_page, monkeypatch):
        blocks = [holding(b, [image("agent1", "")]) if b["id"] == "m1" else b
                  for b in CITES]
        return source(in_memory_page, monkeypatch, None, blocks)

    @staticmethod
    def reads_m1(method, path):
        return method == "GET" and path.startswith("/blocks/m1/children")

    def test_one_notion_cannot_find_holds_no_images(self, in_memory_page,
                                                    monkeypatch):
        page = self.page_with_a_nested_image(in_memory_page, monkeypatch)
        page.fail_when("not_found", self.reads_m1)
        rep = ef.inject_figures(page.page_id, "arxiv-id")
        assert (rep["existing_images"], rep["error"]) == (0, ef.NO_HTML)

    def test_one_notion_refuses_with_a_conflict_ends_the_run(self, in_memory_page,
                                                             monkeypatch):
        page = self.page_with_a_nested_image(in_memory_page, monkeypatch)
        page.fail_when("conflict", self.reads_m1)
        with pytest.raises(notion_api.Refused) as err:
            ef.inject_figures(page.page_id, "arxiv-id")
        assert err.value.status == 409

    @pytest.mark.parametrize("kind, status", [("server_error", 503),
                                              ("rate_limit", 429)])
    def test_one_notion_fails_to_list_on_every_send_ends_the_run(
            self, in_memory_page, monkeypatch, kind, status):
        page = self.page_with_a_nested_image(in_memory_page, monkeypatch)
        for _ in range(notion_api.MAX_SENDS):
            page.fail_when(kind, self.reads_m1)
        with pytest.raises(notion_api.Refused) as err:
            ef.inject_figures(page.page_id, "arxiv-id")
        assert err.value.status == status

    def test_one_whose_read_gets_no_answer_ends_the_run(self, in_memory_page,
                                                        monkeypatch):
        page = self.page_with_a_nested_image(in_memory_page, monkeypatch)
        for _ in range(notion_api.MAX_SENDS):
            page.fail_when("dropped", self.reads_m1)
        with pytest.raises(notion_api.NoResponse):
            ef.inject_figures(page.page_id, "arxiv-id")

    @staticmethod
    def pdf_media_page(in_memory_page, monkeypatch):
        """CITES with an image nested under m1 and m2, for the PDF media
        injector, whose PDF renders nothing."""
        page = in_memory_page([holding(b, [image(f"agent{b['id']}", "")])
                               if b["id"] in ("m1", "m2") else b for b in CITES])
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: "paper.pdf")
        monkeypatch.setattr(pm, "render_media", lambda *_a, **_k: {})
        return page

    def test_the_pdf_media_injector_counts_ones_refused_as_holding_none_and_says_so(
            self, in_memory_page, monkeypatch, capsys):
        page = self.pdf_media_page(in_memory_page, monkeypatch)
        page.fail_when("not_found", self.reads_m1)
        page.fail_when("not_found", lambda method, path: path.startswith(
            "/blocks/m2/children"))
        rep = pm.inject(page.page_id, "paper.pdf", kinds=("figure",))
        assert rep["existing"]["figure"] == 0
        warning, = capsys.readouterr().err.splitlines()
        assert re.search(r"\b2\b", warning)

    def test_the_pdf_media_injector_ends_at_a_conflict(self, in_memory_page,
                                                       monkeypatch):
        page = self.pdf_media_page(in_memory_page, monkeypatch)
        page.fail_when("conflict", self.reads_m1)
        with pytest.raises(notion_api.Refused) as err:
            pm.inject(page.page_id, "paper.pdf", kinds=("figure",))
        assert err.value.status == 409


class TestThePanelCaptionRepair:

    def test_a_composite_figures_panel_caption_is_still_traced(
            self, in_memory_page, monkeypatch):
        page = in_memory_page([image("i1", "(a) Panel 1.")])
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS, SRC))
        rep = ef.recaption_page(page.page_id, "arxiv-id", apply=False)
        assert (rep["recaptioned"], rep["unmatched"]) == (1, [])

    def test_each_panel_caption_takes_the_caption_of_the_float_that_owns_it(
            self, in_memory_page, monkeypatch):
        named = figure("S1.F2", panel("S1.F2", 1, img("a")) + panel("S1.F2", 2, img("b")),
                       tag("Figure 2", "Named."))
        html = figure("S1.F1", named + panel("S1.F1", 3, img("c")), tag("Figure 1", "Parent."))
        page = in_memory_page([image("i1", "(a) Panel 1."), image("i3", "(c) Panel 3.")])
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
        ef.recaption_page(page.page_id, "arxiv-id", apply=True)
        assert [(b["id"], pm._image_caption(b))
                for b in notion_api.children(page.page_id)] == [
            ("i1", "Figure 2: Named."), ("i3", "Figure 1: Parent.")]


def drawn_pdf(tmp_path, captions):
    """One page per caption: a drawn figure with the caption under it."""
    doc = fitz.open()
    for caption in captions:
        page = doc.new_page(width=612, height=792)
        page.draw_rect(fitz.Rect(60, 60, 500, 250), color=(0, 0, 0),
                       fill=(0.2, 0.4, 0.8))
        page.insert_text((60, 268), caption, fontsize=8)
    path = tmp_path / "paper.pdf"
    doc.save(path)
    return str(path)


CITES = [para("p", "본문 " * 600), para("m1", "Figure 1을 보라."),
         para("m2", "Figure 2를 보라.")]
DRAWN = ["Figure 1: Drawn one.", "Figure 2: Drawn two."]
OWN = ["Figure 1: Two panels.", "Figure 2: Two more panels."]


def heading(bid, text):
    return {"id": bid, "type": "heading_1", "heading_1": {"rich_text": [{"plain_text": text}]}}


class TestAnAppliedRun:

    @pytest.mark.parametrize("old, nested", [
        ([image("old1", "(a) Panel 1."), image("old2", "(a) Panel 1.")], {}),
        ([image("old1", "Figure 1: Two panels."), image("old2", "Figure 2: Two more.")],
         {}),
        ([], {"m1": [image("agent1", "")], "m2": [image("agent2", "")]})],
        ids=["panel-captions", "figure-captions", "nested-uncaptioned"])
    def test_force_replaces_the_images_of_an_all_composite_page(
            self, in_memory_page, monkeypatch, tmp_path, old, nested):
        blocks = [holding(b, nested[b["id"]]) if b["id"] in nested else b
                  for b in CITES] + old
        page = on_page(in_memory_page, monkeypatch, blocks)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS + PANELS2, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(tmp_path, DRAWN))
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True, force=True)
        assert captions(page) == OWN
        assert (rep["replaced"], rep["pdf_fallback"]) == (2, 2)

    def test_force_replaces_the_images_of_a_page_of_single_figures(
            self, in_memory_page, monkeypatch):
        page = on_page(in_memory_page, monkeypatch,
                       CITES + [image("old2", "Figure 2: Old plot.")])
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (SINGLE, SRC))
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True, force=True)
        assert captions(page) == ["Figure 2: One plot."]
        assert (rep["replaced"], rep["placed"]) == (1, 1)

    def test_a_figure_with_no_image_is_placed_from_the_pdf(
            self, in_memory_page, monkeypatch, tmp_path):
        page = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS + DRAWING, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(tmp_path, DRAWN))
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert layout(page) == ["p", "m1", OWN[0], "m2", "Figure 2: A drawing."]
        assert (rep["no_image"], rep["composite"], rep["pdf_fallback"]) == (["2"], ["1"], 2)

    def test_every_cited_figure_goes_after_its_first_mention(
            self, in_memory_page, monkeypatch, tmp_path):
        page = on_page(in_memory_page, monkeypatch,
                       CITES + [para("m3", "Figure 3을 보라."), para("q", "끝.")])
        html = PANELS + SINGLE + figure("S1.F3", SVG, "Figure 3: A drawing.")
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(
            tmp_path, DRAWN[:1] + ["Figure 3: Drawn three."]))
        ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert layout(page) == ["p", "m1", OWN[0], "m2", "Figure 2: One plot.",
                                "m3", "Figure 3: A drawing.", "q"]

    def test_an_uncited_composite_teaser_goes_under_its_own_section_heading(
            self, in_memory_page, monkeypatch, tmp_path):
        page = on_page(in_memory_page, monkeypatch, [
            para("p", "본문 " * 600), heading("h1", "1 Introduction"), para("i", "서론."),
            heading("h2", "2 Method"), para("m2", "Figure 2를 보라.")])
        html = (section(1, "Introduction", PANELS + "<p>서론.</p>")
                + section(2, "Method", figure("S2.F2", img("plot"), "Figure 2: One plot.")))
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(tmp_path, DRAWN[:1]))
        ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert layout(page) == ["p", "h1", OWN[0], "i", "h2", "m2", "Figure 2: One plot."]

    @pytest.mark.parametrize("headings", [[], [heading("h1", "1 Introduction")]],
                             ids=["no-heading", "under-its-heading"])
    def test_an_uncited_figure_after_a_cited_composite_stays_after_it(
            self, in_memory_page, monkeypatch, tmp_path, headings):
        page = on_page(in_memory_page, monkeypatch,
                       [para("p", "본문 " * 600)] + headings
                       + [para("m1", "Figure 1을 보라."), para("q", "다른 문단.")])
        html = section(1, "Introduction", PANELS + SINGLE)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(tmp_path, DRAWN[:1]))
        ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert layout(page)[-4:] == ["m1", OWN[0], "Figure 2: One plot.", "q"]

    def test_a_figure_with_no_anchor_lands_at_the_end_of_the_body(
            self, in_memory_page, monkeypatch):
        refs = [heading("hr", "References")] + [
            para(f"r{n}", f"[{n}] A. Author. Title {n}. 2020.") for n in (1, 2, 3)]
        page = on_page(in_memory_page, monkeypatch,
                       [para("p", "본문 " * 600), para("q", "끝.")] + refs)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (SINGLE, SRC))
        ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert layout(page) == ["p", "q", "Figure 2: One plot.", "hr", "r1", "r2",
                                "r3"]

    @pytest.mark.parametrize("failing, left, counts, unplaced", [
        ("upload_image", ["Figure 2: One plot."], (1, 0),
         [{"label": "1", "reason": "upload failed"}]),
        ("upload_image_from_url", OWN[:1], (0, 1), None)],
        ids=["crop-reported", "html-image-left-out-as-before"])
    def test_an_image_that_fails_to_upload_is_left_out(
            self, in_memory_page, monkeypatch, tmp_path, failing, left, counts, unplaced):
        page = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(notion_upload if failing == "upload_image" else ef, failing,
                            lambda _x: None)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS + SINGLE, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(tmp_path, DRAWN[:1]))
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert captions(page) == left
        assert (rep["placed"], rep["pdf_fallback"]) == counts
        assert rep.get("unplaced") == unplaced

    @pytest.mark.parametrize("second", [img("c") + img("d"), SVG],
                             ids=["composite", "no-image"])
    def test_floats_of_one_label_place_one_crop_with_the_first_caption(
            self, in_memory_page, monkeypatch, tmp_path, second):
        page = on_page(in_memory_page, monkeypatch, BODY)
        html = (figure("S1.F3", img("a") + img("b"), "Figure 3: First.")
                + figure("S1.F4", second, "Figure 3: Continued."))
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
        calls = pdf_render(monkeypatch, tmp_path, crops=[3])
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert calls[0][1] == {"3"} and captions(page) == ["Figure 3: First."]
        assert rep["pdf_fallback"] == 1

    @pytest.mark.parametrize("html", [PANELS + PANELS2, PANELS2 + PANELS],
                             ids=["in-document-order", "second-figure-first"])
    def test_a_dry_run_plans_the_labels_the_applied_run_places(
            self, in_memory_page, monkeypatch, tmp_path, html):
        page = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (html, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(tmp_path, DRAWN))
        dry = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert dry["pdf_plan"] == ["1", "2"]
        assert layout(page) == ["p", "m1", OWN[0], "m2", OWN[1]]
        assert rep["pdf_fallback"] == 2 and "pdf_plan" not in rep

    def test_a_lettered_crop_that_fails_to_upload_is_reported_as_printed(
            self, in_memory_page, monkeypatch, tmp_path):
        page = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(notion_upload, "upload_image", lambda _path: None)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (APPENDIX + SINGLE, SRC))
        pdf_render(monkeypatch, tmp_path, crops=["A.1"])
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert captions(page) == ["Figure 2: One plot."]
        assert rep["unplaced"] == [{"label": "A.1", "reason": "upload failed"}]

    def test_a_pdf_that_fails_places_nothing_and_reports_the_error(
            self, in_memory_page, monkeypatch):
        page = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS + SINGLE, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", pdf_down)
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert captions(page) == [] and rep["placed"] == 0
        assert rep["error"] == "PDF fetch or render failed: OSError: PDF down"
        assert "unplaced" not in rep

    def test_a_forced_run_with_a_failing_pdf_archives_nothing(
            self, in_memory_page, monkeypatch):
        old = [image("old1", "(a) Panel 1."), image("old2", "Figure 2: Old plot.")]
        page = on_page(in_memory_page, monkeypatch, CITES + old)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS + SINGLE, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", pdf_down)
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True, force=True)
        assert captions(page) == ["(a) Panel 1.", "Figure 2: Old plot."]
        assert (rep["replaced"], rep["placed"]) == (0, 0) and "error" in rep

    def test_the_next_cycle_with_a_working_pdf_places_as_a_clean_run(
            self, in_memory_page, monkeypatch, tmp_path):
        monkeypatch.setattr(ef, "ensure_arxiv_id", lambda _p, apply: "arxiv-id")
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS + SINGLE, SRC))
        working = lambda _s: drawn_pdf(tmp_path, DRAWN[:1])
        clean = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(pm, "fetch_pdf", working)
        want = ef.heal_figures(clean.page_id, apply=True)
        clean_layout = layout(clean)
        page = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(pm, "fetch_pdf", pdf_down)
        assert "error" in ef.heal_figures(page.page_id, apply=True)
        monkeypatch.setattr(pm, "fetch_pdf", working)
        assert ef.heal_figures(page.page_id, apply=True) == want
        assert layout(page) == clean_layout == [
            "p", "m1", OWN[0], "m2", "Figure 2: One plot."]

    @pytest.mark.parametrize("apply, fails", [(False, False), (True, False), (True, True)],
                             ids=["dry", "applied", "render-fails"])
    def test_the_pdf_and_crops_it_made_are_gone_once_it_ends(
            self, in_memory_page, monkeypatch, tmp_path, apply, fails):
        page = on_page(in_memory_page, monkeypatch, CITES)

        def send_file(upload, path, content_type):
            if not os.path.exists(path):
                return "pending"
            page.finish_upload(upload["id"])
            return "uploaded"
        monkeypatch.setattr(notion_upload, "send_file", send_file)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS + SINGLE, SRC))
        fetched, crop_dirs, render = [], [], pm.render_media

        def fetch(source):
            fetched.append(source)
            return drawn_pdf(tmp_path, DRAWN[:1])

        def render_into(pdf, out_dir, **kwargs):
            crop_dirs.append(out_dir)
            media = render(pdf, out_dir, **kwargs)
            if fails:
                raise RuntimeError("bad PDF")
            return media
        monkeypatch.setattr(pm, "fetch_pdf", fetch)
        monkeypatch.setattr(pm, "render_media", render_into)
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=apply)
        assert fetched == ["arxiv-id"] and rep.get("pdf_fallback") == (None if fails else 1)
        assert not (tmp_path / "paper.pdf").exists() and not os.path.exists(crop_dirs[0])

    def test_a_pdf_its_source_names_on_disk_is_kept(
            self, in_memory_page, monkeypatch, tmp_path):
        page = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (PANELS + SINGLE, SRC))
        pdf = drawn_pdf(tmp_path, DRAWN[:1])
        rep = ef.inject_figures(page.page_id, pdf, apply=True)
        assert rep["pdf_fallback"] == 1 and os.path.exists(pdf)

    def test_a_composite_whose_label_the_html_plans_is_reported_as_in_a_dry_run(
            self, in_memory_page, monkeypatch, tmp_path):
        page = on_page(in_memory_page, monkeypatch, CITES)
        monkeypatch.setattr(ef, "fetch_html", lambda _a: (COLLISION, SRC))
        monkeypatch.setattr(pm, "fetch_pdf", lambda _s: drawn_pdf(
            tmp_path, ["Figure 3: Drawn three.", "Figure 4: Drawn four."]))
        dry = ef.inject_figures(page.page_id, "arxiv-id", apply=False)
        rep = ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert sorted(captions(page)) == ["Figure 3: Second part.", "Figure 4: Other."]
        assert dry["unplaced"] == rep["unplaced"] == [
            {"label": "3", "reason": "label planned from HTML"}]
        assert (dry["pdf_fallback"], rep["pdf_fallback"]) == (0, 0)

    def test_a_caption_over_the_block_limit_is_cut_to_fit(
            self, in_memory_page, monkeypatch):
        long = "Figure 2: " + "A plot of one quantity against another. " * 60
        page = source(in_memory_page, monkeypatch, figure("S1.F2", img("plot"), long),
                      CITES)
        ef.inject_figures(page.page_id, "arxiv-id", apply=True)
        assert [len(c) for c in captions(page)] == [1900]


def healer_with_figures(in_memory_page, monkeypatch, fig):
    """`hp.heal` with every heal but `heal_figures` (which returns `fig`) a no-op;
    returns the id of the in-memory page it heals."""
    page_id = in_memory_page().page_id
    monkeypatch.setattr(hp, "_skipped_pages", lambda: set())
    for name in ("strip_furniture", "strip_backmatter", "clean_page", "wrap_math_page",
                 "heal_equations", "heal_mangled", "heal_fences", "heal_tables",
                 "heal_pdf_media", "heal_references", "heal_verify"):
        monkeypatch.setattr(hp, name, lambda *a, **k: {"dedup_refused": None})
    monkeypatch.setattr(hp, "heal_figures", lambda *a, **k: fig)
    return page_id


def figure_journal(capsys):
    return [ln for ln in capsys.readouterr().err.splitlines() if "FIGURES" in ln]


def test_the_healer_journal_names_each_unplaced_figure(in_memory_page, monkeypatch,
                                                       capsys):
    pid = healer_with_figures(in_memory_page, monkeypatch, {"placed": 1, "unplaced": [
        {"label": "1", "reason": "not found in the PDF"},
        {"label": "A.1", "reason": "crop refused: the crop holds body prose"}]})
    hp.heal([pid], apply=True)
    assert figure_journal(capsys) == [
        f"  {pid}: FIGURES not placed: 1 (not found in the PDF); "
        "A.1 (crop refused: the crop holds body prose)"]


def test_the_healer_journal_names_a_pdf_that_failed(in_memory_page, monkeypatch, capsys):
    page = source(in_memory_page, monkeypatch, PANELS)
    no_writes(monkeypatch, page)
    monkeypatch.setattr(pm, "fetch_pdf", pdf_down)
    pid = healer_with_figures(in_memory_page, monkeypatch,
                              ef.inject_figures(page.page_id, "arxiv-id"))
    hp.heal([pid], apply=True)
    assert figure_journal(capsys) == [
        f"  {pid}: FIGURES error PDF fetch or render failed: OSError: PDF down"]


def test_the_healer_journal_is_quiet_on_a_paper_with_no_html(in_memory_page, monkeypatch,
                                                             capsys):
    page = source(in_memory_page, monkeypatch, None)
    no_writes(monkeypatch, page)
    monkeypatch.setattr(ef, "fetch_html", lambda _a: (None, None))
    pid = healer_with_figures(in_memory_page, monkeypatch,
                              ef.inject_figures(page.page_id, "arxiv-id"))
    hp.heal([pid], apply=True)
    assert figure_journal(capsys) == []


def test_the_healer_counts_the_figures_the_pdf_path_placed(in_memory_page, monkeypatch,
                                                           capsys):
    pid = healer_with_figures(in_memory_page, monkeypatch, {"placed": 0, "pdf_fallback": 2})
    hp.heal([pid], apply=True)
    out = capsys.readouterr().out
    assert " figures=2 " in out and "healed 1/1" in out
