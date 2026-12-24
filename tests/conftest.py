"""Make the paper-processing scripts importable from the tests.

They live in the group folder rather than a package directory, because the
container mounts that folder and runs them in place. Tests reach them the same
way the scripts reach each other.
"""
import os
import sys
import time
import types

import pytest

SCRIPTS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "groups", "main", "research-papers",
)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)


@pytest.fixture
def in_memory_page(monkeypatch, tmp_path):
    """A factory that installs an `InMemoryPage` holding the blocks and
    properties it is given as Notion for `notion_api`, with every wait of the
    client and the upload helper skipped, a stand-in token in
    `notion_api.TOKEN_VAR`, `notion_upload.send_file` answering as the page's
    `take_file`, `link_references.CUT_LISTS_DIR` under the test's
    `tmp_path`, and `collect_papers` knowing no integration id yet."""
    import collect_papers
    import link_references
    import notion_api
    import notion_upload
    from in_memory_page import InMemoryPage

    monkeypatch.setattr(notion_api, "time", types.SimpleNamespace(
        monotonic=time.monotonic, sleep=lambda seconds: None))
    monkeypatch.setenv(notion_api.TOKEN_VAR, "test-token")
    monkeypatch.setattr(link_references, "CUT_LISTS_DIR",
                        str(tmp_path / "cut_lists"))
    monkeypatch.setattr(collect_papers, "_BOT_ID", [])

    def install(blocks=(), properties=None):
        page = InMemoryPage(blocks, properties)

        def send_file(upload, path, content_type):
            return page.take_file(upload["id"], path)
        monkeypatch.setattr(notion_api, "transport", page)
        monkeypatch.setattr(notion_upload, "send_file", send_file)
        monkeypatch.setattr(notion_upload, "time", types.SimpleNamespace(
            sleep=lambda seconds: None))
        return page

    return install
