"""Tests for fuzzy account matching: domain shortcut, thresholds, candidates."""

from pathlib import Path

import duckdb
import pytest

from revenue_engine import matching, warehouse


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    path = tmp_path_factory.mktemp("wh") / "warehouse.duckdb"
    warehouse.rebuild(path)
    connection = duckdb.connect(str(path), read_only=True)
    yield connection
    connection.close()


def test_normalize_strips_legal_suffixes_and_punctuation():
    assert matching.normalize_name("Ledgerlyne Inc.") == "ledgerlyne"
    assert matching.normalize_name("Quotient Systems, LLC") == "quotient systems"
    assert matching.normalize_name("Wharfline Ltd") == "wharfline"
    # "Labs" is part of the brand, never stripped.
    assert matching.normalize_name("Northbeam Labs") == "northbeam labs"


def test_exact_domain_match_shortcut(con):
    result = matching.match_account(con, name="Totally Wrong Name", domain="ledgerline.com")
    assert result.status == "matched"
    assert result.method == "domain_exact"
    assert result.account_name == "Ledgerline"
    assert result.account_id is not None


def test_domain_match_is_case_insensitive(con):
    result = matching.match_account(con, name=None, domain="LEDGERLINE.COM")
    assert result.status == "matched"
    assert result.method == "domain_exact"


def test_fuzzy_match_above_90_auto_matches(con):
    result = matching.match_account(con, name="Ledgerlyne Inc.")
    assert result.status == "matched"
    assert result.method == "fuzzy_name"
    assert result.account_name == "Ledgerline"
    assert result.score >= 90


def test_fuzzy_70_to_89_returns_ambiguous_with_candidates(con):
    result = matching.match_account(con, name="Quotient Sys")
    assert result.status == "ambiguous"
    assert result.account_id is None
    assert result.candidates, "ambiguous result must carry candidates for the judgment step"
    top = result.candidates[0]
    assert top["name"] == "Quotient Systems"
    assert 70 <= top["score"] < 90
    # Candidates sorted best-first.
    scores = [c["score"] for c in result.candidates]
    assert scores == sorted(scores, reverse=True)


def test_below_70_returns_no_match(con):
    result = matching.match_account(con, name="Zephyr Dynamics")
    assert result.status == "no_match"
    assert result.account_id is None
    assert not result.candidates


def test_empty_accounts_table_returns_no_match(tmp_path):
    """An empty warehouse must yield a structured no_match, not IndexError."""
    path = tmp_path / "empty.duckdb"
    setup = duckdb.connect(str(path))
    setup.execute(warehouse.DDL)
    setup.close()
    empty_con = duckdb.connect(str(path), read_only=True)
    try:
        result = matching.match_account(empty_con, name="Anything Corp")
        assert result.status == "no_match"
        assert result.account_id is None
        assert not result.candidates
    finally:
        empty_con.close()


@pytest.mark.parametrize("domain", [
    "www.meterhouse.io", "https://meterhouse.io/pricing", " MeterHouse.IO ",
])
def test_domain_matches_in_the_forms_people_type(con, domain):
    assert matching.match_account(con, domain=domain).account_name == "Meterhouse"


def test_part_of_a_name_is_ambiguous_not_matched(con):
    result = matching.match_account(con, name="Meterhouse Capital Partners")
    assert result.status == "ambiguous"
    assert result.candidates[0]["name"] == "Meterhouse"
    assert result.score < matching.AUTO_MATCH_THRESHOLD


@pytest.mark.parametrize("typed,account", [
    ("Meter House", "Meterhouse"), ("Pine Metric", "Pinemetric"), ("Meterhouse GmbH", "Meterhouse"),
    ("Meterhouse B.V.", "Meterhouse"), ("Meterhouse L.L.C.", "Meterhouse"),
])
def test_a_space_or_a_company_form_does_not_lose_the_match(con, typed, account):
    result = matching.match_account(con, name=typed)
    assert result.status == "matched" and result.account_name == account


def test_two_legal_forms_are_never_a_sure_match():
    records = [{"id": 0, "name": "Meterhouse Inc", "domain": None},
               {"id": 1, "name": "Meterhouse GmbH", "domain": None}]
    for accounts, name in ((records, "Meterhouse GmbH"), (records[:1], "Meterhouse GmbH"),
                           (records, "Meterhouse")):
        result = matching.match_records(accounts, name=name)
        assert result.status == "ambiguous" and result.candidates


@pytest.mark.parametrize("typed,account", [
    ("J.D. Roofing", "R.J. Roofing"), ("JD Roofing", "R.J. Roofing"),
    ("D.C. Electric", "R.D. Electric"), ("A.B.C. Plumbing", "A & B Plumbing"),
    ("Lido Spa", "Lido S.p.A."), ("Plan A/B", "Plan")])
def test_initials_are_not_closed_up(typed, account):
    result = matching.match_records([{"id": 0, "name": account, "domain": None}], name=typed)
    assert result.status == "ambiguous"


def test_unknown_domain_falls_through_to_fuzzy(con):
    result = matching.match_account(con, name="Ledgerlyne Inc.", domain="ledgerlyne.example")
    assert result.status == "matched"
    assert result.method == "fuzzy_name"
