"""What the repairs the audit's findings drive leave on the page.

Each reads the block a finding names. A block whose type changes is replaced by
blocks inserted after it, and then archived; any other is updated in place.
"""
import pytest

import heal_verify as hv
from in_memory_page import para, plain, text
import notion_api

BODY = ("Performance는 다른 두 요인에 의해 병목이 발생하지 않을 때 세 가지 scale "
        "factors N, D, C 각각에 대해 power-law 관계를 가지며, 이는 6자리 이상의 "
        "크기에 걸쳐 뚜렷한 곡률 없이 이어집니다. 우리는 이 경향이 계속될지에 대한 "
        "징후를 아직 관측하지 못했습니다.")


def written(kind, content):
    return {"type": kind, kind: {"rich_text": [text(content)]}}


def left(page):
    """Each block on the page as its type and text."""
    return [(b["type"], plain(b)) for b in notion_api.children(page.page_id)]


def finding(kind, page, n):
    """A finding of `kind` naming the page's `n`th block."""
    return [{"type": kind,
             "block_ids": [notion_api.children(page.page_id)[n]["id"]]}]


class TestEachRepair:

    def test_a_paragraph_title_becomes_a_heading_in_its_place(
            self, in_memory_page):
        page = in_memory_page([para(text("앞 문단.")),
                               para(text("7 Conclusion (7 결론)")),
                               para(text("결론 본문."))])
        findings = finding("HEADINGS_AS_PARAGRAPHS", page, 1)
        assert hv.promote_paragraph_headings(page.page_id, findings, True) == 1
        assert left(page) == [("paragraph", "앞 문단."),
                              ("heading_1", "7 Conclusion (7 결론)"),
                              ("paragraph", "결론 본문.")]

    def test_a_bloated_heading_splits_into_its_title_and_paragraph(
            self, in_memory_page):
        page = in_memory_page([
            written("heading_3", "Smooth power laws: " + BODY),
            para(text("다음 문단."))])
        findings = finding("HEADING_BLOAT", page, 0)
        assert hv.split_bloated_headings(page.page_id, findings, True) == 1
        assert left(page) == [("heading_3", "Smooth power laws:"),
                              ("paragraph", BODY), ("paragraph", "다음 문단.")]

    def test_a_list_item_loses_its_leftover_marker(self, in_memory_page):
        page = in_memory_page([written("bulleted_list_item", "• L – 손실")])
        findings = finding("LIST_MARKER", page, 0)
        assert hv.strip_list_markers(page.page_id, findings, True) == 1
        assert left(page) == [("bulleted_list_item", "L – 손실")]

    def test_leftover_emphasis_becomes_an_italic_span(self, in_memory_page):
        page = in_memory_page([para(text("이것은 *중요한* 부분입니다"))])
        findings = finding("EMPHASIS_MARKER", page, 0)
        assert hv.apply_emphasis(page.page_id, findings, True) == 1
        block, = notion_api.children(page.page_id)
        assert plain(block) == "이것은 중요한 부분입니다"
        assert [s["plain_text"] for s in block["paragraph"]["rich_text"]
                if s["annotations"]["italic"]] == ["중요한"]


@pytest.mark.parametrize("applied", [False, True])
@pytest.mark.parametrize("repair, kind, seeded", [
    (hv.promote_paragraph_headings, "HEADINGS_AS_PARAGRAPHS",
     para(text("7 Conclusion (7 결론)"))),
    (hv.split_bloated_headings, "HEADING_BLOAT",
     written("heading_3", "Smooth power laws: " + BODY))])
def test_a_failed_insert_archives_nothing(in_memory_page, repair, kind, seeded,
                                          applied):
    page = in_memory_page([seeded])
    findings = finding(kind, page, 0)
    page.fail_next_append("dropped", applied=applied)
    with pytest.raises(notion_api.OutcomeUnknown):
        repair(page.page_id, findings, True)
    assert findings[0]["block_ids"][0] in [
        b["id"] for b in notion_api.children(page.page_id)]


@pytest.mark.parametrize("applied", [True, False])
@pytest.mark.parametrize("repair, kind, seeded, replaced", [
    (hv.promote_paragraph_headings, "HEADINGS_AS_PARAGRAPHS",
     para(text("7 Conclusion (7 결론)")),
     [("heading_1", "7 Conclusion (7 결론)")]),
    (hv.split_bloated_headings, "HEADING_BLOAT",
     written("heading_3", "Smooth power laws: " + BODY),
     [("heading_3", "Smooth power laws:"), ("paragraph", BODY)])])
def test_the_pass_after_a_lost_insert_leaves_the_new_blocks_once(
        in_memory_page, repair, kind, seeded, replaced, applied):
    page = in_memory_page([para(text("앞 문단.")), seeded,
                           para(text("다음 문단."))])
    findings = finding(kind, page, 1)
    page.fail_next_append("dropped", applied=applied)
    with pytest.raises(notion_api.OutcomeUnknown):
        repair(page.page_id, findings, True)
    assert repair(page.page_id, findings, True) == 1
    assert left(page) == ([("paragraph", "앞 문단.")] + replaced
                          + [("paragraph", "다음 문단.")])


@pytest.mark.parametrize("repair, kind, seeded", [
    (hv.promote_paragraph_headings, "HEADINGS_AS_PARAGRAPHS",
     para(text("7 Conclusion (7 결론)"))),
    (hv.split_bloated_headings, "HEADING_BLOAT",
     written("heading_3", "Smooth power laws: " + BODY)),
    (hv.strip_list_markers, "LIST_MARKER",
     written("bulleted_list_item", "• L – 손실")),
    (hv.apply_emphasis, "EMPHASIS_MARKER",
     para(text("이것은 *중요한* 부분입니다")))])
def test_a_dry_run_counts_the_repair_and_leaves_the_page(
        in_memory_page, repair, kind, seeded):
    page = in_memory_page([seeded])
    before = left(page)
    assert repair(page.page_id, finding(kind, page, 0), False) == 1
    assert left(page) == before
