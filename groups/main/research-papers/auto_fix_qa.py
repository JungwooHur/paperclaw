#!/usr/bin/env python3
"""Self-healer for paper Q&A callouts on Notion paper-DB pages.

Recurring problem: the agent keeps hand-rolling `PATCH /blocks/{paragraph}/children`
for Q&A saves instead of calling `save_qa_callout.py`, which leaves callouts
nested under random paragraphs and/or in the legacy default-color layout.
Four rounds of increasingly strict CLAUDE.md rules have not broken this habit,
so this script runs out-of-band (systemd timer) to self-heal the state.

For every paper page in $NOTION_RESEARCH_DB:
  1. Walk all blocks recursively to find callouts.
  2. A callout is "broken" if ANY of:
       - parent is not the page (it's nested under a paragraph/heading/etc.)
       - color is not gray_background
       - rich_text is non-empty (legacy question-in-callout format)
       - first child is not a toggle
  3. Extract question + answer children, rebuild as the toggle layout
     (gray 💡 callout → toggle(question) → answer blocks), place at the
     correct top-level position, delete the broken original.
  4. Section placement: look for a "<num>.<num>" prefix in the question;
     otherwise use the paper-page children order and put it after the
     section heading that most literally contains a question keyword.
     Fall back: append at end of page.

Safe to run repeatedly — well-formed callouts are skipped.

Env: NOTION_TOKEN, NOTION_RESEARCH_DB
Usage: python3 auto_fix_qa.py [--page PAGE_ID] [--dry-run]
"""
from __future__ import annotations
import argparse, json, os, re, sys
import traceback

import notion_api


def block_text(b: dict) -> str:
    t = b["type"]
    rts = b.get(t, {}).get("rich_text", [])
    return "".join(r["plain_text"] for r in rts)


HEADING_LEVEL = {"heading_1": 1, "heading_2": 2, "heading_3": 3}


def strip_block(b: dict) -> dict:
    """Clone a block tree (sans ids/timestamps) for re-creation."""
    t = b["type"]
    src = b[t]
    clean: dict = {"object": "block", "type": t, t: {}}
    if "rich_text" in src:
        clean[t]["rich_text"] = [
            {"type": "text", "text": {"content": r["plain_text"]},
             **({"annotations": r["annotations"]} if r.get("annotations") else {})}
            for r in src["rich_text"]
        ]
    if t == "callout":
        clean[t]["icon"] = src.get("icon", {"type": "emoji", "emoji": "💡"})
        clean[t]["color"] = src.get("color", "default")
    elif t == "code":
        clean[t]["language"] = src.get("language") or "plain text"
    elif t == "image":
        clean[t].update({k: v for k, v in src.items() if k in ("external", "file", "caption")})
    return clean


def clone_with_children(b: dict) -> dict:
    c = strip_block(b)
    if b.get("has_children"):
        c[b["type"]]["children"] = [
            clone_with_children(k) for k in notion_api.children(b["id"])]
    return c


def _well_formed_toggle(b: dict, is_top_level: bool) -> dict | None:
    """The question toggle of a well-formed Q&A callout, else None."""
    if b["type"] != "callout":
        return None
    co = b["callout"]
    if not is_top_level:
        return None
    if co.get("color") != "gray_background":
        return None
    if block_text(b):
        return None
    # Must have exactly a toggle as the single child
    if not b.get("has_children"):
        return None
    kids = notion_api.children(b["id"])
    if len(kids) < 1 or kids[0]["type"] != "toggle":
        return None
    return kids[0]


def is_well_formed_qa_callout(b: dict, is_top_level: bool) -> bool:
    return _well_formed_toggle(b, is_top_level) is not None


def find_qa_callouts(page_id: str) -> list[tuple[dict, str, str | None]]:
    """Return list of (callout_block, parent_id, top_level_ancestor_id).

    top_level_ancestor_id is the id of the top-level block on the page that
    contains this callout (or the callout itself if it's already top-level).
    When a callout is nested (e.g. under a paragraph — the classic recurring
    bug), this lets us place the replacement right after that top-level
    ancestor, so the Q&A stays in the section the agent was aiming at
    instead of drifting to the page end when the text heuristic fails.
    """
    out: list[tuple[dict, str, str | None]] = []

    def walk(pid: str, top_ancestor: str | None):
        for b in notion_api.children(pid):
            # the outermost block under the page IS its own top-level ancestor
            self_top = top_ancestor if top_ancestor is not None else b["id"]
            if b["type"] == "callout":
                text = block_text(b)
                first_kid_type = None
                if b.get("has_children"):
                    first = notion_api.children(b["id"])
                    if first:
                        first_kid_type = first[0]["type"]
                if (text.strip().startswith(("Q:", "Q ", "질문"))
                        or (first_kid_type == "toggle")):
                    out.append((b, pid, self_top))
            if b.get("has_children") and b["type"] != "callout":
                walk(b["id"], self_top)
    walk(page_id, None)
    return out


def _question_and_answer_blocks(callout: dict) -> tuple[str, list[dict]]:
    """Return (question_text, answer blocks as Notion gave them), any layout."""
    co_text = block_text(callout)
    kids = (notion_api.children(callout["id"]) if callout.get("has_children")
            else [])

    if kids and kids[0]["type"] == "toggle":
        toggle = kids[0]
        question = block_text(toggle).strip()
        ans_kids = (notion_api.children(toggle["id"])
                    if toggle.get("has_children") else [])
        return question, ans_kids

    # Legacy: question in callout rich_text, answers are direct children
    return co_text.strip(), kids


def extract_question_and_answer(callout: dict) -> tuple[str, list[dict]]:
    """Return (question_text, answer_children_clones) regardless of layout."""
    question, kids = _question_and_answer_blocks(callout)
    return question, [clone_with_children(k) for k in kids]


# Block types whose content the API does not show, so two of them can hold
# different things and still read the same.
_OPAQUE_TYPES = {"unsupported"}


def _content(blocks: list[dict]) -> list | None:
    """Everything a block tree holds, children included; None if not all shown.

    The whole payload counts, not only its text: an equation's expression, an
    image's url and caption, a block's type and its styling are not text, and a
    copy that lacks them has lost them.
    """
    out = []
    for b in blocks:
        t = b["type"]
        if t in _OPAQUE_TYPES:
            return None
        kids = (_content(notion_api.children(b["id"])) if b.get("has_children")
                else [])
        if kids is None:
            return None
        out.append((t, json.dumps(b.get(t), sort_keys=True), kids))
    return out


def _has_landed_copy(question: str, answer: list[dict],
                     toggles: list[dict]) -> bool:
    """Does a well-formed Q&A on the page already hold exactly this one?

    An insert that Notion applied but answered with a 5xx or a timeout leaves
    its rebuilt copy beside the original, and nothing in that run can tell it
    landed. The next run meets both, and removes the original instead of
    inserting a second copy.

    Only a Q&A asking the same question is read, so the other answers on the
    page cost no request and one that cannot be read blocks nothing. A copy
    that cannot be read is no proof, and neither is one that differs in
    anything at all: the original is then rebuilt, because a duplicate can be
    removed and an archived answer cannot be restored.

    Args:
        question: The broken callout's question.
        answer: Its answer blocks, as Notion gave them.
        toggles: The question toggle of each well-formed Q&A on the page.
    """
    asked = question[:2000].strip()
    same = [t for t in toggles if block_text(t).strip() == asked]
    if not same:
        return False
    try:
        mine = _content(answer)
        if mine is None:
            return False
        for toggle in same:
            kids = (notion_api.children(toggle["id"])
                    if toggle.get("has_children") else [])
            if _content(kids) == mine:
                return True
    except notion_api.NotionError as e:
        print(f"    cannot compare with a copy: {type(e).__name__} {e}",
              file=sys.stderr)
    return False


def build_toggle_callout(question: str, answer_children: list[dict]) -> dict:
    return {
        "object": "block",
        "type": "callout",
        "callout": {
            "icon": {"type": "emoji", "emoji": "💡"},
            "color": "gray_background",
            "rich_text": [],
            "children": [{
                "object": "block",
                "type": "toggle",
                "toggle": {
                    "rich_text": [{"type": "text", "text": {"content": question[:2000]}}],
                    "children": answer_children,
                },
            }],
        },
    }


# `\b` cannot end a section number in Korean: a particle attaches directly to it
# ("3.2.2는"), and 는 is a word character, so the boundary only succeeds after the
# SHORTER "3.2" — the question about 3.2.2 was filed under 3.2, next to a copy the
# agent had placed correctly. End on "no further number instead", and refuse a
# multiplier ("2.5배") which is a quantity, not a section.
SECTION_RE = re.compile(r"(?<![\w.])(\d{1,2}(?:\.\d{1,2}){1,2})(?![\d.])(?!\s*배)")
FIGURE_RE = re.compile(r"(?:Figure|Fig\.?|Table|Eq\.?|Equation|Algorithm|Alg\.?)\s*(\d+)", re.IGNORECASE)


def section_ranges(page_children: list[dict]) -> list[tuple[int, int, int, str]]:
    """Return [(heading_idx, end_idx_exclusive, level, heading_text), ...]."""
    out = []
    for i, b in enumerate(page_children):
        lvl = HEADING_LEVEL.get(b["type"])
        if not lvl:
            continue
        end = len(page_children)
        for j in range(i + 1, len(page_children)):
            lvl2 = HEADING_LEVEL.get(page_children[j]["type"])
            if lvl2 and lvl2 <= lvl:
                end = j
                break
        out.append((i, end, lvl, block_text(b)))
    return out


def guess_section_after(page_children: list[dict], question: str) -> str | None:
    """Pick the `after` block (last top-level block of the inferred section).
    Returns None → append at end of page.

    Strategies tried in order:
      1. Explicit "N.M" section number in the question text → match heading prefix.
      2. "Figure K" / "Table K" / "Eq K" reference → find the section whose body
         text mentions it (accounts for a question citing an artifact from a
         section different from the one named in its heading).
      3. Token overlap between the question and section heading text.
      4. Token overlap between the question and section body text.
    """
    ranges = section_ranges(page_children)

    # 1) explicit "N.M"
    candidates = SECTION_RE.findall(question)
    # Longest first: a question naming "3.2.2" must not be filed under "3.2" just
    # because that number also appears in the text.
    for num in sorted(candidates, key=len, reverse=True):
        for hi, _, _, htxt in ranges:
            head = htxt.strip()
            # Same label boundary as save_qa_callout: "3.2" must not match "3.2.2".
            if re.match(re.escape(num) + r"(?![\d])(?!\.[\d])", head):
                return last_block_id_of_section(page_children, hi)

    # 2) Figure/Table/Eq reference → deepest section whose body mentions it.
    # Parent sections (heading_1) trivially contain their subsections' artifacts,
    # so we prefer the deepest heading_3 > heading_2 > heading_1 on ties.
    fig_refs = {m.group(0).lower().replace(" ", "").replace(".", "") for m in FIGURE_RE.finditer(question)}
    if fig_refs:
        best_hi, best_score, best_level = -1, 0, 0
        for hi, end, lvl, _ in ranges:
            body = " ".join(block_text(b) for b in page_children[hi + 1:end])
            body_norm = body.lower().replace(" ", "").replace(".", "")
            score = sum(1 for r in fig_refs if r in body_norm)
            if score > best_score or (score == best_score and score > 0 and lvl > best_level):
                best_hi, best_score, best_level = hi, score, lvl
        if best_hi >= 0 and best_score >= 1:
            return last_block_id_of_section(page_children, best_hi)

    # 3) heading-token overlap (deepest wins on ties)
    q_tokens = {w.lower() for w in re.findall(r"[A-Za-z가-힣]{3,}", question)}
    best_hi, best_score, best_level = -1, 0, 0
    for hi, _, lvl, htxt in ranges:
        h_tokens = {w.lower() for w in re.findall(r"[A-Za-z가-힣]{3,}", htxt)}
        score = len(q_tokens & h_tokens)
        if score > best_score or (score == best_score and score > 0 and lvl > best_level):
            best_hi, best_score, best_level = hi, score, lvl
    if best_hi >= 0 and best_score >= 2:
        return last_block_id_of_section(page_children, best_hi)

    # 4) body-token overlap (deepest wins on ties; skip heading_1 unless nothing else matches)
    if len(q_tokens) >= 3:
        best_hi, best_score, best_level = -1, 0, 0
        for hi, end, lvl, _ in ranges:
            body_tokens = set()
            for b in page_children[hi + 1:end]:
                body_tokens.update(re.findall(r"[A-Za-z가-힣]{4,}", block_text(b).lower()))
            score = len(q_tokens & body_tokens)
            if score > best_score or (score == best_score and score > 0 and lvl > best_level):
                best_hi, best_score, best_level = hi, score, lvl
        if best_hi >= 0 and best_score >= 3:
            return last_block_id_of_section(page_children, best_hi)

    return None


def last_block_id_of_section(page_children: list[dict], heading_idx: int) -> str:
    """Last top-level block of the section whose heading is at page_children[heading_idx]."""
    start_level = HEADING_LEVEL[page_children[heading_idx]["type"]]
    end = len(page_children)
    for j in range(heading_idx + 1, len(page_children)):
        lvl = HEADING_LEVEL.get(page_children[j]["type"])
        if lvl and lvl <= start_level:
            end = j
            break
    return page_children[end - 1]["id"]


_SWEEP_STAMP = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            ".auto_fix_qa_full_sweep")
FULL_SWEEP_HOURS = 24


def _full_sweep_due() -> bool:
    """One full-DB pass a day, so recency can never strand an old broken page.

    Stamped on disk rather than inferred from the clock: the healer's own cadence
    drifts, and a missed window must not skip the sweep for another day.
    """
    import time as _t
    try:
        age = _t.time() - os.path.getmtime(_SWEEP_STAMP)
    except OSError:
        age = float("inf")
    if age < FULL_SWEEP_HOURS * 3600:
        return False
    try:
        with open(_SWEEP_STAMP, "w") as fh:
            fh.write("")
    except OSError:
        pass
    return True


def query_recent_paper_pages(hours: float) -> list[str]:
    """Paper pages edited in the last `hours`.

    A full-DB scan is one Notion round-trip PER PAGE, and at ~730 pages that took
    ~14 minutes against a 5-minute timer — so runs went back-to-back and the real
    cadence was ~96/day rather than 288. Nothing was broken, but "the 5-minute
    healer" stopped being true, and a repair reached a page three times slower than
    the schedule claims. A broken Q&A callout is created by an EDIT, which moves
    last_edited_time, so recency finds everything this healer exists to fix; a
    periodic full sweep (see main) still covers anything edited before a fix landed.
    """
    import datetime
    db = os.environ.get("NOTION_RESEARCH_DB")
    if not db:
        sys.exit("NOTION_RESEARCH_DB not set")
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(hours=hours)).replace(microsecond=0).isoformat()
    return [p["id"] for p in notion_api.query(
        db, [{"timestamp": "last_edited_time", "direction": "descending"}],
        {"timestamp": "last_edited_time",
         "last_edited_time": {"on_or_after": since}})]


def query_paper_pages() -> list[str]:
    db = os.environ.get("NOTION_RESEARCH_DB")
    if not db:
        sys.exit("NOTION_RESEARCH_DB not set")
    return [p["id"] for p in notion_api.query(
        db, [{"timestamp": "created_time", "direction": "ascending"}])]


def heal_page(page_id: str, dry_run: bool = False) -> int:
    broken: list[tuple[dict, str, str | None]] = []
    toggles: list[dict] = []  # the question toggle of each well-formed Q&A
    for co, parent_id, top_ancestor in find_qa_callouts(page_id):
        is_top = parent_id == page_id or parent_id.replace("-", "") == page_id.replace("-", "")
        toggle = _well_formed_toggle(co, is_top)
        if toggle is not None:
            toggles.append(toggle)
            continue
        broken.append((co, parent_id, top_ancestor))

    if not broken:
        return 0

    page_children = notion_api.children(page_id)
    fixed = 0
    for co, parent_id, top_ancestor in broken:
        q, answer = _question_and_answer_blocks(co)
        if not q:
            print(f"  SKIP {co['id']}: no question text extractable", file=sys.stderr)
            continue
        if _has_landed_copy(q, answer, toggles):
            print(f"  drop {co['id'][-12:]} | {q[:70]} | rebuilt copy already on the page",
                  file=sys.stderr)
            if not dry_run:
                try:
                    notion_api.delete_block(co["id"])
                except notion_api.Refused as e:
                    print(f"    WARN delete old {co['id']}: {e.status}", file=sys.stderr)
                    continue
                page_children = notion_api.children(page_id)
            fixed += 1
            continue
        ans = [clone_with_children(k) for k in answer]

        # Placement priority:
        #  1. Already top-level and only format-broken → preserve exact position.
        #  2. Nested under some top-level block → place right after that block.
        #     This recovers the agent's original intent: it PATCHed the callout
        #     into a paragraph that lived in some section, so the correct
        #     section is "whichever section that paragraph is in".
        #  3. Last resort: text heuristic (section number / figure ref / tokens).
        was_top_level = parent_id == page_id or parent_id.replace("-", "") == page_id.replace("-", "")
        after_id: str | None
        if was_top_level:
            idx = next((i for i, b in enumerate(page_children) if b["id"] == co["id"]), None)
            after_id = page_children[idx - 1]["id"] if (idx is not None and idx > 0) else None
            placement = f"preserve@{after_id[-12:] if after_id else 'start'}"
        elif top_ancestor:
            # Place directly after the top-level block that currently contains
            # the nested callout (usually the paragraph the agent wrongly
            # PATCHed as parent). This is the *recovered* location.
            idx = next((i for i, b in enumerate(page_children)
                        if b["id"] == top_ancestor), None)
            if idx is not None:
                after_id = page_children[idx]["id"]
                placement = f"anchor@{after_id[-12:]}"
            else:
                after_id = guess_section_after(page_children, q)
                placement = f"guess@{after_id[-12:] if after_id else '(end)'}"
        else:
            after_id = guess_section_after(page_children, q)
            placement = f"guess@{after_id[-12:] if after_id else '(end)'}"

        new_block = build_toggle_callout(q, ans)
        print(f"  heal {co['id'][-12:]} | {q[:70]} | {placement}", file=sys.stderr)
        if dry_run:
            fixed += 1
            continue
        try:
            made = notion_api.append(page_id, [new_block], after=after_id)
        except notion_api.NotionError as e:
            if isinstance(e.__cause__, notion_api.NoResponse):
                raise
            print(f"    ERR insert: {e}", file=sys.stderr)
            continue
        new_id = made[0]["id"]
        # verify top-level
        top_ids = {b["id"] for b in notion_api.children(page_id)}
        if new_id not in top_ids:
            print(f"    FAIL: replacement {new_id} not top-level, rolling back", file=sys.stderr)
            try: notion_api.delete_block(new_id)
            except Exception: pass
            continue
        # Delete original
        try:
            notion_api.delete_block(co["id"])
        except notion_api.Refused as e:
            print(f"    WARN delete old {co['id']}: {e.status}", file=sys.stderr)
        fixed += 1
        # Re-fetch page children once so subsequent `after` lookups stay current
        page_children = notion_api.children(page_id)
    return fixed


# Pages in a row that may fail before the run stops. Every request already
# retries through `notion_api`, so pages that keep failing mean Notion is down
# or refusing the token, and each page after them would fail the same way: a
# sweep of the whole DB spent hours on timeouts and back-offs like that while
# the rest of the qa-heal unit waited behind it.
MAX_FAILURES_IN_A_ROW = 3


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--page", help="Fix only this page (default: recently edited)")
    ap.add_argument("--since-hours", type=float, default=6.0,
                    help="only pages edited in the last N hours (default 6)")
    ap.add_argument("--all", action="store_true",
                    help="scan the whole Paper DB (slow: one request per page)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    notion_api.token()
    if args.page:
        pages = [args.page]
    elif args.all or _full_sweep_due():
        pages = query_paper_pages()
    else:
        pages = query_recent_paper_pages(args.since_hours)
    total_fixed = checked = failed = in_a_row = 0
    for p in pages:
        # A page whose heal raises is counted as failed and the scan goes on.
        try:
            n = heal_page(p, dry_run=args.dry_run)
        except Exception as e:  # pylint: disable=broad-except
            print(f"{p}: error {type(e).__name__} {e}", file=sys.stderr)
            if not isinstance(e, notion_api.NotionError):
                traceback.print_exc(file=sys.stderr)
            failed += 1
            in_a_row += 1
            if in_a_row >= MAX_FAILURES_IN_A_ROW:
                print(f"stopping: {in_a_row} pages in a row failed",
                      file=sys.stderr)
                break
            continue
        in_a_row = 0
        checked += 1
        if n:
            print(f"page {p}: fixed {n} callout(s)")
            total_fixed += n
    unreached = len(pages) - checked - failed
    if total_fixed == 0 and not failed:
        print("all callouts already well-formed")
    else:
        summary = (f"total: {total_fixed} callout(s) healed across {checked} "
                   f"page(s) checked")
        if failed:
            summary += f"; {failed} page(s) failed"
        if unreached:
            summary += f", {unreached} not reached"
        print(summary)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
