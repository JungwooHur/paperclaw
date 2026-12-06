#!/usr/bin/env python3
r"""Auto-heal every paper page in $NOTION_RESEARCH_DB: remove translated back-matter
and leaked source URLs. Runs from paperclaw-qa-heal.service (systemd timer).

Why this exists
---------------
Paper processing is agent-driven and the agent does NOT reliably follow prose
rules in CLAUDE.md — it still translates the References/Acknowledgements section
and still sources off ar5iv (whose inline citation links leak `#bib.bib` URLs into
the body). Fixing this with prose or a one-off manual tool doesn't hold; the
cleanup has to be ENFORCED structurally. So this sweeps the same two tools used
for one-off remediation across the whole DB, on the healer's 5-minute cadence:

  * strip_backmatter — archive a translated References/Bibliography/참고문헌/
    Acknowledgements/Disclosure-of-Funding heading and everything after it.
  * clean_source_urls — strip leaked NotebookLM image URLs and ar5iv citation /
    figure-reference URLs from body text.
  * wrap_math — wrap bare LaTeX (`\mathbf{c}_{v}`, `L_{s}<m_{1}`) left in text
    spans in $...$ so it renders as Notion equations (NotebookLM emits math
    undelimited ~half the time; build_answer_blocks only converts delimited math).
  * heal_math_fences — a Q&A answer usually writes its formulas inside a ``` fence,
    so the same maths renders typeset in the body and as monospace text in the
    answer below it; converts the ones that are unambiguously formulas.
  * heal_mangled_math — rebuild a paragraph whose math delimiters were mis-parsed
    so badly that prose ended up stored INSIDE equation spans (the severe form of
    the bug heal_equations repairs); classifies by content, not by delimiters.
  * heal_equations — strip the parasitic trailing `\` from inline equations a
    hand-rolled path built with bare-paren `(...)` semantics instead of `\(...\)`
    (every `\(EXPR\)` became eq `EXPR\` + a stray `\` in the preceding text), which
    otherwise renders as an invalid-KaTeX red error on every equation.
  * strip_furniture — archive leaked arxiv HTML page chrome (nav/TOC/report-issue
    widget/license line/`javascript:` links) that whole-fulltext translation drags in.
  * heal_figures — inject the paper's arxiv figures if the page has none (resolves
    the arxiv id from the page's Paper URL). Figure extraction is otherwise
    agent-driven and routinely skipped, leaving papers with 0 figures.
  * heal_tables — render the paper's arxiv tables (headless Chromium screenshot)
    and inject them if the page has none, archiving only PURE-table flattened text
    (never prose). Tables translated from HTML fulltext otherwise land as an
    unreadable run of numbers.
  * heal_pdf_media — render figures AND tables straight from the paper PDF for a
    paper with no LaTeXML HTML (company tech report, brand-new submission). Both
    heals above need `arxiv.org/html/<id>` or ar5iv, so such a paper silently got
    neither: whole-page screenshots (from the pasted-prose fallback) and tables
    left as flattened runs of numbers.
  * heal_verify — run the verify_sections structural audit (the MANDATORY Step 2-C
    gate the agent skips): auto-dedup duplicate sections and LOUDLY flag dropped /
    short / summarized sections so a page the agent's hand-rolled Notion assembly
    broke never ships silently.

Both are idempotent and no-ops on an already-clean page. Applies by default;
--dry-run reports without writing.

By default it only heals pages edited in the last --since-hours (so the 5-minute
timer stays cheap and just catches freshly-built papers); --all sweeps the whole
DB (use once to clean the backlog).

  heal_paper_pages.py [--dry-run] [--since-hours N | --all | --page <id>]
"""
import argparse
import datetime
import os
import sys
import time
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from auto_fix_qa import query_paper_pages, api_post
import notion_retry
from strip_backmatter import strip_backmatter
from clean_source_urls import clean_page
from wrap_math import wrap_math_page
from heal_equations import heal_equations
from heal_mangled_math import heal_page as heal_mangled
from heal_math_fences import heal_page as heal_fences
from strip_furniture import strip_furniture
from extract_paper_figures import NO_HTML, heal_figures
from extract_paper_tables import heal_tables
from extract_pdf_media import heal_pdf_media
import page_kind
from heal_verify import heal_verify
from link_references import heal_references


# Sends the DB query may make in all before its failure is final, whatever mix
# of 429s, 5xx and dropped connections it meets. One failed query aborts every
# paper healer for the cycle, so it gets a longer ladder than a single page's
# request: six sends wait 1+2+4+8+16 s, which outlasts the ~20 s episode this
# query used to survive, where the shared four give up after 7 s. A Retry-After
# can stretch a wait to 30 s.
QUERY_ATTEMPTS = 6


def _post_retry(path, body):
    """api_post, retrying a 429, a 5xx and a dropped connection alike.

    This runs unattended on a 5-minute timer, so a transient failure during the
    DB query must not abort the whole run. Every failure spends one of the same
    `QUERY_ATTEMPTS` sends, judged and spaced by `notion_retry`. With a ladder
    inside `api_post` as well, each dropped connection started that ladder
    again, and 502s alternating with timeouts came to 30 sends.
    """
    for attempt in range(1, QUERY_ATTEMPTS + 1):
        try:
            return api_post(path, body, attempts=1)
        except urllib.error.HTTPError as err:  # A URLError: name it first.
            if not notion_retry.should_retry(err, attempt, QUERY_ATTEMPTS):
                raise
            wait = notion_retry.retry_delay(err, attempt)
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            if attempt == QUERY_ATTEMPTS:
                raise
            wait = notion_retry.retry_delay(err, attempt)
        time.sleep(wait)
    raise RuntimeError("unreachable")  # The loop either returns or raises.


# A page the agent is still writing must be left alone. Every healer here appends
# or rearranges relative to what it can see, and mid-build it cannot see the rest:
# one paper had its reference list injected while the translation was still
# uploading, so the appendix that arrived afterwards was appended BELOW the
# bibliography — and the figure whose only mention lived in that appendix then
# anchored below it too. Nothing was wrong with any single healer; they simply ran
# against half a page.
#
# Quiescence is the signal. At a five-minute cadence, waiting for a page to stop
# changing costs one or two cycles and removes the whole class of race.
QUIESCENT_MINUTES = 10.0


def _is_quiescent(page, minutes=QUIESCENT_MINUTES) -> bool:
    stamp = page.get("last_edited_time")
    if not stamp:
        return True
    try:
        edited = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return True
    age = datetime.datetime.now(datetime.timezone.utc) - edited
    return age.total_seconds() >= minutes * 60


def query_recent_pages(hours):
    db = os.environ.get("NOTION_RESEARCH_DB")
    if not db:
        sys.exit("NOTION_RESEARCH_DB not set")
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(hours=hours)).replace(microsecond=0).isoformat()
    out, cur = [], None
    while True:
        body = {"page_size": 100,
                "filter": {"timestamp": "last_edited_time",
                           "last_edited_time": {"on_or_after": since}},
                "sorts": [{"timestamp": "last_edited_time", "direction": "descending"}]}
        if cur:
            body["start_cursor"] = cur
        d = _post_retry(f"/databases/{db}/query", body)
        out.extend(p["id"] for p in d["results"] if _is_quiescent(p))
        if d.get("has_more"):
            cur = d["next_cursor"]
        else:
            return out


SKIP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heal_skip.txt")


def _skipped_pages() -> set:
    """Page ids the healer must leave completely alone.

    A page someone is arranging BY HAND has no defence otherwise: their own edits
    keep it inside the `--since-hours` window, so the healer revisits it every five
    minutes and re-applies its idea of the right figure placement over theirs. The
    healer is right about a machine-built page and wrong about a hand-built one,
    and it cannot tell them apart — so this is the owner's switch, not a heuristic.
    Ids are compared dash-insensitively, since Notion prints both forms.
    """
    try:
        with open(SKIP_FILE) as fh:
            lines = fh.readlines()
    except OSError:
        return set()
    out = set()
    for ln in lines:
        tok = ln.split("#", 1)[0].strip().replace("-", "")
        if tok:
            out.add(tok)
    return out


def _page(pid):
    from translate_fulltext import notion
    return notion("GET", f"/pages/{pid}")


def heal(pages, apply):
    healed = 0
    skip = _skipped_pages()
    for pid in pages:
        if pid.replace("-", "") in skip:
            print(f"  {pid}: SKIPPED (listed in heal_skip.txt)")
            continue
        # A lecture page shares the DB with the papers; every repair below
        # assumes a paper, and on one of those it is damage.
        try:
            kind = _page(pid)
        except Exception as e:
            print(f"  {pid}: page read error {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if not page_kind.is_paper(kind):
            print(f"  {pid}: SKIPPED (not a paper: {page_kind.venue(kind)})")
            continue
        try:
            # Furniture FIRST: leaked arxiv chrome can carry a heading like
            # "Acknowledgments <url>", and back-matter stripping keyed on that cut
            # away the whole body. Remove the chrome before anything reads headings
            # as section boundaries.
            fu = strip_furniture(pid, apply=apply)
            bm = strip_backmatter(pid, apply=apply)
            cu = clean_page(pid, apply=apply)
            wm = wrap_math_page(pid, apply=apply)
            eq = heal_equations(pid, apply=apply)
            mm = heal_mangled(pid, apply=apply)
            mf = heal_fences(pid, apply=apply)   # never raises; reports via "error"
        except Exception as e:
            print(f"  {pid}: text-heal error {type(e).__name__}: {e}", file=sys.stderr)
            continue
        n_bm = bm.get("archived") or bm.get("would_archive") or 0
        n_url = (cu.get("edited") or 0) + (cu.get("archived") or 0)
        n_math = wm.get("edited") or 0
        n_eq = eq.get("equations") or 0
        n_mm = mm.get("new_blocks") or 0
        if mm.get("unconverged"):
            # The healer leaves these alone rather than rewrite them every cycle,
            # so without this line a stuck block would be silent.
            # By id: a top-level position shifts as soon as another healer
            # inserts or archives a block above it.
            stuck = "; ".join(",".join(r["ids"])
                              for r in mm.get("runs", []) if r.get("unconverged"))
            print(f"  {pid}: MANGLED-MATH {mm['unconverged']} run(s) would rebuild "
                  f"still mangled (block ids {stuck}) — left as is; needs the section "
                  f"re-translated or a hand edit", file=sys.stderr)
        n_mf = mf.get("converted") or 0
        if mf.get("error"):
            print(f"  {pid}: fence-heal error {mf['error']}", file=sys.stderr)
        n_fur = fu.get("archived") or fu.get("would_archive") or 0
        # Visual heals hit the network / headless Chromium — isolate each so a
        # transient failure (arxiv down, playwright hiccup) never blocks the text
        # heals or the other visual heal. Both short-circuit fast when the page is
        # already done (existing images), so clean pages pay nothing.
        n_fig = n_tbl = 0
        try:
            _fig = heal_figures(pid, apply=apply)
            n_fig = (_fig.get("placed") or 0) + (_fig.get("pdf_fallback") or 0)
            if _fig.get("no_image"):
                # The page keeps every other figure, so it looks complete; say so.
                print(f"  {pid}: FIGURES no image in source for "
                      f"{','.join(map(str, _fig['no_image']))}", file=sys.stderr)
            if _fig.get("unplaced"):
                print(f"  {pid}: FIGURES not placed: " + "; ".join(
                    f"{u['label']} ({u['reason']})" for u in _fig["unplaced"]),
                    file=sys.stderr)
            if _fig.get("error") not in (None, NO_HTML):
                print(f"  {pid}: FIGURES error {_fig['error']}", file=sys.stderr)
        except Exception as e:
            print(f"  {pid}: figure-heal error {type(e).__name__}: {e}", file=sys.stderr)
        try:
            _tbl = heal_tables(pid, apply=apply)
            n_tbl = _tbl.get("placed") or 0
            # The injector's runaway guard refuses and says why, but only in its
            # report. Read here as a bare count, a page stuck behind it looked like
            # a page with nothing to do.
            if str(_tbl.get("error", "")).startswith("runaway"):
                print(f"  {pid}: TABLES {_tbl['error']} — the copies stay until "
                      f"`dedup_tables.py --page {pid} --apply` is run", file=sys.stderr)
        except Exception as e:
            print(f"  {pid}: table-heal error {type(e).__name__}: {e}", file=sys.stderr)
        # PDF-only papers (no arxiv/ar5iv HTML) fall through BOTH heals above —
        # they parse LaTeXML HTML that does not exist for a tech report or a
        # too-new submission. This renders their figures AND tables from the PDF.
        # It no-ops the moment HTML is available, so it never competes with them.
        n_pdf = 0
        try:
            n_pdf = heal_pdf_media(pid, apply=apply).get("placed") or 0
        except Exception as e:
            print(f"  {pid}: pdf-media-heal error {type(e).__name__}: {e}",
                  file=sys.stderr)
        # The source's own English bibliography, placed at the tail, with every
        # citation the alignment could PROVE turned into a link into it. Gated to
        # recently-translated pages (an old row counts by its translation's age):
        # this was asked for on new papers, and back-filling the whole DB is a
        # separate, explicit decision.
        n_ref = 0
        try:
            _rf = heal_references(pid, apply=apply)
            n_ref = _rf.get("slots_linked") or 0
            if str(_rf.get("refs", "")).startswith(("injected", "would inject")):
                replaced = (f", replacing {_rf['replaced']} block(s) of the old list"
                            if _rf.get("replaced") else "")
                print(f"  {pid}: REFERENCES {_rf['refs']} entries, "
                      f"{_rf.get('sections_linked', 0)} section(s) linked{replaced}")
            elif _rf.get("refs") == "not written":
                # A refusal read by nobody looks exactly like a page with no work.
                print(f"  {pid}: REFERENCES not written: {_rf.get('warning')}",
                      file=sys.stderr)
        except Exception as e:
            print(f"  {pid}: reference-heal error {type(e).__name__}: {e}",
                  file=sys.stderr)
        # Structural audit (verify_sections): auto-dedup duplicate sections and,
        # crucially, LOUDLY flag dropped/short/summarized sections that the agent's
        # hand-rolled Notion assembly leaves behind — so a broken page never ships
        # silently again. Content the agent never uploaded can't be auto-restored.
        n_dedup = 0
        try:
            hv = heal_verify(pid, apply=apply)
            n_dedup = hv.get("deduped_blocks") or 0
            for flag in hv.get("flags", []):
                print(f"  {pid}: AUDIT {flag}", file=sys.stderr)
            if hv["dedup_refused"]:
                print(f"  {pid}: DEDUP refused: {hv['dedup_refused']}", file=sys.stderr)
        except Exception as e:
            print(f"  {pid}: verify-heal error {type(e).__name__}: {e}", file=sys.stderr)
        # n_mm / n_mf belong here too: a page whose ONLY repair was mangled-math or
        # a math fence was counted as untouched and never printed a line, so that
        # work was invisible in the journal.
        if (n_bm or n_url or n_math or n_eq or n_mm or n_mf or n_fur or n_fig
                or n_tbl or n_pdf or n_dedup or n_ref):
            healed += 1
            print(f"  {pid}: back-matter={n_bm} url={n_url} math={n_math} eq={n_eq} mangled={n_mm} "
                  f"fences={n_mf} furniture={n_fur} figures={n_fig} tables={n_tbl} "
                  f"pdf-media={n_pdf} dedup={n_dedup} refs={n_ref}")
    print(f"healed {healed}/{len(pages)} paper page(s)"
          f"{' (dry-run)' if not apply else ''}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="report without writing")
    ap.add_argument("--page", help="heal a single page id")
    ap.add_argument("--all", action="store_true", help="sweep the whole DB (slow)")
    ap.add_argument("--since-hours", type=float, default=3.0,
                    help="only pages edited in the last N hours (default 3)")
    a = ap.parse_args()
    if a.page:
        pages = [a.page]
    elif a.all:
        pages = query_paper_pages()
    else:
        pages = query_recent_pages(a.since_hours)
    heal(pages, apply=not a.dry_run)


if __name__ == "__main__":
    main()
