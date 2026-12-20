import pandas as pd

from features import BASE, check, engineer


def valid_row():
    return pd.Series({
        "semester_1_avg": 70,
        "semester_2_avg": 72,
        "attendance": 90,
        "registered_modules": 8,
        "passed_modules": 7,
        "failed_modules": 1,
        "registered_credits": 120,
        "earned_credits": 105,
        "core_modules_failed": 0,
        "reassessment_modules": 1,
        "previous_repeats": 0,
    })


def test_valid_live_record_has_no_blocking_reason():
    assert check(valid_row()) == ""


def test_missing_live_record_is_blocked():
    row = valid_row()
    row["attendance"] = None
    assert check(row).startswith("missing:")


def test_invalid_module_counts_are_blocked():
    row = valid_row()
    row["failed_modules"] = 2
    assert check(row) == "module counts contradict"


def test_engineered_features_are_finite_and_have_expected_names():
    result = engineer(pd.DataFrame([valid_row()[BASE].to_dict()]))
    assert result.isna().sum().sum() == 0
    assert {"pass_rate", "credit_completion_rate", "semester_mean", "semester_change"} <= set(result.columns)
