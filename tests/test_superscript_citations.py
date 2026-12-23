"""Citations that arrived glued to the word before them.

Nature sets citations as superscripts. A translation made from the rendered
paper flattens them into the text, so the body reads `Method11,12` and
`…구성한다20` — the number looks like part of the word, and nothing can link it
because only bracketed markers are recognised.

The repair inserts brackets and nothing else. Every character that was there
before is still there, in the same order, which is what makes it safe to run on
a page a person is reading.
"""
from in_memory_page import heading, para, text, texts
import notion_api
import superscript_citations as sc


def bare(text):
    """The text with every bracket and space removed.

    The repair inserts only brackets and a space, so this is what must be
    identical before and after — a sharper statement than "undo the edit",
    which cannot tell an inserted bracket from one the paper already had.
    """
    import re
    return re.sub(r"[\[\]\s]", "", text)


class TestWhatItConverts:

    def test_a_single_glued_number(self):
        assert sc.convert("제안된 기법8는", 62) == "제안된 기법 [8]는"

    def test_a_comma_group(self):
        assert sc.convert("(ABC)11,12는", 62) == "(ABC) [11,12]는"

    def test_a_range_keeps_its_dash(self):
        assert sc.convert("도달했다13–15 [3].", 62) == "도달했다 [13–15] [3]."

    def test_after_a_korean_syllable(self):
        assert sc.convert("구성한다20", 62) == "구성한다 [20]"

    def test_several_in_one_line(self):
        out = sc.convert("항목4, 항목5, 항목6에서", 62)
        assert out == "항목 [4], 항목 [5], 항목 [6]에서"


class TestWhatItRefuses:

    def test_a_number_beyond_the_bibliography(self):
        assert sc.convert("결과는 99였다", 62) == "결과는 99였다"

    def test_a_number_that_is_not_glued(self):
        assert sc.convert("우리는 20 개를 썼다", 62) == "우리는 20 개를 썼다"

    def test_a_year(self):
        assert sc.convert("(1994)에 발표되었다", 62) == "(1994)에 발표되었다"

    def test_a_board_size(self):
        # `19` after the `x` is glued and in range, and it is not a citation.
        assert sc.convert("격자는 19x19이다", 62) == "격자는 19x19이다"

    def test_a_decimal(self):
        assert sc.convert("승률은 57.0이었다", 62) == "승률은 57.0이었다"

    def test_something_already_bracketed(self):
        assert sc.convert("이전 연구 [13] 와", 62) == "이전 연구 [13] 와"

    def test_a_one_letter_label(self):
        # Competition problems are P1..P6: a lone capital glued to a number is a
        # label. One page had thirty of them bracketed as citations.
        text = "문제 P1, P2와 P6(P1은 대수)를 풀었습니다."
        assert sc.convert(text, 80) == text

    def test_a_word_ending_in_a_capital_still_counts(self):
        assert sc.convert("AlphaZero2를 따릅니다", 80) == "AlphaZero [2]를 따릅니다"

    def test_an_identifier_with_a_trailing_number(self):
        # `conv2d` and the like: a letter follows the digits.
        assert sc.convert("우리는 conv2d를 썼다", 62) == "우리는 conv2d를 썼다"


class TestItOnlyInserts:

    def test_nothing_but_brackets_and_a_space_is_added(self):
        for text in ("(ABC)11,12는 좋다", "항목4, 항목5", "도달했다13–15 [3].",
                     "평범한 문장입니다.", "승률은 57.0이었다"):
            assert bare(sc.convert(text, 62)) == bare(text), text

    def test_running_it_twice_changes_nothing_more(self):
        once = sc.convert("(ABC)11,12는", 62)
        assert sc.convert(once, 62) == once


ENTRIES = ["[1] A. Author. Method12 revisited.",
           "[11] B. Author. A second title.",
           "[12] C. Author. A third title."]


def nature_page(in_memory_page):
    return in_memory_page(
        [para(text("이 방법11,12는 기존 연구를 따른다.")),
         para(text("승률은 57.0이었다.")), heading("References")]
        + [para(text(e)) for e in ENTRIES])


class TestHealingAPage:

    def test_a_glued_citation_is_bracketed(self, in_memory_page):
        page = nature_page(in_memory_page)
        sc.heal_page(page.page_id, 12, apply=True)
        assert texts(notion_api.children(page.page_id))[:2] == [
            "이 방법 [11,12]는 기존 연구를 따른다.", "승률은 57.0이었다."]

    def test_the_reference_list_is_left_as_it_was(self, in_memory_page):
        page = nature_page(in_memory_page)
        sc.heal_page(page.page_id, 12, apply=True)
        assert texts(notion_api.children(page.page_id))[3:] == ENTRIES

    def test_a_second_pass_writes_nothing(self, in_memory_page):
        page = nature_page(in_memory_page)
        sc.heal_page(page.page_id, 12, apply=True)
        before = notion_api.children(page.page_id)
        rep = sc.heal_page(page.page_id, 12, apply=True)
        assert notion_api.children(page.page_id) == before
        assert rep["blocks"] == 0

    def test_a_dry_run_reports_and_writes_nothing(self, in_memory_page):
        page = nature_page(in_memory_page)
        before = notion_api.children(page.page_id)
        rep = sc.heal_page(page.page_id, 12)
        assert notion_api.children(page.page_id) == before
        assert (rep["blocks"], rep["citations"]) == (1, 1)
