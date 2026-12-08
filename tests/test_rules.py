import pandas as pd
import pytest

from app.rules import coerce_types, round_money, run_rules
from app.schema import DEFAULT_DEPARTMENTS

SAMPLE = "sample_data/sample_export.csv"


@pytest.fixture
def result():
    typed = coerce_types(pd.read_csv(SAMPLE, dtype=str))
    return typed, run_rules(typed, DEFAULT_DEPARTMENTS)


def test_rule_counts(result):
    _, r = result
    assert {k: v for k, v in r.counts.items() if v} == {
        "DUPLICATE_ROW": 1, "MISSING_EMPLOYEE_ID": 1, "INVALID_VALUE": 1,
        "UNKNOWN_DEPARTMENT": 1, "PAY_DATE_INVALID": 1, "HOURS_OUT_OF_RANGE": 1,
        "NEG_NET_PAY": 1, "GROSS_MISMATCH": 1, "SS_TAX_MISMATCH": 1,
        "MEDICARE_TAX_MISMATCH": 1, "NET_MISMATCH": 3,
    }


def test_every_row_is_accounted_for(result):
    typed, r = result
    assert len(typed) == len(r.clean) + len(r.exceptions) == 15
    assert len(r.clean) == 8
    assert set(r.exceptions.loc[r.exceptions.action == "REMOVED", "row_id"]) == {5}


def test_duplicate_keeps_first_copy(result):
    _, r = result
    assert 1 in set(r.clean.row_id) and 5 not in set(r.clean.row_id)


def test_corrections_before_and_after(result):
    _, r = result
    c = r.corrections.set_index(["row_id", "column_name"])
    assert c.loc[(11, "gross_pay")].tolist()[-2:] == [2100.00, 2000.00]
    assert c.loc[(12, "social_security")].tolist()[-2:] == [150.00, 124.00]
    assert c.loc[(12, "net_pay")].tolist()[-2:] == [1491.00, 1517.00]   # net sees corrected SS
    assert c.loc[(13, "medicare")].tolist()[-2:] == [20.00, 29.00]
    assert c.loc[(14, "net_pay")].tolist()[-2:] == [1617.00, 1517.00]


def test_corrected_rows_in_clean_are_fixed(result):
    _, r = result
    row = r.clean.set_index("row_id").loc[12]
    assert row.social_security == 124.00 and row.net_pay == 1517.00


def test_round_money_rounds_half_away_from_zero():
    s = round_money(pd.Series([2.675, -2.675, 0.125, 0.0]))
    assert s.tolist() == [2.68, -2.68, 0.13, 0.0]


def test_department_check_is_case_insensitive():
    typed = coerce_types(pd.read_csv(SAMPLE, dtype=str))
    r = run_rules(typed, ["SALES", "finance", "Operations", "Marketing"])
    assert r.counts["UNKNOWN_DEPARTMENT"] == 0


def test_already_loaded_pairs_are_quarantined():
    typed = coerce_types(pd.read_csv(SAMPLE, dtype=str))
    r = run_rules(typed, DEFAULT_DEPARTMENTS, {"E1002|2026-11-14", "E1003|2026-11-14"})
    hit = r.exceptions[r.exceptions.rule_code == "ALREADY_LOADED"]
    assert set(hit.employee_id) == {"E1002", "E1003"}
    assert set(hit.action) == {"QUARANTINED"}
    assert len(typed) == len(r.clean) + len(r.exceptions)


def test_already_loaded_needs_same_pay_period():
    typed = coerce_types(pd.read_csv(SAMPLE, dtype=str))
    r = run_rules(typed, DEFAULT_DEPARTMENTS, {"E1002|2026-10-31"})   # earlier period
    assert r.counts["ALREADY_LOADED"] == 0
