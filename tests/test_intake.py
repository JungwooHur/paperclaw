"""Intake adds a paper to the research database once, and its duplicate
healer archives the copies a second create left."""
import io
import itertools
import json
import sys

import pytest

import collect_papers as cp
import in_memory_page as memory
import notion_api

ARXIV_URL = "https://arxiv.org/abs/2401.12345"
TITLE = "An Invented Study Of Widget Calibration"
PAPER = {"title": TITLE, "paper_url": ARXIV_URL, "authors": ["A. Author"],
         "year": 2024}
ORDER = [{"timestamp": "created_time", "direction": "ascending"}]
PROPERTIES = {"Paper Pages": {"title": {}}, "Paper URL": {"url": {}},
              "Authors": {"rich_text": {}}, "Year": {"number": {}},
              "분야": {"multi_select": {}}, "연구실, 기관 소속": {"multi_select": {}},
              "Journal, Conference": {"select": {}}}
TEXT = "번역된 본문 문장이 이어집니다. " * 40


@pytest.fixture
def papers(in_memory_page, monkeypatch, tmp_path):
    """The in-memory page, a research database under it named as intake's,
    and a fresh process's session."""
    page = in_memory_page()
    db = page.send("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": page.page_id},
        "title": [memory.text("papers")], "properties": PROPERTIES})
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"researcherLabMap": {}}))
    monkeypatch.setattr(cp, "NOTION_DB", db["id"])
    monkeypatch.setattr(cp, "CONFIG_PATH", str(config))
    monkeypatch.setattr(cp, "_ADDED_THIS_SESSION", set())
    page.db_id = db["id"]
    return page


def row(papers, title, url=None, children=()):
    """The id of a new row of the research database."""
    return notion_api.create_page(
        {"database_id": papers.db_id},
        {"Paper Pages": {"title": [memory.text(title)]},
         "Paper URL": {"url": url}}, list(children))["id"]


def rows(papers):
    """(title, URL) of every row the database holds, oldest first."""
    return [("".join(t["plain_text"]
                     for t in r["properties"]["Paper Pages"]["title"]),
             r["properties"]["Paper URL"]["url"])
            for r in notion_api.query(papers.db_id, ORDER)]


def outputs(monkeypatch, capsys, *argv, stdin=""):
    """(exit code, stdout, stderr) of the script run with `argv` and
    `stdin`."""
    monkeypatch.setattr(sys, "argv", ["collect_papers.py", *argv])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    try:
        cp.main()
        code = 0
    except SystemExit as exit_:
        code = exit_.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run(monkeypatch, capsys, *argv, stdin=""):
    """(exit code, stdout) of the script run with `argv` and `stdin`."""
    return outputs(monkeypatch, capsys, *argv, stdin=stdin)[:2]


def add(monkeypatch, capsys, paper=PAPER):
    return run(monkeypatch, capsys, "--add-paper", "--areas", "Robotics",
               "--labs", "A Lab", stdin=json.dumps(paper))


def queries(method, path):
    return path.endswith("/query")


def creates(method, path):
    return (method, path) == ("POST", "/pages")


class TestAddingAPaper:

    def test_a_new_paper_gets_one_page_with_its_properties(
            self, papers, monkeypatch, capsys):
        code, out = add(monkeypatch, capsys)
        assert (code, out.split()[0]) == (0, "ADDED")
        assert rows(papers) == [(TITLE, ARXIV_URL)]

    def test_a_paper_whose_arxiv_id_is_in_a_row_is_skipped(
            self, papers, monkeypatch, capsys):
        held = row(papers, "Another Title Entirely",
                   "https://arxiv.org/pdf/2401.12345v2")
        assert add(monkeypatch, capsys) == (
            0, f"SKIPPED already-in-notion {held}\n")
        assert len(rows(papers)) == 1

    def test_a_paper_whose_title_is_a_row_s_is_skipped(
            self, papers, monkeypatch, capsys):
        held = row(papers, TITLE.upper())
        paper = dict(PAPER, paper_url="https://doi.org/10.0000/invented")
        assert add(monkeypatch, capsys, paper) == (
            0, f"SKIPPED already-in-notion {held}\n")
        assert len(rows(papers)) == 1

    def test_of_two_rows_with_its_arxiv_id_the_newer_is_named(
            self, papers, monkeypatch, capsys):
        row(papers, TITLE, ARXIV_URL)
        newer = row(papers, "Another Title Entirely", ARXIV_URL)
        assert add(monkeypatch, capsys) == (
            0, f"SKIPPED already-in-notion {newer}\n")

    def test_of_two_rows_with_its_title_the_newer_is_named(
            self, papers, monkeypatch, capsys):
        row(papers, TITLE)
        newer = row(papers, TITLE.lower())
        paper = dict(PAPER, paper_url="https://doi.org/10.0000/invented")
        assert add(monkeypatch, capsys, paper) == (
            0, f"SKIPPED already-in-notion {newer}\n")

    @pytest.mark.parametrize("kind", ["rate_limit", "server_error", "dropped"])
    def test_a_lookup_survives_a_transient_failure(
            self, papers, monkeypatch, capsys, kind):
        held = row(papers, TITLE, ARXIV_URL)
        papers.fail_when(kind, queries)
        assert add(monkeypatch, capsys) == (
            0, f"SKIPPED already-in-notion {held}\n")

    def test_a_lost_create_is_not_sent_again_and_the_next_run_finds_the_page(
            self, papers, monkeypatch, capsys):
        papers.fail_when("server_error", creates, applied=True)
        code, out = add(monkeypatch, capsys)
        assert (code, out.split()[:2]) == (1, ["ERROR", "notion-call"])
        assert rows(papers) == [(TITLE, ARXIV_URL)]
        monkeypatch.setattr(cp, "_ADDED_THIS_SESSION", set())
        landed = notion_api.query(papers.db_id, ORDER)[0]["id"]
        assert add(monkeypatch, capsys) == (
            0, f"SKIPPED already-in-notion {landed}\n")
        assert rows(papers) == [(TITLE, ARXIV_URL)]


class TestTheStatus:

    def test_a_paper_with_no_row_is_missing(self, papers, monkeypatch, capsys):
        assert run(monkeypatch, capsys, "--status", ARXIV_URL) == (
            0, "MISSING\n")

    def test_a_row_with_an_empty_page_is_unprocessed(
            self, papers, monkeypatch, capsys):
        held = row(papers, TITLE, ARXIV_URL)
        assert run(monkeypatch, capsys, "--status", ARXIV_URL) == (
            0, f"UNPROCESSED {held.replace('-', '')}\n")


class TestTheDuplicateHealer:

    def pair(self, papers, keeper_url=ARXIV_URL):
        """(keeper, stub): a row holding text and an empty one, one paper."""
        keeper = row(papers, TITLE, keeper_url,
                     [memory.para(memory.text(TEXT))])
        return keeper, row(papers, TITLE, ARXIV_URL)

    def test_a_stub_beside_the_page_holding_the_text_is_archived(
            self, papers, monkeypatch, capsys):
        keeper, stub = self.pair(papers)
        code, out = run(monkeypatch, capsys, "--dedupe")
        assert code == 0
        assert f"ARCHIVE dup={stub} keep={keeper}" in out
        assert out.endswith("done: 1 duplicate group(s), 1 page(s) archived\n")
        assert notion_api.page(stub)["archived"]
        assert [r["id"] for r in notion_api.query(papers.db_id, ORDER)] == [
            keeper]

    def test_a_stub_that_gains_text_before_its_archive_is_kept(
            self, papers, monkeypatch, capsys):
        keeper, stub = self.pair(papers)
        reads = itertools.count()
        papers.meanwhile(
            lambda method, path: path.startswith(
                f"/blocks/{stub}/children") and next(reads) == 1,
            lambda: notion_api.append(
                stub, [memory.para(memory.text(TEXT * 2))]))
        code, out = run(monkeypatch, capsys, "--dedupe")
        assert f"KEEP-RICHER dup={stub} keep={keeper}" in out
        assert not notion_api.page(stub)["archived"]

    def test_a_dry_run_archives_nothing(self, papers, monkeypatch, capsys):
        keeper, stub = self.pair(papers)
        code, out = run(monkeypatch, capsys, "--dedupe", "--dry-run")
        assert f"WOULD-ARCHIVE dup={stub} keep={keeper}" in out
        assert len(rows(papers)) == 2

    def test_the_keeper_takes_the_url_it_lacks(
            self, papers, monkeypatch, capsys):
        keeper, stub = self.pair(papers, keeper_url=None)
        run(monkeypatch, capsys, "--dedupe")
        assert rows(papers) == [(TITLE, ARXIV_URL)]
        assert notion_api.page(stub)["archived"]

    def test_a_group_that_cannot_be_read_is_reported_and_the_next_is_healed(
            self, papers, monkeypatch, capsys):
        keeper, stub = self.pair(papers)
        other = "https://arxiv.org/abs/2501.12345"
        row(papers, "Another Invented Study", other,
            [memory.para(memory.text(TEXT))])
        other_stub = row(papers, "Another Invented Study", other)
        for _ in range(notion_api.MAX_SENDS):
            papers.fail_when("server_error", lambda method, path: (
                path.startswith(f"/blocks/{stub}/children")))
        code, _, err = outputs(monkeypatch, capsys, "--dedupe")
        assert code != 0
        assert "arxiv:2401.12345" in err and "503" in err
        assert notion_api.page(other_stub)["archived"]
        assert not any(notion_api.page(p)["archived"] for p in (keeper, stub))

    def test_when_the_integration_cannot_be_identified_nothing_is_archived(
            self, papers, monkeypatch, capsys):
        keeper, stub = self.pair(papers)
        for _ in range(notion_api.MAX_SENDS):
            papers.fail_when("server_error",
                             lambda method, path: path == "/users/me")
        code, out = run(monkeypatch, capsys, "--dedupe")
        assert f"KEEP-HUMAN dup={stub} keep={keeper}" in out
        assert len(rows(papers)) == 2
