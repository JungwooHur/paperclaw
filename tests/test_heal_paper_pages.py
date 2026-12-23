"""The healer reads the papers edited in its window and quiet since."""
import datetime

import pytest

import heal_paper_pages as hp
import in_memory_page as memory
import notion_api

UNKNOWN = "00000000-0000-0000-0000-0000000000ff"


@pytest.fixture
def papers(in_memory_page, monkeypatch):
    """The in-memory page and a database under it, named as the research DB."""
    page = in_memory_page()
    db = page.send("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": page.page_id},
        "title": [memory.text("papers")], "properties": {"Name": {"title": {}}}})
    monkeypatch.setenv("NOTION_RESEARCH_DB", db["id"])
    return page, db["id"]


def edited(db_id, hours_ago, monkeypatch):
    """The id of a new row of `db_id` last edited `hours_ago` hours ago."""
    moment = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(hours=hours_ago))
    with monkeypatch.context() as clock:
        clock.setattr(memory, "_now", lambda: moment)
        return notion_api.create_page({"database_id": db_id},
                                      {"Name": {"title": [memory.text("p")]}})["id"]


class TestTheQuery:

    def test_it_returns_the_quiet_pages_of_the_window_newest_first(
            self, papers, monkeypatch):
        _, db_id = papers
        older = edited(db_id, 2, monkeypatch)
        edited(db_id, 5, monkeypatch)
        quiet = edited(db_id, 1, monkeypatch)
        edited(db_id, 0, monkeypatch)
        assert hp.query_recent_pages(3) == [quiet, older]

    def test_a_server_error_is_sent_again(self, papers, monkeypatch):
        page, db_id = papers
        quiet = edited(db_id, 1, monkeypatch)
        page.fail_next("server_error")
        assert hp.query_recent_pages(3) == [quiet]

    def test_a_query_notion_keeps_failing_is_sent_six_times(
            self, papers, monkeypatch):
        page, _ = papers
        sent, send = [], page.send

        def failing(method, path, body):
            if path.endswith("/query"):
                sent.append(path)
                page.fail_next("server_error")
            return send(method, path, body)

        monkeypatch.setattr(page, "send", failing)
        with pytest.raises(notion_api.Refused):
            hp.query_recent_pages(3)
        assert len(sent) == 6


class TestReadingAPage:

    def test_a_page_notion_cannot_read_is_reported_and_skipped(
            self, in_memory_page, monkeypatch, capsys):
        in_memory_page()
        monkeypatch.setattr(hp, "_skipped_pages", lambda: set())
        hp.heal([UNKNOWN], apply=False)
        out = capsys.readouterr()
        assert f"{UNKNOWN}: page read error Refused: " in out.err
        assert "healed 0/1" in out.out
