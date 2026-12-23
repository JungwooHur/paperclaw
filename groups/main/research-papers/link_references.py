#!/usr/bin/env python3
r"""Put the paper's real reference list on the page and link the body to it.

Three jobs, in one pass because they are coupled — a citation cannot be linked
until the block it points at exists:

  1. Append the source's bibliography VERBATIM IN ENGLISH at the end of the page.
     A translated bibliography comes out mangled (author names pick up a Korean
     "그리고", entries fragment), which is why `strip_backmatter` removes one; the
     original English is the thing worth having, and it is exact — it comes from
     `<li id="bib.bibN">` in the LaTeXML source, no guessing anywhere.
  2. Repair the citation numbers that translation renumbered — but ONLY where the
     repair is provable (below).
  3. Turn each repaired `[N]` into a link to reference N's own block, so clicking
     it jumps there. Notion has no footnote anchor, but a rich_text span may carry
     `link.url = https://www.notion.so/<page-id>#<block-id>`, which is exactly what
     "Copy link to block" produces.

What can and cannot be repaired
-------------------------------
NotebookLM renumbers citations **sequentially per section, starting at 1, in the
source's own order**. Measured on a real page, section III read `[1,2,3,4]` where
the source cites `[10,5,32,28]` — so when the counts agree the mapping is exact
and order-preserving, and re-deriving it is not a heuristic.

The counts usually do NOT agree, because translation also DROPS citations: across
five recent papers the page carried 11, 13, 60, 61 and 67 markers against 192, 77,
43, 139 and 185 in the source. A section whose counts differ cannot be aligned —
the k-th marker on the page is no longer the k-th in the source — and guessing
there produces a confidently wrong reference, which is worse than a wrong number
because the link makes it look verified.

So a section is rewritten only when its marker count equals the source's, and
every other section is left EXACTLY as it is: not renumbered, not stripped, and
not linked. An unlinked number is visibly unverified; a wrong link is not.

  link_references.py --page <id> [--arxiv <id>] [--dry-run] [--force]

`--force` rebuilds an existing reference section instead of leaving it alone.
"""
import argparse
import itertools
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import extract_paper_figures as ef                      # noqa: E402
import notion_api                                       # noqa: E402
import verify_sections as vs                            # noqa: E402
from save_qa_callout import block_text, HEADING_LEVEL   # noqa: E402
import reference_section                                # noqa: E402

REFS_HEADING = "References"

# A citation marker as it appears in the translated body: `[12]`, `[3, 4]`.
# Deliberately NOT matching `[0,1]`-style intervals (no spaces around a comma is
# ambiguous, so a group must be either a single number or comma-separated with the
# same shape the translator emits).
# A citation group. Numbers are the published form; a translation sourced from
# NotebookLM's indexed text carries the LaTeX keys instead, unresolved —
# `[ luo2024precise, rl100]` where the published HTML reads `[3, 7]`. A key
# has no spaces inside it, which is what keeps `[see below]` out, and must
# carry a letter, which keeps an arxiv id out.
_KEY = r"[A-Za-z][A-Za-z0-9_+\-]*"
_CITE = re.compile(
    r"\[\s*(\d+(?:\s*[-\u2013,]\s*\d+)*"
    r"|" + _KEY + r"(?:\s*,\s*" + _KEY + r")*)\s*\]")


def expand(group: str) -> list:
    """The references a citation group names.

    Numbers expand, including ranges (`1-3`). Keys are returned as they
    are: they name an entry directly and there is nothing between two of
    them to fill in.
    """
    parts = [p.strip() for p in re.split(r"\s*,\s*", group.strip()) if p.strip()]
    if parts and not parts[0][0].isdigit():
        return parts
    out = []
    for part in parts:
        span = re.match(r"(\d+)\s*[-\u2013]\s*(\d+)$", part)
        if span:
            out.extend(range(int(span.group(1)), int(span.group(2)) + 1))
        elif part.isdigit():
            out.append(int(part))
    return out


# arXiv numbers a bibliography's ids `bib.bib7` when entries are cited by number
# and `bib.bibx7` when they are cited by an author-initials label. The `x` is the
# only structural difference between the two, and missing it made every
# alphabetically-cited paper report "no bibliography in source" — which reads as
# a paper without references rather than as a parser that could not see them.
# Some renders also add a `\par` after the number (`reference_section`).
_BIB_ITEM = re.compile(r'<li[^>]+id="bib\.bibx?(\d+)' + reference_section.LTX_ID_SUFFIX
                       + r'"[^>]*>(.*?)</li>', re.S | re.I)
# Every entry the source has, read or not. Only an entry that is there and did
# not parse tells a parser fault from a source with no bibliography.
_ANY_BIB_ITEM = re.compile(r'<li\b[^>]*\bclass="[^"]*\bltx_bibitem\b', re.I)
# The label the body actually cites: `[7]` in a numeric list, `[ACDE12]` in an
# alphabetic one. It is stripped from the entry text, because it is written back
# as the entry's own marker and would otherwise appear twice.
_BIB_TAG_OPEN = re.compile(
    r'<span[^>]*class="[^"]*ltx_tag_bibitem[^"]*"[^>]*>', re.I)
_SPAN_EDGE = re.compile(r'<span\b|</span>', re.I)


def _tag_span(body: str):
    """(inner_html, start, end) of the label's span, or None.

    Walked rather than matched: a label like `[DGV+18]` puts its `+` in a
    superscript that contains a span of its own, so stopping at the first
    closing tag reads the label as `DGV+` and leaves `18]` stranded at the head
    of the entry text — where it then looks like part of the citation.
    """
    open_tag = _BIB_TAG_OPEN.search(body)
    if not open_tag:
        return None
    depth, at = 1, open_tag.end()
    while depth:
        edge = _SPAN_EDGE.search(body, at)
        if not edge:
            return None
        depth += 1 if edge.group(0).lower().startswith('<span') else -1
        at = edge.end()
    return body[open_tag.end():at - len('</span>')], open_tag.start(), at


# The render that suffixes its ids also leaves that `\par` in the entry text,
# after each accented letter of a name: `Exä\parmplé\par`. It is dropped from
# such a render only, and never where it begins `\partial` or `\parallel`, the
# commands a formula in a title can carry. Elsewhere it is the paper's own TeX.
_PAR_RENDER = re.compile(r'id="bib\.bibx?\d+\\par"')
_LEAKED_PAR = re.compile(r'\\par(?!tial|allel)')
# A section's id takes the same suffix as an entry's (`S4\par`). Missed, the
# section did not end the one before it, which then took all its citations.
_SECTION = re.compile(r'<section[^>]+id="(S\d+)' + reference_section.LTX_ID_SUFFIX
                      + r'"[^>]*>.*?<h2[^>]*>(.*?)</h2>', re.S | re.I)
_ANCHOR = re.compile(r'href="#bib\.bibx?(\d+)' + reference_section.LTX_ID_SUFFIX + '"')


def fetch_source(arxiv_id: str):
    """(html, source_url) of the render to read the bibliography from.

    What `ef.fetch_html` returns, so the list comes from the render the figures
    come from. That one refuses a render with no figure, which made a paper
    without one read as "no HTML source", the state a PDF-only paper is in, and
    it never got its list. So when it finds none, the first render with a
    bibliography entry. The figures then come from the PDF, the latest version,
    and so does this list unless the native render has none and ar5iv's, often
    v1, is read. The renders are fetched again for that, which costs only a
    paper with no figure in any render. (None, None) when none has a list.
    """
    html, src = ef.fetch_html(arxiv_id)
    if html:
        return html, src
    for data, final in ef.html_renders(arxiv_id):
        if _ANY_BIB_ITEM.search(data):
            return data, final
    return None, None


def _unbracket(label: str) -> str:
    """The label without ONE enclosing bracket pair, when it has one.

    `[7]` and `[ACDE12]` lose their brackets; natbib's `Doe et al. [2021]` has
    none around it and keeps the year's. Stripping every leading and trailing
    bracket took the year's closing one too, so the list went out as
    `[Doe et al. [2021] …`, which nothing recognised as a reference list: the
    back-matter healer archived it and the injector wrote it again, every cycle.
    """
    if not (label.startswith("[") and label.endswith("]")):
        return label.strip()
    depth = 0
    for i, c in enumerate(label):
        depth += {"[": 1, "]": -1}.get(c, 0)
        if depth == 0:
            # The opening bracket closes here; only at the very end is it a pair
            # around the whole label (`[A] and [B]` is two groups, not one).
            return label[1:-1].strip() if i == len(label) - 1 else label.strip()
    return label.strip()


def parse_bibliography(html: str) -> list:
    """[{num, text}] for every entry in the source's reference list, in order."""
    out = []
    leaked = bool(_PAR_RENDER.search(html))
    for m in _BIB_ITEM.finditer(html):
        body = _LEAKED_PAR.sub("", m.group(2)) if leaked else m.group(2)
        tag = _tag_span(body)
        label = ef._clean(tag[0]).strip() if tag else ""
        if tag:
            body = body[:tag[1]] + body[tag[2]:]
        text = ef._clean(body)
        if text:
            mark = _unbracket(label) or m.group(1)
            # The id is the bibliography's internal order and need not be the
            # number the paper cites the entry by: `bib.bib15` can be `[1]`.
            # Keying on the id numbered the injected list 15, 20, 3 and compared
            # the page's `[1]` against a different work entirely. The visible
            # label is what the body writes, so that is the number; the id is
            # kept only to resolve the source's own anchors.
            out.append({"num": int(mark) if mark.isdigit() else int(m.group(1)),
                        "id_num": int(m.group(1)),
                        "label": mark,
                        "text": text})
    out.sort(key=lambda e: e["num"])
    return out


def anchor_numbers(html: str) -> dict:
    """{anchor id number: the number the paper cites it by}."""
    return {e["id_num"]: e["num"] for e in parse_bibliography(html)}


def source_citation_sequence(html: str) -> dict:
    """{section_key: [reference numbers cited, in reading order]}.

    Read off the source's own anchors, so this is the paper's truth rather than a
    reconstruction: each `<a href="#bib.bibN">` inside a section is one citation.
    """
    by_id = anchor_numbers(html)
    secs = [(m.start(), ef._clean(m.group(2))) for m in _SECTION.finditer(html)]
    bounds = [s[0] for s in secs] + [len(html)]
    out = {}
    for i, (pos, title) in enumerate(secs):
        key = vs.section_key(title)
        if not key:
            continue
        nums = [by_id.get(int(x), int(x))
                for x in _ANCHOR.findall(html[pos:bounds[i + 1]])]
        out.setdefault(key, []).extend(nums)
    return out


_TOP_SECTION = re.compile(r'<section[^>]+id="(S\d+)' + reference_section.LTX_ID_SUFFIX
                          + r'"[^>]*>', re.I)
_LTX_PARA = re.compile(r'<p[^>]*class="[^"]*ltx_p[^"]*"[^>]*>(.*?)</p>', re.S | re.I)


def source_citation_paragraphs(html: str) -> dict:
    """{section_key: [[numbers cited in each paragraph], ...]} from the source.

    A finer reading of the same anchors `source_citation_sequence` uses. Some
    translations renumber citations LOCALLY — the markers restart at `[1]` in
    every paragraph — so the number carries no meaning across the section and a
    whole-section alignment can verify nothing at all. What survives is the
    order inside a paragraph, and a paragraph is small enough that equal counts
    are evidence rather than coincidence.

    Nested subsections belong to their parent: the page splits a section into
    `IV-A`, `IV-B`, while the source's section IS the whole thing.

    Paragraphs with no citation are dropped from both sides, since they cannot
    be aligned against anything and keeping them would throw the two sequences
    out of step.
    """
    by_id = anchor_numbers(html)
    marks = [(m.start(), m.group(1)) for m in _TOP_SECTION.finditer(html)]
    bounds = [m[0] for m in marks] + [len(html)]
    out = {}
    for i, (pos, sid) in enumerate(marks):
        body = html[pos:bounds[i + 1]]
        title = re.search(r'<h2[^>]*>(.*?)</h2>', body, re.S | re.I)
        key = vs.section_key(ef._clean(title.group(1))) if title else None
        if not key:
            continue
        paras = []
        for para in _LTX_PARA.findall(body):
            nums = [by_id.get(int(x), int(x)) for x in _ANCHOR.findall(para)]
            if nums:
                paras.append(nums)
        if paras:
            out.setdefault(key, []).extend(paras)
    return out


def align_paragraphs(page_paras: list, source_paras: list) -> list:
    """Map each page paragraph's citations onto the source's, or give up on it.

    Args:
        page_paras: Per paragraph, the `(block id, number)` slots as the page
          writes them.
        source_paras: Per paragraph, the reference numbers the source cites.

    Returns:
        Per page paragraph, the slots rewritten to the source's numbers — empty
        for a paragraph whose count does not match, and empty overall when the
        two sides do not even have the same number of paragraphs, since one
        paragraph split or merged in translation puts everything after it out of
        step and a count that then matches matches by accident.
    """
    if not page_paras or len(page_paras) != len(source_paras):
        return []
    mapped = []
    for slots, want in zip(page_paras, source_paras):
        if len(slots) != len(want):
            mapped.append([])
            continue
        mapped.append([(bid, true) for (bid, _old), true in zip(slots, want)])
    return mapped


def page_citation_slots(blocks: list) -> dict:
    """{section_key: [(block, span_index, group_text) ...]} in reading order."""
    out, cur = {}, None
    for b in blocks:
        if HEADING_LEVEL.get(b["type"]):
            cur = vs.section_key(block_text(b))
            continue
        if cur is None or b["type"] not in vs.BODY_TYPES:
            continue
        for m in _CITE.finditer(block_text(b)):
            for num in expand(m.group(1)):
                out.setdefault(cur, []).append((b["id"], num))
    return out


def source_key_for(key: str, source_keys):
    """The source section this page section belongs to, or None.

    The source numbers its sections at the top level — `IV` — while the
    translated page carries the subsections it is made of: `IV-A`, `IV-B`. Pairing
    on the exact key alone therefore matched nothing on such a paper, and every
    section was skipped: the reference list went in and not one citation was
    linked.

    Args:
        key: A section key as it appears on the page.
        source_keys: The keys the source provides.

    Returns:
        The matching source key, trying the key itself first and then dropping
        one trailing component at a time, or None when nothing matches.
    """
    while key:
        if key in source_keys:
            return key
        cut = max(key.rfind('-'), key.rfind('.'))
        if cut <= 0:
            return None
        key = key[:cut]
    return None


def fold_slots(slots: dict, source_keys) -> dict:
    """Regroup a page's citation slots under the source sections they belong to.

    Subsections are contiguous and in reading order, so a parent's citation
    sequence is simply its own slots followed by its subsections' — which is
    exactly what the source records for that section. A page section the source
    does not have at all is dropped rather than kept: it could never be paired,
    and carrying it would only report a skip that means nothing.
    """
    folded = {}
    for key, page_slots in slots.items():
        owner = source_key_for(key, source_keys)
        if owner is None:
            continue
        folded.setdefault(owner, []).extend(page_slots)
    return folded


def page_citation_paragraphs(blocks: list) -> dict:
    """{section_key: [[(block id, number), ...] per paragraph]} in reading order.

    The paragraph-level twin of `page_citation_slots`. Subsections fold into
    their parent, because that is the unit the source records.
    """
    out, cur = {}, None
    for b in blocks:
        if HEADING_LEVEL.get(b["type"]):
            cur = vs.section_key(block_text(b))
            continue
        if cur is None or b["type"] not in vs.BODY_TYPES:
            continue
        slots = [(b["id"], num) for m in _CITE.finditer(block_text(b))
                 for num in expand(m.group(1))]
        if slots:
            out.setdefault(cur, []).append(slots)
    return out


def citation_shortfall(slots: dict, source_count: int):
    """A sentence for a page whose body lost the citations the source has.

    `slots_linked: 0` reads as "the linker failed". On one paper it meant the
    opposite: the translation had dropped every citation marker, so there was
    nothing to link and no amount of alignment would have helped. The report has
    to tell those two apart, because the fix for one is a code change and the fix
    for the other is a re-translation.
    """
    if slots or not source_count:
        return None
    return f"body has no citations ({source_count} in source)"


def reference_headings(blocks: list) -> list:
    """Ids of every heading this tool wrote to open a reference list.

    Matched on the heading text ALONE, deliberately. `_find_refs_heading` below
    also inspects the body, which is right for locating the boundary and wrong
    for deciding whether one already exists: recognition of the entries is the
    fragile half, and when it fails the tool cannot see its own work.
    """
    want = REFS_HEADING.strip().lower()
    return [b["id"] for b in blocks
            if HEADING_LEVEL.get(b["type"])
            and block_text(b).strip().lower() == want]


def may_inject_references(blocks: list) -> bool:
    """Is it safe to append a reference list to this page?

    Only when there is not one already. The injector used to refuse only when it
    RECOGNISED its own list — heading text plus a body that parses as entries —
    so a single unfamiliar label style made it blind to its own work and it
    appended another copy on every healer cycle. One page reached thirty-seven
    copies of its bibliography and nothing else.

    This answer does not depend on parsing the entries at all, so no future
    label style can bring the runaway back.
    """
    return not reference_headings(blocks)


def _find_refs_heading(blocks: list):
    """The id of a References heading this tool wrote, or None.

    Recognised by its BODY, not its title: every entry we write opens with `[N] `
    and holds no Korean. A translated back-matter section — the thing
    `strip_backmatter` exists to remove — never looks like that.
    """
    for i, b in enumerate(blocks):
        if not HEADING_LEVEL.get(b["type"]):
            continue
        if block_text(b).strip().lower() != REFS_HEADING.lower():
            continue
        body = [x for x in blocks[i + 1:] if x["type"] == "paragraph"]
        if body and reference_section.looks_like_list(body):
            return b["id"], [x["id"] for x in blocks[i + 1:]]
    return None


def own_unread_list(blocks: list, entries: list, readable: bool = False):
    """(heading id, entry ids) of a list this tool wrote but cannot read, or None.

    `_find_refs_heading` recognises a list by its labels. A list an older writer
    put out with malformed labels is invisible to it, and `may_inject_references`
    then rightly refuses to add a second one. Back-matter stripping removes such
    a list only while it is under half the page, so a long one stayed for good,
    and everything else read it as body.

    This reads the TEXT instead. Each entry was written as `[<label>] <the
    source's entry text>`, verbatim and in English, and a translated bibliography
    does not match that. Only the heading and the paragraphs that match are
    returned, so nothing else under the heading is touched.

    A list the boundary still reads is not one of these. `_find_refs_heading`
    counts paragraphs to the end of the page, so it misses a readable list with
    a translation appended below it; replacing that one moved the list and left
    links already in the body pointing at the archived copy.

    Args:
        blocks: The page's top-level blocks.
        entries: The bibliography as parsed from the source.
        readable: Return such a list as well. `--force` rebuilds whatever list
            this tool wrote, and without it would append a second.
    """
    texts = {e["text"] for e in entries}

    def written_by_us(text: str) -> bool:
        at = text.find("] ") if text.startswith("[") else -1
        while at != -1:
            rest = text[at + 2:]
            # 2000 characters is where the writer cut a long entry off.
            if rest and (rest in texts or (
                    len(text) >= 2000 and any(t.startswith(rest) for t in texts))):
                return True
            at = text.find("] ", at + 1)
        return False

    ours = set(reference_headings(blocks))
    read = {start for start, _end in reference_section.list_spans(blocks)}
    for i, b in enumerate(blocks):
        if b["id"] not in ours or (i in read and not readable):
            continue
        run = []
        for x in blocks[i + 1:]:
            if HEADING_LEVEL.get(x["type"]):
                break
            if x["type"] == "paragraph" and block_text(x).strip():
                run.append(x)
        mine = [x["id"] for x in run if written_by_us(block_text(x))]
        if mine and len(mine) >= reference_section.ENTRY_SHARE * len(run):
            return b["id"], mine
    return None


def _archive(ids: list) -> list:
    """Archive these blocks in order, stopping at the first that fails.

    Returns:
        The ids still live, the failing one first; empty when all were archived.
    """
    for i, bid in enumerate(ids):
        try:
            notion_api.archive_block(bid)
        except notion_api.NotionError:
            return ids[i:]
    return []


_LABEL = re.compile(r"^.*?[\[(]\d{4}[a-z]?[\])]\s*")
_CONNECTOR = {"and", "others", "et", "al", "van", "von", "de", "der", "den", "di",
              "da", "el", "bin", "ibn", "jr", "sr", "the"}


def _is_author_list(seg: str) -> bool:
    """Is this sentence the entry's author list rather than its title?

    Every word is either capitalised or a name connector. A title fails this on
    its very first ordinary word — "High-resolution image synthesis…",
    "Gpt-4 technical report", "Attention is all you need" — while an author list
    of any length passes, single-author entries ("Qiang Liu") included. Counting
    commas does not work: a one-author entry has none.
    """
    words = [w for w in re.split(r"[\s,]+", seg.strip()) if w]
    if not words:
        return False
    # A SHARE, not "every word". Requiring all of them failed on two things that
    # are everywhere in a bibliography: the `et al.` that ends a long author list,
    # and names LaTeXML splits mid-ligature (`Ł ukasz` -> a stray lowercase word).
    # Titles are nowhere near the threshold — "Attention is all you need" scores
    # 0.2 and "Gpt-4 technical report" 0.33, against 0.93+ for an author list.
    # No length cap either: author lists here run to hundreds of names.
    named = sum(1 for w in words if w[0].isupper() or w.lower().strip(".") in _CONNECTOR)
    return named >= 0.85 * len(words)


def title_slug(entry: str) -> str:
    """The cited paper's TITLE, as a URL slug.

    Notion has no way to give a link a tooltip — hovering shows the raw URL, and
    the API cannot say otherwise: `link_mention` and `link_preview` mentions are
    read-only (creating one returns 400, and the error enumerates the only
    creatable kinds: user, date, page, database, template_mention, custom_emoji),
    while `plain_text` is computed and silently ignored on write.

    But a Notion address is `notion.so/<slug>-<32-hex-id>` and the slug is
    decorative — it is how every Notion URL carries its page name. Putting the
    paper's title there makes the hover text READ as the title while the link
    still resolves to the same block. A bibliography entry opens with its
    `Author et al. [YEAR]` label, then the full author list, then the title.
    """
    text = _LABEL.sub("", entry or "").strip()
    parts = text.split(". ")
    # At most two leading segments, so a mis-read can never eat a whole entry.
    for _ in range(2):
        if len(parts) > 1 and _is_author_list(parts[0]):
            parts = parts[1:]
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ". ".join(parts)).strip("-")[:70].strip("-")
    return slug or "reference"


def _link(page_id: str, block_id: str, entry: str = "") -> str:
    return (f"https://www.notion.so/{title_slug(entry)}-{page_id.replace('-', '')}"
            f"#{block_id.replace('-', '')}")


class UnreadableList(ValueError):
    """The list would not be recognised as a reference list once written."""


class ListCutShortError(RuntimeError):
    """The reference list's append failed.

    Attributes:
        landed: How many of its entries are known to be on the page.
    """

    def __init__(self, landed: int, total: int, cause: notion_api.NotionError):
        # `Exception.__str__` is the cause's text without its count of
        # children landed.
        super().__init__(f"{landed} of {total} reference entries known to have "
                         f"landed: {Exception.__str__(cause)}")
        self.landed = landed


CUT_LISTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "cut_lists")


def _record_path(page_id: str) -> str:
    """The file holding page `page_id`'s `cut_record`."""
    return os.path.join(CUT_LISTS_DIR, page_id.replace("-", "") + ".json")


def cut_record(page_id: str):
    """The record a failed append left of page `page_id`'s reference list
    cut short: {"page": the page id, "landed": the entries known to have
    landed}; None when there is none."""
    try:
        with open(_record_path(page_id)) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _write_record(page_id: str, landed: int) -> None:
    """Writes page `page_id`'s `cut_record` whole, through a file beside it
    renamed over its name."""
    os.makedirs(CUT_LISTS_DIR, exist_ok=True)
    path = _record_path(page_id)
    with open(path + ".tmp", "w") as f:
        json.dump({"page": page_id, "landed": landed}, f)
    os.replace(path + ".tmp", path)


def _drop_record(page_id: str) -> None:
    os.remove(_record_path(page_id))


def written_label(entry: dict) -> str:
    """The label an entry is written under: its own, or else its number.

    Its own whenever the boundary reads it as a label, which every style in use
    does. A label it would refuse (longer than a label may be, with no digit, a
    corporate name over six letters) is written as the entry's number. The
    boundary decides whether the list is ours by its labels, so a list it cannot
    read is archived by back-matter stripping and written again by the healer,
    every cycle.
    """
    label = entry.get("label") or str(entry["num"])
    return label if reference_section.is_label(label) else str(entry["num"])


def entry_texts(entries: list) -> list:
    """The paragraph `inject_references` writes for each entry."""
    return [f"[{written_label(e)}] {e['text']}"[:2000] for e in entries]


def list_is_recognised(entries: list) -> bool:
    """Would the boundary read the list written for these entries as one?

    `written_label` makes every label readable. What can still fail is the
    text, which is the source's own: an English bibliography can give an
    author's name in Hangul. A list of fewer than three entries never reads
    as one either.
    """
    return reference_section.looks_like_list(
        [{"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": text}]}}
         for text in entry_texts(entries)])


def inject_references(page_id: str, entries: list, apply: bool) -> dict:
    """Append the English reference list; return {num: block_id}.

    Raises:
        UnreadableList: the boundary would not recognise the list once it is
            written. Back-matter stripping would archive it as a translated
            bibliography and the healer would write it again, on every cycle. A
            copy count never sees that loop, because the old list is always gone
            before the new one arrives, so it is refused here, before the write.
        ListCutShortError: the append failed and the page does not hold
            every entry; it names how many entries landed.
    """
    if not list_is_recognised(entries):
        raise UnreadableList(f"{len(entries)} entries would not read as a "
                             f"reference list once written")
    blocks = [{"object": "block", "type": "heading_1",
               "heading_1": {"rich_text": [{"type": "text",
                                            "text": {"content": REFS_HEADING}}]}}]
    blocks += _paragraphs(entry_texts(entries))
    if not apply:
        return {}
    try:
        made = notion_api.append(page_id, blocks)
    except notion_api.NotionError as err:
        return _whole_list(page_id, entries, err, max(err.landed - 1, 0))
    return {e["num"]: blk["id"] for e, blk in zip(entries, made[1:])}


def _whole_list(page_id: str, entries: list, err: notion_api.NotionError,
                landed: int) -> dict:
    """{num: block_id} for every entry, read from the page, when `err` failed
    an append of the list as outcome unknown and the page holds every entry.

    Raises:
        ListCutShortError: `err` is another failure, or the page cannot be
            read or does not hold every entry; `landed` are known to be on
            it.
    """
    if isinstance(err, notion_api.OutcomeUnknown):
        try:
            listed, _why = list_state(notion_api.children(page_id), entries)
        except notion_api.NotionError:
            listed = None
        if listed and len(listed) == len(entries):
            return {e["num"]: b["id"] for e, b in zip(entries, listed)}
    raise ListCutShortError(landed, len(entries), err) from err


def _paragraphs(texts: list) -> list:
    """A paragraph of each of `texts`, as a write takes it."""
    return [{"object": "block", "type": "paragraph",
             "paragraph": {"rich_text": [{"type": "text",
                                          "text": {"content": text}}]}}
            for text in texts]


def list_state(blocks: list, entries: list) -> tuple:
    """Reads the paragraphs directly below the page's References heading, up
    to the first block of another kind, against `entries`.

    Returns:
        (listed, None) when they are the first of `entries` as `entry_texts`
        writes them, one or more, all or fewer with none of the rest
        anywhere below the heading; `listed` are their blocks. (None, why)
        otherwise, `why` saying what the page holds instead.
    """
    heads = reference_headings(blocks)
    if not heads:
        return None, "no References heading"
    if len(heads) > 1:
        return None, f"{len(heads)} References headings"
    at = next(i for i, b in enumerate(blocks) if b["id"] == heads[0])
    listed = list(itertools.takewhile(lambda b: b["type"] == "paragraph",
                                      blocks[at + 1:]))
    got, texts = [block_text(b) for b in listed], entry_texts(entries)
    if not got or got != texts[:len(got)]:
        return None, ("the paragraphs below the heading are not the first "
                      "entries as written")
    if {block_text(b) for b in blocks[at + 1:]} & set(texts[len(got):]):
        return None, "an entry missing from the list is already below it"
    return listed, None


def complete_references(page_id: str, entries: list, listed: list,
                        apply: bool) -> dict:
    """Append the entries `listed` lacks after its last block; return
    {num: block_id} for every entry.

    Args:
        listed: The blocks of the first entries, as `list_state` reads them.

    Raises:
        ListCutShortError: the append failed and the page does not hold
            every entry; it names how many entries landed.
    """
    if not apply:
        return {}
    have = len(listed)
    try:
        made = notion_api.append(page_id,
                                 _paragraphs(entry_texts(entries[have:])),
                                 after=listed[-1]["id"])
    except notion_api.NotionError as err:
        return _whole_list(page_id, entries, err, have + err.landed)
    return {e["num"]: b["id"] for e, b in zip(entries, listed + made)}


MAX_SPANS = 100


def coalesce(spans: list) -> list:
    """Merge adjacent unlinked text spans that share formatting.

    Linking a citation splits a paragraph into `[`, the number, `]` and the prose
    on either side — three extra spans per marker. Notion caps a block at 100
    rich_text spans, so a citation-dense paragraph blew past it: one had 32
    markers and produced 131 spans, and the PATCH failed with a 400 that aborted
    the whole run. The brackets carry no link, so they belong with the prose
    beside them; merging brings that paragraph to 65.
    """
    out = []
    for sp in spans:
        if (out and sp.get("type") == "text" and out[-1].get("type") == "text"
                and not (sp.get("text") or {}).get("link")
                and not (out[-1].get("text") or {}).get("link")
                and (sp.get("annotations") or {}) == (out[-1].get("annotations") or {})):
            out[-1] = dict(out[-1])
            out[-1]["text"] = dict(out[-1]["text"])
            out[-1]["text"]["content"] += sp["text"]["content"]
            continue
        out.append(sp)
    return out


# The pieces this pass itself emits around a citation: the brackets, the number,
# and the separator inside a group. Nothing else in a paper looks like this.
_OUR_PIECE = re.compile(r"^(?:\[|\]|,\s*|\d+)$")


def clear_citation_links(spans: list) -> list:
    """Drop links from the citation pieces this pass wrote, keeping everyone
    else's.

    Rebuilding the reference list gives every entry a new block, so the links
    already in the body point at blocks that were just archived — which looks
    exactly like working links until one is clicked. The numeric path skipped
    any span that already carried a link, so a relink could never repair them.

    A link someone put on a phrase by hand is left alone: only a span that IS
    one of our own pieces is cleared.
    """
    out = []
    for span in spans or ():
        text = (span.get("text") or {}).get("content", "")
        if span.get("type") == "text" and _OUR_PIECE.match(text) and (
                span.get("href") or (span.get("text") or {}).get("link")):
            span = dict(span, href=None,
                        text=dict(span.get("text") or {}, link=None))
        out.append(span)
    return out


def _link_spans(block: dict, mapping: list, page_id: str, ref_ids: dict,
                   entries: dict = None) -> list:
    """New rich_text for `block`, consuming `mapping` (true numbers, in order).

    Splits only TEXT spans. An equation span is left untouched — its `plain_text`
    is its expression, and a bracket in a formula is not a citation.
    """
    kind = block["type"]
    spans, out = block[kind].get("rich_text", []), []
    for sp in spans:
        if sp.get("type") != "text":
            out.append(sp)
            continue
        text, pos = sp["text"]["content"], 0
        for m in _CITE.finditer(text):
            toks = expand(m.group(1))
            if len(mapping) < len(toks):
                continue                       # ran out: leave the rest untouched
            true = [mapping.pop(0) for _ in toks]
            if pos < m.start():
                out.append(_clone(sp, text[pos:m.start()]))
            out.append(_clone(sp, "["))
            for j, n in enumerate(true):
                if j:
                    out.append(_clone(sp, ", "))
                out.append(_clone(sp, str(n),
                                  link=(_link(page_id, ref_ids[n], (entries or {}).get(n, ""))
                                        if n in ref_ids else None)))
            out.append(_clone(sp, "]"))
            pos = m.end()
        if pos < len(text):
            out.append(_clone(sp, text[pos:]))
    return coalesce(out)


def _rewrite_block(block: dict, mapping: list, page_id: str, ref_ids: dict,
                   entries: dict = None) -> list:
    """The block's spans with its citations linked, within Notion's span limit.

    A block holds at most `MAX_SPANS` rich_text pieces and linking one citation
    costs several, so a related-work paragraph citing fifty works cannot have all
    of them linked however the spans are merged. Raising on it aborted the entire
    page: every other paragraph lost its links too, over one paragraph nobody
    could have linked anyway.

    It now links as many as fit, earliest first, and leaves the rest as the plain
    text they already were. The text itself is never touched — this pass links,
    it does not rewrite what the paper says.
    """
    kind = block.get("type")
    payload = dict(block.get(kind) or {})
    # Clearing the links is not enough: the previous pass left the marker
    # split across `[`, the number and `]`, and the citation pattern is
    # matched WITHIN a span — so a split marker is invisible and a relink
    # finds nothing to do. Merging them back is what makes it visible.
    payload["rich_text"] = coalesce(
        clear_citation_links(payload.get("rich_text")))
    block = dict(block, **{kind: payload})
    allowed = len(mapping)
    while True:
        out = _link_spans(block, list(mapping[:allowed]), page_id, ref_ids,
                          entries)
        if len(out) <= MAX_SPANS or allowed <= 0:
            return out
        allowed -= 1


def _spans_text(spans: list) -> str:
    """Every character a rich_text list renders, links and formatting aside."""
    out = []
    for span in spans or ():
        if span.get("type") == "equation":
            out.append(span.get("plain_text")
                       or (span.get("equation") or {}).get("expression", ""))
        else:
            out.append(span.get("plain_text")
                       or (span.get("text") or {}).get("content", ""))
    return "".join(out)


def same_text(before: list, after: list) -> bool:
    """Do these two rich_text lists render the same characters?

    Splitting a span to link part of it is the whole point of this pass, so the
    pieces are expected to differ; only the characters must not.
    """
    return _spans_text(before) == _spans_text(after)


# Every citation group, whatever numbers are inside it. The numeric path
# rewrites those numbers on purpose, so they are the one thing it may change.
_CITE_GROUP = _CITE


def same_prose(before: list, after: list) -> bool:
    """Is everything except the citation numbers unchanged?

    The numeric path does not only link: it REWRITES each citation to the
    source's number, which is the repair a translation with renumbered citations
    needs. So "the text is identical" is the wrong invariant there — it would
    refuse the pass's own purpose. What must hold is that nothing else moved,
    and that a citation is still a citation.
    """
    blank = lambda spans: _CITE_GROUP.sub("[#]", _spans_text(spans))
    return blank(before) == blank(after)


def check_prose_only(before: list, after: list, block_id: str) -> None:
    """Refuse a rewrite that changed anything but the citation numbers.

    Raises:
        ValueError: If the prose around the citations differs.
    """
    if not same_prose(before, after):
        raise ValueError(f"prose changed in {block_id}; refusing to write")


def check_link_only(before: list, after: list, block_id: str) -> None:
    """Refuse to write a rebuild that changed the text.

    This pass rebuilds every span in a block to attach links, so a bug there
    rewrites the paper silently — and it writes to a page a person is reading and
    editing. Two of the three linking paths already refused; the numeric one,
    which runs on most papers, wrote whatever it built.

    Raises:
        ValueError: If the rebuilt spans do not render the original text.
    """
    if not same_text(before, after):
        raise ValueError(f"text changed in {block_id}; refusing to write")


def _clone(span: dict, content: str, link=None) -> dict:
    """A copy of `span` carrying `content`, keeping its formatting AND its link.

    Carrying the link matters more than it looks. A rewrite rebuilds every span in
    the block, so dropping it silently unlinked everything the previous pass had
    linked — and once a citation IS linked its number sits in its own span, so
    `[49]` no longer appears whole inside any single span and the rewriter cannot
    even see it to re-link. Two sections then took turns: each run linked one and
    stripped the other, forever.
    """
    new = {"type": "text", "text": {"content": content[:2000]},
           "annotations": dict(span.get("annotations") or {})}
    keep = (span.get("text") or {}).get("link") or (
        {"url": span["href"]} if span.get("href") else None)
    if link:
        new["text"]["link"] = {"url": link}
    elif keep:
        new["text"]["link"] = dict(keep)
    return new


def link_page(page_id: str, arxiv_id: str = None, apply: bool = False,
              force: bool = False, relink: bool = False,
              blocks: list = None) -> dict:
    """Place the source's reference list on a page and link its citations.

    `blocks` is the page's top-level blocks when the caller has already read
    them (`heal_references` does, to date an old row's translation); otherwise
    they are fetched here.
    """
    rep = {"page": page_id, "entries": 0, "sections_linked": 0,
           "sections_skipped": 0, "slots_linked": 0, "refs": "kept"}
    # Cheap exit FIRST. This runs on the 5-minute healer against every recently
    # edited page, and fetching the paper's HTML to discover there is nothing to do
    # would put a network round-trip on each of them, every cycle.
    if blocks is None:
        blocks = notion_api.children(page_id)
    record = cut_record(page_id)
    found = _find_refs_heading(blocks)
    # `relink` re-runs the citation pass over an existing reference list, which is
    # how an improvement to the alignment reaches pages that were already built.
    if not force and not relink and found and not record:
        rep["refs"] = "already present"
        return rep
    # Placed before the text has all arrived, the list ends up ABOVE the rest of it:
    # the translation is appended to the end of the page, and everything that reads
    # the body (`reference_section.body_blocks`) then sees none of what follows.
    # So wait for a body, as the figure and table injectors do, and for the page
    # not to read as a fragment beside its figures — the judgement a processing
    # request makes. An upload that pauses for longer than the healer's quiet
    # window can still get its list early; nothing here can tell a pause from an end.
    import collect_papers
    if not force and not relink and (
            not ef._has_body_to_anchor(blocks)
            or collect_papers.classify_translation(blocks) != "TRANSLATED"):
        rep["deferred"] = "the translation is not on the page yet"
        return rep
    arxiv_id = arxiv_id or ef.arxiv_id_from_page(page_id)
    if not arxiv_id:
        rep["error"] = "no arxiv id"
        return rep
    html, _src = fetch_source(arxiv_id)
    if not html:
        rep["error"] = "no HTML source"
        return rep
    entries = parse_bibliography(html)
    rep["entries"] = len(entries)
    if not entries:
        # "No bibliography" reads as a paper without references, so say it only
        # when that is true. Entries that are there and unread are a parser fault.
        rep["bibitems"] = len(_ANY_BIB_ITEM.findall(html))
        rep["error"] = (f"{rep['bibitems']} ltx_bibitem entries in source, none parsed"
                        if rep["bibitems"] else "no bibliography in source")
        return rep

    if record and not force:
        listed, why = list_state(blocks, entries)
        verb = "removed" if apply else "would be removed"
        if not listed:
            rep["record"] = f"{verb}: {why}; the page is left as it is"
        elif len(listed) < len(entries):
            try:
                ref_ids = complete_references(page_id, entries, listed, apply)
            except ListCutShortError as err:
                _write_record(page_id, err.landed)
                raise
            rep["refs"] = (f"{'completed' if apply else 'would complete'} "
                           f"{len(entries) - len(listed)} of {len(entries)}")
        else:
            ref_ids = {e["num"]: b["id"] for e, b in zip(entries, listed)}
            rep["refs"] = f"already present ({len(ref_ids)})"
            rep["record"] = f"{verb}: the list is whole"
        if apply:
            _drop_record(page_id)
        if not listed:
            return rep
    elif found and not force:
        by_id = {x["id"]: block_text(x) for x in blocks}
        ref_ids = ref_ids_from_texts({bid: by_id.get(bid, "") for bid in found[1]},
                                     entries)
        rep["refs"] = f"already present ({len(ref_ids)})"
    else:
        # The list to take down first: the one `--force` rebuilds, or one this
        # tool wrote in a form nothing reads any more. The second is replaced
        # without `--force`, because nothing else will ever remove it.
        old = found or own_unread_list(blocks, entries, readable=force)
        if not old and not may_inject_references(blocks) and not force:
            # A list is already there even if its entries did not parse. Appending
            # a second one is how a page runs away; refuse and say so.
            rep["refs"] = "already present (unparsed)"
            rep["warning"] = ("a reference heading is already on the page but its "
                              "entries were not recognised; refusing to append")
            return rep
        if not list_is_recognised(entries):
            # Checked before anything is archived, so `--force` cannot trade a
            # list for nothing.
            rep["refs"] = "not written"
            rep["warning"] = ("the list would not read as a reference list once "
                              "written: back-matter stripping would archive it and "
                              "this would write it again, every cycle")
            return rep
        if old:
            rep["replaced"] = 1 + len(old[1])
        if old and apply:
            # The heading goes last: if an archive fails, the heading is still
            # there, so the next run finds what is left and finishes the job.
            left = _archive(old[1] + [old[0]])
            if left:
                # Writing anyway would leave two lists on the page.
                rep["error"] = (f"archiving the old list stopped with {len(left)} "
                                f"block(s) left; nothing written")
                return rep
            blocks = notion_api.children(page_id)
        try:
            ref_ids = inject_references(page_id, entries, apply)
        except ListCutShortError as err:
            _write_record(page_id, err.landed)
            raise
        rep["refs"] = f"{'injected' if apply else 'would inject'} {len(entries)}"

    src = source_citation_sequence(html)
    slots = fold_slots(page_citation_slots(blocks), set(src))
    # The paragraph-level reading is the fallback for a section the whole-section
    # alignment cannot verify — which is every section of a paper whose citations
    # were renumbered per paragraph, and those pages currently get nothing.
    src_paras = source_citation_paragraphs(html)
    page_paras = fold_slots(page_citation_paragraphs(blocks), set(src_paras))
    shortfall = citation_shortfall(slots, sum(len(v) for v in src.values()))
    if shortfall:
        rep["warning"] = shortfall
    plan = {}
    for key, page_slots in slots.items():
        want = src.get(key)
        if not want or len(want) != len(page_slots):
            by_para = align_paragraphs(page_paras.get(key, []),
                                       src_paras.get(key, []))
            recovered = [pair for para in by_para for pair in para]
            if recovered:
                plan[key] = ([(bid, 0) for bid, _ in recovered],
                             [true for _, true in recovered])
                rep.setdefault("by_paragraph", {})[key] = len(recovered)
                continue
            rep["sections_skipped"] += 1
            continue
        # Equal counts are necessary, not sufficient. The translation renumbers a
        # section 1..N, so a number that recurs must resolve to the SAME source
        # reference every time — and where it does not, the alignment has slipped
        # and everything past that point is guesswork. One introduction matched on
        # count (25 = 25) while its closing group mapped [5] to two different
        # works. So take the longest PREFIX over which the map stays a function,
        # and leave the rest of the section untouched.
        seen, cut = {}, len(page_slots)
        for i, ((_bid, num), true) in enumerate(zip(page_slots, want)):
            if seen.setdefault(num, true) != true:
                cut = i
                break
        if not cut:
            rep["sections_skipped"] += 1
            continue
        if cut < len(page_slots):
            rep.setdefault("partial", {})[key] = f"{cut}/{len(page_slots)}"
        plan[key] = (page_slots[:cut], want[:cut])
    rep["sections_linked"] = len(plan)

    entries_by_num = {e["num"]: e["text"] for e in entries}
    ay_index = author_year_index(entries)
    if not apply or not ref_ids:
        rep["would_link"] = {k: len(v[1]) for k, v in plan.items()}
        rep["author_year_index"] = len(ay_index)
        return rep

    for key, (page_slots, want) in plan.items():
        per_block = {}
        for (bid, _old), true in zip(page_slots, want):
            per_block.setdefault(bid, []).append(true)
        for bid, mapping in per_block.items():
            blk = next((x for x in blocks if x["id"] == bid), None)
            if not blk:
                continue
            rich = _rewrite_block(blk, list(mapping), page_id, ref_ids,
                                  {e["num"]: e["text"] for e in entries})
            check_prose_only((blk.get(blk["type"]) or {}).get("rich_text"),
                             rich, bid)
            try:
                notion_api.update_block(bid, {blk["type"]: {"rich_text": rich}})
                rep["slots_linked"] += len(mapping)
            except notion_api.NotionError as e:
                rep.setdefault("errors", []).append(f"{bid}: {type(e).__name__}")
    # An author-year paper has no numeric markers to align at all; its citations
    # are linked by name, exactly.
    rep["label_linked"] = link_labels(page_id, notion_api.children(page_id),
                                      entries, ref_ids, apply)
    rep["author_year_linked"] = link_author_year(
        page_id, notion_api.children(page_id), ay_index, ref_ids,
        entries_by_num, apply)
    return rep


# Only pages built since this landed get a reference list on the healer. The
# owner asked for it on NEW papers; back-filling 770 existing pages is a separate,
# explicit decision (run the CLI on a page to do one by hand).
#
# "Built" means translated, not created. A DB row is often a reading-list entry
# added months before the paper is sent, and the paper is translated into that
# old row, so the page's own `created_time` says nothing about the translation.
# Such a page is dated by the translation instead (`translated_at`).
HEAL_MAX_AGE_DAYS = 7

_HEADINGS = ("heading_1", "heading_2", "heading_3")
_DATED = _HEADINGS + ("paragraph",)


def _parse_time(stamp):
    """A Notion timestamp as an aware datetime, or None when it does not parse."""
    import datetime
    try:
        return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def translated_at(blocks: list, me):
    """When this integration put the translation on the page, or None.

    The earliest `created_time` among the headings and paragraphs this
    integration wrote and no person has edited since (`collect_papers._ours`).
    Only those count: the owner annotates rows with blocks of their own, and one
    written last week must not make a page translated long ago look new, nor one
    written long ago make a fresh translation look old. The EARLIEST, and
    paragraphs too, because the healers re-create headings on an old page: a
    promoted title or a split heading is a new block, and once every title on a
    page has been promoted only its paragraphs still carry the translation's date.
    Rows are created with no body, so an old paragraph of ours is an old
    translation. Saved Q&A is a callout, so it dates nothing. A page with no
    heading of ours is not one of our translations at all.

    Args:
        blocks: The page's top-level blocks, as the API returns them.
        me: This integration's user id; None means nothing is attributable.

    Returns:
        An aware datetime, or None when no heading on the page is this
        integration's.
    """
    import collect_papers
    ours = [b for b in blocks
            if b.get("type") in _DATED and collect_papers._ours(b, me)]
    if not any(b.get("type") in _HEADINGS for b in ours):
        return None
    stamps = [_parse_time(b.get("created_time")) for b in ours]
    stamps = [t for t in stamps if t is not None]
    return min(stamps) if stamps else None



# --- author-year papers -------------------------------------------------------
# Half the papers here do not cite by number at all: the body says
# "(Doe et al. 2022)" and the reference list is labelled "Doe et al. [2022]".
# The numeric path above can do nothing with that, so those pages got a reference
# list and not one working link — on one of them, 73 citations.
#
# This needs no alignment and makes no assumption: the label IS the citation. Name
# plus year identifies one entry, and the year's `a`/`b` suffix is what separates
# an author's two papers in the same year, so it is part of the key. A list can
# still give two works the same label (a corporate author's two reports of one
# year, with no suffix); such a key names neither, and is left unlinked.
# The label is bracketed in one paper and parenthesised in the next —
# "Belkhale et al. (2024)" and "Achiam et al. [2023]" are the same thing.
_AY_LABEL = re.compile(r"^(.+?)\s*[\[(](\d{4}[a-z]?)[\])]")
_AY_CITE = re.compile(
    r"([A-Z][\w.\-']*(?:\s+(?:and|&)\s+[A-Z][\w.\-']*)?(?:\s+et\s+al\.?)?)"
    r"[\s,]+(\d{4}[a-z]?)(?![\d])")


def label_pattern(labels: list):
    """A regex matching any of these citation labels where the body cites one.

    An alphabetic bibliography labels its entries `[ACDE12]`, and the body cites
    exactly that string, so the mapping is EXACT — none of the alignment
    guessing the numeric path needs. What varies is only spacing: the
    translation writes `[VSP+17]`, `[VSP + 17]` and `[ [RNSS18] ]` for the same
    citation, so whitespace inside the label is matched loosely while the label
    itself must match in full.

    Args:
        labels: The labels the bibliography defines.

    Returns:
        A compiled pattern whose group 1 is the label as the body wrote it. With
        no labels it matches nothing, rather than matching everything.
    """
    if not labels:
        return re.compile(r'(?!x)x')
    # Longest first, so `[VSP17]` cannot be claimed by a label that is a prefix
    # of it. The brackets around the group anchor both ends of the label.
    parts = [r'\s*'.join(re.escape(t) for t in label.split())
             for label in sorted(labels, key=len, reverse=True)]
    return re.compile(r'\[\s*(' + '|'.join(parts) + r')\s*\]')


def _ay_key(name: str, year: str) -> tuple:
    # Any run of whitespace is one space. Matching a literal space only, the
    # non-breaking one in `et&nbsp;al.` was dropped with the punctuation, so a
    # body that kept it keyed `doe etal` against the index's `doe et al`.
    words = re.sub(r"[^a-z0-9\s]", "", name.lower()).split()
    return (" ".join(words), year)


def author_year_index(entries: list) -> dict:
    """{(normalised name, year): reference number} from the bibliography labels.

    Read from the entry's LABEL, which is where its name and year are. The parser
    takes the label out of the entry's text, so the text opens with the full
    author list, and an index read from it came out empty on every natbib page:
    not one `(Doe et al., 2021)` in the body was linked.

    A key two entries share is left out. The body cites either work by the same
    words, so whichever entry the index kept, every citation of the other was
    linked to the wrong work.
    """
    out, shared = {}, set()
    for e in entries:
        m = _AY_LABEL.match(e.get("label") or "")
        if m:
            key = _ay_key(m.group(1), m.group(2))
            if key in out or key in shared:
                shared.add(key)
                out.pop(key, None)
            else:
                out[key] = e["num"]
    return out


def is_stale_citation(span: dict, page_id: str, index: dict, ref_ids: dict) -> bool:
    """Is this span an author-year citation linked to a block its entry has left?

    Rebuilding the list gives every entry a new block, and a linker that skips
    whatever is already linked leaves those citations pointing at archived
    blocks, which reads exactly like a working link until one is clicked.

    Only a span that IS one citation, linked into this page, qualifies. A link
    someone put on prose is theirs, and one already on its entry stays as it is.
    """
    if span.get("type") != "text":
        return False
    url = span.get("href") or ((span.get("text") or {}).get("link") or {}).get("url")
    if not url or f"{page_id.replace('-', '')}#" not in url:
        return False
    m = _AY_CITE.fullmatch((span.get("text") or {}).get("content", ""))
    num = index.get(_ay_key(m.group(1), m.group(2))) if m else None
    return num in ref_ids and not url.endswith("#" + ref_ids[num].replace("-", ""))


def link_author_year(page_id: str, blocks: list, index: dict, ref_ids: dict,
                     entries_by_num: dict, apply: bool) -> int:
    """Link every `Author et al. YEAR` in the body to its reference block."""
    linked = 0
    for b in body_blocks_of(blocks):
        kind = b["type"]
        spans = (b.get(kind) or {}).get("rich_text")
        if not spans:
            continue
        out, hits = [], 0
        for sp in spans:
            stale = is_stale_citation(sp, page_id, index, ref_ids)
            if sp.get("type") != "text" or (sp.get("href") and not stale):
                out.append(sp); continue
            if stale:                      # drop the old target before relinking
                sp = dict(sp, href=None, text=dict(sp.get("text") or {}, link=None))
            text, pos = sp["text"]["content"], 0
            for m in _AY_CITE.finditer(text):
                num = index.get(_ay_key(m.group(1), m.group(2)))
                if num is None or num not in ref_ids:
                    continue
                if pos < m.start():
                    out.append(_clone(sp, text[pos:m.start()]))
                out.append(_clone(sp, m.group(0),
                                  link=_link(page_id, ref_ids[num],
                                             entries_by_num.get(num, ""))))
                pos = m.end(); hits += 1
            if pos < len(text):
                out.append(_clone(sp, text[pos:]))
        if not hits:
            continue
        check_link_only(spans, out, b["id"])
        linked += hits
        if apply:
            notion_api.update_block(b["id"], {kind: {"rich_text": out}})
    return linked


def ref_ids_from_texts(texts: dict, entries: list) -> dict:
    """{entry number: block id} for reference blocks already on the page.

    Keyed on the marker each block opens with, because that is what the block
    has: matching on the number alone worked only for numeric bibliographies and
    silently found nothing for a paper whose entries are labelled by author
    initials — which read as "no references present" and rebuilt the list.

    Args:
        texts: {block id: the block's text}.
        entries: The bibliography as parsed from the source.

    Returns:
        The mapping, skipping any block whose marker no entry claims.
    """
    # Whitespace is dropped entirely on both sides: the source writes
    # `[VSP + 17]` and the translated body writes `[VSP+17]` for the same entry.
    tight = lambda text: re.sub(r"\s+", "", text)
    # Keyed on the label each entry was WRITTEN under, which is its number when
    # the boundary would not have read its own.
    by_label = {tight(written_label(e)): e["num"] for e in entries}
    # The boundary's own label grammar, so a label is read back exactly as it was
    # written: an inner `[2021]` closes the label, it does not end it early.
    found = {}
    for bid, text in texts.items():
        head = reference_section.entry_label(text)
        if head is None:
            continue
        num = by_label.get(tight(head))
        if num is not None:
            found[num] = bid
    return found


def is_stale_marker(span: dict, labels) -> bool:
    """Is this span a citation marker whose link needs re-pointing?

    Rebuilding the reference list gives every entry a new block, so the links
    already in the body point at blocks that are about to be archived. A linker
    that skips anything already linked would leave the whole body pointing at
    nothing — which reads exactly like the links working, until one is clicked.

    Only a span that IS the marker qualifies. A link someone put on ordinary
    prose is theirs and is left alone.
    """
    if span.get("type") != "text":
        return False
    linked = span.get("href") or (span.get("text") or {}).get("link")
    if not linked:
        return False
    text = (span.get("text") or {}).get("content", "").strip()
    return bool(text.startswith("[") and text.endswith("]")
                and " ".join(text[1:-1].split()) in labels)


def link_labels(page_id: str, blocks: list, entries: list, ref_ids: dict,
                apply: bool) -> int:
    """Link every `[ACDE12]` in the body to the entry that defines it.

    Only alphabetic labels go through here. A numeric bibliography is cited as
    `[7]`, which the numeric path already aligns section by section; a label is
    unique text, so it needs no alignment at all and cannot be mapped wrong.
    """
    by_label = {e["label"]: e for e in entries
                if e.get("label") and not e["label"].isdigit()}
    pattern = label_pattern(list(by_label))
    linked = 0
    for b in body_blocks_of(blocks):
        kind = b["type"]
        spans = (b.get(kind) or {}).get("rich_text")
        if not spans:
            continue
        out, hits = [], 0
        for sp in spans:
            stale = is_stale_marker(sp, set(by_label))
            if sp.get("type") != "text" or (sp.get("href") and not stale):
                out.append(sp)
                continue
            if stale:                      # drop the old target before relinking
                sp = dict(sp, href=None,
                          text=dict(sp.get("text") or {}, link=None))
            text, pos = sp["text"]["content"], 0
            for m in pattern.finditer(text):
                entry = by_label.get(" ".join(m.group(1).split()))
                if entry is None or entry["num"] not in ref_ids:
                    continue
                if pos < m.start():
                    out.append(_clone(sp, text[pos:m.start()]))
                out.append(_clone(sp, m.group(0),
                                  link=_link(page_id, ref_ids[entry["num"]],
                                             entry["text"])))
                pos = m.end()
                hits += 1
            if pos < len(text):
                out.append(_clone(sp, text[pos:]))
        if not hits:
            continue
        check_link_only(spans, out, b["id"])
        out = coalesce(out)
        linked += hits
        if apply:
            notion_api.update_block(b["id"], {kind: {"rich_text": out}})
    return linked


def body_blocks_of(blocks: list) -> list:
    return reference_section.body_blocks(blocks)


# What the healer is NOT told about. Each report below describes a healthy page
# and stays true cycle after cycle, so a line for it would repeat every few
# minutes and bury the line that matters. `link_page`'s return paths:
#   * `deferred`: the translation is not on the page yet. Carries no `error`.
#   * `refs: already present`: the list is there, the work is done. No `error`.
#   * `skipped` (from `_heal_references`): older than the healer's window.
#   * "no arxiv id": not an arXiv paper. `heal_figures` has already tried to
#     resolve an id from the title this cycle, so there is no source to read.
#   * "no HTML source": no render has a figure or a bibliography entry
#     (`fetch_source`). A PDF-only paper, for which arXiv rendered no HTML, or
#     one ar5iv could not convert. A fetch that failed reads the same and is
#     simply retried next cycle.
# Every other `error` is printed. That includes a source whose `ltx_bibitem`
# entries parse to none, which is how ids with a `\par` suffix went unseen, and
# a source with no entries at all, since a native render has been seen to drop
# the list that v1 carries.
_QUIET_ERRORS = frozenset({"no arxiv id", "no HTML source"})


def heal_references(page_id: str, apply: bool = False, created_time: str = None) -> dict:
    """Healer entry point — no-op on a page that already has its reference list.

    The healer reads only `slots_linked` from the report, so a source that could
    not be read looked exactly like a page with nothing to do. An error is
    therefore printed here, as one stderr line, unless it is one of the states
    above. The report is returned unchanged.
    """
    rep = _heal_references(page_id, apply=apply, created_time=created_time)
    if rep.get("error") and rep["error"] not in _QUIET_ERRORS:
        print(f"  {page_id}: REFS error {rep['error']}", file=sys.stderr)
    return rep


def _heal_references(page_id: str, apply: bool = False, created_time: str = None) -> dict:
    """`heal_references` without the line it prints on a failure."""
    if created_time is None:
        created_time = notion_api.page(page_id)["created_time"]
    if created_time:
        import datetime
        made = _parse_time(created_time)
        if made is None:
            return {"page": page_id, "skipped": "unparseable created_time"}
        now = datetime.datetime.now(datetime.timezone.utc)
        age = now - made
        # A page emptied for re-processing lost its list with the rest, and is being
        # built afresh like a new page, so it gets the list back like one — however
        # long ago the clear was, since the run that followed it may have failed.
        import collect_papers
        if age.days > HEAL_MAX_AGE_DAYS and not collect_papers.was_cleared(page_id):
            # An EMPTY row is never cleared, so a paper translated today into a
            # row added months ago reaches here; only the translation's own age
            # can tell it from a page translated long ago. The blocks read for
            # that are handed on, so the page is not fetched twice.
            blocks = notion_api.children(page_id)
            since = translated_at(blocks, collect_papers._me_id())
            if since is None or (now - since).days > HEAL_MAX_AGE_DAYS:
                return {"page": page_id, "skipped": f"page is {age.days}d old"}
            return link_page(page_id, apply=apply, blocks=blocks)
    return link_page(page_id, apply=apply)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--page", required=True)
    ap.add_argument("--arxiv")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true",
                    help="rebuild an existing reference section")
    ap.add_argument("--relink", action="store_true",
                    help="keep the reference list, re-run the citation linking")
    a = ap.parse_args()
    print(json.dumps(link_page(a.page, a.arxiv, apply=not a.dry_run,
                               force=a.force, relink=a.relink),
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
