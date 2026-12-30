"""Lists and single-asterisk emphasis in the text an answer or a section comes as."""
import time

import pytest

import save_qa_callout as sq


def shown(blocks: list) -> list:
    """`(type, text)` per block."""
    out = []
    for b in blocks:
        body = b[b["type"]]
        out.append((b["type"], body["expression"] if b["type"] == "equation" else "".join(
            (s.get("text") or {}).get("content") or s["equation"]["expression"]
            for s in body["rich_text"])))
    return out


def styled(blocks: list) -> list:
    """`(text, styles)` per span of the only block."""
    [block] = blocks
    return [((s.get("text") or {}).get("content") or s["equation"]["expression"],
             sorted(k for k, on in (s.get("annotations") or {}).items() if on))
            for s in block[block["type"]]["rich_text"]]


B, N, P = "bulleted_list_item", "numbered_list_item", "paragraph"


class TestAListWithNoBlankLineBeforeIt:

    @pytest.mark.parametrize("mark", ["-", "*", "•", "◦"])
    def test_after_a_sentence(self, mark):
        assert shown(sq.build_answer_blocks(f"이유는 둘이다:\n{mark} 하나\n{mark} 둘")) == [
            (P, "이유는 둘이다:"), (B, "하나"), (B, "둘")]

    def test_after_a_heading(self):
        assert shown(sq.build_answer_blocks("### 이유\n- 하나\n- 둘")) == [
            ("heading_3", "이유"), (B, "하나"), (B, "둘")]

    def test_a_numbered_one_starting_at_1(self):
        assert shown(sq.build_answer_blocks("순서:\n1. 하나\n2. 둘")) == [
            (P, "순서:"), (N, "하나"), (N, "둘")]

    def test_a_wrapped_sentence_with_a_number_at_a_line_start(self):
        assert shown(sq.build_answer_blocks("자세한 것은 부록\n3. 에 있다")) == [
            (P, "자세한 것은 부록 3. 에 있다")]


class TestAListOfItsOwn:

    @pytest.mark.parametrize("mark", ["-", "•"])
    def test_a_wrapped_line_stays_in_its_item(self, mark):
        assert shown(sq.build_answer_blocks(f"{mark} 하나는\n  길다\n{mark} 둘")) == [
            (B, "하나는 길다"), (B, "둘")]

    def test_bullets_under_a_number_keep_the_numbers(self):
        assert shown(sq.build_answer_blocks("1. 하나\n   - 가\n   - 나\n2. 둘")) == [
            (P, "1. 하나"), (B, "가"), (B, "나"), (P, "2. 둘")]

    def test_a_minus_inside_a_display_formula_is_no_bullet(self):
        assert shown(sq.build_answer_blocks("식은\n$$\na\n- b\n$$\n이다")) == [
            (P, "식은"), ("equation", "a - b"), (P, "이다")]


class TestSingleAsterisks:

    def test_a_section_s_become_italic(self):
        assert styled(sq.build_answer_blocks("*비대칭성 (Asymmetry):* 직관은 *더 낫다*는 것")) == [
            ("비대칭성 (Asymmetry):", ["italic"]), (" 직관은 ", []),
            ("더 낫다", ["italic"]), ("는 것", [])]

    def test_a_formula_inside_is_kept_whole(self):
        assert styled(sq.build_answer_blocks("*최적 $w^*$ 값* 이다")) == [
            ("최적 ", ["italic"]), ("w^*", ["italic"]), (" 값", ["italic"]), (" 이다", [])]

    def test_inside_bold(self):
        assert styled(sq.build_answer_blocks("**굵게 *기울임***")) == [
            ("굵게 ", ["bold"]), ("기울임", ["bold", "italic"])]

    def test_three_are_bold_and_italic(self):
        assert styled(sq.build_answer_blocks("***강조***다") ) == [
            ("강조", ["bold", "italic"]), ("다", [])]

    @pytest.mark.parametrize("text", [
        "5 * 3 * 2", "f(*args, **kwargs)", "2*a*b", "p<0.05 = *, p<0.01 = **."])
    def test_others_stay_characters(self, text):
        assert styled(sq.build_answer_blocks(text)) == [(text, [])]

    def test_two_starred_formulas_stay_formulas(self):
        assert styled(sq.build_answer_blocks("$a^*$와 $b^{**}$, $c^{**}$")) == [
            ("a^*", []), ("와 ", []), ("b^{**}", []), (", ", []), ("c^{**}", [])]


def test_a_chat_answer_s_single_asterisks_are_bold():
    answer = "*맞는 부분*\n• *하나*는 맞다\n• $w^*$ 와 **둘**\n\n```\na *b* c\n```"
    toggle = sq.build_callout("왜?", answer)["callout"]["children"][0]["toggle"]
    title, one, two, code = toggle["children"]
    assert styled([title]) == [("맞는 부분", ["bold"])]
    assert (one["type"], styled([one])) == (B, [("하나", ["bold"]), ("는 맞다", [])])
    assert styled([two]) == [("w^*", []), (" 와 ", []), ("둘", ["bold"])]
    assert shown([code]) == [("code", "a *b* c")]


class TestWhatIsNoList:

    @pytest.mark.parametrize("text", ["값은\n- 5 도이다", "L = a\n- b + c", "총\n1. 에 있다"])
    def test_one_marker_after_an_unfinished_line(self, text):
        assert shown(sq.build_answer_blocks(text)) == [(P, text.replace("\n", " "))]

    @pytest.mark.parametrize("opens, closes", [("$", "$"), (r"\(", r"\)")])
    def test_a_formula_wrapped_before_its_minus(self, opens, closes):
        source = f"손실은 {opens}L_1\n- L_2{closes} 이다"
        assert styled(sq.build_answer_blocks(source)) == [
            ("손실은 ", []), ("L_1 - L_2", []), (" 이다", [])]

    @pytest.mark.parametrize("text, blocks", [
        ("- A는 $5\n- B는 ($10)\n- C", [(B, "A는 5"), (B, "B는 (10)"), (B, "C")]),
        ("1. 가격 $5\n2. 가격(US$7)", [(N, "가격 5"), (N, "가격(US7)")]),
        ("### 비용 $5\n본문은 (US$10) 이다", [("heading_3", "비용 5"), (P, "본문은 (US10) 이다")]),
        ("Costs $5:\n- B ($10)\n- C", [(P, "Costs 5:"), (B, "B (10)"), (B, "C")])],
        ids=["bullets", "numbers", "heading", "sentence"])
    def test_prices_on_two_lines_are_no_formula(self, text, blocks):
        assert shown(sq.build_answer_blocks(text)) == blocks


class TestAnItemThatHoldsMore:

    def test_a_display_formula_stays_one_equation(self):
        [_, item] = sq.build_answer_blocks("설명:\n- 식은\n$$\na\n- b\n$$\n끝")
        assert styled([item]) == [("식은 ", []), ("a - b", []), (" 끝", [])]

    def test_past_what_a_block_takes_goes_on_in_paragraphs(self):
        words = [f"단어{i}" for i in range(900)]
        blocks = sq.build_answer_blocks("서론:\n- " + "\n".join(words))
        assert [b["type"] for b in blocks[:3]] == [P, B, P]
        assert " ".join(t for _, t in shown(blocks[1:])).split() == words

    def test_past_100_spans_loses_none(self):
        blocks = sq.build_answer_blocks("서론:\n- " + " 와 ".join(f"$x_{{{i}}}$" for i in range(80)))
        spans = [s for b in blocks[1:] for s in b[b["type"]]["rich_text"]]
        assert sum(s["type"] == "equation" for s in spans) == 80
        assert max(len(b[b["type"]]["rich_text"]) for b in blocks) <= 100


class TestAsterisksThatAreNoMark:

    @pytest.mark.parametrize("text", ["π^*(s)와 V^*(s)", "Q^*와 V^*를", "최적값*과 근사값*", "`a *b* c`"])
    def test_stay_characters(self, text):
        assert "".join(t for t, _ in styled(sq.build_answer_blocks(text))) == text

    def test_bold_prices(self):
        assert styled(sq.build_answer_blocks("**$100K**에서 **$200K**로")) == [
            ("100K", ["bold"]), ("에서 ", []), ("200K", ["bold"]), ("로", [])]

    @pytest.mark.parametrize("answer", ["`*a*` 값", "`f(*a)` 끝*", "```\n*a*\n```"])
    def test_a_chat_answer_s_code(self, answer):
        assert sq.chat_bold(answer) == answer


@pytest.mark.parametrize("text", ["가 **" + " *나*" * 3000, "가 **" + "가*나*" * 3000,
                                  "**kwargs 를 " + "*항목*, " * 3000,
                                  "비용은 $5 이고 " + "π_0^*, " * 300],
                         ids=["spaced", "glued", "kwargs", "price"])
def test_an_opener_that_nothing_closes_ends(text):
    start = time.perf_counter()
    sq.build_answer_blocks(text)
    assert time.perf_counter() - start < 10
