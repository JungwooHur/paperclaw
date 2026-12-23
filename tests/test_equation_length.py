"""An equation is never cut.

Notion takes an equation block of any length, and an inline equation whose
expression is at most 2,000 UTF-16 code units.
"""
import pytest

import heal_mangled_math as hm
import heal_math_fences as hf
from in_memory_page import para, text
import notion_api
import save_qa_callout as sq
import wrap_math as wm


def formula(length, wide=False):
    """A LaTeX expression of exactly `length` UTF-16 code units, `length` >= 7,
    filled with a letter outside the BMP when `wide`."""
    fill = length - 7
    body = "\U0001d465" * (fill // 2) + "x" * (fill % 2) if wide else "x" * fill
    return r"\sqrt{" + body + "}"


def spaced(length):
    """A LaTeX expression of exactly `length` characters holding spaces."""
    return r"\sqrt{" + ("x " * length)[:length - 7] + "}"


def units(content):
    """The length of `content` in UTF-16 code units."""
    return len(content.encode("utf-16-le")) // 2


# 1,799 characters of prose.
PROSE = " ".join(["문장"] * 600)
# A sum of 347 characters, spaces included.
SUM = " + ".join(f"x_{{{i}}}" for i in range(40))


def inline_equations(blocks):
    """The expression of each inline equation in the blocks."""
    return [s["equation"]["expression"] for b in blocks
            for s in b[b["type"]].get("rich_text", [])
            if s["type"] == "equation"]


def text_spans(blocks):
    """The content of each text span in the blocks, one list per block."""
    return [[s["text"]["content"] for s in b[b["type"]].get("rich_text", [])
             if s["type"] == "text"] for b in blocks]


class TestTheConverter:

    def test_a_formula_across_the_old_paragraph_cut_stays_one_equation(self):
        blocks = sq.build_answer_blocks(f"{PROSE} ${SUM}$ {PROSE}")
        assert inline_equations(blocks) == [SUM]

    @pytest.mark.parametrize("wide", [False, True], ids=["ascii", "wide"])
    def test_an_inline_formula_of_2000_units_is_one_equation(self, wide):
        blocks = sq.build_answer_blocks(f"${formula(2000, wide)}$")
        assert inline_equations(blocks) == [formula(2000, wide)]

    @pytest.mark.parametrize("wide", [False, True], ids=["ascii", "wide"])
    def test_an_inline_formula_of_2001_units_stays_text_within_the_limit(
            self, wide):
        source = f"${formula(2001, wide)}$"
        blocks = sq.build_answer_blocks(source)
        assert inline_equations(blocks) == []
        assert "".join(c for b in text_spans(blocks) for c in b) == source
        assert max(units(c) for b in text_spans(blocks) for c in b) <= 2000

    def test_a_long_formula_just_under_the_limit_is_one_equation(self):
        blocks = sq.build_answer_blocks(f"{PROSE} ${spaced(1995)}$ {PROSE}")
        assert inline_equations(blocks) == [spaced(1995)]

    def test_a_formula_over_the_limit_stays_text_whole(self):
        source = f"{PROSE} ${spaced(2500)}$ {PROSE}"
        blocks = sq.build_answer_blocks(source)
        assert inline_equations(blocks) == []
        assert " ".join("".join(b) for b in text_spans(blocks)) == source
        assert max(units(c) for b in text_spans(blocks) for c in b) <= 2000

    def test_a_long_formula_holding_bold_markers_loses_no_character(self):
        bolded = spaced(2100)[:-1] + " + f^{**} + g^{**}}"
        source = f"{PROSE} ${bolded}$ {PROSE}"
        blocks = sq.build_answer_blocks(source)
        assert " ".join("".join(b) for b in text_spans(blocks)) == (
            source.replace("**", "").replace("$", ""))
        assert max(units(c) for b in text_spans(blocks) for c in b) <= 2000

    @pytest.mark.parametrize("answer", [
        f"$${formula(5000)}$$", f"```latex\n{formula(5000)}\n```"],
        ids=["dollars", "fence"])
    def test_a_display_equation_of_5000_characters_is_one_block_whole(
            self, answer):
        assert sq.build_answer_blocks(answer) == [
            {"object": "block", "type": "equation",
             "equation": {"expression": formula(5000)}}]


def pieces(content):
    """Text spans of `content`, at most 2,000 characters each, as written."""
    return [text(content[i:i + 2000]) for i in range(0, len(content), 2000)]


def spans(block):
    """Each rich text element of the block as (type, plain text)."""
    return [(s["type"], s["plain_text"])
            for s in block[block["type"]]["rich_text"]]


def equations(page):
    """The expression of each equation block on the page."""
    return [b["equation"]["expression"]
            for b in notion_api.children(page.page_id)
            if b["type"] == "equation"]


class TestTheRepairs:

    def test_the_fence_repair_writes_a_long_formula_whole(self,
                                                         in_memory_page):
        long = formula(5000)
        page = in_memory_page([{"type": "code", "code": {
            "language": "latex", "rich_text": pieces(long)}}])
        hf.heal_page(page.page_id, apply=True)
        assert equations(page) == [long]

    def test_the_mangled_maths_repair_writes_a_long_environment_whole(
            self, in_memory_page):
        env = rf"\begin{{aligned}} y &= {formula(5000)} \end{{aligned}}"
        mangled = {"type": "equation", "equation": {"expression": "및 "}}
        page = in_memory_page([para(text("결과는 "), mangled, *pieces(env),
                                    text(" 이다."))])
        hm.heal_page(page.page_id, apply=True)
        assert equations(page) == [env]

    def test_the_wrap_repair_keeps_a_long_run_whole_and_settles(
            self, in_memory_page):
        source = rf"상태 \alpha_{{1}} 와 {formula(2001)}"
        page = in_memory_page([para(*pieces(source))])
        wm.wrap_math_page(page.page_id, apply=True)
        first = notion_api.children(page.page_id)
        assert wm.wrap_math_page(page.page_id, apply=True)["edited"] == 0
        assert spans(first[0]) == [("text", "상태 "),
                                   ("equation", r"\alpha_{1}"),
                                   ("text", f" 와 ${formula(2001)}$")]
