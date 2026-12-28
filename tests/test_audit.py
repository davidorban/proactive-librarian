"""Tests for the deterministic citation auditor.

Everything runs against the synthetic cache built by the `audit_config`
fixture in conftest.py: no PDFs, no backend binary, no network."""
from __future__ import annotations

import json
from pathlib import Path

from proactive_librarian.audit import audit_draft, extract_citations, run_audit
from proactive_librarian.cli import main

REPORT = "Synthetic-Market-Report.pdf"


def audit_text(text: str, config):
    return audit_draft(text, config)


def write_draft(tmp_path: Path, text: str) -> Path:
    draft = tmp_path / "draft.md"
    draft.write_text(text, encoding="utf-8")
    return draft


class TestExtractCitations:
    def test_extracts_citations_with_line_numbers(self):
        draft = (
            "# Draft\n"
            "\n"
            f"Adoption is rising ({REPORT}:p.2).\n"
            "\n"
            "Pilots are under way, see Three-Page-Memo.pdf:p.2 for the count.\n"
            f"A pasted query result: **{REPORT}**:p.4\n"
        )
        citations = extract_citations(draft)
        assert [(c.file, c.page, c.line) for c in citations] == [
            (REPORT, 2, 3),
            ("Three-Page-Memo.pdf", 2, 5),
            (REPORT, 4, 6),
        ]

    def test_bold_citation_may_contain_spaces_and_folders(self):
        citations = extract_citations("See **Reports/My Report.pdf**:p.12 here.")
        assert [(c.file, c.page) for c in citations] == [("Reports/My Report.pdf", 12)]

    def test_no_citations(self):
        assert extract_citations("Nothing cited here, not even p.3 alone.") == []


class TestPageLookup:
    def test_missing_page_is_reported(self, audit_config):
        [result] = audit_text("The memo says so (Three-Page-Memo.pdf:p.99).", audit_config)
        assert result.page_exists is False
        assert result.problems == ["page_missing"]
        assert result.ok is False

    def test_unknown_file_is_reported(self, audit_config):
        [result] = audit_text("See Never-Ingested.pdf:p.1.", audit_config)
        assert result.problems == ["file_missing"]

    def test_ambiguous_basename_is_not_guessed(self, audit_config):
        twin = audit_config.derived_root / "Other" / "Three-Page-Memo"
        twin.mkdir(parents=True)
        (twin / "p0001.md").write_text("Another memo.\n", encoding="utf-8")

        [result] = audit_text("See Three-Page-Memo.pdf:p.1.", audit_config)
        assert result.problems == ["file_ambiguous"]

        [qualified] = audit_text("See **Notes/Three-Page-Memo.pdf**:p.1.", audit_config)
        assert qualified.ok is True

    def test_existing_page_without_claims_passes(self, audit_config):
        [result] = audit_text(f"Background reading: {REPORT}:p.3.", audit_config)
        assert result.page_exists is True
        assert result.ok is True


class TestQuotes:
    def test_quote_found_on_cited_page(self, audit_config):
        draft = (
            'The report says "redemption at par is the load-bearing\n'
            f'assumption behind every stable design" ({REPORT}:p.4).\n'
        )
        [result] = audit_text(draft, audit_config)
        assert len(result.quotes) == 1
        assert result.quotes[0].found is True
        assert result.ok is True

    def test_quote_on_wrong_page_fails_and_suggests(self, audit_config):
        draft = (
            "It calls redemption at par “the load-bearing assumption behind every stable design” "
            f"({REPORT}:p.2)."
        )
        [result] = audit_text(draft, audit_config)
        assert result.ok is False
        assert result.problems == ["quote_not_found"]
        assert result.quotes[0].found is False
        assert result.quotes[0].found_on_pages == [4]

    def test_quote_in_previous_sentence_belongs_to_trailing_citation(self, audit_config):
        draft = f'"Responses were collected over six weeks." ({REPORT}:p.3)'
        [result] = audit_text(draft, audit_config)
        assert result.quotes[0].found is True
        assert result.ok is True

    def test_short_quoted_words_are_not_treated_as_quotes(self, audit_config):
        [result] = audit_text(f'The so-called "methodology" page ({REPORT}:p.3).', audit_config)
        assert result.quotes == []
        assert result.ok is True

    def test_fabricated_quote_spanning_two_sentences_fails(self, audit_config):
        draft = (
            '"Responses were invented by the authors. Nobody was ever asked anything." '
            f"({REPORT}:p.3)"
        )
        [result] = audit_text(draft, audit_config)
        assert [(q.text, q.found) for q in result.quotes] == [
            ("Responses were invented by the authors. Nobody was ever asked anything.", False),
        ]
        assert result.problems == ["quote_not_found"]

    def test_genuine_quote_spanning_two_sentences_passes(self, audit_config):
        draft = (
            'The report says "Redemption at par is the load-bearing assumption behind\n'
            'every stable design. Median settlement time fell to 4.5 seconds." '
            f"({REPORT}:p.4)."
        )
        [result] = audit_text(draft, audit_config)
        assert len(result.quotes) == 1
        assert result.quotes[0].found is True
        assert result.ok is True

    def test_multi_sentence_quote_with_citation_inside_the_sentence_is_checked(self, audit_config):
        draft = (
            f'According to {REPORT}:p.3, "Responses were invented. Nobody was asked! '
            'Really nobody?" and that was that.'
        )
        [result] = audit_text(draft, audit_config)
        assert [q.found for q in result.quotes] == [False]
        assert result.ok is False

    def test_each_of_several_quotes_is_checked(self, audit_config):
        draft = (
            'It says "Responses were collected over six weeks" and later "Nobody was asked. '
            f'Nothing was collected." ({REPORT}:p.3)'
        )
        [result] = audit_text(draft, audit_config)
        assert [q.found for q in result.quotes] == [True, False]

    def test_stray_inch_mark_does_not_swallow_a_later_quote(self, audit_config):
        draft = (
            'The rig used a 5" pipe. Then it says "Nobody was ever asked" '
            f"({REPORT}:p.3)."
        )
        [result] = audit_text(draft, audit_config)
        assert [(q.text, q.found) for q in result.quotes] == [("Nobody was ever asked", False)]


class TestNumbers:
    def test_number_mismatch_flagged(self, audit_config):
        [result] = audit_text(f"Adoption reached 27% of surveyed firms ({REPORT}:p.2).", audit_config)
        assert result.ok is False
        assert result.problems == ["number_not_found"]
        assert [(n.text, n.found) for n in result.numbers] == [("27%", False)]

    def test_matching_numbers_pass(self, audit_config):
        draft = f"Adoption reached 17 % of the 1400 surveyed firms in 2031 ({REPORT}:p.2)."
        [result] = audit_text(draft, audit_config)
        assert [(n.text, n.found) for n in result.numbers] == [
            ("17 %", True), ("1400", True), ("2031", True),
        ]
        assert result.ok is True

    def test_decimal_is_not_matched_by_its_integer_part(self, audit_config):
        [result] = audit_text(f"Settlement fell to 4 seconds ({REPORT}:p.4).", audit_config)
        assert [(n.text, n.found) for n in result.numbers] == [("4", False)]

    def test_list_marker_is_not_a_claimed_number(self, audit_config):
        [result] = audit_text(f"7. Adoption reached 17% ({REPORT}:p.2).", audit_config)
        assert [n.text for n in result.numbers] == ["17%"]

    def test_digits_inside_a_name_are_not_a_claimed_number(self, audit_config):
        [result] = audit_text(f"The COVID-19 wave and Q3 results ({REPORT}:p.3).", audit_config)
        assert result.numbers == []

    def test_number_may_sit_on_another_page_cited_in_the_same_sentence(self, audit_config):
        draft = (
            f"Adoption reached 17% and settlement fell to 4.5 seconds "
            f"({REPORT}:p.2, {REPORT}:p.4)."
        )
        results = audit_text(draft, audit_config)
        assert [r.ok for r in results] == [True, True]

    def test_percentage_is_not_matched_by_a_bare_number(self, audit_config):
        [result] = audit_text("Pilots grew 12% (Three-Page-Memo.pdf:p.2).", audit_config)
        assert [(n.text, n.found) for n in result.numbers] == [("12%", False)]
        assert result.problems == ["number_not_found"]

    def test_bare_number_still_matches_a_percentage_on_the_page(self, audit_config):
        [result] = audit_text(f"The figure was 17 ({REPORT}:p.2).", audit_config)
        assert [(n.text, n.found) for n in result.numbers] == [("17", True)]

    def test_percent_word_and_sign_are_the_same_unit(self, audit_config):
        [result] = audit_text(f"Adoption reached 17 percent ({REPORT}:p.2).", audit_config)
        assert [(n.text, n.found) for n in result.numbers] == [("17 percent", True)]

        page = audit_config.derived_root / "Notes" / "Three-Page-Memo" / "p0003.md"
        page.write_text("Growth was 8 per cent, then 3 to 5%.\n", encoding="utf-8")
        [result] = audit_text("Growth was 8%, then 3% (Three-Page-Memo.pdf:p.3).", audit_config)
        assert [(n.text, n.found) for n in result.numbers] == [("8%", True), ("3%", True)]

    def test_figure_cited_by_a_following_see_sentence_is_checked(self, audit_config):
        [wrong] = audit_text(
            "The memo counts 13 pilots. See Three-Page-Memo.pdf:p.2 for details.", audit_config
        )
        assert [(n.text, n.found) for n in wrong.numbers] == [("13", False)]
        assert wrong.ok is False

        [right] = audit_text(
            "The memo counts 12 pilots. See Three-Page-Memo.pdf:p.2 for details.", audit_config
        )
        assert [(n.text, n.found) for n in right.numbers] == [("12", True)]

    def test_see_sentence_does_not_reach_back_over_a_cited_sentence(self, audit_config):
        results = audit_text(
            f"Adoption reached 17% ({REPORT}:p.2). See Three-Page-Memo.pdf:p.1 for context.",
            audit_config,
        )
        assert [r.ok for r in results] == [True, True]
        assert results[1].numbers == []


class TestExitCode:
    def test_exit_code_nonzero_on_any_failure(self, audit_config, tmp_path, capsys):
        draft = write_draft(tmp_path, (
            f"Adoption reached 17% ({REPORT}:p.2).\n\n"
            f"Adoption reached 27% ({REPORT}:p.2).\n"
        ))
        assert run_audit(draft, audit_config) == 1
        out = capsys.readouterr().out
        assert "number_not_found" in out
        assert "1 of 2 citations failed" in out

    def test_exit_code_zero_when_all_pass(self, audit_config, tmp_path, capsys):
        draft = write_draft(tmp_path, f"Adoption reached 17% ({REPORT}:p.2).\n")
        assert run_audit(draft, audit_config) == 0

    def test_exit_code_zero_when_nothing_is_cited(self, audit_config, tmp_path, capsys):
        draft = write_draft(tmp_path, "No sources here.\n")
        assert run_audit(draft, audit_config) == 0
        assert "No citations found" in capsys.readouterr().out

    def test_missing_draft_is_a_usage_error(self, audit_config, tmp_path, capsys):
        assert run_audit(tmp_path / "absent.md", audit_config) == 2

    def test_json_output(self, audit_config, tmp_path, capsys):
        draft = write_draft(tmp_path, f"Adoption reached 27% ({REPORT}:p.2).\n")
        assert run_audit(draft, audit_config, as_json=True) == 1
        data = json.loads(capsys.readouterr().out)
        assert data["failed"] == 1
        assert data["citations"][0]["file"] == REPORT
        assert data["citations"][0]["problems"] == ["number_not_found"]

    def test_cli_subcommand(self, audit_config, tmp_path, capsys):
        draft = write_draft(tmp_path, "The memo says so (Three-Page-Memo.pdf:p.99).\n")
        code = main(["audit", str(draft), "--pdf-root", str(audit_config.pdf_root)])
        assert code == 1
        assert "page_missing" in capsys.readouterr().out

    def test_audit_never_modifies_the_draft(self, audit_config, tmp_path, capsys):
        text = f"Adoption reached 27% ({REPORT}:p.2).\n"
        draft = write_draft(tmp_path, text)
        run_audit(draft, audit_config)
        assert draft.read_text(encoding="utf-8") == text
