"""Runs the generator's injected errors through the rules and checks every one is caught."""
import pandas as pd
import pytest

from app.rules import coerce_types, run_rules
from app.schema import DEFAULT_DEPARTMENTS
from scripts.generate_data import INJECTIONS, generate


@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    paths = generate(str(tmp_path_factory.mktemp("gen")))
    raw = pd.read_csv(paths["adp"], dtype=str)
    typed = coerce_types(raw)
    key = pd.read_csv(paths["key"], dtype=str)
    return typed, run_rules(typed, DEFAULT_DEPARTMENTS), key


def test_every_rule_fires_exactly_as_often_as_errors_were_injected(outcome):
    _, r, _ = outcome
    assert r.counts["INVALID_VALUE"] == 0          # generator makes no unreadable values
    for code, n in INJECTIONS.items():
        assert r.counts[code] == n, code


def test_rows_reconcile(outcome):
    typed, r, _ = outcome
    assert len(typed) == len(r.clean) + len(r.exceptions)


def test_caught_rows_are_the_injected_rows(outcome):
    typed, r, key = outcome
    who = typed.set_index("row_id")[["employee_id", "period_end"]]
    found = pd.concat([
        r.exceptions[["row_id", "rule_code"]],
        r.corrections[["row_id", "rule_code"]],
    ]).join(who, on="row_id")
    found["period_end"] = found["period_end"].dt.strftime("%Y-%m-%d")
    for code in INJECTIONS:
        if code == "MISSING_EMPLOYEE_ID":      # the ID is blank by design, so match on count only
            continue
        expected = set(map(tuple, key.loc[key.error_type == code, ["employee_id", "period_end"]].values))
        got = set(map(tuple, found.loc[found.rule_code == code, ["employee_id", "period_end"]].values))
        assert got == expected, code
