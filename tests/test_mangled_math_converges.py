r"""A repair whose output it would flag again never stops running.

heal_mangled_math rewrote the same paragraphs on four pages on every healer
cycle for days. Each pass archived the blocks and inserted a rebuilt copy, so
the ids changed while the content did not, and every write bumped the page's
last-edited time, which kept it inside the healer's window. Two causes:

  * A false positive. `is_mangled` flagged any Korean inside an equation, but a
    unit label written in text mode, `2\text{초}`, is legitimate LaTeX. The
    rebuild wrapped it straight back into the same equation, and the next cycle
    fired again.
  * No convergence check. A run whose rebuild came back still mangled was
    written anyway. Rewriting it changed nothing except the block ids.
"""
import pytest

import heal_mangled_math as hm
import heal_paper_pages as hp
import notion_api


def text(s):
    return {"type": "text", "text": {"content": s}, "plain_text": s}


def eq(expr):
    return {"type": "equation", "equation": {"expression": expr},
            "plain_text": expr}


def para(*spans):
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": list(spans)}}


def with_unit(expr):
    """A paragraph whose only equation is EXPR, set in ordinary prose."""
    return para(text("측정값은 "), eq(expr), text(" 로 기록된다."))


# The legitimate shapes that looped: unit labels and short tags in text mode.
# Generic stand-ins of the same shapes (a bare unit, a label with a trailing
# space, a multi-word label, a slash), not text from any real page.
UNIT_LABELS = [
    r"2\text{초}",
    r"0.5\text{초}",
    r"\text{단위당 } 3",
    r"30\text{개의 항목}",
    r"\text{태그/라벨}",
]


class TestTextModeKoreanIsNotProse:

    @pytest.mark.parametrize("expr", UNIT_LABELS)
    def test_a_unit_label_is_not_mangled(self, expr):
        assert not hm.is_mangled(with_unit(expr))

    @pytest.mark.parametrize("cmd", [
        "text", "textrm", "textbf", "textit", "texttt", "textsf",
        "textnormal", "mathrm", "mbox", "operatorname"])
    def test_every_text_mode_command_counts(self, cmd):
        assert not hm.is_mangled(with_unit(f"5\\{cmd}{{초}}"))

    def test_nested_braces_stay_inside_the_group(self):
        # The group ends at its OWN closing brace, not the first one.
        assert not hm.is_mangled(with_unit(r"\text{초 {단위} 초} + 1"))


class TestTextModeParsesLikeLatex:
    """A text-mode command takes ONE argument, braced or not, and is a command
    only when its backslash is not itself escaped."""

    @pytest.mark.parametrize("expr", [r"2\text 초", r"5\,\text 초", r"\mathrm 분 + 1"])
    def test_an_unbraced_argument_is_one_token(self, expr):
        assert not hm.is_mangled(with_unit(expr))

    def test_an_unbraced_label_is_not_rebuilt(self, in_memory_page):
        # Flagged, its rebuild wrote the equation `2\text` with the label moved
        # into prose: an argument-less command, which renders as an error.
        page = in_memory_page([with_unit(r"2\text 초")])
        before = snapshot(page)
        hm.heal_page(page.page_id, apply=True)
        assert snapshot(page) == before

    def test_only_that_one_token_is_text(self):
        assert hm.is_mangled(with_unit(r"2\text 초 동안"))

    def test_after_a_line_break_the_letters_are_math(self):
        # `\\` is a line break, so `text{초}` is four letters and a group.
        assert hm.is_mangled(with_unit(r"2\\text{초}"))
        assert hm.is_mangled(with_unit(r"2\\text 초"))

    def test_a_command_after_a_line_break_still_counts(self):
        assert not hm.is_mangled(with_unit(r"a \\\text{초}"))


class TestRealManglingIsStillCaught:
    """The two fingerprints from the module docstring must still fire."""

    def test_a_korean_word_as_an_equation(self):
        assert hm.is_mangled(para(text("위치 "), eq("및 "), text("x")))

    def test_a_korean_sentence_as_an_equation(self):
        assert hm.is_mangled(para(eq("가 위치 정보와 결합된다")))

    def test_delimiter_debris_in_an_expression(self):
        assert hm.is_mangled(para(eq(r"\Theta_q(\mathbf{x}_q\)")))
        assert hm.is_mangled(para(eq(r"x + \\( y")))

    def test_debris_counts_even_inside_a_text_group(self):
        # The debris test reads the whole expression, unchanged.
        assert hm.is_mangled(para(eq(r"\text{\(}")))

    def test_korean_next_to_a_text_group(self):
        assert hm.is_mangled(with_unit(r"2\text{초} 동안"))
        assert hm.is_mangled(with_unit(r"동안 \text{초}"))

    def test_korean_between_two_text_groups(self):
        assert hm.is_mangled(with_unit(r"\text{초} 그리고 \mathrm{분}"))

    def test_an_unclosed_group_hides_nothing(self):
        # An unclosed `\text{` is a broken parse, not a text-mode argument.
        assert hm.is_mangled(with_unit(r"\text{초 동안 실행"))


class TestMalformedGroupsDoNotCrash:

    @pytest.mark.parametrize("expr", [
        r"\text{", r"\text{초", r"\text{{{초", r"\text{초}}}", r"}\text{",
        r"\text", r"x\text", r"\text{초 {가}", r"\text{a\}초", r"\text{\\"])
    def test_it_returns_a_verdict(self, expr):
        assert hm.is_mangled(with_unit(expr)) in (True, False)


# --- heal_page against a fake Notion -----------------------------------------

def ids(page):
    """The ids of the page's blocks, in order."""
    return [b["id"] for b in notion_api.children(page.page_id)]


def snapshot(page):
    """Every block of the page as Notion reads it."""
    return notion_api.children(page.page_id)


def written(page, before):
    """The page's blocks that are not among the ids `before`."""
    return [b for b in notion_api.children(page.page_id)
            if b["id"] not in before]


def archived(page, before):
    """The ids of `before` that the page does not hold."""
    return set(before) - set(ids(page))


def plain(block):
    return "".join(s["plain_text"] for s in block[block["type"]]["rich_text"])


def said(page):
    """Each block of the page as its type and what it says: an equation's
    expression, else its spans as (type, text)."""
    return [(b["type"], b["equation"]["expression"] if b["type"] == "equation"
             else [(s["type"], s["plain_text"])
                   for s in b[b["type"]]["rich_text"]])
            for b in notion_api.children(page.page_id)]


# A swapped parse spread over two blocks Notion split, with a unit label inside
# it: rebuilding it must also leave the label alone on the next pass.
GENUINE = [
    para(text("서론 문단입니다.")),
    para(text("위치 정보는 "), eq("및 "), text(r"\mathbf{x}_q"),
         eq("가 위치 정보와 결합되고 각 단계는 "), eq(r"2\text{초}"),
         text(" 동안 실행된다. "), eq(r"\Theta_q(\mathbf{x}_q"),
         text(r", m) - \(")),
    para(text(r"\begin{aligned} a &= b \\ c &= d \end{aligned} 그리고 "),
         eq("이것이 결과이다.")),
    para(text("결론 문단입니다.")),
]

# A prompt template typeset as one equation, Korean placeholder outside any
# text group. Whatever it really is, the rebuild hands back the same equation.
TEMPLATE = para(text("모델은 다음 형식으로 답한다: "),
                eq(r"{ ''task'': ''<한 문장의 작업 설명>'', ''max_steps'': 10 }"),
                text(" 끝."))

MIXED = GENUINE[:3] + [para(text("중간 문단입니다.")), TEMPLATE, GENUINE[3]]


class TestTheRepairConverges:

    def test_the_genuine_run_is_repaired(self, in_memory_page):
        page = in_memory_page(GENUINE)
        rep = hm.heal_page(page.page_id, apply=True)
        assert rep["mangled_blocks"] == 2 and rep["new_blocks"] > 0
        assert not any(hm.is_mangled(b)
                       for b in notion_api.children(page.page_id))

    def test_the_rebuild_takes_the_runs_place(self, in_memory_page):
        page = in_memory_page(GENUINE)
        rep = hm.heal_page(page.page_id, apply=True)
        blocks = notion_api.children(page.page_id)
        assert len(blocks) == 2 + rep["new_blocks"]
        assert (plain(blocks[0]), plain(blocks[-1])) == (
            "서론 문단입니다.", "결론 문단입니다.")

    def test_a_second_pass_writes_nothing(self, in_memory_page):
        page = in_memory_page(GENUINE)
        hm.heal_page(page.page_id, apply=True)
        before = snapshot(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert snapshot(page) == before
        assert rep["mangled_blocks"] == 0 and rep["new_blocks"] == 0

    @pytest.mark.parametrize("applied", [False, True])
    def test_a_lost_insert_archives_nothing(self, in_memory_page, applied):
        page = in_memory_page(GENUINE)
        before = ids(page)
        page.fail_next_append("dropped", applied=applied)
        with pytest.raises(notion_api.OutcomeUnknown):
            hm.heal_page(page.page_id, apply=True)
        assert archived(page, before) == set()

    @pytest.mark.parametrize("applied", [True, False])
    def test_the_pass_after_a_lost_insert_leaves_the_rebuild_once(
            self, in_memory_page, applied):
        clean = in_memory_page(GENUINE)
        hm.heal_page(clean.page_id, apply=True)
        rebuilt = said(clean)
        page = in_memory_page(GENUINE)
        before = ids(page)
        page.fail_next_append("dropped", applied=applied)
        with pytest.raises(notion_api.OutcomeUnknown):
            hm.heal_page(page.page_id, apply=True)
        hm.heal_page(page.page_id, apply=True)
        assert said(page) == rebuilt
        assert archived(page, before) == {before[1], before[2]}

    def test_a_page_of_unit_labels_is_left_alone(self, in_memory_page):
        page = in_memory_page([with_unit(e) for e in UNIT_LABELS])
        before = snapshot(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert snapshot(page) == before and rep["mangled_blocks"] == 0


class TestARunThatCannotConvergeIsNotWritten:

    @pytest.mark.parametrize("apply", [False, True])
    def test_the_template_is_reported_and_untouched(self, in_memory_page,
                                                    apply):
        page = in_memory_page([para(text("앞 문단.")), TEMPLATE])
        before = snapshot(page)
        rep = hm.heal_page(page.page_id, apply=apply)
        assert rep["unconverged"] == 1
        assert snapshot(page) == before
        assert rep["mangled_blocks"] == 0 and rep["new_blocks"] == 0
        assert [r["blocks"] for r in rep["runs"] if r["unconverged"]] == [[1]]

    def test_a_stuck_run_names_its_blocks_by_id(self, in_memory_page):
        # Positions shift whenever a block above is inserted or archived; the
        # id is what a hand edit can be aimed at.
        page = in_memory_page([para(text("앞 문단.")), TEMPLATE])
        rep = hm.heal_page(page.page_id)
        assert [r["ids"] for r in rep["runs"] if r["unconverged"]] == [
            ids(page)[1:]]

    def test_the_other_runs_are_still_repaired(self, in_memory_page):
        page = in_memory_page(MIXED)
        before = ids(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert rep["unconverged"] == 1 and rep["mangled_blocks"] == 2
        assert archived(page, before) == {before[1], before[2]}  # never the template

    def test_mangled_counts_only_what_was_written(self, in_memory_page):
        page = in_memory_page(MIXED)
        before = ids(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert rep["new_blocks"] == len(written(page, before))

    def test_dry_run_reports_what_apply_does(self, in_memory_page):
        page = in_memory_page(MIXED)
        dry = hm.heal_page(page.page_id, apply=False)
        page = in_memory_page(MIXED)
        assert hm.heal_page(page.page_id, apply=True) == dry


class TestNothingWrittenWouldBeFlaggedAgain:

    @pytest.mark.parametrize("blocks", [GENUINE, MIXED, [TEMPLATE] + GENUINE],
                             ids=["genuine", "mixed", "template-first"])
    def test_every_written_block_is_clean(self, in_memory_page, blocks):
        page = in_memory_page(blocks)
        before = ids(page)
        hm.heal_page(page.page_id, apply=True)
        new = written(page, before)
        assert new, "the fixture must exercise a write"
        assert not [b for b in new if hm.is_mangled(b)]


class TestAStuckRunIsVisibleInTheJournal:

    def test_the_healer_names_the_stuck_blocks(self, in_memory_page, monkeypatch,
                                               capsys):
        pid = in_memory_page().page_id
        monkeypatch.setattr(hp, "_skipped_pages", lambda: set())
        for name in ("strip_furniture", "strip_backmatter", "clean_page",
                     "wrap_math_page", "heal_equations", "heal_fences",
                     "heal_figures", "heal_tables", "heal_pdf_media",
                     "heal_references", "heal_verify"):
            monkeypatch.setattr(hp, name, lambda *a, **k: {})
        monkeypatch.setattr(hp, "heal_mangled", lambda *a, **k: {
            "new_blocks": 0, "unconverged": 1,
            "runs": [{"blocks": [7, 8], "ids": ["blk-seven", "blk-eight"],
                      "unconverged": True}]})
        hp.heal([pid], apply=True)
        out = capsys.readouterr()
        stuck = [ln for ln in out.err.splitlines()
                 if f"{pid}:" in ln and "MANGLED-MATH" in ln]
        assert len(stuck) == 1
        assert "blk-seven" in stuck[0] and "blk-eight" in stuck[0]
        # Nothing was written, so the page is not counted as healed.
        assert "healed 0/1" in out.out


# --- One leftover Korean span must not cost the whole run ---------------------

# Swapped parses of the most common gloss shape, a formula followed by its Korean
# name with no space: `s_t(상태)`. wrap_math leaves the `(` inside the run, so the
# rebuild gets `$s_t($상태)`, and the paren balancer used to carry the run on to
# the `)` across the Korean, giving the equation `s_t(상태)`.
GLOSSED = [
    para(text("에이전트는 "), eq("관측을 받아 "), text("s_t(상태)"),
         eq("를 갱신한다 ")),
    para(text(r"\pi_\theta"), eq("는 정책이고 "), text(r"\gamma"),
         eq(r"는 할인율이다 \)")),
]


class TestAKoreanGlossStaysProse:

    def test_the_balancer_does_not_cross_korean(self):
        assert hm._balance_dollar_runs("$s_t($상태)를") == "$s_t($상태)를"

    def test_it_still_closes_a_formula_cut_at_the_comma(self):
        assert (hm._balance_dollar_runs(r"$\Theta_q(\mathbf{x}_q$, m) - ")
                == r"$\Theta_q(\mathbf{x}_q, m)$ - ")

    def test_a_run_with_a_gloss_is_repaired_and_stays_repaired(
            self, in_memory_page):
        page = in_memory_page([para(text("서론 문단입니다.")), GENUINE[1]]
                              + GLOSSED + [para(text("결론 문단입니다."))])
        rep = hm.heal_page(page.page_id, apply=True)
        assert rep["unconverged"] == 0 and rep["mangled_blocks"] == 3
        assert not any(hm.is_mangled(b)
                       for b in notion_api.children(page.page_id))
        before = snapshot(page)
        hm.heal_page(page.page_id, apply=True)
        assert snapshot(page) == before


# A swapped block whose rebuild cannot converge: a Korean subscript outside text
# mode comes back as the equation `\mathcal{L}_{총}`, which is still flagged.
SUBSCRIPT = para(eq("손실 함수 "), text(r"\mathcal{L}_{총}"), eq("는 다음과 같다 "))


class TestOneStuckBlockDoesNotHoldBackItsRun:
    """Consecutive mangled blocks are joined into one run, so a single block that
    cannot converge used to leave every block beside it unrepaired."""

    def test_soup_beside_the_template_is_still_repaired(self, in_memory_page):
        page = in_memory_page([para(text("앞 문단.")), GENUINE[1], GENUINE[2],
                               TEMPLATE, para(text("끝 문단."))])
        before = ids(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert rep["mangled_blocks"] == 2 and rep["unconverged"] == 1
        assert archived(page, before) == {before[1], before[2]}  # never the template
        assert [r["blocks"] for r in rep["runs"] if r["unconverged"]] == [[3]]

    def test_a_korean_subscript_block_leaves_only_itself(self,
                                                         in_memory_page):
        page = in_memory_page([GLOSSED[0], SUBSCRIPT, GLOSSED[1]])
        before = ids(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert rep["mangled_blocks"] == 2 and rep["unconverged"] == 1
        assert archived(page, before) == {before[0], before[2]}
        assert [r["blocks"] for r in rep["runs"] if r["unconverged"]] == [[1]]

    def test_the_split_run_converges(self, in_memory_page):
        page = in_memory_page([GENUINE[1], GENUINE[2], TEMPLATE] + GLOSSED)
        before = ids(page)
        hm.heal_page(page.page_id, apply=True)
        new = written(page, before)
        assert new, "the blocks beside the template must be written"
        assert not [b for b in new if hm.is_mangled(b)]
        before = snapshot(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert snapshot(page) == before and rep["unconverged"] == 1

    @pytest.mark.parametrize("apply", [False, True])
    def test_dry_run_reports_the_same_split(self, in_memory_page, apply):
        page = in_memory_page([GLOSSED[0], SUBSCRIPT, GLOSSED[1]])
        rep = hm.heal_page(page.page_id, apply=apply)
        assert [(r["blocks"], r["unconverged"]) for r in rep["runs"]] == [
            ([0], False), ([1], True), ([2], False)]


class TestHowARunIsSplit:
    """The split, against stand-ins for `the rebuild of these blocks converges`
    and `a cut here changes neither side's rebuild`."""

    @staticmethod
    def split(run, good, straddled=()):
        # STRADDLED: adjacent blocks a formula crosses, so a cut between them is
        # never separable.
        return hm._converging_pieces(
            run, lambda r: tuple(r) in good,
            lambda left, right: (left[-1], right[0]) not in straddled)

    def test_a_converging_run_stays_whole(self):
        assert self.split([1, 2, 3], {(1, 2, 3)}) == [([1, 2, 3], True)]

    def test_the_stuck_block_is_cut_out(self):
        good = {(1,), (3,), (4,)}
        assert self.split([1, 2, 3, 4], good) == [
            ([1], True), ([2], False), ([3], True), ([4], True)]

    def test_a_straddled_break_is_never_cut(self):
        # A formula crossing it parses only when both halves join.
        assert self.split([1, 2, 3], {(1, 2), (3,)}, straddled={(1, 2)}) == [
            ([1, 2], True), ([3], True)]

    def test_a_straddled_pair_beside_a_stuck_half_is_left_whole(self):
        # Block 2 converges alone, but only as half of block 1's formula.
        assert self.split([1, 2], {(2,)}, straddled={(1, 2)}) == [([1, 2], False)]

    def test_a_formula_over_three_blocks_keeps_all_three(self):
        assert self.split([1, 2, 3], {(3,)}, straddled={(1, 2), (2, 3)}) == [
            ([1, 2, 3], False)]


# --- A cut never halves a formula --------------------------------------------

# A formula Notion split across two blocks, beside a Korean subscript that cannot
# converge. Cut at the split, the half that converges alone is written as half a
# formula, and nothing flags that afterwards, so it can never rejoin its stuck
# half to be rebuilt whole.
ALIGNED_HEAD = r"\begin{aligned} \mathcal{L} &= \sum_t r_t \\"
ALIGNED_TAIL = r" &+ \lambda \|\theta\|^2 \end{aligned} 그리고 "
STRADDLED = {
    # Written alone, the tail was `$\end{aligned}$` with no `\begin`.
    "environment, stuck head": [
        para(eq("손실 함수 "), text(r"\mathcal{L}_{총}"), eq("는 다음과 같다 "),
             text(ALIGNED_HEAD)),
        para(text(ALIGNED_TAIL), eq("이것이 최종 목적 함수이다."))],
    # Written alone, the head was an environment with no `\end`, reported as
    # truncated although the source is whole.
    "environment, stuck tail": [
        para(eq("손실 함수는 "), text(ALIGNED_HEAD)),
        para(text(ALIGNED_TAIL), text(r"\mathcal{L}_{총}"), eq("는 최종 목적이다."))],
    # Written alone, the head was `$\frac{1}$` and a stray `{`.
    "fraction, stuck tail": [
        para(eq("보상은 "), text(r"r_t = \frac{1}{")),
        para(text(r"1 + e^{-x}} 이며 "), text(r"\mathcal{L}_{총}"), eq("는 손실이다."))],
}


class TestACutNeverHalvesAFormula:

    @pytest.mark.parametrize("blocks", STRADDLED.values(), ids=STRADDLED.keys())
    def test_the_straddled_pair_is_left_whole(self, in_memory_page, blocks):
        page = in_memory_page(blocks)
        before = snapshot(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert snapshot(page) == before
        assert [(r["blocks"], r["unconverged"]) for r in rep["runs"]] == [
            ([0, 1], True)]

    def test_a_cut_the_formula_does_not_cross_is_still_made(self,
                                                            in_memory_page):
        # The same subscript, with the environment whole inside its own block.
        page = in_memory_page([
            para(eq("손실 함수 "), text(r"\mathcal{L}_{총}"), eq("는 다음과 같다 ")),
            para(text(ALIGNED_HEAD + ALIGNED_TAIL), eq("이것이 최종 목적 함수이다."))])
        before = ids(page)
        rep = hm.heal_page(page.page_id, apply=True)
        assert [(r["blocks"], r["unconverged"]) for r in rep["runs"]] == [
            ([0], True), ([1], False)]
        assert archived(page, before) == {before[1]}

# --- A text-mode argument stays with its command -------------------------------

class TestATextModeArgumentStaysWithItsCommand:
    """The balancer stops at Korean, but not at the one token a bare `\\text`
    takes: stopping there leaves `$d(\\text$`, a command with no argument."""

    def test_the_balancer_carries_a_bare_text_argument(self):
        assert (hm._balance_dollar_runs(r"$d(\text$ 초)로")
                == r"$d(\text 초)$로")

    def test_it_still_stops_at_korean_after_that_argument(self):
        assert (hm._balance_dollar_runs(r"$d(\text$ 초 동안)로")
                == r"$d(\text$ 초 동안)로")

    def test_the_rebuilt_equation_keeps_its_argument(self, in_memory_page):
        page = in_memory_page([para(text("지연은 "), eq("각 단계마다 "),
                                    text(r"d(\text 초)"), eq("로 측정된다 "))])
        before = ids(page)
        hm.heal_page(page.page_id, apply=True)
        assert [s["equation"]["expression"] for b in written(page, before)
                for s in b["paragraph"]["rich_text"]
                if s["type"] == "equation"] == [r"d(\text 초)"]
