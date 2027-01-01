"""The date a document gives for itself."""
import sqlite3

import pytest

from app.ingestion.dates import document_date
from app.interfaces import Chunk
from app.storage.sqlite import Store


@pytest.mark.parametrize("text,filename,expected", [
    ("# Expense policy, effective 1 April 2026\n\nThis policy replaces the version effective 1 January 2025.", "a.md", "2026-04-01"),
    ("Rules\n\nIn force from 1 May 2023 until 31 January 2026.", "a", "2023-05-01"),
    ("Rules\nThis travel policy is effective as of April 3rd, 2026.", "a", "2026-04-03"),
    ("Rules\nEffective date: 2026-04-03", "a", "2026-04-03"),
    ("Rules\nEffective date | 13/04/2026", "a", "2026-04-13"),
    ("Rules\nVersion 2.1 of 5 May 2026", "a", "2026-05-05"),
    ("Guía\nVálida desde el 1 de marzo de 2026 para España.", "a", "2026-03-01"),
    ("Rules\nEffective 1 May 2024. Last updated 2 June 2026.", "a", "2024-05-01"),
    ("Rules\nLast updated: 2 June 2026", "rules-2026-06-09.md", "2026-06-02"),
    ("Rules for all", "rules_2026-06-09.md", "2026-06-09"),
])
def test_clear_dates(text, filename, expected):
    assert document_date(text, filename) == expected


@pytest.mark.parametrize("text,filename", [
    ("Rules\nEffective 04/03/2026", "a"),  # April or March
    ("Rules\nEffective 04/03/2026", "a-2026-03-04.md"),
    ("Rules\nEffective 31 February 2026", "a"),
    ("Rules\nEdition of November 2025", "a"),
    ("Rules\nThis policy replaces the version effective 1 January 2025.", "a"),
    ("Rules\nThe project starts on 6 July 2026.", "a"),
    ("News\nMeera leads the team effective 1 April 2026.", "a"),
    ("Reply\nWe thank you for your letter dated 4 May 2026.", "a"),
    ("Rules\nSee the expense policy effective 1 April 2026.", "a"),
    ("Rules\nVersion 1 of 1 May 2024\nVersion 2 of 1 May 2026", "a"),
    ("Rules\n" + "word " * 400 + "\nEffective 1 April 2026", "a"),
    ("Rules", "log-2026-01-01-to-2026-02-01.txt"),
    ("Rules", "part-20260401-7.txt"),
    ("Rules", "a-2026-13-01.txt"),
    ("", ""),
])
def test_no_date_when_unsure(text, filename):
    assert document_date(text, filename) == ""


def test_the_date_reaches_hits_and_documents_and_follows_a_replacement(tmp_path):
    store = Store(tmp_path)
    document_id = store.add("ann", "a.txt", ".txt", b"x")
    store.publish(document_id, "x", [Chunk("x", 0, 1, 0)], [], "1", None, None, "2026-04-01")
    found = [i for i, _ in store.search_keywords("ann", "x", 5)]
    assert store.hits("ann", found)[0].dated == store.get("ann", document_id)["dated"] == "2026-04-01"
    store.publish(document_id, "x", [Chunk("x", 0, 1, 0)], [], "1", None, None)
    assert store.list("ann")[0]["dated"] == ""


def test_an_older_database_opens(tmp_path):
    document_id = Store(tmp_path).add("ann", "a.txt", ".txt", b"x")
    db = sqlite3.connect(tmp_path / "rag.db")
    db.execute("ALTER TABLE documents DROP COLUMN dated")
    db.commit()
    db.close()
    assert Store(tmp_path).get("ann", document_id)["dated"] == ""


def test_ingestion_finds_the_date(api):
    assert api.add("rules.txt", "Rules\n\nEffective 1 April 2026.")["dated"] == "2026-04-01"
