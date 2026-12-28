"""Deterministic citation audit for Markdown drafts.

For every `name.pdf:p.N` citation in a draft, check three things against the
derived cache, with no model and no backend:

1. the cited page exists;
2. every quotation in the citing sentence appears on that page;
3. every number in the citing sentence appears on that page, as a percentage
   if the draft gives it as one.

The audit only reports. It never edits the draft, and it reads nothing but
the draft and the page files under `<pdf_root>/<derived_dir>/`.

A pass means "nothing checkable contradicts this citation", not "the page
supports the claim": paraphrased claims are out of reach for string matching.
"""
from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from proactive_librarian.config import Config

# `Report.pdf:p.27`, or the bold form `librarian query` prints: `**Report.pdf**:p.27`.
# Only the bold form may contain spaces in the file name.
CITATION_RE = re.compile(
    r"\*\*(?P<bold>[^*\n]+?\.pdf)\*\*:p\.(?P<bold_page>\d+)"
    r"|(?P<bare>[^\s*`()\[\]<>\"“”«»,;]+\.pdf):p\.(?P<bare_page>\d+)",
    re.IGNORECASE,
)
PAGE_FILE_RE = re.compile(r"^p(\d+)\.md$", re.IGNORECASE)
QUOTE_RE = re.compile(r"\"([^\"]+)\"|“([^”]+)”|«([^»]+)»")
# Digits glued to a word ("Q3", "COVID-19") are names, not figures.
_PERCENT = r"\s?(?i:%|percent\b|per\s+cent\b)"
NUMBER_RE = re.compile(r"(?<![\w.,])(?<![A-Za-z]-)(\d(?:[\d.,]*\d)?)(" + _PERCENT + r")?")
# "3 to 5%" on a page: the first figure of the range is a percentage too.
PERCENT_RANGE_RE = re.compile(
    r"(?<![\w.,])(\d(?:[\d.,]*\d)?)\s*(?:[-‐‑‒–—]|to|and)\s*\d(?:[\d.,]*\d)?" + _PERCENT
)
THOUSANDS_RE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
LINE_PREFIX_RE = re.compile(r"^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)+")
SENTENCE_END_RE = re.compile(r"[.!?][\"”»)\]]*\s+(?=[\"“«(\[*]*[A-ZÀ-Ý0-9])")
# "See Report.pdf:p.2 for details." points back at the sentence before it.
POINTER_RE = re.compile(r"^[\s(\[*_]*(?:see\b|sources?\s*:)", re.IGNORECASE)
HYPHENS_AND_SPACE_RE = re.compile(r"[\s\u00ad\-‐‑‒–—]+")

MIN_QUOTE_WORDS = 3  # shorter quoted strings are emphasis, not quotations


@dataclass(frozen=True)
class Citation:
    file: str
    page: int
    line: int


@dataclass
class QuoteCheck:
    text: str
    found: bool
    # Other pages of the same PDF that do contain the quote (only when not found).
    found_on_pages: list[int] = field(default_factory=list)


@dataclass
class NumberCheck:
    text: str
    found: bool


@dataclass
class CitationResult:
    file: str
    page: int
    line: int
    page_exists: bool = False
    quotes: list[QuoteCheck] = field(default_factory=list)
    numbers: list[NumberCheck] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


# ---------------------------------------------------------------------------
# Draft parsing
# ---------------------------------------------------------------------------

def _citation_from_match(match: re.Match, line: int) -> Citation:
    if match.group("bold"):
        return Citation(match.group("bold").strip(), int(match.group("bold_page")), line)
    return Citation(match.group("bare"), int(match.group("bare_page")), line)


def extract_citations(text: str) -> list[Citation]:
    """Every `name.pdf:p.N` citation in the draft, in order, with 1-based line numbers."""
    return [
        _citation_from_match(match, line_number)
        for line_number, line in enumerate(text.splitlines(), 1)
        for match in CITATION_RE.finditer(line)
    ]


@dataclass
class _Claim:
    """One sentence, the citations attached to it, and what can be checked in it."""
    citations: list[Citation]
    quotes: list[str]
    numbers: list[str]


def _paragraphs(text: str) -> list[list[tuple[int, str]]]:
    paragraphs: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if line.strip():
            current.append((line_number, line))
        elif current:
            paragraphs.append(current)
            current = []
    if current:
        paragraphs.append(current)
    return paragraphs


def _claims_in_paragraph(lines: list[tuple[int, str]]) -> list[_Claim]:
    # Blank out list markers and heading marks in place so offsets keep mapping to lines.
    cleaned = [LINE_PREFIX_RE.sub(lambda m: " " * len(m.group(0)), line) for _, line in lines]
    text = "\n".join(cleaned)
    line_starts = []
    offset = 0
    for (line_number, _), line in zip(lines, cleaned):
        line_starts.append((offset, line_number))
        offset += len(line) + 1

    def line_at(position: int) -> int:
        return max(number for start, number in line_starts if start <= position)

    # Quotations are located in the unsplit paragraph, and a sentence break that falls
    # inside one is dropped, so a quotation of several sentences stays whole. Straight
    # quotes only pair up reliably when the paragraph has an even number of them.
    straight_paired = text.count('"') % 2 == 0
    quote_spans = [
        m.span() for m in QUOTE_RE.finditer(text) if straight_paired or m.group(1) is None
    ]
    bounds = [
        0,
        *(
            m.end() for m in SENTENCE_END_RE.finditer(text)
            if not any(start < m.end() < end for start, end in quote_spans)
        ),
        len(text),
    ]
    claims: list[_Claim] = []
    previous_prose: Optional[str] = None
    previous_cited = False
    for start, end in zip(bounds, bounds[1:]):
        sentence = text[start:end]
        citations = [
            _citation_from_match(m, line_at(start + m.start()))
            for m in CITATION_RE.finditer(sentence)
        ]
        prose = CITATION_RE.sub(" ", sentence)
        if not any(ch.isalnum() for ch in prose):
            # A bare "(Report.pdf:p.4)" after the full stop cites the sentence before it.
            prose = previous_prose or ""
        else:
            own_prose = prose
            if POINTER_RE.match(prose) and previous_prose and not previous_cited:
                prose = previous_prose + " " + prose
            previous_prose = own_prose
        previous_cited = bool(citations)
        if not citations:
            continue
        quotes = [
            quote for groups in QUOTE_RE.findall(prose)
            for quote in [next(g for g in groups if g)]
            if len(quote.split()) >= MIN_QUOTE_WORDS
        ]
        unquoted = QUOTE_RE.sub(
            lambda m: m.group(0) if len(m.group(0).split()) < MIN_QUOTE_WORDS else " ", prose
        )
        numbers = [m.group(0).strip() for m in NUMBER_RE.finditer(unquoted)]
        claims.append(_Claim(citations, quotes, numbers))
    return claims


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _squash(text: str) -> str:
    """Comparison form that ignores case, whitespace, hyphenation and quote style."""
    text = unicodedata.normalize("NFKC", text).replace("’", "'").replace("‘", "'")
    return HYPHENS_AND_SPACE_RE.sub("", text).casefold()


def _canonical_digits(digits: str) -> str:
    if THOUSANDS_RE.match(digits):
        digits = digits.replace(",", "")
    return digits


def _canonical_number(token: str) -> str:
    """Comparison form of a claimed number; a percentage keeps a trailing `%`."""
    match = NUMBER_RE.match(token.strip())
    if not match:
        return token.strip()
    return _canonical_digits(match.group(1)) + ("%" if match.group(2) else "")


def _numbers_on(page_text: str) -> set[str]:
    """Every number on the page, plus `N%` for each one the page gives as a percentage."""
    found: set[str] = set()
    for match in NUMBER_RE.finditer(page_text):
        digits = _canonical_digits(match.group(1))
        found.add(digits)
        if match.group(2):
            found.add(digits + "%")
    for match in PERCENT_RANGE_RE.finditer(page_text):
        found.add(_canonical_digits(match.group(1)) + "%")
    return found


# ---------------------------------------------------------------------------
# Cache lookup
# ---------------------------------------------------------------------------

class _Cache:
    """Read-only view of the derived cache."""

    def __init__(self, config: Config) -> None:
        self._page_dirs: dict[str, Path] = {}
        self._pages: dict[Path, dict[int, Path]] = {}
        self._text: dict[Path, str] = {}
        root = config.derived_root
        for dirpath, _dirnames, filenames in os.walk(root):
            pages = {
                int(m.group(1)): Path(dirpath) / name
                for name in filenames
                for m in [PAGE_FILE_RE.match(name)] if m
            }
            if pages:
                directory = Path(dirpath)
                self._page_dirs[directory.relative_to(root).as_posix()] = directory
                self._pages[directory] = pages

    def find_pdf(self, cited_file: str) -> list[Path]:
        """Page directories matching a cited name (basename or trailing path)."""
        key = re.sub(r"\.pdf$", "", cited_file.replace("\\", "/").strip("/"), flags=re.IGNORECASE)
        return [
            directory for rel, directory in sorted(self._page_dirs.items())
            if rel == key or rel.endswith("/" + key)
        ]

    def pages(self, directory: Path) -> dict[int, Path]:
        return self._pages[directory]

    def text(self, page_file: Path) -> str:
        if page_file not in self._text:
            self._text[page_file] = page_file.read_text(encoding="utf-8", errors="replace")
        return self._text[page_file]


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------

def audit_draft(text: str, config: Config) -> list[CitationResult]:
    """Check every citation in `text` against the derived cache. One result per citation."""
    cache = _Cache(config)
    results: list[CitationResult] = []

    for paragraph in _paragraphs(text):
        for claim in _claims_in_paragraph(paragraph):
            located: list[tuple[CitationResult, Optional[Path], Optional[Path]]] = []
            for citation in claim.citations:
                result = CitationResult(citation.file, citation.page, citation.line)
                directory = page_file = None
                matches = cache.find_pdf(citation.file)
                if not matches:
                    result.problems.append("file_missing")
                elif len(matches) > 1:
                    result.problems.append("file_ambiguous")
                else:
                    directory = matches[0]
                    page_file = cache.pages(directory).get(citation.page)
                    if page_file is None:
                        result.problems.append("page_missing")
                    else:
                        result.page_exists = True
                located.append((result, directory, page_file))

            # A sentence with several citations may draw each fact from a different one,
            # so a quote or number counts as found if any page cited in the sentence has it.
            cited_text = [cache.text(page_file) for _, _, page_file in located if page_file]
            cited_squashed = [_squash(t) for t in cited_text]
            cited_numbers = set().union(*(_numbers_on(t) for t in cited_text)) if cited_text else set()

            for result, directory, page_file in located:
                if page_file is None:
                    results.append(result)
                    continue
                for quote in claim.quotes:
                    needle = _squash(quote.strip().strip(".,;:!?…"))
                    check = QuoteCheck(quote, any(needle in page for page in cited_squashed))
                    if not check.found:
                        check.found_on_pages = sorted(
                            number for number, other in cache.pages(directory).items()
                            if other != page_file and needle in _squash(cache.text(other))
                        )
                    result.quotes.append(check)
                for number in claim.numbers:
                    result.numbers.append(
                        NumberCheck(number, _canonical_number(number) in cited_numbers)
                    )
                if any(not q.found for q in result.quotes):
                    result.problems.append("quote_not_found")
                if any(not n.found for n in result.numbers):
                    result.problems.append("number_not_found")
                results.append(result)

    return results


def _format_result(result: CitationResult) -> str:
    status = "ok  " if result.ok else "FAIL"
    lines = [
        f"{status}  line {result.line}  {result.file}:p.{result.page}"
        + ("" if result.ok else "  " + ", ".join(result.problems))
    ]
    for quote in result.quotes:
        if quote.found:
            continue
        hint = (
            "; found on p." + ", p.".join(str(p) for p in quote.found_on_pages)
            if quote.found_on_pages else ""
        )
        lines.append(f'      quote not on the cited page: "{quote.text}"{hint}')
    for number in result.numbers:
        if not number.found:
            lines.append(f"      number not on the cited page: {number.text}")
    return "\n".join(lines)


def run_audit(draft_path: Path, config: Config, *, as_json: bool = False) -> int:
    """Top-level audit entry. Returns 0 if every citation passes, 1 if any fails,
    2 if the draft cannot be read."""
    try:
        text = Path(draft_path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        print(f"Cannot read draft {draft_path}: {e}", file=sys.stderr)
        return 2

    results = audit_draft(text, config)
    failed = sum(not r.ok for r in results)

    if as_json:
        print(json.dumps({
            "draft": str(draft_path),
            "total": len(results),
            "failed": failed,
            "citations": [{**asdict(r), "ok": r.ok} for r in results],
        }, indent=2, ensure_ascii=False))
        return 1 if failed else 0

    if not results:
        print(f"No citations found in {draft_path}.")
        return 0

    print(f"\nCitation audit: {draft_path}\n" + "=" * 60 + "\n")
    for result in results:
        print(_format_result(result))
    print(f"\n{failed} of {len(results)} citations failed.")
    return 1 if failed else 0
