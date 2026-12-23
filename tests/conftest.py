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
def in_memory_page(monkeypatch):
    """A factory that installs an `InMemoryPage` holding the blocks and
    properties it is given as Notion for `notion_api`, with every wait of the
    client skipped."""
    import notion_api
    from in_memory_page import InMemoryPage

    monkeypatch.setattr(notion_api, "time", types.SimpleNamespace(
        monotonic=time.monotonic, sleep=lambda seconds: None))

    def install(blocks=(), properties=None):
        page = InMemoryPage(blocks, properties)
        monkeypatch.setattr(notion_api, "transport", page)
        return page

    return install
