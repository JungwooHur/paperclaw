"""The in-memory page: Notion's operations over blocks held in memory."""
import pytest

import notion_api
from in_memory_page import nth_append, para, plain, text, texts


def stored(answer):
    """`answer` less the `request_id` each answer carries."""
    return {k: v for k, v in answer.items() if k != "request_id"}


# A letter outside the BMP: two UTF-16 code units.
WIDE = "\U0001d465"


def inline(expression):
    return {"type": "equation", "equation": {"expression": expression}}


def toggle(label, children):
    return {"type": "toggle", "toggle": {"rich_text": [text(label)],
                                         "children": children}}


class TestReadingAndWriting:

    def test_seeded_blocks_are_read_back_in_order(self, in_memory_page):
        page = in_memory_page([para(text("one")), para(text("two"))])
        assert texts(notion_api.children(page.page_id)) == ["one", "two"]

    def test_a_written_block_is_read_back_in_notion_s_form(self, in_memory_page):
        page = in_memory_page()
        made, = notion_api.append(page.page_id, [para(text("hi", bold=True))])
        read, = notion_api.children(page.page_id)
        assert read == made
        assert read["object"] == "block"
        assert read["parent"] == {"type": "page_id", "page_id": page.page_id}
        assert (read["has_children"], read["archived"]) == (False, False)
        assert read["paragraph"] == {"color": "default", "icon": None,
                                     "rich_text": [{
            "type": "text", "text": {"content": "hi", "link": None},
            "annotations": {"bold": True, "italic": False, "strikethrough": False,
                            "underline": False, "code": False, "color": "default"},
            "plain_text": "hi", "href": None}]}

    def test_an_inline_equation_reads_back_with_its_expression_as_text(
            self, in_memory_page):
        page = in_memory_page()
        eq = {"type": "equation", "equation": {"expression": r"x^2"}}
        notion_api.append(page.page_id, [para(text("so "), eq)])
        assert texts(notion_api.children(page.page_id)) == [r"so x^2"]

    def test_each_new_block_gets_its_own_id(self, in_memory_page):
        page = in_memory_page([para(text("seed"))])
        made = notion_api.append(page.page_id, [para(text("a")), para(text("b"))])
        ids = [b["id"] for b in notion_api.children(page.page_id)]
        assert len(set(ids + [page.page_id])) == 4
        assert [b["id"] for b in made] == ids[1:]

    def test_nested_children_are_kept_under_their_parent(self, in_memory_page):
        page = in_memory_page()
        made, = notion_api.append(page.page_id, [toggle("q", [
            para(text("inner"), children=[para(text("deepest"))])])])
        assert made["has_children"]
        inner, = notion_api.children(made["id"])
        assert inner["parent"] == {"type": "block_id", "block_id": made["id"]}
        assert texts(notion_api.children(inner["id"])) == ["deepest"]

    def test_an_append_after_a_child_lands_right_after_it(self, in_memory_page):
        page = in_memory_page([para(text("a")), para(text("c"))])
        first, _ = notion_api.children(page.page_id)
        notion_api.append(page.page_id, [para(text("b1")), para(text("b2"))],
                          after=first["id"])
        assert texts(notion_api.children(page.page_id)) == ["a", "b1", "b2", "c"]

    def test_an_append_after_a_child_answers_the_new_blocks_then_the_rest(
            self, in_memory_page):
        page = in_memory_page([para(text(c)) for c in "abcd"])
        first = notion_api.children(page.page_id)[0]
        answer = page.send("PATCH", f"/blocks/{page.page_id}/children", {
            "children": [para(text("n1")), para(text("n2"))],
            "after": first["id"]})
        assert texts(answer["results"]) == ["n1", "n2", "b", "c", "d"]
        assert answer["has_more"] is False

    def test_an_append_at_the_end_answers_only_the_new_blocks(
            self, in_memory_page):
        page = in_memory_page([para(text("a"))])
        answer = page.send("PATCH", f"/blocks/{page.page_id}/children",
                           {"children": [para(text("n1"))]})
        assert texts(answer["results"]) == ["n1"]

    def test_more_than_a_hundred_children_land_in_order(self, in_memory_page):
        page = in_memory_page([para(text("head")), para(text("tail"))])
        head, _ = notion_api.children(page.page_id)
        notion_api.append(page.page_id, [para(text(str(i))) for i in range(150)],
                          after=head["id"])
        assert texts(notion_api.children(page.page_id)) == (
            ["head"] + [str(i) for i in range(150)] + ["tail"])

    def test_an_updated_block_reads_back_changed(self, in_memory_page):
        page = in_memory_page([para(text("old"))])
        blk, = notion_api.children(page.page_id)
        notion_api.update_block(blk["id"], {"paragraph": {"rich_text": [text("new")]}})
        assert plain(notion_api.block(blk["id"])) == "new"

    @pytest.mark.parametrize("remove", [notion_api.archive_block,
                                        notion_api.delete_block])
    def test_a_removed_block_leaves_the_listing(self, in_memory_page, remove):
        page = in_memory_page([para(text("a")), para(text("b"))])
        a, _ = notion_api.children(page.page_id)
        remove(a["id"])
        assert texts(notion_api.children(page.page_id)) == ["b"]
        assert notion_api.block(a["id"])["archived"]

    def test_an_unknown_block_is_refused_as_not_found(self, in_memory_page):
        in_memory_page()
        with pytest.raises(notion_api.Refused) as err:
            notion_api.block("00000000-0000-0000-0000-00000000ffff")
        assert (err.value.status, err.value.code) == (404, "object_not_found")


def held(kind, block_id, content, children=None):
    """A block as Notion reads it, with its nested children inside `content`."""
    content = dict(content)
    if children is not None:
        content["children"] = children
    return {"object": "block", "type": kind, "id": block_id, kind: content}


BOOKMARK = {"caption": [], "url": "https://example.com/"}
HOSTED = {"caption": [], "type": "file", "file": {
    "url": "https://files.example/a.png",
    "expiry_time": "2026-01-01T00:00:00.000Z"}}
TABLE = {"table_width": 1, "has_column_header": False,
         "has_row_header": False}


class TestHoldingWhatNotionReads:

    def test_a_block_given_with_its_id_reads_back_whatever_its_kind(
            self, in_memory_page):
        page = in_memory_page([held("bookmark", "mark", BOOKMARK),
                               held("image", "hosted", HOSTED)])
        read = notion_api.children(page.page_id)
        assert [(b["id"], b["type"], b[b["type"]]) for b in read] == [
            ("mark", "bookmark", BOOKMARK), ("hosted", "image", HOSTED)]
        assert read[0]["parent"] == {"type": "page_id", "page_id": page.page_id}
        assert (read[0]["has_children"], read[0]["archived"]) == (False, False)

    def test_its_nested_children_are_read_under_it(self, in_memory_page):
        row = held("table_row", "row", {"cells": [[text("cell")]]})
        page = in_memory_page([held("column_list", "cols", {}, [
            held("column", "left", {}, [para(text("in the left column"))]),
            held("column", "right", {}, [held("table", "tbl", TABLE, [row])]),
        ])])
        cols, = notion_api.children(page.page_id)
        assert (cols["has_children"], cols["column_list"]) == (True, {})
        assert [c["id"] for c in notion_api.children("cols")] == [
            "left", "right"]
        assert texts(notion_api.children("left")) == ["in the left column"]
        table, = notion_api.children("right")
        assert (table["id"], table["table"]) == ("tbl", TABLE)
        cells, = notion_api.children("tbl")
        assert (cells["parent"], cells["table_row"]) == (
            {"type": "block_id", "block_id": "tbl"},
            {"cells": [[text("cell")]]})

    def test_a_held_block_is_archived_as_any_block(self, in_memory_page):
        page = in_memory_page([held("bookmark", "mark", BOOKMARK),
                               para(text("kept"))])
        notion_api.archive_block("mark")
        assert texts(notion_api.children(page.page_id)) == ["kept"]
        assert notion_api.block("mark")["archived"]

    def test_two_blocks_given_one_id_are_an_error(self, in_memory_page):
        with pytest.raises(ValueError, match="mark"):
            in_memory_page([held("bookmark", "mark", BOOKMARK),
                            held("bookmark", "mark", BOOKMARK)])

    def test_the_page_s_properties_read_back_whatever_their_types(
            self, in_memory_page):
        properties = {
            "Name": {"id": "title", "type": "title", "title": []},
            "Venue": {"id": "v", "type": "select", "select": {
                "id": "o", "name": "a venue", "color": "blue"}},
            "Added": {"id": "d", "type": "date", "date": {
                "start": "2026-01-01", "end": None, "time_zone": None}}}
        page = in_memory_page(properties=properties)
        assert notion_api.page(page.page_id)["properties"] == properties

    def test_a_write_to_a_kind_of_block_the_fixture_lacks_is_not_answered(
            self, in_memory_page):
        in_memory_page([held("bookmark", "mark", BOOKMARK)])
        with pytest.raises(NotImplementedError):
            notion_api.update_block("mark", {"bookmark": {
                "url": "https://example.org/"}})
        assert notion_api.block("mark")["bookmark"] == BOOKMARK

    def test_a_write_to_a_type_of_property_the_fixture_lacks_is_not_answered(
            self, in_memory_page):
        page = in_memory_page(properties={
            "Name": {"id": "title", "type": "title", "title": []},
            "Added": {"id": "d", "type": "date", "date": None}})
        with pytest.raises(NotImplementedError):
            notion_api.update_page(page.page_id, {"Added": {"date": {
                "start": "2026-01-02"}}})
        assert notion_api.page(page.page_id)["properties"]["Added"]["date"] is (
            None)


def undashed(object_id):
    return object_id.replace("-", "")


class TestIdsWithOrWithoutDashes:

    def test_a_path_names_a_block_or_page_either_way(self, in_memory_page):
        page = in_memory_page([para(text("a")), para(text("b"))])
        a, _ = notion_api.children(undashed(page.page_id))
        assert notion_api.block(undashed(a["id"]))["id"] == a["id"]
        assert notion_api.page(undashed(page.page_id))["id"] == page.page_id
        notion_api.archive_block(undashed(a["id"]))
        assert texts(notion_api.children(page.page_id)) == ["b"]

    def test_a_body_names_a_parent_or_sibling_either_way(self, in_memory_page):
        page = in_memory_page([para(text("a")), para(text("c"))])
        a, _ = notion_api.children(page.page_id)
        notion_api.append(page.page_id, [para(text("b"))],
                          after=undashed(a["id"]))
        assert texts(notion_api.children(page.page_id)) == ["a", "b", "c"]
        child = notion_api.create_page({"page_id": undashed(page.page_id)},
                                       {"title": [text("probe")]})
        assert child["parent"] == {"type": "page_id", "page_id": page.page_id}

    def test_a_held_block_s_id_reads_back_with_dashes(self, in_memory_page):
        given = "0000000000004000800000000000beef"
        in_memory_page([held("bookmark", given, BOOKMARK)])
        dashed = "00000000-0000-4000-8000-00000000beef"
        assert notion_api.block(given)["id"] == dashed


class TestMergingSpans:

    def test_adjacent_plain_spans_read_back_as_one(self, in_memory_page):
        page = in_memory_page()
        made, = notion_api.append(page.page_id, [para(*[text("ab")] * 100)])
        read, = notion_api.children(page.page_id)
        for block in (made, read):
            span, = block["paragraph"]["rich_text"]
            assert (span["text"]["content"], span["plain_text"]) == (
                "ab" * 100, "ab" * 100)

    def test_adjacent_spans_with_the_same_annotations_merge(
            self, in_memory_page):
        page = in_memory_page()
        notion_api.append(page.page_id, [para(text("a", bold=True),
                                              text("b", bold=True))])
        read, = notion_api.children(page.page_id)
        span, = read["paragraph"]["rich_text"]
        assert (span["plain_text"], span["annotations"]["bold"]) == ("ab", True)


    def test_neighbouring_spans_join_past_two_thousand_characters(
            self, in_memory_page):
        page = in_memory_page()
        notion_api.append(page.page_id, [para(text("x" * 1500),
                                              text("y" * 1500))])
        read, = notion_api.children(page.page_id)
        span, = read["paragraph"]["rich_text"]
        assert span["plain_text"] == "x" * 1500 + "y" * 1500


class TestListings:

    def test_a_listing_comes_in_pages_of_the_size_asked_for(self, in_memory_page):
        page = in_memory_page([para(text(str(i))) for i in range(5)])
        path = f"/blocks/{page.page_id}/children?page_size=2"
        first = page.send("GET", path, None)
        assert (len(first["results"]), first["has_more"]) == (2, True)
        rest = page.send("GET", f"{path}&start_cursor={first['next_cursor']}", None)
        assert texts(rest["results"]) == ["2", "3"]

    def test_the_last_page_says_there_is_no_more(self, in_memory_page):
        page = in_memory_page([para(text("only"))])
        last = page.send("GET", f"/blocks/{page.page_id}/children?page_size=100",
                         None)
        assert (last["has_more"], last["next_cursor"]) == (False, None)


class TestPagesAndDatabases:

    def test_a_created_child_page_is_readable_and_listed(self, in_memory_page):
        page = in_memory_page()
        child = notion_api.create_page({"page_id": page.page_id},
                                       {"title": [text("probe")]}, [para(text("x"))])
        assert notion_api.page(child["id"])["parent"] == {
            "type": "page_id", "page_id": page.page_id}
        listed, = notion_api.children(page.page_id)
        assert (listed["id"], listed["type"]) == (child["id"], "child_page")
        assert listed["child_page"] == {"title": "probe"}
        assert texts(notion_api.children(child["id"])) == ["x"]

    def test_a_page_is_not_updated_through_the_blocks_endpoint(
            self, in_memory_page):
        page = in_memory_page()
        child = notion_api.create_page({"page_id": page.page_id},
                                       {"title": [text("probe")]})
        for page_id in (child["id"], page.page_id):
            with pytest.raises(notion_api.Refused) as err:
                notion_api.archive_block(page_id)
            assert (err.value.status, err.value.code, err.value.message) == (
                400, "validation_error",
                "Updating a page via the blocks endpoint unsupported. "
                "Call patch /v1/pages/:page_id instead")
        assert notion_api.children(page.page_id)[0]["id"] == child["id"]

    def test_an_archived_page_reads_back_archived_and_leaves_its_parent(
            self, in_memory_page):
        page = in_memory_page()
        child = notion_api.create_page({"page_id": page.page_id},
                                       {"title": [text("probe")]})
        notion_api.archive_page(child["id"])
        archived = notion_api.page(child["id"])
        assert (archived["archived"], archived["in_trash"]) == (True, True)
        assert notion_api.children(page.page_id) == []

    def database(self, page):
        return page.send("POST", "/databases", {
            "parent": {"type": "page_id", "page_id": page.page_id},
            "title": [text("db")],
            "properties": {"Name": {"title": {}}, "URL": {"url": {}}}})

    def test_a_query_reads_the_database_s_pages(self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        for name in ("a", "b"):
            notion_api.create_page({"database_id": db["id"]},
                                   {"Name": {"title": [text(name)]}})
        rows = notion_api.query(db["id"], sorts=[
            {"timestamp": "created_time", "direction": "descending"}])
        assert [plain_title(r) for r in rows] == ["b", "a"]

    def test_a_query_filter_on_the_edit_time_drops_older_pages(
            self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        notion_api.create_page({"database_id": db["id"]},
                               {"Name": {"title": [text("a")]}})
        rows = notion_api.query(db["id"], filter={
            "timestamp": "last_edited_time",
            "last_edited_time": {"on_or_after": "2999-01-01T00:00:00+00:00"}},
            sorts=[{"timestamp": "created_time", "direction": "ascending"}])
        assert rows == []

    def test_a_query_filter_on_a_url_keeps_the_pages_containing_it(
            self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        for name, url in (("a", "https://a.test/1"), ("b", "https://b.test/2"),
                          ("c", None)):
            notion_api.create_page({"database_id": db["id"]}, {
                "Name": {"title": [text(name)]}, "URL": {"url": url}})
        rows = notion_api.query(
            db["id"], filter={"property": "URL", "url": {"contains": "b.test"}},
            sorts=[{"timestamp": "created_time", "direction": "ascending"}])
        assert [plain_title(r) for r in rows] == ["b"]

    def test_a_query_filter_on_a_url_ignores_case(self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        for name, url in (("a", "https://A.test/1"), ("b", "https://b.test/2")):
            notion_api.create_page({"database_id": db["id"]}, {
                "Name": {"title": [text(name)]}, "URL": {"url": url}})
        rows = notion_api.query(
            db["id"], filter={"property": "URL", "url": {"contains": "a.TEST"}},
            sorts=[{"timestamp": "created_time", "direction": "ascending"}])
        assert [plain_title(r) for r in rows] == ["a"]

    def test_a_query_filter_on_a_url_equal_to_it_ignores_case(
            self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        for name, url in (("a", "https://A.test/1"),
                          ("b", "https://a.test/12")):
            notion_api.create_page({"database_id": db["id"]}, {
                "Name": {"title": [text(name)]}, "URL": {"url": url}})
        rows = notion_api.query(
            db["id"], filter={"property": "URL",
                              "url": {"equals": "https://a.TEST/1"}},
            sorts=[{"timestamp": "created_time", "direction": "ascending"}])
        assert [plain_title(r) for r in rows] == ["a"]

    def test_a_query_filter_on_a_title_containing_it_ignores_case(
            self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        for name in ("Widget Calibration", "widget drift", "Other"):
            notion_api.create_page({"database_id": db["id"]},
                                   {"Name": {"title": [text(name)]}})
        rows = notion_api.query(
            db["id"],
            filter={"property": "Name", "title": {"contains": "WIDGET"}},
            sorts=[{"timestamp": "created_time", "direction": "ascending"}])
        assert [plain_title(r) for r in rows] == [
            "Widget Calibration", "widget drift"]

    def test_a_query_filter_on_a_property_the_database_lacks_is_refused(
            self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        with pytest.raises(notion_api.Refused) as err:
            notion_api.query(
                db["id"], filter={"property": "Nope", "url": {"contains": "a"}},
                sorts=[{"timestamp": "created_time", "direction": "ascending"}])
        assert (err.value.status, err.value.code, err.value.message) == (
            400, "validation_error",
            "Could not find property with name or id: Nope")

    def test_an_updated_property_reads_back(self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        row = notion_api.create_page({"database_id": db["id"]},
                                     {"Name": {"title": [text("a")]}})
        assert row["properties"]["URL"] == {"id": row["properties"]["URL"]["id"],
                                            "type": "url", "url": None}
        notion_api.update_page(row["id"], {"URL": {"url": "https://example.com"}})
        assert notion_api.page(row["id"])["properties"]["URL"]["url"] == (
            "https://example.com")

    def test_properties_refused_in_part_change_nothing(self, in_memory_page):
        page = in_memory_page()
        db = self.database(page)
        row = notion_api.create_page({"database_id": db["id"]},
                                     {"Name": {"title": [text("a")]}})
        before = stored(notion_api.page(row["id"]))
        with pytest.raises(notion_api.Refused):
            notion_api.update_page(row["id"], {
                "URL": {"url": "https://example.com"},
                "Missing": {"url": "https://example.org"}})
        assert stored(notion_api.page(row["id"])) == before

    def test_a_row_takes_each_type_of_property_the_scripts_write(
            self, in_memory_page):
        page = in_memory_page()
        db = page.send("POST", "/databases", {
            "parent": {"type": "page_id", "page_id": page.page_id},
            "title": [text("db")],
            "properties": {"Name": {"title": {}}, "URL": {"url": {}},
                           "Notes": {"rich_text": {}}, "Year": {"number": {}},
                           "Venue": {"select": {}},
                           "Areas": {"multi_select": {}}}})
        row = notion_api.create_page({"database_id": db["id"]}, {
            "Name": {"title": [text("a")]}, "URL": {"url": "https://a.test/"},
            "Notes": {"rich_text": [text("note")]}, "Year": {"number": 2025},
            "Venue": {"select": {"name": "first"}},
            "Areas": {"multi_select": [{"name": "x"}, {"name": "y"}]}})
        assert values(row) == {"Name": "a", "URL": "https://a.test/",
                               "Notes": "note", "Year": 2025,
                               "Venue": "first", "Areas": ["x", "y"]}
        notion_api.update_page(row["id"], {
            "Year": {"number": 2026}, "Venue": {"select": {"name": "second"}},
            "Areas": {"multi_select": [{"name": "z"}]}})
        assert values(notion_api.page(row["id"])) == {
            "Name": "a", "URL": "https://a.test/", "Notes": "note",
            "Year": 2026, "Venue": "second", "Areas": ["z"]}

    def test_a_row_reads_back_what_it_never_set_as_empty(self, in_memory_page):
        page = in_memory_page()
        db = page.send("POST", "/databases", {
            "parent": {"type": "page_id", "page_id": page.page_id},
            "title": [text("db")],
            "properties": {"Name": {"title": {}}, "Notes": {"rich_text": {}},
                           "Year": {"number": {}}, "Venue": {"select": {}},
                           "Areas": {"multi_select": {}}}})
        row = notion_api.create_page({"database_id": db["id"]},
                                     {"Name": {"title": [text("a")]}})
        assert values(row) == {"Name": "a", "Notes": "", "Year": None,
                               "Venue": None, "Areas": []}


def values(row):
    """Each property of `row` as a script reads it."""
    out = {}
    for name, prop in row["properties"].items():
        value = prop[prop["type"]]
        if prop["type"] in ("title", "rich_text"):
            value = "".join(s["plain_text"] for s in value)
        elif prop["type"] == "select":
            value = value and value["name"]
        elif prop["type"] == "multi_select":
            value = [option["name"] for option in value]
        out[name] = value
    return out


def plain_title(row):
    return "".join(s["plain_text"] for s in row["properties"]["Name"]["title"])


class TestTheIntegrationAndUploads:

    def test_the_integration_is_a_bot_user(self, in_memory_page):
        in_memory_page()
        me = notion_api.me()
        assert (me["object"], me["type"]) == ("user", "bot")

    def test_an_uploaded_image_reads_back_as_a_file(self, in_memory_page):
        page = in_memory_page()
        upload = notion_api.start_upload("fig.png", "image/png")
        assert upload["status"] == "pending"
        page.finish_upload(upload["id"])
        notion_api.append(page.page_id, [{"type": "image", "image": {
            "type": "file_upload", "file_upload": {"id": upload["id"]}}}])
        image, = notion_api.children(page.page_id)
        assert image["image"]["type"] == "file"
        assert image["image"]["file"]["url"].endswith("/fig.png")

    def test_an_image_whose_file_was_never_sent_is_refused(self, in_memory_page):
        page = in_memory_page()
        upload = notion_api.start_upload("fig.png", "image/png")
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append(page.page_id, [{"type": "image", "image": {
                "type": "file_upload", "file_upload": {"id": upload["id"]}}}])
        assert err.value.status == 400

    def test_another_writer_s_change_lands_before_the_request_it_precedes(
            self, in_memory_page):
        page = in_memory_page([para(text("a"))])
        page.meanwhile(lambda method, path: method == "GET",
                       lambda: notion_api.append(page.page_id,
                                                 [para(text("b"))]))
        assert texts(notion_api.children(page.page_id)) == ["a", "b"]

    def test_a_refused_file_answers_failed_and_leaves_its_upload_unsent(
            self, in_memory_page):
        page = in_memory_page()
        page.refuse_files(lambda path: path.endswith("crop.png"))
        refused = notion_api.start_upload("crop.png", "image/png")
        taken = notion_api.start_upload("fig.png", "image/png")
        assert page.take_file(refused["id"], "/tmp/crop.png") == "failed"
        assert page.take_file(taken["id"], "/tmp/fig.png") == "uploaded"
        with pytest.raises(notion_api.Refused):
            notion_api.append(page.page_id, [{"type": "image", "image": {
                "type": "file_upload", "file_upload": {"id": refused["id"]}}}])


class TestRefusingWhatNotionRefuses:

    def test_more_than_a_hundred_elements_in_one_array(self, in_memory_page):
        page = in_memory_page()
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append(page.page_id, [para(*[text("x")] * 101)])
        assert (err.value.status, err.value.code) == (400, "validation_error")
        assert err.value.message == (
            "body failed validation: "
            "body.children[0].paragraph.rich_text.length should be ≤ `100`, "
            "instead was `101`.")

    def test_more_than_a_hundred_children_in_one_request(self, in_memory_page):
        page = in_memory_page()
        with pytest.raises(notion_api.Refused) as err:
            page.send("PATCH", f"/blocks/{page.page_id}/children",
                      {"children": [para(text("x"))] * 101})
        assert err.value.message.startswith(
            "body failed validation: body.children.length should be ≤")

    def test_a_text_over_two_thousand_characters(self, in_memory_page):
        page = in_memory_page()
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append(page.page_id, [para(text("x" * 2001))])
        assert err.value.message == (
            "body failed validation: "
            "body.children[0].paragraph.rich_text[0].text.content.length "
            "should be ≤ `2000`, instead was `2001`.")

    def test_an_inline_equation_over_two_thousand_characters(
            self, in_memory_page):
        page = in_memory_page()
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append(page.page_id, [para(inline("x" * 2001))])
        assert err.value.message == (
            "body failed validation: "
            "body.children[0].paragraph.rich_text[0].equation.expression"
            ".length should be ≤ `2000`, instead was `2001`.")

    @pytest.mark.parametrize("span, place", [
        (text, "text.content"), (inline, "equation.expression")])
    def test_a_letter_outside_the_bmp_counts_two_units(self, in_memory_page,
                                                       span, place):
        page = in_memory_page()
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append(page.page_id, [para(span(WIDE * 1001))])
        assert err.value.message == (
            "body failed validation: "
            f"body.children[0].paragraph.rich_text[0].{place}.length "
            "should be ≤ `2000`, instead was `2002`.")

    def test_an_equation_block_without_its_expression(self, in_memory_page):
        page = in_memory_page()
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append(page.page_id, [
                para(text("x")), {"type": "equation", "equation": {}}])
        assert (err.value.status, err.value.code) == (400, "validation_error")
        assert err.value.message == (
            "body failed validation: body.children[1].equation.expression "
            "should be defined, instead was `undefined`.")
        assert notion_api.children(page.page_id) == []

    def test_an_equation_block_with_an_empty_expression_is_taken(
            self, in_memory_page):
        page = in_memory_page()
        made, = notion_api.append(page.page_id, [
            {"type": "equation", "equation": {"expression": ""}}])
        assert notion_api.block(made["id"])["equation"] == {"expression": ""}

    def test_an_inline_equation_with_an_empty_expression(self, in_memory_page):
        page = in_memory_page()
        with pytest.raises(notion_api.Refused) as err:
            notion_api.append(page.page_id, [para(inline(""))])
        assert err.value.message == (
            "body failed validation: "
            "body.children[0].paragraph.rich_text[0].equation.expression "
            'should be populated, instead was `""`.')
        assert notion_api.children(page.page_id) == []

    def test_writes_at_the_limits_are_taken(self, in_memory_page):
        page = in_memory_page()
        notion_api.append(page.page_id, [
            para(*[text("x" * 20)] * 100), para(text("x" * 2000)),
            para(inline("x" * 2000)), para(text(WIDE * 1000)),
            para(inline(WIDE * 1000))])
        assert texts(notion_api.children(page.page_id))[2:] == [
            "x" * 2000, WIDE * 1000, WIDE * 1000]


class TestTakingWhatNotionTakes:

    def test_an_equation_block_of_any_length_reads_back_whole(
            self, in_memory_page):
        page = in_memory_page()
        expression = "x" * 100000 + "y"
        notion_api.append(page.page_id, [{"type": "equation", "equation": {
            "expression": expression}}])
        read, = notion_api.children(page.page_id)
        assert read["equation"]["expression"] == expression

    def test_a_refused_request_leaves_the_page_as_it_was(self, in_memory_page):
        page = in_memory_page([para(text("a"))])
        with pytest.raises(notion_api.Refused):
            notion_api.append(page.page_id, [para(text("ok")),
                                             para(text("x" * 2001))])
        assert texts(notion_api.children(page.page_id)) == ["a"]

    def test_an_oversized_update_is_refused_too(self, in_memory_page):
        page = in_memory_page([para(text("a"))])
        blk, = notion_api.children(page.page_id)
        with pytest.raises(notion_api.Refused):
            notion_api.update_block(blk["id"], {"paragraph": {
                "rich_text": [text("x" * 2001)]}})
        assert plain(notion_api.block(blk["id"])) == "a"

    def test_an_update_refused_in_part_changes_nothing(self, in_memory_page):
        page = in_memory_page([para(text("a"))])
        blk, = notion_api.children(page.page_id)
        before = stored(notion_api.block(blk["id"]))
        with pytest.raises(notion_api.Refused):
            notion_api.update_block(blk["id"], {
                "paragraph": {"rich_text": [text("b")]},
                "heading_1": {"rich_text": [text("c")]}})
        assert stored(notion_api.block(blk["id"])) == before


def refusal(err):
    return err.value.status, err.value.code, err.value.message


class TestWhatIsArchived:

    @pytest.mark.parametrize("write", [
        lambda b: notion_api.update_block(b, {"paragraph": {
            "rich_text": [text("b")]}}),
        notion_api.archive_block, notion_api.delete_block])
    def test_a_write_to_an_archived_block_is_refused(self, in_memory_page,
                                                     write):
        page = in_memory_page([para(text("a"))])
        blk, = notion_api.children(page.page_id)
        notion_api.archive_block(blk["id"])
        with pytest.raises(notion_api.Refused) as err:
            write(blk["id"])
        assert refusal(err) == (400, "validation_error", notion_api.ARCHIVED)
        assert plain(notion_api.block(blk["id"])) == "a"

    @pytest.mark.parametrize("write", [
        lambda p: notion_api.update_page(p, {"title": [text("b")]}),
        notion_api.archive_page])
    def test_a_write_to_an_archived_page_is_refused(self, in_memory_page,
                                                    write):
        page = in_memory_page()
        child = notion_api.create_page({"page_id": page.page_id},
                                       {"title": [text("a")]})
        notion_api.archive_page(child["id"])
        with pytest.raises(notion_api.Refused) as err:
            write(child["id"])
        assert refusal(err) == (400, "validation_error", notion_api.ARCHIVED)
        assert values(notion_api.page(child["id"])) == {"title": "a"}

    def test_an_unarchive_is_not_answered(self, in_memory_page):
        page = in_memory_page([para(text("a"))])
        blk, = notion_api.children(page.page_id)
        notion_api.archive_block(blk["id"])
        with pytest.raises(NotImplementedError):
            notion_api.update_block(blk["id"], {"archived": False})

    def test_the_children_of_an_archived_page_are_not_found(
            self, in_memory_page):
        page = in_memory_page()
        child = notion_api.create_page({"page_id": page.page_id},
                                       {"title": [text("a")]},
                                       [para(text("x"))])
        notion_api.archive_page(child["id"])
        with pytest.raises(notion_api.Refused) as err:
            notion_api.children(child["id"])
        assert refusal(err)[:2] == (404, "object_not_found")

    def test_an_append_after_an_archived_sibling_is_taken(self,
                                                          in_memory_page):
        page = in_memory_page([para(text("a")), para(text("b")),
                               para(text("c"))])
        _, b, _ = notion_api.children(page.page_id)
        notion_api.archive_block(b["id"])
        notion_api.append(page.page_id, [para(text("new"))], after=b["id"])
        assert texts(notion_api.children(page.page_id)) == ["a", "new", "c"]


class TestFailingTheNextRequest:

    def test_a_rate_limited_append_is_sent_again_and_lands_once(
            self, in_memory_page):
        page = in_memory_page()
        page.fail_next("rate_limit")
        notion_api.append(page.page_id, [para(text("a"))])
        assert texts(notion_api.children(page.page_id)) == ["a"]

    @pytest.mark.parametrize("kind", ["server_error", "dropped"])
    @pytest.mark.parametrize("applied, after", [(False, []), (True, ["a"])])
    def test_a_lost_append_is_an_unknown_outcome_applied_or_not(
            self, in_memory_page, kind, applied, after):
        page = in_memory_page()
        page.fail_next(kind, applied=applied)
        with pytest.raises(notion_api.OutcomeUnknown):
            notion_api.append(page.page_id, [para(text("a"))])
        assert texts(notion_api.children(page.page_id)) == after

    @pytest.mark.parametrize("kind", ["server_error", "dropped"])
    def test_a_lost_archive_is_sent_again(self, in_memory_page, kind):
        page = in_memory_page([para(text("a")), para(text("b"))])
        a, _ = notion_api.children(page.page_id)
        page.fail_next(kind, applied=True)
        notion_api.archive_block(a["id"])
        assert texts(notion_api.children(page.page_id)) == ["b"]

    @pytest.mark.parametrize("applied, after", [(False, ["a"]),
                                                (True, ["a", "b"])])
    def test_the_next_append_fails_whatever_comes_before_it(
            self, in_memory_page, applied, after):
        page = in_memory_page([para(text("a"))])
        page.fail_next_append("dropped", applied=applied)
        blk, = notion_api.children(page.page_id)
        notion_api.update_block(blk["id"], {"paragraph": {
            "rich_text": [text("a")]}})
        with pytest.raises(notion_api.OutcomeUnknown):
            notion_api.append(page.page_id, [para(text("b"))])
        assert texts(notion_api.children(page.page_id)) == after

    def test_a_rate_limit_is_refused_with_a_stated_wait(self, in_memory_page):
        page = in_memory_page()
        page.fail_next("rate_limit")
        with pytest.raises(notion_api.Refused) as err:
            page.send("GET", "/users/me", None)
        assert (err.value.status, err.value.code) == (429, "rate_limited")
        assert err.value.retry_after is not None

    def test_only_the_next_request_fails(self, in_memory_page):
        page = in_memory_page()
        page.fail_next("server_error")
        with pytest.raises(notion_api.Refused):
            page.send("GET", "/users/me", None)
        assert page.send("GET", "/users/me", None)["type"] == "bot"

    def test_a_rate_limit_cannot_have_applied(self, in_memory_page):
        page = in_memory_page()
        with pytest.raises(ValueError):
            page.fail_next("rate_limit", applied=True)

    def test_an_unknown_failure_is_an_error(self, in_memory_page):
        page = in_memory_page()
        with pytest.raises(ValueError):
            page.fail_next("timeout-ish")


class TestFailingAChosenRequest:

    def test_the_first_request_it_accepts_fails(self, in_memory_page):
        page = in_memory_page([para(text("a"))])
        blk, = notion_api.children(page.page_id)
        page.fail_when("conflict", lambda method, path: method == "PATCH")
        assert texts(notion_api.children(page.page_id)) == ["a"]
        with pytest.raises(notion_api.Refused):
            notion_api.update_block(blk["id"], {"paragraph": {
                "rich_text": [text("b")]}})
        assert texts(notion_api.children(page.page_id)) == ["a"]

    @pytest.mark.parametrize("kind, status, code", [
        ("conflict", 409, "conflict_error"),
        ("not_found", 404, "object_not_found"),
        ("validation_error", 400, "validation_error")])
    def test_a_conflict_or_a_not_found_is_refused_at_once(
            self, in_memory_page, kind, status, code):
        page = in_memory_page()
        page.fail_when(kind, lambda method, path: True)
        with pytest.raises(notion_api.Refused) as err:
            page.send("GET", "/users/me", None)
        assert (err.value.status, err.value.code) == (status, code)
        assert page.send("GET", "/users/me", None)["type"] == "bot"

    @pytest.mark.parametrize("kind", ["conflict", "not_found",
                                      "validation_error"])
    def test_a_conflict_or_a_not_found_cannot_have_applied(self, in_memory_page,
                                                           kind):
        page = in_memory_page()
        with pytest.raises(ValueError):
            page.fail_when(kind, lambda method, path: True, applied=True)

    def test_failures_set_one_after_another_each_fail_their_request(
            self, in_memory_page):
        page = in_memory_page()
        page.fail_when("dropped", nth_append(1), applied=True)
        page.fail_when("conflict", lambda method, path: method == "GET")
        with pytest.raises(notion_api.OutcomeUnknown):
            notion_api.append(page.page_id, [para(text("a"))])
        with pytest.raises(notion_api.Refused):
            notion_api.children(page.page_id)
        assert texts(notion_api.children(page.page_id)) == ["a"]

    @pytest.mark.parametrize("applied, after", [(False, ["a"]),
                                                (True, ["a", "b"])])
    def test_the_nth_append_fails_after_the_ones_before_it_land(
            self, in_memory_page, applied, after):
        page = in_memory_page()
        page.fail_when("dropped", nth_append(2), applied=applied)
        notion_api.append(page.page_id, [para(text("a"))])
        with pytest.raises(notion_api.OutcomeUnknown):
            notion_api.append(page.page_id, [para(text("b"))])
        assert texts(notion_api.children(page.page_id)) == after
