"""Shared by the notebook and the web app (the saved model needs this file)."""
import numpy as np, pandas as pd

BASE = ["semester_1_avg", "semester_2_avg", "attendance", "registered_modules", "passed_modules",
        "failed_modules", "registered_credits", "earned_credits", "core_modules_failed",
        "reassessment_modules", "previous_repeats"]

def engineer(X):
    X = pd.DataFrame(np.asarray(X, dtype=float), columns=BASE)
    X["pass_rate"] = X.passed_modules / X.registered_modules.replace(0, 1)
    X["credit_completion_rate"] = X.earned_credits / X.registered_credits.replace(0, 1)
    X["semester_mean"] = (X.semester_1_avg + X.semester_2_avg) / 2
    X["semester_change"] = X.semester_2_avg - X.semester_1_avg
    return X

def check(row):
    """Return the reason a new record must NOT be scored, or '' if valid."""
    missing = [c for c in BASE if pd.isna(row.get(c))]
    if missing: return "missing: " + ", ".join(missing)
    if any(row[c] < 0 for c in BASE): return "negative value"
    if any(row[c] > 100 for c in ["semester_1_avg", "semester_2_avg", "attendance"]): return "value above 100"
    if row["passed_modules"] + row["failed_modules"] != row["registered_modules"]: return "module counts contradict"
    if row["earned_credits"] > row["registered_credits"]: return "earned credits exceed registered"
    return ""
