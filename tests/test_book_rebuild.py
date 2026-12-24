"""The book translator replaces its page with the translation it holds."""
import sys

import pytest

from in_memory_page import nth_append, para, text, texts
import notion_api
import translate_fulltext as tf

SOURCE = "One sentence of the source text. " * 8
PARAGRAPHS = [f"번역된 문단 {n}입니다." for n in range(1, 151)]
BOOK = ["Chapter One"] + PARAGRAPHS


def rebuild(monkeypatch, tmp_path, page_id):
    """Runs the translator with `--apply` on `page_id`, its one chunk's
    translation, `PARAGRAPHS`, already held in the workdir."""
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    (work / "src_00.txt").write_text(SOURCE, encoding="utf-8")
    (work / "tr_00_000.txt").write_text("\n\n".join(PARAGRAPHS),
                                        encoding="utf-8")
    monkeypatch.setattr(tf, "list_sources", lambda notebook: [
        {"id": "source-1", "title": "Chapter One.pdf"}])
    monkeypatch.setattr(sys, "argv", [
        "translate_fulltext.py", "--notebook", "nb", "--page", page_id,
        "--workdir", str(work), "--apply"])
    tf.main()


def test_the_page_holds_the_book_and_nothing_it_held_before(
        monkeypatch, tmp_path, in_memory_page):
    page = in_memory_page([para(text("an older translation"))] * 3)
    rebuild(monkeypatch, tmp_path, page.page_id)
    assert texts(notion_api.children(page.page_id)) == BOOK


@pytest.mark.parametrize("applied", [False, True])
def test_after_an_append_of_unknown_outcome_the_next_run_leaves_each_block_once(
        monkeypatch, tmp_path, in_memory_page, applied):
    page = in_memory_page([para(text("an older translation"))])
    page.fail_when("server_error", nth_append(2), applied=applied)
    with pytest.raises(notion_api.OutcomeUnknown):
        rebuild(monkeypatch, tmp_path, page.page_id)
    held = texts(notion_api.children(page.page_id))
    assert held == BOOK[:100] + (BOOK[100:] if applied else [])
    rebuild(monkeypatch, tmp_path, page.page_id)
    assert texts(notion_api.children(page.page_id)) == BOOK
