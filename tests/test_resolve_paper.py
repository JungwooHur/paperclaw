"""Naming a paper by its acronym or model number.

A reader writes "XYZ논문에서 …" and means exactly one page. The backstop that
files a Q&A retroactively learned to read that; the resolver carried its own
tiering and never did, so the same message resolved in one path and asked
"which paper?" in the other. Both now ask one function.

The evidence is deliberately narrow: the name has to be the token the title
opens with, it has to stand next to the word 논문/paper, and it decides only
when a single page owns it. Everything below is that boundary.
"""
import auto_save_qa as aq
import descent
from in_memory_page import para, text
import notion_api
import resolve_paper


def paper(page_id, title):
    """A paper page as `load_paper_pages` hands it over."""
    return {"id": page_id, "title": title,
            "keywords": aq.extract_title_keywords(title)}


ACRONYM = paper("page-zqnk", "ZQNK: Quivering Widgets For Imaginary Robots")
MODEL_NUMBER = paper("page-qx", "qx2.5: An Invented Model Of Nothing")
UNRELATED = paper("page-other", "Blimp Wrangling With Very Fast Widgets")


def has_text(*page_ids):
    """A stand-in for the page-body check, with no page fetched."""
    return lambda page_id: page_id in page_ids


def every_page(_page_id):
    """Every page carries its translation."""
    return True


class TestNamingEvidence:
    def test_an_acronym_beside_a_korean_particle_names_its_paper(self):
        named = aq.named_paper("ZQNK논문에서 3.2절이 무슨 뜻이야?",
                               [UNRELATED, ACRONYM], every_page)
        assert named["id"] == ACRONYM["id"]

    def test_the_english_word_paper_names_it_too(self):
        named = aq.named_paper("what does the ZQNK paper mean by that?",
                               [UNRELATED, ACRONYM], every_page)
        assert named["id"] == ACRONYM["id"]

    def test_a_lowercase_spelling_of_an_acronym_is_not_the_name(self):
        assert aq.named_paper("zqnk 논문에서 뭐라고 했지?",
                              [UNRELATED, ACRONYM], every_page) is None

    def test_a_model_number_is_named_whatever_its_case(self):
        for text in ("qx2.5 논문 요약해줘", "QX2.5 논문 요약해줘"):
            named = aq.named_paper(text, [UNRELATED, MODEL_NUMBER], every_page)
            assert named["id"] == MODEL_NUMBER["id"]

    def test_a_title_that_merely_contains_the_word_is_not_named_by_it(self):
        assert aq.named_paper("Fast 논문에서 뭐라고 했지?",
                              [UNRELATED], every_page) is None

    def test_a_name_with_no_paper_word_beside_it_names_nothing(self):
        assert aq.named_paper("ZQNK를 어떻게 구현하면 돼?",
                              [UNRELATED, ACRONYM], every_page) is None

    def test_a_message_naming_no_paper_names_nothing(self):
        assert aq.named_paper("그럼 online이야?",
                              [UNRELATED, ACRONYM], every_page) is None


class TestSharedNames:
    def test_a_name_two_pages_with_content_share_decides_nothing(self):
        rival = paper("page-rival", "ZQNK: A Different Paper Entirely")
        assert aq.named_paper("ZQNK논문에서 3.2절이 무슨 뜻이야?",
                              [ACRONYM, rival], every_page) is None

    def test_the_owner_that_carries_the_paper_wins_over_a_stub(self):
        stub = paper("page-stub", "ZQNK: A Different Paper Entirely")
        named = aq.named_paper("ZQNK논문에서 3.2절이 무슨 뜻이야?",
                               [stub, ACRONYM], has_text(ACRONYM["id"]))
        assert named["id"] == ACRONYM["id"]

    def test_two_copies_of_one_page_are_not_an_ambiguity(self):
        copy = paper("page-copy", ACRONYM["title"])
        named = aq.named_paper("ZQNK논문에서 3.2절이 무슨 뜻이야?",
                               [ACRONYM, copy], has_text())
        assert named["id"] in (ACRONYM["id"], copy["id"])

    def test_two_names_of_equal_length_in_one_message_decide_nothing(self):
        other = paper("page-wplm", "WPLM: Yet Another Invented Widget")
        assert aq.named_paper("ZQNK논문이랑 WPLM논문 중에 뭐가 낫나?",
                              [ACRONYM, other], every_page) is None

    def test_the_longer_of_two_names_in_one_message_is_the_specific_one(self):
        named = aq.named_paper("ZQNK논문 말고 qx2.5 논문 얘기야",
                               [ACRONYM, MODEL_NUMBER], every_page)
        assert named["id"] == MODEL_NUMBER["id"]


class TestOneDefinition:
    def test_the_resolver_asks_the_backstop_rather_than_its_own_copy(self):
        assert resolve_paper.aq.named_paper is aq.named_paper
        assert not hasattr(resolve_paper, "named_paper")
        assert not hasattr(resolve_paper, "title_acronym")


def research_db(page, monkeypatch, *rows):
    """The research DB holding a page per `(title, paper url)` row, named by
    `NOTION_RESEARCH_DB`; returns the rows' ids."""
    db = page.send("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": page.page_id},
        "title": [text("Papers")],
        "properties": {"Paper Pages": {"title": {}}, "Paper URL": {"url": {}}}})
    monkeypatch.setenv("NOTION_RESEARCH_DB", db["id"])
    return [notion_api.create_page({"database_id": db["id"]}, {
        "Paper Pages": {"title": [text(title)]},
        "Paper URL": {"url": url}})["id"] for title, url in rows]


ROWS = (("ZQNK: Quivering Widgets For Imaginary Robots",
         "https://arxiv.org/abs/2401.12345"),
        ("Blimp Wrangling With Very Fast Widgets",
         "https://arxiv.org/abs/2501.12345"))


class TestReadingThePages:

    def test_an_arxiv_id_finds_the_page_carrying_it(self, in_memory_page,
                                                    monkeypatch):
        ids = research_db(in_memory_page(), monkeypatch, *ROWS)
        assert resolve_paper.resolve("2401.12345 3.2절이 무슨 뜻이야?") == (
            "CONFIDENT", [{"how": "arxiv", "id": ids[0], "title": ROWS[0][0]}])

    def test_a_page_link_finds_its_page(self, in_memory_page, monkeypatch):
        ids = research_db(in_memory_page(), monkeypatch, *ROWS)
        link = "https://www.notion.so/Blimp-" + ids[1].replace("-", "")
        assert resolve_paper.resolve(f"{link} 여기 3.2절 질문") == (
            "CONFIDENT", [{"how": "url", "id": ids[1].replace("-", ""),
                           "title": ROWS[1][0]}])

    def test_a_page_body_is_read_to_its_end(self, in_memory_page):
        page = in_memory_page([para(text(f"Paragraph {n}."))
                               for n in range(1, 151)])
        assert resolve_paper.fetch_page_plaintext(page.page_id) == " ".join(
            f"paragraph {n}." for n in range(1, 151))

    def test_the_depth_of_the_resolved_page_follows_it(
            self, in_memory_page, monkeypatch, capsys):
        ids = research_db(in_memory_page(), monkeypatch, *ROWS)
        notion_api.append(ids[0], descent.render_blocks({
            "version": 1, "current": "n1", "nodes": [
                {"id": "n0", "parent": None, "status": "passed",
                 "thesis": "이 층의 한 문장", "restatement": "제 말로 쓴 문장."},
                {"id": "n1", "parent": "n0", "status": "frontier",
                 "axis": "mechanism", "label": "그게 실제로 어떻게 되나"}]}))
        monkeypatch.setattr("sys.argv", [
            "resolve_paper.py", "--text", "2401.12345 3.2절이 무슨 뜻이야?"])
        resolve_paper.main()
        assert capsys.readouterr().out.splitlines() == [
            f"CONFIDENT\t{ids[0]}\t{ROWS[0][0]}\tarxiv",
            "DEPTH\tpassed=1\topen=1\tcurrent=n1",
            "  ✓ 이 층의 한 문장",
            "  · mechanism — 그게 실제로 어떻게 되나"]

    def test_a_pasted_passage_finds_the_page_carrying_it(
            self, in_memory_page, monkeypatch):
        ids = research_db(in_memory_page(), monkeypatch, *ROWS)
        passage = ("이 단락은 번역된 본문의 한 대목을 흉내 낸 예시로, 독자가 질문과 "
                   "함께 그대로 붙여 넣는 길이의 문장들로 이루어져 있다. 두 번째 "
                   "문장은 창 두 개가 본문과 겹치도록 길이를 채우는 역할을 하며, "
                   "세 번째 문장도 같은 목적으로 덧붙인 지어낸 문장이다.")
        notion_api.append(ids[1], [para(text("앞 문단.")), para(text(passage))])
        verdict, found = resolve_paper.resolve(f"Blimp 쪽 구절: {passage}")
        assert (verdict, found[0]["how"], found[0]["id"]) == (
            "CONFIDENT", "body", ids[1])

    def test_a_shared_name_goes_to_the_page_carrying_the_paper(
            self, in_memory_page, monkeypatch):
        monkeypatch.setattr(aq, "_TEXT_CACHE", {})
        ids = research_db(in_memory_page(), monkeypatch,
                          ("ZQNK: Quivering Widgets For Imaginary Robots", None),
                          ("ZQNK: A Different Paper Entirely", None))
        notion_api.append(ids[1], [para(text("번역된 본문입니다. " * 150))] * 2)
        verdict, found = resolve_paper.resolve("ZQNK논문에서 3.2절이 무슨 뜻이야?")
        assert (verdict, found[0]["how"], found[0]["id"]) == (
            "CONFIDENT", "name", ids[1])

    def test_every_paper_of_a_long_research_db_is_loaded(
            self, in_memory_page, monkeypatch):
        research_db(in_memory_page(), monkeypatch,
                    *[(f"Invented Paper Number {n}", None) for n in range(150)])
        assert [p["title"] for p in aq.load_paper_pages()] == [
            f"Invented Paper Number {n}" for n in range(150)]
