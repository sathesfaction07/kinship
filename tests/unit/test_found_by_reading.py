"""Faults found by reading the code and using the program, after the first tests all passed."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from case_search.cli import SETTINGS, cli
from case_search.cluster import resolve
from case_search.dedupe import audit_pages, dedupe
from case_search.models import Case, Completeness, Linkage, Region
from case_search.normalise import canonical
from case_search.similarity import similarity
from case_search.sources import load_truth

NOW = datetime(2026, 1, 1)
DATA = Path(__file__).resolve().parents[2] / "data"


def case(case_id: str, name: str = "Acme", **fields) -> Case:
    return Case(**{"case_id": case_id, "region": Region.NA, "merchant_name": name,
                   "observed_at": NOW, **fields})


@pytest.mark.parametrize(("written", "expected"), [
    ("Northwind Trading K.K.", "northwind trading"),
    ("ACME Foods B.V.", "acme foods"),
    ("Foo S.p.A.", "foo"),
    ("Foo A/S", "foo"),
    ("Foo Sp. z o.o.", "foo"),
    ("Foo, S. de R.L. de C.V.", "foo"),
    ("Foo GmbH & Co. KG", "foo"),
    ("O\u2019Hara & Sons, Inc.", "ohara and sons"),
    ("OHara and Sons", "ohara and sons"),
    ("San Diego Zoo", "san diego zoo"),
    ("The Company", "company"),
    ("The Limited", "limited"),
    ("Release 1.5 Ltd", "release 1 5"),
])
def test_how_a_name_is_reduced(written, expected):
    assert canonical(written) == expected


@pytest.mark.parametrize("rule", list(Linkage))
def test_cases_without_a_name_are_not_one_merchant(rule):
    cases = [case("1", ""), case("2", ""), case("3", "!!!")]
    assert [e.size for e in resolve(cases, linkage=rule)[0]] == [1, 1, 1]


@pytest.mark.parametrize(("left", "right", "same"), [
    ("Store 12", "Store 13", False),
    ("Warehouse 11", "Warehouse 21", False),
    ("Route 66 Diner", "Diner Route 66", True),
    ("24/7 Foods", "247 Foods", True),
    ("Store 12", "Stoer 12 Ltd", False),
])
def test_a_different_number_is_not_a_typo(left, right, same):
    assert (similarity(left, right) >= 0.85) is same


class TestPages:
    def test_a_missing_first_page_is_a_gap(self):
        audit = audit_pages([case("1", page=2), case("2", page=3)])[0]
        assert (audit.verdict, audit.missing_pages) == (Completeness.GAP_IN_PAGES, (1,))

    def test_a_source_that_counts_from_zero_is_fine(self):
        audit = audit_pages([case("1", page=0), case("2", page=1)])[0]
        assert audit.missing_pages == ()

    def test_a_page_seen_only_in_older_copies_did_arrive(self, tmp_path):
        later = NOW + timedelta(days=1)
        rows = [case("1", page=1), case("2", page=2), case("3", page=3),
                case("2", page=1, observed_at=later)]
        source = tmp_path / "c.jsonl"
        source.write_text("\n".join(r.model_dump_json() for r in rows))
        result = CliRunner().invoke(cli, ["resolve", "-i", str(source)])
        assert result.exit_code == 0, result.output
        assert "gap_in_pages" not in result.output


class TestRows:
    def test_times_with_and_without_a_zone_can_be_compared(self):
        later = datetime(2026, 1, 2, tzinfo=UTC)
        kept, _ = dedupe([case("1"), case("1", status="closed", observed_at=later)])
        assert kept[0].status == "closed"

    def test_two_copies_from_the_same_moment_don_t_depend_on_row_order(self):
        rows = [case("1", status="open"), case("1", status="closed")]
        assert dedupe(rows)[0] == dedupe(rows[::-1])[0]

    def test_a_blank_case_id_is_an_unreadable_row(self):
        with pytest.raises(ValueError):
            case("  ")

    def test_a_case_in_two_entities_is_refused(self, tmp_path):
        row = {"case_id": "1", "region": "na", "entity": "a"}
        lines = [json.dumps(row), json.dumps({**row, "entity": "b"})]
        (tmp_path / "t.jsonl").write_text("\n".join(lines))
        with pytest.raises(ValueError, match="two entities"):
            load_truth(tmp_path / "t.jsonl")


class TestCommands:
    def test_an_empty_file_is_not_a_clean_run(self, tmp_path):
        (tmp_path / "c.jsonl").write_text("")
        result = CliRunner().invoke(cli, ["resolve", "-i", str(tmp_path / "c.jsonl")])
        assert result.exit_code == 1
        assert "no readable cases" in result.output

    def test_the_block_limit_setting_is_used(self, monkeypatch):
        monkeypatch.setattr(SETTINGS, "max_block", 2)
        result = CliRunner().invoke(cli, ["resolve", "-i", str(DATA / "cases.jsonl")])
        assert "skipped for exceeding the size cap" in result.output

    def test_known_answers_for_absent_cases_fail_the_comparison(self, tmp_path):
        truth = tmp_path / "t.jsonl"
        extra = json.dumps({"case_id": "GONE", "region": "na", "entity": "x"})
        truth.write_text((DATA / "truth.jsonl").read_text(encoding="utf-8") + extra + "\n")
        result = CliRunner().invoke(
            cli, ["compare", "-i", str(DATA / "cases.jsonl"), "-k", str(truth)]
        )
        assert result.exit_code == 1
        assert "GONE/na" in result.output

    def test_untested_order_is_not_called_stable(self):
        result = CliRunner().invoke(
            cli, ["compare", "-i", str(DATA / "cases.jsonl"), "-k", str(DATA / "truth.jsonl"),
                  "--shuffles", "0"],
        )
        assert "order stability was NOT tested" in result.output
