"""Figures and tables whose printed label carries a letter, rendered from a PDF.

Appendix and supplementary floats print `Figure S2`, `Figure B.1`, `Table A.1`
or `Figure A1`. The PDF path read only `Figure <digits>`, so none of them was
rendered, and the injector keyed every float on an integer. The label is read by
the same rule the HTML injectors use, and placed by the same mention rule.
"""
import fitz
import pytest

import extract_paper_figures as ef
import extract_pdf_media as pm
import notion_api
import notion_upload
from in_memory_page import uploaded_as

PAGE = (612, 792)
BOX = (60, 60, 500, 250)


def pdf(tmp_path, pages):
    """Per page, a list of (caption, box): a drawn float with its caption under a
    figure and over a table."""
    doc = fitz.open()
    for floats in pages:
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        for caption, box in floats:
            page.draw_rect(fitz.Rect(*box), color=(0, 0, 0), fill=(0.2, 0.4, 0.8))
            below = "Table" not in caption
            page.insert_text((box[0], box[3] + 18 if below else box[1] - 10),
                             caption, fontsize=8)
    path = tmp_path / "paper.pdf"
    doc.save(path)
    return str(path)


def render(tmp_path, pages, **kw):
    return pm.render_media(pdf(tmp_path, pages), str(tmp_path / "out"), **kw)


class TestLetteredLabelsAreRendered:

    def test_a_supplementary_figure(self, tmp_path):
        media = render(tmp_path, [[("Figure S2: A supplementary figure.", BOX)]])
        assert ("figure", "S2") in media

    def test_an_appendix_figure_with_a_dotted_label(self, tmp_path):
        media = render(tmp_path, [[("Figure B.1. An appendix figure.", BOX)]])
        assert ("figure", "B.1") in media

    def test_an_appendix_table(self, tmp_path):
        media = render(tmp_path, [[("Table A.1: An appendix table.", BOX)]])
        assert ("table", "A.1") in media

    def test_an_appendix_figure_without_a_dot(self, tmp_path):
        media = render(tmp_path, [[("Figure A1: An appendix figure.", BOX)]])
        assert ("figure", "A1") in media

    def test_the_crop_is_the_float(self, tmp_path):
        media = render(tmp_path, [[("Figure S2: A supplementary figure.", BOX)]])
        box = media[("figure", "S2")]["box"]
        assert box[0] <= 60 and box[1] <= 60 and box[2] >= 500 and box[3] >= 250


class TestTheCaptionStylesNumbersAccept:
    """A lettered, dotted or roman label is read in every style a number is."""

    def test_a_pipe_after_the_label(self, tmp_path):
        media = render(tmp_path, [[("Figure A1 | Grid over cycle length.", BOX)]])
        assert ("figure", "A1") in media

    def test_no_separator(self, tmp_path):
        media = render(tmp_path, [[("Figure S3 Caption that runs straight on.", BOX)]])
        assert ("figure", "S3") in media

    def test_upper_case(self, tmp_path):
        media = render(tmp_path, [[("FIGURE S4. An upper-case caption.", BOX)]])
        assert ("figure", "S4") in media

    def test_a_dotted_number(self, tmp_path):
        media = render(tmp_path, [[("Figure 3.1: A chapter-numbered figure.", BOX)]])
        assert ("figure", "3.1") in media

    def test_a_roman_table_number(self, tmp_path):
        doc = fitz.open()
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        page.insert_text((250, 60), "TABLE IV", fontsize=8)
        page.insert_text((200, 72), "RESULTS ON THE REAL ROBOT", fontsize=8)
        page.draw_rect(fitz.Rect(*BOX[:1], 80, *BOX[2:]), color=(0, 0, 0),
                       fill=(0.2, 0.4, 0.8))
        path = tmp_path / "paper.pdf"
        doc.save(path)
        media = pm.render_media(str(path), str(tmp_path / "out"))
        assert ("table", 4) in media


class TestASentenceIsNotACaption:
    """A body paragraph that opens with a float label is a mention of it."""

    def test_an_earlier_mention_does_not_take_the_label(self, tmp_path):
        doc = fitz.open()
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        page.insert_textbox(fitz.Rect(60, 400, 500, 600),
                            "Table II examines the performance of the method on "
                            "the real robot across every setting we tried.",
                            fontsize=10)
        page.draw_rect(fitz.Rect(60, 610, 500, 700), color=(0, 0, 0))
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        page.insert_text((250, 60), "TABLE II", fontsize=8)
        page.draw_rect(fitz.Rect(60, 80, 500, 250), color=(0, 0, 0),
                       fill=(0.2, 0.4, 0.8))
        path = tmp_path / "paper.pdf"
        doc.save(path)
        media = pm.render_media(str(path), str(tmp_path / "out"))
        assert media[("table", 2)]["page"] == 2

    def test_a_mention_above_the_caption_on_its_page(self, tmp_path):
        doc = fitz.open()
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        page.insert_textbox(fitz.Rect(60, 60, 300, 300),
                            "Figure 6 shows these results for both data sets, "
                            "and the variance across annotators is small. "
                            + "Every line of this paragraph runs the full measure "
                            "of its column, as body prose does. " * 4,
                            fontsize=10, align=fitz.TEXT_ALIGN_JUSTIFY)
        page.draw_rect(fitz.Rect(320, 60, 520, 250), color=(0, 0, 0),
                       fill=(0.2, 0.4, 0.8))
        page.insert_text((320, 268), "Figure 6: Variance across annotators.",
                         fontsize=8)
        path = tmp_path / "paper.pdf"
        doc.save(path)
        box = pm.render_media(str(path), str(tmp_path / "out"))[("figure", 6)]["box"]
        assert box[0] >= 300 and box[1] <= 60


class TestNumberedLabelsAreUnchanged:

    def test_a_numbered_figure_keeps_an_integer_key(self, tmp_path):
        media = render(tmp_path, [[("Figure 1: A body figure.", BOX)]])
        assert list(media) == [("figure", 1)]

    def test_a_lettered_label_is_not_the_number_it_ends_in(self, tmp_path):
        media = render(tmp_path, [
            [("Figure 2: A body figure.", (60, 60, 500, 250))],
            [("Figure B.2: An appendix figure.", (60, 60, 500, 300))]])
        assert media[("figure", 2)]["page"] == 1
        assert media[("figure", "B.2")]["page"] == 2

    def test_only_selects_by_printed_label(self, tmp_path):
        pages = [[("Figure 2: A body figure.", (60, 60, 500, 250))],
                 [("Figure S2: A supplementary figure.", (60, 60, 500, 300))]]
        assert list(render(tmp_path, pages, only={"S2"})) == [("figure", "S2")]
        assert list(render(tmp_path, pages, only={2})) == [("figure", 2)]


class TestAnotherLetteredCaptionIsABoundary:

    def test_a_figure_stacked_under_another_does_not_swallow_it(self, tmp_path):
        media = render(tmp_path, [[
            ("Figure S1: The upper figure.", (60, 60, 500, 200)),
            ("Figure S2: The lower figure.", (60, 240, 500, 400))]])
        assert media[("figure", "S2")]["box"][1] > 218


def para(bid, text, kind="paragraph"):
    return {"id": bid, "type": kind, kind: {"rich_text": [{"plain_text": text}]}}


def image(bid, caption):
    return {"id": bid, "type": "image",
            "image": {"caption": [{"plain_text": caption}]}}


class TestPlacement:

    BLOCKS = [
        para("intro", "그림 2에서 보듯 학습이 안정적이다."),
        para("supp", "자세한 결과는 Figure S2에 있다."),
        para("tab", "Table A.1에 하이퍼파라미터를 정리했다."),
        para("app-a", "Appendix A Training details", "heading_1"),
        para("app-b", "Appendix B More results", "heading_1"),
    ]

    def test_a_lettered_figure_goes_after_its_first_mention(self):
        assert pm._anchor_for("figure", "S2", self.BLOCKS) == "supp"

    def test_a_lettered_table_goes_after_its_first_mention(self):
        assert pm._anchor_for("table", "A.1", self.BLOCKS) == "tab"

    def test_an_unmentioned_one_goes_under_its_appendix(self):
        assert pm._anchor_for("figure", "B.1", self.BLOCKS) == "app-b"
        assert pm._anchor_for("figure", "A3", self.BLOCKS) == "app-a"

    def test_an_unmentioned_number_still_has_no_anchor(self):
        assert pm._anchor_for("figure", 4, self.BLOCKS) is None

    def test_placed_lettered_figures_are_found(self):
        blocks = [image("i1", "Figure 2: body"), image("i2", "Figure S1: supplementary")]
        assert pm._placed_figures(blocks) == {2: 0, "S1": 1}

    def test_an_unmentioned_one_joins_its_own_series_on_the_page(self):
        blocks = self.BLOCKS + [image("i2", "Figure 2: body"),
                                image("s1", "Figure S1: supplementary")]
        placed = pm.placements([("figure", "S5"), ("figure", 9)], blocks,
                               {("figure", "S5"): "", ("figure", 9): ""})
        assert placed[("figure", "S5")] == "s1"
        assert placed[("figure", 9)] == "i2"


class TestOrderingMixedLabels:

    def test_numbered_floats_come_before_each_lettered_series(self):
        keys = [("figure", "S10"), ("figure", "S2"), ("figure", 10),
                ("figure", "A1"), ("figure", 2), ("table", 1), ("table", "A.1")]
        assert sorted(keys, key=pm._float_order) == [
            ("figure", 2), ("figure", 10), ("figure", "A1"), ("figure", "S2"),
            ("figure", "S10"), ("table", 1), ("table", "A.1")]

    def test_a_dry_run_plans_each_float_in_that_order(self, in_memory_page, monkeypatch,
                                                      tmp_path):
        page = in_memory_page([para("p", "본문 " * 600),
                               para("m", "Figure S2와 그림 2를 보라.")])
        monkeypatch.setattr(pm, "fetch_pdf", lambda *_: "paper.pdf")
        media = {key: {"path": "x.png", "page": 1, "caption": "c", "box": [0, 0, 1, 1],
                       "roman": "", "continued": []}
                 for key in (("figure", "S2"), ("table", "A.1"), ("figure", 2))}
        monkeypatch.setattr(pm, "render_media", lambda *a, **k: dict(media))
        rep = pm.inject(page.page_id, "paper.pdf", apply=False, keep_text=True)
        assert [(p["kind"], p["label"]) for p in rep["planned"]] == [
            ("figure", 2), ("figure", "S2"), ("table", "A.1")]


def test_the_label_rule_is_the_html_injectors():
    caption = "Figure B.1. An appendix figure."
    assert pm.caption_kind(caption) == ("figure", ef.figure_label("", caption))


class TestOnlyAndWarnings:

    def test_only_names_a_label_however_it_is_written(self, tmp_path):
        media = render(tmp_path, [[("Figure 2: A numbered figure.", BOX)],
                                  [("Figure S1: A supplementary figure.", BOX)]],
                       only={"02", "s1"})
        assert set(media) == {("figure", 2), ("figure", "S1")}

    def test_a_label_rendered_on_another_page_is_not_reported(self, tmp_path, capsys):
        path = tmp_path / "paper.pdf"
        doc = fitz.open()
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        page.insert_text((60, 300), "Figure 3: A caption before its figure.",
                         fontsize=8)
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        page.draw_rect(fitz.Rect(*BOX), color=(0, 0, 0), fill=(0.2, 0.4, 0.8))
        page.insert_text((BOX[0], BOX[3] + 18), "Figure 3: The figure.", fontsize=8)
        doc.save(path)
        unrendered = []
        media = pm.render_media(str(path), str(tmp_path / "out"),
                                unrendered=unrendered)
        assert media[("figure", 3)]["page"] == 2
        assert unrendered == [] and "WARN" not in capsys.readouterr().err


def test_a_dotted_label_is_no_neighbour_of_a_number():
    assert pm._neighbour_spot(5, {"3.1": 4}) is None


def test_a_lettered_label_finds_its_neighbour_in_its_own_letter_only():
    assert pm._neighbour_spot("S3", {"S1": 3, "A2": 7}) == (3, "after")


class TestRomanTables:
    """A table printed `TABLE IV` is keyed 4 and placed at a `Table IV` mention."""

    BLOCKS = [para("p", "본문 " * 600),
              para("en", "As shown in Table IV, both methods converge."),
              para("ko", "표 IV에서 보듯이 두 방법 모두 수렴한다.")]

    def test_the_rendered_table_keeps_its_numeral(self, tmp_path):
        media = render(tmp_path, [[("TABLE IV Results of both runs.", BOX)],
                                  [("Table 2: Arabic.", BOX)]])
        assert media[("table", 4)]["roman"] == "iv"
        assert media[("table", 2)]["roman"] == ""

    def test_it_is_placed_at_its_mention(self):
        assert pm.placements([("table", 4)], self.BLOCKS,
                             {("table", 4): "iv"}) == {("table", 4): "en"}

    def test_it_is_placed_at_a_korean_mention(self):
        assert pm.placements([("table", 4)], self.BLOCKS[:1] + self.BLOCKS[2:],
                             {("table", 4): "iv"}) == {("table", 4): "ko"}

    def test_an_arabic_table_is_not_placed_at_a_roman_mention(self):
        assert pm.placements([("table", 4)], self.BLOCKS,
                             {("table", 4): ""}) == {("table", 4): None}

    def test_a_dry_run_plans_it_after_its_mention(self, in_memory_page, monkeypatch):
        page = in_memory_page(self.BLOCKS)
        monkeypatch.setattr(pm, "fetch_pdf", lambda *_: "paper.pdf")
        media = {("table", 4): {"path": "x.png", "page": 1, "caption": "c",
                                "box": [0, 0, 1, 1], "roman": "iv", "continued": []}}
        monkeypatch.setattr(pm, "render_media", lambda *a, **k: dict(media))
        rep = pm.inject(page.page_id, "paper.pdf", apply=False, keep_text=True,
                        kinds=("table",))
        assert rep["planned"] == [{"kind": "table", "label": 4, "after": "en"}]


class TestContinuedTables:

    def test_a_continuation_line_is_no_caption(self):
        for text in ("Table A9 – continued from previous page",
                     "TABLE III (Continued)", "Table 5: (continued)",
                     "Table 2 cont'd", "Table 6. Continued."):
            assert pm.caption_kind(text) is None, text

    def test_a_caption_on_continued_work_is_one(self):
        assert pm.caption_kind("Table 4: Continued pretraining on more data.") == (
            "table", 4)

    def test_the_table_renders_from_its_caption_not_its_continuation(self, tmp_path):
        path = tmp_path / "paper.pdf"
        doc = fitz.open()
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        page.insert_text((60, 50), "Table 7 - continued from previous page",
                         fontsize=8)
        page.draw_rect(fitz.Rect(*BOX), color=(0, 0, 0), fill=(0.2, 0.4, 0.8))
        page = doc.new_page(width=PAGE[0], height=PAGE[1])
        page.insert_text((60, 50), "Table 7: Settings of every run.", fontsize=8)
        page.draw_rect(fitz.Rect(*BOX), color=(0, 0, 0), fill=(0.2, 0.4, 0.8))
        doc.save(path)
        media = pm.render_media(str(path), str(tmp_path / "out"))
        assert media[("table", 7)]["page"] == 2


class TestAContinuedTableOnThePage:
    """A table cropped on several pages is one image per page, in page order:
    the first carries the table's caption, each later one `Table N
    (continued)`."""

    BLOCKS = [para("p", "본문 " * 600), para("m", "Table 3 shows the errors.")]
    MEDIA = {("table", 3): {
        "path": "t.png", "page": 2, "caption": "Table 3: Errors.", "box": [0, 0, 1, 1],
        "roman": "", "continued": [{"page": 3, "box": [0, 0, 1, 1], "path": "t-2.png"},
                                   {"page": 4, "box": [0, 0, 1, 1], "path": "t-3.png"}]}}

    def inject(self, in_memory_page, monkeypatch, blocks, apply, never_taken=(),
               force=False):
        """The report of a run on a page holding `blocks`, and the page; the file
        of each path in `never_taken` is never taken for its upload."""
        page = in_memory_page(blocks)

        def send_file(upload, path, content_type):
            if path in never_taken:
                return "pending"
            page.finish_upload(upload["id"])
            return "uploaded"
        monkeypatch.setattr(notion_upload, "send_file", send_file)
        monkeypatch.setattr(pm, "fetch_pdf", lambda *_: "paper.pdf")
        monkeypatch.setattr(pm, "render_media", lambda *a, **k: dict(self.MEDIA))
        rep = pm.inject(page.page_id, "paper.pdf", apply=apply, force=force,
                        keep_text=True, kinds=("table",))
        return rep, page

    def placed(self, in_memory_page, monkeypatch):
        """The image blocks an applied run writes, as a page read returns them."""
        _, page = self.inject(in_memory_page, monkeypatch, self.BLOCKS, apply=True)
        return [image(f"i{n}", pm._image_caption(b)) for n, b in enumerate(
            b for b in notion_api.children(page.page_id) if b["type"] == "image")]

    def test_a_dry_run_plans_each_page_after_its_mention(self, in_memory_page,
                                                         monkeypatch):
        rep, _ = self.inject(in_memory_page, monkeypatch, self.BLOCKS, apply=False)
        assert rep["planned"] == [
            {"kind": "table", "label": 3, "after": "m"},
            {"kind": "table", "label": 3, "after": "m", "part": 1,
             "caption": "Table 3 (continued)"},
            {"kind": "table", "label": 3, "after": "m", "part": 2,
             "caption": "Table 3 (continued)"}]
        assert rep["found"] == 1 and rep["placed"] == 3

    def test_the_first_image_carries_the_caption_and_each_later_one_its_label(
            self, in_memory_page, monkeypatch):
        rep, page = self.inject(in_memory_page, monkeypatch, self.BLOCKS, apply=True)
        assert [b["id"] if b["type"] != "image" else
                (uploaded_as(b), pm._image_caption(b))
                for b in notion_api.children(page.page_id)] == [
            "p", "m", ("t.png", "Table 3: Errors."),
            ("t-2.png", "Table 3 (continued)"), ("t-3.png", "Table 3 (continued)")]
        assert rep["placed"] == 3

    @pytest.mark.parametrize("kind, num, roman, caption", [
        ("table", 4, "iv", "Table IV (continued)"),
        ("ed_table", 2, "", "Extended Data Table 2 (continued)"),
        ("table", "A.1", "", "Table A.1 (continued)")])
    def test_a_later_image_carries_the_tables_own_label(self, kind, num, roman,
                                                         caption):
        assert pm.continued_caption(kind, num, roman) == caption
        assert pm.continued_kind(caption) == (kind, num)

    def test_a_float_with_an_image_that_fails_to_upload_is_reported(
            self, in_memory_page, monkeypatch):
        rep, page = self.inject(in_memory_page, monkeypatch, self.BLOCKS, apply=True,
                                never_taken={"t-2.png"})
        assert [b["id"] for b in notion_api.children(page.page_id)] == ["p", "m"]
        assert rep["placed"] == 0
        assert rep["not_uploaded"] == [{"kind": "table", "label": 3}]

    def test_its_images_are_no_figures_to_the_figure_injector(self, in_memory_page,
                                                               monkeypatch):
        page = in_memory_page(self.BLOCKS + self.placed(in_memory_page, monkeypatch))
        monkeypatch.setattr(ef, "fetch_html", lambda _: (None, None))
        rep = ef.inject_figures(page.page_id, "<arxiv-id>")
        assert rep["existing_images"] == 0 and not rep["skipped_existing"]

    def test_its_images_count_as_that_table(self, in_memory_page, monkeypatch):
        blocks = self.BLOCKS + self.placed(in_memory_page, monkeypatch)
        rep, _ = self.inject(in_memory_page, monkeypatch, blocks, apply=False)
        assert rep["existing"] == {"table": 3, "ed_table": 0}
        assert rep["kinds"] == ["ed_table"]

    def test_force_tables_only_replaces_its_images_and_keeps_one_placed_by_hand(
            self, in_memory_page, monkeypatch):
        blocks = (self.BLOCKS[:1] + [image("hand", "")]
                  + self.placed(in_memory_page, monkeypatch)
                  + [image("hand2", ""), self.BLOCKS[1]])
        rep, page = self.inject(in_memory_page, monkeypatch, blocks, apply=True,
                                force=True)
        left = {b["id"] for b in notion_api.children(page.page_id)}
        assert [b["id"] for b in blocks if b["id"] not in left] == ["i0", "i1", "i2"]
        assert rep["replaced"] == 3 and rep["existing"]["figure"] == 2

    def test_the_table_text_its_images_replace_is_archived(self, in_memory_page,
                                                           monkeypatch):
        flat = {"id": "flat", "type": "code", "code": {"language": "markdown",
                "rich_text": [{"plain_text": "| a | b |\n|---|---|\n| 1 | 2 |"}]}}
        page = in_memory_page(self.BLOCKS + [flat])
        monkeypatch.setattr(pm, "fetch_pdf", lambda *_: "paper.pdf")
        monkeypatch.setattr(pm, "render_media", lambda *a, **k: dict(self.MEDIA))
        monkeypatch.setattr(pm, "_media_text", lambda *_: "")
        rep = pm.inject(page.page_id, "paper.pdf", apply=True, kinds=("table",))
        assert [b["id"] for b in notion_api.children(page.page_id)
                if b["type"] != "image"] == ["p", "m"]
        assert (rep["placed"], rep["text_archived"]) == (3, 1)


class TestWhatRenderMediaReports:

    def test_only_names_figures_never_tables(self, tmp_path):
        media = render(tmp_path, [[("Figure 1: A figure.", BOX)],
                                  [("Table 1: A table.", BOX)]], only={1})
        assert set(media) == {("figure", 1)}

    def test_a_caption_read_but_not_found_fails_loudly(self, tmp_path, monkeypatch):
        path = pdf(tmp_path, [[("Figure 1: A figure.", BOX)]])
        monkeypatch.setattr(pm, "float_crop", lambda *a, **k: (None, None, None))
        try:
            pm.render_media(path, str(tmp_path / "out"))
        except RuntimeError as err:
            assert "figure 1 on page 1" in str(err)
        else:
            raise AssertionError("no error")

    def test_inject_reports_what_it_did_not_render(self, in_memory_page, monkeypatch):
        page = in_memory_page([para("p", "본문 " * 600)])
        monkeypatch.setattr(pm, "fetch_pdf", lambda *_: "paper.pdf")
        lost = {"kind": "table", "label": 3, "page": 2, "problem": pm.NO_TABLE_BESIDE}

        def render_media(*a, unrendered, **k):
            unrendered.append(lost)
            return {}
        monkeypatch.setattr(pm, "render_media", render_media)
        rep = pm.inject(page.page_id, "paper.pdf", apply=False, keep_text=True)
        assert rep["unrendered"] == [lost] and rep["found"] == 0


class TestALetterSuffixedNumber:
    """A float whose printed number carries a letter: `Figure 10a`, one float
    per caption."""

    @pytest.mark.parametrize("text, expected", [
        ("Figure 10a: Reconstructions with no guidance.", ("figure", "10a")),
        ("Fig. 3b. The second panel.", ("figure", "3b")),
        ("Table 2b: Results on the second split.", ("table", "2b")),
        ("Figure S2c: A supplementary panel.", ("figure", "S2c")),
    ])
    def test_it_is_read_with_its_letter(self, text, expected):
        assert pm.caption_kind(text) == expected

    def test_an_image_caption_needs_no_separator(self):
        assert pm.image_label("Figure 10a DDIM latents") == ("figure", "10a")

    @pytest.mark.parametrize("text, expected", [
        ("Figure 10ab samples", ("figure", 10)),
        ("Figure 3Dx renders", ("figure", 3)),
    ])
    def test_a_suffix_is_one_letter_only(self, text, expected):
        assert pm.image_label(text) == expected

    @pytest.mark.parametrize("text", [
        "Figure 10a shows the reconstructions for every class.",
        "Figure 10ab: no single letter.",
        "Fig. 1d Fig. 4c",
        "Table 2b Results on the second split.",
    ])
    def test_with_no_separator_it_opens_no_caption(self, text):
        # A sentence, a word, or a cell citing panels (`Fig. 1d`).
        assert pm.caption_kind(text) is None

    def test_each_caption_is_its_own_float(self, tmp_path):
        media = render(tmp_path, [
            [("Figure 10a: The first panel.", (60, 60, 500, 200)),
             ("Figure 10b: The second panel.", (60, 240, 500, 400))],
            [("Figure 10c: The third panel.", (60, 60, 500, 300))]])
        assert {k: v["page"] for k, v in media.items()} == {
            ("figure", "10a"): 1, ("figure", "10b"): 1, ("figure", "10c"): 2}
        assert media[("figure", "10b")]["box"][1] > 218

    def test_a_mention_of_its_number_places_it(self):
        # `Figures 10a through 10c` cites the number 10, as `Figure 10` does.
        blocks = [para("intro", "그림 2에서 보듯 학습이 안정적이다."),
                  para("ten", "Figures 10a through 10c show the interpolations."),
                  para("later", "Figure 10b를 다시 보라.")]
        keys = [("figure", "10a"), ("figure", "10b"), ("figure", "10c")]
        placed = pm.placements(keys, blocks, dict.fromkeys(keys, ""))
        assert placed == dict.fromkeys(keys, "ten")
