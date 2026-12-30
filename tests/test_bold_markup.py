"""Markdown bold in an answer: what the converter makes of it, and what the audit
reports when it stayed on a page as characters."""
import pytest

import save_qa_callout as sq
import verify_sections as vs


def spans(text: str) -> list:
    """The only block `text` converts to, as `(content, bold)` per span."""
    [block] = sq.build_answer_blocks(text)
    return [((s.get("text") or {}).get("content") or s["equation"]["expression"],
             bool((s.get("annotations") or {}).get("bold")))
            for s in block[block["type"]]["rich_text"]]


class TestAnAsteriskInsideBold:

    def test_a_delimited_formula(self):
        assert spans("**가중치 $w^*$ 의 값**입니다") == [
            ("가중치 ", True), ("w^*", True), (" 의 값", True), ("입니다", False)]

    def test_a_bare_formula(self):
        assert spans(r"- **\alpha^{*}_{0.5} (ours).** 이 모델") == [
            (r"\alpha^{*}_{0.5}", True), (" (ours).", True), (" 이 모델", False)]

    def test_a_product(self):
        assert spans("**p*q 값**은 크다") == [("p*q 값", True), ("은 크다", False)]

    def test_two_bold_runs_stay_two(self):
        assert spans("**$a^*$**와 **$b^*$ 값**") == [
            ("a^*", True), ("와 ", False), ("b^*", True), (" 값", True)]


class TestWhatStaysAsBefore:

    @pytest.mark.parametrize("text", [
        "f(**kwargs) 호출", "**닫히지 않음", "x**2 * y**2", "0.31**, 0.22*, 0.10**",
        "f(*args, **kwargs)는 g(*args, **kwargs)와 같다"])
    def test_asterisks_that_are_not_bold_are_text(self, text):
        assert spans(text) == [(text, False)]

    def test_an_operator_does_not_open_bold(self):
        assert spans("복잡도 2**n * m 이고 **핵심**은 크다") == [
            ("복잡도 2**n * m 이고 ", False), ("핵심", True), ("은 크다", False)]

    def test_starred_formulas_stay_formulas(self):
        assert spans(r"$\pi^{**}$와 $Q^*$는 다르다. $V^{**}$도 있다") == [
            (r"\pi^{**}", False), ("와 ", False), ("Q^*", False),
            ("는 다르다. ", False), ("V^{**}", False), ("도 있다", False)]


def bold_reported(text: str) -> bool:
    return bool(dict(vs._ARTIFACT_PATS)["markdown-bold"].search(text))


class TestTheAudit:

    @pytest.mark.parametrize("text", [
        r"**\alpha^{*}_{0.5} (ours).** 이 모델", "**p*q 값**은 크다", "**중요**입니다"])
    def test_reports_bold_left_as_characters(self, text):
        assert bold_reported(text)

    @pytest.mark.parametrize("text", [
        "p<0.05 = *, p<0.01 = **, p<0.001 = ***).", "f(**a) and g(**b)", "f(**a, *b)",
        "x**2 * y**2", "f(x**2) * g(y**2)", "0.31**, 0.22*, 0.10**", "a^{**} * b^{**}"])
    def test_passes_asterisks_that_are_not_bold(self, text):
        assert not bold_reported(text)
