"""Shared pytest fixtures."""
from __future__ import annotations

from pathlib import Path

import pytest

from proactive_librarian.config import (
    BackendConfig,
    Config,
    TaxonomyConfig,
)


@pytest.fixture
def permissive_config(tmp_path: Path) -> Config:
    """A config rooted at tmp_path with no taxonomy enforcement."""
    return Config(
        pdf_root=tmp_path,
        derived_dir=".derived",
        collection_name="test",
        taxonomy=TaxonomyConfig(enabled=False),
        backend=BackendConfig(),
    )


@pytest.fixture
def strict_config(tmp_path: Path) -> Config:
    """A config with taxonomy enforcement and a known subject list."""
    return Config(
        pdf_root=tmp_path,
        derived_dir=".derived",
        collection_name="test",
        taxonomy=TaxonomyConfig(
            enabled=True,
            allowed_subjects=("Alpha", "Beta", "Gamma"),
            guide_reference="docs/taxonomy.md",
        ),
        backend=BackendConfig(),
    )


# Synthetic page text for the audit tests. The report, its figures and its
# wording are invented; no real document is quoted.
AUDIT_FIXTURE_PAGES = {
    "Reports/Synthetic-Market-Report": {
        1: "Synthetic Market Report\nAn invented document used only by the test suite.",
        2: "Adoption reached 17% of surveyed firms in 2031.\nThe sample covered 1,400 firms.",
        3: "Methodology\nResponses were collected over six weeks.",
        4: (
            "Redemption at par is the load-bearing assump-\n"
            "tion   behind every   stable design.\n"
            "Median settlement time fell to 4.5 seconds."
        ),
    },
    "Notes/Three-Page-Memo": {
        1: "Memo page one.",
        2: "Memo page two mentions 12 pilots.",
        3: "Memo page three.",
    },
}


@pytest.fixture
def audit_config(permissive_config: Config) -> Config:
    """permissive_config plus a small derived cache, written directly (no PDFs, no backend)."""
    for rel, pages in AUDIT_FIXTURE_PAGES.items():
        page_dir = permissive_config.derived_root / rel
        page_dir.mkdir(parents=True)
        (page_dir / "_meta.json").write_text("{}\n", encoding="utf-8")
        for number, text in pages.items():
            (page_dir / permissive_config.page_filename(number)).write_text(
                text + "\n", encoding="utf-8"
            )
    return permissive_config
