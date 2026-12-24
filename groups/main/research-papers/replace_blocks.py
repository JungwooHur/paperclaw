#!/usr/bin/env python3
"""Blocks written in the place of others under one parent."""
import json

import notion_api

_RICH = ("rich_text", "caption")  # Payload fields that hold rich text.


def replace(parent_id: str, old: list, new: list, siblings: list) -> None:
    """Inserts `new` after the last block of `old`, then archives `old`.

    The blocks of `new` that `siblings` already hold there (`_landed`) are not
    inserted.

    Args:
        parent_id: The page or block holding `old`.
        old: Ids of the blocks `new` replaces, in reading order.
        new: Blocks as a write takes them.
        siblings: The children of `parent_id` as read, in reading order.

    Raises:
        ValueError: The last block of `old` is missing from `siblings`;
            raised before any write.
    """
    last = _dashless(old[-1])
    at = next((i for i, b in enumerate(siblings) if _dashless(b["id"]) == last),
              None)
    if at is None:
        raise ValueError(f"block {old[-1]} is not among the children read "
                         f"of {parent_id}")
    following = siblings[at + 1:]
    have = _landed(following, new)
    if have < len(new):
        notion_api.append(parent_id, new[have:],
                          after=following[have - 1]["id"] if have else old[-1])
    for block_id in old:
        notion_api.archive_block(block_id)


def _landed(following: list, new: list) -> int:
    """How many leading blocks of `new` the read blocks `following` begin with.

    Counted by the requests one append sends `new` in: 0, a multiple of
    `notion_api.MAX_CHILDREN`, or `len(new)`.
    """
    have = 0
    while have < len(new):
        end = min(have + notion_api.MAX_CHILDREN, len(new))
        if len(following) < end or not all(
                map(_holds, following[have:end], new[have:end])):
            break
        have = end
    return have


def _holds(read: dict, written: dict) -> bool:
    """Whether the block `read` from Notion has the type of the block
    `written`, as a write takes it, and every field `written` gives."""
    kind = written["type"]
    if read.get("type") != kind:
        return False
    has = read.get(kind) or {}
    return all(_field(name, has.get(name)) == _field(name, value)
               for name, value in written[kind].items())


def _field(name: str, value):
    """A payload field as compared: rich text as `_spans`, any other as it is."""
    return _spans(value) if name in _RICH and value is not None else value


def _spans(rich_text: list) -> list:
    """Rich text, written or read, as `[kind, content, link, style]` per span.

    `content` is a text span's characters, else the JSON of the span's own
    object; `style` the annotations that are set. Adjacent text spans of one
    link and style are one span, and an empty text span is none.
    """
    out = []
    for span in rich_text:
        kind = span.get("type") or ("text" if "text" in span else "equation")
        style = sorted((k, v) for k, v in (span.get("annotations") or {}).items()
                       if v and v != "default")
        if kind != "text":
            out.append([kind, json.dumps(span[kind], sort_keys=True), None, style])
            continue
        content = span["text"]["content"]
        link = (span["text"].get("link") or {}).get("url")
        if not content:
            continue
        if out and out[-1][0] == "text" and out[-1][2:] == [link, style]:
            out[-1][1] += content
        else:
            out.append(["text", content, link, style])
    return out


def _dashless(block_id: str) -> str:
    return block_id.replace("-", "")
