"""An image is uploaded into Notion through the client, its file sent by the
upload helper's send."""
import subprocess
import types

import pytest

import notion_api
import notion_upload
from in_memory_page import para, text, uploaded_as

CATBOX = "https://files.catbox.moe/abc123.png"
SEND_FILE = notion_upload.send_file


def external(bid, url):
    """An image hosted at `url`, as Notion reads it."""
    return {"id": bid, "type": "image", "image": {
        "type": "external", "external": {"url": url}, "caption": []}}


def images(page):
    """Each image on `page`: its id, or the file name it was uploaded as."""
    return [b["id"] if b["image"]["type"] == "external"
            else uploaded_as(b)
            for b in notion_api.children(page.page_id) if b["type"] == "image"]


class TestUploadingAnImage:

    def test_an_uploaded_image_can_be_placed_on_a_page(self, in_memory_page):
        page = in_memory_page()
        fid = notion_upload.upload_image("/figures/plot.png")
        notion_api.append(page.page_id, [notion_upload.image_block(fid)])
        assert images(page) == ["plot.png"]

    def test_a_failed_start_is_tried_again(self, in_memory_page):
        page = in_memory_page()
        page.fail_next("server_error")
        fid = notion_upload.upload_image("/figures/plot.png")
        notion_api.append(page.page_id, [notion_upload.image_block(fid)])
        assert images(page) == ["plot.png"]

    def test_it_waits_two_seconds_before_trying_again(self, in_memory_page,
                                                      monkeypatch):
        page = in_memory_page()
        sends, waits = [], []

        def send_file(upload, path, content_type):
            sends.append(upload["id"])
            if len(sends) == 1:
                return "pending"
            page.finish_upload(upload["id"])
            return "uploaded"
        monkeypatch.setattr(notion_upload, "send_file", send_file)
        monkeypatch.setattr(notion_upload, "time",
                            types.SimpleNamespace(sleep=waits.append))
        assert notion_upload.upload_image("/figures/plot.png") == sends[1]
        assert waits == [2]

    def test_a_file_never_taken_is_tried_four_times_then_no_upload(
            self, in_memory_page, monkeypatch):
        in_memory_page()
        sends, waits = [], []

        def send_file(upload, path, content_type):
            sends.append(upload["id"])
            return "pending"
        monkeypatch.setattr(notion_upload, "send_file", send_file)
        monkeypatch.setattr(notion_upload, "time",
                            types.SimpleNamespace(sleep=waits.append))
        assert notion_upload.upload_image("/figures/plot.png") is None
        assert (len(set(sends)), waits) == (4, [2, 2, 2, 2])

    def test_an_answer_with_no_status_is_raised_not_tried_again(
            self, in_memory_page, monkeypatch):
        in_memory_page()
        sends = []

        def run(cmd, **_kw):
            sends.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, '{"object": "error"}', "")
        monkeypatch.setattr(notion_upload, "send_file", SEND_FILE)
        monkeypatch.setattr(notion_upload.subprocess, "run", run)
        with pytest.raises(KeyError, match="status"):
            notion_upload.upload_image("/figures/plot.png")
        assert len(sends) == 1

    def test_a_missing_token_is_raised_not_read_as_a_failed_upload(
            self, monkeypatch):
        monkeypatch.delenv(notion_api.TOKEN_VAR, raising=False)
        monkeypatch.setattr(notion_api, "transport", notion_api.Http())
        with pytest.raises(RuntimeError, match=notion_api.TOKEN_VAR):
            notion_upload.upload_image("/figures/plot.png")


class TestSendingTheFile:

    def test_it_carries_the_client_s_token_and_version(self, monkeypatch):
        monkeypatch.setenv(notion_api.TOKEN_VAR, "test-token")
        sent = []

        def run(cmd, **_kw):
            sent.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, '{"status": "uploaded"}',
                                               "")

        monkeypatch.setattr(notion_upload.subprocess, "run", run)
        status = notion_upload.send_file(
            {"upload_url": "https://upload.test/send"}, "/figures/plot.png",
            "image/png")
        assert status == "uploaded"
        assert "https://upload.test/send" in sent[0]
        assert "Authorization: Bearer test-token" in sent[0]
        assert f"Notion-Version: {notion_api.VERSION}" in sent[0]
        assert "file=@/figures/plot.png;type=image/png" in sent[0]


class TestMovingAPublicImage:

    @pytest.fixture
    def downloads(self, monkeypatch):
        def download(url, dest):
            with open(dest, "wb") as fh:
                fh.write(b"\x89PNG" + b"\0" * 300)
            return True
        monkeypatch.setattr(notion_upload, "_download", download)

    def test_it_is_replaced_in_place_by_an_uploaded_copy(
            self, in_memory_page, downloads, tmp_path):
        page = in_memory_page([para(text("before")), external("old", CATBOX),
                               para(text("after"))])
        rep = notion_upload.migrate_page_catbox_images(
            page.page_id, str(tmp_path), apply=True)
        assert [b["type"] for b in notion_api.children(page.page_id)] == [
            "paragraph", "image", "paragraph"]
        assert images(page) == ["old.png"]
        assert (rep["found"], rep["migrated"], rep["failed"]) == (1, 1, [])

    def test_a_copy_whose_append_is_lost_leaves_the_public_image(
            self, in_memory_page, downloads, tmp_path):
        page = in_memory_page([para(text("before")), external("old", CATBOX)])
        page.fail_next_append("server_error")
        with pytest.raises(notion_api.OutcomeUnknown):
            notion_upload.migrate_page_catbox_images(
                page.page_id, str(tmp_path), apply=True)
        assert images(page) == ["old"]
