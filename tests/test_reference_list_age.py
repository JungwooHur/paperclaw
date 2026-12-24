"""An old DB row translated today is a new paper.

The healer places a reference list only on pages built in the last week, and it
dated a page by the page's own `created_time`. But a row in the research DB is
often a reading-list entry added months before the paper is sent, and the paper
is translated into that row. Such a page is a week-old translation on a
months-old page, so it was skipped; it had never been cleared (an empty page has
nothing to clear), so the clear-record exception did not cover it either.

The translation is dated by the headings and paragraphs this integration wrote
and no person has edited since. The owner's own blocks say nothing about when
the paper was translated, in either direction.
"""
import datetime

import pytest

import collect_papers as cp
import link_references as lr
from in_memory_page import BOT_ID
import notion_api

BOT = {"object": "user", "id": BOT_ID}
PERSON = {"object": "user", "id": "person-1"}
NOW = datetime.datetime.now(datetime.timezone.utc)


def stamp(days_ago):
    """A Notion timestamp `days_ago` days back."""
    when = NOW - datetime.timedelta(days=days_ago)
    return when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def heading(bid, days_ago, who=BOT, edited_by=None, kind="heading_1"):
    text = f"{bid} Section (섹션)"
    return {"id": bid, "type": kind, "created_time": stamp(days_ago),
            kind: {"rich_text": [{"type": "text", "text": {"content": text},
                                  "plain_text": text}]},
            "created_by": who, "last_edited_by": edited_by or who}


def paragraph(bid, days_ago, who=BOT):
    return {"id": bid, "type": "paragraph", "created_time": stamp(days_ago),
            "paragraph": {"rich_text": []},
            "created_by": who, "last_edited_by": who}


def callout(bid, days_ago, who=BOT):
    """A saved Q&A, which this integration also writes."""
    return {"id": bid, "type": "callout", "created_time": stamp(days_ago),
            "callout": {"rich_text": []},
            "created_by": who, "last_edited_by": who}


OLD_ROW = stamp(229)


class Heal:
    """Run `heal_references` on a page held in memory with the given blocks.

    With `blocks` None no page is held: the run reads `abc-123`, which is
    refused if read at all.
    """

    def __init__(self, monkeypatch, tmp_path, in_memory_page, blocks=None,
                 cleared=False):
        self.linked = None
        self.page = in_memory_page(blocks or [])
        self.page_id = "abc-123" if blocks is None else self.page.page_id
        monkeypatch.setattr(cp, "CLEARED_DIR", str(tmp_path))
        if cleared:
            (tmp_path / "abc123-1700000000.json").write_text("{}")

        def link(pid, apply=False, blocks=None):
            self.linked = {"blocks": blocks}
            return {"linked": pid}
        monkeypatch.setattr(lr, "link_page", link)

    def run(self, created_time):
        return lr.heal_references(self.page_id, created_time=created_time)


class TestAnOldRowTranslatedNow:

    def test_it_gets_its_list(
            self, monkeypatch, tmp_path, in_memory_page):
        blocks = [heading("h1", 0), paragraph("p1", 0), heading("h2", 0)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        assert heal.run(OLD_ROW) == {"linked": heal.page_id}

    def test_the_blocks_it_read_are_handed_on(self, monkeypatch, tmp_path,
                                              in_memory_page):
        # The healer visits every recently edited page every cycle, so dating the
        # translation must not cost a second read of the page.
        heal = Heal(monkeypatch, tmp_path, in_memory_page, [heading("h1", 1)])
        heal.run(OLD_ROW)
        assert heal.linked["blocks"] == notion_api.children(heal.page_id)

    def test_an_old_heading_of_the_owners_does_not_make_it_look_old(
            self, monkeypatch, tmp_path, in_memory_page):
        # The row the owner annotated months ago, then the paper translated below.
        blocks = [heading("note", 229, who=PERSON), heading("h1", 0)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        assert heal.run(OLD_ROW) == {"linked": heal.page_id}

    def test_an_older_saved_answer_does_not_date_it(
            self, monkeypatch, tmp_path, in_memory_page):
        # A question was answered on the row weeks before the paper was sent.
        blocks = [callout("qa", 19), heading("h1", 0), paragraph("p1", 0)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        assert heal.run(OLD_ROW) == {"linked": heal.page_id}

    def test_the_window_still_applies_to_the_translation(
            self, monkeypatch, tmp_path, in_memory_page):
        blocks = [heading("h1", lr.HEAL_MAX_AGE_DAYS + 2)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        assert "skipped" in heal.run(OLD_ROW)


class TestAnOldTranslationStaysSkipped:

    def test_a_fresh_heading_of_the_owners_does_not_make_it_look_new(
            self, monkeypatch, tmp_path, in_memory_page):
        blocks = [heading("h1", 200), paragraph("p1", 200), heading("h2", 200),
                  heading("mine", 0, who=PERSON)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        rep = heal.run(OLD_ROW)
        assert "skipped" in rep and heal.linked is None

    def test_a_heading_a_person_edited_is_theirs(
            self, monkeypatch, tmp_path, in_memory_page):
        # Written by the integration, then retitled by the owner today: its
        # created_time is the integration's, but the block now reads as theirs.
        blocks = [heading("h1", 200), heading("h2", 0, edited_by=PERSON)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        assert "skipped" in heal.run(OLD_ROW)

    def test_the_earliest_heading_dates_it(
            self, monkeypatch, tmp_path, in_memory_page):
        # The healers add headings of their own to an old page (a split heading,
        # a promoted title); the newest one is not when the paper arrived.
        blocks = [heading("h1", 200), heading("split", 0)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        assert "skipped" in heal.run(OLD_ROW)

    def test_promoted_titles_do_not_make_it_look_new(
            self, monkeypatch, tmp_path, in_memory_page):
        # Every title was a paragraph and the healer promoted them all today: each
        # heading is a new block, and only the paragraphs keep the old date.
        blocks = [heading("t1", 0), paragraph("p1", 200), heading("t2", 0),
                  paragraph("p2", 200)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        rep = heal.run(OLD_ROW)
        assert "skipped" in rep and heal.linked is None

    def test_a_paragraph_a_person_edited_does_not_date_it(
            self, monkeypatch, tmp_path, in_memory_page):
        # The owner rewrote an old paragraph of ours; it no longer reads as ours,
        # so the fresh translation around it is not made to look old.
        edited = paragraph("p0", 200)
        edited["last_edited_by"] = PERSON
        blocks = [edited, heading("h1", 0), paragraph("p1", 0)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        assert heal.run(OLD_ROW) == {"linked": heal.page_id}

    def test_no_heading_of_ours_means_skip(
            self, monkeypatch, tmp_path, in_memory_page):
        blocks = [heading("mine", 0, who=PERSON), paragraph("p1", 0)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        assert "skipped" in heal.run(OLD_ROW)

    def test_an_unknown_integration_id_means_skip(
            self, monkeypatch, tmp_path, in_memory_page):
        blocks = [heading("h1", 0)]
        heal = Heal(monkeypatch, tmp_path, in_memory_page, blocks)
        for _ in range(notion_api.MAX_SENDS):
            heal.page.fail_when("server_error",
                                lambda method, path: path == "/users/me")
        assert "skipped" in heal.run(OLD_ROW)


class TestWhatDidNotChange:

    def test_a_new_page_is_healed_without_reading_its_blocks(
            self, monkeypatch, tmp_path, in_memory_page):
        heal = Heal(monkeypatch, tmp_path, in_memory_page)
        assert heal.run(stamp(1)) == {"linked": "abc-123"}
        assert heal.linked["blocks"] is None

    def test_a_cleared_page_is_healed_without_reading_its_blocks(
            self, monkeypatch, tmp_path, in_memory_page):
        heal = Heal(monkeypatch, tmp_path, in_memory_page, cleared=True)
        assert heal.run(OLD_ROW) == {"linked": "abc-123"}


class TestLinkPageTakesTheBlocks:

    def test_given_blocks_are_not_fetched_again(self, in_memory_page):
        # No page `p` is held, so a read of it is refused; no body yet, so it
        # defers before any source is read.
        in_memory_page()
        assert lr.link_page("p", apply=False, blocks=[heading("h1", 0)])["deferred"]


class TestAFailedReadOfThePage:

    def test_it_fails_the_run_instead_of_passing_the_age_gate(
            self, monkeypatch, tmp_path, in_memory_page):
        heal = Heal(monkeypatch, tmp_path, in_memory_page, [heading("h1", 200)])
        heal.page.fail_when("conflict",
                            lambda method, path: path.startswith("/pages/"))
        with pytest.raises(notion_api.Refused):
            heal.run(None)
        assert heal.linked is None
